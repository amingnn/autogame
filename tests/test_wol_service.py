"""测试 NAS 端 WOL 服务、网页接口与桌面端计划任务同步。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

# 支持直接运行测试文件与 unittest discover。
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from autogame.automation import scheduler
from autogame.automation.wol_sync import compute_wol_times, select_wol_adapter, shift_time
from autogame.desktop.bridge import DesktopBridge
from wol.server import DEFAULT_LISTEN_PORT, WolService, WolStateStore, create_http_server
from wol.store import DEFAULT_PROBE_INTERVAL_SECONDS, parse_probe_interval_seconds
from wol.wake import build_magic_packet, normalize_mac, parse_broadcast_targets, send_magic_packet

try:
    from rich.console import Console
    from rich.panel import Panel
except ImportError:  # pragma: no cover - 系统纯标准库环境回退
    Console = None  # type: ignore[assignment]
    Panel = None  # type: ignore[assignment]


BEIJING_TZ = timezone(timedelta(hours=8))


def _print_business_preview(title: str, lines: list[str]) -> None:
    """按 AGENT.md 规范打印被验证的业务结果预览。"""

    content = "\n".join(lines)
    if Console is not None and Panel is not None:
        Console(force_terminal=False, width=100).print(Panel(content, title=title, expand=False))
    else:
        print(f"=== {title} ===\n{content}\n")


class WolWakeUnitTests(unittest.TestCase):
    """验证魔术包构造、多广播地址解析和提前唤醒时间计算。"""

    def test_magic_packet_and_mac_normalization(self) -> None:
        self.assertEqual(normalize_mac("aa-bb-cc-dd-ee-ff"), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(normalize_mac("112233445566"), "11:22:33:44:55:66")
        packet = build_magic_packet("aa:bb:cc:dd:ee:ff")
        self.assertEqual(len(packet), 102)
        self.assertEqual(packet[:6], b"\xff" * 6)
        self.assertEqual(packet[6:], bytes.fromhex("AABBCCDDEEFF") * 16)
        with self.assertRaises(ValueError):
            normalize_mac("not-a-mac")

    def test_advance_time_shift_with_midnight_wrap(self) -> None:
        self.assertEqual(shift_time("07:00", 5), "06:55")
        self.assertEqual(shift_time("00:02", 5), "23:57")
        self.assertEqual(shift_time("00:00", 10), "23:50")
        self.assertEqual(
            compute_wol_times(["19:00", "07:00", "00:02", "07:00"], lead_minutes=5),
            ["06:55", "18:55", "23:57"],
        )

    def test_multi_broadcast_tolerates_single_target_failure(self) -> None:
        targets = parse_broadcast_targets("255.255.255.255, 192.168.1.255")
        self.assertEqual(targets, ["255.255.255.255", "192.168.1.255"])

        sent_calls: list[tuple[str, int]] = []

        class FakeSocket:
            def __enter__(self) -> "FakeSocket":
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def setsockopt(self, *args: object) -> None:
                return None

            def sendto(self, data: bytes, address: tuple[str, int]) -> int:
                if address[0] == "192.168.1.255":
                    raise OSError("network unreachable")
                sent_calls.append(address)
                return len(data)

        with patch("wol.wake.socket.socket", return_value=FakeSocket()):
            result = send_magic_packet("aa-bb-cc-dd-ee-ff", "255.255.255.255, 192.168.1.255", port=9, repeat=2)

        self.assertEqual(result["targets"], ["255.255.255.255"])
        self.assertIn("192.168.1.255", result["failed"])  # type: ignore[operator]
        self.assertEqual(sent_calls, [("255.255.255.255", 9), ("255.255.255.255", 9)])

    def test_select_wol_adapter_filters_virtual_and_prefers_route_and_wired(self) -> None:
        adapters = [
            {
                "name": "Tailscale",
                "description": "Tailscale Tunnel",
                "mac": "02-50-F2-00-00-01",
                "ipv4": [("100.125.192.20", 32)],
                "is_up": True,
                "is_physical": False,
                "is_wired": True,
            },
            {
                "name": "vEthernet (WSL)",
                "description": "Hyper-V Virtual Ethernet Adapter",
                "mac": "00-15-5D-11-22-33",
                "ipv4": [("172.24.0.1", 20)],
                "is_up": True,
                "is_physical": False,
                "is_wired": True,
            },
            {
                "name": "WLAN",
                "description": "Intel(R) Wi-Fi 6E AX211",
                "mac": "AA-BB-CC-00-00-02",
                "ipv4": [("192.168.31.88", 24)],
                "is_up": True,
                "is_physical": True,
                "is_wired": False,
            },
            {
                "name": "以太网",
                "description": "Realtek Gaming 2.5GbE Family Controller",
                "mac": "AA-BB-CC-00-00-01",
                "ipv4": [("192.168.31.66", 24)],
                "is_up": True,
                "is_physical": True,
                "is_wired": True,
            },
        ]
        # 通过 Tailscale 同步时路由 IP 为虚拟网卡，优先选物理有线网卡
        by_wired = select_wol_adapter(adapters, route_ip="100.125.192.20")
        self.assertEqual(by_wired["mac"], "AA:BB:CC:00:00:01")
        self.assertEqual(by_wired["broadcast"], "255.255.255.255, 192.168.31.255")

        # 若实际路由走 Wi-Fi，优先命中路由对应物理网卡
        by_route = select_wol_adapter(adapters, route_ip="192.168.31.88")
        self.assertEqual(by_route["mac"], "AA:BB:CC:00:00:02")
        self.assertEqual(by_route["broadcast"], "255.255.255.255, 192.168.31.255")


class WolEndToEndTests(unittest.TestCase):
    """端到端验证桌面端计划保存同步 -> NAS Docker HTTP 服务 -> 定时与手动 WOL 发送。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

        self.sent_packets: list[dict[str, object]] = []

        def fake_sender(mac: str, broadcast: str = "255.255.255.255", port: int = 9) -> dict[str, object]:
            record = {
                "mac": normalize_mac(mac),
                "port": port,
                "targets": parse_broadcast_targets(broadcast),
                "failed": {},
                "packet_bytes": 102,
                "repeat": 3,
            }
            self.sent_packets.append(record)
            return record

        self.current_now = datetime(2026, 12, 14, 6, 54, 30, tzinfo=BEIJING_TZ)
        self.store = WolStateStore(
            self.root / "wol-config.json",
            defaults={
                "mac": "AA:BB:CC:DD:EE:FF",
                "broadcast": "255.255.255.255, 192.168.1.255",
                "port": 9,
                "lead_minutes": 5,
                "timezone": "Asia/Shanghai",
            },
        )
        self.service = WolService(
            self.store,
            token="secret-nas-token",
            sender=fake_sender,
            now_fn=lambda: self.current_now,
            tz_name="Asia/Shanghai",
        )
        self.server = create_http_server(self.service, host="127.0.0.1", port=0)
        self.port = int(self.server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._shutdown_server)

    def _shutdown_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)

    def _http_json(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, object] | None = None,
        token: str | None = "secret-nas-token",
    ) -> dict[str, object]:
        headers: dict[str, str] = {}
        if token is not None:
            headers["X-WOL-Token"] = token
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        request = Request(f"{self.base_url}{path}", data=body, headers=headers, method=method)
        with urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_web_frontend_static_and_auth_guard(self) -> None:
        with urlopen(f"{self.base_url}/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("<title>游伴</title>", html)
        self.assertNotIn("AutoGame 游伴中枢", html)
        self.assertIn("favicon.ico", html)
        self.assertIn('src="icon.png"', html)

        with urlopen(f"{self.base_url}/manifest.json", timeout=5) as resp:
            manifest = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(manifest["theme_color"], "#007aff")
        icon_srcs = [item["src"] for item in manifest["icons"]]
        self.assertIn("/icon-192.png", icon_srcs)
        self.assertIn("/icon-512.png", icon_srcs)

        for asset_path, prefix in (
            ("/favicon.ico", b"\x00\x00\x01\x00"),
            ("/icon.png", b"\x89PNG\r\n\x1a\n"),
            ("/icon-180.png", b"\x89PNG\r\n\x1a\n"),
            ("/icon-192.png", b"\x89PNG\r\n\x1a\n"),
            ("/icon-512.png", b"\x89PNG\r\n\x1a\n"),
        ):
            with urlopen(f"{self.base_url}{asset_path}", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(resp.read().startswith(prefix), asset_path)

        health = self._http_json("/api/health", token=None)
        self.assertTrue(health["ok"])
        self.assertEqual(health["service"], "autogame-hub")
        self.assertEqual(health["port"], self.port)
        self.assertTrue(health["auth_required"])
        self.assertEqual(DEFAULT_LISTEN_PORT, 28864)

        with self.assertRaises(HTTPError) as ctx:
            self._http_json("/api/config", token="wrong-token")
        try:
            self.assertEqual(ctx.exception.code, 401)
        finally:
            ctx.exception.close()

    def test_desktop_schedule_sync_and_wol_trigger_flow(self) -> None:
        fake_program = self.root / "main.py"
        fake_program.write_text("# stub\n", encoding="utf-8")
        schedule_file = self.root / "schedule.json"
        override_file = self.root / "schedule-override.yaml"

        with (
            patch.object(scheduler, "SCHEDULE_CONFIG_FILE", schedule_file),
            patch.object(scheduler, "SCHEDULE_OVERRIDE_FILE", override_file),
            patch.object(scheduler, "_run_script", return_value="计划任务配置已更新。"),
        ):
            bridge = DesktopBridge(None)  # type: ignore[arg-type]
            # 1. 桌面端保存计划任务（含默认提前 5 分钟配置）
            save_response = bridge.update_schedule_config({
                "enabled": True,
                "times": ["07:00", "19:00", "00:02"],
                "program": str(fake_program),
                "arguments": "-a -s",
                "working_directory": str(self.root),
                "wake_to_run": True,
                "run_on_battery": True,
                "execution_limit_hours": 2,
                "multiple_instances": "IgnoreNew",
                "config_overrides": [],
                "wol_sync": {
                    "enabled": True,
                    "url": self.base_url,
                    "lead_minutes": 5,
                    "token": "secret-nas-token",
                },
            })
            self.assertTrue(save_response["ok"], save_response)
            saved_data = save_response["data"]
            assert isinstance(saved_data, dict)
            # 返回给桌面的 token 必须是掩码
            self.assertEqual(saved_data["wol_sync"]["token"], "********")
            self.assertTrue(saved_data["wol_sync"]["token_configured"])
            self.assertTrue(saved_data["wol_sync_result"]["synced"])
            self.assertEqual(saved_data["wol_sync_result"]["wol_times"], ["06:55", "18:55", "23:57"])

            # 2. 验证 NAS 端通过 HTTP API 查询到的配置已同步
            nas_config = self._http_json("/api/config")["data"]
            assert isinstance(nas_config, dict)
            self.assertTrue(nas_config["enabled"])
            self.assertEqual(nas_config["schedule_times"], ["00:02", "07:00", "19:00"])
            self.assertEqual(nas_config["wol_times"], ["06:55", "18:55", "23:57"])
            self.assertEqual(nas_config["lead_minutes"], 5)

            # 3. 到达 06:55 时后台调度触发一次 WOL，同一分钟内不重复发送
            self.assertEqual(self.service.tick(self.current_now), [])
            self.current_now = datetime(2026, 12, 14, 6, 55, 5, tzinfo=BEIJING_TZ)
            fired = self.service.tick(self.current_now)
            self.assertEqual(len(fired), 1)
            self.assertEqual(self.service.tick(datetime(2026, 12, 14, 6, 55, 45, tzinfo=BEIJING_TZ)), [])

            # 4. 网页端手动立即发送 WOL 包
            manual_resp = self._http_json("/api/wake", method="POST", payload={})
            self.assertTrue(manual_resp["ok"])
            self.assertEqual(len(self.sent_packets), 2)

            # 5. 桌面端修改提前时间为 10 分钟且保留掩码密钥，再次自动同步
            update_resp = bridge.update_schedule_config({
                "enabled": True,
                "times": ["08:00"],
                "program": str(fake_program),
                "arguments": "-a -s",
                "working_directory": str(self.root),
                "wake_to_run": True,
                "run_on_battery": True,
                "execution_limit_hours": 2,
                "multiple_instances": "IgnoreNew",
                "config_overrides": [],
                "wol_sync": {
                    "enabled": True,
                    "url": self.base_url,
                    "lead_minutes": 10,
                    "token": "********",
                },
            })
            self.assertTrue(update_resp["ok"])
            self.assertEqual(update_resp["data"]["wol_sync_result"]["wol_times"], ["07:50"])

            # 6. 桌面端手动点击“立即同步”
            manual_sync = bridge.sync_wol_schedule({
                "enabled": True,
                "times": ["08:00", "20:30"],
                "wol_sync": {
                    "enabled": True,
                    "url": self.base_url,
                    "lead_minutes": 5,
                    "token": "********",
                },
            })
            self.assertTrue(manual_sync["ok"])
            self.assertEqual(manual_sync["data"]["wol_times"], ["07:55", "20:25"])

            final_config = self._http_json("/api/config")["data"]
            assert isinstance(final_config, dict)
            self.assertEqual(final_config["wol_times"], ["07:55", "20:25"])
            self.assertEqual(len(final_config["history"]), 2)

        _print_business_preview(
            "NAS WOL 同步与唤醒业务预览",
            [
                f"NAS 地址：{self.base_url}",
                f"目标设备：{final_config['mac']}  广播：{final_config['broadcast']}  端口：{final_config['port']}",
                f"同步计划时间：{final_config['schedule_times']}（提前 {final_config['lead_minutes']} 分钟）",
                f"实际唤醒时间：{final_config['wol_times']}  下次唤醒：{final_config['next_wake_at']}",
                f"定时触发结果：06:55 发送成功（同分钟去重验证通过）",
                f"手动触发结果：网页接口 POST /api/wake 发送成功，历史记录共 {len(final_config['history'])} 条",
                f"桌面端提示：{save_response['message']}",
            ],
        )

    def test_unreachable_nas_does_not_fail_local_schedule_save(self) -> None:
        fake_program = self.root / "main.py"
        fake_program.write_text("# stub\n", encoding="utf-8")
        schedule_file = self.root / "schedule.json"
        override_file = self.root / "schedule-override.yaml"

        with (
            patch.object(scheduler, "SCHEDULE_CONFIG_FILE", schedule_file),
            patch.object(scheduler, "SCHEDULE_OVERRIDE_FILE", override_file),
            patch.object(scheduler, "_run_script", return_value="计划任务配置已更新。"),
            patch("autogame.automation.wol_sync.requests.post", side_effect=OSError("connection refused")),
        ):
            result = scheduler.set_schedule_config({
                "enabled": True,
                "times": ["07:00"],
                "program": str(fake_program),
                "arguments": "-a -s",
                "working_directory": str(self.root),
                "wake_to_run": True,
                "run_on_battery": True,
                "execution_limit_hours": 2,
                "multiple_instances": "IgnoreNew",
                "config_overrides": [],
                "wol_sync": {
                    "enabled": True,
                    "url": "http://192.0.2.10:8090",
                    "lead_minutes": 5,
                    "token": "",
                },
            })

        self.assertTrue(schedule_file.is_file())
        self.assertFalse(result["wol_sync_result"]["synced"])  # type: ignore[index]
        self.assertIn("connection refused", str(result["wol_sync_result"]["error"]))  # type: ignore[index]

    def test_auto_detected_mac_fills_empty_nas_without_clobbering_manual_override(self) -> None:
        fresh_store = WolStateStore(
            self.root / "fresh-wol.json",
            defaults={"mac": "", "broadcast": "255.255.255.255", "port": 9, "lead_minutes": 5},
        )
        fresh_service = WolService(fresh_store, token="", now_fn=lambda: self.current_now, tz_name="Asia/Shanghai")

        # 首次同步自动填入 PC 物理网卡 MAC 与局域网广播地址
        snap1 = fresh_service.sync_schedule({
            "enabled": True,
            "schedule_times": ["07:00"],
            "lead_minutes": 5,
            "detected_mac": "11:22:33:44:55:66",
            "detected_broadcast": "255.255.255.255, 192.168.31.255",
        })
        self.assertEqual(snap1["mac"], "11:22:33:44:55:66")
        self.assertEqual(snap1["broadcast"], "255.255.255.255, 192.168.31.255")

        # 网页端手动改过 MAC 后，后续 PC 自动探测不再覆盖手动配置
        fresh_service.update_config({"mac": "DE:AD:BE:EF:00:01", "broadcast": "192.168.31.255"})
        snap2 = fresh_service.sync_schedule({
            "enabled": True,
            "schedule_times": ["08:00"],
            "lead_minutes": 5,
            "detected_mac": "11:22:33:44:55:66",
            "detected_broadcast": "255.255.255.255, 192.168.31.255",
        })
        self.assertEqual(snap2["mac"], "DE:AD:BE:EF:00:01")
        self.assertEqual(snap2["broadcast"], "192.168.31.255")

    def test_wake_confirmation_and_shutdown_verification_state_machine(self) -> None:
        import time

        probe_online = {"value": False}

        def fake_prober(ip: str, *, mac: str = "") -> dict[str, object]:
            return {
                "online": probe_online["value"],
                "method": "ARP" if probe_online["value"] else "",
                "ip": ip or "192.168.31.100",
                "mac": mac,
                "checkable": True,
            }

        def fake_sender(mac: str, broadcast: str = "255.255.255.255", port: int = 9) -> dict[str, object]:
            return {
                "mac": normalize_mac(mac),
                "port": port,
                "targets": parse_broadcast_targets(broadcast),
                "failed": {},
                "packet_bytes": 102,
                "repeat": 1,
            }

        store = WolStateStore(
            self.root / "state-machine.json",
            defaults={
                "mac": "AA:BB:CC:DD:EE:FF",
                "ip": "192.168.31.100",
                "shutdown_verify_seconds": 5,
                "wake_verify_seconds": 10,
            },
        )
        svc = WolService(
            store,
            token="",
            sender=fake_sender,
            prober=fake_prober,
            now_fn=lambda: self.current_now,
            tz_name="Asia/Shanghai",
            wake_poll_interval=0.05,
            shutdown_confirm_interval=0.05,
            shutdown_confirm_attempts=2,
        )
        self.addCleanup(svc.stop_scheduler)

        # 1. 发 WOL 进入 waking，随后 ARP 探测在线确认唤醒成功
        svc.trigger_wake(trigger="manual")
        self.assertEqual(svc.get_snapshot()["device_state"], "waking")
        probe_online["value"] = True
        for _ in range(30):
            if svc.get_snapshot()["device_state"] == "online":
                break
            time.sleep(0.05)
        self.assertEqual(svc.get_snapshot()["device_state"], "online")
        self.assertFalse(svc.get_snapshot()["wake_warning"])

        # 2. 再次发 WOL 进入 waking，收到 PC session_started 立即确认在线
        probe_online["value"] = False
        svc.trigger_wake(trigger="manual")
        self.assertEqual(svc.get_snapshot()["device_state"], "waking")
        snap = svc.handle_event({"event": "session_started", "detail": "任务开始"})
        self.assertEqual(snap["device_state"], "online")

        # 3. 收到关机通知，设定等待后探测已离线 -> 确认为 offline
        svc.store.update(lambda s: {**s, "shutdown_verify_seconds": 0})
        probe_online["value"] = False
        snap_sd = svc.handle_event({"event": "power_scheduled", "action": "shutdown", "delay_seconds": 0})
        self.assertEqual(snap_sd["device_state"], "shutting_down")
        for _ in range(30):
            if svc.get_snapshot()["device_state"] == "offline":
                break
            time.sleep(0.05)
        self.assertEqual(svc.get_snapshot()["device_state"], "offline")
        self.assertFalse(svc.get_snapshot()["wake_warning"])

        # 4. 收到关机通知但用户手动取消导致仍在线 -> 校验后标记 online + wake_warning=True
        probe_online["value"] = True
        svc.handle_event({"event": "power_scheduled", "action": "shutdown", "delay_seconds": 0})
        for _ in range(40):
            cur = svc.get_snapshot()
            if cur["device_state"] == "online" and cur["wake_warning"]:
                break
            time.sleep(0.05)
        cur = svc.get_snapshot()
        self.assertEqual(cur["device_state"], "online")
        self.assertTrue(cur["wake_warning"])

        # 5. 收到关机后 PC 主动上报取消关机 -> 立刻取消校验并保持在线（无告警）
        svc.store.update(lambda s: {**s, "shutdown_verify_seconds": 60})
        svc.handle_event({"event": "power_scheduled", "action": "shutdown", "delay_seconds": 60})
        self.assertEqual(svc.get_snapshot()["device_state"], "shutting_down")
        canceled = svc.handle_event({"event": "power_canceled", "action": "shutdown"})
        self.assertEqual(canceled["device_state"], "online")
        self.assertFalse(canceled["wake_warning"])

    def test_nas_schedule_mode_enqueues_run_all_with_completion_action(self) -> None:
        sent_count = {"n": 0}

        def fake_sender(mac: str, broadcast: str = "255.255.255.255", port: int = 9) -> dict[str, object]:
            sent_count["n"] += 1
            return {
                "mac": normalize_mac(mac),
                "port": port,
                "targets": parse_broadcast_targets(broadcast),
                "failed": {},
                "packet_bytes": 102,
                "repeat": 1,
            }

        now_box = [datetime(2026, 12, 15, 7, 55, 10, tzinfo=BEIJING_TZ)]
        store = WolStateStore(
            self.root / "nas-schedule.json",
            defaults={
                "mac": "AA:BB:CC:DD:EE:FF",
                "schedule_mode": "nas",
                "scheduled_completion_action": "hibernate",
                "server_chan_enabled": False,
            },
        )
        svc = WolService(store, token="", sender=fake_sender, now_fn=lambda: now_box[0], tz_name="Asia/Shanghai")
        self.assertEqual(svc.get_snapshot()["lead_minutes"], 0)
        svc.sync_schedule({
            "enabled": True,
            "schedule_times": ["08:00"],
            "schedule_mode": "nas",
            "scheduled_completion_action": "hibernate",
        })

        # 1. nas 默认 lead_minutes=0：next_wake_at 与 next_schedule_at 均对齐 08:00；07:55 不触发
        snap_before = svc.get_snapshot(datetime(2026, 12, 15, 7, 50, 0, tzinfo=BEIJING_TZ))
        self.assertEqual(snap_before["next_wake_at"], "2026-12-15T08:00:00+08:00")
        self.assertEqual(snap_before["next_schedule_at"], "2026-12-15T08:00:00+08:00")

        self.assertEqual(svc.tick(now_box[0]), [])
        self.assertEqual(sent_count["n"], 0)
        self.assertEqual(svc.shadow_store.list_pending_commands(now_box[0]), [])
        self.assertEqual(svc.get_snapshot()["device_state"], "offline")

        # 到达 08:00 整点（离线）：一步直接发 WOL 并入队 run_all
        now_box[0] = datetime(2026, 12, 15, 8, 0, 5, tzinfo=BEIJING_TZ)
        fired_run = svc.tick(now_box[0])
        self.assertEqual(len(fired_run), 1)
        self.assertEqual(sent_count["n"], 1)
        self.assertEqual(fired_run[0]["scheduled_command"]["action"], "run_all")
        self.assertEqual(fired_run[0]["scheduled_command"]["completion_action"], "hibernate")
        self.assertEqual(svc.get_snapshot()["device_state"], "waking")

        # PC 上线拉取长轮询立刻领取该定时指令
        poll_res = svc.poll_agent({"agent_id": "pc-1", "timeout_seconds": 1})
        self.assertEqual(len(poll_res["commands"]), 1)
        self.assertEqual(poll_res["commands"][0]["action"], "run_all")
        self.assertEqual(poll_res["commands"][0]["completion_action"], "hibernate")

        # 2. nas 显式设置 lead_minutes=5：离线时 07:55 仅唤醒不入队，08:00 入队不重发 WOL
        svc.update_config({"lead_minutes": 5, "schedule_times": ["08:00"]})
        svc.store.update(lambda s: {**s, "device_state": "offline"})
        snap_lead = svc.get_snapshot(datetime(2026, 12, 16, 7, 50, 0, tzinfo=BEIJING_TZ))
        self.assertEqual(snap_lead["next_wake_at"], "2026-12-16T07:55:00+08:00")
        self.assertEqual(snap_lead["next_schedule_at"], "2026-12-16T08:00:00+08:00")

        now_box[0] = datetime(2026, 12, 16, 7, 55, 5, tzinfo=BEIJING_TZ)
        fired_prewake = svc.tick(now_box[0])
        self.assertEqual(len(fired_prewake), 1)
        self.assertEqual(sent_count["n"], 2)
        self.assertNotIn("scheduled_command", fired_prewake[0])
        self.assertEqual(svc.shadow_store.list_pending_commands(now_box[0]), [])

        now_box[0] = datetime(2026, 12, 16, 8, 0, 5, tzinfo=BEIJING_TZ)
        fired_after_prewake = svc.tick(now_box[0])
        self.assertEqual(len(fired_after_prewake), 1)
        self.assertEqual(sent_count["n"], 2)
        self.assertEqual(fired_after_prewake[0]["scheduled_command"]["action"], "run_all")

        # 3. PC Agent 已在线时到达次日 07:55：静默等待不提前启动；到达 08:00 整点直接派发 run_all 且不发 WOL
        now_box[0] = datetime(2026, 12, 17, 7, 55, 5, tzinfo=BEIJING_TZ)
        svc.handle_agent_heartbeat({"agent_id": "pc-1", "hostname": "WIN-PC"})
        self.assertEqual(svc.tick(now_box[0]), [])
        self.assertEqual(sent_count["n"], 2)
        self.assertEqual(svc.shadow_store.list_pending_commands(now_box[0]), [])

        now_box[0] = datetime(2026, 12, 17, 8, 0, 5, tzinfo=BEIJING_TZ)
        svc.handle_agent_heartbeat({"agent_id": "pc-1", "hostname": "WIN-PC"})
        fired_online = svc.tick(now_box[0])
        self.assertEqual(len(fired_online), 1)
        self.assertFalse(fired_online[0]["woke"])
        self.assertTrue(fired_online[0]["agent_connected"])
        self.assertEqual(fired_online[0]["scheduled_command"]["action"], "run_all")
        self.assertEqual(sent_count["n"], 2)

        # 4. 切为 local 模式后 next_wake_at 回到提前时间 07:55，到达 07:55 仅发送 WOL 不入队 run_all
        svc.update_config({"schedule_mode": "local"})
        svc.handle_event({"event": "agent_offline"})
        for cmd in svc.shadow_store.list_pending_commands(now_box[0]):
            svc.handle_agent_ack({"request_id": cmd["request_id"], "status": "completed"})
        snap_local = svc.get_snapshot(datetime(2026, 12, 18, 7, 50, 0, tzinfo=BEIJING_TZ))
        self.assertEqual(snap_local["next_wake_at"], "2026-12-18T07:55:00+08:00")
        now_box[0] = datetime(2026, 12, 18, 7, 55, 5, tzinfo=BEIJING_TZ)
        fired_local = svc.tick(now_box[0])
        self.assertEqual(len(fired_local), 1)
        self.assertEqual(sent_count["n"], 3)
        self.assertNotIn("scheduled_command", fired_local[0])
        self.assertEqual(svc.shadow_store.list_pending_commands(now_box[0]), [])

        # 5. 切回 nas 模式且 lead_minutes=0，若 07:59:30 已处于新鲜 waking 状态：08:00 只入队 run_all 不重复发送 WOL
        svc.update_config({"schedule_mode": "nas", "lead_minutes": 0, "schedule_times": ["08:00"]})
        now_box[0] = datetime(2026, 12, 19, 7, 59, 30, tzinfo=BEIJING_TZ)
        svc.trigger_wake(trigger="manual")
        self.assertEqual(sent_count["n"], 4)
        now_box[0] = datetime(2026, 12, 19, 8, 0, 5, tzinfo=BEIJING_TZ)
        fired_waking = svc.tick(now_box[0])
        self.assertEqual(len(fired_waking), 1)
        self.assertEqual(sent_count["n"], 4)
        self.assertFalse(fired_waking[0]["woke"])
        self.assertEqual(fired_waking[0]["scheduled_command"]["action"], "run_all")

    def test_power_scheduled_uses_explicit_delay_or_synced_autogame_delay(self) -> None:
        store = WolStateStore(
            self.root / "delay-sync.json",
            defaults={
                "mac": "AA:BB:CC:DD:EE:FF",
                "ip": "192.168.31.150",
                "shutdown_verify_seconds": 60,
            },
        )
        now = datetime(2026, 12, 20, 20, 0, 0, tzinfo=BEIJING_TZ)
        svc = WolService(store, token="", now_fn=lambda: now, tz_name="Asia/Shanghai")
        self.addCleanup(svc.stop_scheduler)

        # 1. 支持 0..86400 校验范围
        self.assertEqual(svc.update_config({"shutdown_verify_seconds": 0})["shutdown_verify_seconds"], 0)
        self.assertEqual(svc.update_config({"shutdown_verify_seconds": 86400})["shutdown_verify_seconds"], 86400)
        svc.update_config({"shutdown_verify_seconds": 60})

        # 2. 显式传入 delay_seconds=12 时直接使用 12 秒，不再被旧默认 60 秒拉大
        snap1 = svc.handle_event({"event": "power_scheduled", "action": "shutdown", "delay_seconds": 12})
        self.assertEqual(snap1["expected_verify_at"], "2026-12-20T20:00:12+08:00")

        # 3. 游伴配置补丁修改 completion_action_delay_seconds=180 时自动同步 shutdown_verify_seconds
        svc.update_shadow_autogame({"patch": {"system": {"completion_action_delay_seconds": 180}}})
        self.assertEqual(svc.get_snapshot()["shutdown_verify_seconds"], 180)

        # 4. 省略 delay_seconds 时采用同步后的 180 秒
        snap2 = svc.handle_event({"event": "power_scheduled", "action": "sleep"})
        self.assertEqual(snap2["expected_verify_at"], "2026-12-20T20:03:00+08:00")

    def test_background_probe_double_confirm_zero_write_and_interval_validation(self) -> None:
        # 1. probe_interval_seconds 参数校验
        self.assertEqual(DEFAULT_PROBE_INTERVAL_SECONDS, 30)
        self.assertEqual(parse_probe_interval_seconds(0), 0)
        self.assertEqual(parse_probe_interval_seconds(10), 10)
        self.assertEqual(parse_probe_interval_seconds(3600), 3600)
        for bad in (True, False, -1, 1, 9, 3601, "abc"):
            with self.assertRaises(ValueError, msg=f"应拒绝非法探测间隔：{bad!r}"):
                parse_probe_interval_seconds(bad)

        # 2. 后台探测：稳态零写盘、Agent 在线跳过 ARP、在线->离线二次确认、Agent 超时回落离线
        probe_calls: list[str] = []
        probe_seq: list[bool] = [True]

        def fake_prober(ip: str, *, mac: str = "") -> dict[str, object]:
            probe_calls.append(ip)
            online = probe_seq.pop(0) if len(probe_seq) > 1 else probe_seq[0]
            return {
                "online": online,
                "method": "ARP" if online else "",
                "ip": ip,
                "mac": mac,
                "checkable": True,
            }

        now_box = [datetime(2026, 12, 20, 10, 0, 0, tzinfo=BEIJING_TZ)]
        store = WolStateStore(
            self.root / "bg-probe.json",
            defaults={
                "mac": "AA:BB:CC:DD:EE:FF",
                "ip": "192.168.31.120",
                "device_state": "offline",
                "probe_interval_seconds": 30,
            },
        )
        write_count = {"n": 0}
        orig_update = store.update

        def counted_update(mutator):  # type: ignore[no-untyped-def]
            write_count["n"] += 1
            return orig_update(mutator)

        store.update = counted_update  # type: ignore[method-assign]
        svc = WolService(
            store,
            token="",
            prober=fake_prober,
            now_fn=lambda: now_box[0],
            tz_name="Asia/Shanghai",
            agent_timeout_seconds=30.0,
            probe_confirm_delay=0.0,
        )

        # 离线 -> 在线：写盘 1 次
        res_on = svc.probe_background_once()
        self.assertTrue(res_on["online"])
        self.assertEqual(svc.get_snapshot()["device_state"], "online")
        self.assertEqual(write_count["n"], 1)

        # 稳态仍在线：不重复写盘
        res_steady = svc.probe_background_once()
        self.assertTrue(res_steady["online"])
        self.assertEqual(write_count["n"], 1)

        # 在线 -> 首次探测离线但二次确认在线：防抖不翻转、不写盘
        probe_seq[:] = [False, True]
        res_flap = svc.probe_background_once()
        self.assertTrue(res_flap["online"])
        self.assertEqual(svc.get_snapshot()["device_state"], "online")
        self.assertEqual(write_count["n"], 1)

        # 在线 -> 两次探测均离线：确认离线并写盘
        probe_seq[:] = [False, False]
        res_off = svc.probe_background_once()
        self.assertFalse(res_off["online"])
        self.assertEqual(svc.get_snapshot()["device_state"], "offline")
        self.assertEqual(write_count["n"], 2)

        # 稳态仍离线：不再写盘
        res_steady_off = svc.probe_background_once()
        self.assertFalse(res_steady_off["online"])
        self.assertEqual(write_count["n"], 2)

        # Agent 在线时跳过底层 ARP 探测
        probe_calls.clear()
        svc.handle_agent_heartbeat({"agent_id": "pc-probe", "hostname": "WIN-PC"})
        self.assertTrue(svc.is_agent_connected(now_box[0]))
        res_agent = svc.probe_background_once()
        self.assertTrue(res_agent["online"])
        self.assertEqual(res_agent["method"], "Agent")
        self.assertEqual(probe_calls, [])

        # Agent 超时后清理内存在线态并探测为 offline
        now_box[0] = now_box[0] + timedelta(seconds=60)
        probe_seq[:] = [False, False]
        res_timeout = svc.probe_background_once()
        self.assertFalse(res_timeout["online"])
        self.assertFalse(svc.is_agent_connected(now_box[0]))
        self.assertEqual(svc.get_snapshot()["device_state"], "offline")
        self.assertGreaterEqual(len(probe_calls), 1)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)
