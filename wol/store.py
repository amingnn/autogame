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
DEFAULT_WAKE_VERIFY_SECONDS = 90
DEFAULT_SHUTDOWN_VERIFY_SECONDS = 60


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
            5,
            3600,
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
        tz_name, _ = resolve_timezone(str(overrides.get("timezone", "")))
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
            "schedule_times": [],
            "wol_times": [],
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
                5,
                3600,
            )
            merged["wake_verify_seconds"] = parse_int(
                merged.get("wake_verify_seconds", DEFAULT_WAKE_VERIFY_SECONDS),
                "唤醒校验超时",
                10,
                600,
            )
            merged["schedule_times"] = normalize_times(merged.get("schedule_times", []))
            merged["wol_times"] = normalize_times(merged.get("wol_times", []))
            merged["enabled"] = bool(merged.get("enabled", True))
            merged["mac_auto"] = (not bool(merged["mac"])) if "mac_auto" not in raw else bool(merged["mac_auto"])
            merged["ip_auto"] = (not bool(merged["ip"])) if "ip_auto" not in raw else bool(merged["ip_auto"])
            merged["broadcast_auto"] = (
                (merged["broadcast"] == DEFAULT_BROADCAST)
                if "broadcast_auto" not in raw
                else bool(merged["broadcast_auto"])
            )
            if merged.get("device_state") not in {"offline", "waking", "online", "shutting_down"}:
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
