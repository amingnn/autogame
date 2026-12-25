"""AutoGame NAS 中枢核心业务：WOL 状态机、长轮询调度、配置影子、日志截图与更新雷达。"""

from __future__ import annotations

import copy
import hmac
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from wol.hub_notify import HubNotifier
from wol.probe import normalize_ip, probe_host_online
from wol.shadow_store import ShadowStore
from wol.store import (
    DEFAULT_ARKNIGHTS_CHANNEL,
    DEFAULT_COMPLETION_ACTION,
    DEFAULT_ENDFIELD_CHANNEL,
    DEFAULT_ENDFIELD_SUB_CHANNEL,
    DEFAULT_PROBE_INTERVAL_SECONDS,
    DEFAULT_RADAR_INTERVAL_MINUTES,
    DEFAULT_SCHEDULE_MODE,
    DEFAULT_SHUTDOWN_VERIFY_SECONDS,
    DEFAULT_WAKE_VERIFY_SECONDS,
    MASKED_SECRET,
    MAX_HISTORY_ITEMS,
    WolStateStore,
    compute_next_wake_at,
    mask_config_state,
    normalize_arknights_channel,
    normalize_completion_action,
    normalize_github_proxy_prefix,
    normalize_proxy_url,
    normalize_schedule_mode,
    parse_bool,
    parse_int,
    parse_probe_interval_seconds,
    resolve_timezone,
)
from wol.update_radar import UpdateRadar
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


POWER_ACTION_LABELS = {
    "shutdown": "关机",
    "sleep": "睡眠",
    "hibernate": "休眠",
    "none": "保持在线",
}

DEFAULT_AGENT_TIMEOUT_SECONDS = 45.0
DEFAULT_POLL_TIMEOUT_SECONDS = 25.0
MAX_SESSION_LOGS = 1000
MAX_TASK_LOGS = 500
VALID_PUBLIC_CONTROL_ACTIONS = (
    "run_all",
    "run_task",
    "stop_task",
    "stop_all",
    "kill_processes",
    "cancel_power",
    "capture_screenshot",
)
_LEVEL_RANK = {
    "ALL": 0,
    "DEBUG": 10,
    "INFO": 20,
    "WARNING": 30,
    "WARN": 30,
    "ERROR": 40,
    "CRITICAL": 50,
}
_LOG_LEVEL_PATTERN = re.compile(r"\|\s*(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\s*\|", re.IGNORECASE)
_LOG_TAG_LEVEL_PATTERN = re.compile(r"\[(DBG|INF|WRN|WARN|WARNING|ERR|ERROR|CRT|CRITICAL)\]", re.IGNORECASE)
_SHORT_LEVEL_MAP = {
    "DBG": "DEBUG",
    "INF": "INFO",
    "WRN": "WARNING",
    "WARN": "WARNING",
    "WARNING": "WARNING",
    "ERR": "ERROR",
    "ERROR": "ERROR",
    "CRT": "CRITICAL",
    "CRITICAL": "CRITICAL",
}

logger = logging.getLogger("autogame.wol")


def _extract_log_level(line: str) -> str:
    match = _LOG_LEVEL_PATTERN.search(line)
    if match:
        token = match.group(1).upper()
        return "WARNING" if token == "WARN" else token
    tag_match = _LOG_TAG_LEVEL_PATTERN.search(line)
    if tag_match:
        return _SHORT_LEVEL_MAP.get(tag_match.group(1).upper(), "INFO")
    return "INFO"


def _normalize_log_entry(item: Any) -> str:
    if isinstance(item, str):
        return item.rstrip("\r\n")
    if isinstance(item, dict):
        ts = str(item.get("timestamp") or item.get("time") or "").strip()
        lvl = str(item.get("level") or "INFO").strip().upper()
        task = str(item.get("task") or item.get("source") or "").strip()
        msg = str(item.get("message") or item.get("text") or "").strip()
        parts = [p for p in (ts, f"{lvl:<7}" if lvl else "", task, msg) if p]
        return " | ".join(parts)
    return str(item).rstrip("\r\n")


def _filter_logs(lines: list[str], *, min_level: str, limit: int, task_filter: str = "all") -> list[str]:
    threshold = _LEVEL_RANK.get(min_level.upper(), 0)
    task_key = str(task_filter or "all").strip().lower()
    task_pattern = (
        re.compile(rf"(?:\|\s*{re.escape(task_key)}(?:\s*\||\b)|\[{re.escape(task_key)}\])", re.IGNORECASE)
        if task_key and task_key != "all"
        else None
    )
    matched: list[str] = []
    for line in lines:
        if threshold > 0:
            lvl = _extract_log_level(line)
            if _LEVEL_RANK.get(lvl, 20) < threshold:
                continue
        if task_pattern is not None and not task_pattern.search(line):
            continue
        matched.append(line)
    return matched[-limit:]


def _empty_screenshot() -> dict[str, Any]:
    return {
        "available": False,
        "captured_at": None,
        "content_type": "image/jpeg",
        "data_base64": "",
        "width": 0,
        "height": 0,
        "request_id": "",
        "error": "",
    }


class WolService:
    """核心 AutoGame NAS 中枢服务：WOL、Agent 协同、长轮询指令、配置影子与更新雷达。"""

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
        shutdown_confirm_attempts: int = 5,
        shadow_store: ShadowStore | None = None,
        notifier: HubNotifier | None = None,
        radar: UpdateRadar | None = None,
        agent_timeout_seconds: float = DEFAULT_AGENT_TIMEOUT_SECONDS,
        auto_radar: bool = False,
        auto_probe: bool = False,
        probe_confirm_delay: float = 1.5,
    ) -> None:
        self.store = store
        self.token = str(token or "").strip()
        self._sender = sender
        self._prober = prober
        self._wake_poll_interval = max(0.05, float(wake_poll_interval))
        self._shutdown_confirm_interval = max(0.05, float(shutdown_confirm_interval))
        self._shutdown_confirm_attempts = max(1, int(shutdown_confirm_attempts))
        self._agent_timeout_seconds = max(5.0, float(agent_timeout_seconds))
        self._auto_radar = bool(auto_radar)
        self._auto_probe = bool(auto_probe)
        self._probe_confirm_delay = max(0.0, float(probe_confirm_delay))

        resolved_name, self._tz = resolve_timezone(tz_name or store.read().get("timezone"))
        self.tz_name = resolved_name
        self._now_fn = now_fn or (lambda: datetime.now(self._tz))

        data_dir = store.config_path.parent
        self.shadow_store = shadow_store or ShadowStore(data_dir / "hub-shadow.json")
        self.notifier = notifier or HubNotifier(
            data_dir / "notify.log",
            settings_provider=self.get_notify_settings,
            now_fn=self.now,
        )
        self.radar = radar or UpdateRadar(
            data_dir / "update-radar.json",
            notifier=self.notifier,
            settings_provider=self.get_radar_settings,
            now_fn=self.now,
            task_counts_provider=self.get_task_success_counts,
        )
        if radar is not None and not getattr(radar, "_has_custom_task_counts_provider", True):
            radar.set_task_counts_provider(self.get_task_success_counts)

        self._fired_lock = threading.Lock()
        self._fired_keys: set[tuple[str, str, str]] = set()
        self._monitor_lock = threading.Lock()
        self._monitor_gen = 0
        self._monitor_cancel = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._radar_thread: threading.Thread | None = None
        self._probe_thread: threading.Thread | None = None

        # 运行态（Agent 存活、任务状态、日志、按需单张截图、探测时间戳与长轮询条件变量）
        self._runtime_lock = threading.RLock()
        self._poll_cond = threading.Condition(self._runtime_lock)
        self._last_probe_at: datetime | None = None
        self._last_probe_method: str = ""
        self._probe_in_flight = False
        self._agent_connected = False
        self._agent_id = ""
        self._agent_hostname = ""
        self._agent_version = ""
        self._agent_started_at: str | None = None
        self._agent_last_seen: datetime | None = None
        self._batch_running = False
        self._batch_started_at: str | None = None
        self._power_countdown: dict[str, Any] | None = None
        self._tasks: list[dict[str, Any]] = []
        self._session_logs: deque[str] = deque(maxlen=MAX_SESSION_LOGS)
        self._task_logs: dict[str, deque[str]] = {}
        self._last_report: dict[str, Any] | None = None
        self._screenshot: dict[str, Any] = _empty_screenshot()

        # 启动时把已持久化的 PC 本地版本同步到雷达摘要中（必须在运行态锁初始化之后）
        self.radar.sync_local_versions(
            self.shadow_store.get_local_versions(),
            tool_versions=self.shadow_store.get_tool_versions(),
        )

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

    def get_notify_settings(self) -> dict[str, Any]:
        """返回内部通知模块使用的未脱敏配置。"""

        state = self.store.read()
        return {
            "server_chan_enabled": bool(state.get("server_chan_enabled", True)),
            "server_chan_key": str(state.get("server_chan_key") or "").strip(),
            "http_proxy": str(state.get("http_proxy") or "").strip(),
        }

    def get_radar_settings(self) -> dict[str, Any]:
        """返回更新雷达巡检配置。"""

        state = self.store.read()
        return {
            "radar_interval_minutes": int(state.get("radar_interval_minutes", DEFAULT_RADAR_INTERVAL_MINUTES)),
            "arknights_channel": str(state.get("arknights_channel") or DEFAULT_ARKNIGHTS_CHANNEL),
            "endfield_channel": str(state.get("endfield_channel") or DEFAULT_ENDFIELD_CHANNEL),
            "endfield_sub_channel": str(state.get("endfield_sub_channel") or DEFAULT_ENDFIELD_SUB_CHANNEL),
            "http_proxy": str(state.get("http_proxy") or "").strip(),
            "github_proxy_prefix": str(state.get("github_proxy_prefix") or "").strip(),
        }

    def get_task_success_counts(self) -> dict[str, int]:
        """返回当前已知各任务今日成功次数（用于大版本提醒基线对比）。"""

        counts: dict[str, int] = {}
        with self._runtime_lock:
            for item in self._tasks:
                name = str(item.get("name") or "").strip().lower()
                if not name:
                    continue
                try:
                    counts[name] = int(item.get("today_success_count") or 0)
                except (TypeError, ValueError):
                    counts[name] = 0
        return counts

    def _build_snapshot(self, state: dict[str, Any], current: datetime) -> dict[str, Any]:
        """基于已有状态字典构造带实时字段且脱敏的快照副本。"""

        snapshot = mask_config_state(state)
        snapshot["timezone"] = self.tz_name
        snapshot["server_time"] = current.isoformat(timespec="seconds")
        can_schedule = bool(snapshot.get("enabled")) and (
            bool(snapshot.get("mac")) or snapshot.get("schedule_mode") == "nas"
        )
        schedule_times = list(snapshot.get("schedule_times") or [])
        wol_times = list(snapshot.get("wol_times") or [])
        run_times = schedule_times or wol_times
        lead_minutes = int(snapshot.get("lead_minutes", DEFAULT_LEAD_MINUTES))
        snapshot["next_schedule_at"] = compute_next_wake_at(
            can_schedule,
            run_times,
            current,
        )
        snapshot["next_wake_at"] = (
            compute_next_wake_at(can_schedule, wol_times, current)
            if lead_minutes > 0
            else snapshot["next_schedule_at"]
        )
        snapshot["auth_required"] = bool(self.token)
        return snapshot

    def get_snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        """返回完整配置（已脱敏）、服务端时间和下一次唤醒时间。"""

        current = now or self.now()
        return self._build_snapshot(self.store.read(), current)

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """更新 WOL、中枢定时调度、Server 酱开关/Key 与更新雷达渠道/代理配置。"""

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
                state["port"] = parse_int(payload["port"], "UDP 端口", 1, 65535)
            if "shutdown_verify_seconds" in payload:
                state["shutdown_verify_seconds"] = parse_int(
                    payload["shutdown_verify_seconds"], "关机校验等待", 0, 86400
                )
            if "wake_verify_seconds" in payload:
                state["wake_verify_seconds"] = parse_int(
                    payload["wake_verify_seconds"], "唤醒校验超时", 10, 600
                )
            if "probe_interval_seconds" in payload and payload["probe_interval_seconds"] is not None:
                state["probe_interval_seconds"] = parse_probe_interval_seconds(payload["probe_interval_seconds"])
            if "schedule_mode" in payload and payload["schedule_mode"] is not None:
                state["schedule_mode"] = normalize_schedule_mode(payload["schedule_mode"])
            if "scheduled_completion_action" in payload and payload["scheduled_completion_action"] is not None:
                state["scheduled_completion_action"] = normalize_completion_action(
                    payload["scheduled_completion_action"]
                )
            if "server_chan_enabled" in payload and payload["server_chan_enabled"] is not None:
                state["server_chan_enabled"] = parse_bool(
                    payload["server_chan_enabled"], default=True, label="Server 酱开关"
                )
            if bool(payload.get("clear_server_chan_key", False)):
                state["server_chan_key"] = ""
            elif "server_chan_key" in payload and payload["server_chan_key"] is not None:
                submitted_key = str(payload["server_chan_key"]).strip()
                if submitted_key != MASKED_SECRET:
                    state["server_chan_key"] = submitted_key
            if "radar_interval_minutes" in payload and payload["radar_interval_minutes"] is not None:
                state["radar_interval_minutes"] = parse_int(
                    payload["radar_interval_minutes"], "更新雷达巡检间隔", 1, 1440
                )
            if "arknights_channel" in payload and payload["arknights_channel"] is not None:
                state["arknights_channel"] = normalize_arknights_channel(payload["arknights_channel"])
            if "endfield_channel" in payload and payload["endfield_channel"] is not None:
                val = str(payload["endfield_channel"]).strip()
                if not val:
                    raise ValueError("终末地 channel 不能为空")
                state["endfield_channel"] = val
            if "endfield_sub_channel" in payload and payload["endfield_sub_channel"] is not None:
                val = str(payload["endfield_sub_channel"]).strip()
                if not val:
                    raise ValueError("终末地 sub_channel 不能为空")
                state["endfield_sub_channel"] = val
            if "http_proxy" in payload and payload["http_proxy"] is not None:
                state["http_proxy"] = normalize_proxy_url(payload["http_proxy"], label="HTTP 代理")
            if "github_proxy_prefix" in payload and payload["github_proxy_prefix"] is not None:
                state["github_proxy_prefix"] = normalize_github_proxy_prefix(payload["github_proxy_prefix"])

            lead_changed = False
            if "lead_minutes" in payload:
                new_lead = parse_int(payload["lead_minutes"], "提前时间", 0, 1440)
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

        updated_state = self.store.update(mutate)
        source_name = str(updated_state.get("source") or "")
        schedule_keys = {
            "enabled",
            "schedule_times",
            "lead_minutes",
            "schedule_mode",
            "scheduled_completion_action",
        }
        if source_name not in {"autogame-desktop", "autogame-agent"} and schedule_keys.intersection(payload):
            self._queue_hub_schedule_patch_to_pc(updated_state)
        logger.info("中枢配置已更新")
        return self.get_snapshot()

    def _queue_hub_schedule_patch_to_pc(self, state: dict[str, Any]) -> None:
        """将 PWA 修改后的定时计划同步写入影子补丁，在线立即下发、离线暂存待上线应用。"""

        enabled = bool(state.get("enabled", False))
        hub_patch: dict[str, Any] = {
            "schedule_mode": str(state.get("schedule_mode") or DEFAULT_SCHEDULE_MODE),
            "lead_minutes": int(state.get("lead_minutes", DEFAULT_LEAD_MINUTES)),
            "scheduled_times": list(state.get("schedule_times") or []) if enabled else [],
            "scheduled_completion_action": str(state.get("scheduled_completion_action") or DEFAULT_COMPLETION_ACTION),
        }
        current = self.now()
        now_iso = current.isoformat(timespec="seconds")
        try:
            entry = self.shadow_store.set_autogame_desired({"patch": {"hub": hub_patch}}, now_iso=now_iso)
            if self.is_agent_connected(current):
                self.shadow_store.enqueue_command(
                    action="apply_config",
                    now=current,
                    request_id=entry["request_id"],
                    payload={"scope": "autogame", "autogame": entry},
                    ttl_seconds=600,
                    source="hub_schedule_sync",
                )
            self._wake_pollers()
        except Exception as exc:
            logger.warning("将中枢计划同步至 PC 影子队列失败：%s", exc)

    @staticmethod
    def _extract_hub_schedule_tuple(reported_ag: dict[str, Any] | None) -> tuple[str, int, tuple[str, ...], str] | None:
        if not isinstance(reported_ag, dict):
            return None
        data = reported_ag.get("data") if isinstance(reported_ag.get("data"), dict) else reported_ag
        hub = data.get("hub") if isinstance(data, dict) else None
        if not isinstance(hub, dict):
            return None
        mode = str(hub.get("schedule_mode") or DEFAULT_SCHEDULE_MODE).strip().lower()
        try:
            lead = int(hub.get("lead_minutes", DEFAULT_LEAD_MINUTES))
        except (TypeError, ValueError):
            lead = DEFAULT_LEAD_MINUTES
        raw_times = hub.get("scheduled_times")
        times = tuple(sorted({str(t).strip() for t in (raw_times or ()) if str(t).strip()}))
        action = str(hub.get("scheduled_completion_action") or DEFAULT_COMPLETION_ACTION).strip().lower()
        return (mode, lead, times, action)

    def _maybe_sync_wol_schedule_from_reported_hub(
        self,
        prev_reported_ag: dict[str, Any] | None,
        new_reported_ag: dict[str, Any] | None,
    ) -> None:
        """当 PC 上报的 hub 计划确实发生变更（或中枢尚未初始化）且无待下发补丁时，反向同步到 wol-config.json。"""

        if self.shadow_store.get_shadow_status().get("autogame_pending"):
            return
        new_tuple = self._extract_hub_schedule_tuple(new_reported_ag)
        if new_tuple is None:
            return
        prev_tuple = self._extract_hub_schedule_tuple(prev_reported_ag)
        current_state = self.store.read()
        is_init_seed = current_state.get("source") == "init" and bool(new_tuple[2])
        if not is_init_seed and (prev_tuple is None or prev_tuple == new_tuple):
            return

        mode, lead, times_tuple, action = new_tuple
        try:
            norm_mode = normalize_schedule_mode(mode)
            norm_action = normalize_completion_action(action)
            norm_times = normalize_times(list(times_tuple))
            norm_lead = parse_int(lead, "提前时间", 0, 1440)
        except ValueError:
            return

        now_iso = self.now().isoformat(timespec="seconds")

        def apply_hub_schedule(draft: dict[str, Any]) -> dict[str, Any]:
            draft["schedule_mode"] = norm_mode
            draft["lead_minutes"] = norm_lead
            draft["scheduled_completion_action"] = norm_action
            draft["schedule_times"] = norm_times
            draft["wol_times"] = compute_wol_times(norm_times, norm_lead)
            draft["enabled"] = bool(norm_times)
            draft["source"] = "autogame-agent"
            draft["updated_at"] = now_iso
            draft["last_sync_at"] = now_iso
            draft["timezone"] = self.tz_name
            return draft

        self.store.update(apply_hub_schedule)
        logger.info("已根据 PC 上报变更同步中枢计划：mode=%s times=%s lead=%smin", norm_mode, norm_times, norm_lead)

    def sync_schedule(self, payload: dict[str, Any]) -> dict[str, Any]:
        """接收 PC 同步的计划时间、调度模式、默认完成动作、物理网卡与可选 Server 酱 Key。"""

        if not isinstance(payload, dict):
            raise ValueError("同步请求体必须是 JSON 对象")
        now_iso = self.now().isoformat(timespec="seconds")

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            lead_minutes = (
                parse_int(payload["lead_minutes"], "提前时间", 0, 1440)
                if "lead_minutes" in payload and payload["lead_minutes"] is not None
                else int(state.get("lead_minutes", DEFAULT_LEAD_MINUTES))
            )
            enabled = bool(payload.get("enabled", True))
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
                state["port"] = parse_int(payload["port"], "UDP 端口", 1, 65535)
            if "schedule_mode" in payload and payload["schedule_mode"] is not None:
                state["schedule_mode"] = normalize_schedule_mode(payload["schedule_mode"])
            if "scheduled_completion_action" in payload and payload["scheduled_completion_action"] is not None:
                state["scheduled_completion_action"] = normalize_completion_action(
                    payload["scheduled_completion_action"]
                )
            if "server_chan_enabled" in payload and payload["server_chan_enabled"] is not None:
                state["server_chan_enabled"] = parse_bool(
                    payload["server_chan_enabled"], default=True, label="Server 酱开关"
                )
            if bool(payload.get("clear_server_chan_key", False)):
                state["server_chan_key"] = ""
            elif "server_chan_key" in payload and payload["server_chan_key"] is not None:
                submitted_key = str(payload["server_chan_key"]).strip()
                if submitted_key and submitted_key != MASKED_SECRET:
                    state["server_chan_key"] = submitted_key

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
            "收到计划同步：mode=%s, enabled=%s, schedule_times=%s, lead=%smin -> wol_times=%s",
            snapshot["schedule_mode"],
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
        port = parse_int(data.get("port", state.get("port", DEFAULT_PORT)), "UDP 端口", 1, 65535)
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

            def record_waking(draft: dict[str, Any]) -> dict[str, Any]:
                self._insert_history_item(draft, entry)
                self._apply_device_state_fields(
                    draft,
                    "waking",
                    "已发送魔术包，等待设备上线…",
                    now_iso=sent_at,
                    warning=False,
                    pending_power_action="",
                    expected_power_at=None,
                    expected_verify_at=None,
                )
                return draft

            self.store.update(record_waking)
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

    # ------------------------------------------------------------------
    # 控制面与 Agent 协同
    # ------------------------------------------------------------------

    def is_agent_connected(self, now: datetime | None = None) -> bool:
        """判断 PC 后台 Agent 当前是否处于存活在线状态。"""

        current = now or self.now()
        with self._runtime_lock:
            if not self._agent_connected or self._agent_last_seen is None:
                return False
            delta = (current - self._agent_last_seen).total_seconds()
            return delta <= self._agent_timeout_seconds

    def _wake_pollers(self) -> None:
        with self._poll_cond:
            self._poll_cond.notify_all()

    def _extract_autogame_defaults(self) -> dict[str, Any]:
        """从 Reported + Desired 合并计算移动端首页默认完成动作与任务顺序。"""

        snap = self.shadow_store.get_shadow_snapshot()
        ag = snap.get("autogame") if isinstance(snap.get("autogame"), dict) else {}
        rep = ag.get("reported") if isinstance(ag.get("reported"), dict) else {}
        rep_data = rep.get("data") if isinstance(rep.get("data"), dict) else {}
        des = ag.get("desired") if isinstance(ag.get("desired"), dict) else {}
        des_patch = des.get("patch") if isinstance(des.get("patch"), dict) else {}

        system = dict(rep_data.get("system") or {}) if isinstance(rep_data.get("system"), dict) else {}
        if isinstance(des_patch.get("system"), dict):
            system.update(des_patch["system"])

        task_order = list(rep_data.get("task_order") or []) if isinstance(rep_data.get("task_order"), list) else []
        if isinstance(des_patch.get("task_order"), list) and des_patch["task_order"]:
            task_order = list(des_patch["task_order"])

        tasks_map: dict[str, Any] = {}
        if isinstance(rep_data.get("tasks"), dict):
            tasks_map = copy.deepcopy(rep_data["tasks"])
        if isinstance(des_patch.get("tasks"), dict):
            for name, patch_val in des_patch["tasks"].items():
                if isinstance(patch_val, dict):
                    tasks_map[name] = {**(tasks_map.get(name) or {}), **patch_val}

        raw_delay = system.get("completion_action_delay_seconds")
        delay_seconds: int | None = None
        if raw_delay is not None and not isinstance(raw_delay, bool):
            try:
                parsed_delay = int(raw_delay)
                if 0 <= parsed_delay <= 86400:
                    delay_seconds = parsed_delay
            except (TypeError, ValueError):
                delay_seconds = None

        return {
            "completion_action": str(system.get("completion_action") or DEFAULT_COMPLETION_ACTION),
            "completion_action_delay_seconds": delay_seconds,
            "stop_processes_after_completion": bool(system.get("stop_processes_after_completion", True)),
            "server_chan_enabled": bool(system.get("server_chan_enabled", True)),
            "task_order": task_order,
            "tasks": tasks_map,
        }

    def _sync_shutdown_verify_from_delay(self, delay_seconds: int) -> None:
        """将 PC 配置的完成后等待秒数同步写入 wol-config.json（稳态零写盘）。"""

        validated = parse_int(delay_seconds, "关机校验等待", 0, 86400)
        if self.store.read().get("shutdown_verify_seconds", DEFAULT_SHUTDOWN_VERIFY_SECONDS) == validated:
            return
        now_iso = self.now().isoformat(timespec="seconds")

        def mutate(draft: dict[str, Any]) -> dict[str, Any]:
            draft["shutdown_verify_seconds"] = validated
            draft["updated_at"] = now_iso
            return draft

        self.store.update(mutate)

    def _maybe_sync_shutdown_verify_from_reported_autogame(
        self,
        reported_ag: dict[str, Any] | None,
    ) -> None:
        """在无待下发延迟补丁时，跟随 PC 上报的 completion_action_delay_seconds 同步关机校验等待时间。"""

        if not isinstance(reported_ag, dict):
            return
        ag_des = self.shadow_store.get_shadow_snapshot().get("autogame", {}).get("desired")
        if isinstance(ag_des, dict):
            des_patch = ag_des.get("patch") if isinstance(ag_des.get("patch"), dict) else {}
            des_sys = des_patch.get("system") if isinstance(des_patch.get("system"), dict) else {}
            if "completion_action_delay_seconds" in des_sys:
                return
        data = reported_ag.get("data") if isinstance(reported_ag.get("data"), dict) else reported_ag
        system = data.get("system") if isinstance(data, dict) else None
        if not isinstance(system, dict) or "completion_action_delay_seconds" not in system:
            return
        raw_delay = system.get("completion_action_delay_seconds")
        if raw_delay is None or isinstance(raw_delay, bool):
            return
        try:
            delay_val = parse_int(raw_delay, "关机校验等待", 0, 86400)
        except ValueError:
            return
        self._sync_shutdown_verify_from_delay(delay_val)

    def _resolve_effective_shutdown_verify_seconds(self, state: dict[str, Any]) -> int:
        """优先读取合并后的 completion_action_delay_seconds，回退 wol-config.json。"""

        defaults = self._extract_autogame_defaults()
        delay_val = defaults.get("completion_action_delay_seconds")
        if isinstance(delay_val, int) and 0 <= delay_val <= 86400:
            return delay_val
        return int(state.get("shutdown_verify_seconds", DEFAULT_SHUTDOWN_VERIFY_SECONDS))

    def get_dashboard(self, now: datetime | None = None) -> dict[str, Any]:
        """返回手机端聚合仪表盘快照（GET /api/dashboard）。"""

        current = now or self.now()
        wol_snap = self.get_snapshot(current)
        agent_online = self.is_agent_connected(current)

        with self._runtime_lock:
            agent_id = self._agent_id
            hostname = self._agent_hostname
            agent_version = self._agent_version
            agent_last_seen = self._agent_last_seen.isoformat(timespec="seconds") if self._agent_last_seen else None
            last_probe_dt = self._last_probe_at
            last_probe_at = last_probe_dt.isoformat(timespec="seconds") if last_probe_dt else None
            batch_running = bool(agent_online and self._batch_running)
            batch_started_at = self._batch_started_at if batch_running else None
            raw_countdown = copy.deepcopy(self._power_countdown) if agent_online else None
            tasks = copy.deepcopy(self._tasks)

        # 刷新或推导关机倒计时
        power_countdown: dict[str, Any] | None = None
        if isinstance(raw_countdown, dict) and raw_countdown:
            power_countdown = raw_countdown
            exec_at = power_countdown.get("execute_at")
            if exec_at:
                try:
                    dt = datetime.fromisoformat(str(exec_at))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=self._tz)
                    power_countdown["remaining_seconds"] = max(0, int(round((dt - current).total_seconds())))
                except ValueError:
                    pass
        elif wol_snap.get("device_state") == "shutting_down" and wol_snap.get("expected_power_at"):
            try:
                dt = datetime.fromisoformat(str(wol_snap["expected_power_at"]))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=self._tz)
                remaining = max(0, int(round((dt - current).total_seconds())))
            except ValueError:
                remaining = 0
            power_countdown = {
                "action": str(wol_snap.get("pending_power_action") or "shutdown"),
                "remaining_seconds": remaining,
                "execute_at": wol_snap.get("expected_power_at"),
            }

        persisted_state = str(wol_snap.get("device_state") or "offline")
        persisted_detail = str(wol_snap.get("device_state_detail") or "")

        if persisted_state == "shutting_down" or power_countdown is not None:
            effective_state = "shutting_down"
            effective_detail = persisted_detail or "正在执行电源倒计时"
        elif batch_running:
            effective_state = "running"
            effective_detail = "PC 自动化任务运行中"
        elif agent_online:
            effective_state = "agent_ready"
            effective_detail = f"Agent 已连接（{hostname or agent_id or 'PC'}）"
        elif persisted_state == "waking":
            effective_state = "waking"
            effective_detail = persisted_detail or "已发送魔术包，等待设备上线…"
        elif persisted_state == "online":
            effective_state = "online"
            effective_detail = persisted_detail or "PC 在线（未连接 Agent）"
        else:
            effective_state = "offline"
            effective_detail = persisted_detail or "设备离线"

        probe_interval = int(wol_snap.get("probe_interval_seconds", DEFAULT_PROBE_INTERVAL_SECONDS))
        if (
            self._auto_probe
            and probe_interval > 0
            and not agent_online
            and persisted_state not in {"waking", "shutting_down"}
        ):
            stale = (
                last_probe_dt is None
                or (current - last_probe_dt).total_seconds() >= probe_interval
            )
            if stale:
                self.trigger_background_probe_async()

        return {
            "wol": wol_snap,
            "device": {
                "state": effective_state,
                "detail": effective_detail,
                "updated_at": wol_snap.get("device_state_updated_at"),
                "wake_warning": bool(wol_snap.get("wake_warning", False)),
                "agent_connected": agent_online,
                "agent_id": agent_id,
                "hostname": hostname,
                "agent_version": agent_version,
                "agent_last_seen": agent_last_seen,
                "last_probe_at": last_probe_at,
                "probe_interval_seconds": probe_interval,
            },
            "batch": {
                "running": batch_running,
                "started_at": batch_started_at,
                "power_countdown": power_countdown,
            },
            "tasks": tasks,
            "autogame_defaults": self._extract_autogame_defaults(),
            "pending_commands": self.shadow_store.list_pending_commands(current),
            "shadow_status": self.shadow_store.get_shadow_status(),
            "update_radar": self.radar.get_summary(),
            "server_now": current.isoformat(timespec="seconds"),
        }

    def wake_and_run(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """写入待执行 run_all/run_task 指令；若 Agent 未在线则立即发送 WOL。"""

        data = payload if isinstance(payload, dict) else {}
        raw_task = data.get("task_name")
        task_name = str(raw_task).strip() if raw_task is not None and str(raw_task).strip() else None
        raw_action = data.get("completion_action")
        completion_action = (
            normalize_completion_action(raw_action)
            if raw_action is not None and str(raw_action).strip()
            else None
        )
        stop_processes = bool(data["stop_processes"]) if "stop_processes" in data and data["stop_processes"] is not None else None
        server_chan_enabled = (
            bool(data["server_chan_enabled"])
            if "server_chan_enabled" in data and data["server_chan_enabled"] is not None
            else None
        )
        ttl_seconds = parse_int(data.get("ttl_seconds", 600), "指令有效期", 10, 86400)

        current = self.now()
        agent_online = self.is_agent_connected(current)
        if not agent_online:
            state = self.store.read()
            if not str(data.get("mac") or state.get("mac") or "").strip():
                raise ValueError("尚未配置目标 MAC 地址，请先在配置中填写 MAC 地址")

        action = "run_task" if task_name else "run_all"
        extra_payload: dict[str, Any] = {}
        if action == "run_task":
            completion_action = None
            stop_processes = None
        elif server_chan_enabled is not None:
            extra_payload["server_chan_enabled"] = server_chan_enabled
        command = self.shadow_store.enqueue_command(
            action=action,
            now=current,
            task_name=task_name,
            completion_action=completion_action,
            completion_action_once=True if completion_action else None,
            stop_processes=stop_processes,
            payload=extra_payload,
            ttl_seconds=ttl_seconds,
            source="wake_and_run",
        )
        self._wake_pollers()

        wake_result = None
        if not agent_online:
            wake_result = self.trigger_wake(data, trigger="wake_and_run")

        return {
            "command": command,
            "woke": not agent_online,
            "agent_connected": agent_online,
            "wake_result": wake_result,
        }

    def enqueue_control(self, payload: dict[str, Any]) -> dict[str, Any]:
        """向 PC Agent 派发即时控制指令并立即唤醒长轮询。"""

        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        action = str(payload.get("action") or "").strip()
        if action not in VALID_PUBLIC_CONTROL_ACTIONS:
            raise ValueError(f"不支持的控制动作：{action!r}")

        raw_task = payload.get("task_name")
        task_name = str(raw_task).strip() if raw_task is not None and str(raw_task).strip() else None
        if action in {"run_task", "stop_task"} and not task_name:
            raise ValueError(f"{action} 必须提供 task_name")

        raw_comp = payload.get("completion_action")
        completion_action = (
            normalize_completion_action(raw_comp)
            if raw_comp is not None and str(raw_comp).strip()
            else None
        )
        completion_action_once = (
            bool(payload["completion_action_once"])
            if "completion_action_once" in payload and payload["completion_action_once"] is not None
            else (True if completion_action else None)
        )
        stop_processes = (
            bool(payload["stop_processes"])
            if "stop_processes" in payload and payload["stop_processes"] is not None
            else None
        )
        server_chan_enabled = (
            bool(payload["server_chan_enabled"])
            if "server_chan_enabled" in payload and payload["server_chan_enabled"] is not None
            else None
        )
        default_ttl = 60 if action == "capture_screenshot" else 300
        ttl_seconds = parse_int(payload.get("ttl_seconds", default_ttl), "指令有效期", 5, 86400)

        extra_payload = dict(payload["payload"]) if isinstance(payload.get("payload"), dict) else {}
        if action == "run_task":
            completion_action = None
            completion_action_once = None
            stop_processes = None
            extra_payload.pop("server_chan_enabled", None)
        elif server_chan_enabled is not None:
            extra_payload["server_chan_enabled"] = server_chan_enabled
        current = self.now()
        command = self.shadow_store.enqueue_command(
            action=action,
            now=current,
            task_name=task_name,
            completion_action=completion_action,
            completion_action_once=completion_action_once,
            stop_processes=stop_processes,
            payload=extra_payload,
            ttl_seconds=ttl_seconds,
            source="control",
        )
        self._wake_pollers()
        return {
            "command": command,
            "agent_connected": self.is_agent_connected(current),
        }

    def get_logs(
        self,
        *,
        task: str = "all",
        level: str = "ALL",
        limit: int = 200,
    ) -> dict[str, Any]:
        """按来源与日志级别过滤返回内存日志缓冲及最近一次战报。"""

        safe_limit = max(1, min(1000, int(limit)))
        clean_task = str(task or "all").strip().lower()
        clean_level = str(level or "ALL").strip().upper()
        if clean_level not in _LEVEL_RANK:
            clean_level = "ALL"

        with self._runtime_lock:
            session_snapshot = list(self._session_logs)
            task_snapshots = {k: list(v) for k, v in self._task_logs.items()}
            last_report = copy.deepcopy(self._last_report)

        filtered_session = _filter_logs(
            session_snapshot,
            min_level=clean_level,
            limit=safe_limit,
            task_filter=clean_task,
        )
        filtered_tasks: dict[str, list[str]] = {}
        if clean_task == "all":
            for name, lines in task_snapshots.items():
                filtered_tasks[name] = _filter_logs(lines, min_level=clean_level, limit=safe_limit)
        else:
            lines = task_snapshots.get(clean_task, [])
            filtered_tasks[clean_task] = _filter_logs(lines, min_level=clean_level, limit=safe_limit)

        return {
            "session_logs": filtered_session,
            "task_logs": filtered_tasks,
            "last_report": last_report,
        }

    def get_screenshot(self) -> dict[str, Any]:
        """返回内存缓存的最新单张按需截图。"""

        with self._runtime_lock:
            return copy.deepcopy(self._screenshot)

    def get_shadow(self) -> dict[str, Any]:
        """返回配置影子快照（GET /api/shadow）。"""

        return self.shadow_store.get_shadow_snapshot()

    def update_shadow_autogame(self, payload: dict[str, Any]) -> dict[str, Any]:
        """提交游伴配置补丁：在线立即下发 apply_config，离线暂存。"""

        current = self.now()
        now_iso = current.isoformat(timespec="seconds")
        entry = self.shadow_store.set_autogame_desired(payload, now_iso=now_iso)
        raw_patch = entry.get("patch") if isinstance(entry.get("patch"), dict) else {}
        sys_patch = raw_patch.get("system") if isinstance(raw_patch.get("system"), dict) else {}
        if "completion_action_delay_seconds" in sys_patch:
            raw_delay = sys_patch.get("completion_action_delay_seconds")
            if raw_delay is not None and not isinstance(raw_delay, bool):
                try:
                    self._sync_shutdown_verify_from_delay(
                        parse_int(raw_delay, "关机校验等待", 0, 86400)
                    )
                except ValueError:
                    pass
        online = self.is_agent_connected(current)
        if online:
            self.shadow_store.enqueue_command(
                action="apply_config",
                now=current,
                request_id=entry["request_id"],
                payload={"scope": "autogame", "autogame": entry},
                ttl_seconds=600,
                source="shadow",
            )
        self._wake_pollers()
        return {
            "desired": entry,
            "request_id": entry["request_id"],
            "dispatched_immediately": online,
            "summary": self.shadow_store.get_shadow_status(),
        }

    def update_shadow_script(self, payload: dict[str, Any]) -> dict[str, Any]:
        """提交 MAA/MaaEnd 脚本配置补丁：在线立即下发 apply_config，离线暂存。"""

        current = self.now()
        now_iso = current.isoformat(timespec="seconds")
        entry = self.shadow_store.set_script_desired(payload, now_iso=now_iso)
        online = self.is_agent_connected(current)
        if online:
            script = entry["script"]
            self.shadow_store.enqueue_command(
                action="apply_config",
                now=current,
                request_id=entry["request_id"],
                payload={"scope": script, "script": script, script: entry},
                ttl_seconds=600,
                source="shadow",
            )
        self._wake_pollers()
        return {
            "desired": entry,
            "request_id": entry["request_id"],
            "dispatched_immediately": online,
            "summary": self.shadow_store.get_shadow_status(),
        }

    def clear_shadow_pending(self, scope: str = "all") -> dict[str, Any]:
        """丢弃指定范围内尚未同步的配置暂存修改。"""

        result = self.shadow_store.clear_pending(scope)
        self._wake_pollers()
        return result

    def get_updates(self, *, tail: int = 100) -> dict[str, Any]:
        """返回更新雷达完整数据与 notify.log 尾部记录。"""

        return self.radar.get_full_snapshot(log_tail_lines=tail)

    def check_updates_now(self) -> dict[str, Any]:
        """立即执行一次更新雷达巡检。"""

        return self.radar.check_now()

    def ack_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        """确认并清除指定目标的未处理大版本提醒标记。"""

        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        target = str(payload.get("target") or "").strip()
        if not target:
            raise ValueError("必须提供 target")
        return self.radar.ack_major_update(target)

    # ------------------------------------------------------------------
    # PC Agent 出站接口
    # ------------------------------------------------------------------

    def handle_agent_heartbeat(self, payload: dict[str, Any]) -> dict[str, Any]:
        """处理 PC Agent 心跳上报（状态、日志增量、配置快照、工具版本与网卡信息）。"""

        if not isinstance(payload, dict):
            raise ValueError("心跳请求体必须是 JSON 对象")
        current = self.now()
        now_iso = current.isoformat(timespec="seconds")

        agent_id = str(payload.get("agent_id") or "").strip() or "pc-agent"
        hostname = str(payload.get("hostname") or "").strip()
        version = str(payload.get("version") or "").strip()
        started_at = payload.get("started_at")
        batch_running = bool(payload.get("batch_running", False))
        power_countdown = payload.get("power_countdown")
        if power_countdown is not None and not isinstance(power_countdown, dict):
            power_countdown = None

        with self._runtime_lock:
            was_disconnected = (not self._agent_connected) or (
                self._agent_last_seen is not None
                and (current - self._agent_last_seen).total_seconds() > self._agent_timeout_seconds
            )
            agent_changed = bool(self._agent_id and self._agent_id != agent_id)
            self._agent_connected = True
            self._agent_id = agent_id
            if hostname:
                self._agent_hostname = hostname
            if version:
                self._agent_version = version
            if started_at is not None:
                self._agent_started_at = str(started_at)
            self._agent_last_seen = current
            if batch_running and not self._batch_running:
                self._batch_started_at = str(payload.get("batch_started_at") or now_iso)
            elif not batch_running:
                self._batch_started_at = None
            self._batch_running = batch_running
            self._power_countdown = copy.deepcopy(power_countdown)

            raw_tasks = payload.get("tasks")
            if isinstance(raw_tasks, list):
                self._tasks = [copy.deepcopy(item) for item in raw_tasks if isinstance(item, dict)]

            raw_logs = payload.get("logs_delta")
            if isinstance(raw_logs, list):
                for entry in raw_logs:
                    line = _normalize_log_entry(entry)
                    if line:
                        self._session_logs.append(line)

            raw_task_logs = payload.get("task_logs_delta")
            if isinstance(raw_task_logs, dict):
                for task_name, entries in raw_task_logs.items():
                    if not isinstance(entries, list):
                        continue
                    key = str(task_name or "").strip().lower()
                    if not key:
                        continue
                    buf = self._task_logs.setdefault(key, deque(maxlen=MAX_TASK_LOGS))
                    for entry in entries:
                        line = _normalize_log_entry(entry)
                        if line:
                            buf.append(line)

            if "last_report" in payload and payload["last_report"] is not None:
                raw_report = payload["last_report"]
                if isinstance(raw_report, dict):
                    self._last_report = copy.deepcopy(raw_report)
                elif isinstance(raw_report, str) and raw_report.strip():
                    self._last_report = {
                        "generated_at": now_iso,
                        "sections": [raw_report],
                        "text": raw_report,
                    }

        if was_disconnected or agent_changed:
            self.shadow_store.reset_agent_dispatch(agent_id)

        # 自动同步 PC 物理网卡信息，并在唤醒态/残留关机态自动确认恢复在线
        network_payload = self._extract_network_payload(payload)
        state = self.store.read()
        current_device_state = state.get("device_state")
        recover_from_shutdown = (
            current_device_state == "shutting_down"
            and power_countdown is None
            and (was_disconnected or batch_running)
        )
        needs_state_update = (
            bool(network_payload)
            or current_device_state in {"offline", "waking"}
            or recover_from_shutdown
        )
        if needs_state_update:
            was_waking = current_device_state == "waking"
            if was_waking or recover_from_shutdown:
                self._cancel_active_monitor()

            def apply_hb_state(draft: dict[str, Any]) -> dict[str, Any]:
                if network_payload:
                    self._apply_network_fields(draft, network_payload)
                    draft["updated_at"] = now_iso
                draft_state = draft.get("device_state")
                if draft_state in {"offline", "waking"} or (
                    draft_state == "shutting_down" and recover_from_shutdown
                ):
                    detail = f"PC Agent 已上线（{hostname or agent_id}）"
                    self._apply_device_state_fields(
                        draft,
                        "online",
                        detail,
                        now_iso=now_iso,
                        warning=False,
                        pending_power_action="",
                        expected_power_at=None,
                        expected_verify_at=None,
                    )
                    if was_waking:
                        self._insert_history_item(
                            draft,
                            self._build_event_history_entry(
                                draft,
                                sent_at=now_iso,
                                trigger="wake_confirmed",
                                ok=True,
                                detail=detail,
                            ),
                        )
                return draft

            self.store.update(apply_hb_state)

        # 同步配置影子 Reported、工具版本与本地游戏/资源版本
        prev_ag_reported = self.shadow_store.get_shadow_snapshot()["autogame"]["reported"]
        ag_cfg = payload.get("autogame_config") if isinstance(payload.get("autogame_config"), dict) else None
        script_cfgs = payload.get("script_configs") if isinstance(payload.get("script_configs"), dict) else None
        tool_versions = payload.get("tool_versions") if isinstance(payload.get("tool_versions"), dict) else None
        local_versions = payload.get("local_versions") if isinstance(payload.get("local_versions"), dict) else None
        self.shadow_store.update_reported(
            autogame_config=ag_cfg,
            script_configs=script_cfgs,
            tool_versions=tool_versions,
            local_versions=local_versions,
            now_iso=now_iso,
        )
        self.radar.sync_local_versions(
            self.shadow_store.get_local_versions(),
            tool_versions=self.shadow_store.get_tool_versions(),
        )
        if ag_cfg is not None:
            self._maybe_sync_wol_schedule_from_reported_hub(prev_ag_reported, ag_cfg)
            self._maybe_sync_shutdown_verify_from_reported_autogame(ag_cfg)

        # 检查任务新成功记录并自动清除大版本更新提醒
        if isinstance(payload.get("tasks"), list):
            self.radar.clear_major_update_on_task_success(payload["tasks"], now=current)

        return {
            "agent_connected": True,
            "server_now": now_iso,
            "shadow_status": self.shadow_store.get_shadow_status(),
            "pending_commands_count": len(self.shadow_store.list_pending_commands(current)),
        }

    def handle_shadow_report(self, payload: dict[str, Any]) -> dict[str, Any]:
        """接收桌面端（非 Agent 常驻模式）上报的配置快照与本地版本，不改变 Agent 在线态。"""

        if not isinstance(payload, dict):
            raise ValueError("上报请求体必须是 JSON 对象")
        current = self.now()
        now_iso = current.isoformat(timespec="seconds")

        prev_ag_reported = self.shadow_store.get_shadow_snapshot()["autogame"]["reported"]
        ag_cfg = payload.get("autogame_config") if isinstance(payload.get("autogame_config"), dict) else None
        script_cfgs = payload.get("script_configs") if isinstance(payload.get("script_configs"), dict) else None
        tool_versions = payload.get("tool_versions") if isinstance(payload.get("tool_versions"), dict) else None
        local_versions = payload.get("local_versions") if isinstance(payload.get("local_versions"), dict) else None

        changed = self.shadow_store.update_reported(
            autogame_config=ag_cfg,
            script_configs=script_cfgs,
            tool_versions=tool_versions,
            local_versions=local_versions,
            now_iso=now_iso,
        )
        self.radar.sync_local_versions(
            self.shadow_store.get_local_versions(),
            tool_versions=self.shadow_store.get_tool_versions(),
        )
        network_payload = self._extract_network_payload(payload)
        if network_payload:
            def apply_net(draft: dict[str, Any]) -> dict[str, Any]:
                self._apply_network_fields(draft, network_payload)
                draft["updated_at"] = now_iso
                return draft

            self.store.update(apply_net)
        if ag_cfg is not None:
            self._maybe_sync_wol_schedule_from_reported_hub(prev_ag_reported, ag_cfg)
            self._maybe_sync_shutdown_verify_from_reported_autogame(ag_cfg)

        return {
            "updated": changed,
            "server_now": now_iso,
            "shadow_status": self.shadow_store.get_shadow_status(),
        }

    def poll_agent(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """PC Agent 长轮询：基于 threading.Condition 挂起，有新指令或待同步补丁立即唤醒返回。"""

        data = payload if isinstance(payload, dict) else {}
        agent_id = str(data.get("agent_id") or "pc-agent").strip() or "pc-agent"
        raw_timeout = data.get("timeout_seconds", DEFAULT_POLL_TIMEOUT_SECONDS)
        if isinstance(raw_timeout, bool):
            raise ValueError("timeout_seconds 必须是数字")
        try:
            timeout_seconds = float(raw_timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout_seconds 必须是数字") from exc
        if not 0.05 <= timeout_seconds <= 30.0:
            raise ValueError("timeout_seconds 必须在 1 到 30 秒之间")

        raw_acks = data.get("ack_ids")
        ack_ids: list[str] = []
        if raw_acks is not None:
            if not isinstance(raw_acks, list):
                raise ValueError("ack_ids 必须是字符串数组")
            ack_ids = [str(item).strip() for item in raw_acks if str(item).strip()]

        current = self.now()
        now_iso = current.isoformat(timespec="seconds")

        with self._poll_cond:
            was_disconnected = (not self._agent_connected) or (
                self._agent_last_seen is not None
                and (current - self._agent_last_seen).total_seconds() > self._agent_timeout_seconds
            )
            agent_changed = bool(self._agent_id and self._agent_id != agent_id)
            self._agent_connected = True
            self._agent_id = agent_id
            self._agent_last_seen = current
            if was_disconnected or agent_changed:
                self.shadow_store.reset_agent_dispatch(agent_id)
            if ack_ids:
                self.shadow_store.ack_ids_batch(ack_ids, now_iso=now_iso)

            deadline = time.monotonic() + timeout_seconds
            while not self._stop_event.is_set():
                if self.shadow_store.has_undispatched_work(agent_id, self.now()):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._poll_cond.wait(timeout=remaining)

            finish_now = self.now()
            self._agent_last_seen = finish_now
            commands, pending_config = self.shadow_store.pop_poll_payload(agent_id, finish_now)

        return {
            "commands": commands,
            "pending_config": pending_config,
            "update_radar_summary": self.radar.get_summary(),
        }

    def handle_agent_ack(self, payload: dict[str, Any]) -> dict[str, Any]:
        """处理 PC Agent 的指令/配置应用回执。"""

        if not isinstance(payload, dict):
            raise ValueError("回执请求体必须是 JSON 对象")
        current = self.now()
        now_iso = current.isoformat(timespec="seconds")
        with self._runtime_lock:
            self._agent_last_seen = current
            self._agent_connected = True
        return self.shadow_store.ack_request(
            request_id=str(payload.get("request_id") or ""),
            status=str(payload.get("status") or ""),
            message=str(payload.get("message") or ""),
            applied_revision=payload.get("applied_revision"),
            script_applied=payload.get("script_applied"),
            now_iso=now_iso,
        )

    def handle_agent_screenshot(self, payload: dict[str, Any]) -> dict[str, Any]:
        """接收 PC Agent 上传的单张按需截图（仅内存缓存，不落盘）。"""

        if not isinstance(payload, dict):
            raise ValueError("截图请求体必须是 JSON 对象")
        current = self.now()
        now_iso = current.isoformat(timespec="seconds")
        request_id = str(payload.get("request_id") or "").strip()
        captured_at = str(payload.get("captured_at") or now_iso).strip()
        content_type = str(payload.get("content_type") or "image/jpeg").strip() or "image/jpeg"
        data_base64 = str(payload.get("data_base64") or "").strip()
        error = str(payload.get("error") or "").strip()
        try:
            width = max(0, int(payload.get("width") or 0))
            height = max(0, int(payload.get("height") or 0))
        except (TypeError, ValueError):
            width, height = 0, 0

        available = bool(data_base64)
        snapshot = {
            "available": available,
            "captured_at": captured_at,
            "content_type": content_type,
            "data_base64": data_base64,
            "width": width,
            "height": height,
            "request_id": request_id,
            "error": error,
        }
        with self._runtime_lock:
            self._screenshot = snapshot
            self._agent_last_seen = current
            self._agent_connected = True

        if request_id:
            self.shadow_store.ack_request(
                request_id=request_id,
                status="completed" if available else "failed",
                message="" if available else (error or "截图不可用"),
                now_iso=now_iso,
            )

        return {
            "available": available,
            "captured_at": captured_at,
            "content_type": content_type,
            "width": width,
            "height": height,
            "request_id": request_id,
            "error": error,
        }

    # ------------------------------------------------------------------
    # 原有 WOL 探测、监控与生命周期事件
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_network_payload(payload: dict[str, Any]) -> dict[str, Any]:
        extracted: dict[str, Any] = {}
        net = payload.get("detected_network")
        if isinstance(net, dict):
            if net.get("mac"):
                extracted["detected_mac"] = net["mac"]
            if net.get("ip"):
                extracted["detected_ip"] = net["ip"]
            if net.get("broadcast"):
                extracted["detected_broadcast"] = net["broadcast"]
        for key in ("mac", "ip", "broadcast", "detected_mac", "detected_ip", "detected_broadcast"):
            if payload.get(key) and key not in extracted:
                extracted[key] = payload[key]
        return extracted

    @staticmethod
    def _apply_network_fields(state: dict[str, Any], payload: dict[str, Any]) -> None:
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

    @staticmethod
    def _insert_history_item(state: dict[str, Any], entry: dict[str, Any]) -> None:
        history = list(state.get("history") or [])
        history.insert(0, entry)
        state["history"] = history[:MAX_HISTORY_ITEMS]

    @staticmethod
    def _build_event_history_entry(
        state: dict[str, Any],
        *,
        sent_at: str,
        trigger: str,
        ok: bool,
        detail: str,
        mac: str = "",
        ip: str = "",
    ) -> dict[str, Any]:
        resolved_ip = ip or str(state.get("ip") or "")
        return {
            "sent_at": sent_at,
            "trigger": trigger,
            "scheduled_time": None,
            "mac": mac or str(state.get("mac") or ""),
            "port": int(state.get("port", DEFAULT_PORT)),
            "targets": [resolved_ip] if resolved_ip else [],
            "failed": {},
            "ok": ok,
            "error": "" if ok else detail,
            "detail": detail,
        }

    @staticmethod
    def _apply_device_state_fields(
        state: dict[str, Any],
        device_state: str,
        detail: str,
        *,
        now_iso: str,
        warning: bool = False,
        pending_power_action: str | None = None,
        expected_power_at: str | None = None,
        expected_verify_at: str | None = None,
    ) -> None:
        state["device_state"] = device_state
        state["device_state_detail"] = detail
        state["device_state_updated_at"] = now_iso
        state["wake_warning"] = bool(warning)
        if pending_power_action is not None:
            state["pending_power_action"] = pending_power_action
        state["expected_power_at"] = expected_power_at
        state["expected_verify_at"] = expected_verify_at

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
        history_trigger: str | None = None,
        history_ok: bool = True,
        history_ip: str = "",
    ) -> bool:
        if expected_gen is not None:
            with self._monitor_lock:
                if self._monitor_gen != expected_gen:
                    return False
        now_iso = self.now().isoformat(timespec="seconds")

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            self._apply_device_state_fields(
                state,
                device_state,
                detail,
                now_iso=now_iso,
                warning=warning,
                pending_power_action=pending_power_action,
                expected_power_at=expected_power_at,
                expected_verify_at=expected_verify_at,
            )
            if history_trigger:
                entry = self._build_event_history_entry(
                    state,
                    sent_at=now_iso,
                    trigger=history_trigger,
                    ok=history_ok,
                    detail=detail,
                    ip=history_ip,
                )
                self._insert_history_item(state, entry)
            return state

        self.store.update(mutate)
        return True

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
                    if elapsed < 60:
                        elapsed_text = f"{elapsed} 秒"
                    else:
                        hours, rem = divmod(elapsed, 3600)
                        minutes, secs = divmod(rem, 60)
                        elapsed_text = (
                            f"{hours} 小时 {minutes} 分 {secs} 秒"
                            if hours > 0
                            else f"{minutes} 分 {secs} 秒"
                        )
                    detail = f"已确认唤醒上线（{method}，用时 {elapsed_text}）"
                    self._set_device_state(
                        "online",
                        detail,
                        warning=False,
                        pending_power_action="",
                        expected_gen=gen,
                        history_trigger="wake_confirmed",
                        history_ok=True,
                        history_ip=str(probe.get("ip") or ""),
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
                self._set_device_state(
                    "offline",
                    detail,
                    warning=True,
                    pending_power_action="",
                    expected_gen=gen,
                    history_trigger="wake_timeout",
                    history_ok=False,
                )
            else:
                detail = "已发送魔术包（未配置目标 IP，待 PC 上报确认）"
                self._set_device_state(
                    "offline",
                    detail,
                    warning=False,
                    pending_power_action="",
                    expected_gen=gen,
                )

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
                    self._set_device_state(
                        "offline",
                        detail,
                        warning=False,
                        pending_power_action="",
                        expected_gen=gen,
                        history_trigger="shutdown_verified",
                        history_ok=True,
                    )
                    return
                if not probe.get("online"):
                    detail = f"已确认{action_label}离线（{probe.get('ip')} 无响应）"
                    self._set_device_state(
                        "offline",
                        detail,
                        warning=False,
                        pending_power_action="",
                        expected_gen=gen,
                        history_trigger="shutdown_verified",
                        history_ok=True,
                        history_ip=str(probe.get("ip") or ""),
                    )
                    return
                if attempt + 1 < self._shutdown_confirm_attempts:
                    if cancel.wait(self._shutdown_confirm_interval):
                        return

            if not self._is_generation_current(gen, cancel):
                return
            method = str(last_probe.get("method") or "探测")
            detail = f"{action_label}校验：主机仍在线（{method}），可能已手动取消"
            self._set_device_state(
                "online",
                detail,
                warning=True,
                pending_power_action="",
                expected_gen=gen,
                history_trigger="shutdown_still_online",
                history_ok=False,
                history_ip=str(last_probe.get("ip") or ""),
            )

        threading.Thread(target=worker, name=f"wol-shutdown-monitor-{gen}", daemon=True).start()

    def probe_background_once(self) -> dict[str, Any]:
        """执行一次轻量后台定时探测：稳态零写盘，在线→离线需二次确认防抖。"""

        with self._runtime_lock:
            if self._probe_in_flight:
                return {"skipped": True, "reason": "in_flight"}
            self._probe_in_flight = True

        try:
            state = self.store.read()
            persisted_state = str(state.get("device_state") or "offline")
            if persisted_state in {"waking", "shutting_down"}:
                return {"skipped": True, "reason": persisted_state}

            now = self.now()
            agent_online = self.is_agent_connected(now)
            if agent_online:
                with self._runtime_lock:
                    self._last_probe_at = now
                    self._last_probe_method = "Agent"
                if persisted_state != "online":
                    self._set_device_state(
                        "online",
                        f"PC Agent 在线（{self._agent_hostname or self._agent_id or 'PC'}）",
                        warning=False,
                        pending_power_action="",
                    )
                return {"online": True, "method": "Agent", "checkable": True}

            # Agent 心跳已超时，清理残留内存连接态
            with self._runtime_lock:
                if self._agent_connected:
                    self._agent_connected = False
                    self._batch_running = False
                    self._batch_started_at = None
                    self._power_countdown = None

            target_ip = str(state.get("ip") or "")
            target_mac = str(state.get("mac") or "")
            probe = self._prober(target_ip, mac=target_mac)
            probed_now = self.now()
            with self._runtime_lock:
                self._last_probe_at = probed_now
                self._last_probe_method = str(probe.get("method") or "")

            latest = self.store.read()
            latest_state = str(latest.get("device_state") or "offline")
            if self.is_agent_connected(probed_now) or latest_state in {"waking", "shutting_down"}:
                return {"skipped": True, "reason": "state_changed"}

            if not probe.get("checkable"):
                if latest_state == "online":
                    self._set_device_state(
                        "offline",
                        "Agent 连接已断开（未配置 IP，无法探测）",
                        warning=False,
                        pending_power_action="",
                    )
                return dict(probe)

            if probe.get("online"):
                if latest_state != "online":
                    method = str(probe.get("method") or "探测")
                    self._set_device_state(
                        "online",
                        f"自动探测在线（{method} · {probe.get('ip')}）",
                        warning=False,
                        pending_power_action="",
                    )
                return dict(probe)

            if latest_state == "online":
                if self._probe_confirm_delay > 0 and self._stop_event.wait(self._probe_confirm_delay):
                    return {"skipped": True, "reason": "stopping"}
                confirm_state = self.store.read()
                confirm_probe = self._prober(str(confirm_state.get("ip") or ""), mac=str(confirm_state.get("mac") or ""))
                confirm_now = self.now()
                with self._runtime_lock:
                    self._last_probe_at = confirm_now
                    self._last_probe_method = str(confirm_probe.get("method") or "")
                latest_after = self.store.read()
                if (
                    self.is_agent_connected(confirm_now)
                    or latest_after.get("device_state") != "online"
                ):
                    return {"skipped": True, "reason": "state_changed"}
                if confirm_probe.get("online"):
                    return dict(confirm_probe)
                self._set_device_state(
                    "offline",
                    f"自动探测离线（{confirm_probe.get('ip') or probe.get('ip')} 无响应）",
                    warning=False,
                    pending_power_action="",
                )
                return dict(confirm_probe)
            return dict(probe)
        finally:
            with self._runtime_lock:
                self._probe_in_flight = False

    def trigger_background_probe_async(self) -> bool:
        """非阻塞触发一次后台探测；已有探测执行中时忽略。"""

        with self._runtime_lock:
            if self._probe_in_flight:
                return False

        def worker() -> None:
            try:
                self.probe_background_once()
            except Exception:
                logger.exception("异步后台探测异常")

        threading.Thread(target=worker, name="wol-async-probe", daemon=True).start()
        return True

    def probe_now(self) -> dict[str, Any]:
        """立即主动探测目标主机当前在线状态。"""

        state = self.store.read()
        probe = self._prober(str(state.get("ip") or ""), mac=str(state.get("mac") or ""))
        now = self.now()
        with self._runtime_lock:
            self._last_probe_at = now
            self._last_probe_method = str(probe.get("method") or "")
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
        elif not self.is_agent_connected(now) and state.get("device_state") not in {"waking", "shutting_down"}:
            self._set_device_state(
                "offline",
                f"实时探测离线（{probe.get('ip')} 无响应）",
                warning=False,
                pending_power_action="",
            )
        return {"probe": probe, "snapshot": self.get_snapshot()}

    def handle_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        """接收 PC 客户端/Agent 上报的生命周期事件。"""

        if not isinstance(payload, dict):
            raise ValueError("事件请求体必须是 JSON 对象")
        event = str(payload.get("event") or "").strip().lower()
        valid_events = {
            "session_started",
            "power_scheduled",
            "power_canceled",
            "session_completed",
            "agent_online",
            "agent_offline",
        }
        if event not in valid_events:
            raise ValueError(f"不支持的事件类型：{event!r}")

        current_now = self.now()
        now_iso = current_now.isoformat(timespec="seconds")
        custom_detail = str(payload.get("detail") or "").strip()
        net_payload = self._extract_network_payload(payload)

        if event == "power_scheduled":
            action = str(payload.get("action") or "shutdown").strip().lower()
            if action not in {"shutdown", "sleep", "hibernate"}:
                raise ValueError(f"无效的电源动作：{action!r}")
            has_explicit_delay = "delay_seconds" in payload and payload.get("delay_seconds") is not None
            delay_seconds = parse_int(payload.get("delay_seconds", 0), "电源动作延时", 0, 86400)
            verify_wait_holder = [0]
            action_label = POWER_ACTION_LABELS.get(action, action)

            def apply_power_scheduled(state: dict[str, Any]) -> dict[str, Any]:
                self._apply_network_fields(state, net_payload)
                state["updated_at"] = now_iso
                verify_wait = (
                    delay_seconds
                    if has_explicit_delay
                    else self._resolve_effective_shutdown_verify_seconds(state)
                )
                verify_wait_holder[0] = verify_wait
                expected_power_at = (current_now + timedelta(seconds=delay_seconds)).isoformat(
                    timespec="seconds"
                )
                expected_verify_at = (current_now + timedelta(seconds=verify_wait)).isoformat(
                    timespec="seconds"
                )
                detail = custom_detail or f"PC 任务完成，即将{action_label}（{verify_wait} 秒后验证离线）"
                self._apply_device_state_fields(
                    state,
                    "shutting_down",
                    detail,
                    now_iso=now_iso,
                    warning=False,
                    pending_power_action=action,
                    expected_power_at=expected_power_at,
                    expected_verify_at=expected_verify_at,
                )
                self._insert_history_item(
                    state,
                    self._build_event_history_entry(
                        state,
                        sent_at=now_iso,
                        trigger="power_scheduled",
                        ok=True,
                        detail=detail,
                    ),
                )
                return state

            updated_state = self.store.update(apply_power_scheduled)
            snapshot = self._build_snapshot(updated_state, current_now)
            self._start_shutdown_monitor(action, verify_wait_holder[0])
            logger.info(
                "收到 PC %s 指令：delay=%ss verify_wait=%ss",
                action_label,
                delay_seconds,
                verify_wait_holder[0],
            )
            return snapshot

        if event == "agent_offline":
            with self._runtime_lock:
                self._agent_connected = False
                self._batch_running = False
                self._batch_started_at = None
                self._power_countdown = None

            def apply_agent_offline(state: dict[str, Any]) -> dict[str, Any]:
                self._apply_network_fields(state, net_payload)
                state["updated_at"] = now_iso
                detail = custom_detail or "PC 后台 Agent 已离线"
                if state.get("device_state") != "shutting_down":
                    self._apply_device_state_fields(
                        state,
                        "offline",
                        detail,
                        now_iso=now_iso,
                        warning=False,
                        pending_power_action="",
                    )
                self._insert_history_item(
                    state,
                    self._build_event_history_entry(
                        state,
                        sent_at=now_iso,
                        trigger="agent_offline",
                        ok=True,
                        detail=detail,
                    ),
                )
                return state

            self.store.update(apply_agent_offline)
            logger.info("收到 PC Agent 离线事件")
            return self.get_snapshot()

        self._cancel_active_monitor()

        if event == "agent_online":
            agent_id = str(payload.get("agent_id") or "").strip() or "pc-agent"
            hostname = str(payload.get("hostname") or "").strip()
            version = str(payload.get("version") or "").strip()
            with self._runtime_lock:
                self._agent_connected = True
                self._agent_id = agent_id
                if hostname:
                    self._agent_hostname = hostname
                if version:
                    self._agent_version = version
                self._agent_last_seen = current_now
                self._agent_started_at = str(payload.get("started_at") or now_iso)
                self._power_countdown = None
            self.shadow_store.reset_agent_dispatch(agent_id)
            self._wake_pollers()

            def apply_agent_online(state: dict[str, Any]) -> dict[str, Any]:
                was_waking = state.get("device_state") == "waking"
                self._apply_network_fields(state, net_payload)
                state["updated_at"] = now_iso
                detail = custom_detail or (
                    f"PC Agent 已上线，确认唤醒成功（{hostname or agent_id}）"
                    if was_waking
                    else f"PC Agent 已上线（{hostname or agent_id}）"
                )
                self._apply_device_state_fields(
                    state,
                    "online",
                    detail,
                    now_iso=now_iso,
                    warning=False,
                    pending_power_action="",
                )
                self._insert_history_item(
                    state,
                    self._build_event_history_entry(
                        state,
                        sent_at=now_iso,
                        trigger="wake_confirmed" if was_waking else "agent_online",
                        ok=True,
                        detail=detail,
                    ),
                )
                return state

            self.store.update(apply_agent_online)
            logger.info("收到 PC Agent 上线事件：%s", hostname or agent_id)
            return self.get_snapshot()

        if event == "session_started":
            detail_holder = [""]

            def apply_started(state: dict[str, Any]) -> dict[str, Any]:
                was_waking = state.get("device_state") == "waking"
                self._apply_network_fields(state, net_payload)
                state["updated_at"] = now_iso
                detail = custom_detail or ("PC 已启动任务，确认唤醒成功" if was_waking else "PC 自动化任务运行中")
                detail_holder[0] = detail
                self._apply_device_state_fields(
                    state,
                    "online",
                    detail,
                    now_iso=now_iso,
                    warning=False,
                    pending_power_action="",
                )
                self._insert_history_item(
                    state,
                    self._build_event_history_entry(
                        state,
                        sent_at=now_iso,
                        trigger="wake_confirmed" if was_waking else "session_started",
                        ok=True,
                        detail=detail,
                    ),
                )
                return state

            self.store.update(apply_started)
            logger.info("收到 PC 启动事件：%s", detail_holder[0])
            return self.get_snapshot()

        if event == "power_canceled":
            label_holder = ["关机"]
            with self._runtime_lock:
                self._power_countdown = None

            def apply_canceled(state: dict[str, Any]) -> dict[str, Any]:
                self._apply_network_fields(state, net_payload)
                state["updated_at"] = now_iso
                action = str(payload.get("action") or state.get("pending_power_action") or "shutdown").strip().lower()
                action_label = POWER_ACTION_LABELS.get(action, "关机")
                label_holder[0] = action_label
                detail = custom_detail or f"已取消{action_label}，保持在线"
                self._apply_device_state_fields(
                    state,
                    "online",
                    detail,
                    now_iso=now_iso,
                    warning=False,
                    pending_power_action="",
                )
                self._insert_history_item(
                    state,
                    self._build_event_history_entry(
                        state,
                        sent_at=now_iso,
                        trigger="power_canceled",
                        ok=True,
                        detail=detail,
                    ),
                )
                return state

            self.store.update(apply_canceled)
            logger.info("收到 PC 取消%s事件", label_holder[0])
            return self.get_snapshot()

        # session_completed（无电源动作，保持在线）
        detail = custom_detail or "PC 任务已完成，保持在线"
        with self._runtime_lock:
            self._batch_running = False
            self._batch_started_at = None

        def apply_completed(state: dict[str, Any]) -> dict[str, Any]:
            self._apply_network_fields(state, net_payload)
            state["updated_at"] = now_iso
            self._apply_device_state_fields(
                state,
                "online",
                detail,
                now_iso=now_iso,
                warning=False,
                pending_power_action="",
            )
            self._insert_history_item(
                state,
                self._build_event_history_entry(
                    state,
                    sent_at=now_iso,
                    trigger="session_completed",
                    ok=True,
                    detail=detail,
                ),
            )
            return state

        self.store.update(apply_completed)
        logger.info("收到 PC 任务完成事件：%s", detail)
        return self.get_snapshot()

    def _append_history(self, entry: dict[str, Any]) -> None:
        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            self._insert_history_item(state, entry)
            return state

        self.store.update(mutate)

    # ------------------------------------------------------------------
    # 定时调度（支持 NAS 中枢调度与本机模式兼容）
    # ------------------------------------------------------------------

    def tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """检查当前分钟是否命中定时唤醒/中枢定时调度；每分钟同一时间仅触发一次。"""

        current = now or self.now()
        view = self.store.read_hub_scheduler_view()
        if not view["enabled"]:
            return []

        schedule_mode = view["schedule_mode"]
        mac = view["mac"]
        wol_times = view["wol_times"]
        schedule_times = view["schedule_times"]
        completion_action = view["scheduled_completion_action"]
        lead_minutes = view["lead_minutes"]

        date_key = current.strftime("%Y-%m-%d")
        hm = current.strftime("%H:%M")

        if schedule_mode == "nas":
            run_times = schedule_times or wol_times
            is_run_hit = hm in run_times
            is_wake_hit = (lead_minutes > 0) and (hm in wol_times) and (not is_run_hit)
            if not is_run_hit and not is_wake_hit:
                self._prune_fired_keys(date_key)
                return []

            if is_wake_hit:
                key = ("wake", date_key, hm)
                with self._fired_lock:
                    self._fired_keys = {item for item in self._fired_keys if item[1] == date_key}
                    if key in self._fired_keys:
                        return []
                    self._fired_keys.add(key)

                if self.is_agent_connected(current):
                    return []
                if mac:
                    try:
                        wake_result = self.trigger_wake(trigger="scheduled", scheduled_time=hm)
                        return [wake_result]
                    except Exception:
                        return []
                return []

            key = ("run", date_key, hm)
            with self._fired_lock:
                self._fired_keys = {item for item in self._fired_keys if item[1] == date_key}
                if key in self._fired_keys:
                    return []
                self._fired_keys.add(key)

            ttl_seconds = max(900, lead_minutes * 60 + 600)
            scheduled_cmd = self.shadow_store.enqueue_command(
                action="run_all",
                now=current,
                completion_action=completion_action,
                completion_action_once=True,
                ttl_seconds=ttl_seconds,
                payload={"scheduled_time": hm, "trigger": "scheduled", "schedule_mode": "nas"},
                source="nas_schedule",
            )
            self._wake_pollers()

            if self.is_agent_connected(current):
                now_iso = current.isoformat(timespec="seconds")
                detail = f"中枢定时触发（{hm}）：Agent 在线，已直接派发全部运行（完成后{POWER_ACTION_LABELS.get(completion_action, completion_action)}）"
                self._append_history(
                    self._build_event_history_entry(
                        self.store.read(),
                        sent_at=now_iso,
                        trigger="scheduled_run",
                        ok=True,
                        detail=detail,
                    )
                )
                logger.info(detail)
                return [
                    {
                        "trigger": "scheduled",
                        "scheduled_time": hm,
                        "woke": False,
                        "agent_connected": True,
                        "scheduled_command": scheduled_cmd,
                    }
                ]

            if mac:
                state_snap = self.store.read()
                current_state = str(state_snap.get("device_state") or "offline")
                recently_waking = False
                if current_state == "waking":
                    raw_updated = state_snap.get("device_state_updated_at")
                    if raw_updated:
                        try:
                            updated_dt = datetime.fromisoformat(str(raw_updated))
                            if updated_dt.tzinfo is None:
                                updated_dt = updated_dt.replace(tzinfo=self._tz)
                            max_wake_age = max(
                                lead_minutes * 60 + 120,
                                int(state_snap.get("wake_verify_seconds", DEFAULT_WAKE_VERIFY_SECONDS)) + 60,
                            )
                            recently_waking = 0 <= (current - updated_dt).total_seconds() <= max_wake_age
                        except ValueError:
                            recently_waking = False
                if recently_waking:
                    now_iso = current.isoformat(timespec="seconds")
                    detail = f"中枢定时触发（{hm}）：设备唤醒中，已入队等待 Agent 上线执行"
                    self._append_history(
                        self._build_event_history_entry(
                            state_snap,
                            sent_at=now_iso,
                            trigger="scheduled_run",
                            ok=True,
                            detail=detail,
                        )
                    )
                    logger.info(detail)
                    return [
                        {
                            "trigger": "scheduled",
                            "scheduled_time": hm,
                            "woke": False,
                            "agent_connected": False,
                            "scheduled_command": scheduled_cmd,
                        }
                    ]
                try:
                    wake_result = self.trigger_wake(trigger="scheduled", scheduled_time=hm)
                    return [{**wake_result, "scheduled_command": scheduled_cmd}]
                except Exception:
                    return []
            return [
                {
                    "trigger": "scheduled",
                    "scheduled_time": hm,
                    "woke": False,
                    "agent_connected": False,
                    "scheduled_command": scheduled_cmd,
                }
            ]

        # local 模式：仅发送 WOL，任务由 PC 本机计划任务触发
        if not mac or hm not in wol_times:
            self._prune_fired_keys(date_key)
            return []
        key = ("wake", date_key, hm)
        with self._fired_lock:
            self._fired_keys = {item for item in self._fired_keys if item[1] == date_key}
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
            self._fired_keys = {item for item in self._fired_keys if item[1] == date_key}

    def start_scheduler(self, interval_seconds: float = 1.0) -> None:
        """启动后台定时调度线程及可选的更新雷达定时巡检线程。"""

        self._stop_event.clear()
        if not (self._thread and self._thread.is_alive()):

            def loop() -> None:
                while not self._stop_event.is_set():
                    try:
                        self.tick()
                    except Exception:
                        logger.exception("定时唤醒调度检查异常")
                    self._stop_event.wait(interval_seconds)

            self._thread = threading.Thread(target=loop, name="wol-scheduler", daemon=True)
            self._thread.start()

        if self._auto_radar and not (self._radar_thread and self._radar_thread.is_alive()):

            def radar_loop() -> None:
                # 首次启动稍等 5 秒再巡检，避免阻塞容器启动期
                if self._stop_event.wait(5.0):
                    return
                while not self._stop_event.is_set():
                    try:
                        self.radar.check_now()
                    except Exception:
                        logger.exception("更新雷达定时巡检异常")
                    interval_min = int(
                        self.get_radar_settings().get("radar_interval_minutes", DEFAULT_RADAR_INTERVAL_MINUTES)
                    )
                    wait_seconds = max(60.0, float(interval_min) * 60.0)
                    self._stop_event.wait(wait_seconds)

            self._radar_thread = threading.Thread(target=radar_loop, name="wol-update-radar", daemon=True)
            self._radar_thread.start()

        if self._auto_probe and not (self._probe_thread and self._probe_thread.is_alive()):

            def probe_loop() -> None:
                if self._stop_event.wait(2.0):
                    return
                while not self._stop_event.is_set():
                    try:
                        interval_sec = int(
                            self.store.read().get("probe_interval_seconds", DEFAULT_PROBE_INTERVAL_SECONDS)
                        )
                        if interval_sec > 0:
                            self.probe_background_once()
                    except Exception:
                        logger.exception("后台定时探测异常")
                        interval_sec = DEFAULT_PROBE_INTERVAL_SECONDS
                    if interval_sec <= 0:
                        wait_seconds = 10.0
                    else:
                        wait_seconds = float(interval_sec)
                    self._stop_event.wait(wait_seconds)

            self._probe_thread = threading.Thread(target=probe_loop, name="wol-auto-probe", daemon=True)
            self._probe_thread.start()

    def stop_scheduler(self) -> None:
        """停止后台定时调度线程、更新雷达线程、定时探测线程、状态校验线程，并唤醒挂起的长轮询。"""

        self._stop_event.set()
        self._cancel_active_monitor()
        self._wake_pollers()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        if self._radar_thread and self._radar_thread.is_alive():
            self._radar_thread.join(timeout=3.0)
        self._radar_thread = None
        if self._probe_thread and self._probe_thread.is_alive():
            self._probe_thread.join(timeout=3.0)
        self._probe_thread = None
