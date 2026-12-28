"""PC 端轻量后台常驻 Agent 核心事件循环。"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from autogame.agent.client import HubClient, HubClientError, resolve_hub_settings
from autogame.agent.config_sync import ConfigSyncManager
from autogame.agent.local_ipc import LocalIpcServer, default_ipc_file
from autogame.agent.screenshot import capture_desktop_screenshot
from autogame.agent.tray import AgentTray, launch_agent_process
from autogame.automation.runner import filter_targets_for_major_updates
from autogame.automation.wol_sync import detect_local_wol_network
from autogame.batch_executor import execute_task_batch
from autogame.config import Config
from autogame.logger import mlog
from autogame.notify import clear_report, push_wechat, report_sections
from autogame.report_builder import (
    attribute_task_failure,
    build_session_report_sections,
    get_pending_major_update,
)
from autogame.runtime.completion import stop_completion_processes
from autogame.runtime.execution_lock import ExecutionLease, ExecutionLock
from autogame.runtime.power import PowerController
from autogame.runtime.volume import RuntimeMuteController
from autogame.task_manager import TaskManager


AGENT_VERSION = "0.4.0"
MAX_PROCESSED_REQUESTS = 500
MAX_LOG_DELTA_LINES = 200
VALID_COMPLETION_ACTIONS = frozenset({"none", "sleep", "hibernate", "shutdown"})


def _utc_now() -> datetime:
    return datetime.now(tz=timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).astimezone(timezone.utc).isoformat()


def _format_attribution_text(attribution: Any) -> str:
    """将结构化失败归因格式化为前端可直接渲染的可读中文字符串（无归因返回空串）。"""

    if attribution is None:
        return ""
    if isinstance(attribution, str):
        return attribution.strip()
    if isinstance(attribution, Mapping):
        summary = str(attribution.get("summary") or "").strip()
        reason = str(attribution.get("reason") or "").strip()
        if summary and reason and reason != summary:
            return f"{summary}：{reason}"
        return summary or reason
    return str(attribution).strip()


class _IncrementalLogCursor:
    """追踪主日志文件的读取偏移，按心跳增量返回全局与按任务分组的新日志行。"""

    def __init__(self, log_dir: Path) -> None:
        self._log_dir = log_dir
        self._current_file: Path | None = None
        self._offset: int = 0
        self._primed = False

    def prime(self) -> None:
        latest = self._latest_log_file()
        self._current_file = latest
        if latest is not None:
            try:
                self._offset = latest.stat().st_size
            except OSError:
                self._offset = 0
        else:
            self._offset = 0
        self._primed = True

    def read_delta(
        self,
        task_names: set[str],
    ) -> tuple[list[str], dict[str, list[str]], dict[str, str]]:
        if not self._primed:
            self.prime()
            return [], {}, {}

        latest = self._latest_log_file()
        if latest is None:
            return [], {}, {}

        if latest != self._current_file:
            self._current_file = latest
            self._offset = 0

        try:
            size = latest.stat().st_size
            if size < self._offset:
                self._offset = 0
            if size == self._offset:
                return [], {}, {}
            with latest.open("rb") as handle:
                handle.seek(self._offset)
                chunk = handle.read()
                self._offset = handle.tell()
        except OSError:
            return [], {}, {}

        raw_lines = chunk.decode("utf-8", errors="replace").splitlines()
        if not raw_lines:
            return [], {}, {}

        logs_delta = raw_lines[-MAX_LOG_DELTA_LINES:]
        task_logs_delta: dict[str, list[str]] = {}
        last_messages: dict[str, str] = {}
        for line in logs_delta:
            parts = line.split(" | ", 3)
            if len(parts) != 4:
                continue
            component = parts[2].strip()
            message = parts[3].strip()
            if component in task_names:
                task_logs_delta.setdefault(component, []).append(line)
                if message:
                    last_messages[component] = message
        return logs_delta, task_logs_delta, last_messages

    def _latest_log_file(self) -> Path | None:
        if not self._log_dir.is_dir():
            return None
        files = sorted(
            (
                path
                for path in self._log_dir.glob("*.log")
                if not path.name.startswith("notify-")
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return files[0] if files else None


class AgentRunner:
    """无 pywebview 的轻量常驻 Agent：连接 NAS 中枢、托管 TaskManager 并提供本机 IPC。"""

    def __init__(
        self,
        config: Config,
        *,
        enable_tray: bool = True,
        enable_ipc: bool = True,
        hub_client: HubClient | None = None,
        config_sync: ConfigSyncManager | None = None,
        screenshot_fn: Callable[[], dict[str, Any]] | None = None,
        detect_network_fn: Callable[[str], dict[str, str]] | None = None,
        heartbeat_interval_idle: float = 15.0,
        heartbeat_interval_active: float = 5.0,
        poll_timeout_seconds: int = 25,
        agent_id: str | None = None,
    ) -> None:
        self.config = config
        self.manager = TaskManager(config)
        self.agent_id = (agent_id or socket.gethostname() or "autogame-pc").strip().lower()
        self.hostname = socket.gethostname()
        self.version = AGENT_VERSION

        self._enable_tray = bool(enable_tray)
        self._enable_ipc = bool(enable_ipc)
        self._external_hub_client = hub_client
        self._hub_client: HubClient | None = hub_client
        self._hub_signature: tuple[bool, str, str] = (False, "", "")
        self._config_sync = config_sync or ConfigSyncManager()
        self._screenshot_fn = screenshot_fn or capture_desktop_screenshot
        self._detect_network_fn = detect_network_fn or detect_local_wol_network
        self._heartbeat_interval_idle = max(0.05, float(heartbeat_interval_idle))
        self._heartbeat_interval_active = max(0.05, float(heartbeat_interval_active))
        self._poll_timeout_seconds = max(1, min(int(poll_timeout_seconds), 30))

        self._started_at = _utc_now()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._heartbeat_wake: asyncio.Event | None = None

        self._instance_lock = ExecutionLock(config.paths.lock_dir)
        self._batch_lease: ExecutionLease | None = None
        self._batch_task: asyncio.Task[None] | None = None
        self._batch_running = False
        self._batch_started_at: datetime | None = None
        self._batch_cancel_requested = threading.Event()
        self._batch_cancel_event: asyncio.Event | None = None
        self._power_cancel_requested = threading.Event()
        self._power_cancel_event: asyncio.Event | None = None
        self._power_pending = False
        self._power_pending_action: str | None = None
        self._power_execute_at: datetime | None = None
        self._batch_planned_power_action: str = "none"
        self._batch_target_names: set[str] = set()
        self._stop_lock = asyncio.Lock()
        self._power = PowerController()

        self._hub_connected = False
        self._detected_network: dict[str, str] = {}
        self._last_network_detect_at = 0.0
        self._update_radar_summary: dict[str, Any] = {}
        self._last_report: dict[str, Any] | None = None
        self._last_report_sent_at: str = ""
        self._task_last_messages: dict[str, str] = {}
        self._task_attributions: dict[str, dict[str, Any]] = {}
        self._last_config_signature: tuple[str, str, str, str, str, str] = ("", "", "", "", "", "")
        self._force_full_heartbeat = True

        self._processed_requests: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._deferred_pending_config: dict[str, Any] = {}
        self._pending_config_ack_ids: dict[str, str] = {}

        self._log_cursor = _IncrementalLogCursor(config.log_dir)
        self._last_wall_clock = time.time()
        self._last_mono_clock = time.monotonic()

        self._ipc_server: LocalIpcServer | None = None
        self._tray: AgentTray | None = None
        self._restart_on_exit = False

    @property
    def batch_running(self) -> bool:
        return self._batch_running

    @property
    def hub_connected(self) -> bool:
        return self._hub_connected

    @property
    def ipc_info(self) -> dict[str, Any] | None:
        if self._ipc_server is None or not self._ipc_server.port:
            return None
        return {
            "pid": os.getpid(),
            "port": self._ipc_server.port,
            "token": self._ipc_server.token,
            "started_at": self._ipc_server.started_at,
        }

    @property
    def power_pending(self) -> bool:
        return self._power_pending or (
            self._batch_running
            and self._batch_planned_power_action != "none"
            and not self._power_cancel_requested.is_set()
        )

    @property
    def power_pending_action(self) -> str | None:
        if self._power_pending:
            return self._power_pending_action
        if self.power_pending:
            return self._batch_planned_power_action
        return None

    @property
    def power_countdown(self) -> dict[str, Any] | None:
        if not self._power_pending or not self._power_pending_action:
            return None
        remaining = 0
        if self._power_execute_at is not None:
            remaining = max(0, int((self._power_execute_at - _utc_now()).total_seconds()))
        return {
            "action": self._power_pending_action,
            "remaining_seconds": remaining,
            "execute_at": _utc_iso(self._power_execute_at) if self._power_execute_at else None,
        }

    def request_stop(self) -> None:
        """线程安全地请求 Agent 主循环优雅退出。"""

        if self._loop is not None and self._stop_event is not None:
            self._loop.call_soon_threadsafe(self._stop_event.set)
            if self._heartbeat_wake is not None:
                self._loop.call_soon_threadsafe(self._heartbeat_wake.set)

    def request_restart(self) -> None:
        """线程安全地请求 Agent 优雅退出并在释放锁后重新拉起自身。"""

        self._restart_on_exit = True
        self.request_stop()

    def _wake_heartbeat(self) -> None:
        if self._loop is not None and self._heartbeat_wake is not None:
            self._loop.call_soon_threadsafe(self._heartbeat_wake.set)

    def _get_hub_client(self) -> HubClient | None:
        if self._external_hub_client is not None:
            return self._external_hub_client
        settings = resolve_hub_settings(self.manager.config)
        sig = (bool(settings["enabled"]), str(settings["url"]), str(settings["token"]))
        if sig != self._hub_signature:
            if self._hub_client is not None:
                self._hub_client.close()
                self._hub_client = None
            self._hub_signature = sig
            if sig[0] and sig[1]:
                self._hub_client = HubClient(sig[1], sig[2])
        return self._hub_client

    def _refresh_network_info(self, target_url: str, *, force: bool = False) -> dict[str, str]:
        now = time.monotonic()
        if not force and self._detected_network and now - self._last_network_detect_at < 300.0:
            return dict(self._detected_network)
        try:
            detected = self._detect_network_fn(target_url) or {}
            if isinstance(detected, Mapping):
                self._detected_network = {
                    str(k): str(v)
                    for k, v in detected.items()
                    if k in {"mac", "ip", "broadcast"} and v
                }
            self._last_network_detect_at = now
        except Exception:
            pass
        return dict(self._detected_network)

    def _check_sleep_resume(self) -> bool:
        now_wall = time.time()
        now_mono = time.monotonic()
        drift = (now_wall - self._last_wall_clock) - (now_mono - self._last_mono_clock)
        self._last_wall_clock = now_wall
        self._last_mono_clock = now_mono
        if drift > 30.0:
            mlog.info("检测到系统从睡眠/休眠唤醒（时钟漂移 {:.0f} 秒），立即重连中枢", drift)
            return True
        return False

    def build_status_snapshot(self) -> dict[str, Any]:
        """构造与桌面端完全兼容的状态快照（附加 Agent 运行态字段）。"""

        snapshot = self.manager.get_status_snapshot()
        snapshot["batch_running"] = self._batch_running
        snapshot["power_pending"] = self.power_pending
        snapshot["power_pending_action"] = self.power_pending_action
        snapshot["power_countdown"] = self.power_countdown
        snapshot["agent_pid"] = os.getpid()
        snapshot["agent_id"] = self.agent_id
        snapshot["hub_connected"] = self._hub_connected
        snapshot["pending_major_updates"] = dict(
            self._update_radar_summary.get("pending_major_updates") or {}
            if isinstance(self._update_radar_summary.get("pending_major_updates"), Mapping)
            else {}
        )
        for task in snapshot.get("tasks", ()):
            if isinstance(task, dict):
                name = str(task.get("name") or "")
                raw_attr = self._task_attributions.get(name)
                task["last_message"] = self._task_last_messages.get(name, "")
                task["attribution"] = _format_attribution_text(raw_attr)
                task["attribution_detail"] = dict(raw_attr) if isinstance(raw_attr, Mapping) else None
        return snapshot

    def build_heartbeat_payload(self, *, force_full: bool = False) -> dict[str, Any]:
        """构造 POST /api/agent/heartbeat 上报负载（严格脱敏）。"""

        snapshot = self.build_status_snapshot()
        task_names = set(self.manager.config.tasks)
        logs_delta, task_logs_delta, new_last_msgs = self._log_cursor.read_delta(task_names)
        self._task_last_messages.update(new_last_msgs)

        tasks_payload: list[dict[str, Any]] = []
        for task in snapshot.get("tasks", ()):
            if not isinstance(task, Mapping):
                continue
            name = str(task.get("name") or "")
            raw_attr = self._task_attributions.get(name)
            tasks_payload.append(
                {
                    "name": name,
                    "display_name": str(task.get("display_name") or name),
                    "enabled": bool(task.get("enabled", False)),
                    "state": str(task.get("state") or "pending"),
                    "today_success_count": int(task.get("daily_success_count") or 0),
                    "daily_limit": task.get("daily_success_limit"),
                    "last_success_at": task.get("last_success_at"),
                    "elapsed_seconds": task.get("elapsed_seconds"),
                    "last_message": self._task_last_messages.get(name, ""),
                    "last_error": task.get("last_error"),
                    "attribution": _format_attribution_text(raw_attr),
                    "attribution_detail": dict(raw_attr) if isinstance(raw_attr, Mapping) else None,
                }
            )

        payload: dict[str, Any] = {
            "agent_id": self.agent_id,
            "hostname": self.hostname,
            "version": self.version,
            "started_at": _utc_iso(self._started_at),
            "batch_running": self._batch_running,
            "power_countdown": self.power_countdown,
            "tasks": tasks_payload,
            "logs_delta": logs_delta,
            "task_logs_delta": task_logs_delta,
        }

        if self._last_report is not None:
            report_ts = str(self._last_report.get("generated_at") or "")
            if force_full or self._force_full_heartbeat or report_ts != self._last_report_sent_at:
                payload["last_report"] = dict(self._last_report)
                self._last_report_sent_at = report_ts

        reported = self._config_sync.collect_reported_state(self.manager)
        local_versions = reported.get("local_versions") if isinstance(reported.get("local_versions"), Mapping) else {}
        cfg_sig = (
            str(reported["autogame_config"].get("revision") or ""),
            str(reported["script_configs"]["maa"].get("revision") or ""),
            str(reported["script_configs"]["maaend"].get("revision") or ""),
            str(local_versions.get("arknights") or ""),
            str(local_versions.get("endfield") or ""),
            str(local_versions.get("endfield_source") or ""),
            str(local_versions.get("endfield_launcher") or ""),
            str(local_versions.get("maa_resource") or ""),
        )
        if force_full or self._force_full_heartbeat or cfg_sig != self._last_config_signature:
            payload["autogame_config"] = reported["autogame_config"]
            payload["script_configs"] = reported["script_configs"]
            payload["tool_versions"] = reported["tool_versions"]
            payload["local_versions"] = dict(local_versions)
            self._last_config_signature = cfg_sig
            self._force_full_heartbeat = False

        client = self._get_hub_client()
        network = self._refresh_network_info(client.url if client else "")
        if network:
            payload["detected_network"] = network
        return payload

    async def send_heartbeat_once(self, *, force_full: bool = False) -> bool:
        """执行一次心跳上报；返回是否成功。"""

        client = self._get_hub_client()
        if client is None:
            self._hub_connected = False
            return False
        payload = await asyncio.to_thread(self.build_heartbeat_payload, force_full=force_full)
        try:
            await asyncio.to_thread(client.send_heartbeat, payload)
            self._hub_connected = True
            return True
        except HubClientError as exc:
            self._hub_connected = False
            mlog.warning("Agent 心跳上报失败：{}", exc)
            return False

    async def run(self) -> None:
        """启动本机 IPC、托盘与后台协程，直到收到退出信号。"""

        agent_lease = self._instance_lock.acquire("agent-instance")
        if agent_lease is None:
            mlog.warning("另一个 AutoGame 后台 Agent 实例已在运行，本次启动退出")
            return

        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._heartbeat_wake = asyncio.Event()
        self._log_cursor.prime()

        if self._enable_ipc:
            ipc_path = default_ipc_file(self.config.paths.data_dir)
            self._ipc_server = LocalIpcServer(ipc_path, self._dispatch_ipc)
            info = self._ipc_server.start()
            mlog.info("Agent 本机 IPC 已监听 127.0.0.1:{}", info["port"])

        if self._enable_tray:
            self._tray = AgentTray(
                project_root=self.config.paths.root,
                on_run_all=self._tray_run_all,
                on_restart=self.request_restart,
                on_exit=self.request_stop,
                enabled=True,
            )
            self._tray.start()

        self._install_signal_handlers()
        mlog.info("AutoGame 轻量后台 Agent 已启动（agent_id={}）", self.agent_id)

        monitor_task = asyncio.create_task(
            self.manager.monitor_loop(self._stop_event),
            name="agent-task-monitor",
        )
        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(),
            name="agent-heartbeat",
        )
        poll_task = asyncio.create_task(
            self._poll_loop(),
            name="agent-poll",
        )

        try:
            await self._stop_event.wait()
        finally:
            self._stop_event.set()
            if self._heartbeat_wake is not None:
                self._heartbeat_wake.set()
            for task in (poll_task, heartbeat_task):
                task.cancel()
            await asyncio.gather(monitor_task, heartbeat_task, poll_task, return_exceptions=True)
            if self._batch_task is not None and not self._batch_task.done():
                self.cancel_batch()
                self._batch_task.cancel()
                await asyncio.gather(self._batch_task, return_exceptions=True)
            await self.manager.shutdown()

            client = self._get_hub_client()
            if client is not None and self._hub_connected:
                try:
                    await asyncio.to_thread(
                        client.send_event,
                        "agent_offline",
                        detail="PC 后台 Agent 正在退出",
                    )
                except Exception:
                    pass
            if self._hub_client is not None and self._external_hub_client is None:
                self._hub_client.close()
                self._hub_client = None
            if self._tray is not None:
                self._tray.stop()
                self._tray = None
            if self._ipc_server is not None:
                self._ipc_server.stop()
                self._ipc_server = None
            agent_lease.release()
            mlog.info("AutoGame 轻量后台 Agent 已停止")
            if self._restart_on_exit:
                mlog.info("正在重新拉起 AutoGame 后台 Agent")
                launch_agent_process(
                    self.config.paths.root,
                    no_tray=not self._enable_tray,
                )

    def _install_signal_handlers(self) -> None:
        if self._loop is None:
            return
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                self._loop.add_signal_handler(sig, self.request_stop)
            except (NotImplementedError, RuntimeError, ValueError):
                pass

    def _tray_run_all(self) -> None:
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self.start_batch(), self._loop)

    async def _heartbeat_loop(self) -> None:
        assert self._stop_event is not None and self._heartbeat_wake is not None
        first = True
        while not self._stop_event.is_set():
            resumed = self._check_sleep_resume()
            if resumed:
                await self._notify_online_safely("系统从休眠唤醒，Agent 重新上线")
            await self.send_heartbeat_once(force_full=first or resumed)
            first = False
            interval = (
                self._heartbeat_interval_active
                if (self._batch_running or self._power_pending or self.manager.active_task_names)
                else self._heartbeat_interval_idle
            )
            self._heartbeat_wake.clear()
            try:
                await asyncio.wait_for(self._heartbeat_wake.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def _poll_loop(self) -> None:
        assert self._stop_event is not None
        backoff = 1.0
        was_disconnected = True
        while not self._stop_event.is_set():
            client = self._get_hub_client()
            if client is None:
                self._hub_connected = False
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    pass
                continue

            if self._check_sleep_resume():
                was_disconnected = True
                backoff = 1.0

            if was_disconnected:
                self._force_full_heartbeat = True
                await self._notify_online_safely("PC 后台 Agent 已上线")
                await self.send_heartbeat_once(force_full=True)

            try:
                response = await asyncio.to_thread(
                    client.poll,
                    self.agent_id,
                    timeout_seconds=self._poll_timeout_seconds,
                )
                self._hub_connected = True
                was_disconnected = False
                backoff = 1.0
                await self.process_poll_response(response)
            except asyncio.CancelledError:
                raise
            except HubClientError as exc:
                self._hub_connected = False
                was_disconnected = True
                mlog.warning("Agent 长轮询连接异常，{:.0f} 秒后重试：{}", backoff, exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 30.0)
            except Exception as exc:
                mlog.exception("Agent 长轮询处理异常：{}", exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 30.0)

    async def _notify_online_safely(self, detail: str) -> None:
        client = self._get_hub_client()
        if client is None:
            return
        network = await asyncio.to_thread(self._refresh_network_info, client.url, force=True)
        try:
            await asyncio.to_thread(
                client.send_event,
                "agent_online",
                detail=detail,
                detected_network=network,
            )
        except Exception:
            pass

    async def process_poll_response(self, response: Mapping[str, Any] | None) -> None:
        """处理单次 /api/agent/poll 返回的更新雷达、待同步配置补丁与下行指令。"""

        if not isinstance(response, Mapping):
            return

        radar_summary = response.get("update_radar_summary")
        if isinstance(radar_summary, Mapping):
            self._update_radar_summary = dict(radar_summary)

        pending_config = response.get("pending_config")
        if isinstance(pending_config, Mapping):
            self._merge_pending_config(pending_config)

        raw_commands = response.get("commands")
        commands = [cmd for cmd in raw_commands if isinstance(cmd, Mapping)] if isinstance(raw_commands, list) else []

        has_explicit_apply = any(
            str(cmd.get("action") or "").strip().lower() == "apply_config"
            for cmd in commands
        )
        # 无显式 apply_config 指令时，趁当前空闲先应用离线下发的待同步补丁。
        if self._deferred_pending_config and not has_explicit_apply:
            await self.flush_pending_config()

        for command in commands:
            await self.handle_command(command)

    def _merge_pending_config(self, pending_config: Mapping[str, Any]) -> None:
        for scope in ("autogame", "maa", "maaend"):
            item = pending_config.get(scope)
            if isinstance(item, Mapping) and item:
                self._deferred_pending_config[scope] = dict(item)
                req_id = str(item.get("request_id") or "").strip()
                if req_id:
                    self._pending_config_ack_ids[scope] = req_id

    async def flush_pending_config(self) -> dict[str, Any]:
        """尝试应用当前缓冲的全部待同步游伴与 MAA/MaaEnd 配置补丁。"""

        if not self._deferred_pending_config:
            return {
                "ok": True,
                "applied_revision": None,
                "script_applied": {},
                "applied_scopes": [],
                "deferred": {},
                "errors": [],
            }

        bundle = dict(self._deferred_pending_config)
        result = await asyncio.to_thread(
            self._config_sync.apply_pending_bundle,
            self.manager,
            bundle,
        )
        self.config = self.manager.config

        scope_revisions = result.get("scope_revisions") or {}
        scope_errors = result.get("scope_errors") or {}
        script_applied = result.get("script_applied") or {}
        for scope in result.get("applied_scopes", ()):
            self._deferred_pending_config.pop(scope, None)
            ack_id = self._pending_config_ack_ids.pop(scope, "")
            if ack_id:
                single_script_applied = (
                    {scope: script_applied[scope]} if scope in script_applied else None
                )
                await self._ack_safely(
                    ack_id,
                    "completed",
                    message=f"已自动同步 {scope} 配置",
                    applied_revision=scope_revisions.get(scope),
                    script_applied=single_script_applied,
                )

        # 未延后且报错的项移出缓冲并向中枢回执失败原因；运行中延后的项保留待空闲重试。
        deferred = result.get("deferred") or {}
        for scope in list(self._deferred_pending_config):
            if scope not in deferred:
                self._deferred_pending_config.pop(scope, None)
                ack_id = self._pending_config_ack_ids.pop(scope, "")
                if ack_id and scope in scope_errors:
                    await self._ack_safely(ack_id, "failed", message=scope_errors[scope])

        if result.get("applied_scopes"):
            self._force_full_heartbeat = True
            self._wake_heartbeat()
            mlog.info("已同步远端配置补丁：{}", "、".join(result["applied_scopes"]))
        if result.get("errors"):
            mlog.warning("同步远端配置补丁存在错误：{}", "；".join(result["errors"]))
        return result

    def _record_processed_request(self, request_id: str, result: dict[str, Any]) -> None:
        if not request_id:
            return
        self._processed_requests[request_id] = dict(result)
        self._processed_requests.move_to_end(request_id)
        while len(self._processed_requests) > MAX_PROCESSED_REQUESTS:
            self._processed_requests.popitem(last=False)

    async def _ack_safely(
        self,
        request_id: str,
        status: str,
        *,
        message: str = "",
        applied_revision: str | None = None,
        script_applied: Mapping[str, Any] | None = None,
    ) -> None:
        client = self._get_hub_client()
        if client is None or not request_id:
            return
        try:
            await asyncio.to_thread(
                client.send_ack,
                request_id,
                status,
                message=message,
                applied_revision=applied_revision,
                script_applied=script_applied,
            )
        except Exception as exc:
            mlog.warning("回执指令 {} 失败：{}", request_id, exc)

    async def handle_command(self, command: Mapping[str, Any]) -> dict[str, Any]:
        """消费一条中枢下行指令，保证按 request_id 幂等防重并逐条回执。"""

        request_id = str(command.get("request_id") or "").strip()
        action = str(command.get("action") or "").strip().lower()
        payload = command.get("payload") if isinstance(command.get("payload"), Mapping) else {}

        if request_id and request_id in self._processed_requests:
            cached = self._processed_requests[request_id]
            await self._ack_safely(
                request_id,
                str(cached.get("status") or "completed"),
                message=str(cached.get("message") or "重复指令已幂等跳过"),
                applied_revision=cached.get("applied_revision"),
                script_applied=cached.get("script_applied"),
            )
            return {"ok": True, "duplicate": True, **cached}

        def field(name: str, default: Any = None) -> Any:
            if name in command and command[name] is not None:
                return command[name]
            if name in payload and payload[name] is not None:
                return payload[name]
            return default

        try:
            if action == "run_all":
                await self.flush_pending_config()
                comp_action = field("completion_action")
                stop_procs = field("stop_processes")
                server_chan = field("server_chan_enabled")
                started = await self.start_batch(
                    completion_action=str(comp_action) if comp_action is not None else None,
                    stop_processes=bool(stop_procs) if stop_procs is not None else None,
                    server_chan_enabled=bool(server_chan) if server_chan is not None else None,
                    request_id=request_id or None,
                )
                status = "accepted" if started["accepted"] else "completed"
                msg = str(started["message"])
                record = {"status": status, "message": msg}
                self._record_processed_request(request_id, record)
                await self._ack_safely(request_id, status, message=msg)
                return {"ok": True, **record}

            if action == "run_task":
                await self.flush_pending_config()
                task_name = str(field("task_name", "") or "").strip()
                if not task_name:
                    raise ValueError("run_task 缺少 task_name")
                allow_over_quota = bool(field("allow_over_quota", False))
                started = await self.start_batch(
                    completion_action="none",
                    stop_processes=False,
                    server_chan_enabled=False,
                    task_names=[task_name],
                    allow_over_quota=allow_over_quota,
                    request_id=request_id or None,
                )
                status = "accepted" if started["accepted"] else "failed"
                msg = str(started["message"])
                record = {"status": status, "message": msg}
                self._record_processed_request(request_id, record)
                await self._ack_safely(request_id, status, message=msg)
                return {"ok": started["accepted"], **record}

            if action == "stop_task":
                task_name = str(field("task_name", "") or "").strip()
                if not task_name:
                    raise ValueError("stop_task 缺少 task_name")
                res = await self.stop_task_command(task_name)
                record = {"status": "completed", "message": str(res["message"])}
                self._record_processed_request(request_id, record)
                await self._ack_safely(request_id, "completed", message=record["message"])
                return {"ok": True, **record}

            if action == "stop_all":
                stopped, _ = await self.stop_batch(close_processes=False)
                msg = f"已停止 {stopped} 个运行中的任务"
                record = {"status": "completed", "message": msg}
                self._record_processed_request(request_id, record)
                await self._ack_safely(request_id, "completed", message=msg)
                return {"ok": True, **record}

            if action == "kill_processes":
                stopped, remaining = await self.stop_batch(close_processes=True)
                msg = f"已停止 {stopped} 个目标进程"
                if remaining:
                    msg += "；未能停止：" + "、".join(remaining)
                record = {"status": "completed", "message": msg}
                self._record_processed_request(request_id, record)
                await self._ack_safely(request_id, "completed", message=msg)
                return {"ok": True, **record}

            if action == "cancel_power":
                res = await self.cancel_power_command()
                record = {"status": "completed", "message": str(res["message"])}
                self._record_processed_request(request_id, record)
                await self._ack_safely(request_id, "completed", message=record["message"])
                return {"ok": True, **record}

            if action == "apply_config":
                bundle: dict[str, Any] = {}
                if payload:
                    bundle = dict(payload)
                elif any(k in command for k in ("autogame", "maa", "maaend", "scope", "script", "patch")):
                    bundle = {
                        k: v
                        for k, v in command.items()
                        if k not in {"request_id", "action", "created_at", "expires_at"}
                    }
                elif self._deferred_pending_config:
                    bundle = dict(self._deferred_pending_config)

                apply_res = await asyncio.to_thread(
                    self._config_sync.apply_pending_bundle,
                    self.manager,
                    bundle,
                )
                self.config = self.manager.config
                for scope in apply_res.get("applied_scopes", ()):
                    self._deferred_pending_config.pop(scope, None)
                    self._pending_config_ack_ids.pop(scope, None)
                if apply_res.get("deferred"):
                    for scope, item in apply_res["deferred"].items():
                        self._deferred_pending_config[scope] = item
                        deferred_req_id = str(
                            (item.get("request_id") if isinstance(item, Mapping) else "")
                            or request_id
                        ).strip()
                        if deferred_req_id:
                            self._pending_config_ack_ids[scope] = deferred_req_id

                applied_revision = apply_res.get("applied_revision")
                script_applied = apply_res.get("script_applied") or {}
                if apply_res["ok"] and not apply_res.get("deferred"):
                    self._force_full_heartbeat = True
                    await self.send_heartbeat_once(force_full=True)
                    msg = "配置补丁已应用：" + "、".join(apply_res.get("applied_scopes") or ["无变更"])
                    record = {
                        "status": "completed",
                        "message": msg,
                        "applied_revision": applied_revision,
                        "script_applied": script_applied,
                    }
                    self._record_processed_request(request_id, record)
                    await self._ack_safely(
                        request_id,
                        "completed",
                        message=msg,
                        applied_revision=applied_revision,
                        script_applied=script_applied,
                    )
                    return {"ok": True, **record}

                if apply_res.get("deferred") and not apply_res.get("errors"):
                    deferred_names = "、".join(apply_res["deferred"].keys())
                    msg = f"脚本正在运行，已暂存 {deferred_names} 配置等待空闲后应用"
                    record = {
                        "status": "failed",
                        "message": msg,
                        "applied_revision": applied_revision,
                        "script_applied": script_applied,
                    }
                    self._record_processed_request(request_id, record)
                    await self._ack_safely(
                        request_id,
                        "failed",
                        message=msg,
                        applied_revision=applied_revision,
                        script_applied=script_applied,
                    )
                    return {"ok": False, **record}

                err_msg = "；".join(apply_res.get("errors") or ["应用配置补丁失败"])
                record = {
                    "status": "failed",
                    "message": err_msg,
                    "applied_revision": applied_revision,
                    "script_applied": script_applied,
                }
                self._record_processed_request(request_id, record)
                await self._ack_safely(
                    request_id,
                    "failed",
                    message=err_msg,
                    applied_revision=applied_revision,
                    script_applied=script_applied,
                )
                return {"ok": False, **record}

            if action == "capture_screenshot":
                shot = await asyncio.to_thread(self._screenshot_fn)
                upload_payload = {
                    "request_id": request_id,
                    "captured_at": shot.get("captured_at") or _utc_iso(),
                    "content_type": shot.get("content_type") or "image/jpeg",
                    "width": int(shot.get("width") or 0),
                    "height": int(shot.get("height") or 0),
                    "data_base64": str(shot.get("data_base64") or ""),
                    "error": str(shot.get("error") or ""),
                }
                client = self._get_hub_client()
                if client is not None:
                    await asyncio.to_thread(client.upload_screenshot, upload_payload)
                ok = bool(shot.get("available"))
                msg = (
                    f"截图已上传（{upload_payload['width']}x{upload_payload['height']}）"
                    if ok
                    else str(shot.get("error") or "截图不可用")
                )
                status = "completed" if ok else "failed"
                record = {"status": status, "message": msg}
                self._record_processed_request(request_id, record)
                await self._ack_safely(request_id, status, message=msg)
                return {"ok": ok, **record}

            raise ValueError(f"不支持的远程指令：{action}")

        except Exception as exc:
            err_msg = str(exc)
            record = {"status": "failed", "message": err_msg}
            self._record_processed_request(request_id, record)
            await self._ack_safely(request_id, "failed", message=err_msg)
            return {"ok": False, **record}

    async def start_batch(
        self,
        *,
        completion_action: str | None = None,
        stop_processes: bool | None = None,
        server_chan_enabled: bool | None = None,
        task_names: list[str] | None = None,
        allow_over_quota: bool = False,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """启动批量或单任务执行（不阻塞调用方）。"""

        if self._batch_running or self._stop_lock.locked():
            return {"ok": True, "accepted": False, "message": "已有任务批次正在运行"}
        if completion_action is not None and completion_action not in VALID_COMPLETION_ACTIONS:
            raise ValueError(f"无效的完成后动作：{completion_action}")

        # 每次启动任务前优先应用待同步配置补丁
        await self.flush_pending_config()

        config = self.manager.config
        requested = set(task_names) if task_names is not None else None
        enabled_targets = [
            name
            for name in config.ordered_task_names
            if name in config.tasks
            and config.tasks[name].enabled
            and (requested is None or name in requested)
        ]
        if task_names is not None and not enabled_targets:
            return {"ok": True, "accepted": False, "message": "目标任务未启用或不存在"}

        eligible = (
            list(enabled_targets)
            if allow_over_quota
            else [name for name in enabled_targets if self.manager.should_run(name)]
        )
        if not eligible:
            return {"ok": True, "accepted": False, "message": "今日没有剩余次数可运行"}

        radar = await self._ensure_update_radar()
        run_targets, skipped_results = filter_targets_for_major_updates(config, eligible, radar)
        if not run_targets and skipped_results:
            skipped_names = "、".join(str(item["name"]) for item in skipped_results)
            return {
                "ok": True,
                "accepted": False,
                "message": f"存在未处理的游戏大版本更新，已按配置跳过：{skipped_names}",
            }

        lease = self._instance_lock.acquire("automation-instance")
        if lease is None:
            raise RuntimeError("另一个自动化实例正在运行，请等待其结束")

        self._batch_lease = lease
        self._batch_cancel_requested.clear()
        self._batch_cancel_event = asyncio.Event()
        self._power_cancel_requested.clear()
        self._power_cancel_event = asyncio.Event()
        self._power_pending = False
        self._power_pending_action = None
        self._power_execute_at = None
        self._batch_planned_power_action = "none"
        self._batch_running = True
        self._batch_started_at = _utc_now()
        self._batch_target_names = set(run_targets)
        self._batch_task = asyncio.create_task(
            self._run_batch(
                targets=run_targets,
                skipped_results=skipped_results,
                completion_action=completion_action,
                stop_processes=stop_processes,
                server_chan_enabled=server_chan_enabled,
                is_single_task=task_names is not None,
                allow_over_quota=allow_over_quota,
                update_radar=radar,
                request_id=request_id,
            ),
            name="autogame-agent-batch",
        )
        self._batch_task.add_done_callback(self._batch_task_finished)
        self._wake_heartbeat()
        msg = "任务已启动" if task_names is not None else "批量任务已启动"
        return {"ok": True, "accepted": True, "message": msg}

    async def _ensure_update_radar(self) -> dict[str, Any] | None:
        if self._update_radar_summary:
            return dict(self._update_radar_summary)
        client = self._get_hub_client()
        if client is None:
            return None
        try:
            data = await asyncio.to_thread(client.fetch_updates, timeout=3.0)
            if isinstance(data, Mapping):
                self._update_radar_summary = dict(data)
                return dict(data)
        except Exception:
            pass
        return None

    async def _run_batch(
        self,
        *,
        targets: list[str],
        skipped_results: list[dict[str, object]],
        completion_action: str | None,
        stop_processes: bool | None,
        server_chan_enabled: bool | None,
        is_single_task: bool,
        allow_over_quota: bool,
        update_radar: Mapping[str, Any] | None,
        request_id: str | None,
    ) -> None:
        manager = self.manager
        config = manager.config
        if is_single_task:
            action = "none"
            should_stop_processes = False
            effective_server_chan = False
        else:
            action = (
                completion_action
                if completion_action is not None
                else config.system.completion_action
            )
            should_stop_processes = (
                bool(stop_processes)
                if stop_processes is not None
                else config.system.stop_processes_after_completion
            )
            effective_server_chan = (
                bool(server_chan_enabled)
                if server_chan_enabled is not None
                else config.system.server_chan_enabled
            )
        self._batch_planned_power_action = action
        if self._power_cancel_event is None:
            self._power_cancel_event = asyncio.Event()

        send_key = config.system.server_chan_key_value
        should_send_server_chan = effective_server_chan and bool(send_key)
        clear_report()
        mute_controller = RuntimeMuteController()
        started_mono = time.monotonic()
        batch_started_at = _utc_now()
        timed_out = False
        mlog.info("Agent 批次任务开始：{}", "、".join(targets))
        await self._send_hub_event("session_started", detail=f"后台任务已启动（{len(targets)} 项）")

        try:
            if config.system.mute_during_automation:
                mute_controller.mute()
            timed_out = await execute_task_batch(
                manager,
                config,
                targets,
                allow_over_quota=allow_over_quota,
                cancel_requested=self._batch_cancel_requested,
                cancel_event=self._batch_cancel_event,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            mlog.exception("Agent 批次任务执行异常：{}", exc)
            if request_id:
                await self._ack_safely(request_id, "failed", message=f"执行异常：{exc}")
            return
        finally:
            mute_controller.restore()

        if self._batch_cancel_requested.is_set():
            mlog.info("Agent 批次任务已被手动停止，不执行完成后动作")
            if not is_single_task:
                await self._send_hub_event(
                    "power_canceled",
                    action=action if action != "none" else "shutdown",
                    detail="任务已被手动停止，保持在线",
                )
            if request_id:
                await self._ack_safely(request_id, "completed", message="任务已手动停止")
            return

        # 在停止模拟器/游戏进程前刷新一次本地游戏与 MAA 资源版本缓存，确保能抓到运行态版本号
        try:
            await asyncio.to_thread(self._config_sync.collect_reported_state, self.manager)
            self._force_full_heartbeat = True
        except Exception:
            pass

        if should_stop_processes:
            await asyncio.to_thread(stop_completion_processes)

        executed_by_name = {name: manager.get_task_result(name) for name in targets}
        skipped_by_name = {str(item["name"]): item for item in skipped_results}
        results: list[dict[str, object]] = []
        for name in config.ordered_task_names:
            if name in executed_by_name:
                res = executed_by_name[name]
                attr = attribute_task_failure(res, update_radar=update_radar)
                if attr is not None:
                    self._task_attributions[name] = attr
                    res["attribution"] = attr
                else:
                    self._task_attributions.pop(name, None)
                results.append(res)
            elif name in skipped_by_name:
                res = skipped_by_name[name]
                if isinstance(res.get("attribution"), Mapping):
                    self._task_attributions[name] = dict(res["attribution"])  # type: ignore[arg-type]
                results.append(res)

        batch_finished_at = _utc_now()
        sections = build_session_report_sections(
            config,
            results,
            int(time.monotonic() - started_mono),
            timed_out=timed_out,
            completion_action=action,
            completion_action_enabled=(should_stop_processes or action != "none"),
            started_at=batch_started_at,
            finished_at=batch_finished_at,
            update_radar=update_radar,
        )
        report_sections(sections)
        self._last_report = {
            "generated_at": _utc_iso(batch_finished_at),
            "sections": sections,
            "text": "\n\n".join(sections),
        }
        # 批次结束后立即主动推送心跳，确保最终战报（含 [原因归纳]）和任务成功次数在 ack / 电源倒计时前落库到 NAS
        await self.send_heartbeat_once(force_full=False)
        self._wake_heartbeat()

        if should_send_server_chan:
            await asyncio.to_thread(push_wechat, send_key)

        # 任务全部结束且进程关闭后，趁空闲重试任何延后的脚本配置补丁
        if self._deferred_pending_config:
            await self.flush_pending_config()

        if request_id:
            completed_count = sum(r["state"] == "completed" for r in results)
            await self._ack_safely(
                request_id,
                "completed",
                message=f"执行结束（{completed_count}/{len(results)} 完成）",
            )

        if is_single_task:
            return

        if self._batch_cancel_requested.is_set() or self._power_cancel_requested.is_set():
            await self._send_hub_event(
                "power_canceled",
                action=action if action != "none" else "shutdown",
                detail="电源动作已手动取消，保持在线",
            )
            return

        if action == "none":
            await self._send_hub_event("session_completed", action="none", detail="任务已完成，保持在线")
            return

        delay_seconds = config.system.completion_action_delay_seconds
        self._power_pending = True
        self._power_pending_action = action
        self._power_execute_at = _utc_now() + timedelta(seconds=delay_seconds)
        self._wake_heartbeat()
        await self._send_hub_event("power_scheduled", action=action, delay_seconds=delay_seconds)
        try:
            executed = await self._power.execute(
                action,
                delay_seconds,
                cancel_event=self._power_cancel_event,
            )
        finally:
            self._power_pending = False
            self._power_pending_action = None
            self._power_execute_at = None
            self._wake_heartbeat()

        if not executed or self._batch_cancel_requested.is_set() or self._power_cancel_requested.is_set():
            await self._send_hub_event(
                "power_canceled",
                action=action,
                detail="已取消电源倒计时，保持在线",
            )

    def _batch_task_finished(self, task: asyncio.Task[None]) -> None:
        self._batch_running = False
        self._batch_started_at = None
        self._power_pending = False
        self._power_pending_action = None
        self._power_execute_at = None
        self._batch_planned_power_action = "none"
        if self._batch_lease is not None and not self._stop_lock.locked():
            self._batch_lease.release()
            self._batch_lease = None
        self._batch_target_names.clear()
        self._wake_heartbeat()
        if task.cancelled():
            return
        err = task.exception()
        if err is not None:
            mlog.error("Agent 后台批次任务异常：{}", err)

    async def _send_hub_event(
        self,
        event: str,
        *,
        action: str = "",
        delay_seconds: int = 0,
        detail: str = "",
    ) -> None:
        client = self._get_hub_client()
        if client is None:
            return
        try:
            await asyncio.to_thread(
                client.send_event,
                event,
                action=action,
                delay_seconds=delay_seconds,
                detail=detail,
                detected_network=self._detected_network,
            )
        except Exception as exc:
            mlog.warning("向 NAS 中枢上报事件（{}）失败：{}", event, exc)

    def cancel_batch(self) -> None:
        self._batch_cancel_requested.set()
        self._power_cancel_requested.set()
        if self._loop is not None:
            if self._batch_cancel_event is not None:
                self._loop.call_soon_threadsafe(self._batch_cancel_event.set)
            if self._power_cancel_event is not None:
                self._loop.call_soon_threadsafe(self._power_cancel_event.set)

    async def stop_task_command(self, task_name: str) -> dict[str, Any]:
        if self._batch_running and self._batch_target_names == {task_name}:
            self.cancel_batch()
        stopped = await self.manager.stop_task(task_name, "任务已手动暂停")
        self._wake_heartbeat()
        return {
            "ok": True,
            "stopped": stopped,
            "message": "任务已暂停" if stopped else "任务当前未运行",
        }

    async def stop_batch(self, *, close_processes: bool = False) -> tuple[int, tuple[str, ...]]:
        async with self._stop_lock:
            lease = self._batch_lease
            if close_processes and lease is None:
                lease = self._instance_lock.acquire("automation-instance")
                if lease is None:
                    raise RuntimeError("另一个自动化实例正在运行，未关闭其目标进程")
            try:
                self.cancel_batch()
                reason = "用户立即停止目标进程" if close_processes else "用户点击全部停止"
                stopped = await self.manager.stop_active_tasks(reason)
                if self._batch_task and not self._batch_task.done():
                    await self._batch_task
                stopped += await self.manager.stop_active_tasks(reason)
                self._wake_heartbeat()
                if close_processes:
                    return await asyncio.to_thread(stop_completion_processes)
                return stopped, ()
            finally:
                if lease is not None:
                    lease.release()
                    self._batch_lease = None

    async def cancel_power_command(self) -> dict[str, Any]:
        had_pending = self.power_pending
        pending_action = self.power_pending_action or "shutdown"
        self._power_cancel_requested.set()
        if self._power_cancel_event is not None:
            self._power_cancel_event.set()
        cancelled_os = await asyncio.to_thread(self._power.abort_system_shutdown)
        if had_pending or cancelled_os:
            await self._send_hub_event(
                "power_canceled",
                action=pending_action,
                detail="已取消电源倒计时，保持在线",
            )
            self._wake_heartbeat()
        if had_pending and cancelled_os:
            message = "已取消待执行的电源动作与系统关机倒计时"
        elif cancelled_os:
            message = "已取消系统关机倒计时"
        elif had_pending:
            message = "已取消待执行的电源动作"
        else:
            message = "当前没有待执行的电源动作"
        return {
            "ok": True,
            "cancelled": bool(had_pending or cancelled_os),
            "cancelled_batch": bool(had_pending),
            "cancelled_os": bool(cancelled_os),
            "message": message,
        }

    def _dispatch_ipc(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """处理本机桌面端 IPC HTTP 请求并安全派发到 Agent 事件循环。"""

        if self._loop is None:
            return {"ok": False, "error": "Agent 事件循环尚未就绪"}

        async def handle() -> dict[str, Any]:
            if method == "GET" and path == "/ipc/health":
                return {
                    "ok": True,
                    "data": {
                        "pid": os.getpid(),
                        "agent_id": self.agent_id,
                        "started_at": _utc_iso(self._started_at),
                        "hub_connected": self._hub_connected,
                        "batch_running": self._batch_running,
                    },
                }
            if method == "GET" and path == "/ipc/status":
                return {"ok": True, "data": self.build_status_snapshot()}
            if method == "POST" and path == "/ipc/run-all":
                comp = body.get("completion_action")
                stop_procs = body.get("stop_processes")
                server_chan = body.get("server_chan_enabled")
                return await self.start_batch(
                    completion_action=str(comp) if comp else None,
                    stop_processes=bool(stop_procs) if stop_procs is not None else None,
                    server_chan_enabled=bool(server_chan) if server_chan is not None else None,
                )
            if method == "POST" and path == "/ipc/run-task":
                task_name = str(body.get("task_name") or "").strip()
                if not task_name:
                    return {"ok": False, "error": "缺少 task_name"}
                return await self.start_batch(
                    completion_action="none",
                    stop_processes=False,
                    server_chan_enabled=False,
                    task_names=[task_name],
                    allow_over_quota=bool(body.get("allow_over_quota", False)),
                )
            if method == "POST" and path == "/ipc/stop-task":
                task_name = str(body.get("task_name") or "").strip()
                if not task_name:
                    return {"ok": False, "error": "缺少 task_name"}
                return await self.stop_task_command(task_name)
            if method == "POST" and path == "/ipc/stop-all":
                stopped, _ = await self.stop_batch(close_processes=False)
                return {
                    "ok": True,
                    "stopped": stopped,
                    "message": f"已停止 {stopped} 个运行中的任务",
                }
            if method == "POST" and path == "/ipc/kill-processes":
                stopped, remaining = await self.stop_batch(close_processes=True)
                msg = f"已停止 {stopped} 个目标进程"
                if remaining:
                    msg += "；未能停止：" + "、".join(remaining)
                return {
                    "ok": True,
                    "stopped": stopped,
                    "remaining": list(remaining),
                    "message": msg,
                }
            if method == "POST" and path == "/ipc/cancel-power":
                return await self.cancel_power_command()
            if method == "POST" and path == "/ipc/shutdown":
                if self._loop is not None:
                    self._loop.call_later(0.05, self.request_stop)
                return {"ok": True, "message": "后台 Agent 正在退出"}
            if method == "POST" and path == "/ipc/restart":
                self._restart_on_exit = True
                if self._loop is not None:
                    self._loop.call_later(0.05, self.request_stop)
                return {"ok": True, "message": "后台 Agent 正在重启"}
            if method == "POST" and path == "/ipc/reload-config":
                self.manager.reload_config()
                self.config = self.manager.config
                self._force_full_heartbeat = True
                self._wake_heartbeat()
                return {"ok": True, "data": self.build_status_snapshot()}
            if method == "POST" and path == "/ipc/config/task":
                task_name = str(body.get("task_name") or "").strip()
                patch = body.get("patch")
                if not task_name or not isinstance(patch, dict):
                    return {"ok": False, "error": "缺少 task_name 或 patch"}
                updated = self.manager.update_task_config(
                    task_name,
                    patch,
                    expected_revision=body.get("config_revision"),
                )
                self.config = self.manager.config
                self._force_full_heartbeat = True
                self._wake_heartbeat()
                return {"ok": True, "data": updated}
            if method == "POST" and path == "/ipc/config/system":
                patch = body.get("patch")
                if not isinstance(patch, dict):
                    return {"ok": False, "error": "缺少 system patch"}
                updated = self.manager.update_system_config(
                    patch,
                    expected_revision=body.get("config_revision"),
                )
                self.config = self.manager.config
                self._force_full_heartbeat = True
                self._wake_heartbeat()
                return {"ok": True, "data": updated}
            if method == "POST" and path == "/ipc/config/order":
                order = body.get("order")
                if not isinstance(order, list):
                    return {"ok": False, "error": "缺少 order 列表"}
                updated = self.manager.update_task_order(
                    [str(item) for item in order],
                    expected_revision=body.get("config_revision"),
                )
                self.config = self.manager.config
                self._force_full_heartbeat = True
                self._wake_heartbeat()
                return {"ok": True, "data": updated}
            raise KeyError(path)

        future = asyncio.run_coroutine_threadsafe(handle(), self._loop)
        return future.result(timeout=30)


async def run_agent(
    config: Config,
    *,
    enable_tray: bool = True,
) -> None:
    """以轻量常驻后台 Agent 模式运行 AutoGame。"""

    runner = AgentRunner(config, enable_tray=enable_tray)
    await runner.run()
