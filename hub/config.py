"""Hub scheduler configuration models (pure stdlib dataclasses + PyYAML)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from core.env import expand_env_vars, load_dotenv
from core.notify import NotifyConfig

OnlinePolicyMode = Literal["ask", "notify_and_retry", "notify_only", "run_when_idle"]
ConfirmTimeoutAction = Literal["skip", "retry"]
TransportKind = Literal["http", "ssh"]


@dataclass
class PcTargetConfig:
    name: str = "gaming-pc"
    mac: str = ""
    ip: str = ""
    broadcast: str = "255.255.255.255"
    wol_port: int = 9
    wol_packets: int = 3
    transport: TransportKind = "http"
    agent_url: str = ""
    api_token: str = ""
    probe_ports: list[int] = field(default_factory=lambda: [8001, 445, 22])
    ping_fallback: bool = True
    probe_timeout_seconds: float = 2.5
    wake_timeout_seconds: int = 180
    wake_poll_seconds: int = 5
    # 可选 SSH 传输参数（当 transport == "ssh" 时使用）
    ssh_host: str = ""
    ssh_port: int = 22
    ssh_user: str = ""
    ssh_key_path: str = ""
    ssh_command: str = "uv run python main.py"

    def resolved_agent_url(self) -> str:
        if self.agent_url:
            return self.agent_url.rstrip("/")
        if self.ip:
            return f"http://{self.ip}:8001"
        return ""

    def resolved_ssh_host(self) -> str:
        return self.ssh_host or self.ip


@dataclass
class HubServerConfig:
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = 8090
    public_base_url: str = ""
    api_token: str = ""


@dataclass
class OnlinePolicyConfig:
    mode: OnlinePolicyMode = "ask"
    confirm_timeout_minutes: int = 30
    on_confirm_timeout: ConfirmTimeoutAction = "skip"
    retry_interval_minutes: int = 30
    max_retries: int = 3


@dataclass
class JobConfig:
    name: str
    cron: str
    enabled: bool = True
    tasks: list[str] | None = None
    force: bool = False
    on_online_mode: OnlinePolicyMode | None = None


@dataclass
class HubConfig:
    timezone: str = "Asia/Shanghai"
    log_level: str = "INFO"
    state_path: Path = field(default_factory=lambda: Path("data/hub_state.json"))
    pc: PcTargetConfig = field(default_factory=PcTargetConfig)
    server: HubServerConfig = field(default_factory=HubServerConfig)
    online_policy: OnlinePolicyConfig = field(default_factory=OnlinePolicyConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    jobs: list[JobConfig] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "HubConfig":
        pc_raw = dict(raw.get("pc") or {})
        pc = PcTargetConfig(
            name=str(pc_raw.get("name", "gaming-pc")),
            mac=str(pc_raw.get("mac", "")).strip(),
            ip=str(pc_raw.get("ip", "")).strip(),
            broadcast=str(pc_raw.get("broadcast", "255.255.255.255")).strip()
            or "255.255.255.255",
            wol_port=int(pc_raw.get("wol_port", 9)),
            wol_packets=int(pc_raw.get("wol_packets", 3)),
            transport=pc_raw.get("transport", "http"),
            agent_url=str(pc_raw.get("agent_url", "")).strip(),
            api_token=str(pc_raw.get("api_token", "")).strip(),
            probe_ports=[int(p) for p in pc_raw.get("probe_ports", [8001, 445, 22])],
            ping_fallback=bool(pc_raw.get("ping_fallback", True)),
            probe_timeout_seconds=float(pc_raw.get("probe_timeout_seconds", 2.5)),
            wake_timeout_seconds=int(pc_raw.get("wake_timeout_seconds", 180)),
            wake_poll_seconds=int(pc_raw.get("wake_poll_seconds", 5)),
            ssh_host=str(pc_raw.get("ssh_host", "")).strip(),
            ssh_port=int(pc_raw.get("ssh_port", 22)),
            ssh_user=str(pc_raw.get("ssh_user", "")).strip(),
            ssh_key_path=str(pc_raw.get("ssh_key_path", "")).strip(),
            ssh_command=str(pc_raw.get("ssh_command", "uv run python main.py")),
        )

        srv_raw = dict(raw.get("server") or {})
        server = HubServerConfig(
            enabled=bool(srv_raw.get("enabled", True)),
            host=str(srv_raw.get("host", "0.0.0.0")),
            port=int(srv_raw.get("port", 8090)),
            public_base_url=str(srv_raw.get("public_base_url", "")).strip().rstrip("/"),
            api_token=str(srv_raw.get("api_token") or pc.api_token or "").strip(),
        )

        pol_raw = dict(raw.get("online_policy") or {})
        online_policy = OnlinePolicyConfig(
            mode=pol_raw.get("mode", "ask"),
            confirm_timeout_minutes=int(pol_raw.get("confirm_timeout_minutes", 30)),
            on_confirm_timeout=pol_raw.get("on_confirm_timeout", "skip"),
            retry_interval_minutes=int(pol_raw.get("retry_interval_minutes", 30)),
            max_retries=int(pol_raw.get("max_retries", 3)),
        )

        notify = NotifyConfig.from_mapping(raw.get("notify"))

        jobs: list[JobConfig] = []
        raw_jobs = raw.get("jobs") or []
        if isinstance(raw_jobs, dict):
            for name, jdata in raw_jobs.items():
                jdict = dict(jdata or {})
                jobs.append(
                    JobConfig(
                        name=str(name),
                        cron=str(jdict.get("cron", "")).strip(),
                        enabled=bool(jdict.get("enabled", True)),
                        tasks=jdict.get("tasks"),
                        force=bool(jdict.get("force", False)),
                        on_online_mode=jdict.get("on_online_mode"),
                    )
                )
        elif isinstance(raw_jobs, list):
            for item in raw_jobs:
                jdict = dict(item or {})
                jobs.append(
                    JobConfig(
                        name=str(jdict.get("name", "")).strip(),
                        cron=str(jdict.get("cron", "")).strip(),
                        enabled=bool(jdict.get("enabled", True)),
                        tasks=jdict.get("tasks"),
                        force=bool(jdict.get("force", False)),
                        on_online_mode=jdict.get("on_online_mode"),
                    )
                )

        hub_raw = dict(raw.get("hub") or {})
        return cls(
            timezone=str(hub_raw.get("timezone", raw.get("timezone", "Asia/Shanghai"))),
            log_level=str(hub_raw.get("log_level", raw.get("log_level", "INFO"))),
            state_path=Path(
                str(hub_raw.get("state_path", raw.get("state_path", "data/hub_state.json")))
            ),
            pc=pc,
            server=server,
            online_policy=online_policy,
            notify=notify,
            jobs=jobs,
        )

    @classmethod
    def load(
        cls,
        cfg_path: Path | str | None = None,
        env_path: Path | str | None = None,
    ) -> "HubConfig":
        load_dotenv(env_path)
        target = (
            Path(cfg_path)
            if cfg_path is not None
            else Path(__file__).resolve().parent / "config.yaml"
        )
        if not target.exists():
            raise FileNotFoundError(f"中枢配置文件不存在: {target}")
        raw_data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        expanded = expand_env_vars(raw_data)
        if not isinstance(expanded, dict):
            raise ValueError(f"中枢配置文件格式无效: {target}")
        return cls.from_dict(expanded)
