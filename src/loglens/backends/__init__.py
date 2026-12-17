"""Log backends. Choose with LOGLENS_BACKEND = file | loki | elasticsearch."""

from __future__ import annotations

import os

from .base import LogBackend


def get_backend() -> LogBackend:
    kind = os.getenv("LOGLENS_BACKEND", "file").lower()
    if kind == "file":
        from .file import FileBackend
        return FileBackend(os.getenv("LOGLENS_LOG_FILE", "data/logs.jsonl"),
                           os.getenv("LOGLENS_DEPLOY_FILE", "data/deploys.jsonl"))
    if kind == "loki":
        from .loki import LokiBackend
        return LokiBackend(os.getenv("LOKI_URL", "http://localhost:3100"),
                           deploy_file=os.getenv("LOGLENS_DEPLOY_FILE"))
    if kind in ("elasticsearch", "es"):
        from .elasticsearch import ElasticsearchBackend
        return ElasticsearchBackend(os.getenv("ES_URL", "http://localhost:9200"),
                                    index=os.getenv("ES_INDEX", "logs-*"),
                                    deploy_index=os.getenv("ES_DEPLOY_INDEX", "deploys"),
                                    api_key=os.getenv("ES_API_KEY"))
    raise ValueError(f"unknown LOGLENS_BACKEND {kind!r}")


__all__ = ["LogBackend", "get_backend"]
