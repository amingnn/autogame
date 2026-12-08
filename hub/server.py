"""Lightweight stdlib HTTP server for Hub Web Console, healthcheck & mobile confirmation."""

from __future__ import annotations

import hmac
import html
import json
import logging
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from hub.scheduler import HubScheduler, PendingDecision

hlog = logging.getLogger("AutoGameHub")

_WEB_DIR = Path(__file__).resolve().parent / "web"
_STATIC_ASSETS: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/assets/style.css": ("style.css", "text/css; charset=utf-8"),
    "/assets/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _render_html_page(title: str, body_html: str) -> bytes:
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)}</title>
  <link rel="stylesheet" href="/assets/style.css" />
  <style>
    .confirm-shell {{ max-width: 460px; margin: 44px auto; padding: 0 16px; }}
    .confirm-meta {{
      background: var(--bg-subtle); border: 1px solid var(--border-hairline);
      border-radius: var(--radius-md); padding: 13px 15px;
      font-size: 13.5px; line-height: 1.75; color: var(--ink-secondary); margin: 14px 0;
    }}
    .confirm-actions {{ display: flex; flex-direction: column; gap: 10px; margin-top: 16px; }}
    .confirm-actions button {{ width: 100%; padding: 11px 14px; }}
    .confirm-foot {{ margin-top: 16px; font-size: 13px; text-align: center; }}
    .confirm-foot a {{ color: var(--accent-primary); text-decoration: none; font-weight: 600; }}
  </style>
</head>
<body>
  <main class="confirm-shell">
    <section class="surface">
      {body_html}
      <div class="confirm-foot"><a href="/">打开中枢完整控制台 →</a></div>
    </section>
  </main>
</body>
</html>"""
    return page.encode("utf-8")


def _render_decision_card(dec: PendingDecision, token: str, pc_name: str) -> bytes:
    idle_text = f"{dec.pc_idle_seconds:.0f} 秒" if dec.pc_idle_seconds is not None else "未知"
    safe_job = html.escape(dec.job_name)
    safe_pc = html.escape(pc_name)
    safe_detail = html.escape(dec.probe_detail or "在线")
    safe_exp = html.escape(dec.expires_at[:19].replace("T", " "))
    safe_token = html.escape(token)
    safe_id = html.escape(dec.decision_id)

    if dec.status != "pending":
        body = (
            f'<span class="badge badge-neutral">状态: {html.escape(dec.status)}</span>'
            f"<h1 style='font-size:19px;margin:10px 0 8px;'>任务 [{safe_job}] 已处理</h1>"
            f'<div class="confirm-meta">'
            f"处理结果：{html.escape(dec.result_message or dec.status)}<br/>"
            f"处理时间：{html.escape(dec.resolved_at[:19].replace('T', ' '))}"
            f"</div>"
        )
        return _render_html_page(f"AutoGame - {dec.job_name}", body)

    body = f"""
    <span class="badge badge-warn">电脑在线确认 · {safe_pc}</span>
    <h1 style="font-size:19px;margin:10px 0 8px;">是否执行任务 [{safe_job}]？</h1>
    <div class="confirm-meta">
      <div>探测状态：{safe_detail}</div>
      <div>键鼠空闲：{idle_text}</div>
      <div>有效截止：{safe_exp}</div>
    </div>
    <p style="font-size:13px;color:var(--ink-secondary);margin:0;">
      安全保证：当前为人工开机状态，无论选择哪种执行方式，任务完成后都<strong>绝不关机</strong>。
    </p>
    <div class="confirm-actions">
      <form method="POST" action="/confirm/{safe_id}">
        <input type="hidden" name="token" value="{safe_token}" />
        <input type="hidden" name="action" value="run_now" />
        <button class="btn-primary" type="submit">立即执行（跑完不关机）</button>
      </form>
      <form method="POST" action="/confirm/{safe_id}">
        <input type="hidden" name="token" value="{safe_token}" />
        <input type="hidden" name="action" value="run_when_idle" />
        <button class="btn-teal" type="submit">等空闲后执行（跑完不关机）</button>
      </form>
      <form method="POST" action="/confirm/{safe_id}">
        <input type="hidden" name="token" value="{safe_token}" />
        <input type="hidden" name="action" value="skip" />
        <button class="btn-ghost" type="submit">跳过本次</button>
      </form>
    </div>
    """
    return _render_html_page(f"AutoGame 确认 - {dec.job_name}", body)


def create_hub_server(
    scheduler: HubScheduler,
    *,
    host: str | None = None,
    port: int | None = None,
) -> ThreadingHTTPServer:
    bind_host = host if host is not None else scheduler.config.server.host
    bind_port = port if port is not None else scheduler.config.server.port

    class HubRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            hlog.debug(f"[hub-http] {self.address_string()} - {format % args}")

        def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(code, body, "application/json; charset=utf-8")

        def _send_html(self, code: int, body: bytes) -> None:
            self._send_bytes(code, body, "text/html; charset=utf-8")

        def _is_bearer_authorized(self) -> bool:
            expected = scheduler.config.server.api_token.strip()
            if not expected:
                return True
            auth = self.headers.get("Authorization") or ""
            if not auth.startswith("Bearer "):
                return False
            return hmac.compare_digest(auth[len("Bearer ") :].strip(), expected)

        def _wants_json(self) -> bool:
            accept = self.headers.get("Accept") or ""
            ctype = self.headers.get("Content-Type") or ""
            return "application/json" in accept or "application/json" in ctype

        def _read_body_params(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="ignore")
            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype:
                try:
                    data = json.loads(raw)
                    return data if isinstance(data, dict) else {}
                except Exception:
                    return {}
            parsed = urllib.parse.parse_qs(raw, keep_blank_values=False)
            return {k: v[0] for k, v in parsed.items() if v}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = {
                k: v[0]
                for k, v in urllib.parse.parse_qs(parsed.query).items()
                if v
            }

            # Web 控制台静态页面与资源
            if path in _STATIC_ASSETS:
                filename, mime = _STATIC_ASSETS[path]
                asset_path = _WEB_DIR / filename
                if asset_path.is_file():
                    self._send_bytes(HTTPStatus.OK, asset_path.read_bytes(), mime)
                    return

            if path == "/health":
                pending = len(scheduler.list_decisions(only_pending=True))
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "pending_decisions": pending,
                        "auth_required": bool(scheduler.config.server.api_token.strip()),
                    },
                )
                return

            # 只读确认页面：防止微信/Telegram 链接预览 GET 误触发任务
            if path.startswith("/confirm/"):
                decision_id = path[len("/confirm/") :].strip("/")
                token = query.get("token", "")
                dec, err = scheduler.get_decision_for_page(decision_id, token)
                if dec is None:
                    self._send_html(
                        HTTPStatus.NOT_FOUND,
                        _render_html_page(
                            "链接无效",
                            f"<h1 style='font-size:19px;margin:0 0 8px;'>无法打开确认页</h1>"
                            f"<p style='color:var(--ink-secondary);'>{html.escape(err)}</p>",
                        ),
                    )
                    return
                self._send_html(
                    HTTPStatus.OK,
                    _render_decision_card(dec, token, scheduler.config.pc.name),
                )
                return

            if path == "/api/overview":
                if not self._is_bearer_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"status": "error", "message": "未授权"})
                    return
                self._send_json(HTTPStatus.OK, scheduler.overview())
                return

            if path == "/api/decisions":
                if not self._is_bearer_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"status": "error", "message": "未授权"})
                    return
                only_pending = query.get("pending", "").lower() in ("1", "true", "yes")
                self._send_json(
                    HTTPStatus.OK,
                    {"status": "ok", "decisions": scheduler.list_decisions(only_pending=only_pending)},
                )
                return

            if path == "/api/status":
                if not self._is_bearer_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"status": "error", "message": "未授权"})
                    return
                ov = scheduler.overview()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "pc": ov["pc"],
                        "pending_decisions": ov["pending_decisions"],
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"status": "error", "message": "Not Found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = {
                k: v[0]
                for k, v in urllib.parse.parse_qs(parsed.query).items()
                if v
            }
            body = self._read_body_params()

            if path.startswith("/confirm/"):
                decision_id = path[len("/confirm/") :].strip("/")
                action = str(body.get("action") or query.get("action") or "").strip()
                token = str(body.get("token") or query.get("token") or "").strip()
                bearer_ok = bool(self.headers.get("Authorization")) and self._is_bearer_authorized()
                ok, msg = scheduler.resolve_decision(
                    decision_id,
                    action,
                    token=token,
                    authorized=bearer_ok,
                )
                code = HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST
                if self._wants_json():
                    self._send_json(code, {"status": "ok" if ok else "error", "message": msg})
                else:
                    icon = "✅" if ok else "⚠️"
                    self._send_html(
                        code,
                        _render_html_page(
                            "AutoGame 决策结果",
                            f"<h1 style='font-size:19px;margin:0 0 8px;'>{icon} 处理结果</h1>"
                            f"<div class='confirm-meta'>{html.escape(msg)}</div>",
                        ),
                    )
                return

            if path.startswith("/api/decisions/"):
                if not self._is_bearer_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"status": "error", "message": "未授权"})
                    return
                decision_id = path[len("/api/decisions/") :].strip("/")
                action = str(body.get("action") or "").strip()
                ok, msg = scheduler.resolve_decision(decision_id, action, authorized=True)
                self._send_json(
                    HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                    {"status": "ok" if ok else "error", "message": msg},
                )
                return

            if path == "/api/wake":
                if not self._is_bearer_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"status": "error", "message": "未授权"})
                    return
                ok, msg = scheduler.wake_pc()
                self._send_json(
                    HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                    {"status": "ok" if ok else "error", "message": msg},
                )
                return

            if path == "/api/cancel":
                if not self._is_bearer_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"status": "error", "message": "未授权"})
                    return
                ok, msg = scheduler.cancel_active_on_pc()
                self._send_json(
                    HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                    {"status": "ok" if ok else "error", "message": msg},
                )
                return

            if path.startswith("/api/jobs/") and path.endswith("/run"):
                if not self._is_bearer_authorized():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"status": "error", "message": "未授权"})
                    return
                job_name = path[len("/api/jobs/") : -len("/run")].strip("/")
                result = scheduler.dispatch_job(
                    job_name,
                    allow_online_run=bool(body.get("allow_online", False)),
                    skip_idle_wait=bool(body.get("skip_idle_wait", False)),
                    background_wol=bool(body.get("background_wol", False)),
                )
                status = result.get("status")
                if status == "waking":
                    code = HTTPStatus.ACCEPTED
                elif status == "error":
                    code = HTTPStatus.BAD_REQUEST
                else:
                    code = HTTPStatus.OK
                self._send_json(code, result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"status": "error", "message": "Not Found"})

    return ThreadingHTTPServer((bind_host, bind_port), HubRequestHandler)
