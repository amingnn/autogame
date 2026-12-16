"""WOL 核心业务状态机：配置管理、定时同步、在线探测与关机离线校验。"""

from __future__ import annotations

import hmac
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from wol.probe import normalize_ip, probe_host_online
from wol.store import (
    DEFAULT_SHUTDOWN_VERIFY_SECONDS,
    DEFAULT_WAKE_VERIFY_SECONDS,
    MAX_HISTORY_ITEMS,
    WolStateStore,
    compute_next_wake_at,
    parse_int,
    resolve_timezone,
)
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

logger = logging.getLogger("autogame.wol")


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

    def _build_snapshot(self, state: dict[str, Any], current: datetime) -> dict[str, Any]:
        """基于已有状态字典构造带实时字段的快照副本。"""

        snapshot = dict(state)
        snapshot["timezone"] = self.tz_name
        snapshot["server_time"] = current.isoformat(timespec="seconds")
        snapshot["next_wake_at"] = compute_next_wake_at(
            bool(snapshot.get("enabled")) and bool(snapshot.get("mac")),
            list(snapshot.get("wol_times") or []),
            current,
        )
        snapshot["auth_required"] = bool(self.token)
        return snapshot

    def get_snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        """返回完整配置、服务端时间和下一次唤醒时间。"""

        current = now or self.now()
        return self._build_snapshot(self.store.read(), current)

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
                state["port"] = parse_int(payload["port"], "UDP 端口", 1, 65535)
            if "shutdown_verify_seconds" in payload:
                state["shutdown_verify_seconds"] = parse_int(
                    payload["shutdown_verify_seconds"], "关机校验等待", 5, 3600
                )
            if "wake_verify_seconds" in payload:
                state["wake_verify_seconds"] = parse_int(
                    payload["wake_verify_seconds"], "唤醒校验超时", 10, 600
                )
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
                    detail = f"已确认唤醒上线（{method}，用时 {elapsed} 秒）"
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
        """接收 PC 客户端上报的事件，并将网络信息、状态变更与历史记录合并为单次原子落盘。"""

        if not isinstance(payload, dict):
            raise ValueError("事件请求体必须是 JSON 对象")
        event = str(payload.get("event") or "").strip().lower()
        if event not in {"session_started", "power_scheduled", "power_canceled", "session_completed"}:
            raise ValueError(f"不支持的事件类型：{event!r}")

        current_now = self.now()
        now_iso = current_now.isoformat(timespec="seconds")
        custom_detail = str(payload.get("detail") or "").strip()

        if event == "power_scheduled":
            action = str(payload.get("action") or "shutdown").strip().lower()
            if action not in {"shutdown", "sleep", "hibernate"}:
                raise ValueError(f"无效的电源动作：{action!r}")
            delay_seconds = parse_int(payload.get("delay_seconds", 0), "电源动作延时", 0, 86400)
            verify_wait_holder = [0]
            action_label = POWER_ACTION_LABELS.get(action, action)

            def apply_power_scheduled(state: dict[str, Any]) -> dict[str, Any]:
                self._apply_network_fields(state, payload)
                state["updated_at"] = now_iso
                configured_verify = int(
                    state.get("shutdown_verify_seconds", DEFAULT_SHUTDOWN_VERIFY_SECONDS)
                )
                verify_wait = max(delay_seconds, configured_verify)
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

        self._cancel_active_monitor()

        if event == "session_started":
            detail_holder = [""]

            def apply_started(state: dict[str, Any]) -> dict[str, Any]:
                was_waking = state.get("device_state") == "waking"
                self._apply_network_fields(state, payload)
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

            def apply_canceled(state: dict[str, Any]) -> dict[str, Any]:
                self._apply_network_fields(state, payload)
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

        def apply_completed(state: dict[str, Any]) -> dict[str, Any]:
            self._apply_network_fields(state, payload)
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

    def tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """检查当前分钟是否命中定时唤醒时间；每分钟同一时间仅触发一次。"""

        current = now or self.now()
        enabled, mac, wol_times = self.store.read_scheduler_view()
        if not enabled or not mac:
            return []
        date_key = current.strftime("%Y-%m-%d")
        hm = current.strftime("%H:%M")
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
