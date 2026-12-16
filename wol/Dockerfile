FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    WOL_LISTEN_HOST=0.0.0.0 \
    WOL_LISTEN_PORT=8090 \
    WOL_DATA_DIR=/app/data

WORKDIR /app

COPY __init__.py wake.py probe.py store.py service.py http_api.py server.py ./wol/
COPY static ./wol/static

RUN mkdir -p /app/data

EXPOSE 8090
VOLUME ["/app/data"]

CMD ["python", "-u", "-m", "wol.server"]
