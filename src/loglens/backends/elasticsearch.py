"""Elasticsearch / OpenSearch backend (plain REST, no client library).

Field names default to ECS (``@timestamp``, ``service.name``, ``log.level``, ``message``, ``trace.id``);
override with LOGLENS_ES_FIELDS='{"service": "service", "level": "level"}'.
Paging uses a point-in-time + search_after so large windows are read consistently.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

import httpx
import pandas as pd

from ..models import LOG_COLUMNS, empty_deploys, empty_logs, normalise_level

ECS = {"ts": "@timestamp", "service": "service.name", "level": "log.level", "message": "message",
       "trace_id": "trace.id"}
PAGE = 5000


def _get(src: dict, dotted: str):
    if dotted in src:
        return src[dotted]
    cur = src
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _utc(value) -> pd.Timestamp:
    t = pd.Timestamp(value)
    return t.tz_convert("UTC") if t.tzinfo else t.tz_localize("UTC")


class ElasticsearchBackend:
    def __init__(self, url: str, index: str = "logs-*", deploy_index: str = "deploys", api_key: str | None = None):
        headers = {"content-type": "application/json"}
        if api_key:
            headers["authorization"] = f"ApiKey {api_key}"
        self.url = url.rstrip("/")
        self.http = httpx.Client(timeout=30.0, headers=headers)
        self.index, self.deploy_index = index, deploy_index
        self.f = {**ECS, **json.loads(os.getenv("LOGLENS_ES_FIELDS", "{}"))}

    def build_query(self, start: datetime, end: datetime, services, levels, contains) -> dict:
        flt: list[dict] = [{"range": {self.f["ts"]: {"gte": start.isoformat(), "lt": end.isoformat()}}}]
        if services:
            flt.append({"terms": {self.f["service"]: services}})
        if levels:
            lv = sorted({normalise_level(x) for x in levels} | {x.upper() for x in levels} | set(levels))
            flt.append({"terms": {self.f["level"]: lv}})
        must = [{"match_phrase": {self.f["message"]: contains}}] if contains else []
        return {"bool": {"filter": flt, "must": must}}

    def fetch(self, start, end, *, services=None, levels=None, contains=None, limit: int = 100_000) -> pd.DataFrame:
        pit = self.http.post(f"{self.url}/{self.index}/_pit", params={"keep_alive": "2m"})
        pit.raise_for_status()
        pit_id = pit.json()["id"]
        rows, after = [], None
        try:
            while len(rows) < limit:
                body = {"size": min(PAGE, limit - len(rows)),
                        "query": self.build_query(start, end, services, levels, contains),
                        "pit": {"id": pit_id, "keep_alive": "2m"},
                        "sort": [{self.f["ts"]: "asc"}, {"_shard_doc": "asc"}]}
                if after:
                    body["search_after"] = after
                r = self.http.post(f"{self.url}/_search", json=body)
                r.raise_for_status()
                hits = r.json()["hits"]["hits"]
                for h in hits:
                    s = h["_source"]
                    rows.append({"ts": _utc(_get(s, self.f["ts"])),
                                 "service": _get(s, self.f["service"]),
                                 "level": normalise_level(_get(s, self.f["level"])),
                                 "message": _get(s, self.f["message"]) or "",
                                 "trace_id": _get(s, self.f["trace_id"])})
                if len(hits) < body["size"]:
                    break
                after = hits[-1]["sort"]
        finally:
            self.http.request("DELETE", f"{self.url}/_pit", json={"id": pit_id})
        return pd.DataFrame(rows, columns=LOG_COLUMNS) if rows else empty_logs()

    def deploys(self, start, end, services=None) -> pd.DataFrame:
        q: dict = {"bool": {"filter": [{"range": {"@timestamp": {"gte": start.isoformat(), "lt": end.isoformat()}}}]}}
        if services:
            q["bool"]["filter"].append({"terms": {"service": services}})
        r = self.http.post(f"{self.url}/{self.deploy_index}/_search",
                           json={"size": 1000, "query": q, "sort": [{"@timestamp": "asc"}]})
        if r.status_code == 404:
            return empty_deploys()
        r.raise_for_status()
        rows = [{"ts": _utc(h["_source"]["@timestamp"]), "service": h["_source"].get("service"),
                 "version": h["_source"].get("version"), "description": h["_source"].get("description", "")}
                for h in r.json()["hits"]["hits"]]
        return pd.DataFrame(rows) if rows else empty_deploys()

    def services(self) -> list[str]:
        r = self.http.post(f"{self.url}/{self.index}/_search", json={
            "size": 0, "aggs": {"s": {"terms": {"field": self.f["service"], "size": 500}}}})
        r.raise_for_status()
        return sorted(b["key"] for b in r.json()["aggregations"]["s"]["buckets"])
