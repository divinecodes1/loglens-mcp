"""JSONL file backend: used by tests, benchmarks and offline demos.

Each line: {"ts": "...", "service": "...", "level": "...", "message": "...", "trace_id": "..."}
Deploys:   {"ts": "...", "service": "...", "version": "...", "description": "..."}
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

from ..models import DEPLOY_COLUMNS, LOG_COLUMNS, empty_deploys, empty_logs, normalise_level


def _read(path: Path, columns: list[str]) -> pd.DataFrame:
    df = pd.read_json(path, lines=True, dtype=False)
    for c in columns:
        if c not in df.columns:
            df[c] = None
    df["ts"] = pd.to_datetime(df["ts"], utc=True, format="ISO8601")
    return df[columns].sort_values("ts", kind="stable").reset_index(drop=True)


class FileBackend:
    def __init__(self, log_path: str | Path, deploy_path: str | Path | None = None):
        self.log_path = Path(log_path)
        self.deploy_path = Path(deploy_path) if deploy_path else None
        self._logs: pd.DataFrame | None = None
        self._deploys: pd.DataFrame | None = None

    @classmethod
    def from_frames(cls, logs: pd.DataFrame, deploys: pd.DataFrame | None = None) -> "FileBackend":
        b = cls("<memory>")
        logs = logs.copy()
        logs["ts"] = pd.to_datetime(logs["ts"], utc=True)
        b._logs = logs.sort_values("ts", kind="stable").reset_index(drop=True)
        if deploys is not None:
            deploys = deploys.copy()
            deploys["ts"] = pd.to_datetime(deploys["ts"], utc=True)
        b._deploys = deploys if deploys is not None else empty_deploys()
        return b

    @property
    def logs(self) -> pd.DataFrame:
        if self._logs is None:
            self._logs = _read(self.log_path, LOG_COLUMNS) if self.log_path.exists() else empty_logs()
            self._logs["level"] = self._logs["level"].map(normalise_level)
        return self._logs

    def fetch(self, start: datetime, end: datetime, *, services=None, levels=None, contains=None,
              limit: int = 100_000) -> pd.DataFrame:
        df = self.logs
        lo, hi = df["ts"].searchsorted(pd.Timestamp(start)), df["ts"].searchsorted(pd.Timestamp(end))
        df = df.iloc[lo:hi]
        if services:
            df = df[df["service"].isin(services)]
        if levels:
            df = df[df["level"].isin([normalise_level(lv) for lv in levels])]
        if contains:
            df = df[df["message"].str.contains(contains, case=False, regex=False, na=False)]
        return df.head(limit)

    def deploys(self, start: datetime, end: datetime, services=None) -> pd.DataFrame:
        if self._deploys is None:
            self._deploys = (_read(self.deploy_path, DEPLOY_COLUMNS)
                             if self.deploy_path and self.deploy_path.exists() else empty_deploys())
        d = self._deploys
        d = d[(d["ts"] >= pd.Timestamp(start)) & (d["ts"] < pd.Timestamp(end))]
        return d[d["service"].isin(services)] if services else d

    def services(self) -> list[str]:
        return sorted(self.logs["service"].dropna().unique().tolist())
