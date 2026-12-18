# LogLens MCP

An MCP server (Python, [FastMCP](https://gofastmcp.com)) that gives AI clients
log-analysis tools for microservices. Logs can come from Loki, from Elasticsearch/OpenSearch,
or from JSONL files.

| tool | what it returns |
|---|---|
| `search_logs` | matching lines (newest first) with trace ids, plus the total match count |
| `cluster_errors` | Drain3 templates ranked by count × burstiness, with services, first/last seen, sample, trace ids, a 12-bucket sparkline, and **what each `<*>` wildcard actually was, per service** |
| `error_timeline` | errors per service per bucket, plus spike buckets (> median + 5 robust SD) |
| `correlate_with_deploys` | for each deploy: error rate before vs after (exact Poisson test, BH-adjusted), templates first seen after the deploy, and downstream services whose error rate jumped |
| `compare_windows` | template-level diff of incident vs baseline window: new / gone / up / down, with q-values |
| `list_services` | services present in the backend |

Tool descriptions spell out a triage order (timeline → clusters → deploys → compare → search),
so an agent knows which tool to call first.

## Design notes

- **Masking before Drain3.** UUIDs, IPs, long hex ids, timestamps and numbers are masked first, so
  `db timeout after 3000ms (order 7f3a…)` and `… 5000ms (order 91bc…)` end up in one cluster.
- **Wildcard breakdown.** Drain3 merges `call to payments timed out` and `call to orders timed out`
  into `call to <*> timed out`, which loses *which* service was blamed. Each cluster therefore
  reports `param_breakdown`, e.g. `[{service: orders, value: payments, count: 812}, …]`.
  This was found while building TriageAgent: without it, the agent blamed the loudest caller
  instead of the failing callee.
- **Statistics instead of thresholds.** Deploy correlation and window diffs use exact conditional
  Poisson tests on counts, normalised for window length, with Benjamini-Hochberg across deploys/templates.
- **Bounded output.** Every tool trims messages and caps list sizes, so a single call can't flood the client's context.

## Run it

```bash
pip install -e ".[dev]"
python -m loglens.synth data --hours 24            # SYNTHETIC logs + deploys + incidents.json (ground truth)
LOGLENS_BACKEND=file LOGLENS_LOG_FILE=data/logs.jsonl LOGLENS_DEPLOY_FILE=data/deploys.jsonl loglens-mcp
loglens-mcp --http --port 8765                     # streamable HTTP at /mcp
pytest
```

Claude Code: `claude mcp add loglens -- loglens-mcp` (add `-e LOGLENS_BACKEND=loki -e LOKI_URL=…`).
Claude Desktop (`claude_desktop_config.json`):

```json
{ "mcpServers": { "loglens": { "command": "loglens-mcp",
    "env": { "LOGLENS_BACKEND": "loki", "LOKI_URL": "http://localhost:3100" } } } }
```

### Demo stack (real services, real faults)

`demo/` contains five small FastAPI services (gateway → orders → {inventory, payments}; payments →
notifications). They log JSON to stdout and expose Prometheus metrics. A load generator and Promtail
→ Loki complete the stack:

```bash
cd demo && docker compose up -d --build
curl -XPOST localhost:8003/chaos -H 'content-type: application/json' -d '{"fault":"db_pool_exhausted","seconds":300}'
./deploy_marker.sh payments payments-v1.5.0 "new PSP client"     # deploy event for correlate_with_deploys
LOGLENS_BACKEND=loki LOKI_URL=http://localhost:3100 loglens-mcp --http
```

Faults: `db_pool_exhausted`, `dependency_timeout`, `bad_config`, `cpu_saturation`, `slow`, `oom`.

## Benchmark

`python bench.py data/bench --hours 24` was run once on a laptop (Intel mobile CPU, family 6 model 142; Python 3.15) against
**synthetic** logs from `loglens.synth`. These numbers describe the tools, not a production system.

| | |
|---|---|
| log lines in range | 1,535,985 |
| `cluster_errors` over all error/warn lines (99,827) | 6.0 s |
| `error_timeline` / `compare_windows` / `search_logs` | 0.3 s / 0.6 s / 1.4 s |
| `correlate_with_deploys`: deploy-caused incidents flagged | 5/5, 0 false positives |
| injected root-cause template in top-10 clusters | 7/8 incidents |
| JSONL load (file backend only) | 18 s |

## Backends

| `LOGLENS_BACKEND` | config | notes |
|---|---|---|
| `file` | `LOGLENS_LOG_FILE`, `LOGLENS_DEPLOY_FILE` | JSONL; pandas in memory |
| `loki` | `LOKI_URL`, optional `LOGLENS_DEPLOY_FILE` | LogQL `query_range`, paginated; expects `service`/`level` labels; deploys from `{job="deploys"}` |
| `elasticsearch` | `ES_URL`, `ES_INDEX`, `ES_API_KEY`, `LOGLENS_ES_FIELDS` | ECS field names by default; point-in-time + `search_after` paging |

The Loki and Elasticsearch backends are written against their documented HTTP APIs and covered by
query-builder tests, but they have **not yet been run against live clusters**. Run `demo/` to check them end to end.

## Design decisions

The key design decisions, with their context and trade-offs, are recorded as [architecture decision records](docs/adr/).
