"""扫描到期任务并完成一次无界面自动化会话。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from autogame.automation.wol_sync import notify_wol_event_safely
from autogame.batch_executor import execute_task_batch
from autogame.config import Config
from autogame.logger import mlog
from autogame.notify import clear_report, push_wechat, report_sections
from autogame.report_builder import (
    build_session_report_sections,
    count_error_lines,
    format_duration,
    get_pending_major_update,
)
from autogame.runtime.completion import stop_completion_processes
from autogame.runtime.execution_lock import ExecutionLock
from autogame.runtime.power import PowerController
from autogame.runtime.volume import RuntimeMuteController
from autogame.task_manager import TaskManager


def should_skip_on_major_game_update(config: Config) -> bool:
    """兼容读取 hub.skip_on_major_game_update 开关（配置缺失时默认关闭）。"""

    hub = getattr(config, "hub", None)
    return bool(getattr(hub, "skip_on_major_game_update", False))


def filter_targets_for_major_updates(
    config: Config,
    targets: list[str],
    update_radar: Mapping[str, Any] | None,
) -> tuple[list[str], list[dict[str, object]]]:
    """按 hub.skip_on_major_game_update 过滤存在未处理大版本强更的任务。"""

    if not targets or not update_radar or not should_skip_on_major_game_update(config):
        return list(targets), []

    run_targets: list[str] = []
    skipped_results: list[dict[str, object]] = []
    for name in targets:
        pending = get_pending_major_update(name, update_radar)
        if pending is None:
            run_targets.append(name)
            continue
        display = str(pending.get("display_name") or name)
        old_ver = str(pending.get("old_version") or "")
        new_ver = str(pending.get("new_version") or "")
        ver_note = f"（{old_ver} → {new_ver}）" if (old_ver and new_ver and old_ver != new_ver) else (f"（{new_ver}）" if new_ver else "")
        reason = f"检测到未处理的{display}大版本更新{ver_note}，按配置跳过本次执行"
        mlog.warning("任务 {} 已跳过：{}", name, reason)
        skipped_results.append(
            {
                "name": name,
                "state": "skipped",
                "elapsed_seconds": 0,
                "error": reason,
                "lines": [],
                "attribution": {
                    "category": "major_game_update",
                    "confidence": "high",
                    "summary": f"{display}大版本更新待处理（已按配置跳过）",
                    "reason": reason,
                    "suggestion": "请手动更新游戏客户端并在更新页点击「标记已更新」",
                },
            }
        )
    return run_targets, skipped_results


class AutomationRunner:
    """负责一次计划任务触发后的自动化策略。"""

    def __init__(
        self,
        config: Config,
        server_chan: bool = False,
        completion_action_once: str | None = None,
        update_radar: Mapping[str, Any] | None = None,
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
        self._injected_update_radar = dict(update_radar) if update_radar is not None else None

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
        eligible_targets = [name for name in enabled_targets if self.manager.should_run(name)]
        cooldown = [name for name in enabled_targets if name not in eligible_targets]
        update_radar = await asyncio.to_thread(self._fetch_update_radar)
        targets, skipped_results = filter_targets_for_major_updates(
            self.config,
            eligible_targets,
            update_radar,
        )
        mlog.info("当期次数已满任务：{}", self._format_task_names(cooldown))
        if skipped_results:
            mlog.info(
                "因游戏大版本更新跳过任务：{}",
                self._format_task_names([str(item["name"]) for item in skipped_results]),
            )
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
        executed_results = {name: self.manager.get_task_result(name) for name in targets}
        skipped_by_name = {str(item["name"]): item for item in skipped_results}
        results = [
            executed_results[name] if name in executed_results else skipped_by_name[name]
            for name in eligible_targets
            if name in executed_results or name in skipped_by_name
        ]
        all_succeeded = bool(targets) and all(
            executed_results[name]["state"] == "completed" for name in targets
        )
        send_key = self.config.system.server_chan_key_value
        server_chan_enabled = (
            self.server_chan or self.config.system.server_chan_enabled
        )
        should_send_server_chan = (
            bool(results)
            and server_chan_enabled
            and bool(send_key)
            and (self.server_chan or set(eligible_targets) == set(enabled_targets))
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
            update_radar=update_radar,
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

    def _fetch_update_radar(self) -> dict[str, Any] | None:
        """从 NAS 中枢获取更新雷达快照（未配置或网络不可达时静默返回 None）。"""

        if self._injected_update_radar is not None:
            return self._injected_update_radar
        try:
            from autogame.agent.client import fetch_hub_update_radar

            return fetch_hub_update_radar(self.config)
        except Exception:
            return None

    def _build_report_sections(
        self,
        results: list[dict[str, object]],
        elapsed_seconds: int,
        timed_out: bool,
        completion_action_enabled: bool,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        update_radar: Mapping[str, Any] | None = None,
        maa_resource_status: Mapping[str, Any] | None = None,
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
            update_radar=update_radar,
            maa_resource_status=maa_resource_status,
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
