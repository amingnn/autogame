FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    WOL_LISTEN_HOST=0.0.0.0 \
    WOL_LISTEN_PORT=28864 \
    WOL_DATA_DIR=/app/data \
    WOL_SERVER_CHAN_ENABLED=true \
    WOL_RADAR_INTERVAL_MINUTES=30 \
    WOL_ARKNIGHTS_CHANNEL=official \
    WOL_ENDFIELD_CHANNEL=1 \
    WOL_ENDFIELD_SUB_CHANNEL=1

WORKDIR /app

COPY __init__.py wake.py probe.py store.py shadow_store.py hub_notify.py update_radar.py service.py http_api.py server.py ./wol/
COPY static ./wol/static

RUN mkdir -p /app/data

EXPOSE 28864
VOLUME ["/app/data"]

CMD ["python", "-u", "-m", "wol.server"]
