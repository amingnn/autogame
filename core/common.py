from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from core.env import expand_env_vars, load_dotenv
from core.notify import NotifyConfig


class IdleConfig(BaseModel):
    enabled: bool = True
    threshold_seconds: int = 600
    wol_boot_observe_seconds: int = 60
    poll_interval_seconds: int = 30
    max_wait_minutes: int = 60
    monitor_during_run: bool = True
    monitor_interval_seconds: float = 1.0
    ignore_during_tasks: list[str] = Field(default_factory=list)


class SyncConfig(BaseModel):
    enabled: bool = False
    git_pull: bool = True
    git_remote: str = "origin"
    git_branch: str = ""
    uv_sync_on_lock_change: bool = False
    external_config_source: str = ""
    external_config_headers: dict[str, str] = Field(default_factory=dict)
    fail_behavior: Literal["warn", "fuse"] = "warn"
    timeout_seconds: int = 30


class HookItemConfig(BaseModel):
    name: str
    type: Literal["python", "command"] = "python"
    target: str
    timeout_seconds: int = 120
    enabled: bool = True
    max_wait_retries: int = 3


class HooksConfig(BaseModel):
    pre_run: list[HookItemConfig] = Field(default_factory=list)


class FuseConfig(BaseModel):
    action: Literal["keep_awake", "delay_shutdown"] = "keep_awake"
    delay_shutdown_seconds: int = 1800
    update_keywords: list[str] = Field(
        default_factory=lambda: [
            "需要更新",
            "版本过低",
            "更新失败",
            "强制更新",
            "手动更新",
            "update required",
        ]
    )
    error_keywords: list[str] = Field(
        default_factory=lambda: [
            "任务失败",
            "运行异常",
            "连接失败",
            "启动失败",
        ]
    )


class NotifySettings(BaseModel):
    server_chan_key: str = ""
    webhook_url: str = ""
    webhook_method: Literal["POST", "GET"] = "POST"
    webhook_headers: dict[str, str] = Field(default_factory=dict)
    webhook_payload_template: dict[str, Any] | None = None
    timeout_seconds: float = 10.0

    def to_notify_config(self, legacy_server_chan_key: str = "") -> NotifyConfig:
        return NotifyConfig(
            server_chan_key=(self.server_chan_key or legacy_server_chan_key).strip(),
            webhook_url=self.webhook_url.strip(),
            webhook_method=self.webhook_method,
            webhook_headers=dict(self.webhook_headers),
            webhook_payload_template=self.webhook_payload_template,
            timeout_seconds=self.timeout_seconds,
        )


class AgentConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8001
    api_token: str = ""


class SystemConfig(BaseModel):
    log_level: str = "INFO"
    webhook_port: int = 8000
    webhook_api_token: str = ""
    shutdown_on_complete: bool = True
    shutdown_delay_seconds: int = 60
    shutdown_timeout_hours: float = 1.5
    completion_action: Literal["shutdown", "sleep", "none"] = "shutdown"
    # 兼容旧配置字段；优先使用顶层 notify.server_chan_key
    server_chan_key: str = ""


class TaskConfig(BaseModel):
    enabled: bool = False
    interval_hours: float = 24.0
    # tasks/ 内的 module.function 路径，例如 "skyland_sign.skyland.start"
    # 留空表示无 Python 入口（纯 webhook 驱动任务，如 maa）
    entry: str = ""
    # 配置文档字段，描述该任务开始时机的语义（调度器不区分，仅供阅读）
    # "entry"：entry 函数被调用时即为任务开始
    # "run"  ：轮询触发时即为开始（entry 为空的任务，如 maa）
    start_on: Literal["entry", "run"] = "entry"
    # "entry"  ：entry 函数返回即视为完成
    # "webhook"：等待外部 webhook 回调才算完成
    done_on: Literal["entry", "webhook"] = "entry"
    # 可选任务参数（如快捷方式路径等）
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _compat_webhook_notify(cls, data: Any) -> Any:
        """兼容旧版 webhook_notify 字段。"""
        if isinstance(data, dict) and "webhook_notify" in data and "done_on" not in data:
            data = dict(data)
            data["done_on"] = "webhook" if data.pop("webhook_notify") else "entry"
        elif isinstance(data, dict):
            data.pop("webhook_notify", None)
        return data


class Config(BaseModel):
    # root 和 cfg_path 默认指向项目根目录
    root: Path = Field(default_factory=lambda: Path(__file__).resolve().parent.parent)
    cfg_path: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent.parent / "config.yaml"
    )
    log_dir: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent.parent / "logs"
    )
    db_path: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent.parent / "state.json"
    )
    lock_path: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent.parent / "runtime.lock"
    )

    system: SystemConfig = Field(default_factory=SystemConfig)
    idle: IdleConfig = Field(default_factory=IdleConfig)
    sync: SyncConfig = Field(default_factory=SyncConfig)
    hooks: HooksConfig = Field(default_factory=HooksConfig)
    fuse: FuseConfig = Field(default_factory=FuseConfig)
    notify: NotifySettings = Field(default_factory=NotifySettings)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    tasks: dict[str, TaskConfig] = Field(default_factory=dict)

    def resolved_notify_config(self) -> NotifyConfig:
        return self.notify.to_notify_config(
            legacy_server_chan_key=self.system.server_chan_key
        )

    @model_validator(mode="before")
    @classmethod
    def _coerce_tasks(cls, data: Any) -> Any:
        if isinstance(data, dict) and "tasks" in data:
            raw = data["tasks"]
            if isinstance(raw, dict):
                data = dict(data)
                data["tasks"] = {
                    k: TaskConfig(**v) if isinstance(v, dict) else v
                    for k, v in raw.items()
                }
        return data

    @classmethod
    def load(
        cls,
        cfg_path: Path | str | None = None,
        env_path: Path | str | None = None,
    ) -> "Config":
        load_dotenv(env_path)
        defaults = cls()
        target_cfg = Path(cfg_path) if cfg_path is not None else defaults.cfg_path
        if not target_cfg.exists():
            return cls(cfg_path=target_cfg)
        with open(target_cfg, mode="r", encoding="utf-8") as f:
            raw_data = yaml.safe_load(f) or {}
        expanded = expand_env_vars(raw_data)
        if not isinstance(expanded, dict):
            raise ValueError(f"配置文件格式无效（需为 YAML 映射）: {target_cfg}")
        expanded.setdefault("cfg_path", target_cfg)
        return cls(**expanded)


if __name__ == "__main__":
    from rich import print

    print(Config.load())
