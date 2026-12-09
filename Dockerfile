FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PMC_PORT=8088 \
    PMC_DATA_DIR=/app/pmc_agent_demo/data

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY pmc_agent_demo /app/pmc_agent_demo

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/pmc_agent_demo/data \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8088

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PMC_PORT', '8088'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=3)"

CMD ["sh", "-c", "uvicorn pmc_agent_demo.server:app --host 0.0.0.0 --port ${PMC_PORT:-8088}"]
