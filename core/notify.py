"""Decoupled notification subsystem (Server酱 + generic HTTP Webhook).

Uses Python stdlib only so both PC and lightweight NAS/Docker Hub share it.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

_log = logging.getLogger("AutoGame")

# ── 推送报告收集器（兼容现有任务与 webhook 回调调用）─────────────────────────────
_report: list[str] = []
_report_lock = threading.Lock()
_log_dir: Path = Path(__file__).resolve().parent.parent / "logs"


def configure_notify(log_dir: Path | str | None = None) -> None:
    """Configure notify log directory without eager config import side effects."""
    global _log_dir
    if log_dir is not None:
        _log_dir = Path(log_dir)


def _get_notify_log_path() -> Path:
    _log_dir.mkdir(parents=True, exist_ok=True)
    return _log_dir / f"notify-{datetime.now().strftime('%Y-%m-%d')}.log"


def report(content: str) -> None:
    """收集报告段：追加到推送列表并写入 notify 日志，主日志仅记录指针。"""
    with _report_lock:
        _report.append(content)
    notify_log = _get_notify_log_path()
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(notify_log, "a", encoding="utf-8") as f:
        f.write(f"[{ts}]\n{content}\n\n")
    _log.info(f"[notify] 报告已写入 → {notify_log.name}")


def get_report_sections() -> list[str]:
    with _report_lock:
        return list(_report)


def clear_report() -> None:
    with _report_lock:
        _report.clear()


# ── 格式工具 ───────────────────────────────────────────────────────────────────

def notify_wrapper(content: str, title: str | None = None) -> str:
    """给每个任务通知生成带标题分隔线的纯文本段落。"""
    frt = "=" * 10
    header = f"{frt}{title}{frt}" if title else frt * 3
    footer = frt * 3
    return f"{header}\n{content.strip()}\n{footer}"


def _to_code_block(text: str) -> str:
    """推送前包入代码围栏，避免 Server酱 解析 [] 等 Markdown 语法。"""
    return f"```\n{text}\n```"


def _render_template(obj: Any, variables: dict[str, str]) -> Any:
    if isinstance(obj, str):
        rendered = obj
        for k, v in variables.items():
            rendered = rendered.replace("{" + k + "}", v)
        return rendered
    if isinstance(obj, list):
        return [_render_template(item, variables) for item in obj]
    if isinstance(obj, dict):
        return {k: _render_template(v, variables) for k, v in obj.items()}
    return obj


# ── 通知渠道抽象与实现 ─────────────────────────────────────────────────────────

@dataclass
class NotifyConfig:
    server_chan_key: str = ""
    webhook_url: str = ""
    webhook_method: str = "POST"
    webhook_headers: dict[str, str] = field(default_factory=dict)
    webhook_payload_template: dict[str, Any] | None = None
    timeout_seconds: float = 10.0

    @classmethod
    def from_mapping(
        cls,
        data: dict[str, Any] | None = None,
        *,
        legacy_server_chan_key: str = "",
    ) -> "NotifyConfig":
        raw = dict(data or {})
        key = str(raw.get("server_chan_key") or legacy_server_chan_key or "").strip()
        return cls(
            server_chan_key=key,
            webhook_url=str(raw.get("webhook_url") or "").strip(),
            webhook_method=str(raw.get("webhook_method") or "POST").upper(),
            webhook_headers=dict(raw.get("webhook_headers") or {}),
            webhook_payload_template=raw.get("webhook_payload_template"),
            timeout_seconds=float(raw.get("timeout_seconds", 10.0)),
        )


class NotifyChannel(Protocol):
    name: str

    def send(
        self,
        title: str,
        content: str,
        *,
        level: str = "info",
        is_code_report: bool = False,
    ) -> bool: ...


class ServerChanChannel:
    name = "server_chan"

    def __init__(self, send_key: str, timeout: float = 10.0) -> None:
        self.send_key = send_key.strip()
        self.timeout = timeout

    def send(
        self,
        title: str,
        content: str,
        *,
        level: str = "info",
        is_code_report: bool = False,
    ) -> bool:
        if not self.send_key:
            return False
        url = f"https://sctapi.ftqq.com/{self.send_key}.send"
        payload = json.dumps({"title": title, "desp": content}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json;charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                ok = 200 <= resp.status < 300
            if ok:
                _log.info("Server 酱推送成功")
            else:
                _log.error(f"Server 酱推送返回非 2xx 状态码: {resp.status}")
            return ok
        except Exception as e:
            _log.error(f"Server 酱推送失败: {e}")
            return False


class WebhookChannel:
    name = "webhook"

    def __init__(
        self,
        url: str,
        *,
        method: str = "POST",
        headers: dict[str, str] | None = None,
        payload_template: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.url = url.strip()
        self.method = method.upper()
        self.headers = dict(headers or {})
        self.payload_template = payload_template
        self.timeout = timeout

    def send(
        self,
        title: str,
        content: str,
        *,
        level: str = "info",
        is_code_report: bool = False,
    ) -> bool:
        if not self.url:
            return False

        variables = {
            "title": title,
            "content": content,
            "level": level,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        headers = {k: _render_template(v, variables) for k, v in self.headers.items()}
        target_url = _render_template(self.url, variables)

        try:
            if self.method == "GET":
                sep = "&" if "?" in target_url else "?"
                query = urllib.parse.urlencode({"title": title, "content": content, "level": level})
                full_url = f"{target_url}{sep}{query}"
                req = urllib.request.Request(full_url, headers=headers, method="GET")
            else:
                template = self.payload_template or {
                    "title": "{title}",
                    "content": "{content}",
                    "level": "{level}",
                    "timestamp": "{timestamp}",
                }
                body = _render_template(template, variables)
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                headers.setdefault("Content-Type", "application/json;charset=utf-8")
                req = urllib.request.Request(target_url, data=data, headers=headers, method=self.method)

            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                ok = 200 <= resp.status < 300
            if ok:
                _log.info("Webhook 通知推送成功")
            else:
                _log.error(f"Webhook 通知返回非 2xx 状态码: {resp.status}")
            return ok
        except Exception as e:
            _log.error(f"Webhook 通知推送失败: {e}")
            return False


class Notifier:
    """Multi-channel notifier supporting summary reports and real-time alerts."""

    def __init__(self, channels: list[NotifyChannel] | None = None) -> None:
        self.channels: list[NotifyChannel] = list(channels or [])

    @classmethod
    def from_config(cls, config: NotifyConfig) -> "Notifier":
        channels: list[NotifyChannel] = []
        if config.server_chan_key:
            channels.append(
                ServerChanChannel(config.server_chan_key, timeout=config.timeout_seconds)
            )
        if config.webhook_url:
            channels.append(
                WebhookChannel(
                    config.webhook_url,
                    method=config.webhook_method,
                    headers=config.webhook_headers,
                    payload_template=config.webhook_payload_template,
                    timeout=config.timeout_seconds,
                )
            )
        return cls(channels)

    @property
    def enabled(self) -> bool:
        return bool(self.channels)

    def send_alert(self, title: str, content: str, *, level: str = "warning") -> bool:
        """Send an immediate alert (preserves Markdown links for interactive confirm URLs)."""
        if not self.channels:
            _log.warning(f"[notify] 未配置任何通知渠道，告警仅记录日志: {title}")
            return False
        any_ok = False
        for ch in self.channels:
            if ch.send(title, content, level=level, is_code_report=False):
                any_ok = True
        return any_ok

    def send_report(
        self,
        sections: list[str] | None = None,
        *,
        title: str = "自动化任务报告",
    ) -> bool:
        """Send collected task report sections across all configured channels."""
        items = get_report_sections() if sections is None else sections
        if not items:
            _log.warning("推送内容为空，跳过")
            return False
        if not self.channels:
            _log.info("[notify] 未配置通知渠道，跳过远程推送")
            return False

        any_ok = False
        for ch in self.channels:
            if ch.name == "server_chan":
                body = "\n\n".join(_to_code_block(item) for item in items)
            else:
                body = "\n\n".join(items)
            if ch.send(title, body, level="info", is_code_report=True):
                any_ok = True
        return any_ok


def push_wechat(send_key: str) -> None:
    """兼容旧接口：将本次会话收集到的任务报告推送到 Server 酱。"""
    if not send_key:
        return
    Notifier([ServerChanChannel(send_key)]).send_report()
