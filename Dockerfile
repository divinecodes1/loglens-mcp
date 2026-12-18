FROM python:3.12-slim

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONUNBUFFERED=1 \
    LOGLENS_BACKEND=file \
    LOGLENS_LOG_FILE=/app/data/logs.jsonl \
    LOGLENS_DEPLOY_FILE=/app/data/deploys.jsonl \
    PORT=8765

RUN useradd --create-home --uid 1000 app
WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install .

# Synthetic demo data: 6 hours from 2026-12-01 00:00 UTC, ~110k lines, 4 injected incidents.
# Sized for a 512 MB instance; every file is generated, nothing is real.
RUN python -c "from loglens.synth import generate; generate('/app/data', hours=6, n_incidents=4, seed=11, rate_scale=0.3)" \
 && chown -R app:app /app/data

USER app
EXPOSE 8765
CMD ["sh", "-c", "loglens-mcp --http --host 0.0.0.0 --port ${PORT}"]
