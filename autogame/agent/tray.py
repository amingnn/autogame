"""Windows 轻量原生系统托盘（纯 ctypes Shell_NotifyIconW，非 Windows 优雅降级）。"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil

from autogame.logger import mlog
from autogame.runtime.execution_lock import ExecutionLock


_WM_USER = 0x0400
_WM_TRAYICON = _WM_USER + 20
_WM_COMMAND = 0x0111
_WM_CLOSE = 0x0010
_WM_DESTROY = 0x0002
_WM_NULL = 0x0000
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205
_WM_CONTEXTMENU = 0x007B

_NIM_ADD = 0x00000000
_NIM_MODIFY = 0x00000001
_NIM_DELETE = 0x00000002
_NIF_MESSAGE = 0x00000001
_NIF_ICON = 0x00000002
_NIF_TIP = 0x00000004

_MF_STRING = 0x00000000
_MF_SEPARATOR = 0x00000800
_TPM_LEFTALIGN = 0x0000
_TPM_BOTTOMALIGN = 0x0020
_TPM_RIGHTBUTTON = 0x0002

_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010
_LR_DEFAULTSIZE = 0x0040
_IDI_APPLICATION = 32512

_ID_OPEN_WINDOW = 1001
_ID_RUN_ALL = 1002
_ID_EXIT = 1003
_ID_RESTART = 1004

_SW_SHOW = 5
_SW_RESTORE = 9
_ASFW_ANY = 0xFFFFFFFF

_DESKTOP_WINDOW_FILENAME = "desktop-window.json"
_DESKTOP_LAUNCH_LOCK = threading.Lock()
_DESKTOP_PROCS: dict[Path, Any] = {}


def desktop_window_state_file(project_root: Path) -> Path:
    """返回前台桌面窗口状态发现文件路径。"""

    return Path(project_root) / "data" / _DESKTOP_WINDOW_FILENAME


def read_desktop_window_state(project_root: Path) -> dict[str, Any] | None:
    """读取前台桌面窗口状态（pid / hwnd / title）；缺失或损坏时返回 None。"""

    path = desktop_window_state_file(project_root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        pid = int(raw.get("pid") or 0)
        hwnd = int(raw.get("hwnd") or 0)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    return {
        "pid": pid,
        "hwnd": max(0, hwnd),
        "title": str(raw.get("title") or "游伴"),
    }


def write_desktop_window_state(
    project_root: Path,
    *,
    pid: int,
    hwnd: int = 0,
    title: str = "游伴",
) -> None:
    """原子写入前台桌面窗口 PID 与 HWND，供后台 Agent 去重与前置唤起。"""

    path = desktop_window_state_file(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": int(pid),
        "hwnd": max(0, int(hwnd)),
        "title": str(title or "游伴"),
    }
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def clear_desktop_window_state(
    project_root: Path,
    *,
    pid: int | None = None,
) -> None:
    """清理前台桌面窗口状态文件；指定 pid 时仅删除归属该进程或已陈旧的文件。"""

    path = desktop_window_state_file(project_root)
    if not path.exists():
        return
    if pid is not None:
        info = read_desktop_window_state(project_root)
        if info is not None and info["pid"] != int(pid):
            return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _find_top_window_for_pid(user32: Any, pid: int, title: str = "游伴") -> int:
    """在 Windows 下查找指定进程对应的顶层窗口句柄（64 位安全签名）。"""

    from ctypes import wintypes

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    exact_visible: list[int] = []
    other_visible: list[int] = []
    exact_hidden: list[int] = []
    enum_proc = (
        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        if hasattr(ctypes, "WINFUNCTYPE")
        else ctypes.CFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    )
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    def _callback(candidate: int, _lparam: int) -> bool:
        proc_id = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(candidate, ctypes.byref(proc_id))
        if proc_id.value != pid:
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


def _activate_windows_hwnd(hwnd: int, pid: int = 0) -> bool:
    """在 Windows 下还原并前置指定窗口句柄（64 位安全签名）。"""

    if sys.platform != "win32":
        return False
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    target = int(hwnd or 0)
    if target and not user32.IsWindow(target):
        target = 0
    if not target and pid > 0:
        target = _find_top_window_for_pid(user32, int(pid))
    if not target:
        return False

    if user32.IsIconic(target):
        user32.ShowWindow(target, _SW_RESTORE)
    else:
        user32.ShowWindow(target, _SW_SHOW)
    user32.AllowSetForegroundWindow(int(pid) if pid > 0 else _ASFW_ANY)
    user32.BringWindowToTop(target)
    user32.SetForegroundWindow(target)
    return True


def activate_existing_desktop_window(
    project_root: Path,
    *,
    title: str = "游伴",
) -> bool:
    """检测并前置已运行的前台桌面窗口；陈旧记录自动清理。"""

    info = read_desktop_window_state(project_root)
    if info is None:
        return False
    pid = int(info["pid"])
    if not psutil.pid_exists(pid):
        clear_desktop_window_state(project_root, pid=pid)
        return False
    if sys.platform != "win32":
        return True
    hwnd = int(info["hwnd"])
    if not hwnd:
        try:
            hwnd = _find_top_window_for_pid(ctypes.windll.user32, pid, title=title)
        except Exception:
            hwnd = 0
    if hwnd:
        try:
            _activate_windows_hwnd(hwnd, pid=pid)
        except Exception as exc:
            mlog.warning("唤起已有游伴窗口失败：{}", exc)
    return True


def _resolve_pythonw_executable(project_root: Path) -> str:
    """优先解析虚拟环境下的 pythonw.exe，避免拉起子进程闪黑框。"""

    executable = sys.executable
    if sys.platform == "win32":
        venv_pythonw = project_root / ".venv" / "Scripts" / "pythonw.exe"
        if venv_pythonw.is_file():
            return str(venv_pythonw)
        if executable.lower().endswith("python.exe"):
            candidate = Path(executable).with_name("pythonw.exe")
            if candidate.is_file():
                return str(candidate)
    return executable


def _build_silent_popen_kwargs(project_root: Path) -> dict[str, Any]:
    """构造静默无控制台闪窗的 subprocess.Popen 参数。"""

    popen_kwargs: dict[str, Any] = {
        "cwd": str(project_root),
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        # 不得将 CREATE_NO_WINDOW 与 DETACHED_PROCESS 混用，否则 Win32 会忽略 CREATE_NO_WINDOW。
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
        if startupinfo_cls is not None:
            startupinfo = startupinfo_cls()
            startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
            startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
            popen_kwargs["startupinfo"] = startupinfo
    return popen_kwargs


def launch_desktop_window(project_root: Path) -> bool:
    """以单实例方式静默拉起游伴桌面窗口；已有实例时仅唤起前置。"""

    main_script = project_root / "main.py"
    if not main_script.is_file():
        mlog.warning("未找到桌面启动入口：{}", main_script)
        return False

    resolved_root = project_root.resolve()
    with _DESKTOP_LAUNCH_LOCK:
        tracked = _DESKTOP_PROCS.get(resolved_root)
        if tracked is not None:
            try:
                if tracked.poll() is None:
                    activate_existing_desktop_window(project_root)
                    return False
            except Exception:
                pass
            _DESKTOP_PROCS.pop(resolved_root, None)

        if activate_existing_desktop_window(project_root):
            return False

        probe_lease = ExecutionLock(project_root / "data" / "locks").acquire("desktop-window")
        if probe_lease is None:
            activate_existing_desktop_window(project_root)
            return False
        probe_lease.release()

        executable = _resolve_pythonw_executable(project_root)
        popen_kwargs = _build_silent_popen_kwargs(project_root)
        try:
            proc = subprocess.Popen(  # noqa: S603
                [executable, str(main_script)],
                **popen_kwargs,
            )
            if proc is not None and hasattr(proc, "poll"):
                _DESKTOP_PROCS[resolved_root] = proc
            return True
        except OSError as exc:
            mlog.warning("启动游伴桌面窗口失败：{}", exc)
            return False


def launch_agent_process(
    project_root: Path,
    *,
    no_tray: bool = False,
) -> subprocess.Popen[Any] | None:
    """以独立静默进程拉起后台常驻 Agent。"""

    main_script = project_root / "main.py"
    if not main_script.is_file():
        mlog.warning("未找到后台 Agent 启动入口：{}", main_script)
        return None

    executable = _resolve_pythonw_executable(project_root)
    popen_kwargs = _build_silent_popen_kwargs(project_root)
    args = [executable, str(main_script), "--agent"]
    if no_tray:
        args.append("--no-tray")
    try:
        return subprocess.Popen(args, **popen_kwargs)  # noqa: S603
    except OSError as exc:
        mlog.warning("启动后台 Agent 进程失败：{}", exc)
        return None


class AgentTray:
    """Windows 原生托盘封装；非 Windows 平台或禁用时为空实现。"""

    def __init__(
        self,
        *,
        project_root: Path,
        on_open_window: Callable[[], None] | None = None,
        on_run_all: Callable[[], None] | None = None,
        on_restart: Callable[[], None] | None = None,
        on_exit: Callable[[], None] | None = None,
        tooltip: str = "AutoGame 游伴后台 Agent",
        enabled: bool = True,
    ) -> None:
        self._project_root = Path(project_root)
        self._on_open_window = on_open_window or (lambda: launch_desktop_window(self._project_root))
        self._on_run_all = on_run_all
        self._on_restart = on_restart
        self._on_exit = on_exit
        self._tooltip = tooltip[:127]
        self._enabled = bool(enabled and sys.platform == "win32")
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._running = False
        self._ready = threading.Event()
        self._wndproc_ref: Any = None

    @property
    def active(self) -> bool:
        return self._running

    def start(self) -> bool:
        """启动托盘消息循环线程；非 Windows 或禁用时返回 False。"""

        if not self._enabled:
            return False
        if self._running:
            return True
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run_windows_tray,
            name="autogame-agent-tray",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self._running

    def update_tooltip(self, tooltip: str) -> None:
        """更新托盘悬停提示文本。"""

        self._tooltip = str(tooltip or "")[:127]
        if not self._enabled or not self._running or not self._hwnd:
            return
        try:
            self._modify_notify_icon(self._hwnd, self._tooltip)
        except Exception:
            pass

    def stop(self) -> None:
        """优雅销毁托盘图标并退出消息循环线程。"""

        if not self._enabled:
            return
        hwnd = self._hwnd
        if hwnd:
            try:
                from ctypes import wintypes

                post_message = ctypes.windll.user32.PostMessageW
                post_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                post_message.restype = wintypes.BOOL
                post_message(hwnd, _WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        self._running = False

    def _run_windows_tray(self) -> None:
        if sys.platform != "win32":
            self._ready.set()
            return
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        # 显式声明 64 位句柄签名，避免 HINSTANCE/HWND/HICON 被截断为 32 位整型。
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        user32.LoadIconW.restype = wintypes.HICON
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", GUID),
                ("hBalloonIcon", wintypes.HICON),
            ]

        WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        def show_context_menu(hwnd: int) -> None:
            menu = user32.CreatePopupMenu()
            if not menu:
                return
            try:
                user32.AppendMenuW(menu, _MF_STRING, _ID_OPEN_WINDOW, "打开游伴窗口")
                user32.AppendMenuW(menu, _MF_STRING, _ID_RUN_ALL, "全部运行")
                user32.AppendMenuW(menu, _MF_SEPARATOR, 0, None)
                user32.AppendMenuW(menu, _MF_STRING, _ID_RESTART, "重启后台 Agent")
                user32.AppendMenuW(menu, _MF_STRING, _ID_EXIT, "退出")
                pt = POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                user32.TrackPopupMenu(
                    menu,
                    _TPM_LEFTALIGN | _TPM_BOTTOMALIGN | _TPM_RIGHTBUTTON,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
                user32.PostMessageW(hwnd, _WM_NULL, 0, 0)
            finally:
                user32.DestroyMenu(menu)

        def wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_TRAYICON:
                event = lparam & 0xFFFF
                if event in (_WM_RBUTTONUP, _WM_CONTEXTMENU):
                    show_context_menu(hwnd)
                    return 0
                if event == _WM_LBUTTONDBLCLK:
                    self._invoke_safe(self._on_open_window)
                    return 0
            elif msg == _WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == _ID_OPEN_WINDOW:
                    self._invoke_safe(self._on_open_window)
                elif cmd == _ID_RUN_ALL:
                    self._invoke_safe(self._on_run_all)
                elif cmd == _ID_RESTART:
                    self._invoke_safe(self._on_restart)
                    user32.DestroyWindow(hwnd)
                elif cmd == _ID_EXIT:
                    self._invoke_safe(self._on_exit)
                    user32.DestroyWindow(hwnd)
                return 0
            elif msg == _WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == _WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        hinstance = kernel32.GetModuleHandleW(None)
        class_name = f"AutoGameAgentTrayWindow_{threading.get_ident()}"
        self._wndproc_ref = WNDPROC(wnd_proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0,
            class_name,
            "AutoGameAgentTray",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            hinstance,
            None,
        )
        if not hwnd:
            mlog.warning("创建系统托盘消息窗口失败")
            self._ready.set()
            return

        icon_path = self._project_root / "autogame" / "desktop" / "ui" / "assets" / "autogame.ico"
        hicon = 0
        if icon_path.is_file():
            hicon = user32.LoadImageW(
                None,
                str(icon_path),
                _IMAGE_ICON,
                16,
                16,
                _LR_LOADFROMFILE | _LR_DEFAULTSIZE,
            )
        if not hicon:
            hicon = user32.LoadIconW(None, _IDI_APPLICATION)

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
        nid.uCallbackMessage = _WM_TRAYICON
        nid.hIcon = hicon
        nid.szTip = self._tooltip
        shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid))

        self._hwnd = int(hwnd)
        self._running = True
        self._ready.set()

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(nid))
            except Exception:
                pass
            if hicon and icon_path.is_file():
                try:
                    user32.DestroyIcon(hicon)
                except Exception:
                    pass
            try:
                user32.UnregisterClassW(class_name, hinstance)
            except Exception:
                pass
            self._hwnd = 0
            self._running = False

    def _modify_notify_icon(self, hwnd: int, tooltip: str) -> None:
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", GUID),
                ("hBalloonIcon", wintypes.HICON),
            ]

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = _NIF_TIP
        nid.szTip = tooltip[:127]
        ctypes.windll.shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid))

    @staticmethod
    def _invoke_safe(callback: Callable[[], None] | None) -> None:
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:
            mlog.warning("托盘菜单回调执行异常：{}", exc)
