"""桌面与定时任务共用的目标进程清理。"""

from __future__ import annotations

import threading
import psutil

from autogame.logger import mlog
from autogame.runtime.process import stop_processes_by_name


COMPLETION_PROCESS_NAMES = (
    "MAA.exe",
    "MaaEnd.exe",
    "MuMuNxMain.exe",
    "MuMuNxDevice.exe",
    "Endfield.exe",
)
_STOP_LOCK = threading.Lock()


def stop_completion_processes() -> tuple[int, tuple[str, ...]]:
    """允许脚本先自行退出，并报告清理失败的目标。"""

    with _STOP_LOCK:
        try:
            stopped, remaining = stop_processes_by_name(COMPLETION_PROCESS_NAMES)
        except (OSError, psutil.Error) as exc:
            mlog.exception("目标进程清理失败：{}", exc)
            return 0, (str(exc),)
        if remaining:
            mlog.error("部分目标进程未能停止：{}", "、".join(remaining))
        else:
            mlog.info("目标进程清理完成，停止 {} 个匹配进程", stopped)
        return stopped, remaining
