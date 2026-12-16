"""桌面批量运行与无界面自动化共用的任务编排引擎。"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable

from autogame.config import Config
from autogame.task_manager import TaskManager


SleepFn = Callable[[float], Awaitable[None]]


async def _wait_with_cancel(
    seconds: float,
    *,
    cancel_requested: threading.Event | None,
    cancel_event: asyncio.Event | None,
    sleep_fn: SleepFn,
) -> bool:
    """等待指定秒数；期间被取消则返回 ``False``。"""

    if cancel_requested is not None and cancel_requested.is_set():
        return False
    if seconds <= 0:
        return True
    if cancel_event is None:
        await sleep_fn(seconds)
        return cancel_requested is None or not cancel_requested.is_set()
    try:
        await asyncio.wait_for(cancel_event.wait(), timeout=seconds)
        return False
    except asyncio.TimeoutError:
        return cancel_requested is None or not cancel_requested.is_set()


async def execute_task_batch(
    manager: TaskManager,
    config: Config,
    targets: list[str],
    *,
    allow_over_quota: bool = False,
    cancel_requested: threading.Event | None = None,
    cancel_event: asyncio.Event | None = None,
    sleep_fn: SleepFn = asyncio.sleep,
) -> bool:
    """按串行或并行模式启动目标任务并等待结束；返回是否发生全局超时。"""

    if not targets:
        return False

    started_at = time.monotonic()
    timeout_seconds = config.system.automation_timeout_minutes * 60

    def remaining_seconds() -> float:
        return max(0.0, timeout_seconds - (time.monotonic() - started_at))

    def is_canceled() -> bool:
        return cancel_requested is not None and cancel_requested.is_set()

    if config.system.task_execution_mode == "sequential":
        for index, task_name in enumerate(targets):
            if is_canceled():
                return False
            if index > 0:
                delay_seconds = config.tasks[task_name].start_delay_seconds
                remaining = remaining_seconds()
                if delay_seconds >= remaining:
                    if not await _wait_with_cancel(
                        remaining,
                        cancel_requested=cancel_requested,
                        cancel_event=cancel_event,
                        sleep_fn=sleep_fn,
                    ):
                        return False
                    await manager.timeout_tasks(set(targets[index:]))
                    return True
                if not await _wait_with_cancel(
                    delay_seconds,
                    cancel_requested=cancel_requested,
                    cancel_event=cancel_event,
                    sleep_fn=sleep_fn,
                ):
                    return False

            try:
                await asyncio.wait_for(
                    manager.run_task(
                        task_name,
                        allow_over_quota=allow_over_quota,
                    ),
                    timeout=remaining_seconds(),
                )
            except asyncio.TimeoutError:
                await manager.timeout_tasks(set(targets[index:]))
                return True

            if is_canceled():
                return False

            completed = await manager.wait_for_tasks({task_name}, remaining_seconds())
            if not completed:
                await manager.timeout_tasks(set(targets[index:]))
                return True
        return False

    offsets: list[tuple[str, float]] = []
    offset_seconds = 0.0
    for index, task_name in enumerate(targets):
        if index > 0:
            offset_seconds += config.tasks[task_name].start_delay_seconds
        offsets.append((task_name, offset_seconds))

    async def launch_at_offset(task_name: str, offset: float) -> None:
        elapsed = time.monotonic() - started_at
        if not await _wait_with_cancel(
            max(0.0, offset - elapsed),
            cancel_requested=cancel_requested,
            cancel_event=cancel_event,
            sleep_fn=sleep_fn,
        ):
            return
        await manager.run_task(
            task_name,
            allow_over_quota=allow_over_quota,
        )

    launch_tasks = asyncio.gather(
        *(launch_at_offset(name, offset) for name, offset in offsets)
    )
    try:
        await asyncio.wait_for(launch_tasks, timeout=remaining_seconds())
    except asyncio.TimeoutError:
        await manager.timeout_tasks(set(targets))
        return True

    if is_canceled():
        return False

    completed = await manager.wait_for_tasks(set(targets), remaining_seconds())
    if not completed:
        await manager.timeout_tasks(set(targets))
        return True
    return False
