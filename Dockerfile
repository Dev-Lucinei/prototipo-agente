# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KODAMA_HOME=/data

RUN groupadd --system kodama \
    && useradd --system --gid kodama --home-dir /data --shell /usr/sbin/nologin kodama

WORKDIR /app
COPY prototype_agent/ ./prototype_agent/
COPY scripts/ ./scripts/
COPY home/ /app/home/
COPY run.py ./

RUN mkdir -p /data && chown -R kodama:kodama /data /app

USER kodama
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=2)"

ENTRYPOINT ["python3", "run.py"]
CMD ["--home", "/data", "serve", "--host", "127.0.0.1", "--port", "8765"]
