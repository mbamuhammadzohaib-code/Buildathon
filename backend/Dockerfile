FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HISAAB_HOST=0.0.0.0 \
    HISAAB_DATABASE_PATH=/data/hisaab.sqlite3

WORKDIR /app
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt \
    && groupadd --gid 10001 hisaab \
    && useradd --uid 10001 --gid 10001 --no-create-home hisaab \
    && install -d -o hisaab -g hisaab /data

COPY backend/ /app/backend/
COPY --chmod=755 scripts/start-backend.sh /app/scripts/start-backend.sh

USER hisaab
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD ["python", "-c", "import os, urllib.request; port = os.getenv('PORT') or os.getenv('HISAAB_PORT') or '8000'; urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=2).close()"]
CMD ["/app/scripts/start-backend.sh"]
