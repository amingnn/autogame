"""向 pywebview 页面暴露受控的任务和配置操作。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import requests

from autogame.automation.scheduler import (
    get_schedule_config,
    set_schedule_config,
    sync_wol_schedule,
)
from autogame.automation.wol_sync import check_wol_server_status
from autogame.config_store import MASKED_SECRET, ConfigStore
from autogame.desktop.updates import DesktopUpdateService

if TYPE_CHECKING:
    from autogame.desktop.app import DesktopBackend


AGENT_STARTUP_SCRIPT = (
    Path(__file__).resolve().parents[2] / "scripts" / "register-agent-startup.ps1"
)
_LOCAL_IPC_HEALTH_TIMEOUT = 1.2
_LOCAL_IPC_STATUS_TIMEOUT = 2.0
_LOCAL_IPC_ACTION_TIMEOUT = 15.0

_RUN_START_PREFIXES = (
    "任务开始，任务类型",
    "任务开始, 任务类型",
    "任务开始：任务类型",
    "任务开始: 任务类型",
)
_RUN_END_PREFIXES = ("任务完成，耗时 ", "任务失败：", "任务失败:")


class LocalAgentClient:
    """通过 data/agent-ipc.json 与本机常驻后台 Agent 通信（仅回环 127.0.0.1）。"""

    def __init__(self, ipc_file: Path) -> None:
        self.ipc_file = Path(ipc_file)

    def read_descriptor(self) -> dict[str, Any] | None:
        """读取并校验本机 Agent IPC 描述文件。"""

        if not self.ipc_file.is_file():
            return None
        try:
            raw = json.loads(self.ipc_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        token = str(raw.get("token") or "").strip()
        try:
            port = int(raw.get("port") or 0)
        except (TypeError, ValueError):
            return None
        if not token or not 1 <= port <= 65535:
            return None
        pid_raw = raw.get("pid")
        pid = int(pid_raw) if isinstance(pid_raw, int) and not isinstance(pid_raw, bool) else None
        return {
            "pid": pid,
            "port": port,
            "token": token,
            "started_at": str(raw.get("started_at") or ""),
        }

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = _LOCAL_IPC_STATUS_TIMEOUT,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        descriptor = self.read_descriptor()
        if descriptor is None:
            return None, None
        url = f"http://127.0.0.1:{descriptor['port']}{path}"
        headers = {"X-Agent-Token": descriptor["token"]}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        session = requests.Session()
        session.trust_env = False
        try:
            response = session.request(
                method,
                url,
                json=payload,
                headers=headers,
                timeout=timeout,
            )
        except requests.RequestException:
            return None, descriptor
        finally:
            session.close()
        if response.status_code in {401, 403}:
            return None, descriptor
        try:
            body = response.json()
        except ValueError:
            return None, descriptor
        if not isinstance(body, dict):
            return None, descriptor
        return body, descriptor

    def probe(self, timeout: float = _LOCAL_IPC_HEALTH_TIMEOUT) -> dict[str, Any] | None:
        """探测本机后台 Agent 是否存活；存活时返回摘要信息，否则返回 None。"""

        body, descriptor = self._request("GET", "/ipc/health", timeout=timeout)
        if not body or not body.get("ok") or descriptor is None:
            return None
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        return {
            "running": True,
            "mode": "ipc",
            "pid": data.get("pid") if data.get("pid") is not None else descriptor.get("pid"),
            "port": descriptor["port"],
            "started_at": str(data.get("started_at") or descriptor.get("started_at") or ""),
            "hub_connected": bool(data.get("hub_connected", False)),
            "batch_running": bool(data.get("batch_running", False)),
        }

    def is_alive(self) -> bool:
        """返回本机后台 Agent 当前是否存活。"""

        return self.probe() is not None

    def get_status(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """从后台 Agent 拉取与手机端完全一致的运行状态快照。"""

        body, descriptor = self._request(
            "GET",
            "/ipc/status",
            timeout=_LOCAL_IPC_STATUS_TIMEOUT,
        )
        if not body or not body.get("ok") or not isinstance(body.get("data"), dict):
            return None, descriptor
        return body, descriptor

    def post_action(
        self,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = _LOCAL_IPC_ACTION_TIMEOUT,
    ) -> dict[str, Any] | None:
        """向后台 Agent 转发控制操作；Agent 不在线时返回 None。"""

        body, _ = self._request("POST", path, payload or {}, timeout=timeout)
        return body


def _run_agent_startup_script(*arguments: str) -> dict[str, object]:
    """调用 Windows 后台 Agent 开机静默自启脚本并解析 JSON 结果。"""

    if sys.platform != "win32":
        raise RuntimeError("开机静默自启仅支持 Windows")
    if not AGENT_STARTUP_SCRIPT.is_file():
        raise RuntimeError("开机自启脚本尚未就绪（scripts/register-agent-startup.ps1）")
    command = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(AGENT_STARTUP_SCRIPT),
        *arguments,
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(
        command,
        cwd=AGENT_STARTUP_SCRIPT.parent.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(detail or f"自启脚本退出码：{result.returncode}")
    raw = result.stdout.strip()
    if not raw:
        return {"installed": False, "enabled": False, "message": ""}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {"installed": False, "enabled": False, "message": raw}
    if not isinstance(parsed, dict):
        return {"installed": False, "enabled": False, "message": raw}
    return parsed


class DesktopBridge:
    """把页面调用转换为后台 TaskManager 操作。"""

    def __init__(self, backend: "DesktopBackend") -> None:
        self._backend = backend
        self._window: Any = None
        self._maximized = False
        self._log_session_started_at = datetime.now()
        self._last_agent_config_revision: str = ""
        self.exit_agent_on_close: bool = False
        self._updates = DesktopUpdateService()
        # 按文件 (mtime_ns, size) 缓存已过滤的组件日志行，避免高频轮询重复全量扫描 7 天日志。
        self._task_log_cache: dict[Path, tuple[int, int, list[tuple[str, str, str]]]] = {}

    def _bind_window(self, window: Any) -> None:
        """绑定 pywebview 窗口，供自绘标题栏控制窗口状态。"""

        self._window = window

    def _schedule_paths(self) -> tuple[Path | None, Path | None, Path | None]:
        """当存在后端实例时从 AppPaths 读取计划任务路径，测试无后端时回退默认路径。"""

        if self._backend is None:
            return None, None, None
        paths = self._backend.call(lambda: self._backend.manager.config.paths)
        return paths.schedule_file, paths.schedule_override_file, paths.config_file

    def _ipc_client(self) -> LocalAgentClient | None:
        """返回指向当前工作目录 data/agent-ipc.json 的本机 Agent 客户端。"""

        if self._backend is None:
            return None
        paths = self._backend.call(lambda: self._backend.manager.config.paths)
        return LocalAgentClient(paths.agent_ipc_file)

    def _set_backend_agent_attached(self, attached: bool) -> None:
        setter = getattr(self._backend, "set_agent_attached", None)
        if callable(setter):
            setter(attached)

    def _notify_agent_reload_config(self) -> None:
        """配置在桌面端修改保存后，通知存活的后台 Agent 重载；独立模式则异步上报快照至中枢。"""

        client = self._ipc_client()
        if client is not None and client.ipc_file.is_file():
            resp = client.post_action("/ipc/reload-config", {}, timeout=_LOCAL_IPC_STATUS_TIMEOUT)
            if resp is not None:
                return
        self._report_shadow_async()

    def _report_shadow_async(self) -> None:
        """独立运行桌面端时异步向 NAS 中枢上报最新脱敏配置与本地版本，不阻塞 UI。"""

        if self._backend is None:
            return
        try:
            config = self._backend.call(lambda: self._backend.manager.config)
        except Exception:
            return
        from autogame.agent.client import HubClient, resolve_hub_settings

        settings = resolve_hub_settings(config)
        if not settings["enabled"] or not settings["url"]:
            return

        def worker() -> None:
            try:
                from autogame.agent.config_sync import ConfigSyncManager

                payload = self._backend.call(
                    lambda: ConfigSyncManager().collect_reported_state(self._backend.manager)
                )
                hub_client = HubClient(str(settings["url"]), str(settings["token"]))
                try:
                    hub_client.report_shadow(payload, timeout=5.0)
                finally:
                    hub_client.close()
            except Exception:
                pass

        threading.Thread(target=worker, name="desktop-shadow-report", daemon=True).start()

    def _safe_hub_snapshot(self) -> dict[str, object]:
        """读取当前配置中的脱敏中枢配置副本。"""

        return self._backend.call(lambda: self._backend.manager.config.hub.safe_dict())

    @staticmethod
    def _normalize_ipc_response(
        response: dict[str, Any],
        *,
        default_message: str,
        extra_keys: tuple[str, ...] = (),
    ) -> dict[str, object]:
        """兼容 Agent IPC 返回顶层字段或嵌套在 data 中的响应结构。"""

        if not response.get("ok"):
            return {"ok": False, "error": str(response.get("error") or "后台 Agent 操作失败")}
        payload = response.get("data") if isinstance(response.get("data"), dict) else {}
        result: dict[str, object] = {
            "ok": True,
            "message": str(response.get("message") or payload.get("message") or default_message),
        }
        for key in extra_keys:
            if key in response:
                result[key] = response[key]
            elif key in payload:
                result[key] = payload[key]
        return result

    def minimize_window(self) -> dict[str, object]:
        """最小化桌面窗口。"""

        return self._window_action("minimize")

    def toggle_maximize_window(self) -> dict[str, object]:
        """切换桌面窗口的最大化和还原状态。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            if self._maximized:
                self._window.restore()
            else:
                self._window.maximize()
            self._maximized = not self._maximized
            return {"ok": True, "maximized": self._maximized}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def stop_task(self, task_name: str) -> dict[str, object]:
        """停止指定任务及其进程树；后台 Agent 存活时转发给 Agent。"""

        try:
            client = self._ipc_client()
            if client is not None and client.ipc_file.is_file():
                ipc_resp = client.post_action("/ipc/stop-task", {"task_name": task_name})
                if ipc_resp is not None:
                    self._set_backend_agent_attached(True)
                    normalized = self._normalize_ipc_response(
                        ipc_resp,
                        default_message="任务已暂停",
                        extra_keys=("stopped",),
                    )
                    if normalized.get("ok") and "stopped" not in normalized:
                        normalized["stopped"] = True
                    return normalized
            cancel_task = getattr(self._backend, "cancel_task", None)
            if callable(cancel_task):
                cancel_task(task_name)
            stopped = self._backend.submit(
                self._backend.manager.stop_task(task_name, "用户点击暂停")
            )
            return {
                "ok": True,
                "stopped": stopped,
                "message": "任务已暂停" if stopped else "任务当前未运行",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def close_window(self) -> dict[str, object]:
        """关闭桌面窗口。"""

        return self._window_action("destroy")

    def get_status(self) -> dict[str, object]:
        """返回当前任务和系统状态；若后台 Agent 存活则直接复用其统一快照。"""

        client = self._ipc_client()
        if client is not None and client.ipc_file.is_file():
            ipc_resp, descriptor = client.get_status()
            if ipc_resp is not None and isinstance(ipc_resp.get("data"), dict):
                self._set_backend_agent_attached(True)
                data = dict(ipc_resp["data"])
                data["batch_running"] = bool(data.get("batch_running", False))
                data["power_pending"] = bool(data.get("power_pending", False))
                data.setdefault("power_pending_action", None)
                if not isinstance(data.get("hub"), dict):
                    agent_rev = str(data.get("config_revision") or "")
                    if agent_rev and agent_rev != self._last_agent_config_revision:
                        try:
                            self._backend.call(self._backend.manager.reload_config)
                        except Exception:
                            pass
                        self._last_agent_config_revision = agent_rev
                    data["hub"] = self._safe_hub_snapshot()
                data["agent"] = {
                    "running": True,
                    "mode": "ipc",
                    "pid": data.get("agent_pid")
                    if data.get("agent_pid") is not None
                    else (descriptor.get("pid") if descriptor else None),
                    "port": descriptor.get("port") if descriptor else None,
                    "started_at": str(
                        data.get("agent_started_at")
                        or (descriptor.get("started_at") if descriptor else "")
                        or ""
                    ),
                    "hub_connected": bool(data.get("hub_connected", False)),
                }
                return {"ok": True, "data": data}

        self._set_backend_agent_attached(False)
        result = self._execute(self._backend.manager.get_status_snapshot)
        data = result.get("data")
        if result.get("ok") and isinstance(data, dict):
            data["batch_running"] = bool(
                getattr(self._backend, "batch_running", False)
            )
            data["power_pending"] = bool(
                getattr(self._backend, "power_pending", False)
            )
            data["power_pending_action"] = getattr(
                self._backend, "power_pending_action", None
            )
            data["hub"] = self._safe_hub_snapshot()
            data["agent"] = {
                "running": False,
                "mode": "standalone",
                "pid": None,
                "hub_connected": False,
            }
        return result

    def get_schedule_config(self) -> dict[str, object]:
        """读取计划任务完整配置与双调度模式信息。"""

        try:
            schedule_file, override_file, config_file = self._schedule_paths()
            return {
                "ok": True,
                "data": get_schedule_config(
                    schedule_file=schedule_file,
                    override_file=override_file,
                    config_path=config_file,
                ),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_schedule_config(self, payload: dict[str, object]) -> dict[str, object]:
        """保存计划任务配置（NAS 中枢调度或本机计划任务）并同步到 NAS 中枢。"""

        try:
            schedule_file, override_file, config_file = self._schedule_paths()
            saved = set_schedule_config(
                dict(payload or {}),
                schedule_file=schedule_file,
                override_file=override_file,
                config_path=config_file,
            )
            if self._backend is not None:
                self._backend.call(self._backend.manager.reload_config)
                self._notify_agent_reload_config()
            wol_result = saved.get("wol_sync_result")
            mode = str(saved.get("schedule_mode") or "local")
            base_msg = "NAS 中枢计划已保存" if mode == "nas" else "计划任务已保存"
            message = base_msg
            if isinstance(wol_result, dict):
                if wol_result.get("synced") and wol_result.get("message"):
                    message = f"{base_msg}；{wol_result['message']}"
                elif wol_result.get("error"):
                    message = f"{base_msg}，但同步至 NAS 失败：{wol_result['error']}"
            return {"ok": True, "data": saved, "message": message}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def sync_wol_schedule(self, payload: dict[str, object] | None = None) -> dict[str, object]:
        """立即把当前计划任务时间与调度模式同步到 NAS 中枢服务。"""

        try:
            schedule_file, _, config_file = self._schedule_paths()
            result = sync_wol_schedule(
                dict(payload or {}) if payload is not None else None,
                schedule_file=schedule_file,
                config_path=config_file,
            )
            return {
                "ok": True,
                "data": result,
                "message": str(result.get("message") or "已同步到 NAS 中枢服务"),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_wol_status(self, payload: dict[str, object] | None = None) -> dict[str, object]:
        """检测 NAS 中枢服务连通性；支持传入未保存的表单地址进行即时测试。"""

        try:
            schedule_file, _, config_file = self._schedule_paths()
            if payload is not None:
                data = check_wol_server_status(
                    wol_sync=dict(payload),
                    schedule_file=schedule_file,
                    config_path=config_file,
                    check_when_disabled=True,
                )
            else:
                current_config = (
                    self._backend.call(lambda: self._backend.manager.config)
                    if self._backend is not None
                    else None
                )
                data = check_wol_server_status(
                    schedule_file=schedule_file,
                    config_path=config_file,
                    config=current_config,
                )
            return {"ok": True, "data": data}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_hub_token(self) -> dict[str, object]:
        """仅在用户主动查看时返回已保存的中枢访问密钥。"""

        try:
            token = self._backend.call(
                lambda: self._backend.manager.config.hub.token_value
            )
            return {"ok": True, "data": {"token": token}}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_hub_config(self, payload: dict[str, object]) -> dict[str, object]:
        """保存中枢服务配置到 config.yaml，并保留掩码密钥不覆盖真实值。"""

        try:
            data = dict(payload or {})
            revision = data.pop("config_revision", None)
            clear_token = bool(data.pop("clear_token", False))
            if clear_token:
                data["token"] = ""
            elif "token" in data:
                raw_token = str(data.get("token") or "")
                if not raw_token:
                    data.pop("token", None)
                elif raw_token == MASKED_SECRET:
                    data["token"] = MASKED_SECRET

            def _save() -> dict[str, object]:
                manager = self._backend.manager
                ConfigStore(manager.config.cfg_path).update_hub(
                    data,
                    expected_revision=str(revision) if revision else None,
                )
                manager.reload_config()
                return manager.config.hub.safe_dict()

            updated = self._backend.call(_save)
            self._notify_agent_reload_config()
            return {"ok": True, "data": updated}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_agent_status(self) -> dict[str, object]:
        """查询后台常驻 Agent 在线态以及 Windows 开机静默自启注册状态。"""

        try:
            client = self._ipc_client()
            agent_info = (
                client.probe()
                if client is not None and client.ipc_file.is_file()
                else None
            )
            self._set_backend_agent_attached(agent_info is not None)
            startup: dict[str, object]
            try:
                raw_startup = _run_agent_startup_script("-Status")
                startup = {
                    "supported": True,
                    "installed": bool(raw_startup.get("installed", False)),
                    "enabled": bool(raw_startup.get("enabled", raw_startup.get("installed", False))),
                    "task_name": str(raw_startup.get("task_name") or "AutoGameAgent"),
                    "target": str(raw_startup.get("target") or ""),
                    "message": str(raw_startup.get("message") or ""),
                }
            except Exception as exc:
                startup = {
                    "supported": False,
                    "installed": False,
                    "enabled": False,
                    "task_name": "AutoGameAgent",
                    "target": "",
                    "message": str(exc),
                }
            return {
                "ok": True,
                "data": {
                    "running": agent_info is not None,
                    "mode": "ipc" if agent_info is not None else "standalone",
                    "pid": agent_info.get("pid") if agent_info else None,
                    "port": agent_info.get("port") if agent_info else None,
                    "started_at": str(agent_info.get("started_at") or "") if agent_info else "",
                    "hub_connected": bool(agent_info.get("hub_connected", False)) if agent_info else False,
                    "batch_running": bool(agent_info.get("batch_running", False)) if agent_info else False,
                    "startup_supported": startup["supported"],
                    "startup_installed": startup["installed"],
                    "startup_enabled": startup["enabled"],
                    "startup_message": startup["message"],
                },
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def start_agent(self) -> dict[str, object]:
        """拉起本机唯一后台 Agent 并等待 IPC 就绪。"""

        try:
            from autogame.desktop.app import ensure_agent_running

            config = self._backend.call(lambda: self._backend.manager.config)
            info = ensure_agent_running(config)
            self._set_backend_agent_attached(info is not None)
            status = self.get_agent_status()
            if info is None:
                return {
                    "ok": False,
                    "error": "等待后台 Agent 启动超时，请检查 logs/ 下日志",
                    "data": status.get("data"),
                }
            return {
                "ok": True,
                "data": status.get("data"),
                "message": "后台 Agent 已启动",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def restart_agent(self, timeout: float = 8.0) -> dict[str, object]:
        """通过 IPC 重启后台 Agent 并等待新实例就绪；未运行时直接启动。"""

        try:
            client = self._ipc_client()
            if client is None:
                return {"ok": False, "error": "桌面后端尚未初始化"}
            current = client.probe()
            if current is None:
                return self.start_agent()

            old_pid = current.get("pid")
            old_started_at = str(current.get("started_at") or "")
            resp = client.post_action("/ipc/restart", {}, timeout=_LOCAL_IPC_STATUS_TIMEOUT)
            if resp is None or not resp.get("ok"):
                return {
                    "ok": False,
                    "error": str((resp or {}).get("error") or "发送重启指令失败"),
                }

            deadline = time.monotonic() + max(0.5, float(timeout))
            new_info: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                time.sleep(0.15)
                candidate = client.probe(timeout=0.6)
                if candidate is None:
                    continue
                if candidate.get("pid") != old_pid or str(candidate.get("started_at") or "") != old_started_at:
                    new_info = candidate
                    break

            self._set_backend_agent_attached(new_info is not None)
            status = self.get_agent_status()
            if new_info is None:
                return {
                    "ok": False,
                    "error": "后台 Agent 重启超时，请稍后刷新状态",
                    "data": status.get("data"),
                }
            return {
                "ok": True,
                "data": status.get("data"),
                "message": "后台 Agent 已重启",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def stop_agent(self, timeout: float = 4.0) -> dict[str, object]:
        """停止后台 Agent 并等待 IPC 释放。"""

        try:
            client = self._ipc_client()
            if client is None:
                return {"ok": False, "error": "桌面后端尚未初始化"}
            current = client.probe()
            if current is None:
                self._set_backend_agent_attached(False)
                status = self.get_agent_status()
                return {
                    "ok": True,
                    "data": status.get("data"),
                    "message": "后台 Agent 当前未运行",
                }
            resp = client.post_action("/ipc/shutdown", {}, timeout=_LOCAL_IPC_STATUS_TIMEOUT)
            if resp is None or not resp.get("ok"):
                return {
                    "ok": False,
                    "error": str((resp or {}).get("error") or "发送停止指令失败"),
                }
            deadline = time.monotonic() + max(0.3, float(timeout))
            while time.monotonic() < deadline:
                if client.probe(timeout=0.5) is None:
                    break
                time.sleep(0.1)
            self._set_backend_agent_attached(False)
            status = self.get_agent_status()
            return {
                "ok": True,
                "data": status.get("data"),
                "message": "后台 Agent 已停止",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def set_agent_startup(self, enabled: bool) -> dict[str, object]:
        """开启或关闭后台 Agent 的 Windows 开机静默自启。"""

        try:
            flag = "-Install" if bool(enabled) else "-Remove"
            parsed = _run_agent_startup_script(flag)
            installed = bool(parsed.get("installed", bool(enabled)))
            is_enabled = bool(parsed.get("enabled", installed))
            message = str(
                parsed.get("message")
                or ("已开启后台 Agent 开机静默自启" if enabled else "已关闭后台 Agent 开机静默自启")
            )
            return {
                "ok": True,
                "data": {
                    "supported": True,
                    "installed": installed,
                    "enabled": is_enabled,
                    "task_name": str(parsed.get("task_name") or "AutoGameAgent"),
                    "target": str(parsed.get("target") or ""),
                    "message": message,
                },
                "message": message,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_updates(self) -> dict[str, object]:
        """获取双游戏与 MAA 资源更新状态（优先 NAS 中枢，否则单机缓存）。"""

        try:
            data = self._updates.get_snapshot(self._backend.manager)
            return {"ok": True, "data": data}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def check_updates(self) -> dict[str, object]:
        """立即执行更新检查（中枢可达时同步上报并触发 NAS 检查，否则本机直连检查）。"""

        try:
            data = self._updates.check_now(self._backend.manager)
            mode_label = "已通过 NAS 中枢完成检查" if data.get("mode") == "hub" else "已完成本机检查"
            return {"ok": True, "data": data, "message": mode_label}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def ack_update(self, target: str) -> dict[str, object]:
        """标记指定更新目标已处理。"""

        try:
            data = self._updates.ack_target(self._backend.manager, target)
            return {"ok": True, "data": data, "message": "已标记为已更新"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_external_url(self, url: str) -> dict[str, object]:
        """使用系统默认浏览器打开安全的 HTTP/HTTPS 外部链接。"""

        try:
            clean = str(url or "").strip()
            parsed = urlparse(clean)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                raise ValueError("仅支持打开 http/https 链接")
            webbrowser.open(clean)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_server_chan_key(self) -> dict[str, object]:
        """仅在用户主动查看时返回已保存的 Server 酱 Key。"""

        try:
            key = self._backend.call(
                lambda: self._backend.manager.config.system.server_chan_key_value
            )
            return {"ok": True, "data": {"key": key}}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def run_task(self, task_name: str, allow_over_quota: bool = False) -> dict[str, object]:
        """从桌面手动启动指定任务；后台 Agent 存活时经本机 IPC 转发。"""

        try:
            client = self._ipc_client()
            if client is not None and client.ipc_file.is_file():
                ipc_resp = client.post_action(
                    "/ipc/run-task",
                    {
                        "task_name": task_name,
                        "allow_over_quota": bool(allow_over_quota),
                    },
                )
                if ipc_resp is not None:
                    self._set_backend_agent_attached(True)
                    normalized = self._normalize_ipc_response(
                        ipc_resp,
                        default_message="任务已启动",
                        extra_keys=("accepted",),
                    )
                    if normalized.get("ok") and "accepted" not in normalized:
                        normalized["accepted"] = True
                    return normalized
            accepted = self._backend.start_batch(
                "none",
                task_names=[task_name],
                allow_over_quota=bool(allow_over_quota),
                stop_processes=False,
                server_chan_enabled=False,
            )
            return {
                "ok": True,
                "accepted": accepted,
                "message": "任务已启动" if accepted else "已有任务正在运行",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def run_all_tasks(
        self,
        completion_action: str = "",
        stop_processes: bool | None = None,
        server_chan_enabled: bool | None = None,
    ) -> dict[str, object]:
        """启动批量任务并应用本次完成后动作；后台 Agent 存活时经本机 IPC 转发。"""

        try:
            action = str(completion_action or "")
            if action and action not in {"none", "sleep", "hibernate", "shutdown"}:
                raise ValueError("无效的完成后动作")
            stop_procs = bool(stop_processes) if stop_processes is not None else None
            server_chan = (
                bool(server_chan_enabled) if server_chan_enabled is not None else None
            )
            client = self._ipc_client()
            if client is not None and client.ipc_file.is_file():
                ipc_payload: dict[str, Any] = {"completion_action": action or None}
                if stop_procs is not None:
                    ipc_payload["stop_processes"] = stop_procs
                if server_chan is not None:
                    ipc_payload["server_chan_enabled"] = server_chan
                ipc_resp = client.post_action(
                    "/ipc/run-all",
                    ipc_payload,
                )
                if ipc_resp is not None:
                    self._set_backend_agent_attached(True)
                    normalized = self._normalize_ipc_response(
                        ipc_resp,
                        default_message="批量任务已启动",
                        extra_keys=("accepted",),
                    )
                    if normalized.get("ok") and "accepted" not in normalized:
                        normalized["accepted"] = True
                    return normalized
            eligible = self._backend.call(self._collect_eligible_tasks)
            if not eligible:
                return {
                    "ok": True,
                    "accepted": False,
                    "message": "今日没有剩余次数可运行",
                }
            accepted = self._backend.start_batch(
                action or None,
                stop_processes=stop_procs,
                server_chan_enabled=server_chan,
            )
            return {
                "ok": True,
                "accepted": accepted,
                "message": "批量任务已启动" if accepted else "批量任务正在运行",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _collect_eligible_tasks(self) -> list[str]:
        """在后台事件循环线程内安全筛选当前仍有额度的已启用任务。"""

        manager = self._backend.manager
        return [
            name
            for name in manager.config.ordered_task_names
            if manager.config.tasks[name].enabled and manager.should_run(name)
        ]

    def stop_all_tasks(self) -> dict[str, object]:
        """停止全部运行中的任务及其进程树；后台 Agent 存活时经本机 IPC 转发。"""

        try:
            client = self._ipc_client()
            if client is not None and client.ipc_file.is_file():
                ipc_resp = client.post_action("/ipc/stop-all", {})
                if ipc_resp is not None:
                    self._set_backend_agent_attached(True)
                    normalized = self._normalize_ipc_response(
                        ipc_resp,
                        default_message="已停止全部运行中的任务",
                        extra_keys=("stopped",),
                    )
                    if normalized.get("ok") and "stopped" not in normalized:
                        normalized["stopped"] = 0
                    return normalized
            stopped, _ = self._backend.submit(self._backend.stop_batch())
            return {
                "ok": True,
                "stopped": stopped,
                "message": f"已停止 {stopped} 个运行中的任务",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def stop_target_processes(self) -> dict[str, object]:
        """取消当前批次并关闭全部目标进程；后台 Agent 存活时经本机 IPC 转发。"""

        try:
            client = self._ipc_client()
            if client is not None and client.ipc_file.is_file():
                ipc_resp = client.post_action("/ipc/kill-processes", {})
                if ipc_resp is not None:
                    self._set_backend_agent_attached(True)
                    normalized = self._normalize_ipc_response(
                        ipc_resp,
                        default_message="目标进程已停止",
                        extra_keys=("stopped", "remaining"),
                    )
                    if normalized.get("ok"):
                        normalized.setdefault("stopped", 0)
                        normalized.setdefault("remaining", [])
                    return normalized
            stopped, remaining = self._backend.submit(self._backend.stop_batch(close_processes=True))
            message = f"已停止 {stopped} 个目标进程"
            if remaining:
                message += "；未能停止：" + "、".join(remaining)
            return {
                "ok": True,
                "stopped": stopped,
                "remaining": list(remaining),
                "message": message,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def cancel_power_action(self) -> dict[str, object]:
        """立即取消待执行的电源倒计时或系统关机计划；后台 Agent 存活时经本机 IPC 转发。"""

        try:
            client = self._ipc_client()
            if client is not None and client.ipc_file.is_file():
                ipc_resp = client.post_action("/ipc/cancel-power", {})
                if ipc_resp is not None:
                    self._set_backend_agent_attached(True)
                    normalized = self._normalize_ipc_response(
                        ipc_resp,
                        default_message="已取消待执行的电源动作",
                        extra_keys=("cancelled", "cancelled_batch", "cancelled_os"),
                    )
                    if normalized.get("ok"):
                        cancelled = bool(
                            normalized.get("cancelled")
                            or normalized.get("cancelled_batch")
                            or normalized.get("cancelled_os")
                        )
                        normalized.setdefault("cancelled", cancelled)
                        normalized.setdefault("cancelled_batch", False)
                        normalized.setdefault("cancelled_os", False)
                    return normalized
            cancelled_batch, cancelled_os = self._backend.submit(
                self._backend.cancel_power_action()
            )
            if cancelled_batch and cancelled_os:
                message = "已取消待执行的电源动作与系统关机倒计时"
            elif cancelled_os:
                message = "已取消系统关机倒计时"
            elif cancelled_batch:
                message = "已取消待执行的电源动作"
            else:
                message = "当前没有待执行的电源动作"
            return {
                "ok": True,
                "cancelled": bool(cancelled_batch or cancelled_os),
                "cancelled_batch": bool(cancelled_batch),
                "cancelled_os": bool(cancelled_os),
                "message": message,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_task_config(
        self,
        task_name: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        """保存页面提交的任务配置，并同步通知后台 Agent 重载。"""

        data = dict(payload or {})
        revision = data.pop("config_revision", None)
        result = self._execute(
            self._backend.manager.update_task_config,
            task_name,
            data,
            revision,
        )
        if result.get("ok"):
            self._notify_agent_reload_config()
        return result

    def update_task_order(self, order: list[str], config_revision: str | None = None) -> dict[str, object]:
        """保存首页任务顺序，并同步更新后端及后台 Agent 执行顺序。"""

        result = self._execute(
            self._backend.manager.update_task_order,
            list(order or []),
            config_revision,
        )
        if result.get("ok"):
            self._notify_agent_reload_config()
        return result

    def update_system_config(self, payload: dict[str, object]) -> dict[str, object]:
        """保存全局配置，并按页面约定处理 SendKey 及通知后台 Agent 重载。"""

        data = dict(payload or {})
        revision = data.pop("config_revision", None)
        clear_key = bool(data.pop("clear_server_chan_key", False))
        if clear_key:
            data["server_chan_key"] = ""
        elif not data.get("server_chan_key"):
            data.pop("server_chan_key", None)
        result = self._execute(
            self._backend.manager.update_system_config,
            data,
            revision,
        )
        if result.get("ok"):
            self._notify_agent_reload_config()
        return result

    def reload_config(self) -> dict[str, object]:
        """重新加载正式配置文件，并同步通知后台 Agent 重载。"""

        result = self._execute(self._backend.manager.reload_config)
        if result.get("ok"):
            self._notify_agent_reload_config()
        return result

    def get_recent_logs(self, limit: int = 100) -> dict[str, object]:
        """读取最近主日志的末尾内容。"""

        try:
            log_dir = self._backend.call(lambda: self._backend.manager.config.log_dir)
            return {
                "ok": True,
                "data": self._read_recent_logs(
                    log_dir,
                    limit,
                    since=self._log_session_started_at,
                ),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_recent_task_logs(self) -> dict[str, object]:
        """读取各任务最近一次运行的完整日志（未变更的日志文件直接命中缓存）。"""

        try:
            log_dir, task_names = self._backend.call(
                lambda: (
                    self._backend.manager.config.log_dir,
                    set(self._backend.manager.config.tasks),
                )
            )
            return {
                "ok": True,
                "data": self._read_recent_task_logs_cached(log_dir, task_names),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_logs_folder(self) -> dict[str, object]:
        """打开当前配置的日志目录。"""

        try:
            log_dir = self._backend.call(lambda: self._backend.manager.config.log_dir)
            log_dir.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(log_dir))  # type: ignore[attr-defined]
            elif os.name == "posix":
                subprocess.Popen(["xdg-open", str(log_dir)])  # noqa: S603
            else:
                raise RuntimeError("当前系统不支持打开日志文件夹")
            return {"ok": True, "message": "日志文件夹已打开"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pick_path(
        self,
        mode: str = "file",
        initial_path: str = "",
        file_types: list[str] | None = None,
    ) -> dict[str, object]:
        """调用系统原生文件或目录选择框，返回用户选中的路径。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            import webview

            normalized_mode = str(mode or "file").strip().lower()
            if normalized_mode not in {"file", "folder"}:
                raise ValueError("无效的路径选择模式")
            dialog_enum = getattr(webview, "FileDialog", None)
            if dialog_enum is not None:
                dialog_type = (
                    dialog_enum.FOLDER
                    if normalized_mode == "folder"
                    else dialog_enum.OPEN
                )
            else:
                dialog_type = (
                    webview.FOLDER_DIALOG
                    if normalized_mode == "folder"
                    else webview.OPEN_DIALOG
                )

            directory = ""
            raw_initial = str(initial_path or "").strip()
            if raw_initial:
                candidate = Path(raw_initial)
                if candidate.is_dir():
                    directory = str(candidate)
                elif candidate.parent.is_dir():
                    directory = str(candidate.parent)

            kwargs: dict[str, Any] = {
                "directory": directory,
                "allow_multiple": False,
            }
            if normalized_mode == "file" and file_types:
                kwargs["file_types"] = tuple(str(item) for item in file_types)

            selection = self._window.create_file_dialog(dialog_type, **kwargs)
            chosen = ""
            if isinstance(selection, str):
                chosen = selection
            elif selection:
                chosen = str(selection[0])
            return {"ok": True, "data": {"path": chosen}}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_window_size(self) -> dict[str, object]:
        """返回当前窗口尺寸，供无边框缩放热区使用。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            return {
                "ok": True,
                "width": int(self._window.width),
                "height": int(self._window.height),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def resize_window(self, width: int, height: int, edge: str) -> dict[str, object]:
        """按页面边缘拖拽结果调整无边框窗口尺寸。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            from webview.window import FixPoint

            direction = str(edge or "se").lower()
            if direction not in {"n", "e", "s", "w", "ne", "se", "sw", "nw"}:
                raise ValueError("无效的窗口缩放方向")
            min_width, min_height = self._window.min_size
            target_width = max(int(width), int(min_width))
            target_height = max(int(height), int(min_height))
            fix_point = FixPoint.SOUTH if "n" in direction else FixPoint.NORTH
            fix_point |= FixPoint.EAST if "w" in direction else FixPoint.WEST
            self._window.resize(target_width, target_height, fix_point)
            return {
                "ok": True,
                "width": target_width,
                "height": target_height,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _execute(self, function: Any, *args: object) -> dict[str, object]:
        """统一执行同步操作并转换错误。"""

        try:
            return {"ok": True, "data": self._backend.call(function, *args)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _window_action(self, action: str) -> dict[str, object]:
        """执行一个自绘标题栏所需的窗口动作。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            getattr(self._window, action)()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _read_recent_task_logs_cached(
        self,
        log_dir: Path,
        task_names: set[str],
    ) -> list[str]:
        files = sorted(
            path
            for path in log_dir.glob("*.log")
            if not path.name.startswith("notify-")
        )
        existing_set = set(files)
        for stale in list(self._task_log_cache):
            if stale not in existing_set:
                del self._task_log_cache[stale]

        parsed_files: list[list[tuple[str, str, str]]] = []
        for path in files:
            try:
                stat = path.stat()
            except OSError:
                continue
            cached = self._task_log_cache.get(path)
            if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                parsed_files.append(cached[2])
                continue
            entries: list[tuple[str, str, str]] = []
            try:
                raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in raw_lines:
                parts = line.split(" | ", 3)
                if len(parts) != 4:
                    continue
                component = parts[2].strip()
                if component != "autogame":
                    entries.append((component, parts[3], line))
            self._task_log_cache[path] = (stat.st_mtime_ns, stat.st_size, entries)
            parsed_files.append(entries)

        return self._assemble_latest_task_runs(parsed_files, task_names)

    @staticmethod
    def _assemble_latest_task_runs(
        parsed_files: list[list[tuple[str, str, str]]],
        task_names: set[str],
    ) -> list[str]:
        latest_runs: dict[str, list[str]] = {}
        fallback_lines: dict[str, str] = {}
        active_runs: set[str] = set()

        for entries in parsed_files:
            for component, message, line in entries:
                if component not in task_names:
                    continue
                if message.startswith(_RUN_START_PREFIXES):
                    latest_runs[component] = [line]
                    active_runs.add(component)
                elif component in active_runs:
                    latest_runs[component].append(line)
                    if message.startswith(_RUN_END_PREFIXES):
                        active_runs.remove(component)
                elif component not in latest_runs:
                    fallback_lines[component] = line

        lines: list[str] = []
        for task_name in sorted(task_names):
            task_logs = latest_runs.get(task_name)
            if not task_logs and task_name in fallback_lines:
                task_logs = [fallback_lines[task_name]]
            lines.extend(task_logs or [])
        return lines

    @staticmethod
    def _read_recent_logs(
        log_dir: Path,
        limit: int,
        since: datetime | None = None,
    ) -> list[str]:
        """读取最近一个主日志文件。"""

        files = sorted(
            (
                path
                for path in log_dir.glob("*.log")
                if not path.name.startswith("notify-")
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if not files:
            return []
        lines = files[0].read_text(
            encoding="utf-8",
            errors="replace",
        ).splitlines()
        if since is not None:
            current_lines: list[str] = []
            for line in lines:
                try:
                    timestamp = datetime.fromisoformat(line.split(" | ", 1)[0])
                except (ValueError, IndexError):
                    continue
                if timestamp >= since:
                    current_lines.append(line)
            lines = current_lines
        return lines[-max(1, min(int(limit), 1000)) :]

    @staticmethod
    def _read_recent_task_logs(log_dir: Path, task_names: set[str]) -> list[str]:
        """跨日志文件收集每个任务最近一次运行的完整日志。"""

        files = sorted(
            path
            for path in log_dir.glob("*.log")
            if not path.name.startswith("notify-")
        )
        parsed_files: list[list[tuple[str, str, str]]] = []
        for path in files:
            entries: list[tuple[str, str, str]] = []
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split(" | ", 3)
                if len(parts) == 4:
                    entries.append((parts[2].strip(), parts[3], line))
            parsed_files.append(entries)
        return DesktopBridge._assemble_latest_task_runs(parsed_files, task_names)
