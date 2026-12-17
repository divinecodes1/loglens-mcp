from __future__ import annotations

from datetime import datetime
from typing import Protocol

import pandas as pd


class LogBackend(Protocol):
    """Every backend returns DataFrames in the canonical schema (see models.LOG_COLUMNS)."""

    def fetch(self, start: datetime, end: datetime, *, services: list[str] | None = None,
              levels: list[str] | None = None, contains: str | None = None,
              limit: int = 100_000) -> pd.DataFrame: ...

    def deploys(self, start: datetime, end: datetime, services: list[str] | None = None) -> pd.DataFrame: ...

    def services(self) -> list[str]: ...
