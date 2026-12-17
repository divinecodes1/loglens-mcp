"""Grafana Loki backend (HTTP API, LogQL).

Expects streams labelled with ``service`` and ``level`` (the demo's Promtail config does this)
and JSON log lines with ``msg``/``message`` and optional ``trace_id``.
Deploy markers are read from a ``{job="deploys"}`` stream, or from a JSONL file if given.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

import httpx
import pandas as pd

from ..models import LOG_COLUMNS, empty_deploys, empty_logs, normalise_level
from .file import FileBackend

PAGE = 5000


def _ns(dt: datetime) -> int:
    return int(pd.Timestamp(dt).value)


def _logql_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def build_query(services: list[str] | None, levels: list[str] | None, contains: str | None) -> str:
    matchers = []
    if services:
        matchers.append(f'service=~"{_logql_str("|".join(re.escape(s) for s in services))}"')
    else:
        matchers.append('service=~".+"')
    if levels:
        matchers.append(f'level=~"{_logql_str("|".join(normalise_level(lv) for lv in levels))}"')
    q = "{" + ", ".join(matchers) + "}"
    if contains:
        q += f' |~ "(?i){_logql_str(re.escape(contains))}"'
    return q


class LokiBackend:
    def __init__(self, url: str, deploy_file: str | None = None, timeout: float = 30.0):
        self.url = url.rstrip("/")
        self.http = httpx.Client(timeout=timeout)
        self.deploy_file = deploy_file

    def _range(self, query: str, start: datetime, end: datetime, limit: int):
        cursor = _ns(start)
        end_ns = _ns(end)
        fetched = 0
        while cursor < end_ns and fetched < limit:
            r = self.http.get(f"{self.url}/loki/api/v1/query_range", params={
                "query": query, "start": cursor, "end": end_ns, "limit": min(PAGE, limit - fetched),
                "direction": "forward"})
            r.raise_for_status()
            batch = []
            for stream in r.json()["data"]["result"]:
                labels = stream["stream"]
                for ts, line in stream["values"]:
                    batch.append((int(ts), labels, line))
            if not batch:
                break
            batch.sort(key=lambda x: x[0])
            yield from batch
            fetched += len(batch)
            cursor = batch[-1][0] + 1
            if len(batch) < PAGE:
                break

    def fetch(self, start, end, *, services=None, levels=None, contains=None, limit: int = 100_000) -> pd.DataFrame:
        rows = []
        for ts, labels, line in self._range(build_query(services, levels, contains), start, end, limit):
            try:
                body = json.loads(line)
            except json.JSONDecodeError:
                body = {"msg": line}
            rows.append({
                "ts": pd.Timestamp(ts, unit="ns", tz="UTC"),
                "service": labels.get("service") or body.get("service"),
                "level": normalise_level(labels.get("level") or body.get("level")),
                "message": body.get("msg") or body.get("message") or line,
                "trace_id": body.get("trace_id"),
            })
        return pd.DataFrame(rows, columns=LOG_COLUMNS) if rows else empty_logs()

    def deploys(self, start, end, services=None) -> pd.DataFrame:
        if self.deploy_file:
            return FileBackend("<none>", self.deploy_file).deploys(start, end, services)
        rows = []
        for ts, _labels, line in self._range('{job="deploys"}', start, end, 10_000):
            d = json.loads(line)
            rows.append({"ts": pd.Timestamp(ts, unit="ns", tz="UTC"), "service": d.get("service"),
                         "version": d.get("version"), "description": d.get("description", "")})
        df = pd.DataFrame(rows) if rows else empty_deploys()
        return df[df["service"].isin(services)] if services and len(df) else df

    def services(self) -> list[str]:
        r = self.http.get(f"{self.url}/loki/api/v1/label/service/values")
        r.raise_for_status()
        return sorted(r.json().get("data", []))
