"""Throughput benchmark for the LogLens tools (synthetic data; numbers are about the tool, not about a real system).

  python bench.py data/bench --hours 24      # ~1.47M lines
Writes bench_results.json next to the data.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
from datetime import timedelta
from pathlib import Path

from loglens import analysis, synth
from loglens.backends.file import FileBackend
from loglens.models import parse_time


def timed(fn, *a, **kw):
    t = time.perf_counter()
    out = fn(*a, **kw)
    return out, round(time.perf_counter() - t, 2)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out")
    p.add_argument("--hours", type=float, default=24)
    p.add_argument("--incidents", type=int, default=8)
    a = p.parse_args()
    out = Path(a.out)
    if not (out / "incidents.json").exists():
        truth, gen_s = timed(synth.generate, out, hours=a.hours, n_incidents=a.incidents)
    else:
        truth, gen_s = json.loads((out / "incidents.json").read_text()), None
    be = FileBackend(out / "logs.jsonl", out / "deploys.jsonl")
    _, load_s = timed(lambda: be.logs)
    start = parse_time(truth["start"])
    end = start + timedelta(hours=truth["hours"])

    clusters, cluster_s = timed(analysis.cluster_errors, be, start, end, top=20)
    timeline, timeline_s = timed(analysis.error_timeline, be, start, end, bucket="1min")
    deploys, deploy_s = timed(analysis.correlate_with_deploys, be, start, end)
    inc = truth["incidents"][0]
    cmp_, cmp_s = timed(analysis.compare_windows, be, parse_time(inc["start"]) - timedelta(minutes=45),
                        parse_time(inc["start"]) - timedelta(minutes=5), parse_time(inc["start"]), parse_time(inc["end"]))
    search, search_s = timed(analysis.search_logs, be, start, end, query="timed out", limit=20)

    # how many injected incidents' root-cause templates appear in the top-10 clusters?
    roots_hit = 0
    top_templates = " ".join(c["template"] for c in clusters["clusters"][:10]).lower()
    for i in truth["incidents"]:
        key = {"db_pool_exhausted": "pool exhausted", "oom_restart": "outofmemory", "dependency_timeout": "redis",
               "bad_config": "config key", "cpu_saturation": "event loop lag"}[i["fault_type"]]
        roots_hit += key in top_templates
    caused = {i["caused_by_deploy"] for i in truth["incidents"] if i["caused_by_deploy"]}
    flagged = {d["version"] for d in deploys["deploys"] if d["suspicious"]}

    res = {
        "synthetic": True, "machine": platform.processor() or platform.machine(), "python": platform.python_version(),
        "total_lines": truth["lines"], "generate_s": gen_s, "load_s": load_s,
        "cluster_errors": {"seconds": cluster_s, "lines_analyzed": clusters["lines_analyzed"],
                           "lines_per_s": round(clusters["lines_analyzed"] / max(cluster_s, 1e-9))},
        "error_timeline_s": timeline_s, "spikes": len(timeline["spikes"]),
        "correlate_with_deploys": {"seconds": deploy_s, "deploy_caused_incidents": len(caused),
                                   "flagged": len(flagged), "true_positives": len(caused & flagged),
                                   "false_positives": len(flagged - caused)},
        "compare_windows_s": cmp_s, "search_logs_s": search_s,
        "root_cause_templates_in_top10_clusters": f"{roots_hit}/{len(truth['incidents'])}",
    }
    (out / "bench_results.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
