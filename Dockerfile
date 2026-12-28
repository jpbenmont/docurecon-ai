# syntax=docker/dockerfile:1.6

# Stage 1: build Python virtual environment
FROM python:3.12-slim AS builder

WORKDIR /build
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Stage 2: minimal non-root runtime
FROM python:3.12-slim AS runtime

WORKDIR /app
RUN groupadd -g 10001 appgroup && \
    useradd -u 10001 -g appgroup -s /bin/false appuser

COPY --from=builder --chown=appuser:appgroup /opt/venv /opt/venv
COPY --chown=appuser:appgroup app.py ./
COPY --chown=appuser:appgroup engine ./engine
COPY --chown=appuser:appgroup scripts ./scripts
COPY --chown=appuser:appgroup static ./static
COPY --chown=appuser:appgroup data ./data
COPY --chown=appuser:appgroup models ./models
COPY --chown=appuser:appgroup sample_docs ./sample_docs

ENV PATH="/opt/venv/bin:$PATH" \
    HOST="0.0.0.0" \
    PORT="8001" \
    PYTHONUNBUFFERED="1"

USER appuser
EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/api/health').read()"

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "1", "--proxy-headers"]
