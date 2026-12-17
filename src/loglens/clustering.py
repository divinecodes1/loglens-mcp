"""Error template mining with Drain3.

Masking runs before Drain so that ids/numbers never split a cluster:
``db timeout after 3000ms (order 7f3a...)`` and ``db timeout after 5000ms (order 91bc...)``
become one template ``db timeout after <NUM>ms (order <HEX>)``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from drain3 import TemplateMiner
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig

MASKS = [
    (r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "UUID"),
    (r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "IP"),
    (r"\b(?:0x)?[0-9a-fA-F]{12,}\b", "HEX"),
    (r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b", "TS"),
    (r"(?<![A-Za-z])[-+]?\d+(?:\.\d+)?", "NUM"),
]


def make_miner(sim_th: float = 0.4, depth: int = 4) -> TemplateMiner:
    cfg = TemplateMinerConfig()
    cfg.profiling_enabled = False
    cfg.drain_sim_th = sim_th
    cfg.drain_depth = depth
    cfg.masking_instructions = [MaskingInstruction(p, name) for p, name in MASKS]
    cfg.mask_prefix, cfg.mask_suffix = "<", ">"
    cfg.parametrize_numeric_tokens = True
    return TemplateMiner(config=cfg)


@dataclass
class Cluster:
    cluster_id: int
    template: str
    count: int
    services: dict[str, int]
    levels: dict[str, int]
    first_seen: str
    last_seen: str
    sample: str
    sample_trace_ids: list[str] = field(default_factory=list)
    sparkline: list[int] = field(default_factory=list)
    score: float = 0.0
    # What the first <*> wildcard actually was, per logging service, e.g. for
    # "call to <*> timed out" -> [{"service": "orders", "value": "payments", "count": 812}, ...]
    param_breakdown: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def assign_clusters(df: pd.DataFrame, miner: TemplateMiner | None = None) -> tuple[pd.Series, TemplateMiner]:
    """Return a cluster id per row (aligned with df.index) and the trained miner."""
    miner = miner or make_miner()
    # Unique messages only: logs are highly repetitive, this is a large speed-up.
    uniq = pd.unique(df["message"].astype(str))
    ids = {m: miner.add_log_message(m)["cluster_id"] for m in uniq}
    return df["message"].astype(str).map(ids), miner


_MASK_TOKEN = re.compile(r"<(?:\*|" + "|".join(name for _, name in MASKS) + r")>")


def template_regex(template: str) -> re.Pattern | None:
    """Regex that matches raw messages of a template; the first <*> is captured."""
    if "<*>" not in template:
        return None
    parts, captured, pos = [], False, 0
    for m in _MASK_TOKEN.finditer(template):
        parts.append(re.escape(template[pos:m.start()]))
        if m.group(0) == "<*>" and not captured:
            parts.append(r"(\S+?)")
            captured = True
        else:
            parts.append(r".+?")
        pos = m.end()
    parts.append(re.escape(template[pos:]))
    try:
        return re.compile("^" + "".join(parts) + "$")
    except re.error:
        return None


def param_breakdown(g: pd.DataFrame, template: str, sample: int = 2000, top: int = 10) -> list[dict]:
    rx = template_regex(template)
    if rx is None:
        return []
    s = g.head(sample)
    vals = s["message"].astype(str).map(lambda m: (mm.group(1) if (mm := rx.match(m)) else None))
    s = s.assign(_v=vals).dropna(subset=["_v"])
    if s.empty:
        return []
    scale = len(g) / len(g.head(sample))
    counts = s.groupby(["service", "_v"]).size().sort_values(ascending=False).head(top)
    return [{"service": svc, "value": v, "count": int(round(c * scale))} for (svc, v), c in counts.items()]


def cluster(df: pd.DataFrame, *, top: int = 20, buckets: int = 12) -> list[Cluster]:
    """Cluster messages and rank clusters.

    Rank score = count x burstiness, where burstiness = (share of the cluster's events in its
    busiest bucket) x buckets. A steady trickle of a known warning ranks below a fresh burst.
    """
    if df.empty:
        return []
    ids, miner = assign_clusters(df)
    df = df.assign(cluster_id=ids.values)
    templates = {c.cluster_id: c.get_template() for c in miner.drain.clusters}
    t0, t1 = df["ts"].min(), df["ts"].max()
    span = max((t1 - t0).total_seconds(), 1.0)
    edges = np.linspace(0.0, span, buckets + 1)
    out = []
    for cid, g in df.groupby("cluster_id", sort=False):
        spark = np.histogram((g["ts"] - t0).dt.total_seconds().to_numpy(), bins=edges)[0].astype(int)
        burst = (spark.max() / max(len(g), 1)) * buckets
        out.append(Cluster(
            cluster_id=int(cid), template=templates.get(cid, ""), count=int(len(g)),
            services=g["service"].value_counts().to_dict(), levels=g["level"].value_counts().to_dict(),
            first_seen=g["ts"].min().isoformat(), last_seen=g["ts"].max().isoformat(),
            sample=str(g["message"].iloc[-1]),
            sample_trace_ids=[t for t in g["trace_id"].dropna().astype(str).unique()[:3]],
            sparkline=spark.tolist(), score=round(float(len(g) * burst), 2),
            param_breakdown=param_breakdown(g, templates.get(cid, "")),
        ))
    out.sort(key=lambda c: c.score, reverse=True)
    return out[:top]
