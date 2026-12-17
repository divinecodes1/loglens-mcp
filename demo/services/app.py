"""One small FastAPI service, configured by environment, used for all 5 demo services.

  SERVICE=orders DOWNSTREAM=inventory=http://inventory:8000/reserve,payments=http://payments:8000/charge

Logs are single-line JSON on stdout (Promtail/Alloy ships them to Loki). Prometheus metrics at /metrics.
Faults can be injected at startup (FAULT=...) or at runtime:
  curl -XPOST localhost:8001/chaos -d '{"fault":"db_pool_exhausted","seconds":300}' -H 'content-type: application/json'
Faults: db_pool_exhausted | dependency_timeout | bad_config | cpu_saturation | slow | oom
(Under Kubernetes, TriageAgent's experiments use Chaos Mesh instead; these app-level faults cover
failure modes Chaos Mesh can't produce, like a bad config value.)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import sys
import time
import uuid

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel

SERVICE = os.getenv("SERVICE", "svc")
VERSION = os.getenv("VERSION", "1.0.0")
DOWNSTREAM = dict(kv.split("=", 1) for kv in os.getenv("DOWNSTREAM", "").split(",") if "=" in kv)

REQS = Counter("http_requests_total", "requests", ["service", "route", "code"])
LAT = Histogram("http_request_duration_seconds", "latency", ["service", "route"],
                buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10))
DOWN_ERR = Counter("downstream_errors_total", "downstream call failures", ["service", "target"])


class JsonFormatter(logging.Formatter):
    def format(self, rec: logging.LogRecord) -> str:
        return json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(rec.created)) + f".{int(rec.msecs):03d}Z",
                           "service": SERVICE, "version": VERSION, "level": rec.levelname.lower().replace("warning", "warn"),
                           "msg": rec.getMessage(), "trace_id": getattr(rec, "trace_id", None)})


h = logging.StreamHandler(sys.stdout)
h.setFormatter(JsonFormatter())
log = logging.getLogger(SERVICE)
log.addHandler(h)
log.setLevel(logging.INFO)

app = FastAPI()
client = httpx.AsyncClient(timeout=2.0)
fault = {"name": os.getenv("FAULT", ""), "until": float("inf") if os.getenv("FAULT") else 0.0}
_leak: list[bytes] = []


def active(name: str) -> bool:
    return fault["name"] == name and time.time() < fault["until"]


class Chaos(BaseModel):
    fault: str
    seconds: float = 300


@app.post("/chaos")
def chaos(c: Chaos):
    fault.update(name=c.fault, until=time.time() + c.seconds)
    log.warning(f"chaos fault {c.fault} enabled for {c.seconds:.0f}s")
    return {"ok": True}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/healthz")
def healthz():
    return {"ok": True}


async def handle(route: str, request: Request) -> Response:
    trace = request.headers.get("x-trace-id") or uuid.uuid4().hex
    extra = {"trace_id": trace}
    t0 = time.perf_counter()
    code = 200
    try:
        if active("bad_config"):
            log.error("config key 'provider.url' missing, falling back to null", extra=extra)
            log.error(f"NullPointerException at ProviderClient.call(ProviderClient.java:{random.randint(80, 140)})",
                      extra=extra)
            code = 500
            return JSONResponse({"error": "internal"}, status_code=500)
        if active("db_pool_exhausted") and random.random() < 0.7:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            log.error(f"db connection pool exhausted (active=20, max=20, waiters={random.randint(5, 80)})", extra=extra)
            code = 503
            return JSONResponse({"error": "db unavailable"}, status_code=503)
        if active("dependency_timeout") and random.random() < 0.6:
            await asyncio.sleep(1.5)
            log.error(f"upstream redis-0:6379 timed out after {random.randint(1500, 1600)}ms", extra=extra)
            code = 504
            return JSONResponse({"error": "cache timeout"}, status_code=504)
        if active("cpu_saturation"):
            end = time.perf_counter() + random.uniform(0.2, 0.6)
            while time.perf_counter() < end:
                pass
            log.warning(f"event loop lag {random.randint(500, 1500)}ms exceeds 500ms threshold", extra=extra)
        if active("slow"):
            await asyncio.sleep(random.uniform(0.5, 1.5))
        if active("oom"):
            _leak.append(b"x" * 20_000_000)
            if len(_leak) > 20:
                log.error("java.lang.OutOfMemoryError: Java heap space", extra=extra)
                os._exit(137)

        for name, url in DOWNSTREAM.items():
            try:
                r = await client.post(url, headers={"x-trace-id": trace})
                if r.status_code >= 500:
                    DOWN_ERR.labels(SERVICE, name).inc()
                    log.error(f"upstream {name} returned {r.status_code} after {int((time.perf_counter() - t0) * 1000)}ms "
                              f"(req {trace[:12]})", extra=extra)
                    code = 502
                    return JSONResponse({"error": f"{name} failed"}, status_code=502)
            except httpx.TimeoutException:
                DOWN_ERR.labels(SERVICE, name).inc()
                log.error(f"call to {name} timed out after 2000ms (req {trace[:12]})", extra=extra)
                code = 504
                return JSONResponse({"error": f"{name} timeout"}, status_code=504)
            except httpx.TransportError as exc:  # pod down / connection refused / DNS
                DOWN_ERR.labels(SERVICE, name).inc()
                log.error(f"call to {name} failed: {type(exc).__name__} (req {trace[:12]})", extra=extra)
                code = 502
                return JSONResponse({"error": f"{name} unreachable"}, status_code=502)
        log.info(f"{request.method} /{route} {code} {int((time.perf_counter() - t0) * 1000)}ms", extra=extra)
        return JSONResponse({"ok": True, "service": SERVICE})
    finally:
        REQS.labels(SERVICE, route, str(code)).inc()
        LAT.labels(SERVICE, route).observe(time.perf_counter() - t0)


@app.api_route("/{route:path}", methods=["GET", "POST"])
async def any_route(route: str, request: Request):
    return await handle(route, request)
