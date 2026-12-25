"""Windows 轻量原生系统托盘（纯 ctypes Shell_NotifyIconW，非 Windows 优雅降级）。"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from autogame.logger import mlog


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


def launch_desktop_window(project_root: Path) -> None:
    """以独立进程拉起游伴桌面窗口（避免在 Agent 进程内导入 pywebview）。"""

    main_script = project_root / "main.py"
    if not main_script.is_file():
        mlog.warning("未找到桌面启动入口：{}", main_script)
        return

    executable = _resolve_pythonw_executable(project_root)
    popen_kwargs = _build_silent_popen_kwargs(project_root)
    try:
        subprocess.Popen(  # noqa: S603
            [executable, str(main_script)],
            **popen_kwargs,
        )
    except OSError as exc:
        mlog.warning("启动游伴桌面窗口失败：{}", exc)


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
