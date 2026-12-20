"""AutoGame NAS 中枢的多线程 HTTP JSON API 与静态网页托管（纯标准库）。"""

from __future__ import annotations

import json
import logging
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from wol.service import WolService
from wol.shadow_store import RevisionConflictError
from wol.store import DEFAULT_LISTEN_PORT


STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB，兼容单张压缩截图上传

logger = logging.getLogger("autogame.wol")


def _first_query(query_map: dict[str, list[str]], key: str, default: str = "") -> str:
    values = query_map.get(key)
    if not values:
        return default
    return str(values[0] or "").strip() or default


def create_http_server(
    service: WolService,
    host: str = "0.0.0.0",
    port: int = DEFAULT_LISTEN_PORT,
) -> ThreadingHTTPServer:
    """构建带网页前端和完整中枢 JSON API 的多线程 HTTP 服务。"""

    class WolRequestHandler(BaseHTTPRequestHandler):
        server_version = "AutoGameHub/2.0"

        def log_message(self, format: str, *args: object) -> None:
            logger.info("%s - %s", self.address_string(), format % args)

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            if path == "/api/health":
                bound_port = int(self.server.server_address[1])
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "service": "autogame-hub",
                        "port": bound_port,
                        "auth_required": bool(service.token),
                        "now": service.now().isoformat(timespec="seconds"),
                    },
                )
                return

            if path.startswith("/api/"):
                if not self._require_auth():
                    return
                try:
                    if path == "/api/config":
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": service.get_snapshot()})
                    elif path == "/api/dashboard":
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": service.get_dashboard()})
                    elif path == "/api/logs":
                        task = _first_query(query, "task", "all")
                        level = _first_query(query, "level", "ALL")
                        raw_limit = _first_query(query, "limit", "200")
                        try:
                            limit = int(raw_limit)
                        except ValueError as exc:
                            raise ValueError("limit 必须是整数") from exc
                        self._send_json(
                            HTTPStatus.OK,
                            {"ok": True, "data": service.get_logs(task=task, level=level, limit=limit)},
                        )
                    elif path == "/api/screenshot":
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": service.get_screenshot()})
                    elif path == "/api/shadow":
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": service.get_shadow()})
                    elif path == "/api/updates":
                        raw_tail = _first_query(query, "tail", "100")
                        try:
                            tail = int(raw_tail)
                        except ValueError as exc:
                            raise ValueError("tail 必须是整数") from exc
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": service.get_updates(tail=tail)})
                    else:
                        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "接口不存在"})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            self._serve_static(path)

        def do_POST(self) -> None:
            self._handle_write_request("POST")

        def do_PUT(self) -> None:
            self._handle_write_request("PUT")

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path != "/api/shadow/pending":
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "接口不存在"})
                return
            if not self._require_auth():
                return
            try:
                scope = _first_query(query, "scope", "all")
                data = service.clear_shadow_pending(scope)
                self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "已清除待同步配置"})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

        def _handle_write_request(self, method: str) -> None:
            path = urlparse(self.path).path
            post_routes = {
                "/api/config",
                "/api/schedule",
                "/api/wake",
                "/api/event",
                "/api/probe",
                "/api/wake-and-run",
                "/api/control",
                "/api/shadow/report",
                "/api/updates/check",
                "/api/updates/ack",
                "/api/agent/heartbeat",
                "/api/agent/poll",
                "/api/agent/ack",
                "/api/agent/screenshot",
            }
            put_routes = {
                "/api/config",
                "/api/schedule",
                "/api/shadow/autogame",
                "/api/shadow/script",
            }
            allowed = post_routes if method == "POST" else put_routes
            if path not in allowed:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "接口不存在"})
                return
            if not self._require_auth():
                return

            allow_empty_paths = {
                "/api/wake",
                "/api/probe",
                "/api/wake-and-run",
                "/api/updates/check",
                "/api/agent/poll",
            }
            try:
                payload = self._read_json_body(allow_empty=(path in allow_empty_paths))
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
                elif path == "/api/wake":
                    data = service.trigger_wake(payload, trigger="manual")
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "WOL 魔术包已发送"})
                elif path == "/api/wake-and-run":
                    data = service.wake_and_run(payload)
                    msg = "已派发执行指令" if not data.get("woke") else "已发送唤醒包并挂入待执行指令"
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": msg})
                elif path == "/api/control":
                    data = service.enqueue_control(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "控制指令已入队"})
                elif path == "/api/shadow/report":
                    data = service.handle_shadow_report(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "配置与版本已上报"})
                elif path == "/api/shadow/autogame":
                    data = service.update_shadow_autogame(payload)
                    msg = "游伴配置已下发至 PC" if data.get("dispatched_immediately") else "游伴配置已暂存，待 PC 上线自动同步"
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": msg})
                elif path == "/api/shadow/script":
                    data = service.update_shadow_script(payload)
                    msg = "脚本配置已下发至 PC" if data.get("dispatched_immediately") else "脚本配置已暂存，待 PC 上线自动同步"
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": msg})
                elif path == "/api/updates/check":
                    data = service.check_updates_now()
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "更新雷达巡检完成"})
                elif path == "/api/updates/ack":
                    data = service.ack_update(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "已确认更新提醒"})
                elif path == "/api/agent/heartbeat":
                    data = service.handle_agent_heartbeat(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "心跳已接收"})
                elif path == "/api/agent/poll":
                    data = service.poll_agent(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "轮询完成"})
                elif path == "/api/agent/ack":
                    data = service.handle_agent_ack(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "回执已处理"})
                elif path == "/api/agent/screenshot":
                    data = service.handle_agent_screenshot(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": data, "message": "截图已更新"})
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "接口不存在"})
            except RevisionConflictError as exc:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "ok": False,
                        "error": str(exc),
                        "scope": exc.scope,
                        "current_revision": exc.current_revision,
                    },
                )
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
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-WOL-Token, Authorization")

        def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(status)
                self._send_cors_headers()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(encoded)
            except (BrokenPipeError, ConnectionResetError):
                pass

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    return ReusableThreadingHTTPServer((host, port), WolRequestHandler)
