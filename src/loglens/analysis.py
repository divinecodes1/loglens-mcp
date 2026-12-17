"""Analysis behind the MCP tools. Pure functions over a backend, so they are easy to test."""

from __future__ import annotations

import math
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
from scipy import stats as sps

from .backends.base import LogBackend
from .clustering import assign_clusters, cluster, make_miner
from .models import ERROR_LEVELS

MAX_MSG = 500


def _trim(s: str, n: int = MAX_MSG) -> str:
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def rate_test(a: int, a_minutes: float, b: int, b_minutes: float) -> tuple[float, float]:
    """Rate ratio (b vs a, continuity-corrected) and exact two-sided Poisson p-value."""
    ratio = ((b + 0.5) / b_minutes) / ((a + 0.5) / a_minutes)
    if a + b == 0:
        return 1.0, 1.0
    p = sps.binomtest(b, a + b, b_minutes / (a_minutes + b_minutes)).pvalue
    return float(ratio), float(p)


def bh(p: list[float]) -> list[float]:
    """Benjamini-Hochberg q-values."""
    if not p:
        return []
    p_arr = np.asarray(p)
    order = np.argsort(p_arr)
    m = len(p_arr)
    q = p_arr[order] * m / (np.arange(m) + 1)
    q = np.minimum.accumulate(q[::-1])[::-1]
    out = np.empty(m)
    out[order] = np.minimum(q, 1.0)
    return out.tolist()


# ---------------------------------------------------------------- search_logs

def search_logs(be: LogBackend, start: datetime, end: datetime, *, query: str | None = None,
                services: list[str] | None = None, levels: list[str] | None = None, limit: int = 50) -> dict:
    df = be.fetch(start, end, services=services, levels=levels, contains=query, limit=200_000)
    total = len(df)
    rows = df.sort_values("ts", ascending=False).head(limit)
    return {
        "total_matches": total,
        "returned": len(rows),
        "logs": [{"ts": r.ts.isoformat(), "service": r.service, "level": r.level, "message": _trim(r.message),
                  "trace_id": r.trace_id} for r in rows.itertuples()],
    }


# ---------------------------------------------------------------- cluster_errors

def cluster_errors(be: LogBackend, start: datetime, end: datetime, *, services=None,
                   levels: list[str] | None = None, top: int = 15) -> dict:
    df = be.fetch(start, end, services=services, levels=levels or list(ERROR_LEVELS) + ["warn"], limit=2_000_000)
    clusters = cluster(df, top=top)
    return {
        "lines_analyzed": len(df),
        "clusters_returned": len(clusters),
        "ranking": "score = count x burstiness (peak bucket share x buckets)",
        "clusters": [{**c.to_dict(), "template": _trim(c.template, 300), "sample": _trim(c.sample)} for c in clusters],
    }


# ---------------------------------------------------------------- error_timeline

def error_timeline(be: LogBackend, start: datetime, end: datetime, *, bucket: str = "1min",
                   services=None, levels: list[str] | None = None) -> dict:
    df = be.fetch(start, end, services=services, levels=levels or list(ERROR_LEVELS), limit=2_000_000)
    if df.empty:
        return {"bucket": bucket, "series": {}, "spikes": [], "total": 0}
    counts = (df.set_index("ts").groupby("service").resample(bucket).size()
              .unstack(0, fill_value=0) if df["service"].nunique() > 0 else pd.DataFrame())
    full = pd.date_range(pd.Timestamp(start).floor(bucket), pd.Timestamp(end).floor(bucket), freq=bucket, tz="UTC")
    counts = counts.reindex(full, fill_value=0)
    total = counts.sum(axis=1)
    med = float(total.median())
    mad = float((total - med).abs().median()) or 1.0
    spikes = [{"bucket": ts.isoformat(), "count": int(v), "top_service": str(counts.loc[ts].idxmax())}
              for ts, v in total.items() if v > med + 5 * 1.4826 * mad and v >= 5]
    return {
        "bucket": bucket,
        "buckets": [ts.isoformat() for ts in counts.index],
        "series": {svc: counts[svc].astype(int).tolist() for svc in counts.columns},
        "total": int(total.sum()),
        "baseline_per_bucket": med,
        "spikes": spikes[:50],
    }


# ---------------------------------------------------------------- correlate_with_deploys

def correlate_with_deploys(be: LogBackend, start: datetime, end: datetime, *, window_minutes: int = 15,
                           services=None, min_new_count: int = 3) -> dict:
    w = timedelta(minutes=window_minutes)
    deploys = be.deploys(start, end, services)
    if deploys.empty:
        return {"deploys": [], "note": "no deploy events in range"}
    logs = be.fetch(start - w, end + w, levels=list(ERROR_LEVELS), limit=2_000_000)
    ids, miner = assign_clusters(logs) if len(logs) else (pd.Series(dtype=int), make_miner())
    logs = logs.assign(cluster_id=ids.values)
    templates = {c.cluster_id: c.get_template() for c in miner.drain.clusters}
    mins = window_minutes
    results = []
    for d in deploys.itertuples():
        before = logs[(logs["ts"] >= d.ts - w) & (logs["ts"] < d.ts)]
        after = logs[(logs["ts"] >= d.ts) & (logs["ts"] < d.ts + w)]
        svc_b, svc_a = (before["service"] == d.service).sum(), (after["service"] == d.service).sum()
        ratio, p = rate_test(int(svc_b), mins, int(svc_a), mins)
        new = after[~after["cluster_id"].isin(before["cluster_id"])]
        new_t = new.groupby("cluster_id").agg(count=("message", "size"), services=("service", lambda s: sorted(set(s))))
        new_t = new_t[new_t["count"] >= min_new_count].sort_values("count", ascending=False)
        blast = {}
        for svc in sorted(set(after["service"]) | set(before["service"])):
            if svc == d.service:
                continue
            b_, a_ = int((before["service"] == svc).sum()), int((after["service"] == svc).sum())
            r_, p_ = rate_test(b_, mins, a_, mins)
            if a_ >= 5 and r_ >= 2 and p_ < 0.01:
                blast[svc] = {"before": b_, "after": a_, "rate_ratio": round(r_, 2)}
        results.append({
            "deploy_ts": d.ts.isoformat(), "service": d.service, "version": d.version,
            "description": d.description,
            "errors_before": int(svc_b), "errors_after": int(svc_a),
            "rate_ratio": round(ratio, 2), "p_value": p,
            "new_error_templates": [{"template": _trim(templates.get(cid, ""), 300), "count": int(r["count"]),
                                     "services": r["services"]} for cid, r in new_t.head(5).iterrows()],
            "downstream_error_increase": blast,
        })
    q = bh([r["p_value"] for r in results])
    for r, qv in zip(results, q):
        r["q_value"] = qv
        r["suspicious"] = bool((qv < 0.05 and r["rate_ratio"] >= 2) or len(r["new_error_templates"]) > 0)
        r["score"] = round(math.log2(max(r["rate_ratio"], 1e-9)) * (1 - qv) + len(r["new_error_templates"]), 3)
    results.sort(key=lambda r: r["score"], reverse=True)
    return {"window_minutes": window_minutes, "method": "exact Poisson test on error counts, BH-adjusted",
            "deploys": results}


# ---------------------------------------------------------------- compare_windows

def compare_windows(be: LogBackend, a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime, *,
                    services=None, levels: list[str] | None = None, top: int = 20) -> dict:
    lv = levels or list(ERROR_LEVELS) + ["warn"]
    a = be.fetch(a_start, a_end, services=services, levels=lv, limit=2_000_000).assign(window="A")
    b = be.fetch(b_start, b_end, services=services, levels=lv, limit=2_000_000).assign(window="B")
    both = pd.concat([a, b], ignore_index=True)
    if both.empty:
        return {"templates": [], "note": "no matching logs in either window"}
    ids, miner = assign_clusters(both)
    both["cluster_id"] = ids.values
    templates = {c.cluster_id: c.get_template() for c in miner.drain.clusters}
    a_min = max((a_end - a_start).total_seconds() / 60, 1e-9)
    b_min = max((b_end - b_start).total_seconds() / 60, 1e-9)
    counts = both.groupby(["cluster_id", "window"]).size().unstack(fill_value=0)
    for col in ("A", "B"):
        if col not in counts:
            counts[col] = 0
    rows = []
    for cid, r in counts.iterrows():
        ca, cb = int(r["A"]), int(r["B"])
        ratio, p = rate_test(ca, a_min, cb, b_min)
        status = "new" if ca == 0 else "gone" if cb == 0 else "up" if ratio > 1 else "down"
        svc = both[both["cluster_id"] == cid]["service"].value_counts().head(3).to_dict()
        rows.append({"template": _trim(templates.get(cid, ""), 300), "count_a": ca, "count_b": cb,
                     "rate_a_per_min": round(ca / a_min, 3), "rate_b_per_min": round(cb / b_min, 3),
                     "rate_ratio": round(ratio, 2), "_log_ratio": math.log(ratio), "p_value": p,
                     "status": status, "services": svc})
    for r, q in zip(rows, bh([r["p_value"] for r in rows])):
        r["q_value"] = q
        r["significant"] = q < 0.05
    rows.sort(key=lambda r: (r["significant"], abs(r.pop("_log_ratio"))), reverse=True)  # unrounded: round() can give 0.0
    return {
        "window_a": {"start": a_start.isoformat(), "end": a_end.isoformat(), "lines": len(a)},
        "window_b": {"start": b_start.isoformat(), "end": b_end.isoformat(), "lines": len(b)},
        "method": "per-template exact Poisson rate test (durations normalised), BH-adjusted",
        "templates": rows[:top],
    }
