"""将计划任务时间按提前分钟数同步到 NAS 端 WOL 服务。"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests


from autogame.config import AppPaths, Config, HubConfig

TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
MAC_HEX_PATTERN = re.compile(r"^[0-9A-Fa-f]{12}$")
DEFAULT_HUB_PORT = 28864
DEFAULT_WOL_LEAD_MINUTES = 0
MASKED_SECRET = "********"
VALID_SCHEDULE_MODES = {"nas", "local"}
VALID_COMPLETION_ACTIONS = {"none", "sleep", "hibernate", "shutdown"}
DEFAULT_SYNC_TIMEOUT_SECONDS = 5.0
DEFAULT_EVENT_TIMEOUT_SECONDS = 3.0
ADAPTER_DETECT_TIMEOUT_SECONDS = 3.0
DEFAULT_SCHEDULE_CONFIG_FILE = AppPaths.default().schedule_file

_VIRTUAL_ADAPTER_KEYWORDS = (
    "virtual",
    "vmware",
    "vmnet",
    "vbox",
    "virtualbox",
    "hyper-v",
    "vethernet",
    "wsl",
    "docker",
    "tailscale",
    "wireguard",
    "zerotier",
    "clash",
    "mihomo",
    "wintun",
    "tun",
    "tap-",
    "tap ",
    "openvpn",
    "sangfor",
    "vpn",
    "loopback",
    "bluetooth",
    "npcap",
    "teredo",
    "isatap",
    "6to4",
    "miniport",
    "kernel debug",
)

_WIRELESS_ADAPTER_KEYWORDS = (
    "802.11",
    "wi-fi",
    "wifi",
    "wireless",
    "wlan",
    "无线",
)


def default_wol_sync_config() -> dict[str, Any]:
    """返回默认的 WOL / 中枢同步配置。"""

    return {
        "enabled": False,
        "url": "",
        "lead_minutes": DEFAULT_WOL_LEAD_MINUTES,
        "token": "",
        "schedule_mode": "nas",
        "scheduled_completion_action": "sleep",
    }


def hub_to_wol_sync_config(hub: HubConfig | Mapping[str, Any]) -> dict[str, Any]:
    """将 HubConfig 对象或字典转换为 WOL 同步配置字典。"""

    if isinstance(hub, HubConfig):
        return {
            "enabled": bool(hub.enabled),
            "url": str(hub.url or "").strip().rstrip("/"),
            "lead_minutes": int(hub.lead_minutes),
            "token": hub.token_value.strip(),
            "schedule_mode": hub.schedule_mode,
            "scheduled_completion_action": hub.scheduled_completion_action,
        }
    return {
        "enabled": bool(hub.get("enabled", False)),
        "url": str(hub.get("url", "") or "").strip().rstrip("/"),
        "lead_minutes": _parse_lead_minutes(hub.get("lead_minutes", DEFAULT_WOL_LEAD_MINUTES)),
        "token": str(hub.get("token", "") or "").strip(),
        "schedule_mode": str(hub.get("schedule_mode", "nas") or "nas").strip().lower(),
        "scheduled_completion_action": str(
            hub.get("scheduled_completion_action", "sleep") or "sleep"
        ).strip().lower(),
    }


def shift_time(time_str: str, lead_minutes: int) -> str:
    """将 HH:mm 每日触发时间提前指定分钟数，支持跨日回绕。"""

    text = str(time_str or "").strip()
    if not TIME_PATTERN.fullmatch(text):
        raise ValueError(f"无效的每日触发时间（HH:mm）：{time_str!r}")
    if isinstance(lead_minutes, bool) or not isinstance(lead_minutes, int):
        raise ValueError("提前时间必须是整数分钟")
    if not 0 <= lead_minutes <= 1440:
        raise ValueError("提前时间必须在 0 到 1440 分钟之间")
    hour, minute = (int(part) for part in text.split(":", 1))
    total = (hour * 60 + minute - lead_minutes) % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


def compute_wol_times(schedule_times: Iterable[object], lead_minutes: int = DEFAULT_WOL_LEAD_MINUTES) -> list[str]:
    """计算排序去重后的提前唤醒时间列表。"""

    shifted: set[str] = set()
    for value in schedule_times:
        text = str(value or "").strip()
        if not text:
            continue
        shifted.add(shift_time(text, lead_minutes))
    return sorted(shifted)


def normalize_wol_sync_config(
    raw: object,
    existing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """校验并规范化计划任务中的 WOL 同步配置，保留已保存的掩码密钥。"""

    current = dict(default_wol_sync_config())
    if isinstance(existing, Mapping):
        current.update({
            "enabled": bool(existing.get("enabled", False)),
            "url": str(existing.get("url", "")).strip().rstrip("/"),
            "lead_minutes": _parse_lead_minutes(existing.get("lead_minutes", DEFAULT_WOL_LEAD_MINUTES)),
            "token": str(existing.get("token", "")),
        })

    if raw is None:
        return current
    if not isinstance(raw, Mapping):
        raise ValueError("WOL 同步配置格式无效")

    enabled = bool(raw.get("enabled", current["enabled"]))
    url = str(raw.get("url", current["url"]) or "").strip().rstrip("/")
    lead_minutes = _parse_lead_minutes(raw.get("lead_minutes", current["lead_minutes"]))

    clear_token = bool(raw.get("clear_token", False))
    if clear_token:
        token = ""
    elif "token" in raw:
        submitted_token = str(raw.get("token") or "")
        if submitted_token == MASKED_SECRET:
            token = str(current.get("token", ""))
        else:
            token = submitted_token.strip()
    else:
        token = str(current.get("token", ""))

    if url:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("WOL 服务地址必须以 http:// 或 https:// 开头")
    elif enabled:
        raise ValueError("启用 WOL 同步前请先填写 NAS 服务地址")

    return {
        "enabled": enabled,
        "url": url,
        "lead_minutes": lead_minutes,
        "token": token,
    }


def mask_wol_sync_config(config: Mapping[str, Any] | None) -> dict[str, Any]:
    """返回可安全展示给桌面的 WOL 配置副本（隐藏明文密钥）。"""

    base = default_wol_sync_config()
    if isinstance(config, Mapping):
        base["enabled"] = bool(config.get("enabled", False))
        base["url"] = str(config.get("url", "") or "").strip().rstrip("/")
        try:
            base["lead_minutes"] = _parse_lead_minutes(config.get("lead_minutes", DEFAULT_WOL_LEAD_MINUTES))
        except ValueError:
            base["lead_minutes"] = DEFAULT_WOL_LEAD_MINUTES
        raw_token = str(config.get("token", "") or "")
        token_configured = bool(raw_token)
        base["token"] = MASKED_SECRET if token_configured else ""
        base["token_configured"] = token_configured
    else:
        base["token_configured"] = False
    return base


def _normalize_mac(raw_mac: object) -> str:
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", str(raw_mac or ""))
    if not MAC_HEX_PATTERN.fullmatch(cleaned):
        return ""
    if cleaned == "000000000000" or cleaned.upper() == "FFFFFFFFFFFF":
        return ""
    upper = cleaned.upper()
    return ":".join(upper[idx : idx + 2] for idx in range(0, 12, 2))


def _is_virtual_adapter(name: str, description: str) -> bool:
    combined = f"{name} {description}".lower()
    return any(keyword in combined for keyword in _VIRTUAL_ADAPTER_KEYWORDS)


def _is_wireless_adapter(name: str, description: str, media_type: str = "", physical_media: str = "") -> bool:
    combined = f"{name} {description} {media_type} {physical_media}".lower()
    return any(keyword in combined for keyword in _WIRELESS_ADAPTER_KEYWORDS)


def _is_lan_ipv4(ip_text: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_text)
    except ipaddress.AddressValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
        return False
    # 排除 CGNAT（100.64.0.0/10，Tailscale 等虚拟组网常用）
    if addr in ipaddress.IPv4Network("100.64.0.0/10"):
        return False
    return addr.is_private


def _compute_subnet_broadcast(ip_text: str, prefix_len: int) -> str:
    if not _is_lan_ipv4(ip_text) or not 8 <= prefix_len <= 30:
        return ""
    try:
        iface = ipaddress.IPv4Interface(f"{ip_text}/{prefix_len}")
    except ValueError:
        return ""
    return str(iface.network.broadcast_address)


def _detect_route_local_ip(target_url: str) -> str:
    parsed = urlparse(target_url)
    host = parsed.hostname or ""
    if not host:
        return ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((host, port))
            local_ip = str(sock.getsockname()[0])
    except OSError:
        return ""
    if local_ip.startswith("127.") or local_ip == "0.0.0.0":
        return ""
    return local_ip


def _list_windows_adapters() -> list[dict[str, Any]]:
    ps_script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        "$ips=Get-NetIPAddress -AddressFamily IPv4|Group-Object -Property InterfaceIndex -AsHashTable -AsString;"
        "Get-NetAdapter|ForEach-Object{"
        "$k=[string]$_.ifIndex;"
        "$addrs=@();"
        "if($ips -and $ips.ContainsKey($k)){"
        "foreach($a in $ips[$k]){"
        "if($a.IPAddress -and $a.PrefixLength){$addrs+=@{ip=[string]$a.IPAddress;prefix=[int]$a.PrefixLength}}"
        "}};"
        "[PSCustomObject]@{"
        "name=[string]$_.Name;"
        "description=[string]$_.InterfaceDescription;"
        "mac=[string]$_.MacAddress;"
        "status=[string]$_.Status;"
        "hardware=[bool]$_.HardwareInterface;"
        "media_type=[string]$_.MediaType;"
        "physical_media=[string]$_.PhysicalMediaType;"
        "ipv4=$addrs"
        "}}|ConvertTo-Json -Depth 4 -Compress"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=ADAPTER_DETECT_TIMEOUT_SECONDS,
            creationflags=creationflags,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    raw_output = (completed.stdout or "").strip()
    if completed.returncode != 0 or not raw_output:
        return []
    try:
        parsed = json.loads(raw_output)
    except ValueError:
        return []
    items = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    adapters: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        mac = _normalize_mac(item.get("mac"))
        if not mac:
            continue
        name = str(item.get("name") or "")
        desc = str(item.get("description") or "")
        media = str(item.get("media_type") or "")
        phys_media = str(item.get("physical_media") or "")
        raw_ips = item.get("ipv4")
        if isinstance(raw_ips, dict):
            raw_ips = [raw_ips]
        ipv4_list: list[tuple[str, int]] = []
        if isinstance(raw_ips, list):
            for entry in raw_ips:
                if not isinstance(entry, dict):
                    continue
                ip_val = str(entry.get("ip") or "").strip()
                try:
                    prefix_val = int(entry.get("prefix") or 0)
                except (TypeError, ValueError):
                    prefix_val = 0
                if ip_val:
                    ipv4_list.append((ip_val, prefix_val))
        is_hardware = bool(item.get("hardware", True))
        adapters.append({
            "name": name,
            "description": desc,
            "mac": mac,
            "ipv4": ipv4_list,
            "is_up": str(item.get("status") or "").strip().lower() == "up",
            "is_physical": is_hardware and not _is_virtual_adapter(name, desc),
            "is_wired": not _is_wireless_adapter(name, desc, media, phys_media),
        })
    return adapters


def _list_linux_adapters() -> list[dict[str, Any]]:
    net_root = Path("/sys/class/net")
    if not net_root.is_dir():
        return []
    ip_map: dict[str, list[tuple[str, int]]] = {}
    try:
        completed = subprocess.run(
            ["ip", "-j", "-4", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=ADAPTER_DETECT_TIMEOUT_SECONDS,
            check=False,
        )
        if completed.returncode == 0 and completed.stdout.strip():
            data = json.loads(completed.stdout)
            if isinstance(data, list):
                for iface in data:
                    if not isinstance(iface, dict):
                        continue
                    ifname = str(iface.get("ifname") or "")
                    entries: list[tuple[str, int]] = []
                    for info in iface.get("addr_info") or []:
                        if isinstance(info, dict) and info.get("family") == "inet":
                            local = str(info.get("local") or "").strip()
                            try:
                                prefix = int(info.get("prefixlen") or 0)
                            except (TypeError, ValueError):
                                prefix = 0
                            if local:
                                entries.append((local, prefix))
                    if ifname:
                        ip_map[ifname] = entries
    except (OSError, ValueError, subprocess.SubprocessError):
        pass

    adapters: list[dict[str, Any]] = []
    for entry in sorted(net_root.iterdir(), key=lambda p: p.name):
        name = entry.name
        if name == "lo":
            continue
        try:
            mac = _normalize_mac((entry / "address").read_text(encoding="utf-8").strip())
        except OSError:
            continue
        if not mac:
            continue
        try:
            operstate = (entry / "operstate").read_text(encoding="utf-8").strip().lower()
        except OSError:
            operstate = ""
        is_hardware = (entry / "device").exists()
        is_wireless = (entry / "wireless").exists() or _is_wireless_adapter(name, "")
        adapters.append({
            "name": name,
            "description": "",
            "mac": mac,
            "ipv4": ip_map.get(name, []),
            "is_up": operstate == "up",
            "is_physical": is_hardware and not _is_virtual_adapter(name, ""),
            "is_wired": not is_wireless,
        })
    return adapters


def select_wol_adapter(
    adapters: Iterable[Mapping[str, Any]],
    *,
    route_ip: str = "",
) -> dict[str, str]:
    """从网卡列表中挑选最适合 WOL 唤醒的真实物理网卡，返回 mac 与可选 broadcast。"""

    physical: list[dict[str, Any]] = []
    for item in adapters:
        mac = _normalize_mac(item.get("mac"))
        if not mac:
            continue
        name = str(item.get("name") or "")
        desc = str(item.get("description") or "")
        if not bool(item.get("is_physical", True)) or _is_virtual_adapter(name, desc):
            continue
        raw_ipv4 = item.get("ipv4") or []
        ipv4_list: list[tuple[str, int]] = []
        for pair in raw_ipv4:
            if isinstance(pair, (tuple, list)) and len(pair) >= 2:
                ipv4_list.append((str(pair[0]), int(pair[1])))
        physical.append({
            "mac": mac,
            "ipv4": ipv4_list,
            "is_up": bool(item.get("is_up", False)),
            "is_wired": bool(item.get("is_wired", True)),
        })

    if not physical:
        return {}

    def score(item: dict[str, Any]) -> tuple[int, int, int, int]:
        ips = [ip for ip, _ in item["ipv4"]]
        has_route = int(bool(route_ip) and route_ip in ips)
        has_lan = int(any(_is_lan_ipv4(ip) for ip in ips))
        return (
            has_route,
            int(item["is_up"]),
            int(item["is_wired"]),
            has_lan,
        )

    chosen = max(physical, key=score)
    result: dict[str, str] = {"mac": chosen["mac"]}

    chosen_ip = ""
    broadcast = ""
    if route_ip:
        for ip_text, prefix in chosen["ipv4"]:
            if ip_text == route_ip:
                if _is_lan_ipv4(ip_text):
                    chosen_ip = ip_text
                broadcast = _compute_subnet_broadcast(ip_text, prefix)
                break
    if not chosen_ip:
        for ip_text, prefix in chosen["ipv4"]:
            if _is_lan_ipv4(ip_text):
                chosen_ip = ip_text
                if not broadcast:
                    broadcast = _compute_subnet_broadcast(ip_text, prefix)
                break
    if chosen_ip:
        result["ip"] = chosen_ip
    if broadcast:
        result["broadcast"] = f"255.255.255.255, {broadcast}"
    return result


def detect_local_wol_network(target_url: str = "") -> dict[str, str]:
    """自动探测当前 PC 的真实物理网卡 MAC 与同网段局域网广播地址。"""

    route_ip = _detect_route_local_ip(target_url) if target_url else ""
    if os.name == "nt" or sys.platform == "win32":
        adapters = _list_windows_adapters()
    elif sys.platform.startswith("linux"):
        adapters = _list_linux_adapters()
    else:
        adapters = []
    return select_wol_adapter(adapters, route_ip=route_ip)


def sync_schedule_to_wol(
    wol_sync: HubConfig | Mapping[str, Any],
    *,
    schedule_enabled: bool,
    schedule_times: Iterable[object],
    schedule_mode: str | None = None,
    scheduled_completion_action: str | None = None,
    server_chan_key: str | None = None,
    server_chan_enabled: bool | None = None,
    timeout: float = DEFAULT_SYNC_TIMEOUT_SECONDS,
    auto_detect_network: bool = True,
) -> dict[str, Any]:
    """把计划任务触发时间、调度模式及本机物理网卡 MAC 同步到 NAS 中枢服务。"""

    cfg = hub_to_wol_sync_config(wol_sync) if isinstance(wol_sync, HubConfig) else dict(wol_sync)
    enabled = bool(cfg.get("enabled", False))
    url = str(cfg.get("url", "") or "").strip().rstrip("/")
    lead_minutes = _parse_lead_minutes(cfg.get("lead_minutes", DEFAULT_WOL_LEAD_MINUTES))
    token = str(cfg.get("token", "") or "").strip()

    resolved_mode = str(schedule_mode or cfg.get("schedule_mode") or "").strip().lower()
    if resolved_mode not in VALID_SCHEDULE_MODES:
        resolved_mode = ""
    resolved_action = str(
        scheduled_completion_action or cfg.get("scheduled_completion_action") or ""
    ).strip().lower()
    if resolved_action not in VALID_COMPLETION_ACTIONS:
        resolved_action = ""

    normalized_times = sorted({str(item).strip() for item in schedule_times if str(item).strip()})
    wol_times = compute_wol_times(normalized_times, lead_minutes) if normalized_times else []

    if not enabled or not url:
        return {
            "synced": False,
            "skipped": True,
            "enabled": schedule_enabled,
            "lead_minutes": lead_minutes,
            "schedule_times": normalized_times,
            "wol_times": wol_times,
            "schedule_mode": resolved_mode or "nas",
            "scheduled_completion_action": resolved_action or "sleep",
            "message": "",
        }

    endpoint = f"{url}/api/schedule"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-WOL-Token"] = token

    payload: dict[str, Any] = {
        "enabled": bool(schedule_enabled),
        "schedule_times": normalized_times,
        "lead_minutes": lead_minutes,
        "wol_times": wol_times,
        "source": "autogame-desktop",
    }
    if resolved_mode:
        payload["schedule_mode"] = resolved_mode
    if resolved_action:
        payload["scheduled_completion_action"] = resolved_action
    cleaned_sc_key = str(server_chan_key or "").strip()
    if cleaned_sc_key and cleaned_sc_key != MASKED_SECRET:
        payload["server_chan_key"] = cleaned_sc_key
    if server_chan_enabled is not None:
        payload["server_chan_enabled"] = bool(server_chan_enabled)
    if auto_detect_network:
        detected = detect_local_wol_network(url)
        if detected.get("mac"):
            payload["detected_mac"] = detected["mac"]
        if detected.get("ip"):
            payload["detected_ip"] = detected["ip"]
        if detected.get("broadcast"):
            payload["detected_broadcast"] = detected["broadcast"]

    try:
        response = requests.post(endpoint, json=payload, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        raise RuntimeError(f"无法连接 NAS 中枢服务（{url}）：{exc}") from exc

    body: dict[str, Any] = {}
    try:
        parsed = response.json()
        if isinstance(parsed, dict):
            body = parsed
    except ValueError:
        body = {}

    if response.status_code >= 400 or not body.get("ok", False):
        detail = str(body.get("error") or response.text.strip() or f"HTTP {response.status_code}")
        raise RuntimeError(f"NAS 中枢服务返回错误：{detail}")

    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    synced_wol_times = list(data.get("wol_times") or wol_times)
    synced_mode = str(data.get("schedule_mode") or resolved_mode or "nas")
    synced_schedule_times = list(data.get("schedule_times") or normalized_times)
    synced_lead = int(data.get("lead_minutes", lead_minutes))
    if schedule_enabled and synced_mode == "nas" and synced_schedule_times:
        if synced_lead > 0 and synced_wol_times:
            message = f"已同步计划时间（{'、'.join(synced_schedule_times)}，提前唤醒 {'、'.join(synced_wol_times)}）"
        else:
            message = f"已同步计划时间（{'、'.join(synced_schedule_times)}）"
    elif schedule_enabled and synced_wol_times:
        message = f"已同步唤醒时间（{'、'.join(synced_wol_times)}）"
    elif not schedule_enabled:
        message = "已同步至 NAS：定时调度已停用"
    else:
        message = "已同步至 NAS 中枢服务"

    return {
        "synced": True,
        "skipped": False,
        "enabled": bool(schedule_enabled),
        "lead_minutes": lead_minutes,
        "schedule_times": normalized_times,
        "wol_times": synced_wol_times,
        "schedule_mode": str(data.get("schedule_mode") or resolved_mode or "nas"),
        "scheduled_completion_action": str(
            data.get("scheduled_completion_action") or resolved_action or "sleep"
        ),
        "mac": str(data.get("mac") or ""),
        "ip": str(data.get("ip") or ""),
        "broadcast": str(data.get("broadcast") or ""),
        "message": message,
    }


def _infer_config_path_for_schedule(
    schedule_file: Path | None,
    config_path: Path | None,
) -> Path | None:
    """根据显式 config_path 或 schedule_file 推导对应 config.yaml，避免串读仓库默认配置。"""

    if config_path is not None:
        return Path(config_path)
    if schedule_file is None:
        return AppPaths.default().config_file
    schedule_path = Path(schedule_file)
    if schedule_path.parent.name.lower() == "data":
        return schedule_path.parent.parent / "config.yaml"
    return schedule_path.parent / "config.yaml"


def load_saved_wol_sync_config(
    schedule_file: Path | None = None,
    *,
    config_path: Path | None = None,
    config: Config | None = None,
) -> dict[str, Any]:
    """优先从 config.hub 读取中枢地址与密钥；为空时自动回退旧 data/schedule.json。"""

    if config is not None and config.hub.url:
        return hub_to_wol_sync_config(config.hub)

    inferred_config = _infer_config_path_for_schedule(schedule_file, config_path)
    if inferred_config is not None and inferred_config.is_file():
        try:
            loaded_cfg = Config.load(inferred_config)
            if loaded_cfg.hub.url:
                return hub_to_wol_sync_config(loaded_cfg.hub)
        except Exception:
            pass

    path = schedule_file or DEFAULT_SCHEDULE_CONFIG_FILE
    if not path.is_file():
        return default_wol_sync_config()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default_wol_sync_config()
    if not isinstance(raw, dict):
        return default_wol_sync_config()
    wol_raw = raw.get("wol_sync")
    if not isinstance(wol_raw, Mapping):
        return default_wol_sync_config()
    return {
        "enabled": bool(wol_raw.get("enabled", False)),
        "url": str(wol_raw.get("url", "") or "").strip().rstrip("/"),
        "lead_minutes": _parse_lead_minutes(wol_raw.get("lead_minutes", DEFAULT_WOL_LEAD_MINUTES)),
        "token": str(wol_raw.get("token", "") or "").strip(),
        "schedule_mode": str(raw.get("schedule_mode", "nas") or "nas").strip().lower(),
        "scheduled_completion_action": str(
            raw.get("scheduled_completion_action", "sleep") or "sleep"
        ).strip().lower(),
    }


def report_wol_event(
    event: str,
    *,
    action: str = "",
    delay_seconds: int = 0,
    detail: str = "",
    wol_sync: HubConfig | Mapping[str, Any] | None = None,
    schedule_file: Path | None = None,
    config_path: Path | None = None,
    config: Config | None = None,
    timeout: float = DEFAULT_EVENT_TIMEOUT_SECONDS,
    auto_detect_network: bool = True,
) -> dict[str, Any]:
    """向可选的 NAS 中枢服务端上报 PC 端启动、关机倒计时或取消关机事件。"""

    if isinstance(wol_sync, HubConfig):
        cfg = hub_to_wol_sync_config(wol_sync)
    elif isinstance(wol_sync, Mapping):
        cfg = dict(wol_sync)
    else:
        cfg = load_saved_wol_sync_config(
            schedule_file,
            config_path=config_path,
            config=config,
        )
    enabled = bool(cfg.get("enabled", False))
    url = str(cfg.get("url", "") or "").strip().rstrip("/")
    token = str(cfg.get("token", "") or "").strip()
    if not enabled or not url:
        return {"reported": False, "skipped": True, "event": event}

    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-WOL-Token"] = token
    payload: dict[str, Any] = {
        "event": str(event or "").strip().lower(),
        "action": str(action or "").strip().lower(),
        "delay_seconds": max(0, int(delay_seconds)),
        "detail": str(detail or "").strip(),
        "source": "autogame-desktop",
    }
    if auto_detect_network:
        detected = detect_local_wol_network(url)
        if detected.get("mac"):
            payload["detected_mac"] = detected["mac"]
        if detected.get("ip"):
            payload["detected_ip"] = detected["ip"]
        if detected.get("broadcast"):
            payload["detected_broadcast"] = detected["broadcast"]

    endpoint = f"{url}/api/event"
    try:
        response = requests.post(endpoint, json=payload, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        raise RuntimeError(f"无法连接 NAS 中枢服务（{url}）：{exc}") from exc

    body: dict[str, Any] = {}
    try:
        parsed = response.json()
        if isinstance(parsed, dict):
            body = parsed
    except ValueError:
        body = {}
    if response.status_code >= 400 or not body.get("ok", False):
        detail_msg = str(body.get("error") or response.text.strip() or f"HTTP {response.status_code}")
        raise RuntimeError(f"NAS 中枢事件上报失败：{detail_msg}")
    return {"reported": True, "skipped": False, "event": payload["event"], "data": body.get("data")}


def notify_wol_event_safely(
    event: str,
    *,
    action: str = "",
    delay_seconds: int = 0,
    detail: str = "",
    wol_sync: HubConfig | Mapping[str, Any] | None = None,
    schedule_file: Path | None = None,
    config_path: Path | None = None,
    config: Config | None = None,
) -> bool:
    """安全上报事件给可选的 NAS 中枢服务端；失败仅打日志，绝不阻塞 PC 端主流程。"""

    try:
        result = report_wol_event(
            event,
            action=action,
            delay_seconds=delay_seconds,
            detail=detail,
            wol_sync=wol_sync,
            schedule_file=schedule_file,
            config_path=config_path,
            config=config,
        )
        return bool(result.get("reported", False))
    except Exception as exc:
        try:
            from autogame.logger import mlog

            mlog.warning("向 NAS 中枢服务端上报事件（{}）失败：{}", event, exc)
        except Exception:
            pass
        return False


def check_wol_server_status(
    *,
    wol_sync: HubConfig | Mapping[str, Any] | None = None,
    schedule_file: Path | None = None,
    config_path: Path | None = None,
    config: Config | None = None,
    timeout: float = 2.5,
    check_when_disabled: bool = False,
) -> dict[str, Any]:
    """检测 NAS 中枢服务连通性与响应耗时，供设置与计划页实时展示状态。"""

    if isinstance(wol_sync, HubConfig):
        cfg = hub_to_wol_sync_config(wol_sync)
    elif isinstance(wol_sync, Mapping):
        cfg = dict(wol_sync)
    else:
        cfg = load_saved_wol_sync_config(
            schedule_file,
            config_path=config_path,
            config=config,
        )
    enabled = bool(cfg.get("enabled", False))
    url = str(cfg.get("url", "") or "").strip().rstrip("/")
    if not url:
        return {
            "status": "unconfigured",
            "configured": False,
            "enabled": False,
            "online": False,
            "url": "",
        }
    if not enabled and not check_when_disabled:
        return {
            "status": "disabled",
            "configured": True,
            "enabled": False,
            "online": False,
            "url": url,
        }

    endpoint = f"{url}/api/health"
    started = time.monotonic()
    try:
        response = requests.get(endpoint, timeout=timeout)
    except requests.RequestException as exc:
        return {
            "status": "offline",
            "configured": True,
            "enabled": enabled,
            "online": False,
            "url": url,
            "error": str(exc),
        }
    latency_ms = max(1, int((time.monotonic() - started) * 1000))

    body: dict[str, Any] = {}
    try:
        parsed = response.json()
        if isinstance(parsed, dict):
            body = parsed
    except ValueError:
        body = {}
    if response.status_code == 200 and body.get("ok", False):
        return {
            "status": "online",
            "configured": True,
            "enabled": enabled,
            "online": True,
            "url": url,
            "latency_ms": latency_ms,
            "service": str(body.get("service") or ""),
            "auth_required": bool(body.get("auth_required", False)),
        }
    return {
        "status": "offline",
        "configured": True,
        "enabled": enabled,
        "online": False,
        "url": url,
        "latency_ms": latency_ms,
        "error": f"HTTP {response.status_code}",
    }


def _parse_lead_minutes(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("提前时间必须是整数分钟")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("提前时间必须是整数分钟") from exc
    if not 0 <= parsed <= 1440:
        raise ValueError("提前时间必须在 0 到 1440 分钟之间")
    return parsed
