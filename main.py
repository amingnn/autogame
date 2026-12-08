from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import platform
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import uvicorn

from core.common import Config
from core.logger import configure_logging, mlog
from core.notify import Notifier, configure_notify
from core.preflight import run_preflight_sync
from core.scheduler import Scheduler, reset_session_report
from webhook import create_app


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if platform.system() == "Windows":
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


@contextmanager
def acquire_instance_lock(lock_path: Path) -> Iterator[bool]:
    """Cross-platform single-instance lock file with stale PID recovery."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.exists():
        try:
            data = json.loads(lock_path.read_text(encoding="utf-8"))
            existing_pid = int(data.get("pid", 0))
            if existing_pid and existing_pid != os.getpid() and _is_pid_alive(existing_pid):
                yield False
                return
        except Exception:
            pass
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass

    payload = json.dumps(
        {"pid": os.getpid(), "started_at": datetime.now(tz=timezone.utc).isoformat()},
        ensure_ascii=False,
    )
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
    except FileExistsError:
        yield False
        return

    try:
        yield True
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autogame",
        description="AutoGame PC 执行端（支持防打扰状态机、关机锁与异常熔断）",
    )
    parser.add_argument(
        "--auto-shutdown",
        action="store_true",
        default=False,
        help="允许任务正常完成且全程无人工介入后执行自动关机（仅应由中枢 WOL 唤醒传入）",
    )
    parser.add_argument(
        "--source",
        default="manual",
        choices=["manual", "hub_wol", "hub_online", "hub_online_approved"],
        help="触发来源标记（默认 manual）",
    )
    parser.add_argument(
        "--tasks",
        default="",
        help="仅执行指定任务（逗号分隔，例如 maa,maaend）；留空则执行全部已启用任务",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="强制执行，忽略任务冷却时间",
    )
    parser.add_argument(
        "--no-sync",
        action="store_true",
        default=False,
        help="跳过启动前 git pull / 外部配置同步（已由 PC Agent 同步时传入）",
    )
    parser.add_argument(
        "--no-idle-wait",
        action="store_true",
        default=False,
        help="跳过启动前空闲退避等待（如人工在手机确认立即执行或本地调试）",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="指定配置文件路径（默认项目根目录 config.yaml）",
    )
    return parser


async def run_session(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config) if args.config else None
    config = Config.load(cfg_path=cfg_path)
    configure_logging(config.log_dir, level=config.system.log_level, show_header=True)
    configure_notify(config.log_dir)
    reset_session_report()

    # 1. 配置/代码同步（直接运行 main.py 且未传 --no-sync 时执行）
    if not args.no_sync and config.sync.enabled:
        sync_res = run_preflight_sync(config.sync, config.root, config.cfg_path)
        if not sync_res.ok and config.sync.fail_behavior == "fuse":
            notifier = Notifier.from_config(config.resolved_notify_config())
            notifier.send_alert(
                "⚠️ AutoGame 启动前同步失败（已熔断）",
                f"触发来源: {args.source}\n失败详情: {sync_res.message}\n已中止执行且取消自动关机。",
                level="error",
            )
            return 2
        if sync_res.code_changed:
            mlog.info("[sync] 检测到代码更新，使用最新代码重新拉起执行会话...")
            cmd = [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:], "--no-sync"]
            return subprocess.call(cmd, cwd=str(config.root))
        if sync_res.config_changed:
            mlog.info("[sync] 外部配置已更新，重新加载配置...")
            config = Config.load(cfg_path=config.cfg_path)
            configure_logging(config.log_dir, level=config.system.log_level, show_header=False)
            configure_notify(config.log_dir)

    with acquire_instance_lock(config.lock_path) as acquired:
        if not acquired:
            mlog.warning(f"检测到已有 AutoGame 实例运行中（锁文件: {config.lock_path}），本次退出")
            return 1

        selected_tasks = (
            [t.strip() for t in args.tasks.split(",") if t.strip()]
            if args.tasks
            else None
        )
        mlog.info(
            f"配置加载完成 | Webhook 端口: {config.system.webhook_port} | "
            f"source={args.source} | auto_shutdown={args.auto_shutdown}"
        )

        scheduler = Scheduler(
            config,
            auto_shutdown=args.auto_shutdown,
            trigger_source=args.source,
            selected_tasks=selected_tasks,
            force=args.force,
            skip_idle_wait=args.no_idle_wait,
        )
        stop_event = asyncio.Event()
        scheduler.bind_stop_event(stop_event)

        # 2. 防打扰空闲退避 + 前置更新检查钩子
        preflight_ok = await scheduler.run_preflight()
        if not preflight_ok:
            await scheduler.await_shutdown_guard()
            return 2

        # 3. 启动本地 Webhook + 任务扫描 + 人工介入监听 + 超时看门狗
        app = create_app(scheduler)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="0.0.0.0",
                port=config.system.webhook_port,
                log_level=config.system.log_level.lower(),
                # 在 asyncio 并发任务中运行，不能独占事件循环
                loop="none",
            )
        )

        server_task = asyncio.create_task(server.serve())
        poll_task = asyncio.create_task(scheduler.poll_loop())
        watchdog_task = asyncio.create_task(scheduler.timeout_watchdog())
        human_guard_task = asyncio.create_task(scheduler.human_input_watchdog(stop_event))
        stop_task = asyncio.create_task(stop_event.wait())

        done, pending = await asyncio.wait(
            {server_task, watchdog_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        if stop_task in done or watchdog_task in done:
            mlog.info("调度器请求退出，正在停止 Webhook 服务...")
            server.should_exit = True
            stop_event.set()

        for task in pending:
            task.cancel()
        human_guard_task.cancel()

        await asyncio.gather(
            server_task,
            poll_task,
            watchdog_task,
            human_guard_task,
            stop_task,
            return_exceptions=True,
        )

        # 4. 若已下发 Windows 关机倒计时，在倒计时期间继续守护，检测到人工介入立即 shutdown /a
        await scheduler.await_shutdown_guard()
        return 2 if scheduler.fuse_tripped else 0


async def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return await run_session(args)


def cli() -> None:
    raise SystemExit(asyncio.run(main()))


if __name__ == "__main__":
    cli()
