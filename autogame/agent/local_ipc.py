"""PC 后台 Agent 与桌面端本机回环协同接口（127.0.0.1 + X-Agent-Token）。"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil
import requests


DEFAULT_IPC_FILENAME = "agent-ipc.json"
MAX_IPC_BODY_BYTES = 512 * 1024


def default_ipc_file(data_dir: Path) -> Path:
    """返回 data/agent-ipc.json 路径。"""

    return data_dir / DEFAULT_IPC_FILENAME


def read_ipc_info(ipc_file: Path) -> dict[str, Any] | None:
    """读取本机 IPC 发现文件；不存在或损坏时返回 None。"""

    if not ipc_file.is_file():
        return None
    try:
        data = json.loads(ipc_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        pid = int(data["pid"])
        port = int(data["port"])
        token = str(data["token"]).strip()
    except (KeyError, TypeError, ValueError):
        return None
    if pid <= 0 or not (1 <= port <= 65535) or not token:
        return None
    return {
        "pid": pid,
        "port": port,
        "token": token,
        "started_at": str(data.get("started_at") or ""),
    }


class LocalIpcClient:
    """供桌面端与测试连接本机后台 Agent 的轻量回环客户端。"""

    def __init__(self, port: int, token: str, *, pid: int = 0, timeout: float = 5.0) -> None:
        self.port = int(port)
        self.token = str(token)
        self.pid = int(pid)
        self.timeout = float(timeout)
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._session = requests.Session()
        # 本机回环通信强制绕过系统/环境变量代理，防止 VPN/代理软件劫持 127.0.0.1
        self._session.trust_env = False

    def close(self) -> None:
        self._session.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "X-Agent-Token": self.token,
        }

    def request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        resp = self._session.request(
            method,
            f"{self.base_url}{path}",
            json=dict(payload) if payload is not None else None,
            headers=self._headers(),
            timeout=timeout if timeout is not None else self.timeout,
        )
        try:
            body = resp.json()
        except ValueError:
            body = {"ok": False, "error": f"HTTP {resp.status_code}"}
        if not isinstance(body, dict):
            return {"ok": False, "error": "本机 Agent 返回格式无效"}
        return body

    def health(self, timeout: float = 1.5) -> dict[str, Any]:
        return self.request("GET", "/ipc/health", timeout=timeout)

    def get_status(self) -> dict[str, Any]:
        return self.request("GET", "/ipc/status")

    def run_all(
        self,
        *,
        completion_action: str | None = None,
        stop_processes: bool | None = None,
        server_chan_enabled: bool | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if completion_action is not None:
            payload["completion_action"] = completion_action
        if stop_processes is not None:
            payload["stop_processes"] = stop_processes
        if server_chan_enabled is not None:
            payload["server_chan_enabled"] = server_chan_enabled
        return self.request("POST", "/ipc/run-all", payload)

    def run_task(self, task_name: str, *, allow_over_quota: bool = False) -> dict[str, Any]:
        return self.request(
            "POST",
            "/ipc/run-task",
            {"task_name": task_name, "allow_over_quota": bool(allow_over_quota)},
        )

    def stop_task(self, task_name: str) -> dict[str, Any]:
        return self.request("POST", "/ipc/stop-task", {"task_name": task_name})

    def stop_all(self) -> dict[str, Any]:
        return self.request("POST", "/ipc/stop-all", {})

    def kill_processes(self) -> dict[str, Any]:
        return self.request("POST", "/ipc/kill-processes", {})

    def cancel_power(self) -> dict[str, Any]:
        return self.request("POST", "/ipc/cancel-power", {})

    def reload_config(self) -> dict[str, Any]:
        return self.request("POST", "/ipc/reload-config", {})

    def shutdown(self) -> dict[str, Any]:
        return self.request("POST", "/ipc/shutdown", {})

    def restart(self) -> dict[str, Any]:
        return self.request("POST", "/ipc/restart", {})

    def update_task_config(
        self,
        task_name: str,
        patch: Mapping[str, Any],
        *,
        config_revision: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"task_name": task_name, "patch": dict(patch)}
        if config_revision:
            payload["config_revision"] = config_revision
        return self.request("POST", "/ipc/config/task", payload)

    def update_system_config(
        self,
        patch: Mapping[str, Any],
        *,
        config_revision: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"patch": dict(patch)}
        if config_revision:
            payload["config_revision"] = config_revision
        return self.request("POST", "/ipc/config/system", payload)

    def update_task_order(
        self,
        order: list[str],
        *,
        config_revision: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"order": list(order)}
        if config_revision:
            payload["config_revision"] = config_revision
        return self.request("POST", "/ipc/config/order", payload)


def probe_local_agent(
    ipc_file: Path,
    *,
    timeout: float = 1.5,
) -> LocalIpcClient | None:
    """探测本机后台 Agent 是否存活且可通信，存活时返回可用客户端。"""

    info = read_ipc_info(ipc_file)
    if info is None:
        return None
    if not psutil.pid_exists(info["pid"]):
        return None
    client = LocalIpcClient(info["port"], info["token"], pid=info["pid"], timeout=timeout)
    try:
        result = client.health(timeout=timeout)
    except requests.RequestException:
        client.close()
        return None
    if result.get("ok"):
        return client
    client.close()
    return None


IpcDispatchFn = Callable[[str, str, dict[str, Any]], dict[str, Any]]


class LocalIpcServer:
    """仅监听 127.0.0.1:<随机端口> 的轻量本机 IPC HTTP 服务。"""

    def __init__(
        self,
        ipc_file: Path,
        dispatcher: IpcDispatchFn,
        *,
        token: str | None = None,
    ) -> None:
        self.ipc_file = Path(ipc_file)
        self._dispatcher = dispatcher
        self.token = token or secrets.token_urlsafe(32)
        self.port = 0
        self.started_at = ""
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> dict[str, Any]:
        """启动本地回环 HTTP 监听并原子写入 agent-ipc.json。"""

        token_expected = self.token
        dispatcher = self._dispatcher

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    return

            def _is_authorized(self) -> bool:
                provided = str(self.headers.get("X-Agent-Token") or "").strip()
                if not provided:
                    auth = str(self.headers.get("Authorization") or "").strip()
                    if auth.lower().startswith("bearer "):
                        provided = auth[7:].strip()
                return bool(provided) and hmac.compare_digest(provided, token_expected)

            def _read_body(self) -> dict[str, Any]:
                raw_len = self.headers.get("Content-Length")
                if not raw_len:
                    return {}
                try:
                    length = int(raw_len)
                except ValueError as exc:
                    raise ValueError("Content-Length 无效") from exc
                if length < 0 or length > MAX_IPC_BODY_BYTES:
                    raise ValueError("请求体超过限制")
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("请求体必须为 JSON 对象")
                return parsed

            def _handle(self, method: str) -> None:
                if not self._is_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "无效的 X-Agent-Token"})
                    return
                path = self.path.split("?", 1)[0]
                try:
                    body = self._read_body() if method == "POST" else {}
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                try:
                    result = dispatcher(method, path, body)
                except KeyError:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"未知接口：{path}"})
                    return
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                    return

                status = HTTPStatus.OK if result.get("ok", False) else int(result.pop("_status", HTTPStatus.BAD_REQUEST))
                self._send_json(status, result)

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self.started_at = datetime.now(tz=timezone.utc).isoformat()

        self._write_ipc_file()
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="autogame-agent-ipc",
            daemon=True,
        )
        self._thread.start()
        return {
            "pid": os.getpid(),
            "port": self.port,
            "token": self.token,
            "started_at": self.started_at,
        }

    def stop(self) -> None:
        """关闭本机 IPC 监听并安全清理 agent-ipc.json。"""

        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except OSError:
                pass
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        self._cleanup_ipc_file()

    def _write_ipc_file(self) -> None:
        self.ipc_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "pid": os.getpid(),
            "port": self.port,
            "token": self.token,
            "started_at": self.started_at,
        }
        tmp = self.ipc_file.with_name(f".{self.ipc_file.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.ipc_file)

    def _cleanup_ipc_file(self) -> None:
        info = read_ipc_info(self.ipc_file)
        if info is None or (info["pid"] == os.getpid() and info["port"] == self.port):
            try:
                if self.ipc_file.exists():
                    self.ipc_file.unlink()
            except OSError:
                pass
