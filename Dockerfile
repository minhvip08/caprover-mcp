FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    MCP_TRANSPORT=http \
    CAPROVER_MCP_STATE_DIR=/data

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# /data holds the CapRover token cache and config backups; mount it as a persistent volume
RUN useradd --system --uid 1001 app && mkdir -p /data && chown app:app /data && chmod 700 /data
COPY --chown=app:app caprover_mcp ./caprover_mcp
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health', timeout=4)"]
CMD ["python", "-m", "caprover_mcp"]
