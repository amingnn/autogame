"""启动 pywebview，并在后台事件循环管理任务。"""

from __future__ import annotations

import asyncio
import ctypes
import os
import sys
import threading
import time
from collections.abc import Callable, Coroutine
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from ctypes import wintypes

from autogame.automation.wol_sync import notify_wol_event_safely
from autogame.batch_executor import execute_task_batch
from autogame.config import Config
from autogame.desktop.bridge import DesktopBridge, LocalAgentClient
from autogame.logger import mlog
from autogame.notify import clear_report, push_wechat, report_sections
from autogame.report_builder import build_session_report_sections
from autogame.runtime.completion import stop_completion_processes
from autogame.runtime.execution_lock import ExecutionLease, ExecutionLock
from autogame.runtime.power import PowerController
from autogame.runtime.volume import RuntimeMuteController
from autogame.task_manager import TaskManager


_WINDOW_ICON_HANDLES: list[int] = []


def _find_process_top_window(user32: Any, title: str) -> int:
    """优先按窗口标题查找句柄，找不到时回退到当前进程的可见顶层窗口。"""

    hwnd = user32.FindWindowW(None, title)
    if hwnd:
        return int(hwnd)

    current_pid = os.getpid()
    found: list[int] = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(candidate: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(candidate):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
        if pid.value == current_pid:
            found.append(int(candidate))
            return False
        return True

    user32.EnumWindows(enum_proc(_callback), 0)
    return found[0] if found else 0


def _apply_windows_window_icon(title: str, icon_path: Path) -> None:
    """把应用图标按系统大小图标规格设到原生窗口及 Windows 任务栏。"""

    if sys.platform != "win32" or not icon_path.is_file():
        return
    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]

    sm_cxicon, sm_cyicon = 11, 12
    sm_cxsmicon, sm_cysmicon = 49, 50
    big_w = max(32, user32.GetSystemMetrics(sm_cxicon))
    big_h = max(32, user32.GetSystemMetrics(sm_cyicon))
    small_w = max(16, user32.GetSystemMetrics(sm_cxsmicon))
    small_h = max(16, user32.GetSystemMetrics(sm_cysmicon))

    lr_loadfromfile = 0x0010
    big_icon = user32.LoadImageW(None, str(icon_path), 1, big_w, big_h, lr_loadfromfile)
    small_icon = user32.LoadImageW(None, str(icon_path), 1, small_w, small_h, lr_loadfromfile)
    if not big_icon and not small_icon:
        mlog.warning("无法加载应用图标：{}", icon_path)
        return

    hwnd = _find_process_top_window(user32, title)
    if not hwnd:
        mlog.warning("无法定位桌面窗口设置应用图标")
        return

    _WINDOW_ICON_HANDLES.clear()
    if small_icon:
        _WINDOW_ICON_HANDLES.append(int(small_icon))
    if big_icon:
        _WINDOW_ICON_HANDLES.append(int(big_icon))

    user32.SendMessageW(hwnd, 0x0080, 0, small_icon or big_icon)  # ICON_SMALL
    user32.SendMessageW(hwnd, 0x0080, 1, big_icon or small_icon)  # ICON_BIG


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
        self._power_cancel_requested = threading.Event()
        self._power_cancel_event: asyncio.Event | None = None
        self._power_pending = False
        self._power_pending_action: str | None = None
        self._batch_planned_power_action: str = "none"
        self._batch_target_names: set[str] = set()
        self._instance_lock = ExecutionLock(config.paths.lock_dir)
        self._batch_lease: ExecutionLease | None = None
        self._stop_lock = asyncio.Lock()
        self._power = PowerController()
        self._ipc_client = LocalAgentClient(config.paths.agent_ipc_file)
        self._agent_attached = False

    @property
    def agent_attached(self) -> bool:
        """当前桌面端是否正通过本机 IPC 协同后台 Agent。"""

        return self._agent_attached

    def set_agent_attached(self, attached: bool) -> None:
        """更新桌面端与后台 Agent 的协同状态标记。"""

        self._agent_attached = bool(attached)

    def is_agent_alive(self) -> bool:
        """探测本机后台 Agent 当前是否存活。"""

        alive = self._ipc_client.is_alive()
        self._agent_attached = alive
        return alive

    @property
    def batch_running(self) -> bool:
        """批量运行流程是否仍在执行，包括完成动作延迟。"""

        return self._batch_running

    @property
    def power_pending(self) -> bool:
        """是否正处于完成后电源倒计时，或当前批次已计划执行电源动作。"""

        return self._power_pending or (
            self._batch_running
            and self._batch_planned_power_action != "none"
            and not self._power_cancel_requested.is_set()
        )

    @property
    def power_pending_action(self) -> str | None:
        """当前待执行或已计划的电源动作名称。"""

        if self._power_pending:
            return self._power_pending_action
        if self.power_pending:
            return self._batch_planned_power_action
        return None

    def start(self) -> None:
        """启动后台事件循环并等待初始化完成；若本机后台 Agent 存活则进入协同模式。"""

        if self._ipc_client.ipc_file.is_file():
            agent_info = self._ipc_client.probe()
            if agent_info is not None:
                self._agent_attached = True
                mlog.info(
                    "检测到后台常驻 Agent（PID {}），桌面端将通过本机 IPC 共享状态与操作",
                    agent_info.get("pid"),
                )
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
        allow_over_quota: bool = False,
        stop_processes: bool | None = None,
        server_chan_enabled: bool | None = None,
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
            self._power_cancel_requested.clear()
            self._power_cancel_event = asyncio.Event()
            self._power_pending = False
            self._power_pending_action = None
            self._batch_planned_power_action = "none"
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
                    allow_over_quota,
                    stop_processes=stop_processes,
                    server_chan_enabled=server_chan_enabled,
                ),
                name="autogame-desktop-batch",
            )
            self._batch_task.add_done_callback(self._batch_task_finished)
            return True

        return bool(self.submit(launch(), timeout=5))

    def cancel_batch(self) -> None:
        """标记当前批量运行由用户停止，完成后不执行电源动作。"""

        self._batch_cancel_requested.set()
        self._power_cancel_requested.set()
        if self._loop is not None:
            if self._batch_cancel_event is not None:
                self._loop.call_soon_threadsafe(self._batch_cancel_event.set)
            if self._power_cancel_event is not None:
                self._loop.call_soon_threadsafe(self._power_cancel_event.set)

    async def cancel_power_action(self) -> tuple[bool, bool]:
        """立即取消等待中的电源倒计时、当前批次电源计划以及 Windows 系统关机倒计时。"""

        had_pending = self.power_pending
        pending_action = self.power_pending_action or "shutdown"
        self._power_cancel_requested.set()
        if self._power_cancel_event is not None:
            self._power_cancel_event.set()
        if had_pending:
            mlog.info("用户立即取消了电源动作：{}", pending_action)
        cancelled_os = await asyncio.to_thread(self._power.abort_system_shutdown)
        if had_pending or cancelled_os:
            await asyncio.to_thread(
                notify_wol_event_safely,
                "power_canceled",
                action=pending_action,
                detail="用户已立即取消电源动作，保持在线",
                schedule_file=self.manager.config.paths.schedule_file,
                config_path=self.manager.config.cfg_path,
            )
        return had_pending, cancelled_os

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
        allow_over_quota: bool,
        *,
        stop_processes: bool | None = None,
        server_chan_enabled: bool | None = None,
    ) -> None:
        """协调一轮桌面任务的静音、等待和完成后动作。"""

        manager = self.manager
        config = manager.config
        schedule_file = config.paths.schedule_file
        is_single_task = task_names is not None
        requested = set(task_names) if is_single_task else None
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

        action = "none" if is_single_task else (completion_action or config.system.completion_action)
        should_stop_processes = (
            False
            if is_single_task
            else (
                bool(stop_processes)
                if stop_processes is not None
                else config.system.stop_processes_after_completion
            )
        )
        effective_server_chan = (
            False
            if is_single_task
            else (
                bool(server_chan_enabled)
                if server_chan_enabled is not None
                else config.system.server_chan_enabled
            )
        )
        if self._power_cancel_event is None:
            self._power_cancel_event = asyncio.Event()
        self._batch_planned_power_action = action
        send_key = config.system.server_chan_key_value
        should_send_server_chan = effective_server_chan and bool(send_key)
        if should_send_server_chan:
            clear_report()
        mute_controller = RuntimeMuteController()
        started_at = time.monotonic()
        batch_started_at = datetime.now(tz=timezone.utc)
        timed_out = False
        mlog.info("桌面批量运行开始：{}", "、".join(targets))
        if task_names is None:
            await asyncio.to_thread(
                notify_wol_event_safely,
                "session_started",
                detail=f"桌面批量运行已启动（{len(targets)} 项）",
                schedule_file=schedule_file,
                config_path=config.cfg_path,
            )
        try:
            if config.system.mute_during_automation:
                mute_controller.mute()
            timed_out = await execute_task_batch(
                manager,
                config,
                targets,
                allow_over_quota=allow_over_quota,
                cancel_requested=self._batch_cancel_requested,
                cancel_event=self._batch_cancel_event,
            )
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
                    schedule_file=schedule_file,
                    config_path=config.cfg_path,
                )
            return

        if is_single_task:
            return
        if should_stop_processes:
            await asyncio.to_thread(stop_completion_processes)
        if self._batch_cancel_requested.is_set():
            mlog.info("桌面批量运行已停止，跳过剩余完成后动作")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "power_canceled",
                action=action if action != "none" else "shutdown",
                detail="桌面批量运行已手动停止，保持在线",
                schedule_file=schedule_file,
                config_path=config.cfg_path,
            )
            return

        results = [manager.get_task_result(name) for name in targets]
        batch_finished_at = datetime.now(tz=timezone.utc)
        completed_count = sum(result["state"] == "completed" for result in results)
        mlog.info("桌面批量运行结束：{}/{} 个任务成功", completed_count, len(targets))
        if should_send_server_chan:
            report_sections(
                build_session_report_sections(
                    config,
                    results,
                    int(time.monotonic() - started_at),
                    timed_out=timed_out,
                    completion_action=action,
                    completion_action_enabled=(should_stop_processes or action != "none"),
                    started_at=batch_started_at,
                    finished_at=batch_finished_at,
                )
            )
            await asyncio.to_thread(push_wechat, send_key)
        elif effective_server_chan and not send_key:
            mlog.warning("已启用 Server 酱通知，但未配置推送 Key")
        if self._batch_cancel_requested.is_set() or self._power_cancel_requested.is_set():
            mlog.info("电源动作已被用户取消，跳过执行")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "power_canceled",
                action=action if action != "none" else "shutdown",
                detail="电源动作已手动取消，保持在线",
                schedule_file=schedule_file,
                config_path=config.cfg_path,
            )
            return
        if action == "none":
            mlog.info("电源动作设为不执行")
            await asyncio.to_thread(
                notify_wol_event_safely,
                "session_completed",
                action="none",
                detail="桌面批量任务已完成，保持在线",
                schedule_file=schedule_file,
                config_path=config.cfg_path,
            )
            return
        delay_seconds = config.system.completion_action_delay_seconds
        await asyncio.to_thread(
            notify_wol_event_safely,
            "power_scheduled",
            action=action,
            delay_seconds=delay_seconds,
            schedule_file=schedule_file,
            config_path=config.cfg_path,
        )
        self._power_pending = True
        self._power_pending_action = action
        try:
            executed = await self._power.execute(
                action,
                delay_seconds,
                cancel_event=self._power_cancel_event,
            )
        finally:
            self._power_pending = False
            self._power_pending_action = None
        if not executed or self._batch_cancel_requested.is_set() or self._power_cancel_requested.is_set():
            await asyncio.to_thread(
                notify_wol_event_safely,
                "power_canceled",
                action=action,
                detail="已取消电源倒计时，保持在线",
                schedule_file=schedule_file,
                config_path=config.cfg_path,
            )

    def _batch_task_finished(self, task: asyncio.Task[None]) -> None:
        """回收后台批量任务并记录未处理异常。"""

        self._batch_running = False
        self._power_pending = False
        self._power_pending_action = None
        self._batch_planned_power_action = "none"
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
            # 协同模式下后台 Agent 独立托管任务，关闭桌面窗口时不中断其运行。
            if not self._agent_attached or self.manager.active_task_names:
                await self.manager.shutdown()

def run_desktop_app(config: Config) -> None:
    """启动桌面窗口；独立模式下关闭窗口后停止任务管理器，协同模式下保持后台 Agent 运行。"""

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
            background_color="#f5f5f7",
        )
        bridge._bind_window(window)
        window.events.shown += lambda: _apply_windows_window_icon("游伴", icon_path)
        webview.start(debug=False)
    finally:
        if backend.agent_attached or backend.is_agent_alive():
            mlog.info("桌面窗口已关闭，后台 Agent 与运行中任务保持运行")
        else:
            mlog.info("桌面窗口已关闭，正在停止任务管理器")
        backend.stop()
