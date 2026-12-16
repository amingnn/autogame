"""注册任务名称、静态元信息和对应的生命周期适配器工厂。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from autogame.config import Config
from autogame.tasks.core.base import TaskAdapter


TaskFactory = Callable[[Config], TaskAdapter]


def _create_skyland_adapter(config: Config) -> TaskAdapter:
    from autogame.tasks.skyland_sign import SkylandSignAdapter

    task_config = config.tasks.get("skyland_sign")
    return SkylandSignAdapter(
        config.paths.skyland_token_file,
        task_config.account if task_config else None,
    )


def _create_maa_adapter(_config: Config) -> TaskAdapter:
    from autogame.tasks.maa import MaaAdapter

    return MaaAdapter()


def _create_maaend_adapter(config: Config) -> TaskAdapter:
    from autogame.tasks.maaend import MaaEndAdapter

    task_config = config.tasks.get("maaend")
    failure_timeout_minutes = (
        task_config.failure_timeout_minutes
        if task_config and task_config.failure_timeout_minutes is not None
        else 15
    )
    return MaaEndAdapter(failure_timeout_minutes)


@dataclass(frozen=True)
class TaskDefinition:
    """描述一个任务的适配器工厂、额度策略、界面展示与清理进程元信息。"""

    name: str
    task_factory: TaskFactory
    description: str
    requires_script: bool
    display_name: str = ""
    icon: str = ""
    default_daily_limit: int | None = None
    quota_reset_hour: int | None = None
    allow_custom_daily_limit: bool = False
    allow_failure_timeout: bool = False
    default_failure_timeout_minutes: int | None = None
    include_error_in_summary: bool = False
    completion_process_names: tuple[str, ...] = ()


TASK_DEFINITIONS: dict[str, TaskDefinition] = {
    "skyland_sign": TaskDefinition(
        name="skyland_sign",
        task_factory=_create_skyland_adapter,
        description="执行内置森空岛签到并根据返回结果完成",
        requires_script=False,
        display_name="森空岛签到",
        icon="assets/skland-task-icon.svg",
        default_daily_limit=1,
        quota_reset_hour=0,
    ),
    "maa": TaskDefinition(
        name="maa",
        task_factory=_create_maa_adapter,
        description="监听 MAA 的 gui.log，读取到任务已全部完成后结束",
        requires_script=True,
        display_name="MAA",
        icon="assets/maa-logo.png",
        default_daily_limit=2,
        quota_reset_hour=4,
        allow_custom_daily_limit=True,
        completion_process_names=("MAA.exe", "MuMuNxMain.exe", "MuMuNxDevice.exe"),
    ),
    "maaend": TaskDefinition(
        name="maaend",
        task_factory=_create_maaend_adapter,
        description="监听 MaaEnd 业务日志，按配置时长判定失败",
        requires_script=True,
        display_name="MaaEnd",
        icon="assets/maaend-logo.png",
        default_daily_limit=2,
        quota_reset_hour=4,
        allow_custom_daily_limit=True,
        allow_failure_timeout=True,
        default_failure_timeout_minutes=15,
        include_error_in_summary=True,
        completion_process_names=("MaaEnd.exe", "Endfield.exe"),
    ),
}


def get_task_definition(task_name: str) -> TaskDefinition | None:
    """返回已注册任务；未知任务不会被当作空任务执行。"""

    return TASK_DEFINITIONS.get(task_name)


def get_completion_process_names() -> tuple[str, ...]:
    """按注册表聚合全部任务完成后需要清理的外部进程名。"""

    ordered: list[str] = []
    for definition in TASK_DEFINITIONS.values():
        for process_name in definition.completion_process_names:
            if process_name not in ordered:
                ordered.append(process_name)
    return tuple(ordered)
