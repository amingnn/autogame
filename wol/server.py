"""NAS 端极简 Wake-on-LAN 定时唤醒与网页管理服务入口（仅依赖 Python 标准库）。"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from pathlib import Path

# 同时支持 `python -m wol.server` 与直接运行 `python wol/server.py`。
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from wol.http_api import STATIC_DIR, create_http_server
from wol.service import POWER_ACTION_LABELS, WolService
from wol.store import (
    DEFAULT_SHUTDOWN_VERIFY_SECONDS,
    DEFAULT_WAKE_VERIFY_SECONDS,
    MAX_HISTORY_ITEMS,
    WolStateStore,
    compute_next_wake_at,
    resolve_timezone,
)

__all__ = [
    "DEFAULT_SHUTDOWN_VERIFY_SECONDS",
    "DEFAULT_WAKE_VERIFY_SECONDS",
    "MAX_HISTORY_ITEMS",
    "POWER_ACTION_LABELS",
    "STATIC_DIR",
    "WolService",
    "WolStateStore",
    "build_service_from_env",
    "compute_next_wake_at",
    "create_http_server",
    "main",
    "resolve_timezone",
]

logger = logging.getLogger("autogame.wol")


def build_service_from_env(data_dir: Path | None = None) -> WolService:
    """从环境变量构建默认 WOL 服务实例。"""

    resolved_data = data_dir or Path(os.environ.get("WOL_DATA_DIR") or (PROJECT_ROOT / "data" / "wol"))
    config_path = Path(os.environ.get("WOL_CONFIG_PATH") or (resolved_data / "wol-config.json"))
    store = WolStateStore(config_path)
    return WolService(store, token=os.environ.get("WOL_TOKEN", ""))


def main(argv: list[str] | None = None) -> None:
    """启动 NAS 端 WOL HTTP 服务与定时唤醒后台线程。"""

    parser = argparse.ArgumentParser(description="AutoGame NAS WOL 定时唤醒服务")
    parser.add_argument("--host", default=os.environ.get("WOL_LISTEN_HOST", "0.0.0.0"))
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("WOL_LISTEN_PORT", "8090")),
    )
    parser.add_argument("--data-dir", default=os.environ.get("WOL_DATA_DIR", ""))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=os.environ.get("WOL_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )

    service = build_service_from_env(Path(args.data_dir) if args.data_dir else None)
    service.start_scheduler()
    server = create_http_server(service, host=args.host, port=args.port)

    def handle_signal(signum: int, _frame: object) -> None:
        logger.info("收到退出信号 %s，正在停止 WOL 服务", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_signal)
        except ValueError:
            pass

    logger.info("AutoGame WOL 服务已启动：http://%s:%s (timezone=%s)", args.host, args.port, service.tz_name)
    try:
        server.serve_forever()
    finally:
        service.stop_scheduler()
        server.server_close()


if __name__ == "__main__":
    main()
