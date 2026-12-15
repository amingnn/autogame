"""NAS 端极简 Wake-on-LAN 定时唤醒与网页管理服务（仅依赖 Python 标准库）。"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import mimetypes
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone, tzinfo
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# 同时支持 `python -m wol.server` 与直接运行 `python wol/server.py`。
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from wol.probe import normalize_ip, probe_host_online
from wol.wake import (
    DEFAULT_BROADCAST,
    DEFAULT_LEAD_MINUTES,
    DEFAULT_PORT,
    compute_wol_times,
    normalize_mac,
    normalize_times,
    parse_broadcast_targets,
    send_magic_packet,
)


STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_HISTORY_ITEMS = 30
MAX_REQUEST_BODY_BYTES = 64 * 1024
DEFAULT_WAKE_VERIFY_SECONDS = 90
DEFAULT_SHUTDOWN_VERIFY_SECONDS = 60

POWER_ACTION_LABELS = {
    "shutdown": "关机",
    "sleep": "睡眠",
    "hibernate": "休眠",
    "none": "保持在线",
}

logger = logging.getLogger("autogame.wol")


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
        port = _parse_int(overrides.get("port", os.environ.get("WOL_PORT", DEFAULT_PORT)), "UDP 端口", 1, 65535)
        lead_minutes = _parse_int(
            overrides.get("lead_minutes", os.environ.get("WOL_LEAD_MINUTES", DEFAULT_LEAD_MINUTES)),
            "提前时间",
            0,
            1440,
        )
        shutdown_verify_seconds = _parse_int(
            overrides.get(
                "shutdown_verify_seconds",
                os.environ.get("WOL_SHUTDOWN_VERIFY_SECONDS", DEFAULT_SHUTDOWN_VERIFY_SECONDS),
            ),
            "关机校验等待",
            5,
            3600,
        )
        wake_verify_seconds = _parse_int(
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
                state = dict(self._defaults)
                self._write_locked(state)
                return state
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("WOL 配置文件格式无效")
            merged = {**self._defaults, **raw}
            if merged.get("mac"):
                merged["mac"] = normalize_mac(str(merged["mac"]))
            else:
                merged["mac"] = ""
            if merged.get("ip"):
                merged["ip"] = normalize_ip(str(merged["ip"]))
            else:
                merged["ip"] = ""
            merged["broadcast"] = ", ".join(parse_broadcast_targets(str(merged.get("broadcast", DEFAULT_BROADCAST))))
            merged["port"] = _parse_int(merged.get("port", DEFAULT_PORT), "UDP 端口", 1, 65535)
            merged["lead_minutes"] = _parse_int(
                merged.get("lead_minutes", DEFAULT_LEAD_MINUTES), "提前时间", 0, 1440
            )
            merged["shutdown_verify_seconds"] = _parse_int(
                merged.get("shutdown_verify_seconds", DEFAULT_SHUTDOWN_VERIFY_SECONDS),
                "关机校验等待",
                5,
                3600,
            )
            merged["wake_verify_seconds"] = _parse_int(
                merged.get("wake_verify_seconds", DEFAULT_WAKE_VERIFY_SECONDS),
                "唤醒校验超时",
                10,
                600,
            )
            merged["schedule_times"] = normalize_times(merged.get("schedule_times", []))
            merged["wol_times"] = normalize_times(merged.get("wol_times", []))
            merged["enabled"] = bool(merged.get("enabled", True))
            if "mac_auto" not in raw:
                merged["mac_auto"] = not bool(merged["mac"])
            else:
                merged["mac_auto"] = bool(merged["mac_auto"])
            if "ip_auto" not in raw:
                merged["ip_auto"] = not bool(merged["ip"])
            else:
                merged["ip_auto"] = bool(merged["ip_auto"])
            if "broadcast_auto" not in raw:
                merged["broadcast_auto"] = merged["broadcast"] == DEFAULT_BROADCAST
            else:
                merged["broadcast_auto"] = bool(merged["broadcast_auto"])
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
            return json.loads(json.dumps(self._state, ensure_ascii=False))

    def update(self, mutator: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
        """在锁内原子修改并持久化配置。"""

        with self._lock:
            draft = json.loads(json.dumps(self._state, ensure_ascii=False))
            updated = mutator(draft)
            self._write_locked(updated)
            self._state = updated
            return json.loads(json.dumps(self._state, ensure_ascii=False))

    def _write_locked(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.config_path.with_name(self.config_path.name + ".tmp")
        temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp_path, self.config_path)


class WolService:
    """核心 WOL 业务：配置管理、定时同步、后台调度与手动发送。"""

    def __init__(
        self,
        store: WolStateStore,
        *,
        token: str = "",
        sender: Callable[..., dict[str, object]] = send_magic_packet,
        prober: Callable[..., dict[str, object]] = probe_host_online,
        now_fn: Callable[[], datetime] | None = None,
        tz_name: str | None = None,
        wake_poll_interval: float = 3.0,
        shutdown_confirm_interval: float = 5.0,
        shutdown_confirm_attempts: int = 3,
    ) -> None:
        self.store = store
        self.token = str(token or "").strip()
        self._sender = sender
        self._prober = prober
        self._wake_poll_interval = max(0.05, float(wake_poll_interval))
        self._shutdown_confirm_interval = max(0.05, float(shutdown_confirm_interval))
        self._shutdown_confirm_attempts = max(1, int(shutdown_confirm_attempts))
        resolved_name, self._tz = resolve_timezone(tz_name or store.read().get("timezone"))
        self.tz_name = resolved_name
        self._now_fn = now_fn or (lambda: datetime.now(self._tz))
        self._fired_lock = threading.Lock()
        self._fired_keys: set[tuple[str, str]] = set()
        self._monitor_lock = threading.Lock()
        self._monitor_gen = 0
        self._monitor_cancel = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def now(self) -> datetime:
        """返回服务当前时区时间。"""

        current = self._now_fn()
        if current.tzinfo is None:
            return current.replace(tzinfo=self._tz)
        return current.astimezone(self._tz)

    def check_token(self, provided: str | None) -> bool:
        """校验访问密钥；未配置 WOL_TOKEN 时放行。"""

        if not self.token:
            return True
        if not provided:
            return False
        return hmac.compare_digest(self.token, provided.strip())

    def get_snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        """返回完整配置、服务端时间和下一次唤醒时间。"""

        current = now or self.now()
        state = self.store.read()
        state["timezone"] = self.tz_name
        state["server_time"] = current.isoformat(timespec="seconds")
        state["next_wake_at"] = compute_next_wake_at(
            bool(state.get("enabled")) and bool(state.get("mac")),
            list(state.get("wol_times") or []),
            current,
        )
        state["auth_required"] = bool(self.token)
        return state

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """更新目标 MAC、广播地址、端口、开关或时间配置。"""

        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        now_iso = self.now().isoformat(timespec="seconds")

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            if "enabled" in payload:
                state["enabled"] = bool(payload["enabled"])
            if "mac" in payload:
                raw_mac = str(payload["mac"] or "").strip()
                new_mac = normalize_mac(raw_mac) if raw_mac else ""
                if not new_mac:
                    state["mac_auto"] = True
                elif new_mac != state.get("mac"):
                    state["mac_auto"] = False
                state["mac"] = new_mac
            if "ip" in payload:
                raw_ip = str(payload["ip"] or "").strip()
                new_ip = normalize_ip(raw_ip) if raw_ip else ""
                if not new_ip:
                    state["ip_auto"] = True
                elif new_ip != state.get("ip"):
                    state["ip_auto"] = False
                state["ip"] = new_ip
            if "broadcast" in payload:
                new_broadcast = ", ".join(parse_broadcast_targets(str(payload["broadcast"] or "")))
                if new_broadcast != state.get("broadcast"):
                    state["broadcast_auto"] = new_broadcast == DEFAULT_BROADCAST
                state["broadcast"] = new_broadcast
            if "port" in payload:
                state["port"] = _parse_int(payload["port"], "UDP 端口", 1, 65535)
            if "shutdown_verify_seconds" in payload:
                state["shutdown_verify_seconds"] = _parse_int(
                    payload["shutdown_verify_seconds"], "关机校验等待", 5, 3600
                )
            if "wake_verify_seconds" in payload:
                state["wake_verify_seconds"] = _parse_int(
                    payload["wake_verify_seconds"], "唤醒校验超时", 10, 600
                )
            lead_changed = False
            if "lead_minutes" in payload:
                new_lead = _parse_int(payload["lead_minutes"], "提前时间", 0, 1440)
                lead_changed = new_lead != state.get("lead_minutes")
                state["lead_minutes"] = new_lead
            if "schedule_times" in payload:
                raw_schedule = payload["schedule_times"]
                if not isinstance(raw_schedule, list):
                    raise ValueError("schedule_times 必须是时间数组")
                state["schedule_times"] = normalize_times(raw_schedule)
                if "wol_times" not in payload:
                    state["wol_times"] = compute_wol_times(state["schedule_times"], int(state["lead_minutes"]))
            if "wol_times" in payload:
                raw_wol = payload["wol_times"]
                if not isinstance(raw_wol, list):
                    raise ValueError("wol_times 必须是时间数组")
                state["wol_times"] = normalize_times(raw_wol)
            elif lead_changed and state.get("schedule_times"):
                state["wol_times"] = compute_wol_times(state["schedule_times"], int(state["lead_minutes"]))
            state["source"] = str(payload.get("source") or "web-ui")
            state["updated_at"] = now_iso
            state["timezone"] = self.tz_name
            return state

        self.store.update(mutate)
        logger.info("WOL 配置已更新")
        return self.get_snapshot()

    def sync_schedule(self, payload: dict[str, Any]) -> dict[str, Any]:
        """接收 AutoGame 桌面端同步的计划时间并更新定时唤醒时间。"""

        if not isinstance(payload, dict):
            raise ValueError("同步请求体必须是 JSON 对象")
        now_iso = self.now().isoformat(timespec="seconds")

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            lead_minutes = (
                _parse_int(payload["lead_minutes"], "提前时间", 0, 1440)
                if "lead_minutes" in payload and payload["lead_minutes"] is not None
                else int(state.get("lead_minutes", DEFAULT_LEAD_MINUTES))
            )
            enabled = bool(payload.get("enabled", True))
            schedule_times: list[str]
            wol_times: list[str]

            if "schedule_times" in payload and payload["schedule_times"] is not None:
                if not isinstance(payload["schedule_times"], list):
                    raise ValueError("schedule_times 必须是时间数组")
                schedule_times = normalize_times(payload["schedule_times"])
            else:
                schedule_times = list(state.get("schedule_times") or [])

            explicit_wol = payload.get("wol_times", payload.get("times"))
            if explicit_wol is not None:
                if not isinstance(explicit_wol, list):
                    raise ValueError("wol_times 必须是时间数组")
                wol_times = normalize_times(explicit_wol)
            else:
                wol_times = compute_wol_times(schedule_times, lead_minutes)

            self._apply_network_fields(state, payload)
            if payload.get("port") is not None and str(payload.get("port")).strip() != "":
                state["port"] = _parse_int(payload["port"], "UDP 端口", 1, 65535)

            state["enabled"] = enabled
            state["lead_minutes"] = lead_minutes
            state["schedule_times"] = schedule_times
            state["wol_times"] = wol_times
            state["source"] = str(payload.get("source") or "autogame-desktop")
            state["updated_at"] = now_iso
            state["last_sync_at"] = now_iso
            state["timezone"] = self.tz_name
            return state

        self.store.update(mutate)
        snapshot = self.get_snapshot()
        logger.info(
            "收到计划同步：enabled=%s, schedule_times=%s, lead=%smin -> wol_times=%s",
            snapshot["enabled"],
            snapshot["schedule_times"],
            snapshot["lead_minutes"],
            snapshot["wol_times"],
        )
        return snapshot

    def trigger_wake(
        self,
        payload: dict[str, Any] | None = None,
        *,
        trigger: str = "manual",
        scheduled_time: str | None = None,
    ) -> dict[str, Any]:
        """立即发送 WOL 魔术包并写入发送历史。"""

        data = payload if isinstance(payload, dict) else {}
        state = self.store.read()
        mac = str(data.get("mac") or state.get("mac") or "").strip()
        if not mac:
            raise ValueError("尚未配置目标 MAC 地址，请先在配置中填写 MAC 地址")
        broadcast = str(data.get("broadcast") or state.get("broadcast") or DEFAULT_BROADCAST)
        port = _parse_int(data.get("port", state.get("port", DEFAULT_PORT)), "UDP 端口", 1, 65535)
        sent_at = self.now().isoformat(timespec="seconds")

        try:
            result = self._sender(mac, broadcast=broadcast, port=port)
            entry: dict[str, Any] = {
                "sent_at": sent_at,
                "trigger": trigger,
                "scheduled_time": scheduled_time,
                "mac": result["mac"],
                "port": result["port"],
                "targets": result["targets"],
                "failed": result.get("failed") or {},
                "ok": True,
                "error": "",
            }
            self._append_history(entry)
            self._set_device_state(
                "waking",
                "已发送魔术包，等待设备上线…",
                warning=False,
                pending_power_action="",
                expected_power_at=None,
                expected_verify_at=None,
            )
            wake_timeout = int(state.get("wake_verify_seconds", DEFAULT_WAKE_VERIFY_SECONDS))
            self._start_wake_monitor(wake_timeout)
            logger.info(
                "WOL 魔术包已发送（%s）：mac=%s targets=%s port=%s",
                trigger,
                result["mac"],
                result["targets"],
                result["port"],
            )
            return {**result, "sent_at": sent_at, "trigger": trigger, "entry": entry}
        except Exception as exc:
            entry = {
                "sent_at": sent_at,
                "trigger": trigger,
                "scheduled_time": scheduled_time,
                "mac": mac,
                "port": port,
                "targets": parse_broadcast_targets(broadcast),
                "failed": {},
                "ok": False,
                "error": str(exc),
            }
            self._append_history(entry)
            logger.warning("WOL 魔术包发送失败（%s）：%s", trigger, exc)
            raise

    def _apply_network_fields(self, state: dict[str, Any], payload: dict[str, Any]) -> None:
        if payload.get("mac"):
            state["mac"] = normalize_mac(str(payload["mac"]))
            state["mac_auto"] = False
        elif payload.get("detected_mac") and (not state.get("mac") or state.get("mac_auto", True)):
            state["mac"] = normalize_mac(str(payload["detected_mac"]))
            state["mac_auto"] = True
        if payload.get("ip"):
            state["ip"] = normalize_ip(str(payload["ip"]))
            state["ip_auto"] = False
        elif payload.get("detected_ip") and (not state.get("ip") or state.get("ip_auto", True)):
            state["ip"] = normalize_ip(str(payload["detected_ip"]))
            state["ip_auto"] = True
        if payload.get("broadcast"):
            state["broadcast"] = ", ".join(parse_broadcast_targets(str(payload["broadcast"])))
            state["broadcast_auto"] = False
        elif payload.get("detected_broadcast") and (
            state.get("broadcast") == DEFAULT_BROADCAST or state.get("broadcast_auto", True)
        ):
            state["broadcast"] = ", ".join(parse_broadcast_targets(str(payload["detected_broadcast"])))
            state["broadcast_auto"] = True

    def _begin_monitor_generation(self) -> tuple[int, threading.Event]:
        with self._monitor_lock:
            self._monitor_cancel.set()
            self._monitor_gen += 1
            cancel = threading.Event()
            self._monitor_cancel = cancel
            return self._monitor_gen, cancel

    def _cancel_active_monitor(self) -> int:
        with self._monitor_lock:
            self._monitor_cancel.set()
            self._monitor_gen += 1
            self._monitor_cancel = threading.Event()
            return self._monitor_gen

    def _is_generation_current(self, gen: int, cancel: threading.Event) -> bool:
        if cancel.is_set() or self._stop_event.is_set():
            return False
        with self._monitor_lock:
            return self._monitor_gen == gen

    def _set_device_state(
        self,
        device_state: str,
        detail: str,
        *,
        warning: bool = False,
        pending_power_action: str | None = None,
        expected_power_at: str | None = None,
        expected_verify_at: str | None = None,
        expected_gen: int | None = None,
    ) -> bool:
        if expected_gen is not None:
            with self._monitor_lock:
                if self._monitor_gen != expected_gen:
                    return False
        now_iso = self.now().isoformat(timespec="seconds")

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            state["device_state"] = device_state
            state["device_state_detail"] = detail
            state["device_state_updated_at"] = now_iso
            state["wake_warning"] = bool(warning)
            if pending_power_action is not None:
                state["pending_power_action"] = pending_power_action
            state["expected_power_at"] = expected_power_at
            state["expected_verify_at"] = expected_verify_at
            return state

        self.store.update(mutate)
        return True

    def _append_event_history(
        self,
        *,
        trigger: str,
        ok: bool,
        detail: str,
        mac: str = "",
        ip: str = "",
    ) -> None:
        state = self.store.read()
        entry: dict[str, Any] = {
            "sent_at": self.now().isoformat(timespec="seconds"),
            "trigger": trigger,
            "scheduled_time": None,
            "mac": mac or str(state.get("mac") or ""),
            "port": int(state.get("port", DEFAULT_PORT)),
            "targets": [ip or str(state.get("ip") or "")] if (ip or state.get("ip")) else [],
            "failed": {},
            "ok": ok,
            "error": "" if ok else detail,
            "detail": detail,
        }
        self._append_history(entry)

    def _start_wake_monitor(self, timeout_seconds: int) -> None:
        gen, cancel = self._begin_monitor_generation()

        def worker() -> None:
            started = time.monotonic()
            deadline = started + max(1.0, float(timeout_seconds))
            last_checkable = False
            while self._is_generation_current(gen, cancel):
                state = self.store.read()
                probe = self._prober(str(state.get("ip") or ""), mac=str(state.get("mac") or ""))
                last_checkable = bool(probe.get("checkable"))
                if probe.get("online"):
                    elapsed = max(1, int(round(time.monotonic() - started)))
                    method = str(probe.get("method") or "探测")
                    detail = f"已确认唤醒上线（{method}，用时 {elapsed} 秒）"
                    if self._set_device_state(
                        "online",
                        detail,
                        warning=False,
                        pending_power_action="",
                        expected_gen=gen,
                    ):
                        self._append_event_history(
                            trigger="wake_confirmed",
                            ok=True,
                            detail=detail,
                            ip=str(probe.get("ip") or ""),
                        )
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                cancel.wait(min(self._wake_poll_interval, remaining))

            if not self._is_generation_current(gen, cancel):
                return
            if last_checkable:
                detail = f"唤醒超时（{timeout_seconds} 秒内未检测到上线）"
                if self._set_device_state("offline", detail, warning=True, pending_power_action="", expected_gen=gen):
                    self._append_event_history(trigger="wake_timeout", ok=False, detail=detail)
            else:
                detail = "已发送魔术包（未配置目标 IP，待 PC 上报确认）"
                self._set_device_state("offline", detail, warning=False, pending_power_action="", expected_gen=gen)

        threading.Thread(target=worker, name=f"wol-wake-monitor-{gen}", daemon=True).start()

    def _start_shutdown_monitor(self, action: str, verify_wait_seconds: int) -> None:
        gen, cancel = self._begin_monitor_generation()
        action_label = POWER_ACTION_LABELS.get(action, action)

        def worker() -> None:
            if verify_wait_seconds > 0 and cancel.wait(float(verify_wait_seconds)):
                return
            if not self._is_generation_current(gen, cancel):
                return

            last_probe: dict[str, object] = {}
            for attempt in range(self._shutdown_confirm_attempts):
                if not self._is_generation_current(gen, cancel):
                    return
                state = self.store.read()
                probe = self._prober(str(state.get("ip") or ""), mac=str(state.get("mac") or ""))
                last_probe = probe
                if not probe.get("checkable"):
                    detail = f"已过{action_label}校验时间（未配置目标 IP，无法主动探测）"
                    if self._set_device_state(
                        "offline", detail, warning=False, pending_power_action="", expected_gen=gen
                    ):
                        self._append_event_history(trigger="shutdown_verified", ok=True, detail=detail)
                    return
                if not probe.get("online"):
                    detail = f"已确认{action_label}离线（{probe.get('ip')} 无响应）"
                    if self._set_device_state(
                        "offline", detail, warning=False, pending_power_action="", expected_gen=gen
                    ):
                        self._append_event_history(
                            trigger="shutdown_verified",
                            ok=True,
                            detail=detail,
                            ip=str(probe.get("ip") or ""),
                        )
                    return
                if attempt + 1 < self._shutdown_confirm_attempts:
                    if cancel.wait(self._shutdown_confirm_interval):
                        return

            if not self._is_generation_current(gen, cancel):
                return
            method = str(last_probe.get("method") or "探测")
            detail = f"{action_label}校验：主机仍在线（{method}），可能已手动取消"
            if self._set_device_state("online", detail, warning=True, pending_power_action="", expected_gen=gen):
                self._append_event_history(
                    trigger="shutdown_still_online",
                    ok=False,
                    detail=detail,
                    ip=str(last_probe.get("ip") or ""),
                )

        threading.Thread(target=worker, name=f"wol-shutdown-monitor-{gen}", daemon=True).start()

    def probe_now(self) -> dict[str, Any]:
        """立即主动探测目标主机当前在线状态。"""

        state = self.store.read()
        probe = self._prober(str(state.get("ip") or ""), mac=str(state.get("mac") or ""))
        if not probe.get("checkable"):
            return {"probe": probe, "snapshot": self.get_snapshot()}
        if probe.get("online"):
            method = str(probe.get("method") or "探测")
            if state.get("device_state") != "shutting_down":
                self._cancel_active_monitor()
                self._set_device_state(
                    "online",
                    f"实时探测在线（{method} · {probe.get('ip')}）",
                    warning=False,
                    pending_power_action="",
                )
        elif state.get("device_state") not in {"waking", "shutting_down"}:
            self._set_device_state(
                "offline",
                f"实时探测离线（{probe.get('ip')} 无响应）",
                warning=False,
                pending_power_action="",
            )
        return {"probe": probe, "snapshot": self.get_snapshot()}

    def handle_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        """接收 PC 客户端上报的启动、关机倒计时、取消关机或会话完成事件。"""

        if not isinstance(payload, dict):
            raise ValueError("事件请求体必须是 JSON 对象")
        event = str(payload.get("event") or "").strip().lower()
        if event not in {"session_started", "power_scheduled", "power_canceled", "session_completed"}:
            raise ValueError(f"不支持的事件类型：{event!r}")

        current_now = self.now()
        now_iso = current_now.isoformat(timespec="seconds")
        previous = self.store.read()
        was_waking = previous.get("device_state") == "waking"
        custom_detail = str(payload.get("detail") or "").strip()

        def apply_network(state: dict[str, Any]) -> dict[str, Any]:
            self._apply_network_fields(state, payload)
            state["updated_at"] = now_iso
            return state

        state_after_net = self.store.update(apply_network)

        if event == "session_started":
            self._cancel_active_monitor()
            detail = custom_detail or ("PC 已启动任务，确认唤醒成功" if was_waking else "PC 自动化任务运行中")
            self._set_device_state("online", detail, warning=False, pending_power_action="")
            self._append_event_history(
                trigger="wake_confirmed" if was_waking else "session_started",
                ok=True,
                detail=detail,
            )
            logger.info("收到 PC 启动事件：%s", detail)
            return self.get_snapshot()

        if event == "power_scheduled":
            action = str(payload.get("action") or "shutdown").strip().lower()
            if action not in {"shutdown", "sleep", "hibernate"}:
                raise ValueError(f"无效的电源动作：{action!r}")
            delay_seconds = _parse_int(payload.get("delay_seconds", 0), "电源动作延时", 0, 86400)
            configured_verify = int(state_after_net.get("shutdown_verify_seconds", DEFAULT_SHUTDOWN_VERIFY_SECONDS))
            verify_wait = max(delay_seconds, configured_verify)
            expected_power_at = (current_now + timedelta(seconds=delay_seconds)).isoformat(timespec="seconds")
            expected_verify_at = (current_now + timedelta(seconds=verify_wait)).isoformat(timespec="seconds")
            action_label = POWER_ACTION_LABELS.get(action, action)
            detail = custom_detail or f"PC 任务完成，即将{action_label}（{verify_wait} 秒后验证离线）"
            self._set_device_state(
                "shutting_down",
                detail,
                warning=False,
                pending_power_action=action,
                expected_power_at=expected_power_at,
                expected_verify_at=expected_verify_at,
            )
            self._append_event_history(trigger="power_scheduled", ok=True, detail=detail)
            self._start_shutdown_monitor(action, verify_wait)
            logger.info("收到 PC %s 指令：delay=%ss verify_wait=%ss", action_label, delay_seconds, verify_wait)
            return self.get_snapshot()

        if event == "power_canceled":
            self._cancel_active_monitor()
            action = str(payload.get("action") or previous.get("pending_power_action") or "shutdown").strip().lower()
            action_label = POWER_ACTION_LABELS.get(action, "关机")
            detail = custom_detail or f"已取消{action_label}，保持在线"
            self._set_device_state("online", detail, warning=False, pending_power_action="")
            self._append_event_history(trigger="power_canceled", ok=True, detail=detail)
            logger.info("收到 PC 取消%s事件", action_label)
            return self.get_snapshot()

        # session_completed（无电源动作，保持在线）
        self._cancel_active_monitor()
        detail = custom_detail or "PC 任务已完成，保持在线"
        self._set_device_state("online", detail, warning=False, pending_power_action="")
        self._append_event_history(trigger="session_completed", ok=True, detail=detail)
        logger.info("收到 PC 任务完成事件：%s", detail)
        return self.get_snapshot()

    def _append_history(self, entry: dict[str, Any]) -> None:
        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            history = list(state.get("history") or [])
            history.insert(0, entry)
            state["history"] = history[:MAX_HISTORY_ITEMS]
            return state

        self.store.update(mutate)

    def tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """检查当前分钟是否命中定时唤醒时间；每分钟同一时间仅触发一次。"""

        current = now or self.now()
        state = self.store.read()
        if not state.get("enabled") or not state.get("mac"):
            return []
        date_key = current.strftime("%Y-%m-%d")
        hm = current.strftime("%H:%M")
        wol_times = list(state.get("wol_times") or [])
        if hm not in wol_times:
            self._prune_fired_keys(date_key)
            return []

        key = (date_key, hm)
        with self._fired_lock:
            self._fired_keys = {item for item in self._fired_keys if item[0] == date_key}
            if key in self._fired_keys:
                return []
            self._fired_keys.add(key)

        try:
            result = self.trigger_wake(trigger="scheduled", scheduled_time=hm)
            return [result]
        except Exception:
            return []

    def _prune_fired_keys(self, date_key: str) -> None:
        with self._fired_lock:
            self._fired_keys = {item for item in self._fired_keys if item[0] == date_key}

    def start_scheduler(self, interval_seconds: float = 1.0) -> None:
        """启动后台定时唤醒检查线程。"""

        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()

        def loop() -> None:
            while not self._stop_event.is_set():
                try:
                    self.tick()
                except Exception:
                    logger.exception("定时唤醒调度检查异常")
                self._stop_event.wait(interval_seconds)

        self._thread = threading.Thread(target=loop, name="wol-scheduler", daemon=True)
        self._thread.start()

    def stop_scheduler(self) -> None:
        """停止后台定时唤醒线程与状态校验线程。"""

        self._stop_event.set()
        self._cancel_active_monitor()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None


def _parse_int(value: Any, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label}必须是整数")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是整数") from exc
    if not minimum <= parsed <= maximum:
        raise ValueError(f"{label}必须在 {minimum} 到 {maximum} 之间")
    return parsed


def create_http_server(
    service: WolService,
    host: str = "0.0.0.0",
    port: int = 8090,
) -> ThreadingHTTPServer:
    """构建带网页前端和 JSON API 的多线程 HTTP 服务。"""

    class WolRequestHandler(BaseHTTPRequestHandler):
        server_version = "AutoGameWOL/1.0"

        def log_message(self, format: str, *args: object) -> None:
            logger.info("%s - %s", self.address_string(), format % args)

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.end_headers()

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "service": "autogame-wol",
                        "auth_required": bool(service.token),
                        "now": service.now().isoformat(timespec="seconds"),
                    },
                )
                return
            if path == "/api/config":
                if not self._require_auth():
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "data": service.get_snapshot()})
                return
            self._serve_static(path)

        def do_POST(self) -> None:
            self._handle_write_request()

        def do_PUT(self) -> None:
            self._handle_write_request()

        def _handle_write_request(self) -> None:
            path = urlparse(self.path).path
            if path not in {"/api/config", "/api/schedule", "/api/wake", "/api/event", "/api/probe"}:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "接口不存在"})
                return
            if not self._require_auth():
                return
            try:
                payload = self._read_json_body(allow_empty=(path in {"/api/wake", "/api/probe"}))
                if path == "/api/config":
                    data = service.update_config(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "配置已保存"})
                elif path == "/api/schedule":
                    data = service.sync_schedule(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "定时唤醒时间已同步"})
                elif path == "/api/event":
                    data = service.handle_event(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "设备事件已记录"})
                elif path == "/api/probe":
                    data = service.probe_now()
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "状态探测完成"})
                else:
                    data = service.trigger_wake(payload, trigger="manual")
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "WOL 魔术包已发送"})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

        def _require_auth(self) -> bool:
            header_token = self.headers.get("X-WOL-Token")
            if not header_token:
                auth = self.headers.get("Authorization", "")
                if auth.lower().startswith("bearer "):
                    header_token = auth[7:].strip()
            if service.check_token(header_token):
                return True
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "访问密钥无效或未提供"})
            return False

        def _read_json_body(self, *, allow_empty: bool = False) -> dict[str, Any]:
            length_raw = self.headers.get("Content-Length", "0").strip()
            try:
                length = int(length_raw)
            except ValueError as exc:
                raise ValueError("无效的 Content-Length") from exc
            if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                raise ValueError("请求体大小超出限制")
            if length == 0:
                if allow_empty:
                    return {}
                raise ValueError("请求体不能为空")
            body = self.rfile.read(length)
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("请求体不是有效的 JSON") from exc
            if not isinstance(parsed, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return parsed

        def _serve_static(self, raw_path: str) -> None:
            relative = "index.html" if raw_path in {"", "/"} else raw_path.lstrip("/")
            base = STATIC_DIR.resolve()
            candidate = (base / relative).resolve()
            if base != candidate and base not in candidate.parents:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "禁止访问"})
                return
            if not candidate.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "页面资源不存在"})
                return
            content_type, _ = mimetypes.guess_type(str(candidate))
            if not content_type:
                content_type = "application/octet-stream"
            if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
                content_type = f"{content_type}; charset=utf-8"
            data = candidate.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-WOL-Token, Authorization")

        def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    return ReusableThreadingHTTPServer((host, port), WolRequestHandler)


def build_service_from_env(data_dir: Path | None = None) -> WolService:
    """从环境变量构建默认 WOL 服务实例。"""

    resolved_data = data_dir or Path(os.environ.get("WOL_DATA_DIR") or (PROJECT_ROOT / "data" / "wol"))
    config_path = Path(os.environ.get("WOL_CONFIG_PATH") or (resolved_data / "wol-config.json"))
    store = WolStateStore(config_path)
    return WolService(store, token=os.environ.get("WOL_TOKEN", ""))


def main(argv: list[str] | None = None) -> None:
    """启动 NAS 端 WOL HTTP 服务与定时唤醒后台线程。"""

    parser = argparse.ArgumentParser(description="AutoGame NAS WOL 定时唤醒服务")
    parser.add_argument("--host", default=os.environ.get("WOL_LISTEN_HOST", "0.0.0.0"))
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("WOL_LISTEN_PORT", "8090")),
    )
    parser.add_argument("--data-dir", default=os.environ.get("WOL_DATA_DIR", ""))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=os.environ.get("WOL_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )

    service = build_service_from_env(Path(args.data_dir) if args.data_dir else None)
    service.start_scheduler()
    server = create_http_server(service, host=args.host, port=args.port)

    def handle_signal(signum: int, _frame: object) -> None:
        logger.info("收到退出信号 %s，正在停止 WOL 服务", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_signal)
        except ValueError:
            pass

    logger.info("AutoGame WOL 服务已启动：http://%s:%s (timezone=%s)", args.host, args.port, service.tz_name)
    try:
        server.serve_forever()
    finally:
        service.stop_scheduler()
        server.server_close()


if __name__ == "__main__":
    main()
