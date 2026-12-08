"""Windows GetLastInputInfo idle detection & human-intervention monitor.

Provides a pluggable IdleBackend so all state-machine paths are unit-testable on Linux.
"""

from __future__ import annotations

import asyncio
import ctypes
import platform
import time
from typing import Callable, Protocol

from core.logger import mlog


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwTime", ctypes.c_uint),
    ]


class IdleBackend(Protocol):
    @property
    def supported(self) -> bool: ...

    def get_uptime_seconds(self) -> float: ...

    def get_last_input_tick_ms(self) -> int: ...

    def get_idle_seconds(self) -> float: ...


class WindowsIdleBackend:
    """Queries keyboard/mouse idle time via Windows user32.GetLastInputInfo."""

    def __init__(self) -> None:
        self._user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        self._kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        self._kernel32.GetTickCount64.restype = ctypes.c_uint64
        self._kernel32.GetTickCount.restype = ctypes.c_uint32

    @property
    def supported(self) -> bool:
        return True

    def get_uptime_seconds(self) -> float:
        return float(self._kernel32.GetTickCount64()) / 1000.0

    def get_last_input_tick_ms(self) -> int:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not self._user32.GetLastInputInfo(ctypes.byref(lii)):
            raise OSError("GetLastInputInfo failed")
        return int(lii.dwTime) & 0xFFFFFFFF

    def get_idle_seconds(self) -> float:
        now_tick = int(self._kernel32.GetTickCount()) & 0xFFFFFFFF
        last_tick = self.get_last_input_tick_ms()
        elapsed_ms = (now_tick - last_tick) & 0xFFFFFFFF
        return elapsed_ms / 1000.0


class FallbackIdleBackend:
    """Non-Windows fallback backend (reports always-idle for local dev/CI)."""

    def __init__(self, *, idle_seconds: float = 3600.0, uptime_seconds: float = 3600.0) -> None:
        self._idle_seconds = idle_seconds
        self._uptime_seconds = uptime_seconds
        self._warned = False

    @property
    def supported(self) -> bool:
        return False

    def _warn_once(self) -> None:
        if not self._warned:
            self._warned = True
            mlog.warning("当前非 Windows 环境，GetLastInputInfo 不可用，空闲检测将使用兼容回退")

    def get_uptime_seconds(self) -> float:
        self._warn_once()
        return self._uptime_seconds

    def get_last_input_tick_ms(self) -> int:
        self._warn_once()
        return 0

    def get_idle_seconds(self) -> float:
        self._warn_once()
        return self._idle_seconds


def create_default_idle_backend() -> IdleBackend:
    if platform.system() == "Windows":
        try:
            return WindowsIdleBackend()
        except Exception as e:
            mlog.warning(f"初始化 WindowsIdleBackend 失败，降级为回退实现: {e}")
    return FallbackIdleBackend()


class IdleMonitor:
    """Anti-disturb idle waiter and background human-intervention watcher."""

    def __init__(
        self,
        backend: IdleBackend | None = None,
        *,
        sleep_fn: Callable[[float], asyncio.Future] | None = None,
        monotonic_fn: Callable[[], float] | None = None,
    ) -> None:
        self.backend: IdleBackend = backend or create_default_idle_backend()
        self._sleep = sleep_fn or asyncio.sleep
        self._monotonic = monotonic_fn or time.monotonic

    def get_idle_seconds(self) -> float:
        return self.backend.get_idle_seconds()

    def get_uptime_seconds(self) -> float:
        return self.backend.get_uptime_seconds()

    def get_last_input_tick_ms(self) -> int:
        return self.backend.get_last_input_tick_ms()

    async def wait_until_idle(
        self,
        *,
        threshold_seconds: int = 600,
        poll_interval_seconds: int = 30,
        max_wait_minutes: int = 60,
        is_wol_boot: bool = False,
        wol_boot_observe_seconds: int = 60,
        on_human_input: Callable[[str], None] | None = None,
    ) -> tuple[bool, str]:
        """Wait until PC has been idle for threshold_seconds.

        Handles Windows cold-boot WOL edge case: right after a fresh WOL boot,
        GetTickCount() starts near 0 so idle_seconds is bounded by uptime.
        If is_wol_boot=True and uptime < threshold_seconds, observes for
        wol_boot_observe_seconds; if last_input_tick never changes, proceeds
        without waiting a full 10 minutes. Any human input during observation
        invokes on_human_input and falls back to full threshold_seconds wait.
        """
        if not self.backend.supported:
            return True, "idle_backend_unsupported_fallback"

        deadline = self._monotonic() + max(1, max_wait_minutes) * 60

        # WOL 冷启动观察期
        if is_wol_boot and wol_boot_observe_seconds > 0:
            uptime = self.backend.get_uptime_seconds()
            if uptime < threshold_seconds:
                baseline_tick = self.backend.get_last_input_tick_ms()
                mlog.info(
                    f"[idle] 检测到 WOL 冷启动（开机 {uptime:.0f}s），"
                    f"进入 {wol_boot_observe_seconds}s 无人值守观察期..."
                )
                observe_end = min(deadline, self._monotonic() + wol_boot_observe_seconds)
                intervened = False
                while self._monotonic() < observe_end:
                    step = min(1.0, max(0.05, observe_end - self._monotonic()))
                    await self._sleep(step)
                    if self.backend.get_last_input_tick_ms() != baseline_tick:
                        intervened = True
                        mlog.warning("[idle] WOL 冷启动观察期内检测到人工键鼠操作，切入标准退避等待")
                        if on_human_input:
                            on_human_input("WOL 冷启动观察期检测到人工键鼠操作")
                        break
                if not intervened:
                    mlog.info("[idle] WOL 冷启动观察期无人工输入，允许直接开始执行")
                    return True, "wol_cold_boot_unattended"

        # 标准空闲阈值轮询退避
        while True:
            idle_sec = self.backend.get_idle_seconds()
            if idle_sec >= threshold_seconds:
                mlog.info(f"[idle] 当前键鼠已空闲 {idle_sec:.0f}s（阈值 {threshold_seconds}s），允许执行")
                return True, "idle_reached"

            remaining = deadline - self._monotonic()
            if remaining <= 0:
                mlog.warning(
                    f"[idle] 空闲等待超过最大时长 {max_wait_minutes} 分钟（当前仅空闲 {idle_sec:.0f}s）"
                )
                return False, "idle_wait_timeout"

            wait_step = min(float(max(1, poll_interval_seconds)), remaining)
            mlog.info(
                f"[idle] 键鼠空闲 {idle_sec:.0f}s < 阈值 {threshold_seconds}s，"
                f"退避休眠 {wait_step:.0f}s 后重试..."
            )
            await self._sleep(wait_step)

    async def watch_human_intervention(
        self,
        stop_event: asyncio.Event,
        *,
        on_intervention: Callable[[str], None],
        interval_seconds: float = 1.0,
        is_paused: Callable[[], bool] | None = None,
    ) -> None:
        """Monitor keyboard/mouse during task execution; notify on first human input."""
        if not self.backend.supported:
            return

        baseline_tick = self.backend.get_last_input_tick_ms()
        while not stop_event.is_set():
            await self._sleep(max(0.1, interval_seconds))
            if stop_event.is_set():
                break
            current_tick = self.backend.get_last_input_tick_ms()
            if is_paused is not None and is_paused():
                baseline_tick = current_tick
                continue
            if current_tick != baseline_tick:
                on_intervention("运行期间检测到人工键鼠介入")
                return

    async def monitor_shutdown_countdown(
        self,
        delay_seconds: int,
        *,
        on_human_abort: Callable[[], None],
        interval_seconds: float = 1.0,
    ) -> bool:
        """Watch for human input during shutdown countdown; return True if aborted."""
        if delay_seconds <= 0 or not self.backend.supported:
            return False

        baseline_tick = self.backend.get_last_input_tick_ms()
        deadline = self._monotonic() + delay_seconds
        while self._monotonic() < deadline:
            step = min(max(0.1, interval_seconds), max(0.05, deadline - self._monotonic()))
            await self._sleep(step)
            if self.backend.get_last_input_tick_ms() != baseline_tick:
                on_human_abort()
                return True
        return False
