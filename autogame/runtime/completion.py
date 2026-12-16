"""桌面与定时任务共用的目标进程清理。"""

from __future__ import annotations

import threading
from collections.abc import Iterable

import psutil

from autogame.logger import mlog
from autogame.registry import get_completion_process_names
from autogame.runtime.process import stop_processes_by_name


COMPLETION_PROCESS_NAMES = get_completion_process_names()
_STOP_LOCK = threading.Lock()


def stop_completion_processes(
    process_names: Iterable[str] | None = None,
) -> tuple[int, tuple[str, ...]]:
    """允许脚本先自行退出，并报告清理失败的目标。"""

    targets = (
        tuple(process_names)
        if process_names is not None
        else get_completion_process_names()
    )
    with _STOP_LOCK:
        try:
            stopped, remaining = stop_processes_by_name(targets)
        except (OSError, psutil.Error) as exc:
            mlog.exception("目标进程清理失败：{}", exc)
            return 0, (str(exc),)
        if remaining:
            mlog.error("部分目标进程未能停止：{}", "、".join(remaining))
        else:
            mlog.info("目标进程清理完成，停止 {} 个匹配进程", stopped)
        return stopped, remaining
