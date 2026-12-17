FROM python:3.12-slim
RUN pip install --no-cache-dir fastapi uvicorn httpx prometheus-client
COPY *.py /app/
WORKDIR /app
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
