"""AutoGame 启动入口。"""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
from pathlib import Path

from autogame.config import Config
from autogame.logger import configure_logging, mlog


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析桌面、自动化与轻量后台 Agent 启动参数。"""

    parser = argparse.ArgumentParser(description="AutoGame 自动化任务程序")
    parser.add_argument(
        "-a",
        "--automation",
        action="store_true",
        help="以无界面自动化模式运行",
    )
    parser.add_argument(
        "--agent",
        action="store_true",
        help="以轻量后台 Agent 常驻模式运行（不启动桌面窗口）",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="与 --agent 一起使用，禁用系统托盘图标",
    )
    parser.add_argument(
        "-s",
        "--server-chan",
        action="store_true",
        help="自动化模式下推送本次报告到 Server 酱",
    )
    parser.add_argument(
        "--completion-action-once",
        choices=("none", "sleep", "hibernate", "shutdown"),
        help="仅本次自动化使用指定的完成后动作，不修改默认配置",
    )
    parser.add_argument(
        "--config-override",
        type=Path,
        help="在当前配置上应用指定 YAML 配置复写",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """根据启动参数进入桌面模式、自动化模式或后台 Agent 模式。"""

    arguments = _parse_args(argv)
    if arguments.agent and arguments.automation:
        raise SystemExit("--agent 不能与 -a/--automation 同时使用")
    if arguments.no_tray and not arguments.agent:
        raise SystemExit("--no-tray 只能与 --agent 一起使用")
    if (
        arguments.server_chan
        or arguments.completion_action_once is not None
        or arguments.config_override is not None
    ) and not arguments.automation:
        raise SystemExit(
            "-s/--server-chan、--completion-action-once 和 --config-override 只能与 -a/--automation 一起使用"
        )
    if sys.platform == "win32" and not arguments.automation and not arguments.agent:
        # 桌面模式不应显示控制台；即使用户通过 python.exe 启动，也主动释放控制台窗口。
        ctypes.windll.kernel32.FreeConsole()
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    config = (
        Config.load_with_override(arguments.config_override)
        if arguments.config_override
        else Config.load()
    )
    configure_logging(config.log_dir, config.system.log_level, force=True)
    mlog.info("配置加载完成")

    if arguments.automation:
        import asyncio

        from autogame.automation import run_automation

        asyncio.run(
            run_automation(
                config,
                server_chan=arguments.server_chan,
                completion_action_once=arguments.completion_action_once,
            )
        )
    elif arguments.agent:
        import asyncio

        from autogame.agent.runner import run_agent

        asyncio.run(run_agent(config, enable_tray=not arguments.no_tray))
    else:
        from autogame.desktop import run_desktop_app

        run_desktop_app(config)


if __name__ == "__main__":
    main()
