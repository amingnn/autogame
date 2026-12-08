"""AutoGame Hub CLI entry point (daemon / run / status / wake / decide)."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
import time
from pathlib import Path

from hub.config import HubConfig
from hub.network import probe_pc, send_wol
from hub.scheduler import HubScheduler
from hub.server import create_hub_server


def _setup_hub_logging(level: str = "INFO") -> logging.Logger:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
    )
    return logging.getLogger("AutoGameHub")


def _default_config_path() -> Path:
    return Path(__file__).resolve().parent / "config.yaml"


def _cmd_daemon(config: HubConfig, log: logging.Logger) -> int:
    scheduler = HubScheduler(config)
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        log.info(f"[hub] 收到信号 {signum}，准备优雅退出...")
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    server = None
    if config.server.enabled:
        server = create_hub_server(scheduler)
        host, port = server.server_address[:2]
        srv_thread = threading.Thread(
            target=server.serve_forever,
            daemon=True,
            name="hub-http-server",
        )
        srv_thread.start()
        log.info(
            f"[hub] 中枢确认与管理服务已监听 http://{host}:{port} "
            f"(public_base_url={config.server.public_base_url or '未配置'})"
        )

    enabled_jobs = [f"{j.name}({j.cron})" for j in config.jobs if j.enabled]
    log.info(
        f"[hub] 调度守护进程已启动 | 时区={config.timezone} | "
        f"在线策略={config.online_policy.mode} | 已启用计划={enabled_jobs}"
    )

    try:
        while not stop_event.is_set():
            try:
                scheduler.tick(async_dispatch=True)
            except Exception as e:
                log.error(f"[hub] 调度 tick 异常: {e}", exc_info=True)
            stop_event.wait(timeout=15.0)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        log.info("[hub] 中枢调度端已退出")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autogame-hub",
        description="AutoGame 中枢调度端（Linux/NAS Docker 24h 运行）",
    )
    parser.add_argument(
        "--config",
        default=str(_default_config_path()),
        help="中枢配置文件路径（默认 hub/config.yaml）",
    )
    parser.add_argument(
        "--env",
        default=None,
        help="可选 .env 环境变量文件路径",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("daemon", help="常驻运行 Cron 调度循环与在线确认 Web 服务")

    p_run = sub.add_parser("run", help="单次立即触发指定任务计划")
    p_run.add_argument("--job", required=True, help="hub/config.yaml 中的计划名称")
    p_run.add_argument(
        "--allow-online",
        action="store_true",
        default=False,
        help="若 PC 在线也直接触发执行（绝不关机）",
    )
    p_run.add_argument(
        "--skip-idle-wait",
        action="store_true",
        default=False,
        help="配合 --allow-online 跳过 PC 端空闲退避等待",
    )

    sub.add_parser("status", help="探测 PC 当前在线与 Agent 空闲状态")
    sub.add_parser("wake", help="手动向 PC 发送 WOL 魔术包")

    p_dec = sub.add_parser("decide", help="通过 CLI 处理待确认的在线任务决策")
    p_dec.add_argument("decision_id", help="待确认决策 ID")
    p_dec.add_argument(
        "action",
        choices=["run_now", "run_when_idle", "skip"],
        help="run_now=立即执行(不关机), run_when_idle=空闲后执行(不关机), skip=跳过",
    )
    return parser


def _ensure_config_exists(cfg_path: str) -> None:
    import os
    import shutil

    target = Path(cfg_path)
    if target.exists():
        return
    auto_init = os.environ.get("HUB_AUTO_INIT_CONFIG", "").strip().lower()
    if auto_init not in ("1", "true", "yes"):
        return
    example = Path(__file__).resolve().parent / "config.example.yaml"
    if not example.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(example, target)
    print(f"[hub] 首次启动：已自动生成默认配置文件 → {target}", flush=True)


def cli(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    _ensure_config_exists(args.config)
    config = HubConfig.load(cfg_path=args.config, env_path=args.env)
    log = _setup_hub_logging(config.log_level)

    if args.command == "daemon":
        raise SystemExit(_cmd_daemon(config, log))

    if args.command == "status":
        res = probe_pc(config.pc)
        print(
            json.dumps(
                {
                    "pc": config.pc.name,
                    "online": res.online,
                    "agent_ready": res.agent_ready,
                    "method": res.method,
                    "idle_seconds": res.idle_seconds,
                    "busy": res.busy,
                    "detail": res.detail,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.command == "wake":
        send_wol(
            config.pc.mac,
            broadcast=config.pc.broadcast,
            port=config.pc.wol_port,
            count=config.pc.wol_packets,
        )
        return

    scheduler = HubScheduler(config)
    if args.command == "run":
        result = scheduler.dispatch_job(
            args.job,
            allow_online_run=args.allow_online,
            skip_idle_wait=args.skip_idle_wait,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(0 if result.get("status") not in ("error", "wake_timeout", "trigger_failed") else 1)

    if args.command == "decide":
        ok, msg = scheduler.resolve_decision(
            args.decision_id,
            args.action,
            authorized=True,
        )
        print(msg)
        raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    cli()
