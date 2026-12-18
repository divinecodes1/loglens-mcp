"""Plain HTTP routes served next to the MCP endpoint in --http mode: a landing page and a health check."""

from __future__ import annotations

import html
import os

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>LogLens MCP</title>
<style>
body{{margin:0;font:16px/1.6 system-ui,sans-serif;background:#fff;color:#0b1220}}
main{{max-width:760px;margin:0 auto;padding:48px 16px}}
h1{{font-size:36px;line-height:1.1;margin:0 0 8px}}
p,li{{color:#3d475a}} code,pre{{font:14px ui-monospace,monospace;background:#f3f5f9;border-radius:6px}}
code{{padding:1px 5px}} pre{{padding:14px;overflow-x:auto}} a{{color:#1f4fff}}
.note{{border-left:3px solid #1f4fff;padding:8px 14px;background:#f3f5f9}}
@media(prefers-color-scheme:dark){{body{{background:#0a0f1a;color:#eef2f8}}p,li{{color:#a9b3c6}}code,pre,.note{{background:#141c2e}}}}
</style></head><body><main>
<h1>LogLens MCP</h1>
<p>An MCP server with log-analysis tools for microservices. This is a live demo; the MCP endpoint is
<code>{base}/mcp</code> (streamable HTTP).</p>
<div class="note"><p>{note}</p></div>
<h2>Connect</h2>
<pre>claude mcp add --transport http loglens {base}/mcp</pre>
<p>Then ask, for example: <em>"Using loglens, find when errors spiked between {ex_start} and {ex_end}
and which error patterns dominate."</em></p>
<h2>Tools</h2>
<ul>
<li><code>error_timeline</code>: errors per service per bucket, with spike buckets</li>
<li><code>cluster_errors</code>: Drain3 templates ranked by count and burstiness, with wildcard values per service</li>
<li><code>correlate_with_deploys</code>: error rate before vs after each deploy (exact Poisson test, BH-adjusted)</li>
<li><code>compare_windows</code>: template-level diff of an incident window against a baseline</li>
<li><code>search_logs</code>, <code>list_services</code></li>
</ul>
<p>Source and docs: <a href="https://github.com/divinecodes1/loglens-mcp">github.com/divinecodes1/loglens-mcp</a></p>
</main></body></html>"""


def register(mcp, backend) -> None:
    @mcp.custom_route("/", methods=["GET"], include_in_schema=False)
    async def landing(request: Request) -> HTMLResponse:
        base = str(request.base_url).rstrip("/")
        if request.headers.get("x-forwarded-proto") == "https":
            base = base.replace("http://", "https://", 1)
        note = os.getenv("LOGLENS_DEMO_NOTE", "Backend: " + os.getenv("LOGLENS_BACKEND", "file"))
        return HTMLResponse(_PAGE.format(
            base=html.escape(base), note=html.escape(note),
            ex_start=html.escape(os.getenv("LOGLENS_DEMO_START", "-2h")),
            ex_end=html.escape(os.getenv("LOGLENS_DEMO_END", "now"))))

    @mcp.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "services": len(backend().services())})
