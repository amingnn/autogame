"""统一管理任务启动、监控、状态和配置热更新。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

from autogame.config import Config
from autogame.config_store import ConfigStore
from autogame.logger import configure_logging, get_task_logger, mlog
from autogame.models import TaskRuntime, TaskState, format_datetime
from autogame.registry import get_task_definition
from autogame.report_builder import format_duration
from autogame.runtime.execution_lock import ExecutionLease, ExecutionLock
from autogame.runtime.state_store import StateStore
from autogame.task_policy import (
    BEIJING_TIME,
    daily_quota,
    next_quota_reset,
    quota_cycle_key,
    quota_cycle_start,
)
from autogame.tasks.core.base import AdapterResult, TaskAdapter, TaskContext


TERMINAL_STATES: set[TaskState] = {
    "disabled",
    "cooldown",
    "completed",
    "failed",
    "timed_out",
}


@dataclass
class ActiveTask:
    """保存一次活动任务的适配器、监控句柄和跨进程锁。"""

    adapter: TaskAdapter
    context: TaskContext
    handle: object
    lease: ExecutionLease


class TaskManager:
    """桌面和自动化模式共享的任务生命周期核心。"""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._config_store = ConfigStore(config.cfg_path)
        self._state_store = StateStore(config.db_path)
        self._execution_lock = ExecutionLock(config.paths.lock_dir)
        self._state = self._state_store.load()
        self._daily_success_counts: dict[str, int] = {}
        self._daily_cycle_keys: dict[str, str] = {}
        self._runtime: dict[str, TaskRuntime] = {}
        self._active: dict[str, ActiveTask] = {}
        self._task_report_lines: dict[str, list[str]] = {}
        self._started_at = datetime.now(tz=timezone.utc)
        self._monitor_interval_seconds = 2.0
        self._loaded_config_revision = self._config_store.revision()
        self._restore_daily_counts()
        self._initialize_runtime_state()

    @property
    def active_task_names(self) -> set[str]:
        """返回当前进程正在管理的任务名称。"""

        return set(self._active)

    def get_status_snapshot(self) -> dict[str, object]:
        """生成供桌面页面使用的完整状态。"""

        now = datetime.now(tz=timezone.utc)
        tasks: list[dict[str, object]] = []
        self._reload_daily_counts(now)
        self._refresh_daily_cycles(now)
        ordered_names = self.config.ordered_task_names
        enabled_names = [
            name for name in ordered_names if self.config.tasks[name].enabled
        ]
        completed = 0
        for name in ordered_names:
            task_config = self.config.tasks[name]
            runtime = self._runtime[name]
            if task_config.enabled and runtime.state in {"completed", "cooldown"}:
                completed += 1
            definition = get_task_definition(name)

            item = runtime.as_dict()
            item.update(
                {
                    "enabled": task_config.enabled,
                    "display_name": (
                        definition.display_name if definition and definition.display_name else name
                    ),
                    "icon": definition.icon if definition else "",
                    "daily_success_count": self._daily_success_counts.get(name, 0),
                    "daily_success_limit": self._daily_limit(name),
                    "quota_reset_hour": (
                        definition.quota_reset_hour if definition else None
                    ),
                    "allow_custom_daily_limit": (
                        definition.allow_custom_daily_limit if definition else False
                    ),
                    "allow_failure_timeout": (
                        definition.allow_failure_timeout if definition else False
                    ),
                    "daily_reset_at": (
                        next_quota_reset(name, now).astimezone(timezone.utc).isoformat()
                        if daily_quota(name, task_config.daily_success_limit)
                        else None
                    ),
                    "start_delay_seconds": task_config.start_delay_seconds,
                    "script_path": task_config.script_path,
                    "task_type": definition.name if definition else None,
                    "requires_script": definition.requires_script if definition else False,
                    "completion_description": (
                        definition.description if definition else "任务未注册"
                    ),
                    "elapsed_seconds": runtime.elapsed_seconds(now),
                }
            )
            if task_config.account is not None:
                item["account_phone"] = task_config.account.phone
                item["account_password_configured"] = bool(
                    task_config.account.password.get_secret_value()
                )
            if definition is not None and definition.allow_failure_timeout:
                item["failure_timeout_minutes"] = (
                    task_config.failure_timeout_minutes
                    if task_config.failure_timeout_minutes is not None
                    else (definition.default_failure_timeout_minutes or 15)
                )
            tasks.append(item)

        total = len(enabled_names)
        return {
            "status": "running" if self._active else "idle",
            "generated_at": format_datetime(now),
            "started_at": format_datetime(self._started_at),
            "config_revision": self._config_store.revision(),
            "progress": {
                "completed": completed,
                "total": total,
                "percent": 100.0 if total == 0 else round(completed / total * 100, 1),
            },
            "system": self._safe_system_config(),
            "tasks": tasks,
        }

    def update_task_config(
        self,
        task_name: str,
        patch: dict[str, object],
        expected_revision: str | None = None,
    ) -> dict[str, object]:
        """保存任务配置并立即应用。"""

        if task_name not in self.config.tasks:
            raise KeyError(task_name)
        config = self._config_store.update_task(
            task_name,
            patch,
            expected_revision=expected_revision,
        )
        self._apply_config(config)
        return self._find_task_snapshot(task_name)

    def update_task_order(
        self,
        order: list[str],
        expected_revision: str | None = None,
    ) -> dict[str, object]:
        """保存首页任务顺序并立即应用到运行顺序。"""

        config = self._config_store.update_task_order(
            order,
            expected_revision=expected_revision,
        )
        self._apply_config(config)
        return self.get_status_snapshot()

    def update_system_config(
        self,
        patch: dict[str, object],
        expected_revision: str | None = None,
    ) -> dict[str, object]:
        """保存系统配置并应用新的日志级别。"""

        config = self._config_store.update_system(
            patch,
            expected_revision=expected_revision,
        )
        self._apply_config(config)
        configure_logging(config.log_dir, config.system.log_level, force=True)
        return self._safe_system_config()

    def reload_config(self) -> dict[str, object]:
        """重新读取磁盘上的正式配置。"""

        self._apply_config(self._config_store.load())
        return self.get_status_snapshot()

    def should_run(self, task_name: str) -> bool:
        """判断任务是否启用且仍有当前额度周期的运行次数。"""

        task_config = self.config.tasks.get(task_name)
        return bool(task_config and task_config.enabled and self._should_run_raw(task_name))

    def get_task_state(self, task_name: str) -> TaskState | None:
        """返回一个任务的当前状态。"""

        runtime = self._runtime.get(task_name)
        return runtime.state if runtime else None

    def get_task_result(self, task_name: str) -> dict[str, object]:
        """返回自动化报告需要的任务结果。"""

        runtime = self._runtime[task_name]
        return {
            "name": task_name,
            "state": runtime.state,
            "elapsed_seconds": runtime.elapsed_seconds() or 0,
            "error": runtime.last_error,
            "lines": list(self._task_report_lines.get(task_name, ())),
        }

    async def run_task(
        self,
        task_name: str,
        allow_over_quota: bool = False,
    ) -> bool:
        """启动注册任务；仅详情页的单任务强制入口可越过每日额度。"""

        task_config = self.config.tasks.get(task_name)
        definition = get_task_definition(task_name)
        if task_config is None:
            mlog.error("无法启动未注册任务：{}", task_name)
            return False
        if definition is None:
            self._set_runtime_state(
                task_name,
                "failed",
                error="任务未在 registry.py 中注册",
            )
            mlog.error("无法启动未注册任务：{}", task_name)
            return False
        if not task_config.enabled:
            self._set_runtime_state(task_name, "disabled")
            return False
        if task_name in self._active:
            get_task_logger(task_name).warning("已经在当前进程运行，忽略重复触发")
            return False
        if (
            daily_quota(task_name, task_config.daily_success_limit) is not None
            and not self._should_run_raw(task_name)
            and not allow_over_quota
        ):
            self._set_runtime_state(task_name, "cooldown")
            get_task_logger(task_name).debug("当期成功次数已达上限，跳过执行")
            return False

        lease = self._execution_lock.acquire(f"task-{task_name}")
        if lease is None:
            self._set_runtime_state(
                task_name,
                "failed",
                error="另一个 AutoGame 进程正在运行此任务",
            )
            return False

        if daily_quota(
            task_name,
            task_config.daily_success_limit,
        ) is not None:
            now = datetime.now(tz=timezone.utc)
            self._reload_daily_counts(now, task_name)
            self._refresh_daily_cycles(now)
            if not allow_over_quota and not self._should_run_raw(task_name):
                lease.release()
                self._set_runtime_state(task_name, "cooldown")
                get_task_logger(task_name).debug("当期成功次数已达上限，跳过执行")
                return False

        runtime = self._runtime[task_name]
        runtime.started_at = datetime.now(tz=timezone.utc)
        runtime.finished_at = None
        runtime.last_error = None
        runtime.waiting_for_completion = False
        self._task_report_lines[task_name] = []
        self._set_runtime_state(task_name, "starting")
        task_log = get_task_logger(task_name)
        task_log.info("任务开始，任务类型：{}", definition.name)

        context = TaskContext(
            task_name=task_name,
            config=task_config,
            started_at=runtime.started_at,
        )
        adapter = definition.task_factory(self.config)
        try:
            start_result = await adapter.start(context)
            outcome = start_result.result
            self._record_outcome(task_name, outcome)
            if outcome.state == "failed":
                runtime.last_error = outcome.message or "任务启动失败"
                await self._finish_task(task_name, lease=lease, success=False)
                return False
            if outcome.state == "completed":
                await self._finish_task(task_name, lease=lease, success=True)
                return True
            if start_result.handle is None:
                runtime.last_error = "任务未返回监控句柄"
                await self._finish_task(task_name, lease=lease, success=False)
                return False

            self._active[task_name] = ActiveTask(
                adapter=adapter,
                context=context,
                handle=start_result.handle,
                lease=lease,
            )
            runtime.waiting_for_completion = outcome.waiting_for_completion
            self._set_runtime_state(task_name, "running")
            task_log.info("已进入运行中，等待任务完成")
            return True
        except asyncio.CancelledError:
            runtime.last_error = "任务启动超过自动化会话时间限制"
            await self._finish_task(
                task_name,
                lease=lease,
                success=False,
                final_state="timed_out",
                error=runtime.last_error,
            )
            raise
        except Exception as exc:
            runtime.last_error = str(exc)
            task_log.exception("任务启动异常")
            await self._finish_task(task_name, lease=lease, success=False)
            return False

    async def poll_active_tasks(self) -> None:
        """轮询一次所有活动任务。"""

        for task_name, active in list(self._active.items()):
            try:
                outcome = await active.adapter.poll(active.context, active.handle)
            except Exception as exc:
                outcome = AdapterResult("failed", f"任务监控异常：{exc}")

            self._record_outcome(task_name, outcome)

            if outcome.state == "running":
                self._runtime[task_name].waiting_for_completion = (
                    outcome.waiting_for_completion
                )
                continue
            if outcome.state == "failed":
                self._runtime[task_name].last_error = outcome.message or "任务执行失败"
                await self._finish_task(task_name, success=False)
            else:
                await self._finish_task(task_name, success=True)

    async def monitor_loop(self, stop_event: asyncio.Event) -> None:
        """持续监控活动任务，直到入口层请求停止。"""

        while not stop_event.is_set():
            await self.poll_active_tasks()
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self._monitor_interval_seconds,
                )
            except asyncio.TimeoutError:
                pass

    async def wait_for_tasks(
        self,
        task_names: set[str],
        timeout_seconds: float,
    ) -> bool:
        """等待指定任务全部进入终态，超时返回 ``False``。"""

        if not task_names:
            return True

        async def wait() -> None:
            while True:
                if all(
                    self.get_task_state(name) in TERMINAL_STATES
                    for name in task_names
                ):
                    return
                await asyncio.sleep(0.2)

        try:
            await asyncio.wait_for(wait(), timeout=timeout_seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def timeout_tasks(self, task_names: set[str]) -> None:
        """停止并标记指定集合中仍未结束的任务。"""

        for task_name in task_names:
            if task_name in self._active:
                active = self._active[task_name]
                await active.adapter.stop(active.context, active.handle)
                await self._finish_task(
                    task_name,
                    success=False,
                    final_state="timed_out",
                    error="自动化会话超过全局超时时间",
                )
            elif self.get_task_state(task_name) not in TERMINAL_STATES:
                self._set_runtime_state(
                    task_name,
                    "timed_out",
                    error="自动化会话超时，任务未能启动",
                )

    async def stop_task(self, task_name: str, reason: str = "任务由用户停止") -> bool:
        """停止指定任务及其进程树，并释放执行锁。"""

        active = self._active.get(task_name)
        if active is None:
            return False
        stop_error: str | None = None
        try:
            await active.adapter.stop(active.context, active.handle)
        except Exception as exc:
            stop_error = f"{reason}，关闭脚本异常：{exc}"
        await self._finish_task(
            task_name,
            success=False,
            error=stop_error or reason,
        )
        return True

    async def stop_active_tasks(self, reason: str = "任务由用户停止") -> int:
        """停止当前进程启动的活动任务及其进程树，并释放执行锁。"""

        stopped = 0
        for task_name in list(self._active):
            if await self.stop_task(task_name, reason):
                stopped += 1
        return stopped

    async def shutdown(self) -> None:
        """停止由当前进程启动的活动任务并释放执行锁。"""

        await self.stop_active_tasks("AutoGame 已停止")

    async def _finish_task(
        self,
        task_name: str,
        success: bool,
        lease: ExecutionLease | None = None,
        final_state: TaskState | None = None,
        error: str | None = None,
    ) -> None:
        """统一完成任务、保存成功时间并释放跨进程锁。"""

        runtime = self._runtime.get(task_name)
        if runtime is None:
            if lease:
                lease.release()
            return

        active = self._active.pop(task_name, None)
        effective_lease = lease or (active.lease if active else None)
        runtime.finished_at = datetime.now(tz=timezone.utc)
        runtime.waiting_for_completion = False

        if success:
            completed_at = runtime.finished_at
            quota = daily_quota(
                task_name,
                self.config.tasks[task_name].daily_success_limit,
            )
            cycle_key: str | None = None
            daily_count: int | None = None
            if quota is not None:
                cycle_key = quota_cycle_key(task_name, completed_at)
                previous_count = (
                    self._daily_success_counts.get(task_name, 0)
                    if self._daily_cycle_keys.get(task_name) == cycle_key
                    else 0
                )
                daily_count = previous_count + 1
                self._daily_cycle_keys[task_name] = cycle_key
                self._daily_success_counts[task_name] = daily_count
            self._state_store.record_success(
                task_name,
                completed_at,
                daily_cycle_key=cycle_key,
                daily_success_count=daily_count,
            )
            self._state[task_name] = completed_at.isoformat()
            runtime.last_success_at = completed_at
            runtime.last_error = None
            self._set_runtime_state(task_name, "completed")
            get_task_logger(task_name).info(
                "任务完成，耗时 {}",
                format_duration(runtime.elapsed_seconds() or 0, precise_seconds=True),
            )
        else:
            runtime.last_error = error or runtime.last_error or "任务执行失败"
            self._set_runtime_state(
                task_name,
                final_state or "failed",
                error=runtime.last_error,
            )
            get_task_logger(task_name).warning("任务失败：{}", runtime.last_error)

        if effective_lease:
            effective_lease.release()

    def _initialize_runtime_state(self) -> None:
        """根据配置和历史成功时间初始化状态。"""

        for name in self.config.ordered_task_names:
            task_config = self.config.tasks[name]
            last_success = self._parse_time(self._state.get(name))
            if not task_config.enabled:
                state: TaskState = "disabled"
            elif self._should_run_raw(name):
                state = "pending"
            else:
                state = "cooldown"
            self._runtime[name] = TaskRuntime(
                name=name,
                state=state,
                last_success_at=last_success,
            )
            self._task_report_lines.setdefault(name, [])

    def _apply_config(self, config: Config) -> None:
        """应用新配置，同时保留正在运行任务的状态。"""

        previous_runtime = self._runtime
        self.config = config
        self._loaded_config_revision = self._config_store.revision()
        self._restore_daily_counts()
        self._runtime = {}
        for name in config.ordered_task_names:
            task_config = config.tasks[name]
            runtime = previous_runtime.get(name) or TaskRuntime(name=name, state="pending")
            self._runtime[name] = runtime
            self._task_report_lines.setdefault(name, [])
            if name in self._active:
                continue
            if not task_config.enabled:
                runtime.state = "disabled"
            elif runtime.state not in {"completed", "failed", "timed_out"}:
                runtime.state = "pending" if self._should_run_raw(name) else "cooldown"

    def _should_run_raw(self, task_name: str) -> bool:
        """检查任务是否在当前每日额度周期内仍有成功次数。"""

        task = self.config.tasks.get(task_name)
        if task is None:
            return False
        limit = self._daily_limit(task_name)
        if limit is None:
            return True
        now = datetime.now(tz=timezone.utc)
        self._refresh_daily_cycles(now)
        return self._daily_success_counts.get(task_name, 0) < limit

    def _daily_limit(self, task_name: str) -> int | None:
        """返回任务的配置化每日成功次数上限。"""

        task = self.config.tasks.get(task_name)
        quota = daily_quota(
            task_name,
            task.daily_success_limit if task is not None else None,
        )
        return quota.limit if quota is not None else None

    def _refresh_daily_cycles(self, now: datetime) -> None:
        """切换到新周期时将内存计数清零。"""

        for name, task in self.config.tasks.items():
            if daily_quota(name, task.daily_success_limit) is None:
                continue
            cycle_key = quota_cycle_key(name, now)
            if self._daily_cycle_keys.get(name) != cycle_key:
                self._daily_cycle_keys[name] = cycle_key
                self._daily_success_counts[name] = 0
            count = self._daily_success_counts.get(name, 0)
            limit = self._daily_limit(name)
            runtime = self._runtime.get(name)
            if runtime is None or limit is None:
                continue
            if runtime.state in {"starting", "running", "failed", "timed_out", "disabled"}:
                continue
            if count >= limit and runtime.state == "pending":
                runtime.state = "cooldown"
            elif count < limit and runtime.state == "cooldown":
                runtime.state = "pending"

    def _restore_daily_counts(self) -> None:
        """恢复当前周期计数；旧版状态从成功日志和最近成功时间迁移。"""

        now = datetime.now(tz=timezone.utc)
        stored_counts = self._state_store.load_daily_counts()
        for name, task in self.config.tasks.items():
            if daily_quota(name, task.daily_success_limit) is None:
                continue
            cycle_key = quota_cycle_key(name, now)
            stored = stored_counts.get(name)
            if stored is not None:
                if stored.get("cycle_key") == cycle_key:
                    try:
                        count = max(0, int(stored.get("count", 0)))
                    except (TypeError, ValueError):
                        count = 0
                else:
                    count = 0
            else:
                cycle_start = quota_cycle_start(name, now)
                count = self._count_legacy_successes(name, cycle_start)
                last_success = self._parse_time(self._state.get(name))
                if (
                    count == 0
                    and last_success is not None
                    and last_success.astimezone(BEIJING_TIME) >= cycle_start
                ):
                    count = 1
            if stored is None or stored.get("cycle_key") != cycle_key:
                self._state_store.record_daily_count(name, cycle_key, count)
            self._daily_cycle_keys[name] = cycle_key
            self._daily_success_counts[name] = count

    def _reload_daily_counts(
        self,
        now: datetime,
        task_name: str | None = None,
    ) -> None:
        """合并其它 AutoGame 进程刚写入的每日计数（单次加锁读取状态快照）。"""

        self._state, stored_counts = self._state_store.load_snapshot()
        for name, runtime in self._runtime.items():
            if name not in self._active:
                runtime.last_success_at = self._parse_time(self._state.get(name))
        names = [task_name] if task_name is not None else list(self.config.tasks)
        for name in names:
            task = self.config.tasks.get(name)
            if task is None or daily_quota(name, task.daily_success_limit) is None:
                continue
            cycle_key = quota_cycle_key(name, now)
            stored = stored_counts.get(name)
            if stored is None or stored.get("cycle_key") != cycle_key:
                continue
            try:
                local_count = (
                    self._daily_success_counts.get(name, 0)
                    if self._daily_cycle_keys.get(name) == cycle_key
                    else 0
                )
                self._daily_success_counts[name] = max(
                    local_count,
                    int(stored.get("count", 0)),
                )
                self._daily_cycle_keys[name] = cycle_key
            except (TypeError, ValueError):
                continue

    def _count_legacy_successes(self, task_name: str, cycle_start: datetime) -> int:
        """统计当前周期日志中的成功完成事件，迁移旧状态时使用。"""

        count = 0
        for path in self.config.log_dir.glob("*.log"):
            if path.name.startswith("notify-"):
                continue
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                parts = line.split(" | ", 3)
                if len(parts) != 4 or parts[2].strip() != task_name:
                    continue
                if not parts[3].startswith("任务完成，耗时 "):
                    continue
                try:
                    completed_at = datetime.fromisoformat(parts[0].strip())
                except ValueError:
                    continue
                if completed_at.tzinfo is None:
                    completed_at = completed_at.replace(tzinfo=BEIJING_TIME)
                if completed_at.astimezone(BEIJING_TIME) >= cycle_start:
                    count += 1
        return count

    @staticmethod
    def _parse_time(value: str | None) -> datetime | None:
        """解析状态文件中的 ISO 时间。"""

        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except ValueError:
            return None

    def _set_runtime_state(
        self,
        task_name: str,
        state: TaskState,
        error: str | None = None,
    ) -> None:
        """修改任务状态并同步错误信息。"""

        runtime = self._runtime[task_name]
        runtime.state = state
        if error is not None:
            runtime.last_error = error

    def _find_task_snapshot(self, task_name: str) -> dict[str, object]:
        """从完整快照中返回指定任务。"""

        for task in self.get_status_snapshot()["tasks"]:
            if task["name"] == task_name:
                return task
        raise KeyError(task_name)

    def _safe_system_config(self) -> dict[str, object]:
        """返回不包含 SendKey 原文的系统配置。"""

        system = self.config.system.model_dump()
        system.pop("server_chan_key", None)
        system["server_chan_key_configured"] = bool(
            self.config.system.server_chan_key_value
        )
        return system

    def _record_outcome(self, task_name: str, outcome: AdapterResult) -> None:
        """收集适配器提供的可推送业务结果并去重。"""

        target = self._task_report_lines.setdefault(task_name, [])
        for line in outcome.report_lines:
            if line and line not in target:
                target.append(line)
