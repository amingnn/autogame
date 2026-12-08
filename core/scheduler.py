from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import os
import platform
from datetime import datetime, timezone
from enum import Enum
from typing import Callable

from core.common import Config
from core.idle import IdleMonitor
from core.logger import mlog
from core.notify import Notifier, clear_report, configure_notify, report
from core.preflight import HookResult, run_pre_hooks


class SessionState(str, Enum):
    INIT = "INIT"
    IDLE_WAIT = "IDLE_WAIT"
    PRE_CHECK = "PRE_CHECK"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FUSE_TRIPPED = "FUSE_TRIPPED"


class Scheduler:
    def __init__(
        self,
        config: Config,
        *,
        auto_shutdown: bool = False,
        trigger_source: str = "manual",
        selected_tasks: list[str] | None = None,
        force: bool = False,
        skip_idle_wait: bool = False,
        idle_monitor: IdleMonitor | None = None,
        notifier: Notifier | None = None,
        power_executor: Callable[[str], int] | None = None,
    ) -> None:
        self.config = config
        configure_notify(config.log_dir)
        self.auto_shutdown = auto_shutdown
        self.trigger_source = trigger_source
        self.force = force
        self.skip_idle_wait = skip_idle_wait
        self.idle_monitor = idle_monitor or IdleMonitor()
        self.notifier = notifier or Notifier.from_config(config.resolved_notify_config())
        self._power_executor = power_executor or os.system

        self.state: SessionState = SessionState.INIT
        self.human_intervened: bool = False
        self.human_intervention_reason: str = ""
        self.fuse_tripped: bool = False
        self.fuse_reason: str = ""
        self.manual_update_required: bool = False

        self._state: dict[str, str] = {}
        self._load_state()

        selected_set = set(selected_tasks) if selected_tasks else None
        self._active_task_names: list[str] = [
            name
            for name, cfg in config.tasks.items()
            if cfg.enabled and (selected_set is None or name in selected_set)
        ]

        self._session_done: dict[str, bool] = {}
        self._task_results: dict[str, str] = {}
        for name in self._active_task_names:
            needs_run = force or self._should_run_raw(name)
            self._session_done[name] = not needs_run
            self._task_results[name] = "pending" if needs_run else "skipped"

        self._had_pending_on_start = any(not done for done in self._session_done.values())
        self._running_tasks: set[str] = set()
        self._shutdown_triggered = False
        self._shutdown_command_issued = False
        self._pending_shutdown_delay: int = 0
        self._stop_requested = False
        self._stop_event: asyncio.Event | None = None
        self._start_time = datetime.now(tz=timezone.utc)
        # 每个任务的开始时间，用于 webhook 回调时计算耗时
        self._task_start_times: dict[str, datetime] = {}
        self._log_initial_status()

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    @property
    def shutdown_lock_satisfied(self) -> bool:
        """关机锁：必须同时满足由中枢 WOL 触发(--auto-shutdown)、全程无人工介入且无异常熔断。"""
        return (
            self.auto_shutdown
            and self.config.system.shutdown_on_complete
            and not self.human_intervened
            and not self.fuse_tripped
            and all(
                status in ("succeeded", "skipped")
                for status in self._task_results.values()
            )
        )

    def status_snapshot(self) -> dict:
        return {
            "state": self.state.value,
            "trigger_source": self.trigger_source,
            "auto_shutdown": self.auto_shutdown,
            "human_intervened": self.human_intervened,
            "fuse_tripped": self.fuse_tripped,
            "fuse_reason": self.fuse_reason,
            "shutdown_lock_satisfied": self.shutdown_lock_satisfied,
            "tasks": dict(self._task_results),
        }

    def bind_stop_event(self, stop_event: asyncio.Event) -> None:
        self._stop_event = stop_event

    def _request_stop(self) -> None:
        self._stop_requested = True
        if self._stop_event is not None:
            self._stop_event.set()

    def _set_state(self, new_state: SessionState) -> None:
        if self.state != new_state:
            mlog.info(f"[state] {self.state.value} → {new_state.value}")
            self.state = new_state

    # ── 人工介入与防打扰 ──────────────────────────────────────────────────────

    def mark_human_intervened(self, reason: str = "检测到人工键鼠操作") -> None:
        if not self.human_intervened:
            self.human_intervened = True
            self.human_intervention_reason = reason
            mlog.warning(f"[guard] {reason}，已永久撤销本次会话自动关机锁！")
            if self._shutdown_command_issued:
                self.abort_system_shutdown()

    def _is_input_monitor_paused(self) -> bool:
        ignored = set(self.config.idle.ignore_during_tasks)
        return bool(ignored and (self._running_tasks & ignored))

    async def run_preflight(self) -> bool:
        """执行防打扰空闲等待（IDLE_WAIT）和前置更新检查钩子（PRE_CHECK）。
        返回 True 表示允许进入 RUNNING 阶段；False 表示已触发熔断。
        """
        if self.config.idle.enabled and not self.skip_idle_wait:
            self._set_state(SessionState.IDLE_WAIT)
            is_wol_boot = self.trigger_source == "hub_wol"
            idle_ok, idle_reason = await self.idle_monitor.wait_until_idle(
                threshold_seconds=self.config.idle.threshold_seconds,
                poll_interval_seconds=self.config.idle.poll_interval_seconds,
                max_wait_minutes=self.config.idle.max_wait_minutes,
                is_wol_boot=is_wol_boot,
                wol_boot_observe_seconds=self.config.idle.wol_boot_observe_seconds,
                on_human_input=self.mark_human_intervened,
            )
            if not idle_ok:
                self.trip_fuse(
                    f"空闲检测超时（{idle_reason}），疑似人工持续使用电脑，已放弃本次执行并取消关机"
                )
                return False

        if self.config.hooks.pre_run:
            self._set_state(SessionState.PRE_CHECK)
            hook_res: HookResult = await run_pre_hooks(
                self.config.hooks.pre_run,
                self.config.root,
            )
            if hook_res.status != "ok":
                is_manual_update = hook_res.status == "manual_required"
                self.trip_fuse(
                    hook_res.message or f"前置更新检查钩子未通过 ({hook_res.status})",
                    manual_update=is_manual_update,
                )
                return False

        self._set_state(SessionState.RUNNING)
        return True

    async def human_input_watchdog(self, stop_event: asyncio.Event) -> None:
        if not self.config.idle.enabled or not self.config.idle.monitor_during_run:
            return
        await self.idle_monitor.watch_human_intervention(
            stop_event,
            on_intervention=self.mark_human_intervened,
            interval_seconds=self.config.idle.monitor_interval_seconds,
            is_paused=self._is_input_monitor_paused,
        )

    # ── 持久化 ────────────────────────────────────────────────────────────────

    def _load_state(self) -> None:
        path = self.config.db_path
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    self._state = json.load(f)
            except Exception as e:
                mlog.warning(f"加载任务状态失败，将使用空状态: {e}")
                self._state = {}

    def _save_state(self) -> None:
        path = self.config.db_path
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=2)
        except Exception as e:
            mlog.error(f"保存任务状态失败: {e}")

    # ── 冷却校验 ────────────────────────────────────────────────────────────

    def _should_run_raw(self, task_name: str) -> bool:
        task_cfg = self.config.tasks.get(task_name)
        if not task_cfg:
            return False
        last_str = self._state.get(task_name)
        if not last_str:
            return True
        try:
            last_run = datetime.fromisoformat(last_str)
        except ValueError:
            return True
        elapsed_hours = (
            datetime.now(tz=timezone.utc) - last_run
        ).total_seconds() / 3600
        return elapsed_hours >= task_cfg.interval_hours

    def should_run(self, task_name: str) -> bool:
        task_cfg = self.config.tasks.get(task_name)
        if not task_cfg or not task_cfg.enabled:
            return False
        return self._should_run_raw(task_name)

    def _record_run(self, task_name: str) -> None:
        self._state[task_name] = datetime.now(tz=timezone.utc).isoformat()
        self._save_state()

    # ── 回调文本异常/更新识别 ────────────────────────────────────────────────

    def inspect_callback_text(self, text: str) -> tuple[str, str]:
        """检查回调日志是否命中需手动处理的更新或故障关键字。
        返回: ("ok" | "manual_update" | "failed", matched_keyword)
        """
        lowered = (text or "").lower()
        for kw in self.config.fuse.update_keywords:
            if kw and kw.lower() in lowered:
                return "manual_update", kw
        for kw in self.config.fuse.error_keywords:
            if kw and kw.lower() in lowered:
                return "failed", kw
        return "ok", ""

    # ── 会话状态与异常熔断 ────────────────────────────────────────────────────

    def _log_initial_status(self) -> None:
        pending = [k for k, v in self._session_done.items() if not v]
        skipped = [k for k, v in self._session_done.items() if v]
        mlog.info(
            f"会话启动 | source={self.trigger_source} | "
            f"auto_shutdown={self.auto_shutdown} | 待执行: {pending}"
        )
        if skipped:
            mlog.info(f"冷却中（跳过）: {skipped}")

    def mark_done(
        self,
        task_name: str,
        success: bool = True,
        *,
        reason: str = "",
        manual_update: bool = False,
    ) -> None:
        """由 webhook 回调或 entry 函数返回时调用。
        success=False 时不记录冷却时间，并触发异常熔断（取消自动关机 + 发送告警）。
        """
        self._running_tasks.discard(task_name)
        if task_name not in self._session_done:
            mlog.warning(f"[{task_name}] mark_done 被调用，但该任务不在本次会话中")
            return
        if not self._session_done[task_name]:
            self._session_done[task_name] = True
            if success:
                self._task_results[task_name] = "succeeded"
                self._record_run(task_name)
                start = self._task_start_times.get(task_name)
                if start:
                    elapsed = (datetime.now() - start).total_seconds()
                    mlog.info(f"<<< [{task_name}] 任务完成，耗时 {elapsed:.1f}s")
                else:
                    mlog.info(f"<<< [{task_name}] 任务完成")
            else:
                self._task_results[task_name] = "manual_update" if manual_update else "failed"
                mlog.warning(
                    f"<<< [{task_name}] 任务失败，已解除阻塞（不记录冷却）"
                    + (f": {reason}" if reason else "")
                )
        self._log_progress()
        if not success:
            detail = reason or f"任务 [{task_name}] 执行失败"
            self.trip_fuse(detail, manual_update=manual_update)
            return
        self._check_shutdown()

    def _log_progress(self) -> None:
        done = [k for k, v in self._session_done.items() if v]
        pending = [k for k, v in self._session_done.items() if not v]
        total = len(self._session_done)
        mlog.info(
            f"进度 {len(done)}/{total} | 已完成: {done} | 等待中: {pending}"
        )

    def trip_fuse(self, reason: str, *, manual_update: bool = False) -> None:
        """异常熔断：立即取消自动关机（或改为延迟关机）并发送即时告警。"""
        if self.fuse_tripped:
            return
        self.fuse_tripped = True
        self.fuse_reason = reason
        self.manual_update_required = manual_update
        self._shutdown_triggered = True
        self._set_state(SessionState.FUSE_TRIPPED)

        if self._shutdown_command_issued:
            self.abort_system_shutdown()

        fuse_action = self.config.fuse.action
        power_note = "已取消自动关机，PC 保持开机等待远程处理"
        if (
            fuse_action == "delay_shutdown"
            and self.auto_shutdown
            and not self.human_intervened
        ):
            delay = max(60, self.config.fuse.delay_shutdown_seconds)
            self._schedule_windows_shutdown(delay)
            power_note = (
                f"已取消立即关机，改为延迟 {delay // 60} 分钟后关机"
                "（期间任意键鼠/远程操作将自动取消关机）"
            )

        elapsed_text = self._format_elapsed()
        pending = [k for k, v in self._session_done.items() if not v]
        tag = "需手动处理更新" if manual_update else "任务执行异常/超时"
        alert_title = f"⚠️ AutoGame 熔断告警：{tag}"
        alert_body = (
            f"触发来源: {self.trigger_source}\n"
            f"熔断原因: {reason}\n"
            f"运行耗时: {elapsed_text}\n"
            f"未完成任务: {pending or '无'}\n"
            f"任务状态: {self._task_results}\n"
            f"电源策略: {power_note}"
        )
        mlog.error(f"[fuse] 触发熔断 | {reason} | {power_note}")
        report(f"[熔断告警] {reason}\n{power_note}")
        self._send_alert(alert_title, alert_body, level="error")
        self._request_stop()

    def _check_shutdown(self) -> None:
        if self._shutdown_triggered or self.fuse_tripped:
            return
        if all(self._session_done.values()):
            if self._had_pending_on_start:
                mlog.info("所有任务均已完成！")
            else:
                mlog.info("本次没有待执行任务。")
            self._set_state(SessionState.COMPLETED)
            self._trigger_shutdown()

    def _format_elapsed(self) -> str:
        elapsed = (datetime.now(tz=timezone.utc) - self._start_time).total_seconds()
        h, rem = divmod(int(elapsed), 3600)
        m, s = divmod(rem, 60)
        return f"{h}h {m}m {s}s"

    def _completion_report(self, elapsed_text: str) -> str:
        if self._had_pending_on_start:
            return f"所有任务完成，总用时 {elapsed_text}"
        return f"本次没有待执行任务，总用时 {elapsed_text}"

    def _shutdown_skip_reason(self) -> str:
        if not self.auto_shutdown:
            return "未携带 --auto-shutdown（非中枢 WOL 唤醒会话）"
        if not self.config.system.shutdown_on_complete:
            return "配置 shutdown_on_complete=false"
        if self.human_intervened:
            return f"运行全程检测到人工键鼠介入（{self.human_intervention_reason}）"
        if self.fuse_tripped:
            return f"已触发异常熔断（{self.fuse_reason}）"
        failed = [k for k, v in self._task_results.items() if v not in ("succeeded", "skipped")]
        if failed:
            return f"存在未正常完成的任务: {failed}"
        return ""

    def _schedule_windows_shutdown(self, delay: int) -> None:
        if platform.system() == "Windows":
            self._power_executor(f"shutdown /s /t {delay}")
            self._shutdown_command_issued = True
            self._pending_shutdown_delay = delay
        else:
            mlog.warning(f"非 Windows 系统，跳过 shutdown /s /t {delay}（仅退出进程）")

    def abort_system_shutdown(self) -> None:
        if platform.system() == "Windows":
            self._power_executor("shutdown /a")
        self._shutdown_command_issued = False
        self._pending_shutdown_delay = 0
        mlog.warning("[power] 已执行 shutdown /a 取消系统关机")

    def _trigger_shutdown(self) -> None:
        self._shutdown_triggered = True
        elapsed_text = self._format_elapsed()
        report(self._completion_report(elapsed_text))
        self._push_report()

        if not self.shutdown_lock_satisfied:
            reason = self._shutdown_skip_reason()
            mlog.info(f"[power] 关机锁未满足（{reason}），仅退出脚本，绝不关机")
            self._request_stop()
            return

        delay = self.config.system.shutdown_delay_seconds
        action = self.config.system.completion_action
        if action == "none":
            mlog.info("全部任务完成，completion_action=none，跳过系统电源操作")
            self._request_stop()
            return

        mlog.info(f"[power] 关机锁校验通过，系统将在 {delay} 秒后执行 {action}...")
        if platform.system() == "Windows" and action == "shutdown":
            self._schedule_windows_shutdown(delay)
        elif platform.system() == "Windows" and action == "sleep":
            self._power_executor(
                "cmd /c start \"\" powershell.exe -NoProfile -ExecutionPolicy Bypass "
                f"-Command \"Start-Sleep -Seconds {delay}; "
                "Add-Type -AssemblyName System.Windows.Forms; "
                "[System.Windows.Forms.Application]::SetSuspendState("
                "[System.Windows.Forms.PowerState]::Suspend, $false, $false)\""
            )
        else:
            mlog.warning("非 Windows 系统，跳过系统电源命令（仅退出进程）")
        self._request_stop()

    async def await_shutdown_guard(self) -> bool:
        """在 Windows shutdown 倒计时期间监听键鼠介入，如检测到操作立即 shutdown /a 撤回。
        返回 True 表示倒计时期间被人工取消。
        """
        if not self._shutdown_command_issued or self._pending_shutdown_delay <= 0:
            return False
        if not self.config.idle.enabled or not self.idle_monitor.backend.supported:
            return False

        delay = self._pending_shutdown_delay
        mlog.info(f"[power] 启动 {delay}s 关机倒计时守护：若检测到键鼠操作将自动 shutdown /a 取消")

        def _on_abort() -> None:
            self.human_intervened = True
            self.human_intervention_reason = "关机倒计时期间检测到人工键鼠介入"
            self.abort_system_shutdown()
            self._send_alert(
                "🛡️ AutoGame 已自动取消关机",
                "关机倒计时期间检测到人工键鼠操作，已执行 shutdown /a 取消关机。",
                level="info",
            )

        return await self.idle_monitor.monitor_shutdown_countdown(
            delay,
            on_human_abort=_on_abort,
            interval_seconds=self.config.idle.monitor_interval_seconds,
        )

    def _push_report(self) -> None:
        self.notifier.send_report()

    def _send_alert(self, title: str, content: str, *, level: str = "warning") -> None:
        self.notifier.send_alert(title, content, level=level)

    # ── 入口函数解析 ──────────────────────────────────────────────────────────

    def _resolve_entry(self, task_name: str) -> Callable | None:
        """解析 task_cfg.entry 为可调用对象。entry 为空时返回 None。"""
        task_cfg = self.config.tasks[task_name]
        if not task_cfg.entry:
            return None

        parts = task_cfg.entry.rsplit(".", 1)
        if len(parts) != 2:
            mlog.error(f"[{task_name}] entry 格式无效（需为 module.function）: {task_cfg.entry}")
            return None

        module_dotted, func_name = parts
        module_path = f"tasks.{module_dotted}"
        try:
            module = importlib.import_module(module_path)
        except ModuleNotFoundError as e:
            mlog.error(f"[{task_name}] 加载模块失败 {module_path}: {e}")
            return None

        fn = getattr(module, func_name, None)
        if fn is None:
            mlog.error(f"[{task_name}] 函数未找到: {func_name} in {module_path}")
        return fn

    def _invoke_entry_sync(self, run_fn: Callable, params: dict) -> None:
        if params:
            sig = inspect.signature(run_fn)
            if "params" in sig.parameters:
                run_fn(params=params)
                return
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if has_var_kw:
                run_fn(**params)
                return
            accepted = {k: v for k, v in params.items() if k in sig.parameters}
            if accepted:
                run_fn(**accepted)
                return
        run_fn()

    async def _invoke_entry_async(self, run_fn: Callable, params: dict) -> None:
        if params:
            sig = inspect.signature(run_fn)
            if "params" in sig.parameters:
                await run_fn(params=params)
                return
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if has_var_kw:
                await run_fn(**params)
                return
            accepted = {k: v for k, v in params.items() if k in sig.parameters}
            if accepted:
                await run_fn(**accepted)
                return
        await run_fn()

    # ── 任务执行 ────────────────────────────────────────────────────────────

    async def run_task(self, task_name: str, force: bool = False) -> bool:
        """按配置执行任务。force=True 时跳过冷却校验。"""
        if self.fuse_tripped:
            mlog.warning(f"[{task_name}] 会话已熔断，跳过执行")
            return False

        effective_force = force or self.force
        if not effective_force and not self.should_run(task_name):
            mlog.debug(f"[{task_name}] 冷却中，跳过")
            return False

        task_cfg = self.config.tasks[task_name]
        run_fn = self._resolve_entry(task_name)

        if run_fn is None and task_cfg.entry:
            mlog.error(f"[{task_name}] entry 解析失败，任务中止")
            self.mark_done(task_name, success=False, reason=f"任务 [{task_name}] entry 解析失败")
            return False

        start = datetime.now()
        self._task_start_times[task_name] = start
        self._running_tasks.add(task_name)
        if task_name in self._task_results:
            self._task_results[task_name] = "running"
        mlog.info(f">>> [{task_name}] 任务开始")

        if run_fn is None:
            mlog.info(f"    [{task_name}] 无入口函数，等待 webhook 回调完成")
            return True

        try:
            if inspect.iscoroutinefunction(run_fn):
                await self._invoke_entry_async(run_fn, task_cfg.params)
            else:
                await asyncio.to_thread(self._invoke_entry_sync, run_fn, task_cfg.params)

            if task_cfg.done_on == "entry":
                self.mark_done(task_name, success=True)
            else:
                elapsed = (datetime.now() - start).total_seconds()
                mlog.info(f"    [{task_name}] entry 执行完毕 ({elapsed:.1f}s)，等待 webhook 回调")
            return True
        except Exception as e:
            elapsed = (datetime.now() - start).total_seconds()
            mlog.error(f"<<< [{task_name}] 任务异常（{elapsed:.1f}s）: {e}", exc_info=True)
            self.mark_done(task_name, success=False, reason=f"任务 [{task_name}] 异常: {e}")
            return False

    # ── 轮询循环与超时看门狗 ──────────────────────────────────────────────────

    async def timeout_watchdog(self) -> None:
        """独立超时监控协程：超时不再强行关机，改为触发熔断并推送手机告警。"""
        while not self._shutdown_triggered and not self.fuse_tripped:
            await asyncio.sleep(60)
            if self._shutdown_triggered or self.fuse_tripped:
                break
            elapsed_hours = (
                datetime.now(tz=timezone.utc) - self._start_time
            ).total_seconds() / 3600
            if elapsed_hours >= self.config.system.shutdown_timeout_hours:
                pending = [k for k, v in self._session_done.items() if not v]
                self.trip_fuse(
                    f"已运行 {elapsed_hours:.2f}h 超过超时阈值 "
                    f"({self.config.system.shutdown_timeout_hours}h)，"
                    f"疑似卡在游戏更新或异常弹窗，未完成任务: {pending}"
                )
                break

    async def poll_loop(self) -> None:
        mlog.info("Scheduler 任务调度已启动...")
        for task_name in self._active_task_names:
            if self.fuse_tripped or self._shutdown_triggered:
                break
            await self.run_task(task_name, force=self.force)
        if not self.fuse_tripped:
            self._check_shutdown()
        if not self._shutdown_triggered and not self.fuse_tripped:
            mlog.info("初始任务扫描完成，等待 webhook 回调或超时...")


def reset_session_report() -> None:
    clear_report()
