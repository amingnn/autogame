"""NAS 中枢通知模块：无条件写入 notify.log，并按开关外发 Server 酱（纯 Python 标准库）。"""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any


logger = logging.getLogger("autogame.wol")

_SC3_KEY_PATTERN = re.compile(r"^sctp(\d+)t", re.IGNORECASE)
DEFAULT_PUSH_TIMEOUT_SECONDS = 10.0


def build_server_chan_url(send_key: str) -> str:
    """根据 Server 酱 Key 构造推送 URL（兼容 Turbo 与 Server 酱 3）。"""

    cleaned = str(send_key or "").strip()
    match = _SC3_KEY_PATTERN.match(cleaned)
    if match:
        uid = match.group(1)
        return f"https://{uid}.push.ft07.com/send/{cleaned}.send"
    return f"https://sctapi.ftqq.com/{cleaned}.send"


def build_urllib_opener(http_proxy: str = "") -> urllib.request.OpenerDirector:
    """构建支持可选 HTTP 代理的标准库 opener。"""

    proxy = str(http_proxy or "").strip()
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        return urllib.request.build_opener(handler)
    return urllib.request.build_opener()


class HubNotifier:
    """写入中枢中文通知日志并按开关通过 Server 酱推送。"""

    def __init__(
        self,
        log_path: Path,
        *,
        settings_provider: Callable[[], dict[str, Any]],
        now_fn: Callable[[], datetime],
        http_sender: Callable[[str, dict[str, Any], str, float], tuple[int, str]] | None = None,
        timeout: float = DEFAULT_PUSH_TIMEOUT_SECONDS,
    ) -> None:
        self.log_path = Path(log_path)
        self._settings_provider = settings_provider
        self._now_fn = now_fn
        self._http_sender = http_sender or self._default_http_post
        self._timeout = max(1.0, float(timeout))
        self._lock = threading.Lock()

    @staticmethod
    def _default_http_post(
        url: str,
        payload: dict[str, Any],
        http_proxy: str,
        timeout: float,
    ) -> tuple[int, str]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "AutoGameHub/1.0",
            },
            method="POST",
        )
        opener = build_urllib_opener(http_proxy)
        with opener.open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            body = response.read().decode("utf-8", errors="replace")
            return status, body

    def notify(
        self,
        *,
        category: str,
        title: str,
        lines: list[str],
        send_server_chan: bool = True,
    ) -> dict[str, Any]:
        """无条件记录可读中文日志到 notify.log，按配置决定是否推送 Server 酱。"""

        now_str = self._now_fn().strftime("%Y-%m-%d %H:%M:%S")
        clean_category = str(category or "中枢通知").strip()
        clean_title = str(title or "").strip()
        clean_lines = [str(line).rstrip() for line in lines if str(line).strip()]

        settings = self._settings_provider() or {}
        server_chan_enabled = bool(settings.get("server_chan_enabled", True))
        server_chan_key = str(settings.get("server_chan_key") or "").strip()
        http_proxy = str(settings.get("http_proxy") or "").strip()

        push_attempted = False
        push_ok = False
        if not send_server_chan:
            push_status = "仅本地记录"
        elif not server_chan_enabled:
            push_status = "已关闭 Server 酱（仅本地记录）"
        elif not server_chan_key:
            push_status = "未配置 Server 酱 Key（仅本地记录）"
        else:
            push_attempted = True
            desp_lines = [f"**[{clean_category}] {clean_title}**", f"- 时间：{now_str}"]
            desp_lines.extend(f"- {item}" for item in clean_lines)
            payload = {
                "title": f"AutoGame {clean_category}：{clean_title}"[:64],
                "desp": "\n".join(desp_lines),
            }
            url = build_server_chan_url(server_chan_key)
            try:
                status_code, _body = self._http_sender(url, payload, http_proxy, self._timeout)
                if 200 <= status_code < 300:
                    push_ok = True
                    push_status = "Server 酱推送成功"
                else:
                    push_status = f"Server 酱推送失败：HTTP {status_code}"
                    logger.warning("Server 酱推送返回非 2xx：HTTP %s", status_code)
            except (urllib.error.URLError, OSError, ValueError, RuntimeError) as exc:
                push_status = f"Server 酱推送失败：{exc}"
                logger.warning("Server 酱推送异常：%s", exc)

        entry_lines = [
            f"[{now_str}] [{clean_category}] {clean_title}",
            *clean_lines,
            f"推送状态：{push_status}",
            "-" * 48,
        ]
        self._append_lines(entry_lines)
        return {
            "timestamp": now_str,
            "category": clean_category,
            "title": clean_title,
            "lines": clean_lines,
            "push_attempted": push_attempted,
            "push_ok": push_ok,
            "push_status": push_status,
            "log_path": str(self.log_path),
        }

    def _append_lines(self, lines: list[str]) -> None:
        text = "\n".join(lines) + "\n"
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8", newline="\n") as fp:
                fp.write(text)

    def read_tail(self, max_lines: int = 100) -> list[str]:
        """读取 notify.log 最近若干行。"""

        limit = max(1, min(1000, int(max_lines)))
        with self._lock:
            if not self.log_path.is_file():
                return []
            try:
                raw_lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                return []
        return raw_lines[-limit:]
