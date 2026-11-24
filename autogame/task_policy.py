"""任务每日成功额度和北京时间重置周期。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


BEIJING_TIME = timezone(timedelta(hours=8), name="Beijing")


@dataclass(frozen=True)
class DailyQuota:
    """单任务的每日次数上限和刷新时刻。"""

    limit: int
    reset_hour: int


def daily_quota(task_name: str, configured_limit: int | None = None) -> DailyQuota | None:
    """返回内置每日次数规则；其它任务不使用每日额度。"""

    if task_name == "skyland_sign":
        return DailyQuota(limit=1, reset_hour=0)
    if task_name in {"maa", "maaend"}:
        return DailyQuota(limit=configured_limit or 2, reset_hour=4)
    return None


def quota_cycle_start(task_name: str, moment: datetime) -> datetime:
    """计算指定时刻所属额度周期在北京时间的起点。"""

    quota = daily_quota(task_name)
    if quota is None:
        raise ValueError(f"任务 {task_name} 没有每日额度规则")
    local = moment.astimezone(BEIJING_TIME)
    start = local.replace(
        hour=quota.reset_hour,
        minute=0,
        second=0,
        microsecond=0,
    )
    if local < start:
        start -= timedelta(days=1)
    return start


def quota_cycle_key(task_name: str, moment: datetime) -> str:
    """返回当前额度周期日期标识。"""

    return quota_cycle_start(task_name, moment).date().isoformat()


def next_quota_reset(task_name: str, moment: datetime) -> datetime:
    """返回当前周期之后的下一次额度重置时刻。"""

    return quota_cycle_start(task_name, moment) + timedelta(days=1)
