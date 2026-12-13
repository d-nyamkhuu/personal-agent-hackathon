# DarkCancelBench "world" for self-contained Harbor tasks: all 50 sites, the Primitive email mock, the
# user-chat MCP (approvals + final report) and the grader, in one container per trial.
# Build (from benchmark/):  docker build -f world/Dockerfile -t darkcancel-world:1 .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    BENCH_DB_PATH=/var/lib/darkcancel/bench.db DARKCANCEL_PRIMITIVE_RELAY=0
RUN pip install --no-cache-dir -q "fastapi>=0.115.0" "uvicorn>=0.32.0" "python-multipart>=0.0.12" \
      "httpx>=0.27.0" "pydantic>=2.9.0"
WORKDIR /opt/darkcancel
COPY server/ /opt/darkcancel/server/
COPY world/grade.py /usr/local/bin/darkcancel-grade
RUN chmod +x /usr/local/bin/darkcancel-grade && mkdir -p /var/lib/darkcancel /export
EXPOSE 80
CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "80", "--log-level", "warning"]
