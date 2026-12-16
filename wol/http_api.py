"""WOL 服务的多线程 HTTP JSON API 与静态网页托管。"""

from __future__ import annotations

import json
import logging
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from wol.service import WolService


STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_REQUEST_BODY_BYTES = 64 * 1024

logger = logging.getLogger("autogame.wol")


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
