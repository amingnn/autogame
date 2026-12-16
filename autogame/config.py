"""定义用户配置和应用路径，并负责读取配置文件。"""

from __future__ import annotations

from collections.abc import MutableMapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from ruamel.yaml import YAML


class AppPaths(BaseModel):
    """集中定义项目源码之外的配置和运行数据路径。"""

    model_config = ConfigDict(frozen=True)

    root: Path
    config_file_override: Path | None = Field(default=None, exclude=True)

    @classmethod
    def default(cls) -> "AppPaths":
        """返回当前项目根目录对应的路径集合。"""

        return cls(root=Path(__file__).resolve().parent.parent)

    @property
    def config_file(self) -> Path:
        return self.config_file_override or self.root / "config.yaml"

    @property
    def log_dir(self) -> Path:
        return self.root / "logs"

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"

    @property
    def lock_dir(self) -> Path:
        return self.data_dir / "locks"

    @property
    def skyland_token_file(self) -> Path:
        return self.data_dir / "skyland_sign" / "token.txt"

    @property
    def schedule_file(self) -> Path:
        return self.data_dir / "schedule.json"

    @property
    def schedule_override_file(self) -> Path:
        return self.data_dir / "schedule-override.yaml"


class SystemConfig(BaseModel):
    """系统级运行配置。"""

    model_config = ConfigDict(extra="forbid")

    log_level: str = "INFO"
    automation_timeout_minutes: int = Field(default=90, gt=0, le=10080)
    automation_start_delay_seconds: int = Field(default=10, ge=0, le=3600)
    task_execution_mode: Literal["parallel", "sequential"] = "parallel"
    stop_processes_after_completion: bool = True
    completion_action: Literal["shutdown", "sleep", "none", "hibernate"] = "sleep"
    completion_action_delay_seconds: int = Field(default=60, ge=0, le=86400)
    mute_during_automation: bool = True
    server_chan_enabled: bool = True
    server_chan_key: SecretStr = Field(default_factory=lambda: SecretStr(""))

    @property
    def server_chan_key_value(self) -> str:
        """返回 Server 酱 Key 原文，供实际推送和显式查看接口使用。"""

        return self.server_chan_key.get_secret_value()


class SkylandAccountConfig(BaseModel):
    """森空岛手机号登录配置。"""

    model_config = ConfigDict(extra="forbid")

    phone: str = ""
    password: SecretStr = Field(default_factory=lambda: SecretStr(""))

    @property
    def has_any_value(self) -> bool:
        """返回是否填写过手机号或密码。"""

        return bool(self.phone.strip() or self.password.get_secret_value())

    @property
    def is_complete(self) -> bool:
        """返回手机号和密码是否均已填写。"""

        return bool(self.phone.strip() and self.password.get_secret_value())


class TaskConfig(BaseModel):
    """单个自动化任务的用户配置。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    daily_success_limit: int | None = Field(default=None, ge=1)
    start_delay_seconds: int = Field(default=0, ge=0, le=86400)
    script_path: str = ""
    failure_timeout_minutes: int | None = Field(default=None, ge=1, le=1440)
    account: SkylandAccountConfig | None = None


class Config(BaseModel):
    """项目完整配置。"""

    model_config = ConfigDict(extra="forbid")

    paths: AppPaths = Field(default_factory=AppPaths.default, exclude=True)
    system: SystemConfig = Field(default_factory=SystemConfig)
    tasks: dict[str, TaskConfig] = Field(default_factory=dict)
    task_order: list[str] = Field(default_factory=list)

    @property
    def ordered_task_names(self) -> list[str]:
        """返回已保存顺序，并把新加入的任务追加到末尾。"""

        ordered = [name for name in self.task_order if name in self.tasks]
        ordered.extend(name for name in self.tasks if name not in ordered)
        return ordered

    @property
    def cfg_path(self) -> Path:
        return self.paths.config_file

    @property
    def log_dir(self) -> Path:
        return self.paths.log_dir

    @property
    def db_path(self) -> Path:
        return self.paths.state_file

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        """从 YAML 文件读取并校验配置。"""

        paths = cls._resolve_paths(path)
        config_path = paths.config_file
        if not config_path.exists():
            return cls(paths=paths)

        yaml_loader = YAML(typ="safe")
        with config_path.open("r", encoding="utf-8") as stream:
            raw = yaml_loader.load(stream) or {}
        if not isinstance(raw, dict):
            raise ValueError("配置文件的顶层必须是对象")
        raw = drop_legacy_interval_hours(raw)
        raw["paths"] = paths
        return cls.model_validate(raw)

    @classmethod
    def load_with_override(cls, override_path: Path, path: Path | None = None) -> "Config":
        """把 YAML 复写项合并到当前配置后进行校验，只读取一次基础配置。"""

        paths = cls._resolve_paths(path)
        override_path = Path(override_path).resolve()
        yaml_loader = YAML(typ="safe")
        with override_path.open("r", encoding="utf-8") as stream:
            override = yaml_loader.load(stream) or {}
        if not isinstance(override, dict):
            raise ValueError("配置复写的顶层必须是对象")

        base_raw: dict[str, object] = {}
        if paths.config_file.is_file():
            with paths.config_file.open("r", encoding="utf-8") as stream:
                loaded = yaml_loader.load(stream) or {}
            if not isinstance(loaded, dict):
                raise ValueError("配置文件的顶层必须是对象")
            base_raw = loaded
        merged = _merge_config_values(base_raw, override)
        merged = drop_legacy_interval_hours(merged)
        merged["paths"] = paths
        return cls.model_validate(merged)

    @staticmethod
    def _resolve_paths(path: Path | None = None) -> AppPaths:
        if path:
            config_path = Path(path).resolve()
            root = (
                config_path.parent.parent
                if config_path.parent.name.lower() == "data"
                else config_path.parent
            )
            return AppPaths(root=root, config_file_override=config_path)
        return AppPaths.default()


def drop_legacy_interval_hours(raw: MutableMapping[str, object], *, in_place: bool = False) -> MutableMapping[str, object]:
    """清理旧版任务配置中的间隔字段。"""

    if in_place:
        tasks = raw.get("tasks")
        if isinstance(tasks, MutableMapping):
            for value in tasks.values():
                if isinstance(value, MutableMapping):
                    value.pop("interval_hours", None)
        return raw

    normalized = dict(raw)
    tasks = normalized.get("tasks")
    if isinstance(tasks, dict):
        cleaned: dict[str, object] = {}
        for name, value in tasks.items():
            if isinstance(value, dict):
                task = dict(value)
                task.pop("interval_hours", None)
                cleaned[str(name)] = task
            else:
                cleaned[str(name)] = value
        normalized["tasks"] = cleaned
    return normalized


def _merge_config_values(
    base: dict[str, object], override: dict[str, object]
) -> dict[str, object]:
    """递归合并配置映射，复写值覆盖原值。"""

    merged = dict(base)
    for key, value in override.items():
        if key in {"server_chan_key", "password", "phone"} and value == "********":
            continue
        previous = merged.get(key)
        if isinstance(previous, dict) and isinstance(value, dict):
            merged[key] = _merge_config_values(previous, value)
        else:
            merged[key] = value
    return merged
