"""扫描到期任务并完成一次无界面自动化会话。"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

from autogame.automation.wol_sync import notify_wol_event_safely
from autogame.config import Config
from autogame.logger import mlog
from autogame.notify import clear_report, push_wechat, report_sections
from autogame.report_time import format_report_datetime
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
        force: bool = False,
        server_chan: bool = False,
        completion_action_once: str | None = None,
    ) -> None:
        self.config = config
        self.force = force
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
        # Daily quota is enforced for every automated batch, including -f.
        targets = [name for name in enabled_targets if self.manager.should_run(name)]
        cooldown = [name for name in enabled_targets if name not in targets]
        mlog.info("当期次数已满任务：{}", self._format_task_names(cooldown))
        mlog.info("待执行任务：{}", self._format_task_names(targets))
        await asyncio.to_thread(
            notify_wol_event_safely,
            "session_started",
            detail=f"自动化任务已启动（待执行 {len(targets)} 项）",
        )
        timed_out = False
        mute_controller = RuntimeMuteController()
        try:
            if targets and self.config.system.mute_during_automation:
                mute_controller.mute()
            timeout_seconds = self.config.system.automation_timeout_minutes * 60
            startup_elapsed = (
                datetime.now(tz=timezone.utc) - started_at
            ).total_seconds()
            remaining_seconds = max(0.0, timeout_seconds - startup_elapsed)
            if self.config.system.task_execution_mode == "sequential":
                completed = True
                for index, task_name in enumerate(targets):
                    if index > 0:
                        delay_seconds = self.config.tasks[task_name].start_delay_seconds
                        remaining_seconds = max(
                            0.0,
                            timeout_seconds
                            - (datetime.now(tz=timezone.utc) - started_at).total_seconds(),
                        )
                        if delay_seconds >= remaining_seconds:
                            await asyncio.sleep(remaining_seconds)
                            timed_out = True
                            await self.manager.timeout_tasks(set(targets[index:]))
                            completed = False
                            break
                        await asyncio.sleep(delay_seconds)
                    remaining_seconds = max(
                        0.0,
                        timeout_seconds
                        - (datetime.now(tz=timezone.utc) - started_at).total_seconds(),
                    )
                    try:
                        await asyncio.wait_for(
                            self.manager.run_task(task_name, force=self.force),
                            timeout=remaining_seconds,
                        )
                    except asyncio.TimeoutError:
                        timed_out = True
                        await self.manager.timeout_tasks(set(targets[index:]))
                        completed = False
                        break
                    remaining_seconds = max(
                        0.0,
                        timeout_seconds
                        - (datetime.now(tz=timezone.utc) - started_at).total_seconds(),
                    )
                    completed = await self.manager.wait_for_tasks(
                        {task_name}, remaining_seconds
                    )
                    if not completed:
                        timed_out = True
                        await self.manager.timeout_tasks(set(targets[index:]))
                        break
            else:
                offsets: list[tuple[str, float]] = []
                offset_seconds = 0.0
                for index, task_name in enumerate(targets):
                    if index > 0:
                        offset_seconds += self.config.tasks[task_name].start_delay_seconds
                    offsets.append((task_name, offset_seconds))

                async def launch_at_offset(task_name: str, offset: float) -> None:
                    elapsed = (
                        datetime.now(tz=timezone.utc) - started_at
                    ).total_seconds()
                    delay = max(0.0, offset - elapsed)
                    if delay:
                        await asyncio.sleep(delay)
                    await self.manager.run_task(task_name, force=self.force)

                launch_tasks = asyncio.gather(
                    *(launch_at_offset(name, offset) for name, offset in offsets)
                )
                try:
                    await asyncio.wait_for(launch_tasks, timeout=remaining_seconds)
                except asyncio.TimeoutError:
                    completed = False
                    timed_out = True
                    await self.manager.timeout_tasks(set(targets))
                else:
                    remaining_seconds = max(
                        0.0,
                        timeout_seconds
                        - (datetime.now(tz=timezone.utc) - started_at).total_seconds(),
                    )
                    completed = await self.manager.wait_for_tasks(
                        set(targets), remaining_seconds
                    )
            if not completed:
                timed_out = True
                if self.config.system.task_execution_mode != "sequential":
                    await self.manager.timeout_tasks(set(targets))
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
        server_chan_enabled = (
            self.server_chan or self.config.system.server_chan_enabled
        )
        should_send_server_chan = (
            bool(targets)
            and server_chan_enabled
            and bool(self.config.system.server_chan_key)
            and (
                self.server_chan
                or set(targets) == set(enabled_targets)
            )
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
            push_wechat(self.config.system.server_chan_key)
        elif (
            targets
            and server_chan_enabled
            and self.config.system.server_chan_key
        ):
            mlog.info("本次不是全部运行，跳过 Server 酱通知")
        elif self.server_chan and not self.config.system.server_chan_key:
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
                )
                raise
            if not executed:
                await asyncio.to_thread(
                    notify_wol_event_safely,
                    "power_canceled",
                    action=self.completion_action,
                )
        elif not targets:
            mlog.info("没有到期任务，不执行系统完成动作")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "session_completed",
                action="none",
                detail="没有到期任务，保持在线",
            )
        else:
            if not self.config.system.stop_processes_after_completion:
                mlog.info("完成动作配置为 none，不执行系统操作")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "session_completed",
                action="none",
                detail="任务已完成，保持在线",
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
        """生成需要分别包装为 Markdown 代码块的通知段落。"""

        state_names = {
            "completed": "完成",
            "failed": "失败",
            "timed_out": "超时",
        }
        results_by_name: dict[str, dict[str, object]] = {}
        detail_sections: list[str] = []
        for result in results:
            name = str(result["name"])
            state = state_names.get(str(result["state"]), str(result["state"]))
            duration = float(result["elapsed_seconds"])
            lines = [str(line) for line in result["lines"]]
            results_by_name[name] = result
            body = [
                f"{name}：{state} ({self._format_duration(duration)})",
                *lines,
            ]
            if result["error"]:
                body.append(f"错误：{result['error']}")
            detail_sections.append("\n".join(body))

        task_names = list(self.config.ordered_task_names)
        task_names.extend(
            name for name in results_by_name if name not in self.config.tasks
        )
        summary_section = ["任务总结"]
        start_text = format_report_datetime(started_at)
        finish_text = format_report_datetime(finished_at)
        if start_text:
            summary_section.append(f"开始时间：{start_text}")
        if finish_text:
            summary_section.append(f"结束时间：{finish_text}")
        summary_section.append("任务列表：")
        for name in task_names:
            result = results_by_name.get(name)
            if result is not None:
                state = state_names.get(
                    str(result["state"]),
                    str(result["state"]),
                )
                duration = self._format_duration(float(result["elapsed_seconds"]))
                error_count = self._count_error_lines(result.get("lines", ()))
                error_suffix = f"，有 {error_count} 个 [ERR]" if error_count else ""
                error = result.get("error")
                if (
                    name == "maaend"
                    and error
                    and str(result["state"]) in {"failed", "timed_out"}
                ):
                    error_suffix += f"，原因：{error}"
                summary_section.append(
                    f"- {name}：{state}（用时 {duration}{error_suffix}）"
                )
            elif self.config.tasks[name].enabled:
                summary_section.append(f"- {name}：当期次数已满")
            else:
                summary_section.append(f"- {name}：已关闭")
        if not task_names:
            summary_section.append("- 无任务")

        if timed_out:
            summary_section.append("自动化会话：达到全局超时")
        summary_section.append(f"总用时：{self._format_duration(elapsed_seconds)}")

        if completion_action_enabled:
            completion_steps: list[str] = []
            if self.config.system.stop_processes_after_completion:
                completion_steps.append("停止全部进程")
            if self.completion_action != "none":
                completion_steps.append(
                    f"{self.completion_action}，延迟 "
                    f"{self.config.system.completion_action_delay_seconds} 秒"
                )
            summary_section.append("完成后动作：" + " → ".join(completion_steps))
        elif not results:
            summary_section.append("完成后动作：未执行（没有到期任务）")
        else:
            summary_section.append("完成后动作：未执行（配置为 none）")

        sections = [
            "\n".join(summary_section),
            *detail_sections,
        ]
        return sections

    @staticmethod
    def _format_duration(seconds: float | int) -> str:
        """把秒数转换为便于阅读的分钟和秒。"""

        rounded_seconds = max(0, int(round(seconds)))
        minutes, remaining_seconds = divmod(rounded_seconds, 60)
        return f"{minutes} 分 {remaining_seconds} 秒"

    @staticmethod
    def _count_error_lines(lines: object) -> int:
        """统计业务报告中的可预期子任务错误。"""

        if not isinstance(lines, (list, tuple)):
            return 0
        return sum(
            re.match(r"^(?:(?:\[\d{2}:\d{2}\]|\d{2}:\d{2})\s+)?\[ERR\]", str(line))
            is not None
            for line in lines
        )


async def run_automation(
    config: Config,
    force: bool = False,
    server_chan: bool = False,
    completion_action_once: str | None = None,
) -> bool:
    """创建并运行一次自动化会话。"""

    return await AutomationRunner(
        config,
        force=force,
        server_chan=server_chan,
        completion_action_once=completion_action_once,
    ).run()
