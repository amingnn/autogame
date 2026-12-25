"""Wake-on-LAN 魔术包构造、发送与提前唤醒时间计算。"""

from __future__ import annotations

import re
import socket
from collections.abc import Iterable


TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
DEFAULT_BROADCAST = "255.255.255.255"
DEFAULT_PORT = 9
DEFAULT_LEAD_MINUTES = 0


def normalize_mac(mac: str) -> str:
    """校验并格式化 MAC 地址为大写冒号分隔形式。"""

    cleaned = re.sub(r"[:\-\.\s]", "", str(mac or "")).upper()
    if len(cleaned) != 12 or not re.fullmatch(r"[0-9A-F]{12}", cleaned):
        raise ValueError(f"无效的 MAC 地址：{mac!r}")
    return ":".join(cleaned[index : index + 2] for index in range(0, 12, 2))


def build_magic_packet(mac: str) -> bytes:
    """构造标准 102 字节 WOL 魔术包。"""

    normalized = normalize_mac(mac)
    mac_bytes = bytes.fromhex(normalized.replace(":", ""))
    return b"\xff" * 6 + mac_bytes * 16


def parse_broadcast_targets(broadcast: str | None) -> list[str]:
    """解析逗号或空白分隔的广播地址列表，留空时回退全局广播地址。"""

    raw = str(broadcast or "").strip()
    if not raw:
        return [DEFAULT_BROADCAST]
    targets: list[str] = []
    for part in re.split(r"[,;\s]+", raw):
        item = part.strip()
        if item and item not in targets:
            targets.append(item)
    return targets or [DEFAULT_BROADCAST]


def shift_time(time_str: str, lead_minutes: int) -> str:
    """将 HH:mm 每日时间提前指定分钟数，自动跨日回绕。"""

    text = str(time_str or "").strip()
    if not TIME_PATTERN.fullmatch(text):
        raise ValueError(f"无效的时间格式（应为 HH:mm）：{time_str!r}")
    if isinstance(lead_minutes, bool) or not isinstance(lead_minutes, int):
        raise ValueError("提前时间必须是整数分钟")
    if not 0 <= lead_minutes <= 1440:
        raise ValueError("提前时间必须在 0 到 1440 分钟之间")
    hour, minute = (int(part) for part in text.split(":", 1))
    total_minutes = (hour * 60 + minute - lead_minutes) % 1440
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def normalize_times(times: Iterable[object]) -> list[str]:
    """校验、去重并排序 HH:mm 时间列表。"""

    normalized: list[str] = []
    for value in times:
        text = str(value or "").strip()
        if not text:
            continue
        if not TIME_PATTERN.fullmatch(text):
            raise ValueError(f"无效的时间格式（应为 HH:mm）：{value!r}")
        if text not in normalized:
            normalized.append(text)
    return sorted(normalized)


def compute_wol_times(schedule_times: Iterable[object], lead_minutes: int = DEFAULT_LEAD_MINUTES) -> list[str]:
    """根据计划任务时间与提前分钟数计算排序去重后的唤醒时间列表。"""

    base_times = normalize_times(schedule_times)
    shifted = {shift_time(item, lead_minutes) for item in base_times}
    return sorted(shifted)


def send_magic_packet(
    mac: str,
    broadcast: str = DEFAULT_BROADCAST,
    port: int = DEFAULT_PORT,
    *,
    repeat: int = 3,
) -> dict[str, object]:
    """通过 UDP 广播发送 WOL 魔术包，支持多个广播地址单点容错。"""

    normalized_mac = normalize_mac(mac)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("UDP 端口必须在 1 到 65535 之间")
    if repeat < 1 or repeat > 10:
        raise ValueError("发送次数必须在 1 到 10 之间")

    packet = build_magic_packet(normalized_mac)
    targets = parse_broadcast_targets(broadcast)
    succeeded: list[str] = []
    failed: dict[str, str] = {}

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for target in targets:
            try:
                for _ in range(repeat):
                    sock.sendto(packet, (target, port))
                succeeded.append(target)
            except OSError as exc:
                failed[target] = str(exc)

    if not succeeded:
        detail = "；".join(f"{host}: {reason}" for host, reason in failed.items())
        raise RuntimeError(f"WOL 广播发送失败：{detail or '无可用广播地址'}")

    return {
        "mac": normalized_mac,
        "port": port,
        "targets": succeeded,
        "failed": failed,
        "packet_bytes": len(packet),
        "repeat": repeat,
    }
