"""Synthetic microservice logs with injected incidents and known ground truth.

Used for tests, the throughput benchmark, and offline TriageAgent evaluation. It writes:
  logs.jsonl       one JSON object per line (ts, service, level, message, trace_id)
  deploys.jsonl    deploy markers
  incidents.json   ground truth: root service, fault type, start/end, whether a deploy caused it

The call graph matches the demo stack: gateway -> orders -> {inventory, payments}; payments -> notifications.
Faults propagate upstream as timeouts/5xx so that the *loudest* service is often not the root cause.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

CALLERS = {"inventory": ["orders"], "payments": ["orders"], "notifications": ["payments"], "orders": ["gateway"],
           "gateway": []}
SERVICES = list(CALLERS)
BASE_RATE = {"gateway": 6.0, "orders": 4.0, "payments": 2.5, "inventory": 3.0, "notifications": 1.5}  # lines/s

NORMAL = {  # (level, template, weight); {n} numbers, {h} hex ids, {u} user ids
    "gateway": [("info", "GET /api/products 200 {n}ms", 50), ("info", "POST /api/checkout 200 {n}ms", 10),
                ("info", "GET /api/orders/{n} 200 {n}ms", 15), ("warn", "slow request GET /api/products {n}ms", 1),
                ("error", "client disconnected before response written (req {h})", 0.2)],
    "orders": [("info", "order {h} created for user u{n}", 20), ("info", "order {h} status=PAID", 15),
               ("debug", "cache hit order:{h}", 20), ("warn", "retrying inventory reservation for order {h} (attempt 2)", 0.8)],
    "payments": [("info", "charge {h} authorized amount={n}.{n} EUR", 20), ("info", "webhook delivered evt_{h}", 5),
                 ("warn", "card declined for charge {h}: insufficient_funds", 1.5)],
    "inventory": [("info", "reserved {n} units sku-{n} for order {h}", 25), ("debug", "stock level sku-{n}={n}", 10),
                  ("warn", "low stock sku-{n} remaining={n}", 0.7)],
    "notifications": [("info", "email queued msg_{h} template=order_confirmation", 20),
                      ("info", "smtp send ok msg_{h} {n}ms", 15),
                      ("error", "smtp transient failure 421 for msg_{h}, will retry", 0.15)],
}

FAULTS = {  # fault_type -> root-cause error templates
    "db_pool_exhausted": ["db connection pool exhausted (active={n}, max={n}, waiters={n})",
                          "query timeout after {n}ms: SELECT * FROM charges WHERE id = $1"],
    "oom_restart": ["java.lang.OutOfMemoryError: Java heap space", "container restarted (exit code 137, reason=OOMKilled)"],
    "dependency_timeout": ["upstream redis-{n}:6379 timed out after {n}ms", "circuit breaker OPEN for redis after {n} failures"],
    "bad_config": ["config key 'payment.provider.url' missing, falling back to null", "NullPointerException at ProviderClient.charge(ProviderClient.java:{n})"],
    "cpu_saturation": ["event loop lag {n}ms exceeds 500ms threshold", "health check /ready took {n}ms (deadline 1000ms)"],
}
UPSTREAM = ["upstream {svc} returned 503 after {n}ms (req {h})", "call to {svc} timed out after {n}ms (req {h})"]


@dataclass
class Incident:
    id: str
    root_service: str
    fault_type: str
    start: str
    end: str
    caused_by_deploy: str | None


def _fill(t: str, rng: np.random.Generator, **kw) -> str:
    out = t.format(**kw, n="{n}", h="{h}") if kw else t
    while "{n}" in out:
        out = out.replace("{n}", str(int(rng.integers(1, 5000))), 1)
    while "{h}" in out:
        out = out.replace("{h}", rng.bytes(6).hex(), 1)
    return out


def _affected(root: str) -> list[str]:
    seen, stack = [], list(CALLERS[root])
    while stack:
        s = stack.pop()
        if s not in seen:
            seen.append(s)
            stack += CALLERS[s]
    return seen


def generate(out_dir: str | Path, *, hours: float = 24.0, n_incidents: int = 6, seed: int = 11,
             start: datetime | None = None, rate_scale: float = 1.0) -> dict:
    """~ (sum BASE_RATE = 17 lines/s) x rate_scale x hours x 3600 lines; 24h at scale 1 is ~1.47M lines."""
    rng = np.random.default_rng(seed)
    start = start or datetime(2026, 12, 1, tzinfo=timezone.utc)
    total_s = hours * 3600
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ts_all, svc_all, lvl_all, msg_all, trace_all = [], [], [], [], []

    def emit(ts: np.ndarray, service: str, level: str, templates: list[str], **kw):
        for t in ts:
            ts_all.append(t)
            svc_all.append(service)
            lvl_all.append(level)
            msg_all.append(_fill(templates[int(rng.integers(len(templates)))], rng, **kw))
            trace_all.append(rng.bytes(8).hex() if level in ("error", "warn") else None)

    # background traffic
    for svc, rate in BASE_RATE.items():
        n = rng.poisson(rate * rate_scale * total_s)
        ts = np.sort(rng.uniform(0, total_s, n))
        lv, tpl, w = zip(*NORMAL[svc])
        choice = rng.choice(len(tpl), size=n, p=np.array(w) / sum(w))
        for i, t in zip(choice, ts):
            ts_all.append(t)
            svc_all.append(svc)
            lvl_all.append(lv[i])
            msg_all.append(_fill(tpl[i], rng))
            trace_all.append(rng.bytes(8).hex() if lv[i] in ("error", "warn") else None)

    # incidents (non-overlapping, spread across the day)
    incidents, deploys = [], []
    slots = np.sort(rng.choice(np.arange(1, max(n_incidents * 2, 2)), size=n_incidents, replace=False))
    slot_len = total_s / max(n_incidents * 2, 2)
    fault_types = list(FAULTS)
    for k, slot in enumerate(slots):
        root = SERVICES[int(rng.integers(len(SERVICES)))]
        fault = fault_types[int(rng.integers(len(fault_types)))]
        t0 = slot * slot_len + rng.uniform(0.1, 0.4) * slot_len
        dur = rng.uniform(4, 12) * 60
        deploy_id = None
        if rng.random() < 0.6:  # 60% of incidents are caused by a deploy shortly before
            dts = t0 - rng.uniform(30, 180)
            deploy_id = f"{root}-v1.{k + 4}.0"
            deploys.append({"ts": (start + timedelta(seconds=float(dts))).isoformat(), "service": root,
                            "version": deploy_id, "description": f"release {deploy_id}"})
        root_rate = rng.uniform(3, 8) * rate_scale
        emit(np.sort(rng.uniform(t0, t0 + dur, rng.poisson(root_rate * dur))), root, "error", FAULTS[fault])
        callee = root
        for caller in _affected(root):  # upstream symptoms, often louder than the root cause
            up_rate = rng.uniform(4, 10) * rate_scale
            emit(np.sort(rng.uniform(t0 + 5, t0 + dur, rng.poisson(up_rate * dur))), caller, "error", UPSTREAM,
                 svc=callee)
            callee = caller
        incidents.append(Incident(f"inc-{k + 1}", root, fault, (start + timedelta(seconds=float(t0))).isoformat(),
                                  (start + timedelta(seconds=float(t0 + dur))).isoformat(), deploy_id))

    # Unrelated deploys (noise). Kept away from incidents so the ground truth is unambiguous:
    # a deploy minutes before an incident in the same service IS a legitimate suspect.
    busy = [(pd.Timestamp(i.start).timestamp() - start.timestamp(),
             pd.Timestamp(i.end).timestamp() - start.timestamp()) for i in incidents]
    j = 0
    for _ in range(1000):
        if j >= max(2, n_incidents // 2):
            break
        t = float(rng.uniform(0, total_s))
        if any(s - 1800 <= t <= e + 600 for s, e in busy):
            continue
        j += 1
        svc = SERVICES[int(rng.integers(len(SERVICES)))]
        deploys.append({"ts": (start + timedelta(seconds=t)).isoformat(),
                        "service": svc, "version": f"{svc}-v0.{j}.1", "description": "routine release"})

    df = pd.DataFrame({"ts": pd.to_datetime(start) + pd.to_timedelta(np.array(ts_all), unit="s"),
                       "service": svc_all, "level": lvl_all, "message": msg_all, "trace_id": trace_all})
    df = df.sort_values("ts", kind="stable")
    df["ts"] = df["ts"].dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    df.to_json(out / "logs.jsonl", orient="records", lines=True)
    (out / "deploys.jsonl").write_text("\n".join(json.dumps(d) for d in sorted(deploys, key=lambda d: d["ts"])) + "\n")
    truth = {"synthetic": True, "start": start.isoformat(), "hours": hours, "lines": int(len(df)),
             "incidents": [asdict(i) for i in incidents]}
    (out / "incidents.json").write_text(json.dumps(truth, indent=2))
    return truth


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("out")
    p.add_argument("--hours", type=float, default=24)
    p.add_argument("--incidents", type=int, default=6)
    p.add_argument("--seed", type=int, default=11)
    a = p.parse_args()
    t = generate(a.out, hours=a.hours, n_incidents=a.incidents, seed=a.seed)
    print(f"wrote {t['lines']:,} SYNTHETIC lines, {len(t['incidents'])} incidents to {a.out}")
