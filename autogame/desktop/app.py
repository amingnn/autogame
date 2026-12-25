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

from autogame.agent.tray import (
    activate_existing_desktop_window,
    clear_desktop_window_state,
    launch_agent_process,
    write_desktop_window_state,
)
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


_WINDOW_ICON_HANDLES: dict[str, tuple[int, int]] = {}
_WINDOW_ICON_REFS: dict[str, Any] = {}


def _set_windows_app_user_model_id(app_id: str) -> None:
    """在创建窗口前声明独立 AppUserModelID，避免任务栏归组到 pythonw 默认图标。"""

    if sys.platform != "win32":
        return
    try:
        func = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        func.argtypes = [wintypes.LPCWSTR]
        func.restype = getattr(ctypes, "HRESULT", ctypes.c_long)
        func(app_id)
    except Exception as exc:
        mlog.warning("设置 AppUserModelID 失败：{}", exc)


def _find_process_top_window(user32: Any, title: str) -> int:
    """仅查找当前进程的顶层窗口，优先返回标题匹配的可见窗口。"""

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    current_pid = os.getpid()
    exact_visible: list[int] = []
    other_visible: list[int] = []
    exact_hidden: list[int] = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM) if hasattr(ctypes, "WINFUNCTYPE") else ctypes.CFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    def _callback(candidate: int, _lparam: int) -> bool:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
        if pid.value != current_pid:
            return True
        visible = bool(user32.IsWindowVisible(candidate))
        length = int(user32.GetWindowTextLengthW(candidate) or 0)
        win_title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(candidate, buf, length + 1)
            win_title = buf.value
        if win_title == title:
            if visible:
                exact_visible.append(int(candidate))
            else:
                exact_hidden.append(int(candidate))
        elif visible:
            other_visible.append(int(candidate))
        return True

    user32.EnumWindows(enum_proc(_callback), 0)
    if exact_visible:
        return exact_visible[0]
    if other_visible:
        return other_visible[0]
    if exact_hidden:
        return exact_hidden[0]
    return 0


def _apply_winforms_window_icon(window: Any, icon_path: Path) -> int:
    """尝试通过 pywebview WinForms native.Icon 设置图标并返回窗口 HWND。"""

    native = getattr(window, "native", None) if window is not None else None
    if native is None:
        return 0

    hwnd = 0
    raw_handle = getattr(native, "Handle", None)
    if raw_handle is not None:
        try:
            hwnd = int(raw_handle.ToInt64()) if hasattr(raw_handle, "ToInt64") else int(raw_handle)
        except (TypeError, ValueError, OverflowError):
            hwnd = 0

    try:
        import clr  # type: ignore[import-not-found]

        clr.AddReference("System.Drawing")
        clr.AddReference("System.Windows.Forms")
        from System.Drawing import Icon as NetIcon  # type: ignore[import-not-found]
        from System.Windows.Forms import MethodInvoker  # type: ignore[import-not-found]

        cache_key = str(icon_path.resolve())
        net_icon = _WINDOW_ICON_REFS.get(cache_key)
        if net_icon is None:
            net_icon = NetIcon(str(icon_path))
            _WINDOW_ICON_REFS[cache_key] = net_icon

        def _assign() -> None:
            if hasattr(native, "ShowIcon"):
                native.ShowIcon = True
            native.Icon = net_icon

        if getattr(native, "InvokeRequired", False):
            native.Invoke(MethodInvoker(_assign))
        else:
            _assign()
    except Exception:
        pass
    return hwnd


def _apply_windows_window_icon(
    title: str,
    icon_path: Path,
    window: Any = None,
) -> bool:
    """把应用图标按 64 位安全签名设到 WinForms Form、WM_SETICON 与窗口类图标。"""

    if sys.platform != "win32" or not icon_path.is_file():
        return False
    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    set_class_long = getattr(user32, "SetClassLongPtrW", None) or getattr(
        user32, "SetClassLongW", None
    )
    if set_class_long is not None:
        set_class_long.restype = ctypes.c_ssize_t
        set_class_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]

    cache_key = str(icon_path.resolve())
    cached = _WINDOW_ICON_HANDLES.get(cache_key)
    if cached is not None:
        big_icon, small_icon = cached
    else:
        sm_cxicon, sm_cyicon = 11, 12
        sm_cxsmicon, sm_cysmicon = 49, 50
        big_w = max(32, int(user32.GetSystemMetrics(sm_cxicon)))
        big_h = max(32, int(user32.GetSystemMetrics(sm_cyicon)))
        small_w = max(16, int(user32.GetSystemMetrics(sm_cxsmicon)))
        small_h = max(16, int(user32.GetSystemMetrics(sm_cysmicon)))
        lr_loadfromfile = 0x0010
        big_icon = int(user32.LoadImageW(None, str(icon_path), 1, big_w, big_h, lr_loadfromfile) or 0)
        small_icon = int(user32.LoadImageW(None, str(icon_path), 1, small_w, small_h, lr_loadfromfile) or 0)
        if not big_icon and not small_icon:
            mlog.warning("无法加载应用图标：{}", icon_path)
            return False
        _WINDOW_ICON_HANDLES[cache_key] = (big_icon, small_icon)

    hwnd = _apply_winforms_window_icon(window, icon_path)
    if not hwnd:
        for attempt in range(3):
            hwnd = _find_process_top_window(user32, title)
            if hwnd:
                break
            if attempt < 2:
                time.sleep(0.08)
    if not hwnd:
        mlog.warning("无法定位桌面窗口设置应用图标")
        return False

    small_handle = small_icon or big_icon
    big_handle = big_icon or small_icon
    wm_seticon = 0x0080
    user32.SendMessageW(hwnd, wm_seticon, 0, small_handle)  # ICON_SMALL
    user32.SendMessageW(hwnd, wm_seticon, 1, big_handle)  # ICON_BIG
    user32.SendMessageW(hwnd, wm_seticon, 2, small_handle)  # ICON_SMALL2
    if set_class_long is not None:
        set_class_long(hwnd, -14, big_handle)  # GCLP_HICON
        set_class_long(hwnd, -34, small_handle)  # GCLP_HICONSM
    return True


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

def ensure_agent_running(
    config: Config,
    *,
    timeout: float = 8.0,
    poll_interval: float = 0.15,
) -> dict[str, Any] | None:
    """确保本机唯一后台 Agent 存活；未运行时静默拉起并等待 IPC 就绪。"""

    client = LocalAgentClient(config.paths.agent_ipc_file)
    info = client.probe()
    if info is not None:
        return info

    launch_agent_process(config.paths.root)
    deadline = time.monotonic() + max(0.2, float(timeout))
    interval = max(0.05, float(poll_interval))
    while time.monotonic() < deadline:
        time.sleep(interval)
        info = client.probe(timeout=0.6)
        if info is not None:
            return info
    mlog.warning("等待后台 Agent IPC 就绪超时（{:.1f}s），桌面端暂以降级模式运行", timeout)
    return None


def _handle_desktop_window_closed(
    backend: DesktopBackend,
    *,
    force_exit_agent: bool = False,
    wait_timeout: float = 2.0,
) -> bool:
    """按配置决定关闭桌面窗口时保留后台 Agent 常驻托盘还是通知其退出。"""

    action = str(getattr(backend.manager.config.system, "close_window_action", "tray") or "tray")
    should_exit = bool(force_exit_agent) or action == "exit"
    if not should_exit:
        return False

    client = LocalAgentClient(backend.manager.config.paths.agent_ipc_file)
    if client.probe() is None:
        return False
    client.post_action("/ipc/shutdown", {}, timeout=2.0)
    deadline = time.monotonic() + max(0.1, float(wait_timeout))
    while time.monotonic() < deadline:
        if client.probe(timeout=0.3) is None:
            break
        time.sleep(0.08)
    backend.set_agent_attached(False)
    mlog.info("桌面窗口已关闭，已按设置退出后台 Agent")
    return True


def _extract_desktop_hwnd(window: Any, title: str = "游伴") -> int:
    """从 pywebview 窗口对象或当前进程顶层窗口提取 HWND。"""

    native = getattr(window, "native", None) if window is not None else None
    raw_handle = getattr(native, "Handle", None) if native is not None else None
    if raw_handle is not None:
        try:
            hwnd = int(raw_handle.ToInt64()) if hasattr(raw_handle, "ToInt64") else int(raw_handle)
            if hwnd > 0:
                return hwnd
        except (TypeError, ValueError, OverflowError):
            pass
    if sys.platform == "win32":
        try:
            return int(_find_process_top_window(ctypes.windll.user32, title) or 0)
        except Exception:
            return 0
    return 0


def run_desktop_app(config: Config) -> None:
    """启动桌面窗口并优先附着到唯一后台 Agent；关闭窗口行为由 close_window_action 决定。"""

    desktop_lease = ExecutionLock(config.paths.lock_dir).acquire("desktop-window")
    if desktop_lease is None:
        activate_existing_desktop_window(config.paths.root)
        mlog.info("检测到已有游伴桌面窗口正在运行，已尝试唤起至前台")
        return

    _set_windows_app_user_model_id("YouBan.Desktop")
    backend: DesktopBackend | None = None
    bridge: DesktopBridge | None = None
    try:
        try:
            import webview
        except ImportError as exc:
            raise RuntimeError(
                "缺少桌面依赖，请执行 uv sync"
            ) from exc

        write_desktop_window_state(config.paths.root, pid=os.getpid(), hwnd=0)
        ensure_agent_running(config)
        backend = DesktopBackend(config)
        bridge = DesktopBridge(backend)
        page = Path(__file__).resolve().parent / "ui" / "index.html"
        icon_path = page.parent / "assets" / "autogame.ico"
        backend.start()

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

        def _sync_window_state() -> None:
            _apply_windows_window_icon("游伴", icon_path, window=window)
            hwnd = _extract_desktop_hwnd(window, "游伴")
            write_desktop_window_state(config.paths.root, pid=os.getpid(), hwnd=hwnd)

        window.events.shown += _sync_window_state
        window.events.loaded += _sync_window_state
        webview.start(debug=False)
    finally:
        if backend is not None:
            exited_agent = _handle_desktop_window_closed(
                backend,
                force_exit_agent=bool(bridge.exit_agent_on_close) if bridge is not None else False,
            )
            if not exited_agent and (backend.agent_attached or backend.is_agent_alive()):
                mlog.info("桌面窗口已关闭，后台 Agent 与运行中任务保持运行")
            elif not exited_agent:
                mlog.info("桌面窗口已关闭，正在停止任务管理器")
            backend.stop()
        clear_desktop_window_state(config.paths.root, pid=os.getpid())
        desktop_lease.release()
