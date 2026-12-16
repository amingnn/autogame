"""扫描到期任务并完成一次无界面自动化会话。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from autogame.automation.wol_sync import notify_wol_event_safely
from autogame.batch_executor import execute_task_batch
from autogame.config import Config
from autogame.logger import mlog
from autogame.notify import clear_report, push_wechat, report_sections
from autogame.report_builder import (
    build_session_report_sections,
    count_error_lines,
    format_duration,
)
from autogame.runtime.completion import stop_completion_processes
from autogame.runtime.execution_lock import ExecutionLock
from autogame.runtime.power import PowerController
from autogame.runtime.volume import RuntimeMuteController
from autogame.task_manager import TaskManager


class AutomationRunner:
    """负责一次计划任务触发后的自动化策略。"""

    def __init__(
        self,
        config: Config,
        server_chan: bool = False,
        completion_action_once: str | None = None,
    ) -> None:
        self.config = config
        self.server_chan = server_chan
        self.completion_action = (
            completion_action_once
            if completion_action_once is not None
            else config.system.completion_action
        )
        self.manager = TaskManager(config)
        self._instance_lock = ExecutionLock(config.paths.lock_dir)
        self._power = PowerController()

    async def run(self) -> bool:
        """运行全部到期任务并执行会话完成策略。"""

        lease = self._instance_lock.acquire("automation-instance")
        if lease is None:
            mlog.warning("另一个 AutoGame 自动化实例正在运行，本次触发已跳过")
            return False

        try:
            return await self._run_session()
        finally:
            lease.release()

    async def _run_session(self) -> bool:
        mlog.info(
            "自动化将在 {} 秒后启动，可在此期间关闭 AutoGame 以取消本次执行",
            self.config.system.automation_start_delay_seconds,
        )
        await asyncio.sleep(self.config.system.automation_start_delay_seconds)
        clear_report()
        started_at = datetime.now(tz=timezone.utc)
        stop_event = asyncio.Event()
        monitor_task = asyncio.create_task(self.manager.monitor_loop(stop_event))
        enabled_targets = [
            name
            for name in self.config.ordered_task_names
            if self.config.tasks[name].enabled
        ]
        # 每日成功额度对所有自动化批次统一生效。
        targets = [name for name in enabled_targets if self.manager.should_run(name)]
        cooldown = [name for name in enabled_targets if name not in targets]
        mlog.info("当期次数已满任务：{}", self._format_task_names(cooldown))
        mlog.info("待执行任务：{}", self._format_task_names(targets))
        schedule_file = self.config.paths.schedule_file
        await asyncio.to_thread(
            notify_wol_event_safely,
            "session_started",
            detail=f"自动化任务已启动（待执行 {len(targets)} 项）",
            schedule_file=schedule_file,
        )
        timed_out = False
        mute_controller = RuntimeMuteController()
        try:
            if targets and self.config.system.mute_during_automation:
                mute_controller.mute()
            timed_out = await execute_task_batch(
                self.manager,
                self.config,
                targets,
                sleep_fn=asyncio.sleep,
            )
        finally:
            try:
                stop_event.set()
                await monitor_task
                await self.manager.shutdown()
            finally:
                mute_controller.restore()

        finished_at = datetime.now(tz=timezone.utc)
        elapsed = int((finished_at - started_at).total_seconds())
        results = [self.manager.get_task_result(name) for name in targets]
        all_succeeded = bool(targets) and all(
            result["state"] == "completed" for result in results
        )
        send_key = self.config.system.server_chan_key_value
        server_chan_enabled = (
            self.server_chan or self.config.system.server_chan_enabled
        )
        should_send_server_chan = (
            bool(targets)
            and server_chan_enabled
            and bool(send_key)
            and (self.server_chan or set(targets) == set(enabled_targets))
        )
        notification_sections = self._build_report_sections(
            results,
            elapsed,
            timed_out=timed_out,
            completion_action_enabled=(
                bool(targets)
                and (
                    self.config.system.stop_processes_after_completion
                    or self.completion_action != "none"
                )
            ),
            started_at=started_at,
            finished_at=finished_at,
        )
        report_sections(notification_sections)

        if self.config.system.stop_processes_after_completion and targets:
            await asyncio.to_thread(stop_completion_processes)

        if should_send_server_chan:
            await asyncio.to_thread(push_wechat, send_key)
        elif targets and server_chan_enabled and send_key:
            mlog.info("本次不是全部运行，跳过 Server 酱通知")
        elif self.server_chan and not send_key:
            mlog.warning("已请求 Server 酱推送，但未配置 server_chan_key")

        if targets and self.completion_action != "none":
            if not all_succeeded:
                mlog.warning("存在失败或超时任务，仍执行强制系统完成动作")
            delay_seconds = self.config.system.completion_action_delay_seconds
            await asyncio.to_thread(
                notify_wol_event_safely,
                "power_scheduled",
                action=self.completion_action,
                delay_seconds=delay_seconds,
                schedule_file=schedule_file,
            )
            try:
                executed = await self._power.execute(
                    self.completion_action,
                    delay_seconds,
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                notify_wol_event_safely(
                    "power_canceled",
                    action=self.completion_action,
                    detail="自动化进程已中断，已取消关机并保持在线",
                    schedule_file=schedule_file,
                )
                raise
            if not executed:
                await asyncio.to_thread(
                    notify_wol_event_safely,
                    "power_canceled",
                    action=self.completion_action,
                    schedule_file=schedule_file,
                )
        elif not targets:
            mlog.info("没有到期任务，不执行系统完成动作")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "session_completed",
                action="none",
                detail="没有到期任务，保持在线",
                schedule_file=schedule_file,
            )
        else:
            if not self.config.system.stop_processes_after_completion:
                mlog.info("完成动作配置为 none，不执行系统操作")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "session_completed",
                action="none",
                detail="任务已完成，保持在线",
                schedule_file=schedule_file,
            )
        return not targets or all_succeeded

    @staticmethod
    def _format_task_names(task_names: list[str]) -> str:
        """把任务名称格式化为紧凑的中文列表。"""

        return "、".join(task_names) if task_names else "无"

    def _build_report_sections(
        self,
        results: list[dict[str, object]],
        elapsed_seconds: int,
        timed_out: bool,
        completion_action_enabled: bool,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
    ) -> list[str]:
        """委托共享报告构建器生成自动化通知段落。"""

        return build_session_report_sections(
            self.config,
            results,
            elapsed_seconds,
            timed_out=timed_out,
            completion_action=self.completion_action,
            completion_action_enabled=completion_action_enabled,
            started_at=started_at,
            finished_at=finished_at,
        )

    @staticmethod
    def _format_duration(seconds: float | int) -> str:
        """把秒数转换为便于阅读的分钟和秒。"""

        return format_duration(seconds)

    @staticmethod
    def _count_error_lines(lines: object) -> int:
        """统计业务报告中的可预期子任务错误。"""

        return count_error_lines(lines)


async def run_automation(
    config: Config,
    server_chan: bool = False,
    completion_action_once: str | None = None,
) -> bool:
    """创建并运行一次自动化会话。"""

    return await AutomationRunner(
        config,
        server_chan=server_chan,
        completion_action_once=completion_action_once,
    ).run()
