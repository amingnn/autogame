"""局域网主机在线探测（纯 Python 标准库：优先二层 ARP，回退 ICMP 与 TCP）。"""

from __future__ import annotations

import errno
import ipaddress
import os
import select
import socket
import struct
import time
from pathlib import Path

from wol.wake import normalize_mac

DEFAULT_TCP_PORTS = (445, 135, 3389, 22)


def normalize_ip(raw_ip: object) -> str:
    """校验并规范化 IPv4 地址，空值返回空字符串。"""

    text = str(raw_ip or "").strip()
    if not text:
        return ""
    try:
        addr = ipaddress.IPv4Address(text)
    except ipaddress.AddressValueError as exc:
        raise ValueError(f"无效的 IPv4 地址：{raw_ip!r}") from exc
    if addr.is_unspecified or addr.is_multicast:
        raise ValueError(f"不支持的目标 IPv4 地址：{raw_ip!r}")
    return str(addr)


def lookup_ip_by_mac(mac: str, arp_table_path: Path = Path("/proc/net/arp")) -> str:
    """从 Linux ARP 表按 MAC 反查最近的局域网 IPv4（仅作未填 IP 时的辅助查找）。"""

    if not mac or not arp_table_path.is_file():
        return ""
    try:
        target_mac = normalize_mac(mac).lower()
    except ValueError:
        return ""
    try:
        lines = arp_table_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 4:
            continue
        ip_text, _, _, hw_addr = parts[:4]
        if hw_addr.lower() == target_mac:
            try:
                return normalize_ip(ip_text)
            except ValueError:
                continue
    return ""


def _resolve_outbound_interface(target_ip: str) -> tuple[str, str, bytes] | None:
    """查找通往目标 IPv4 的本机出口网卡名、本机 IPv4 与本机 MAC 字节。"""

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((target_ip, 9))
            local_ip = str(sock.getsockname()[0])
    except OSError:
        return None
    if not local_ip or local_ip.startswith("127.") or local_ip == "0.0.0.0":
        return None

    route_path = Path("/proc/net/route")
    net_root = Path("/sys/class/net")
    if not route_path.is_file() or not net_root.is_dir():
        return None

    target_int = struct.unpack("<I", socket.inet_aton(target_ip))[0]
    best_iface = ""
    best_mask = -1
    try:
        lines = route_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 8:
            continue
        iface, dest_hex, _, flags_hex, _, _, _, mask_hex = parts[:8]
        try:
            flags = int(flags_hex, 16)
            dest = int(dest_hex, 16)
            mask = int(mask_hex, 16)
        except ValueError:
            continue
        if not (flags & 0x1):  # RTF_UP
            continue
        if (target_int & mask) == (dest & mask):
            prefix_bits = bin(mask).count("1")
            if prefix_bits > best_mask:
                best_mask = prefix_bits
                best_iface = iface

    if not best_iface:
        return None
    try:
        mac_text = (net_root / best_iface / "address").read_text(encoding="utf-8").strip()
        mac_bytes = bytes.fromhex(mac_text.replace(":", ""))
        if len(mac_bytes) != 6 or mac_bytes == b"\x00" * 6:
            return None
    except (OSError, ValueError):
        return None
    return best_iface, local_ip, mac_bytes


def probe_arp(target_ip: str, timeout: float = 1.2) -> tuple[bool, str]:
    """发送二层 ARP 请求探测局域网主机（不受 Windows 防火墙拦截）。"""

    if not hasattr(socket, "AF_PACKET"):
        return False, ""
    outbound = _resolve_outbound_interface(target_ip)
    if outbound is None:
        return False, ""
    iface, local_ip, src_mac = outbound
    src_ip_bytes = socket.inet_aton(local_ip)
    dst_ip_bytes = socket.inet_aton(target_ip)

    eth_header = struct.pack("!6s6sH", b"\xff" * 6, src_mac, 0x0806)
    arp_payload = struct.pack(
        "!HHBBH6s4s6s4s",
        1,  # Ethernet
        0x0800,  # IPv4
        6,
        4,
        1,  # ARP Request
        src_mac,
        src_ip_bytes,
        b"\x00" * 6,
        dst_ip_bytes,
    )
    frame = eth_header + arp_payload

    try:
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
    except OSError:
        return False, ""
    try:
        sock.bind((iface, 0))
        sock.setblocking(False)
        sock.send(frame)
        deadline = time.monotonic() + max(0.2, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, ""
            readable, _, _ = select.select([sock], [], [], remaining)
            if not readable:
                return False, ""
            packet = sock.recv(2048)
            if len(packet) < 42:
                continue
            eth_type = struct.unpack("!H", packet[12:14])[0]
            if eth_type != 0x0806:
                continue
            opcode = struct.unpack("!H", packet[20:22])[0]
            sender_mac = packet[22:28]
            sender_ip = packet[28:32]
            if opcode == 2 and sender_ip == dst_ip_bytes:
                mac_str = ":".join(f"{b:02X}" for b in sender_mac)
                return True, mac_str
    except OSError:
        return False, ""
    finally:
        sock.close()


def _icmp_checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total = 0
    for idx in range(0, len(data), 2):
        total += (data[idx] << 8) + data[idx + 1]
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return (~total) & 0xFFFF


def probe_icmp(target_ip: str, timeout: float = 1.0) -> bool:
    """发送纯标准库 ICMP Echo 请求检测目标是否响应。"""

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    except OSError:
        return False
    ident = os.getpid() & 0xFFFF
    seq = int(time.monotonic() * 1000) & 0xFFFF
    payload = b"autogame-wol"
    header = struct.pack("!BBHHH", 8, 0, 0, ident, seq)
    checksum = _icmp_checksum(header + payload)
    packet = struct.pack("!BBHHH", 8, 0, checksum, ident, seq) + payload
    try:
        sock.setblocking(False)
        sock.sendto(packet, (target_ip, 0))
        deadline = time.monotonic() + max(0.2, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            readable, _, _ = select.select([sock], [], [], remaining)
            if not readable:
                return False
            raw, addr = sock.recvfrom(1024)
            if addr[0] != target_ip or len(raw) < 28:
                continue
            ihl = (raw[0] & 0x0F) * 4
            if len(raw) < ihl + 8:
                continue
            icmp_type, _, _, reply_id, reply_seq = struct.unpack("!BBHHH", raw[ihl : ihl + 8])
            if icmp_type == 0 and reply_id == ident and reply_seq == seq:
                return True
    except OSError:
        return False
    finally:
        sock.close()


def probe_tcp(target_ip: str, ports: tuple[int, ...] = DEFAULT_TCP_PORTS, timeout: float = 0.6) -> bool:
    """探测常见端口；连接成功或收到目标主机 RST（ECONNREFUSED）均可证明主机在线。"""

    for port in ports:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            code = sock.connect_ex((target_ip, port))
            if code in (0, errno.ECONNREFUSED):
                return True
        except OSError:
            continue
        finally:
            sock.close()
    return False


def probe_host_online(
    target_ip: str,
    *,
    mac: str = "",
    timeout: float = 1.2,
) -> dict[str, object]:
    """综合探测目标主机是否在线，返回 online、method、ip 和 mac。"""

    ip_text = ""
    if target_ip:
        try:
            ip_text = normalize_ip(target_ip)
        except ValueError:
            ip_text = ""
    if not ip_text and mac:
        ip_text = lookup_ip_by_mac(mac)
    if not ip_text:
        return {"online": False, "method": "", "ip": "", "mac": "", "checkable": False}

    arp_ok, arp_mac = probe_arp(ip_text, timeout=timeout)
    if arp_ok:
        return {"online": True, "method": "ARP", "ip": ip_text, "mac": arp_mac, "checkable": True}
    if probe_icmp(ip_text, timeout=min(timeout, 1.0)):
        return {"online": True, "method": "ICMP", "ip": ip_text, "mac": "", "checkable": True}
    if probe_tcp(ip_text, timeout=min(timeout, 0.5)):
        return {"online": True, "method": "TCP", "ip": ip_text, "mac": "", "checkable": True}
    return {"online": False, "method": "", "ip": ip_text, "mac": "", "checkable": True}
