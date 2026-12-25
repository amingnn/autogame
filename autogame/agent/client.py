"""NAS 中枢出站 HTTP 客户端与配置兼容读取。"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import requests

from autogame.automation.wol_sync import load_saved_wol_sync_config
from autogame.config import Config


def _is_direct_local_host(url: str) -> bool:
    """判断中枢地址是否为本机回环或局域网内网地址（避免被系统代理软件劫持）。"""

    host = (urlparse(url).hostname or "").strip().lower()
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(addr.is_loopback or addr.is_private or addr.is_link_local)


class HubClientError(RuntimeError):
    """与 NAS 中枢通信失败或服务端返回业务错误。"""


def _extract_secret(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        return str(getter() or "").strip()
    return str(value).strip()


def resolve_hub_settings(config: Config) -> dict[str, Any]:
    """优先读取 config.hub，缺失或地址为空时安全回退到 data/schedule.json 的 wol_sync。"""

    hub = getattr(config, "hub", None)
    enabled = False
    url = ""
    token = ""
    lead_minutes = 5
    schedule_mode = "nas"
    scheduled_times: list[str] = []
    scheduled_completion_action = "sleep"
    skip_on_major_game_update = False

    if hub is not None:
        enabled = bool(getattr(hub, "enabled", False))
        url = str(getattr(hub, "url", "") or "").strip().rstrip("/")
        token_value = getattr(hub, "token_value", None)
        if isinstance(token_value, str):
            token = token_value.strip()
        else:
            token = _extract_secret(getattr(hub, "token", ""))
        lead_minutes = int(getattr(hub, "lead_minutes", 5) or 5)
        schedule_mode = str(getattr(hub, "schedule_mode", "nas") or "nas")
        raw_times = getattr(hub, "scheduled_times", ()) or ()
        scheduled_times = [str(item).strip() for item in raw_times if str(item).strip()]
        scheduled_completion_action = str(
            getattr(hub, "scheduled_completion_action", "sleep") or "sleep"
        )
        skip_on_major_game_update = bool(
            getattr(hub, "skip_on_major_game_update", False)
        )

    if not url:
        legacy = load_saved_wol_sync_config(config.paths.schedule_file)
        legacy_url = str(legacy.get("url") or "").strip().rstrip("/")
        if legacy_url:
            url = legacy_url
            if hub is None:
                enabled = bool(legacy.get("enabled", False))
            elif not enabled:
                enabled = bool(legacy.get("enabled", False))
            if not token:
                token = str(legacy.get("token") or "").strip()
            lead_minutes = int(legacy.get("lead_minutes", lead_minutes) or lead_minutes)

    return {
        "enabled": enabled,
        "url": url,
        "token": token,
        "lead_minutes": lead_minutes,
        "schedule_mode": schedule_mode,
        "scheduled_times": scheduled_times,
        "scheduled_completion_action": scheduled_completion_action,
        "skip_on_major_game_update": skip_on_major_game_update,
    }


class HubClient:
    """面向 NAS 中枢的轻量出站 HTTP 客户端。"""

    def __init__(
        self,
        url: str,
        token: str = "",
        *,
        session: requests.Session | None = None,
    ) -> None:
        self.url = str(url or "").strip().rstrip("/")
        self.token = str(token or "").strip()
        self._session = session or requests.Session()
        self._owns_session = session is None
        if session is None and _is_direct_local_host(self.url):
            self._session.trust_env = False

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-WOL-Token"] = self.token
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        if not self.url:
            raise HubClientError("未配置 NAS 中枢地址")
        endpoint = f"{self.url}{path}"
        try:
            response = self._session.request(
                method,
                endpoint,
                json=dict(payload) if payload is not None else None,
                headers=self._headers(),
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise HubClientError(f"连接 NAS 中枢失败（{endpoint}）：{exc}") from exc

        body: dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                body = parsed
        except ValueError:
            body = {}

        if response.status_code >= 400 or not body.get("ok", False):
            detail = str(
                body.get("error") or response.text.strip() or f"HTTP {response.status_code}"
            )
            raise HubClientError(f"NAS 中枢返回错误（{path}）：{detail}")

        data = body.get("data")
        return data if isinstance(data, dict) else {"raw": data}

    def health(self, timeout: float = 3.0) -> dict[str, Any]:
        return self._request("GET", "/api/health", timeout=timeout)

    def send_heartbeat(
        self,
        payload: Mapping[str, Any],
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        return self._request("POST", "/api/agent/heartbeat", payload=payload, timeout=timeout)

    def report_shadow(
        self,
        payload: Mapping[str, Any],
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        """独立桌面端上报配置快照与本地版本（不触发 Agent 在线态变更）。"""

        return self._request("POST", "/api/shadow/report", payload=payload, timeout=timeout)

    def poll(
        self,
        agent_id: str,
        *,
        timeout_seconds: int = 25,
        ack_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        clamped = max(1, min(int(timeout_seconds), 30))
        body: dict[str, Any] = {
            "agent_id": agent_id,
            "timeout_seconds": clamped,
        }
        if ack_ids:
            body["ack_ids"] = list(ack_ids)
        return self._request(
            "POST",
            "/api/agent/poll",
            payload=body,
            timeout=clamped + 10.0,
        )

    def send_ack(
        self,
        request_id: str,
        status: str,
        *,
        message: str = "",
        applied_revision: str | None = None,
        script_applied: Mapping[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "request_id": request_id,
            "status": status,
        }
        if message:
            body["message"] = message
        if applied_revision is not None:
            body["applied_revision"] = applied_revision
        if script_applied is not None:
            body["script_applied"] = dict(script_applied)
        return self._request("POST", "/api/agent/ack", payload=body, timeout=timeout)

    def upload_screenshot(
        self,
        payload: Mapping[str, Any],
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        return self._request("POST", "/api/agent/screenshot", payload=payload, timeout=timeout)

    def fetch_updates(self, *, timeout: float = 5.0) -> dict[str, Any]:
        return self._request("GET", "/api/updates", timeout=timeout)

    def check_updates(self, *, timeout: float = 20.0) -> dict[str, Any]:
        return self._request("POST", "/api/updates/check", payload={}, timeout=timeout)

    def ack_update(self, target: str, *, timeout: float = 8.0) -> dict[str, Any]:
        return self._request("POST", "/api/updates/ack", payload={"target": target}, timeout=timeout)

    def send_event(
        self,
        event: str,
        *,
        action: str = "",
        delay_seconds: int = 0,
        detail: str = "",
        detected_network: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "event": str(event or "").strip().lower(),
            "action": str(action or "").strip().lower(),
            "delay_seconds": max(0, int(delay_seconds)),
            "detail": str(detail or "").strip(),
            "source": "autogame-agent",
        }
        if detected_network:
            if detected_network.get("mac"):
                body["detected_mac"] = detected_network["mac"]
            if detected_network.get("ip"):
                body["detected_ip"] = detected_network["ip"]
            if detected_network.get("broadcast"):
                body["detected_broadcast"] = detected_network["broadcast"]
        return self._request("POST", "/api/event", payload=body, timeout=timeout)


def fetch_hub_update_radar(config: Config, *, timeout: float = 3.0) -> dict[str, Any] | None:
    """安全拉取 NAS 中枢更新雷达摘要；未启用或失败时返回 None，绝不阻塞主流程。"""

    settings = resolve_hub_settings(config)
    if not settings["enabled"] or not settings["url"]:
        return None
    client = HubClient(settings["url"], settings["token"])
    try:
        return client.fetch_updates(timeout=timeout)
    except Exception:
        return None
    finally:
        client.close()
