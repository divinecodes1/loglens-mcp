from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pandas as pd

LEVELS = ("debug", "info", "warn", "error", "fatal")
ERROR_LEVELS = ("error", "fatal")

# Canonical in-memory representation: a DataFrame with these columns.
#   ts (datetime64[ns, UTC]), service (str), level (str, lower-case), message (str), trace_id (str|None)
LOG_COLUMNS = ["ts", "service", "level", "message", "trace_id"]
DEPLOY_COLUMNS = ["ts", "service", "version", "description"]

_REL = re.compile(r"^(now)?\s*-\s*(\d+)\s*([smhd])$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


def parse_time(value: str | datetime | None, now: datetime | None = None) -> datetime:
    """Accept ISO-8601, 'now', or relative times like '-30m', 'now-2h'."""
    now = now or datetime.now(timezone.utc)
    if value is None or value == "" or value == "now":
        return now
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    m = _REL.match(value.strip().lower())
    if m:
        return now - timedelta(**{_UNITS[m.group(3)]: int(m.group(2))})
    ts = pd.Timestamp(value)
    return (ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")).to_pydatetime()


def normalise_level(level: str | None) -> str:
    lv = (level or "info").lower()
    return {"warning": "warn", "err": "error", "critical": "fatal", "crit": "fatal", "trace": "debug"}.get(lv, lv)


def empty_logs() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="datetime64[ns, UTC]" if c == "ts" else "object") for c in LOG_COLUMNS})


def empty_deploys() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="datetime64[ns, UTC]" if c == "ts" else "object") for c in DEPLOY_COLUMNS})
