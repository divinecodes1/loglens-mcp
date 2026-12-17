import asyncio
import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from fastmcp import Client

from loglens import analysis, server, synth
from loglens.backends.file import FileBackend
from loglens.backends.loki import build_query
from loglens.clustering import cluster
from loglens.models import parse_time

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def mk(rows):
    return pd.DataFrame(rows, columns=["ts", "service", "level", "message", "trace_id"])


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    d = tmp_path_factory.mktemp("logs")
    truth = synth.generate(d, hours=3, n_incidents=3, seed=3, rate_scale=0.5)
    be = FileBackend(d / "logs.jsonl", d / "deploys.jsonl")
    return be, truth


def test_parse_time():
    now = T0
    assert parse_time("-30m", now) == now - timedelta(minutes=30)
    assert parse_time("now-2h", now) == now - timedelta(hours=2)
    assert parse_time("2026-12-01T10:00:00Z", now).hour == 10
    assert parse_time("2026-12-01T10:00:00", now).tzinfo is not None


def test_masking_merges_variable_tokens():
    rows = [(T0 + timedelta(seconds=i), "payments", "error",
             f"db connection pool exhausted (active={i}, max=50, waiters={i * 3})", None) for i in range(20)]
    rows += [(T0 + timedelta(seconds=i), "orders", "error",
              f"call to payments timed out after {1000 + i}ms (req {i:012x}abcdef)", None) for i in range(20)]
    cl = cluster(mk(rows))
    assert len(cl) == 2
    assert all(c.count == 20 for c in cl)
    assert any("<NUM>" in c.template for c in cl)


def test_bursty_cluster_ranks_above_steady_trickle():
    steady = [(T0 + timedelta(minutes=i), "gw", "warn", "slow request GET /x 900ms", None) for i in range(60)]
    burst = [(T0 + timedelta(minutes=30, seconds=i), "pay", "error", "OutOfMemoryError: Java heap space", None)
             for i in range(50)]
    cl = cluster(mk(steady + burst))
    assert "OutOfMemoryError" in cl[0].template


def test_compare_windows_finds_new_template():
    base = [(T0 + timedelta(seconds=i * 10), "gw", "warn", "slow request 900ms", None) for i in range(60)]
    inc = [(T0 + timedelta(minutes=20, seconds=i * 10), "gw", "warn", "slow request 900ms", None) for i in range(60)]
    inc += [(T0 + timedelta(minutes=20, seconds=i * 5), "pay", "error", "circuit breaker OPEN for redis", None)
            for i in range(40)]
    be = FileBackend.from_frames(mk(base + inc))
    out = analysis.compare_windows(be, T0, T0 + timedelta(minutes=10), T0 + timedelta(minutes=20),
                                   T0 + timedelta(minutes=30))
    top = out["templates"][0]
    assert top["status"] == "new" and "circuit breaker" in top["template"] and top["significant"]
    steady = next(t for t in out["templates"] if "slow request" in t["template"])
    assert not steady["significant"]


def test_deploy_correlation_ranks_causal_deploy_first(synthetic):
    be, truth = synthetic
    caused = [i for i in truth["incidents"] if i["caused_by_deploy"]]
    if not caused:
        pytest.skip("seed produced no deploy-caused incident")
    start = parse_time(truth["start"])
    out = analysis.correlate_with_deploys(be, start, start + timedelta(hours=3), window_minutes=15)
    top_versions = [d["version"] for d in out["deploys"] if d["suspicious"]]
    for inc in caused:
        assert inc["caused_by_deploy"] in top_versions
    assert out["deploys"][0]["version"] in {i["caused_by_deploy"] for i in caused}


def test_timeline_spikes_cover_incidents(synthetic):
    be, truth = synthetic
    start = parse_time(truth["start"])
    tl = analysis.error_timeline(be, start, start + timedelta(hours=3), bucket="1min")
    spikes = [pd.Timestamp(s["bucket"]) for s in tl["spikes"]]
    for inc in truth["incidents"]:
        s, e = pd.Timestamp(inc["start"]), pd.Timestamp(inc["end"])
        assert any(s - pd.Timedelta(minutes=1) <= x <= e for x in spikes), inc["id"]


def test_loki_query_builder_escapes():
    q = build_query(["pay.ments", "orders"], ["error", "WARNING"], 'say "hi"')
    assert q.startswith('{service=~"pay\\\\.ments|orders", level=~"error|warn"}')
    # re.escape turns ' ' into '\ ', then LogQL string escaping doubles the backslash
    assert q.endswith(r' |~ "(?i)say\\ \"hi\""')


def test_mcp_tools_end_to_end(synthetic):
    be, truth = synthetic
    server.set_backend(be)
    start = truth["start"]
    end = (parse_time(start) + timedelta(hours=3)).isoformat()

    async def run():
        async with Client(server.mcp) as c:
            names = {t.name for t in await c.list_tools()}
            assert {"search_logs", "cluster_errors", "error_timeline", "correlate_with_deploys",
                    "compare_windows"} <= names
            r = await c.call_tool("cluster_errors", {"start": start, "end": end, "top": 5})
            assert r.data["lines_analyzed"] > 0 and len(r.data["clusters"]) == 5
            r = await c.call_tool("search_logs", {"query": "timed out", "start": start, "end": end, "limit": 3})
            assert r.data["returned"] <= 3
            inc = truth["incidents"][0]
            r = await c.call_tool("compare_windows", {
                "incident_start": inc["start"], "incident_end": inc["end"],
                "baseline_start": (pd.Timestamp(inc["start"]) - pd.Timedelta(minutes=30)).isoformat(),
                "baseline_end": (pd.Timestamp(inc["start"]) - pd.Timedelta(minutes=5)).isoformat()})
            assert any(t["status"] == "new" for t in r.data["templates"])
            json.dumps(r.data)  # tool output must be JSON-serialisable

    asyncio.run(run())


def test_param_breakdown_recovers_wildcard_values():
    rows = [(T0 + timedelta(seconds=i), "orders", "error", f"call to payments timed out after {900 + i}ms", None)
            for i in range(30)]
    rows += [(T0 + timedelta(seconds=i), "gateway", "error", f"call to orders timed out after {1200 + i}ms", None)
             for i in range(10)]
    c = cluster(mk(rows))[0]
    assert "<*>" in c.template
    assert {(p["service"], p["value"]): p["count"] for p in c.param_breakdown} == \
        {("orders", "payments"): 30, ("gateway", "orders"): 10}
