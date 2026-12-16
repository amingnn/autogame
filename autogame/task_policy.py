"""任务每日成功额度和北京时间重置周期。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from autogame.registry import get_task_definition
from autogame.report_time import BEIJING_TIME


@dataclass(frozen=True)
class DailyQuota:
    """单任务的每日次数上限和刷新时刻。"""

    limit: int
    reset_hour: int


def daily_quota(task_name: str, configured_limit: int | None = None) -> DailyQuota | None:
    """按任务注册元信息返回每日次数规则；无额度声明的任务不使用每日额度。"""

    definition = get_task_definition(task_name)
    if (
        definition is None
        or definition.default_daily_limit is None
        or definition.quota_reset_hour is None
    ):
        return None
    limit = (
        configured_limit
        if definition.allow_custom_daily_limit and configured_limit is not None
        else definition.default_daily_limit
    )
    return DailyQuota(limit=limit, reset_hour=definition.quota_reset_hour)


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
