"""封装自动化完成后的 Windows 电源操作。"""

from __future__ import annotations

import asyncio
import ctypes
import platform
import subprocess
from ctypes import wintypes
from typing import Literal

from autogame.logger import mlog


PowerAction = Literal["shutdown", "sleep", "hibernate", "none"]


class _Luid(ctypes.Structure):
    _fields_ = (("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32))


class _LuidAndAttributes(ctypes.Structure):
    _fields_ = (("Luid", _Luid), ("Attributes", ctypes.c_uint32))


class _TokenPrivileges(ctypes.Structure):
    _fields_ = (
        ("PrivilegeCount", ctypes.c_uint32),
        ("Privileges", _LuidAndAttributes * 1),
    )


def _enter_sleep_state() -> None:
    """启用关机权限并通过 PowrProf API 让 Windows 进入睡眠。"""

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    powrprof = ctypes.WinDLL("powrprof", use_last_error=True)

    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.LookupPrivilegeValueW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.POINTER(_Luid),
    ]
    advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
    advapi32.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE,
        wintypes.BOOL,
        ctypes.POINTER(_TokenPrivileges),
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    token = wintypes.HANDLE()
    process = kernel32.GetCurrentProcess()
    if not advapi32.OpenProcessToken(
        process,
        0x20 | 0x8,  # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY
        ctypes.byref(token),
    ):
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        luid = _Luid()
        if not advapi32.LookupPrivilegeValueW(
            None,
            "SeShutdownPrivilege",
            ctypes.byref(luid),
        ):
            raise ctypes.WinError(ctypes.get_last_error())

        privileges = _TokenPrivileges()
        privileges.PrivilegeCount = 1
        privileges.Privileges[0].Luid = luid
        privileges.Privileges[0].Attributes = 0x2  # SE_PRIVILEGE_ENABLED
        ctypes.set_last_error(0)
        if not advapi32.AdjustTokenPrivileges(
            token,
            False,
            ctypes.byref(privileges),
            0,
            None,
            None,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 1300:  # ERROR_NOT_ALL_ASSIGNED
            raise OSError("当前 Windows 帐户没有系统睡眠权限")

        set_suspend_state = powrprof.SetSuspendState
        set_suspend_state.argtypes = [
            wintypes.BOOLEAN,
            wintypes.BOOLEAN,
            wintypes.BOOLEAN,
        ]
        set_suspend_state.restype = wintypes.BOOLEAN
        ctypes.set_last_error(0)
        if not set_suspend_state(False, False, False):
            error_code = ctypes.get_last_error()
            if error_code:
                raise ctypes.WinError(error_code)
            raise OSError("Windows 未能进入睡眠状态")
    finally:
        kernel32.CloseHandle(token)


class PowerController:
    """按配置延迟执行关机、睡眠或休眠。"""

    async def execute(
        self,
        action: PowerAction,
        delay_seconds: int,
        cancel_event: asyncio.Event | None = None,
    ) -> bool:
        """执行电源动作；被用户取消返回 ``False``，否则返回 ``True``。"""

        if action == "none":
            mlog.info("任务完成，不执行系统电源操作")
            return True
        if cancel_event is not None and cancel_event.is_set():
            return False
        if platform.system() != "Windows":
            mlog.warning("当前系统不支持配置的电源操作：{}", action)
            return True

        mlog.info("系统将在 {} 秒后执行 {}", delay_seconds, action)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if action == "shutdown":
            if cancel_event is not None and delay_seconds:
                if await self._wait_or_cancel(delay_seconds, cancel_event):
                    return False
                delay_seconds = 0
            subprocess.Popen(
                ["shutdown", "/s", "/t", str(delay_seconds)],
                creationflags=creationflags,
            )
            return True

        if delay_seconds:
            if cancel_event is None:
                await asyncio.sleep(delay_seconds)
            elif await self._wait_or_cancel(delay_seconds, cancel_event):
                return False
        if action == "hibernate":
            subprocess.Popen(["shutdown", "/h"], creationflags=creationflags)
        elif action == "sleep":
            try:
                await asyncio.to_thread(_enter_sleep_state)
            except Exception as exc:
                mlog.error("执行系统睡眠失败：{}", exc)
                return False
        return True

    @staticmethod
    def abort_system_shutdown() -> bool:
        """尝试取消 Windows 系统中已排队的关机倒计时（shutdown /a）。"""

        if platform.system() != "Windows":
            return False
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            result = subprocess.run(
                ["shutdown", "/a"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=creationflags,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            mlog.warning("尝试取消系统关机倒计时失败：{}", exc)
            return False
        if result.returncode == 0:
            mlog.info("已通过 shutdown /a 取消 Windows 系统关机倒计时")
            return True
        return False

    @staticmethod
    async def _wait_or_cancel(
        delay_seconds: int,
        cancel_event: asyncio.Event,
    ) -> bool:
        """等待电源动作延迟；返回 ``True`` 表示用户取消。"""

        try:
            await asyncio.wait_for(cancel_event.wait(), timeout=delay_seconds)
        except asyncio.TimeoutError:
            return False
        mlog.info("用户停止了等待中的系统电源操作")
        return True
