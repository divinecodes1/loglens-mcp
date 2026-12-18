"""LogLens MCP server.

  loglens-mcp                          # stdio (Claude Desktop / Claude Code / any MCP client)
  loglens-mcp --http --port 8765       # streamable HTTP at http://localhost:8765/mcp

Backend selection: LOGLENS_BACKEND=file|loki|elasticsearch (see backends/__init__.py).
"""

from __future__ import annotations

import argparse
from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from . import analysis
from .backends import LogBackend, get_backend
from .models import parse_time

mcp = FastMCP(
    "loglens",
    instructions=(
        "Log analysis tools for microservices. Typical triage flow: error_timeline to find when errors "
        "spiked -> cluster_errors on that window to see which error patterns dominate -> "
        "correlate_with_deploys to check whether a deploy preceded it -> compare_windows (incident vs. a "
        "normal window) to isolate what is new -> search_logs for concrete lines / trace ids. "
        "Times accept ISO-8601 or relative values like '-30m', '-2h', 'now'."
    ),
)

_backend: LogBackend | None = None

Time = Annotated[str, Field(description="ISO-8601 timestamp or relative time such as '-30m', '-2h', 'now'")]
Services = Annotated[list[str] | None, Field(description="Restrict to these services; omit for all")]
Levels = Annotated[list[Literal["debug", "info", "warn", "error", "fatal"]] | None,
                   Field(description="Log levels to include")]


def backend() -> LogBackend:
    global _backend
    if _backend is None:
        _backend = get_backend()
    return _backend


def set_backend(be: LogBackend) -> None:
    global _backend
    _backend = be


@mcp.tool
def list_services() -> dict:
    """List the services that have logs in the backend."""
    return {"services": backend().services()}


@mcp.tool
def search_logs(
    query: Annotated[str | None, Field(description="Case-insensitive substring to match in the message")] = None,
    start: Time = "-1h",
    end: Time = "now",
    services: Services = None,
    levels: Levels = None,
    limit: Annotated[int, Field(ge=1, le=500)] = 50,
) -> dict:
    """Find individual log lines (newest first). Use for concrete examples and trace ids once you know what to look for."""
    return analysis.search_logs(backend(), parse_time(start), parse_time(end), query=query, services=services,
                                levels=levels, limit=limit)


@mcp.tool
def cluster_errors(
    start: Time = "-1h",
    end: Time = "now",
    services: Services = None,
    levels: Levels = None,
    top: Annotated[int, Field(ge=1, le=100)] = 15,
) -> dict:
    """Group error/warn lines into templates with Drain3 and rank them by count x burstiness.

    Returns, per cluster: template, count, services, first/last seen, a sample line, trace ids and a
    12-bucket sparkline. Start here to turn thousands of lines into a handful of distinct problems."""
    return analysis.cluster_errors(backend(), parse_time(start), parse_time(end), services=services,
                                   levels=levels, top=top)


@mcp.tool
def error_timeline(
    start: Time = "-1h",
    end: Time = "now",
    bucket: Annotated[str, Field(description="pandas offset alias, e.g. '30s', '1min', '5min'")] = "1min",
    services: Services = None,
    levels: Levels = None,
) -> dict:
    """Error counts per service per time bucket, plus spike buckets (> median + 5 robust SD)."""
    return analysis.error_timeline(backend(), parse_time(start), parse_time(end), bucket=bucket,
                                   services=services, levels=levels)


@mcp.tool
def correlate_with_deploys(
    start: Time = "-6h",
    end: Time = "now",
    window_minutes: Annotated[int, Field(ge=1, le=240)] = 15,
    services: Services = None,
) -> dict:
    """For each deploy in range, compare the deployed service's error rate before vs after (exact Poisson
    test, BH-adjusted), list error templates that first appear after it, and flag downstream services whose
    error rate jumped. Deploys are ranked by suspicion score."""
    return analysis.correlate_with_deploys(backend(), parse_time(start), parse_time(end),
                                           window_minutes=window_minutes, services=services)


@mcp.tool
def compare_windows(
    incident_start: Time,
    incident_end: Time,
    baseline_start: Time,
    baseline_end: Time,
    services: Services = None,
    levels: Levels = None,
    top: Annotated[int, Field(ge=1, le=100)] = 20,
) -> dict:
    """Diff two time windows at the error-template level: which templates are new, gone, or significantly
    more/less frequent in the incident window (window B) than in the baseline window (window A)."""
    return analysis.compare_windows(backend(), parse_time(baseline_start), parse_time(baseline_end),
                                    parse_time(incident_start), parse_time(incident_end), services=services,
                                    levels=levels, top=top)


def main(argv=None):
    p = argparse.ArgumentParser(prog="loglens-mcp")
    p.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    a = p.parse_args(argv)
    if a.http:
        from . import web

        web.register(mcp, backend)
        mcp.run(transport="http", host=a.host, port=a.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
