"""Hub networking layer: Wake-on-LAN, multi-signal PC online probe, HTTP/SSH transports."""

from __future__ import annotations

import json
import logging
import platform
import re
import shlex
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from hub.config import PcTargetConfig

hlog = logging.getLogger("AutoGameHub")

_MAC_CLEAN_RE = re.compile(r"[^0-9a-fA-F]")


def build_magic_packet(mac: str) -> bytes:
    """Build standard 102-byte Wake-on-LAN magic packet."""
    cleaned = _MAC_CLEAN_RE.sub("", mac)
    if len(cleaned) != 12:
        raise ValueError(f"无效 MAC 地址: {mac!r}")
    mac_bytes = bytes.fromhex(cleaned)
    return b"\xff" * 6 + mac_bytes * 16


def _parse_broadcast_targets(broadcast: str) -> list[str]:
    targets: list[str] = []
    for item in broadcast.split(","):
        addr = item.strip()
        if addr and addr not in targets:
            targets.append(addr)
    return targets or ["255.255.255.255"]


def send_wol(
    mac: str,
    *,
    broadcast: str = "255.255.255.255",
    port: int = 9,
    count: int = 3,
    interval_seconds: float = 0.2,
) -> bytes:
    """Broadcast Wake-on-LAN UDP magic packets on the local network.

    Supports single address (e.g. '192.168.1.255') or comma-separated targets
    (e.g. '192.168.1.255,255.255.255.255') for multi-NIC NAS hosts.
    """
    packet = build_magic_packet(mac)
    targets = _parse_broadcast_targets(broadcast)
    succeeded: list[str] = []
    last_error: OSError | None = None

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for target in targets:
            try:
                for i in range(max(1, count)):
                    sock.sendto(packet, (target, port))
                    if i + 1 < count and interval_seconds > 0:
                        time.sleep(interval_seconds)
                succeeded.append(target)
            except OSError as e:
                last_error = e
                hlog.warning(f"[wol] 向 {target}:{port} 发送魔术包失败: {e}")

    if not succeeded:
        raise OSError(f"所有 WOL 广播地址均发送失败 ({targets}): {last_error}")

    hlog.info(f"[wol] 已发送 {count} 个魔术包 → MAC={mac} ({', '.join(succeeded)}:{port})")
    return packet


@dataclass
class ProbeResult:
    online: bool
    agent_ready: bool
    method: str
    idle_seconds: float | None = None
    busy: bool = False
    detail: str = ""


def _http_get_json(
    url: str,
    *,
    token: str = "",
    timeout: float = 2.5,
) -> tuple[int, dict[str, Any]]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw) if raw else {}
            return resp.status, data if isinstance(data, dict) else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="ignore")
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            data = {"message": raw}
        return e.code, data if isinstance(data, dict) else {}


def _tcp_probe(ip: str, port: int, timeout: float) -> bool:
    if not ip or port <= 0:
        return False
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _ping_probe(ip: str, timeout: float = 2.0) -> bool:
    if not ip:
        return False
    ping_bin = shutil.which("ping")
    if not ping_bin:
        return False
    wait_sec = max(1, int(round(timeout)))
    if platform.system() == "Windows":
        cmd = [ping_bin, "-n", "1", "-w", str(wait_sec * 1000), ip]
    else:
        cmd = [ping_bin, "-c", "1", "-W", str(wait_sec), ip]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=wait_sec + 2,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def probe_pc(pc: PcTargetConfig) -> ProbeResult:
    """Multi-signal PC online detection: Agent HTTP /status -> TCP ports -> optional Ping."""
    timeout = pc.probe_timeout_seconds

    # 1. 优先尝试 PC Agent HTTP /status（同时能拿到空闲时长与运行状态）
    agent_url = pc.resolved_agent_url()
    if pc.transport == "http" and agent_url:
        try:
            code, data = _http_get_json(
                f"{agent_url}/status",
                token=pc.api_token,
                timeout=timeout,
            )
            if 200 <= code < 300:
                return ProbeResult(
                    online=True,
                    agent_ready=True,
                    method="agent_http",
                    idle_seconds=data.get("idle_seconds"),
                    busy=bool(data.get("busy", False)),
                    detail="PC Agent 在线就绪",
                )
            if code in (401, 403):
                return ProbeResult(
                    online=True,
                    agent_ready=False,
                    method="agent_http_auth_error",
                    detail=f"PC Agent 在线但 Token 鉴权失败 (HTTP {code})",
                )
            return ProbeResult(
                online=True,
                agent_ready=False,
                method="agent_http_error",
                detail=f"PC Agent 响应异常 (HTTP {code})",
            )
        except Exception:
            pass

    # 2. TCP 端口探测（覆盖 Agent 未启动但 Windows 在线的场景）
    if pc.ip:
        for port in pc.probe_ports:
            if _tcp_probe(pc.ip, port, timeout=min(timeout, 1.5)):
                return ProbeResult(
                    online=True,
                    agent_ready=False,
                    method=f"tcp:{port}",
                    detail=f"检测到 PC 端口 {port} 可达（Agent 尚未就绪或未运行）",
                )

    # 3. 可选 ICMP Ping 兜底（需宿主机或容器安装 ping）
    if pc.ping_fallback and pc.ip and _ping_probe(pc.ip, timeout=min(timeout, 2.0)):
        return ProbeResult(
            online=True,
            agent_ready=False,
            method="icmp_ping",
            detail="检测到 PC Ping 可达（可能在锁屏或 Agent 未启动）",
        )

    return ProbeResult(
        online=False,
        agent_ready=False,
        method="none",
        detail="PC 离线",
    )


@dataclass
class TriggerRequest:
    job_name: str
    auto_shutdown: bool
    source: str
    tasks: list[str] | None = None
    force: bool = False
    skip_idle_wait: bool = False


@dataclass
class TriggerResponse:
    ok: bool
    status_code: int
    message: str
    session_id: str = ""


class Transport(Protocol):
    def check_ready(self) -> bool: ...

    def trigger(self, request: TriggerRequest) -> TriggerResponse: ...

    def cancel(self) -> TriggerResponse: ...


class HttpTransport:
    """Default transport calling Windows interactive PC Agent over HTTP + Bearer Token."""

    def __init__(self, pc: PcTargetConfig) -> None:
        self.pc = pc

    def check_ready(self) -> bool:
        agent_url = self.pc.resolved_agent_url()
        if not agent_url:
            return False
        try:
            code, _ = _http_get_json(
                f"{agent_url}/status",
                token=self.pc.api_token,
                timeout=self.pc.probe_timeout_seconds,
            )
            return 200 <= code < 300
        except Exception:
            return False

    def trigger(self, request: TriggerRequest) -> TriggerResponse:
        agent_url = self.pc.resolved_agent_url()
        if not agent_url:
            return TriggerResponse(ok=False, status_code=0, message="未配置 PC agent_url 或 ip")

        payload = {
            "job_name": request.job_name,
            "auto_shutdown": request.auto_shutdown,
            "source": request.source,
            "tasks": request.tasks,
            "force": request.force,
            "skip_idle_wait": request.skip_idle_wait,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.pc.api_token:
            headers["Authorization"] = f"Bearer {self.pc.api_token}"
        req = urllib.request.Request(
            f"{agent_url}/run",
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                raw = resp.read().decode("utf-8")
                data = json.loads(raw) if raw else {}
                return TriggerResponse(
                    ok=200 <= resp.status < 300,
                    status_code=resp.status,
                    message=str(data.get("message", data.get("status", "accepted"))),
                    session_id=str(data.get("session_id", "")),
                )
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="ignore")
            return TriggerResponse(
                ok=False,
                status_code=e.code,
                message=f"HTTP {e.code}: {raw}",
            )
        except Exception as e:
            return TriggerResponse(ok=False, status_code=0, message=f"请求 PC Agent 异常: {e}")

    def cancel(self) -> TriggerResponse:
        agent_url = self.pc.resolved_agent_url()
        if not agent_url:
            return TriggerResponse(ok=False, status_code=0, message="未配置 PC agent_url 或 ip")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.pc.api_token:
            headers["Authorization"] = f"Bearer {self.pc.api_token}"
        req = urllib.request.Request(
            f"{agent_url}/cancel",
            data=b"{}",
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                raw = resp.read().decode("utf-8")
                data = json.loads(raw) if raw else {}
                return TriggerResponse(
                    ok=200 <= resp.status < 300,
                    status_code=resp.status,
                    message=str(data.get("message", "已发送取消指令")),
                )
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="ignore")
            try:
                msg = str(json.loads(raw).get("message", raw))
            except Exception:
                msg = raw
            return TriggerResponse(ok=False, status_code=e.code, message=msg or f"HTTP {e.code}")
        except Exception as e:
            return TriggerResponse(ok=False, status_code=0, message=f"请求 PC Agent 取消失败: {e}")


class SshTransport:
    """Optional SSH transport (invokes system ssh binary, zero third-party deps)."""

    def __init__(self, pc: PcTargetConfig) -> None:
        self.pc = pc

    def _base_ssh_cmd(self) -> list[str]:
        host = self.pc.resolved_ssh_host()
        target = f"{self.pc.ssh_user}@{host}" if self.pc.ssh_user else host
        cmd = [
            "ssh",
            "-p",
            str(self.pc.ssh_port),
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={max(2, int(self.pc.probe_timeout_seconds))}",
        ]
        if self.pc.ssh_key_path:
            cmd.extend(["-i", self.pc.ssh_key_path])
        cmd.append(target)
        return cmd

    def check_ready(self) -> bool:
        host = self.pc.resolved_ssh_host()
        if not host:
            return False
        return _tcp_probe(host, self.pc.ssh_port, timeout=self.pc.probe_timeout_seconds)

    def trigger(self, request: TriggerRequest) -> TriggerResponse:
        args = [self.pc.ssh_command, "--source", shlex.quote(request.source)]
        if request.auto_shutdown and request.source == "hub_wol":
            args.append("--auto-shutdown")
        if request.tasks:
            args.extend(["--tasks", shlex.quote(",".join(request.tasks))])
        if request.force:
            args.append("--force")
        if request.skip_idle_wait:
            args.append("--no-idle-wait")
        remote_cmd = " ".join(args)

        cmd = [*self._base_ssh_cmd(), remote_cmd]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            output = (proc.stdout or proc.stderr or "").strip()
            return TriggerResponse(
                ok=(proc.returncode == 0),
                status_code=proc.returncode,
                message=output or ("ok" if proc.returncode == 0 else f"ssh rc={proc.returncode}"),
            )
        except Exception as e:
            return TriggerResponse(ok=False, status_code=-1, message=f"SSH 触发异常: {e}")

    def cancel(self) -> TriggerResponse:
        cmd = [*self._base_ssh_cmd(), "shutdown /a"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
            return TriggerResponse(
                ok=(proc.returncode == 0),
                status_code=proc.returncode,
                message=(proc.stdout or proc.stderr or "已尝试通过 SSH 取消关机").strip(),
            )
        except Exception as e:
            return TriggerResponse(ok=False, status_code=-1, message=f"SSH 取消异常: {e}")


def create_transport(pc: PcTargetConfig) -> Transport:
    if pc.transport == "ssh":
        return SshTransport(pc)
    return HttpTransport(pc)
