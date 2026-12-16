# syntax=docker/dockerfile:1.7
# --- build stage: compile dependencies into a self-contained virtualenv ------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /build
COPY requirements.txt ./
RUN pip install --require-hashes=false -r requirements.txt

# --- runtime stage: no compiler, no pip cache, non-root ---------------------
FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.title="agent-service" \
      org.opencontainers.image.description="SRE practice workload: golden signals, SLOs, error budgets" \
      org.opencontainers.image.source="https://github.com/ahmed15-apt/agent-service" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    PATH="/opt/venv/bin:${PATH}" \
    SERVICE_VERSION=0.1.0

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app ./app

# Fixed, unprivileged UID/GID: Kyverno's require-nonroot policy checks that the
# image does not run as 0, and a stable UID keeps fsGroup behaviour predictable.
USER 10001:10001

EXPOSE 8080

# No curl in the image: use the interpreter that is already there.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).status == 200 else 1)"]

# One process per container. Scale with replicas, not workers: each replica
# exposes its own /metrics and Prometheus scrapes every pod.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "*"]
