"""Ultra-lightweight Windows interactive-session HTTP Agent.

Runs at Windows user logon (Session 1) so GUI apps (MAA/MaaEnd) and
GetLastInputInfo work natively. Receives authenticated commands from Hub,
performs preflight sync (git pull / external config), and spawns a clean
main.py subprocess so updated code & config take effect immediately.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from core.common import Config
from core.idle import IdleMonitor
from core.logger import configure_logging, mlog
from core.notify import Notifier
from core.preflight import run_preflight_sync


class AgentController:
    """Manages active execution session subprocess and preflight sync."""

    def __init__(
        self,
        config: Config,
        *,
        idle_monitor: IdleMonitor | None = None,
    ) -> None:
        self.config = config
        self.idle_monitor = idle_monitor or IdleMonitor()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[Any] | None = None
        self._active_session: dict[str, Any] | None = None
        self._last_session: dict[str, Any] | None = None

    @property
    def api_token(self) -> str:
        return self.config.agent.api_token.strip()

    def verify_token(self, auth_header: str | None) -> bool:
        expected = self.api_token
        if not expected:
            return True
        if not auth_header or not auth_header.startswith("Bearer "):
            return False
        provided = auth_header[len("Bearer ") :].strip()
        return hmac.compare_digest(provided, expected)

    def _is_busy_unlocked(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        return self._active_session is not None

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            busy = self._is_busy_unlocked()
            active = dict(self._active_session) if self._active_session else None
            last = dict(self._last_session) if self._last_session else None

        idle_seconds: float | None = None
        uptime_seconds: float | None = None
        if self.idle_monitor.backend.supported:
            try:
                idle_seconds = round(self.idle_monitor.get_idle_seconds(), 1)
                uptime_seconds = round(self.idle_monitor.get_uptime_seconds(), 1)
            except Exception as e:
                mlog.warning(f"[agent] 查询空闲时间失败: {e}")

        return {
            "status": "ok",
            "busy": busy,
            "idle_supported": self.idle_monitor.backend.supported,
            "idle_seconds": idle_seconds,
            "uptime_seconds": uptime_seconds,
            "active_session": active,
            "last_session": last,
        }

    def _build_main_command(self, params: dict[str, Any]) -> list[str]:
        uv_bin = shutil.which("uv")
        if uv_bin:
            cmd = [uv_bin, "run", "python", "main.py", "--no-sync"]
        else:
            cmd = [sys.executable, str(self.config.root / "main.py"), "--no-sync"]

        source = str(params.get("source") or "hub_wol")
        if source not in ("manual", "hub_wol", "hub_online", "hub_online_approved"):
            source = "hub_online"
        cmd.extend(["--source", source])

        # 仅当显式要求 auto_shutdown 且来源为 hub_wol 时允许自动关机
        if bool(params.get("auto_shutdown", False)) and source == "hub_wol":
            cmd.append("--auto-shutdown")

        tasks = params.get("tasks")
        if isinstance(tasks, list) and tasks:
            cmd.extend(["--tasks", ",".join(str(t) for t in tasks)])
        elif isinstance(tasks, str) and tasks.strip():
            cmd.extend(["--tasks", tasks.strip()])

        if bool(params.get("force", False)):
            cmd.append("--force")

        if bool(params.get("skip_idle_wait", False)):
            cmd.append("--no-idle-wait")

        if self.config.cfg_path != self.config.root / "config.yaml":
            cmd.extend(["--config", str(self.config.cfg_path)])

        return cmd

    def start_run(self, params: dict[str, Any]) -> tuple[bool, int, dict[str, Any]]:
        with self._lock:
            if self._is_busy_unlocked():
                return (
                    False,
                    HTTPStatus.CONFLICT,
                    {
                        "status": "busy",
                        "message": "已有执行会话运行中",
                        "active_session": self._active_session,
                    },
                )
            session_id = uuid.uuid4().hex[:12]
            session_info: dict[str, Any] = {
                "session_id": session_id,
                "job_name": params.get("job_name", ""),
                "source": params.get("source", "hub_wol"),
                "auto_shutdown": bool(params.get("auto_shutdown", False))
                and params.get("source", "hub_wol") == "hub_wol",
                "started_at": datetime.now(tz=timezone.utc).isoformat(),
                "phase": "syncing",
            }
            self._active_session = session_info

        worker = threading.Thread(
            target=self._run_worker,
            args=(session_id, dict(params)),
            daemon=True,
            name=f"autogame-session-{session_id}",
        )
        worker.start()

        return (
            True,
            HTTPStatus.ACCEPTED,
            {
                "status": "accepted",
                "session_id": session_id,
                "auto_shutdown": session_info["auto_shutdown"],
            },
        )

    def _run_worker(self, session_id: str, params: dict[str, Any]) -> None:
        exit_code: int | None = None
        note = ""
        try:
            # 1. 先加载最新配置并执行同步，确保后续子进程加载最新代码与配置
            fresh_cfg = Config.load(cfg_path=self.config.cfg_path)
            if fresh_cfg.sync.enabled:
                mlog.info(f"[agent:{session_id}] 启动前执行配置/代码同步...")
                sync_res = run_preflight_sync(
                    fresh_cfg.sync, fresh_cfg.root, fresh_cfg.cfg_path
                )
                note = sync_res.message
                if not sync_res.ok and fresh_cfg.sync.fail_behavior == "fuse":
                    mlog.error(f"[agent:{session_id}] 同步失败触发熔断: {sync_res.message}")
                    Notifier.from_config(fresh_cfg.resolved_notify_config()).send_alert(
                        "⚠️ AutoGame PC 同步失败（已熔断）",
                        f"会话: {session_id}\n原因: {sync_res.message}\n已中止启动且不会关机。",
                        level="error",
                    )
                    exit_code = 2
                    return
                self.config = Config.load(cfg_path=self.config.cfg_path)

            cmd = self._build_main_command(params)
            mlog.info(f"[agent:{session_id}] 启动执行子进程: {' '.join(cmd)}")
            proc = subprocess.Popen(cmd, cwd=str(self.config.root))
            with self._lock:
                self._proc = proc
                if self._active_session:
                    self._active_session["phase"] = "running"
                    self._active_session["pid"] = proc.pid

            exit_code = proc.wait()
            mlog.info(f"[agent:{session_id}] 执行子进程结束，退出码={exit_code}")
        except Exception as e:
            mlog.error(f"[agent:{session_id}] 启动执行会话异常: {e}", exc_info=True)
            note = f"启动异常: {e}"
            exit_code = 1
        finally:
            finished_at = datetime.now(tz=timezone.utc).isoformat()
            with self._lock:
                finished = dict(self._active_session or {"session_id": session_id})
                finished["finished_at"] = finished_at
                finished["exit_code"] = exit_code
                finished["phase"] = "finished"
                if note:
                    finished["note"] = note
                self._last_session = finished
                self._active_session = None
                self._proc = None

    def cancel_active(self) -> tuple[bool, str]:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return False, "当前无运行中的任务会话"
        try:
            proc.terminate()
            if platform.system() == "Windows":
                os.system("shutdown /a")
            mlog.warning("[agent] 收到取消指令，已终止当前任务会话并尝试撤回关机")
            return True, "已发送终止指令"
        except Exception as e:
            return False, f"终止失败: {e}"


def create_agent_server(
    controller: AgentController,
    *,
    host: str | None = None,
    port: int | None = None,
) -> ThreadingHTTPServer:
    bind_host = host if host is not None else controller.config.agent.host
    bind_port = port if port is not None else controller.config.agent.port

    class AgentRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            mlog.debug(f"[agent-http] {self.address_string()} - {format % args}")

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _require_auth(self) -> bool:
            if not controller.verify_token(self.headers.get("Authorization")):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"status": "error", "message": "未授权：Bearer Token 无效或缺失"},
                )
                return False
            return True

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._send_json(HTTPStatus.OK, {"status": "ok"})
                return
            if path == "/status":
                if not self._require_auth():
                    return
                self._send_json(HTTPStatus.OK, controller.get_status())
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"status": "error", "message": "Not Found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if not self._require_auth():
                return
            if path == "/run":
                payload = self._read_json_body()
                _, code, resp = controller.start_run(payload)
                self._send_json(code, resp)
                return
            if path == "/cancel":
                ok, msg = controller.cancel_active()
                self._send_json(
                    HTTPStatus.OK if ok else HTTPStatus.CONFLICT,
                    {"status": "ok" if ok else "noop", "message": msg},
                )
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"status": "error", "message": "Not Found"})

    return ThreadingHTTPServer((bind_host, bind_port), AgentRequestHandler)


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="autogame-agent",
        description="AutoGame Windows 交互桌面常驻触发代理",
    )
    parser.add_argument("--config", default=None, help="PC 配置文件路径（默认 config.yaml）")
    parser.add_argument("--host", default=None, help="监听地址（覆盖 config.yaml）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（覆盖 config.yaml）")
    args = parser.parse_args(argv)

    config = Config.load(cfg_path=args.config)
    configure_logging(config.log_dir, level=config.system.log_level, show_header=False)

    controller = AgentController(config)
    if not controller.api_token:
        mlog.warning("[agent] 未配置 agent.api_token（AUTOGAME_API_TOKEN），强烈建议在 .env 中设置鉴权密钥！")

    server = create_agent_server(controller, host=args.host, port=args.port)
    host, port = server.server_address[:2]
    mlog.info(f"[agent] AutoGame PC Agent 已启动，监听 http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        mlog.info("[agent] 收到退出信号，正在关闭...")
    finally:
        server.server_close()


if __name__ == "__main__":
    cli()
