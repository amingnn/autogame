"""报告使用的北京时间格式化工具。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


BEIJING_TIME = timezone(timedelta(hours=8), name="Beijing")


def to_beijing_time(value: datetime) -> datetime:
    """把外部或运行时的时间统一转换为北京时间。"""

    if value.tzinfo is None:
        return value.replace(tzinfo=BEIJING_TIME)
    return value.astimezone(BEIJING_TIME)


def format_report_datetime(value: datetime | None) -> str | None:
    """按报告格式显示完整日期和分钟。"""

    if value is None:
        return None
    return to_beijing_time(value).strftime("%Y-%m-%d %H:%M")


def format_report_clock(value: datetime | None) -> str | None:
    """按报告格式显示事件的时分。"""

    if value is None:
        return None
    return to_beijing_time(value).strftime("%H:%M")
