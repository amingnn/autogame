"""启动 pywebview，并在后台事件循环管理任务。"""

from __future__ import annotations

import asyncio
import ctypes
import sys
import threading
import time
from collections.abc import Callable, Coroutine
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from ctypes import wintypes

from autogame.automation.wol_sync import notify_wol_event_safely
from autogame.config import Config
from autogame.desktop.bridge import DesktopBridge
from autogame.logger import mlog
from autogame.notify import clear_report, push_wechat, report_sections
from autogame.report_time import format_report_datetime
from autogame.runtime.completion import stop_completion_processes
from autogame.runtime.execution_lock import ExecutionLease, ExecutionLock
from autogame.runtime.power import PowerController
from autogame.runtime.volume import RuntimeMuteController
from autogame.task_manager import TaskManager


_WINDOW_ICON_HANDLE: int | None = None


def _apply_windows_window_icon(title: str, icon_path: Path) -> None:
    """把应用图标设到已显示的原生窗口及 Windows 任务栏。"""

    global _WINDOW_ICON_HANDLE
    if sys.platform != "win32" or not icon_path.is_file():
        return
    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    icon = user32.LoadImageW(None, str(icon_path), 1, 0, 0, 0x0010)
    if not icon:
        mlog.warning("无法加载应用图标：{}", icon_path)
        return
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        mlog.warning("无法定位桌面窗口设置应用图标")
        return
    _WINDOW_ICON_HANDLE = icon
    user32.SendMessageW(hwnd, 0x0080, 0, icon)  # ICON_SMALL
    user32.SendMessageW(hwnd, 0x0080, 1, icon)  # ICON_BIG


class DesktopBackend:
    """在独立线程中运行桌面模式的任务监控事件循环。"""

    def __init__(self, config: Config) -> None:
        self.manager = TaskManager(config)
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._batch_task: asyncio.Task[None] | None = None
        self._batch_running = False
        self._batch_cancel_requested = threading.Event()
        self._batch_cancel_event: asyncio.Event | None = None
        self._batch_target_names: set[str] = set()
        self._instance_lock = ExecutionLock(config.paths.lock_dir)
        self._batch_lease: ExecutionLease | None = None
        self._stop_lock = asyncio.Lock()
        self._power = PowerController()

    @property
    def batch_running(self) -> bool:
        """批量运行流程是否仍在执行，包括完成动作延迟。"""

        return self._batch_running

    def start(self) -> None:
        """启动后台事件循环并等待初始化完成。"""

        self._thread = threading.Thread(
            target=self._thread_main,
            name="autogame-desktop",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout=15):
            raise RuntimeError("桌面后台启动超时")
        if self._error is not None:
            raise RuntimeError(f"桌面后台启动失败：{self._error}") from self._error

    def call(
        self,
        function: Callable[..., Any],
        *args: object,
        timeout: float = 30,
    ) -> Any:
        """在后台事件循环线程执行一个同步方法。"""

        async def invoke() -> Any:
            return function(*args)

        return self.submit(invoke(), timeout=timeout)

    def submit(self, coroutine: Coroutine[Any, Any, Any], timeout: float = 300) -> Any:
        """在线程安全的前提下提交一个异步任务。"""

        if self._loop is None:
            raise RuntimeError("桌面后台尚未启动")
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        return future.result(timeout=timeout)

    def start_batch(
        self,
        completion_action: str | None = None,
        task_names: list[str] | None = None,
        force: bool = False,
        allow_over_quota: bool = False,
    ) -> bool:
        """在后台循环中启动桌面任务，不阻塞页面调用。"""

        async def launch() -> bool:
            if self._batch_running or self._stop_lock.locked():
                return False
            if completion_action not in {
                None,
                "none",
                "sleep",
                "hibernate",
                "shutdown",
            }:
                raise ValueError("无效的完成后动作")
            self._batch_lease = self._instance_lock.acquire("automation-instance")
            if self._batch_lease is None:
                raise RuntimeError("另一个自动化批次正在运行，请等待其结束")
            self._batch_cancel_requested.clear()
            self._batch_cancel_event = asyncio.Event()
            self._batch_running = True
            self._batch_target_names = set(
                task_names
                if task_names is not None
                else (
                    name
                    for name, task in self.manager.config.tasks.items()
                    if task.enabled
                )
            )
            self._batch_task = asyncio.create_task(
                self._run_batch(
                    completion_action,
                    task_names,
                    force,
                    allow_over_quota,
                ),
                name="autogame-desktop-batch",
            )
            self._batch_task.add_done_callback(self._batch_task_finished)
            return True

        return bool(self.submit(launch(), timeout=5))

    def cancel_batch(self) -> None:
        """标记当前批量运行由用户停止，完成后不执行电源动作。"""

        self._batch_cancel_requested.set()
        if self._loop is not None and self._batch_cancel_event is not None:
            self._loop.call_soon_threadsafe(self._batch_cancel_event.set)

    def cancel_task(self, task_name: str) -> None:
        """单任务批量运行被停止时，同时取消它的完成后动作。"""

        if self._batch_running and self._batch_target_names == {task_name}:
            self.cancel_batch()

    async def stop_batch(self, *, close_processes: bool = False) -> tuple[int, tuple[str, ...]]:
        """取消当前桌面批次；在最后一个启动请求返回后再清理目标。"""

        async with self._stop_lock:
            lease = self._batch_lease
            if close_processes and lease is None:
                lease = self._instance_lock.acquire("automation-instance")
                if lease is None:
                    raise RuntimeError("另一个自动化实例正在运行，未关闭其目标进程")
            try:
                self.cancel_batch()
                reason = "用户立即停止目标进程" if close_processes else "用户点击全部停止"
                stopped = await self.manager.stop_active_tasks(reason)
                if self._batch_task and not self._batch_task.done():
                    await self._batch_task
                # 停止请求可能正好到达 adapter.start() 注册进程句柄之前。
                stopped += await self.manager.stop_active_tasks(reason)
                if close_processes:
                    return await asyncio.to_thread(stop_completion_processes)
                return stopped, ()
            finally:
                if lease is not None:
                    lease.release()
                    self._batch_lease = None

    async def _run_batch(
        self,
        completion_action: str | None,
        task_names: list[str] | None,
        force: bool,
        allow_over_quota: bool,
    ) -> None:
        """协调一轮桌面任务的静音、等待和完成后动作。"""

        manager = self.manager
        config = manager.config
        requested = set(task_names) if task_names is not None else None
        targets = [
            name
            for name in config.ordered_task_names
            if name in config.tasks
            and config.tasks[name].enabled
            and (requested is None or name in requested)
        ]
        if not allow_over_quota:
            targets = [name for name in targets if manager.should_run(name)]
        if not targets:
            mlog.info("桌面批量运行没有剩余次数可执行的任务")
            return

        action = completion_action or config.system.completion_action
        should_send_server_chan = (
            task_names is None
            and config.system.server_chan_enabled
            and bool(config.system.server_chan_key)
        )
        if should_send_server_chan:
            clear_report()
        mute_controller = RuntimeMuteController()
        started_at = time.monotonic()
        batch_started_at = datetime.now(tz=timezone.utc)
        mlog.info("桌面批量运行开始：{}", "、".join(targets))
        if task_names is None:
            await asyncio.to_thread(
                notify_wol_event_safely,
                "session_started",
                detail=f"桌面批量运行已启动（{len(targets)} 项）",
            )
        try:
            if config.system.mute_during_automation:
                mute_controller.mute()

            timeout_seconds = config.system.automation_timeout_minutes * 60
            if config.system.task_execution_mode == "sequential":
                for index, task_name in enumerate(targets):
                    if self._batch_cancel_requested.is_set():
                        break
                    if index > 0:
                        remaining = max(
                            0.0,
                            timeout_seconds - (time.monotonic() - started_at),
                        )
                        task_delay = config.tasks[task_name].start_delay_seconds
                        if task_delay >= remaining:
                            await self._wait_for_batch_delay(remaining)
                            await manager.timeout_tasks(set(targets))
                            break
                        if not await self._wait_for_batch_delay(task_delay):
                            break
                    await manager.run_task(
                        task_name,
                        force=force,
                        allow_over_quota=allow_over_quota,
                    )
                    if self._batch_cancel_requested.is_set():
                        break
                    remaining = max(
                        0.0,
                        timeout_seconds - (time.monotonic() - started_at),
                    )
                    task_completed = await manager.wait_for_tasks(
                        {task_name}, remaining
                    )
                    if not task_completed:
                        await manager.timeout_tasks(set(targets[index:]))
                        break
            else:
                offsets: list[tuple[str, float]] = []
                offset_seconds = 0.0
                for index, task_name in enumerate(targets):
                    if index > 0:
                        offset_seconds += config.tasks[task_name].start_delay_seconds
                    offsets.append((task_name, offset_seconds))

                async def launch_at_offset(task_name: str, offset: float) -> None:
                    elapsed = time.monotonic() - started_at
                    if not await self._wait_for_batch_delay(max(0.0, offset - elapsed)):
                        return
                    await manager.run_task(
                        task_name,
                        force=force,
                        allow_over_quota=allow_over_quota,
                    )

                remaining = max(
                    0.0,
                    timeout_seconds - (time.monotonic() - started_at),
                )
                launch_tasks = asyncio.gather(
                    *(launch_at_offset(name, offset) for name, offset in offsets)
                )
                try:
                    await asyncio.wait_for(launch_tasks, timeout=remaining)
                except asyncio.TimeoutError:
                    await manager.timeout_tasks(set(targets))
                else:
                    if self._batch_cancel_requested.is_set():
                        return
                    remaining = max(
                        0.0,
                        timeout_seconds - (time.monotonic() - started_at),
                    )
                    tasks_completed = await manager.wait_for_tasks(
                        set(targets), remaining
                    )
                    if not tasks_completed:
                        await manager.timeout_tasks(set(targets))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            mlog.exception("桌面批量运行异常：{}", exc)
            return
        finally:
            mute_controller.restore()

        if self._batch_cancel_requested.is_set():
            mlog.info("桌面批量运行已停止，不执行完成后动作")
            if task_names is None:
                await asyncio.to_thread(
                    notify_wol_event_safely,
                    "power_canceled",
                    action=action if action != "none" else "shutdown",
                    detail="桌面批量运行已手动停止，保持在线",
                )
            return

        if task_names is not None:
            return
        if config.system.stop_processes_after_completion:
            await asyncio.to_thread(stop_completion_processes)
        if self._batch_cancel_requested.is_set():
            mlog.info("桌面批量运行已停止，跳过剩余完成后动作")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "power_canceled",
                action=action if action != "none" else "shutdown",
                detail="桌面批量运行已手动停止，保持在线",
            )
            return

        results = [manager.get_task_result(name) for name in targets]
        batch_finished_at = datetime.now(tz=timezone.utc)
        completed_count = sum(result["state"] == "completed" for result in results)
        mlog.info("桌面批量运行结束：{}/{} 个任务成功", completed_count, len(targets))
        if should_send_server_chan:
            report_sections(
                self._build_batch_report_sections(
                    results,
                    int(time.monotonic() - started_at),
                    action,
                    config.system.completion_action_delay_seconds,
                    stop_processes_after_completion=config.system.stop_processes_after_completion,
                    started_at=batch_started_at,
                    finished_at=batch_finished_at,
                )
            )
            await asyncio.to_thread(push_wechat, config.system.server_chan_key)
        elif (
            task_names is None
            and config.system.server_chan_enabled
            and not config.system.server_chan_key
        ):
            mlog.warning("已启用 Server 酱通知，但未配置推送 Key")
        if self._batch_cancel_requested.is_set():
            mlog.info("桌面批量运行已停止，跳过电源动作")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "power_canceled",
                action=action if action != "none" else "shutdown",
                detail="桌面批量运行已手动停止，保持在线",
            )
            return
        if action == "none":
            mlog.info("电源动作设为不执行")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "session_completed",
                action="none",
                detail="桌面批量任务已完成，保持在线",
            )
            return
        delay_seconds = config.system.completion_action_delay_seconds
        await asyncio.to_thread(
            notify_wol_event_safely,
            "power_scheduled",
            action=action,
            delay_seconds=delay_seconds,
        )
        executed = await self._power.execute(
            action,
            delay_seconds,
            cancel_event=self._batch_cancel_event,
        )
        if not executed or self._batch_cancel_requested.is_set():
            await asyncio.to_thread(
                notify_wol_event_safely,
                "power_canceled",
                action=action,
                detail="已取消电源倒计时，保持在线",
            )

    async def _wait_for_batch_delay(self, seconds: float) -> bool:
        """等待任务启动间隔；批次停止时立即返回。"""

        if self._batch_cancel_requested.is_set():
            return False
        if seconds <= 0:
            return True
        event = self._batch_cancel_event
        if event is None:
            await asyncio.sleep(seconds)
            return not self._batch_cancel_requested.is_set()
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
            return False
        except asyncio.TimeoutError:
            return not self._batch_cancel_requested.is_set()

    @staticmethod
    def _build_batch_report_sections(
        results: list[dict[str, object]],
        elapsed_seconds: int,
        completion_action: str,
        completion_action_delay_seconds: int,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        stop_processes_after_completion: bool = False,
    ) -> list[str]:
        """为桌面“全部开始”构造 Server 酱报告。"""

        state_names = {
            "completed": "完成",
            "failed": "失败",
            "timed_out": "超时",
            "cooldown": "次数已满",
            "disabled": "已关闭",
        }
        summary = ["任务总结"]
        start_text = format_report_datetime(started_at)
        finish_text = format_report_datetime(finished_at)
        if start_text:
            summary.append(f"开始时间：{start_text}")
        if finish_text:
            summary.append(f"结束时间：{finish_text}")
        summary.append("任务列表：")
        details: list[str] = []
        for result in results:
            name = str(result["name"])
            state = state_names.get(str(result["state"]), str(result["state"]))
            elapsed = max(0, int(round(float(result["elapsed_seconds"]))))
            minutes, seconds = divmod(elapsed, 60)
            duration = f"{minutes} 分 {seconds} 秒"
            lines = [str(line) for line in result.get("lines", [])]
            error = result.get("error")
            error_suffix = (
                f"，原因：{error}"
                if (
                    name == "maaend"
                    and error
                    and str(result["state"]) in {"failed", "timed_out"}
                )
                else ""
            )
            summary.append(f"- {name}：{state}（用时 {duration}{error_suffix}）")
            body = [f"{name}：{state} ({duration})", *lines]
            error = result.get("error")
            if error:
                body.append(f"错误：{error}")
            details.append("\n".join(body))

        minutes, seconds = divmod(max(0, elapsed_seconds), 60)
        summary.append(f"总用时：{minutes} 分 {seconds} 秒")
        completion_steps: list[str] = []
        if stop_processes_after_completion:
            completion_steps.append("停止全部进程")
        if completion_action != "none":
            completion_steps.append(
                f"{completion_action}，延迟 {completion_action_delay_seconds} 秒"
            )
        summary.append(
            "完成后动作：" + (" → ".join(completion_steps) if completion_steps else "不执行")
        )
        return ["\n".join(summary), *details]

    def _batch_task_finished(self, task: asyncio.Task[None]) -> None:
        """回收后台批量任务并记录未处理异常。"""

        self._batch_running = False
        if self._batch_lease is not None and not self._stop_lock.locked():
            self._batch_lease.release()
            self._batch_lease = None
        self._batch_target_names.clear()
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            mlog.error("桌面批量运行后台任务异常：{}", error)

    def stop(self) -> None:
        """请求任务监控和后台线程退出。"""

        if self._loop is not None and self._stop_event is not None:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        if self._thread is not None:
            self._thread.join(timeout=15)

    def _thread_main(self) -> None:
        """在线程中创建和运行异步事件循环。"""

        try:
            asyncio.run(self._run())
        except BaseException as exc:
            self._error = exc
            self._ready.set()

    async def _run(self) -> None:
        """运行任务监控，直到桌面窗口请求停止。"""

        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._ready.set()
        try:
            await self.manager.monitor_loop(self._stop_event)
        finally:
            if self._batch_task is not None and not self._batch_task.done():
                self._batch_task.cancel()
                await asyncio.gather(self._batch_task, return_exceptions=True)
            await self.manager.shutdown()

def run_desktop_app(config: Config) -> None:
    """启动桌面窗口；关闭窗口后停止后台任务管理器。"""

    try:
        import webview
    except ImportError as exc:
        raise RuntimeError(
            "缺少桌面依赖，请执行 uv sync"
        ) from exc

    backend = DesktopBackend(config)
    bridge = DesktopBridge(backend)
    page = Path(__file__).resolve().parent / "ui" / "index.html"
    icon_path = page.parent / "assets" / "autogame.ico"
    backend.start()
    try:
        if sys.platform == "win32":
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("YouBan.Desktop")
        window = webview.create_window(
            "游伴",
            page.as_uri(),
            js_api=bridge,
            width=1280,
            height=820,
            min_size=(960, 640),
            resizable=True,
            frameless=True,
            easy_drag=False,
        )
        bridge._bind_window(window)
        window.events.shown += lambda: _apply_windows_window_icon("游伴", icon_path)
        webview.start(debug=False)
    finally:
        mlog.info("桌面窗口已关闭，正在停止任务管理器")
        backend.stop()
