"""WOL 服务端配置持久化、时区解析与下次唤醒时间计算。"""

from __future__ import annotations

import copy
import json
import os
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from wol.probe import normalize_ip
from wol.wake import (
    DEFAULT_BROADCAST,
    DEFAULT_LEAD_MINUTES,
    DEFAULT_PORT,
    normalize_mac,
    normalize_times,
    parse_broadcast_targets,
)


MAX_HISTORY_ITEMS = 30
DEFAULT_LISTEN_PORT = 28864
DEFAULT_WAKE_VERIFY_SECONDS = 90
DEFAULT_SHUTDOWN_VERIFY_SECONDS = 60
DEFAULT_PROBE_INTERVAL_SECONDS = 30
DEFAULT_SCHEDULE_MODE = "nas"
DEFAULT_COMPLETION_ACTION = "sleep"
DEFAULT_RADAR_INTERVAL_MINUTES = 30
DEFAULT_ARKNIGHTS_CHANNEL = "official"
DEFAULT_ENDFIELD_CHANNEL = "1"
DEFAULT_ENDFIELD_SUB_CHANNEL = "1"
MASKED_SECRET = "********"
VALID_SCHEDULE_MODES = ("nas", "local")
VALID_COMPLETION_ACTIONS = ("none", "sleep", "hibernate", "shutdown")
VALID_ARKNIGHTS_CHANNELS = ("official", "bilibili")
VALID_DEVICE_STATES = ("offline", "waking", "online", "agent_ready", "running", "shutting_down")


def parse_bool(value: Any, *, default: bool = True, label: str = "开关") -> bool:
    """严格解析布尔值或常见开关字符串。"""

    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    text = str(value).strip().lower()
    if not text:
        return default
    if text in {"true", "1", "yes", "on"}:
        return True
    if text in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"{label}必须是布尔值")


def normalize_schedule_mode(value: Any, *, default: str = DEFAULT_SCHEDULE_MODE) -> str:
    """校验调度模式（nas / local）。"""

    text = str(value if value is not None else default).strip().lower()
    if not text:
        return default
    if text not in VALID_SCHEDULE_MODES:
        raise ValueError(f"调度模式仅支持 {' / '.join(VALID_SCHEDULE_MODES)}：{value!r}")
    return text


def normalize_completion_action(value: Any, *, default: str = DEFAULT_COMPLETION_ACTION) -> str:
    """校验完成后电源动作（none / sleep / hibernate / shutdown）。"""

    text = str(value if value is not None else default).strip().lower()
    if not text:
        return default
    if text not in VALID_COMPLETION_ACTIONS:
        raise ValueError(f"完成后动作仅支持 {' / '.join(VALID_COMPLETION_ACTIONS)}：{value!r}")
    return text


def normalize_arknights_channel(value: Any, *, default: str = DEFAULT_ARKNIGHTS_CHANNEL) -> str:
    """校验明日方舟渠道（official / bilibili）。"""

    text = str(value if value is not None else default).strip().lower()
    if not text:
        return default
    if text not in VALID_ARKNIGHTS_CHANNELS:
        raise ValueError(f"明日方舟渠道仅支持 {' / '.join(VALID_ARKNIGHTS_CHANNELS)}：{value!r}")
    return text


def normalize_proxy_url(value: Any, *, label: str = "HTTP 代理") -> str:
    """校验可选 HTTP 代理地址。"""

    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https", "socks5", "socks5h"} or not parsed.netloc:
        raise ValueError(f"{label}格式无效（需包含 http:// 或 https://）：{value!r}")
    return text


def normalize_github_proxy_prefix(value: Any) -> str:
    """校验可选 GitHub 镜像前缀。"""

    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"GitHub 代理前缀必须以 http:// 或 https:// 开头：{value!r}")
    return text.rstrip("/") + "/"


def mask_config_state(state: dict[str, Any]) -> dict[str, Any]:
    """返回对外暴露的安全配置副本（脱敏 Server 酱 Key）。"""

    masked = copy.deepcopy(state)
    raw_key = str(masked.get("server_chan_key") or "").strip()
    masked["server_chan_key_configured"] = bool(raw_key)
    masked["server_chan_key"] = MASKED_SECRET if raw_key else ""
    return masked


def parse_int(value: Any, label: str, minimum: int, maximum: int) -> int:
    """严格解析范围内的整数值（拒绝布尔值）。"""

    if isinstance(value, bool):
        raise ValueError(f"{label}必须是整数")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是整数") from exc
    if not minimum <= parsed <= maximum:
        raise ValueError(f"{label}必须在 {minimum} 到 {maximum} 之间")
    return parsed


def parse_probe_interval_seconds(value: Any) -> int:
    """校验定时探测间隔秒数：0 表示关闭，启用时必须在 10 到 3600 秒之间。"""

    if isinstance(value, bool):
        raise ValueError("定时探测间隔必须是整数")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("定时探测间隔必须是整数") from exc
    if parsed == 0:
        return 0
    if not 10 <= parsed <= 3600:
        raise ValueError("定时探测间隔必须为 0（关闭）或 10 到 3600 秒")
    return parsed


def resolve_timezone(tz_name: str | None = None) -> tuple[str, tzinfo]:
    """解析时区名称，在缺少 tzdata 的极简环境中安全回退至 UTC+8。"""

    name = (tz_name or os.environ.get("WOL_TZ") or os.environ.get("TZ") or "Asia/Shanghai").strip()
    if not name:
        name = "Asia/Shanghai"
    try:
        return name, ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name in {"Asia/Shanghai", "Asia/Beijing", "CST-8", "UTC+8"}:
            return name, timezone(timedelta(hours=8))
        return "UTC", timezone.utc


def compute_next_wake_at(
    enabled: bool,
    wol_times: list[str],
    now: datetime,
) -> str | None:
    """计算下一次定时唤醒的 ISO 时间字符串。"""

    if not enabled or not wol_times:
        return None
    candidates: list[datetime] = []
    for item in wol_times:
        hour, minute = (int(part) for part in item.split(":", 1))
        today_target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if today_target <= now:
            today_target += timedelta(days=1)
        candidates.append(today_target)
    return min(candidates).isoformat(timespec="seconds") if candidates else None


class WolStateStore:
    """持久化 WOL 配置、同步时间列表与最近发送记录。"""

    def __init__(self, config_path: Path, defaults: dict[str, Any] | None = None) -> None:
        self.config_path = Path(config_path)
        self._lock = threading.RLock()
        self._defaults = self._build_defaults(defaults or {})
        self._state = self._load_or_init()

    @staticmethod
    def _build_defaults(overrides: dict[str, Any]) -> dict[str, Any]:
        raw_mac = str(overrides.get("mac", os.environ.get("WOL_MAC", ""))).strip()
        mac = normalize_mac(raw_mac) if raw_mac else ""
        raw_ip = str(overrides.get("ip", os.environ.get("WOL_IP", ""))).strip()
        ip = normalize_ip(raw_ip) if raw_ip else ""
        broadcast = ", ".join(
            parse_broadcast_targets(str(overrides.get("broadcast", os.environ.get("WOL_BROADCAST", DEFAULT_BROADCAST))))
        )
        port = parse_int(overrides.get("port", os.environ.get("WOL_PORT", DEFAULT_PORT)), "UDP 端口", 1, 65535)
        lead_minutes = parse_int(
            overrides.get("lead_minutes", os.environ.get("WOL_LEAD_MINUTES", DEFAULT_LEAD_MINUTES)),
            "提前时间",
            0,
            1440,
        )
        shutdown_verify_seconds = parse_int(
            overrides.get(
                "shutdown_verify_seconds",
                os.environ.get("WOL_SHUTDOWN_VERIFY_SECONDS", DEFAULT_SHUTDOWN_VERIFY_SECONDS),
            ),
            "关机校验等待",
            0,
            86400,
        )
        wake_verify_seconds = parse_int(
            overrides.get(
                "wake_verify_seconds",
                os.environ.get("WOL_WAKE_VERIFY_SECONDS", DEFAULT_WAKE_VERIFY_SECONDS),
            ),
            "唤醒校验超时",
            10,
            600,
        )
        probe_interval_seconds = parse_probe_interval_seconds(
            overrides.get(
                "probe_interval_seconds",
                os.environ.get("WOL_PROBE_INTERVAL_SECONDS", DEFAULT_PROBE_INTERVAL_SECONDS),
            )
        )
        tz_name, _ = resolve_timezone(str(overrides.get("timezone", "")))
        schedule_mode = normalize_schedule_mode(
            overrides.get("schedule_mode", os.environ.get("WOL_SCHEDULE_MODE", DEFAULT_SCHEDULE_MODE))
        )
        scheduled_completion_action = normalize_completion_action(
            overrides.get(
                "scheduled_completion_action",
                os.environ.get("WOL_SCHEDULED_COMPLETION_ACTION", DEFAULT_COMPLETION_ACTION),
            )
        )
        server_chan_enabled = parse_bool(
            overrides.get("server_chan_enabled", os.environ.get("WOL_SERVER_CHAN_ENABLED", "true")),
            default=True,
            label="Server 酱开关",
        )
        server_chan_key = str(
            overrides.get("server_chan_key", os.environ.get("WOL_SERVER_CHAN_KEY", "")) or ""
        ).strip()
        radar_interval_minutes = parse_int(
            overrides.get(
                "radar_interval_minutes",
                os.environ.get("WOL_RADAR_INTERVAL_MINUTES", DEFAULT_RADAR_INTERVAL_MINUTES),
            ),
            "更新雷达巡检间隔",
            1,
            1440,
        )
        arknights_channel = normalize_arknights_channel(
            overrides.get("arknights_channel", os.environ.get("WOL_ARKNIGHTS_CHANNEL", DEFAULT_ARKNIGHTS_CHANNEL))
        )
        endfield_channel = (
            str(overrides.get("endfield_channel", os.environ.get("WOL_ENDFIELD_CHANNEL", DEFAULT_ENDFIELD_CHANNEL)))
            .strip()
            or DEFAULT_ENDFIELD_CHANNEL
        )
        endfield_sub_channel = (
            str(
                overrides.get(
                    "endfield_sub_channel",
                    os.environ.get("WOL_ENDFIELD_SUB_CHANNEL", DEFAULT_ENDFIELD_SUB_CHANNEL),
                )
            ).strip()
            or DEFAULT_ENDFIELD_SUB_CHANNEL
        )
        http_proxy = normalize_proxy_url(
            overrides.get("http_proxy", os.environ.get("WOL_HTTP_PROXY", "")),
            label="HTTP 代理",
        )
        github_proxy_prefix = normalize_github_proxy_prefix(
            overrides.get("github_proxy_prefix", os.environ.get("WOL_GITHUB_PROXY_PREFIX", ""))
        )
        return {
            "enabled": bool(overrides.get("enabled", True)),
            "mac": mac,
            "mac_auto": not bool(mac),
            "ip": ip,
            "ip_auto": not bool(ip),
            "broadcast": broadcast,
            "broadcast_auto": broadcast == DEFAULT_BROADCAST,
            "port": port,
            "lead_minutes": lead_minutes,
            "shutdown_verify_seconds": shutdown_verify_seconds,
            "wake_verify_seconds": wake_verify_seconds,
            "probe_interval_seconds": probe_interval_seconds,
            "schedule_mode": schedule_mode,
            "scheduled_completion_action": scheduled_completion_action,
            "schedule_times": [],
            "wol_times": [],
            "server_chan_enabled": server_chan_enabled,
            "server_chan_key": server_chan_key,
            "radar_interval_minutes": radar_interval_minutes,
            "arknights_channel": arknights_channel,
            "endfield_channel": endfield_channel,
            "endfield_sub_channel": endfield_sub_channel,
            "http_proxy": http_proxy,
            "github_proxy_prefix": github_proxy_prefix,
            "timezone": tz_name,
            "source": "init",
            "updated_at": None,
            "last_sync_at": None,
            "device_state": "offline",
            "device_state_detail": "",
            "device_state_updated_at": None,
            "pending_power_action": "",
            "expected_power_at": None,
            "expected_verify_at": None,
            "wake_warning": False,
            "history": [],
        }

    def _load_or_init(self) -> dict[str, Any]:
        with self._lock:
            if not self.config_path.is_file():
                state = copy.deepcopy(self._defaults)
                self._write_locked(state)
                return state
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("WOL 配置文件格式无效")
            merged = {**copy.deepcopy(self._defaults), **raw}
            merged["mac"] = normalize_mac(str(merged["mac"])) if merged.get("mac") else ""
            merged["ip"] = normalize_ip(str(merged["ip"])) if merged.get("ip") else ""
            merged["broadcast"] = ", ".join(parse_broadcast_targets(str(merged.get("broadcast", DEFAULT_BROADCAST))))
            merged["port"] = parse_int(merged.get("port", DEFAULT_PORT), "UDP 端口", 1, 65535)
            merged["lead_minutes"] = parse_int(
                merged.get("lead_minutes", DEFAULT_LEAD_MINUTES), "提前时间", 0, 1440
            )
            merged["shutdown_verify_seconds"] = parse_int(
                merged.get("shutdown_verify_seconds", DEFAULT_SHUTDOWN_VERIFY_SECONDS),
                "关机校验等待",
                0,
                86400,
            )
            merged["wake_verify_seconds"] = parse_int(
                merged.get("wake_verify_seconds", DEFAULT_WAKE_VERIFY_SECONDS),
                "唤醒校验超时",
                10,
                600,
            )
            merged["probe_interval_seconds"] = parse_probe_interval_seconds(
                merged.get("probe_interval_seconds", DEFAULT_PROBE_INTERVAL_SECONDS)
            )
            merged["schedule_mode"] = normalize_schedule_mode(merged.get("schedule_mode", DEFAULT_SCHEDULE_MODE))
            merged["scheduled_completion_action"] = normalize_completion_action(
                merged.get("scheduled_completion_action", DEFAULT_COMPLETION_ACTION)
            )
            merged["schedule_times"] = normalize_times(merged.get("schedule_times", []))
            merged["wol_times"] = normalize_times(merged.get("wol_times", []))
            merged["enabled"] = bool(merged.get("enabled", True))
            merged["server_chan_enabled"] = parse_bool(
                merged.get("server_chan_enabled", True), default=True, label="Server 酱开关"
            )
            merged["server_chan_key"] = str(merged.get("server_chan_key") or "").strip()
            merged["radar_interval_minutes"] = parse_int(
                merged.get("radar_interval_minutes", DEFAULT_RADAR_INTERVAL_MINUTES),
                "更新雷达巡检间隔",
                1,
                1440,
            )
            merged["arknights_channel"] = normalize_arknights_channel(
                merged.get("arknights_channel", DEFAULT_ARKNIGHTS_CHANNEL)
            )
            merged["endfield_channel"] = (
                str(merged.get("endfield_channel") or DEFAULT_ENDFIELD_CHANNEL).strip() or DEFAULT_ENDFIELD_CHANNEL
            )
            merged["endfield_sub_channel"] = (
                str(merged.get("endfield_sub_channel") or DEFAULT_ENDFIELD_SUB_CHANNEL).strip()
                or DEFAULT_ENDFIELD_SUB_CHANNEL
            )
            merged["http_proxy"] = normalize_proxy_url(merged.get("http_proxy", ""), label="HTTP 代理")
            merged["github_proxy_prefix"] = normalize_github_proxy_prefix(merged.get("github_proxy_prefix", ""))
            merged["mac_auto"] = (not bool(merged["mac"])) if "mac_auto" not in raw else bool(merged["mac_auto"])
            merged["ip_auto"] = (not bool(merged["ip"])) if "ip_auto" not in raw else bool(merged["ip_auto"])
            merged["broadcast_auto"] = (
                (merged["broadcast"] == DEFAULT_BROADCAST)
                if "broadcast_auto" not in raw
                else bool(merged["broadcast_auto"])
            )
            if merged.get("device_state") not in VALID_DEVICE_STATES:
                merged["device_state"] = "offline"
            merged["device_state_detail"] = str(merged.get("device_state_detail") or "")
            merged["pending_power_action"] = str(merged.get("pending_power_action") or "")
            merged["wake_warning"] = bool(merged.get("wake_warning", False))
            history = merged.get("history", [])
            merged["history"] = list(history)[:MAX_HISTORY_ITEMS] if isinstance(history, list) else []
            return merged

    def read(self) -> dict[str, Any]:
        """返回当前配置的深拷贝。"""

        with self._lock:
            return copy.deepcopy(self._state)

    def read_scheduler_view(self) -> tuple[bool, str, tuple[str, ...]]:
        """供每秒调度检查使用的轻量视图，避免深拷贝整份配置与历史记录。"""

        with self._lock:
            return (
                bool(self._state.get("enabled")),
                str(self._state.get("mac") or ""),
                tuple(self._state.get("wol_times") or ()),
            )

    def read_hub_scheduler_view(self) -> dict[str, Any]:
        """供中枢定时调度使用的轻量视图（包含调度模式与默认完成动作）。"""

        with self._lock:
            return {
                "enabled": bool(self._state.get("enabled")),
                "mac": str(self._state.get("mac") or ""),
                "wol_times": tuple(self._state.get("wol_times") or ()),
                "schedule_times": tuple(self._state.get("schedule_times") or ()),
                "schedule_mode": str(self._state.get("schedule_mode") or DEFAULT_SCHEDULE_MODE),
                "scheduled_completion_action": str(
                    self._state.get("scheduled_completion_action") or DEFAULT_COMPLETION_ACTION
                ),
                "lead_minutes": int(self._state.get("lead_minutes", DEFAULT_LEAD_MINUTES)),
            }

    def update(self, mutator: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
        """在锁内原子修改并持久化配置。"""

        with self._lock:
            draft = copy.deepcopy(self._state)
            updated = mutator(draft)
            self._write_locked(updated)
            self._state = updated
            return copy.deepcopy(self._state)

    def _write_locked(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.config_path.with_name(self.config_path.name + ".tmp")
        temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp_path, self.config_path)
