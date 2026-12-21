FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AIJIA_HOST=0.0.0.0 \
    AIJIA_PORT=8787 \
    AIJIA_DATA_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home --home-dir /app aijia \
    && mkdir -p /data \
    && chown aijia:aijia /data \
    && chmod 700 /data

WORKDIR /app
COPY --chown=aijia:aijia server.py ./
COPY --chown=aijia:aijia aijia ./aijia
COPY --chown=aijia:aijia static ./static

USER aijia
VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=4s --start-period=8s --retries=3 \
    CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=3)"]

CMD ["python3", "server.py"]
