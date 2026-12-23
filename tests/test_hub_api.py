"""测试 NAS 中枢全部 HTTP API、长轮询条件变量唤醒、配置影子存储与零第三方依赖红线。"""

from __future__ import annotations

import ast
import base64
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from wol.http_api import MAX_REQUEST_BODY_BYTES, create_http_server
from wol.server import DEFAULT_LISTEN_PORT, ShadowStore, WolService, WolStateStore
from wol.wake import normalize_mac, parse_broadcast_targets

try:
    from rich.console import Console
    from rich.panel import Panel
except ImportError:  # pragma: no cover
    Console = None  # type: ignore[assignment]
    Panel = None  # type: ignore[assignment]


BEIJING_TZ = timezone(timedelta(hours=8))


def _print_preview(title: str, lines: list[str]) -> None:
    content = "\n".join(lines)
    if Console is not None and Panel is not None:
        Console(force_terminal=False, width=108).print(Panel(content, title=title, expand=False))
    else:
        print(f"=== {title} ===\n{content}\n")


class HubArchitectureComplianceTests(unittest.TestCase):
    """验证零第三方依赖、默认端口 28864 与容器配置红线。"""

    def test_wol_package_uses_only_python_stdlib(self) -> None:
        wol_dir = PROJECT_ROOT / "wol"
        stdlib_names = set(sys.stdlib_module_names)
        for py_file in sorted(wol_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        self.assertIn(top, stdlib_names | {"wol"}, f"{py_file.name} 导入了非标准库：{top}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        continue
                    top = (node.module or "").split(".", 1)[0]
                    self.assertIn(top, stdlib_names | {"wol"}, f"{py_file.name} 导入了非标准库：{top}")

    def test_default_port_and_server_chan_default_enabled(self) -> None:
        self.assertEqual(DEFAULT_LISTEN_PORT, 28864)
        self.assertEqual(MAX_REQUEST_BODY_BYTES, 2 * 1024 * 1024)

        dockerfile = (PROJECT_ROOT / "wol" / "Dockerfile").read_text(encoding="utf-8")
        compose = (PROJECT_ROOT / "wol" / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("WOL_LISTEN_PORT=28864", dockerfile)
        self.assertIn("EXPOSE 28864", dockerfile)
        self.assertIn('WOL_LISTEN_PORT: "28864"', compose)
        self.assertIn('WOL_SERVER_CHAN_ENABLED: "true"', compose)
        self.assertIn("false", compose)

        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.pop("WOL_SERVER_CHAN_ENABLED", None)
            try:
                store = WolStateStore(Path(tmp) / "wol-config.json")
                self.assertTrue(store.read()["server_chan_enabled"])
            finally:
                if old_env is not None:
                    os.environ["WOL_SERVER_CHAN_ENABLED"] = old_env


class HubApiTests(unittest.TestCase):
    """覆盖 docs/hub-protocol.md 第 2 节全部中枢 API 与长轮询并发行为。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.sent_packets: list[dict[str, object]] = []

        def fake_sender(mac: str, broadcast: str = "255.255.255.255", port: int = 9) -> dict[str, object]:
            rec = {
                "mac": normalize_mac(mac),
                "port": port,
                "targets": parse_broadcast_targets(broadcast),
                "failed": {},
                "packet_bytes": 102,
                "repeat": 3,
            }
            self.sent_packets.append(rec)
            return rec

        self.current_now = datetime(2026, 12, 17, 18, 0, 0, tzinfo=BEIJING_TZ)
        self.store = WolStateStore(
            self.root / "wol-config.json",
            defaults={
                "mac": "AA:BB:CC:DD:EE:FF",
                "ip": "192.168.1.88",
                "broadcast": "255.255.255.255, 192.168.1.255",
                "server_chan_enabled": False,
                "timezone": "Asia/Shanghai",
            },
        )
        self.service = WolService(
            self.store,
            token="hub-secret-token",
            sender=fake_sender,
            prober=lambda ip, mac="": {"online": False, "method": "", "ip": ip, "mac": mac, "checkable": True},
            now_fn=lambda: self.current_now,
            tz_name="Asia/Shanghai",
            auto_radar=False,
        )
        self.server = create_http_server(self.service, host="127.0.0.1", port=0)
        self.port = int(self.server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._shutdown)

    def _shutdown(self) -> None:
        self.service.stop_scheduler()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, object] | None = None,
        token: str | None = "hub-secret-token",
        use_bearer: bool = False,
        timeout: float = 10.0,
    ) -> tuple[int, dict[str, object]]:
        headers: dict[str, str] = {}
        if token is not None:
            if use_bearer:
                headers["Authorization"] = f"Bearer {token}"
            else:
                headers["X-WOL-Token"] = token
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(f"{self.base_url}{path}", data=body, headers=headers, method=method)
        try:
            with urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8")
                parsed = json.loads(raw) if raw else {}
                return exc.code, parsed
            finally:
                exc.close()

    def test_auth_headers_and_config_secret_masking(self) -> None:
        # /api/health 无需鉴权
        status, health = self._request("/api/health", token=None)
        self.assertEqual(status, 200)
        self.assertEqual(health["service"], "autogame-hub")
        self.assertEqual(health["port"], self.port)

        # 未带密钥访问受保护接口返回 401
        for method, route in (
            ("GET", "/api/dashboard"),
            ("GET", "/api/logs"),
            ("GET", "/api/screenshot"),
            ("GET", "/api/shadow"),
            ("GET", "/api/updates"),
            ("POST", "/api/control"),
            ("DELETE", "/api/shadow/pending"),
        ):
            code, body = self._request(route, method=method, payload={} if method == "POST" else None, token=None)
            self.assertEqual(code, 401, f"{method} {route} 未鉴权应返回 401")
            self.assertFalse(body["ok"])

        # Bearer 方式鉴权写入 Server 酱 Key 与雷达配置，读取返回脱敏掩码
        code, updated = self._request(
            "/api/config",
            method="PUT",
            use_bearer=True,
            payload={
                "schedule_mode": "nas",
                "scheduled_completion_action": "shutdown",
                "server_chan_enabled": False,
                "server_chan_key": "SCT999999realkey",
                "radar_interval_minutes": 15,
                "arknights_channel": "bilibili",
                "endfield_channel": "1",
                "endfield_sub_channel": "2",
                "http_proxy": "http://127.0.0.1:7890",
                "github_proxy_prefix": "https://ghproxy.net",
            },
        )
        self.assertEqual(code, 200)
        data = updated["data"]
        assert isinstance(data, dict)
        self.assertEqual(data["server_chan_key"], "********")
        self.assertTrue(data["server_chan_key_configured"])
        self.assertEqual(data["arknights_channel"], "bilibili")
        self.assertEqual(data["github_proxy_prefix"], "https://ghproxy.net/")

        # 提交掩码保留原真实 Key
        self._request("/api/config", method="PUT", payload={"server_chan_key": "********"})
        self.assertEqual(self.service.get_notify_settings()["server_chan_key"], "SCT999999realkey")

        # 显式清除 Key
        code, cleared = self._request("/api/config", method="PUT", payload={"clear_server_chan_key": True})
        self.assertEqual(code, 200)
        self.assertEqual(cleared["data"]["server_chan_key"], "")  # type: ignore[index]
        self.assertFalse(cleared["data"]["server_chan_key_configured"])  # type: ignore[index]

    def test_long_poll_wakes_immediately_on_control_and_expires_old_commands(self) -> None:
        # 1. 启动后台线程挂起长轮询 10 秒
        poll_result: dict[str, object] = {}
        poll_elapsed = {"seconds": 0.0}

        def do_poll() -> None:
            t0 = time.monotonic()
            code, body = self._request(
                "/api/agent/poll",
                method="POST",
                payload={"agent_id": "pc-alpha", "timeout_seconds": 10},
                timeout=12.0,
            )
            poll_elapsed["seconds"] = time.monotonic() - t0
            poll_result["code"] = code
            poll_result["body"] = body

        t = threading.Thread(target=do_poll, daemon=True)
        t.start()
        time.sleep(0.15)

        # 2. 通过 /api/control 派发单任务运行指令，应瞬间唤醒长轮询
        code, ctrl = self._request(
            "/api/control",
            method="POST",
            payload={
                "action": "run_task",
                "task_name": "maa",
                "completion_action": "sleep",
                "completion_action_once": True,
                "stop_processes": True,
                "ttl_seconds": 120,
            },
        )
        self.assertEqual(code, 200)
        cmd_id = ctrl["data"]["command"]["request_id"]  # type: ignore[index]

        t.join(timeout=3.0)
        self.assertFalse(t.is_alive(), "长轮询应在指令到达后立即返回")
        self.assertLess(poll_elapsed["seconds"], 2.0)
        self.assertEqual(poll_result["code"], 200)
        polled_cmds = poll_result["body"]["data"]["commands"]  # type: ignore[index]
        self.assertEqual(len(polled_cmds), 1)
        self.assertEqual(polled_cmds[0]["request_id"], cmd_id)
        self.assertEqual(polled_cmds[0]["action"], "run_task")
        self.assertEqual(polled_cmds[0]["task_name"], "maa")
        self.assertNotIn("completion_action", polled_cmds[0])
        self.assertNotIn("stop_processes", polled_cmds[0])

        # 3. 回执 completed 后待执行队列清空
        code, ack = self._request(
            "/api/agent/ack",
            method="POST",
            payload={"request_id": cmd_id, "status": "completed", "message": "已执行"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(ack["data"]["matched_command"])  # type: ignore[index]
        _, dash = self._request("/api/dashboard")
        self.assertEqual(dash["data"]["pending_commands"], [])  # type: ignore[index]

        # 4. TTL 过期清理验证
        code, short_ctrl = self._request(
            "/api/control",
            method="POST",
            payload={"action": "cancel_power", "ttl_seconds": 15},
        )
        self.assertEqual(code, 200)
        self.current_now = self.current_now + timedelta(seconds=20)
        code, expired_poll = self._request(
            "/api/agent/poll",
            method="POST",
            payload={"agent_id": "pc-alpha", "timeout_seconds": 0.1},
        )
        self.assertEqual(code, 200)
        self.assertEqual(expired_poll["data"]["commands"], [])  # type: ignore[index]

    def test_wake_and_run_offline_then_online_dispatch(self) -> None:
        # 1. Agent 离线时调用 wake-and-run -> 发送 WOL 并入队 run_all
        code, res1 = self._request(
            "/api/wake-and-run",
            method="POST",
            payload={"completion_action": "sleep", "stop_processes": True, "ttl_seconds": 600},
        )
        self.assertEqual(code, 200)
        self.assertTrue(res1["data"]["woke"])  # type: ignore[index]
        self.assertEqual(len(self.sent_packets), 1)
        req_id_1 = res1["data"]["command"]["request_id"]  # type: ignore[index]

        # Agent 上线长轮询立刻领取指令
        code, poll1 = self._request(
            "/api/agent/poll",
            method="POST",
            payload={"agent_id": "pc-beta", "timeout_seconds": 1},
        )
        self.assertEqual(code, 200)
        self.assertEqual([c["request_id"] for c in poll1["data"]["commands"]], [req_id_1])  # type: ignore[index]

        # 2. Agent 在线时再次 wake-and-run -> 不发 WOL，直接入队唤醒
        code, res2 = self._request(
            "/api/wake-and-run",
            method="POST",
            payload={"task_name": "skyland_sign", "completion_action": "none"},
        )
        self.assertEqual(code, 200)
        self.assertFalse(res2["data"]["woke"])  # type: ignore[index]
        self.assertEqual(len(self.sent_packets), 1)
        self.assertEqual(res2["data"]["command"]["action"], "run_task")  # type: ignore[index]
        self.assertEqual(res2["data"]["command"]["task_name"], "skyland_sign")  # type: ignore[index]

    def test_shadow_config_offline_staging_conflict_check_and_ack(self) -> None:
        # 1. PC 上报初始游伴和脚本配置快照
        code, _ = self._request(
            "/api/agent/heartbeat",
            method="POST",
            payload={
                "agent_id": "pc-shadow",
                "hostname": "GAMING-PC",
                "version": "2.0.0",
                "autogame_config": {
                    "revision": "ag-rev-001",
                    "data": {"system": {"completion_action": "none"}, "task_order": ["skyland_sign", "maa", "maaend"]},
                },
                "script_configs": {
                    "maa": {
                        "script": "maa",
                        "available": True,
                        "revision": "maa-rev-001",
                        "version": "v6.23.4",
                        "active_profile": "Default",
                        "profiles": [{"id": "Default", "name": "Default"}],
                        "tasks": [{"id": "5:Fight:活动关", "name": "活动关", "enabled": True}],
                    },
                    "maaend": {
                        "script": "maaend",
                        "available": True,
                        "revision": "me-rev-001",
                        "version": "v1.0.0",
                        "active_profile": "inst-1",
                        "profiles": [{"id": "inst-1", "name": "自动化"}],
                        "tasks": [{"id": "t-1", "name": "基建", "enabled": True}],
                    },
                },
            },
        )
        self.assertEqual(code, 200)

        # 2. 模拟 PC 离线
        self._request("/api/event", method="POST", payload={"event": "agent_offline"})

        # 3. 错误 base_revision 提交应返回 409 Conflict
        code, conflict = self._request(
            "/api/shadow/autogame",
            method="PUT",
            payload={"patch": {"system": {"completion_action": "sleep"}}, "base_revision": "stale-rev"},
        )
        self.assertEqual(code, 409)
        self.assertEqual(conflict["current_revision"], "ag-rev-001")

        code, conflict_sc = self._request(
            "/api/shadow/script",
            method="PUT",
            payload={"script": "maa", "tasks": [{"id": "5:Fight:活动关", "enabled": False}], "base_revision": "bad"},
        )
        self.assertEqual(code, 409)
        self.assertEqual(conflict_sc["current_revision"], "maa-rev-001")

        # 4. 正确 base_revision 离线暂存游伴与 MAA 补丁，并多次离线合并
        code, ag_put1 = self._request(
            "/api/shadow/autogame",
            method="PUT",
            payload={"patch": {"system": {"completion_action": "sleep"}}, "base_revision": "ag-rev-001"},
        )
        self.assertEqual(code, 200)
        self.assertFalse(ag_put1["data"]["dispatched_immediately"])  # type: ignore[index]

        code, ag_put2 = self._request(
            "/api/shadow/autogame",
            method="PUT",
            payload={"patch": {"task_order": ["skyland_sign", "maaend", "maa"]}, "base_revision": "ag-rev-001"},
        )
        self.assertEqual(code, 200)
        ag_req_id = ag_put2["data"]["request_id"]  # type: ignore[index]

        code, maa_put = self._request(
            "/api/shadow/script",
            method="PUT",
            payload={
                "script": "maa",
                "base_revision": "maa-rev-001",
                "tasks": [{"id": "5:Fight:活动关", "fields": {"StagePlan": ["DS-8"]}}],
            },
        )
        self.assertEqual(code, 200)
        maa_req_id = maa_put["data"]["request_id"]  # type: ignore[index]

        # 验证 hub-shadow.json 落盘持久化（重建 ShadowStore 读取）
        reloaded = ShadowStore(self.root / "hub-shadow.json")
        snap = reloaded.get_shadow_snapshot()
        self.assertEqual(snap["summary"]["total_pending"], 2)
        self.assertEqual(snap["autogame"]["desired"]["patch"]["system"]["completion_action"], "sleep")
        self.assertEqual(snap["autogame"]["desired"]["patch"]["task_order"], ["skyland_sign", "maaend", "maa"])
        self.assertEqual(snap["maa"]["desired"]["tasks"][0]["fields"]["StagePlan"], ["DS-8"])

        # 5. PC 上线长轮询立即收到 pending_config
        code, poll = self._request(
            "/api/agent/poll",
            method="POST",
            payload={"agent_id": "pc-shadow", "timeout_seconds": 5},
        )
        self.assertEqual(code, 200)
        pending_cfg = poll["data"]["pending_config"]  # type: ignore[index]
        self.assertEqual(pending_cfg["autogame"]["request_id"], ag_req_id)
        self.assertEqual(pending_cfg["maa"]["request_id"], maa_req_id)

        # 6. MAA 回执失败保留待同步并记录错误；游伴回执成功清理待同步
        code, _ = self._request(
            "/api/agent/ack",
            method="POST",
            payload={"request_id": maa_req_id, "status": "failed", "message": "MAA.exe 正在运行，稍后重试"},
        )
        self.assertEqual(code, 200)
        code, _ = self._request(
            "/api/agent/ack",
            method="POST",
            payload={"request_id": ag_req_id, "status": "completed", "applied_revision": "ag-rev-002"},
        )
        self.assertEqual(code, 200)

        code, shadow_after = self._request("/api/shadow")
        self.assertEqual(code, 200)
        self.assertFalse(shadow_after["data"]["autogame"]["pending"])  # type: ignore[index]
        self.assertEqual(shadow_after["data"]["autogame"]["reported"]["revision"], "ag-rev-002")  # type: ignore[index]
        self.assertTrue(shadow_after["data"]["maa"]["pending"])  # type: ignore[index]
        self.assertIn("MAA.exe", shadow_after["data"]["maa"]["desired"]["last_error"])  # type: ignore[index]

        # 7. DELETE /api/shadow/pending?scope=maa 撤销暂存
        code, deleted = self._request("/api/shadow/pending?scope=maa", method="DELETE")
        self.assertEqual(code, 200)
        self.assertEqual(deleted["data"]["summary"]["total_pending"], 0)  # type: ignore[index]

    def test_dashboard_logs_filter_and_2mib_memory_only_screenshot(self) -> None:
        # 1. 心跳上报日志、任务状态与战报
        code, _ = self._request(
            "/api/agent/heartbeat",
            method="POST",
            payload={
                "agent_id": "pc-media",
                "hostname": "DESK-01",
                "batch_running": True,
                "tasks": [
                    {
                        "name": "maa",
                        "display_name": "MAA",
                        "enabled": True,
                        "state": "running",
                        "today_success_count": 0,
                        "daily_limit": 2,
                        "last_message": "刷理智中",
                        "last_error": "",
                        "attribution": "",
                    }
                ],
                "logs_delta": [
                    "2026-12-17 18:00:01 | INFO    | maa | 开始执行 MAA",
                    "2026-12-17 18:00:02 | WARNING | maa | 检测到活动关卡变化",
                    "2026-12-17 18:00:03 | ERROR   | maaend | 客户端需要更新",
                ],
                "task_logs_delta": {
                    "maa": [
                        "2026-12-17 18:00:01 | INFO    | maa | 开始执行 MAA",
                        "2026-12-17 18:00:02 | WARNING | maa | 检测到活动关卡变化",
                    ],
                    "maaend": [
                        "2026-12-17 18:00:03 | ERROR   | maaend | 客户端需要更新",
                    ],
                },
                "last_report": {
                    "generated_at": "2026-12-17T18:00:03+08:00",
                    "sections": ["[原因归纳]\n检测到终末地更新"],
                    "text": "[原因归纳]\n检测到终末地更新",
                },
            },
        )
        self.assertEqual(code, 200)

        # 验证 /api/dashboard 状态为 running
        code, dash = self._request("/api/dashboard")
        self.assertEqual(code, 200)
        self.assertEqual(dash["data"]["device"]["state"], "running")  # type: ignore[index]
        self.assertTrue(dash["data"]["batch"]["running"])  # type: ignore[index]

        # 验证 /api/logs task=maa 精确过滤（不能混入 maaend！）
        code, logs_maa = self._request("/api/logs?task=maa&level=WARNING&limit=50")
        self.assertEqual(code, 200)
        session_lines = logs_maa["data"]["session_logs"]  # type: ignore[index]
        self.assertEqual(len(session_lines), 1)
        self.assertIn("检测到活动关卡变化", session_lines[0])
        self.assertNotIn("maaend", "".join(session_lines))
        self.assertIn("maa", logs_maa["data"]["task_logs"])  # type: ignore[index]
        self.assertNotIn("maaend", logs_maa["data"]["task_logs"])  # type: ignore[index]
        self.assertIn("原因归纳", logs_maa["data"]["last_report"]["text"])  # type: ignore[index]

        # 2. 验证 2 MiB 请求体上限允许上传 >100 KiB 截图且仅存内存不落盘
        _, cap_ctrl = self._request("/api/control", method="POST", payload={"action": "capture_screenshot"})
        cap_id = cap_ctrl["data"]["command"]["request_id"]  # type: ignore[index]
        fake_jpeg_b64 = base64.b64encode(b"\xff\xd8\xff" + b"A" * (120 * 1024)).decode("ascii")
        code, upload = self._request(
            "/api/agent/screenshot",
            method="POST",
            payload={
                "request_id": cap_id,
                "captured_at": "2026-12-17T18:00:05+08:00",
                "width": 1280,
                "height": 720,
                "data_base64": fake_jpeg_b64,
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(upload["data"]["available"])  # type: ignore[index]

        code, shot = self._request("/api/screenshot")
        self.assertEqual(code, 200)
        self.assertTrue(shot["data"]["available"])  # type: ignore[index]
        self.assertEqual(shot["data"]["width"], 1280)  # type: ignore[index]
        self.assertEqual(shot["data"]["data_base64"], fake_jpeg_b64)  # type: ignore[index]
        # 确认磁盘上无任何图片文件落盘
        self.assertEqual(list(self.root.glob("*.jpg")) + list(self.root.glob("*.png")), [])

        _print_preview(
            "NAS 中枢 API 与长轮询联调预览",
            [
                f"中枢地址：{self.base_url}（默认端口 {DEFAULT_LISTEN_PORT}，纯标准库零第三方依赖）",
                f"设备状态：{dash['data']['device']['state']}（{dash['data']['device']['hostname']}）",  # type: ignore[index]
                f"长轮询唤醒：Condition 实时派发 + TTL 过期自动清理验证通过",
                f"日志筛选：task=maa&level=WARNING -> {session_lines[0]}",
                f"内存截图：{shot['data']['width']}x{shot['data']['height']}（{len(fake_jpeg_b64)} B Base64，零磁盘落盘）",  # type: ignore[index]
            ],
        )

    def test_online_shadow_wakes_long_poll_plus_schedule_events_and_updates_http_routes(self) -> None:
        # 1. /api/schedule 扩展字段（schedule_mode / scheduled_completion_action / server_chan_key）
        code, sched = self._request(
            "/api/schedule",
            method="POST",
            payload={
                "enabled": True,
                "schedule_times": ["08:00", "20:00"],
                "lead_minutes": 5,
                "schedule_mode": "nas",
                "scheduled_completion_action": "sleep",
                "server_chan_key": "SCT_SYNCED_KEY",
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(sched["data"]["schedule_mode"], "nas")  # type: ignore[index]
        self.assertEqual(sched["data"]["scheduled_completion_action"], "sleep")  # type: ignore[index]
        self.assertEqual(sched["data"]["server_chan_key"], "********")  # type: ignore[index]
        self.assertEqual(self.service.get_notify_settings()["server_chan_key"], "SCT_SYNCED_KEY")

        # 2. /api/event 支持 agent_online 与 agent_offline
        code, ev_on = self._request(
            "/api/event",
            method="POST",
            payload={
                "event": "agent_online",
                "agent_id": "pc-live",
                "hostname": "LIVE-PC",
                "detected_network": {"mac": "11:22:33:44:55:66", "ip": "192.168.1.99"},
            },
        )
        self.assertEqual(code, 200)
        _, dash_on = self._request("/api/dashboard")
        self.assertEqual(dash_on["data"]["device"]["state"], "agent_ready")  # type: ignore[index]
        self.assertTrue(dash_on["data"]["device"]["agent_connected"])  # type: ignore[index]

        # 3. 在线提交 PUT /api/shadow/script 应立刻唤醒长轮询并携带同 request_id 的 apply_config 指令
        poll_box: dict[str, object] = {}

        def waiter() -> None:
            t0 = time.monotonic()
            c, b = self._request(
                "/api/agent/poll",
                method="POST",
                payload={"agent_id": "pc-live", "timeout_seconds": 8},
                timeout=10.0,
            )
            poll_box["elapsed"] = time.monotonic() - t0
            poll_box["code"] = c
            poll_box["body"] = b

        wt = threading.Thread(target=waiter, daemon=True)
        wt.start()
        time.sleep(0.15)

        code, sc_put = self._request(
            "/api/shadow/script",
            method="PUT",
            payload={
                "script": "maaend",
                "active_profile": "inst-2",
                "tasks": [{"id": "task-1", "enabled": False}],
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(sc_put["data"]["dispatched_immediately"])  # type: ignore[index]
        sc_req_id = sc_put["data"]["request_id"]  # type: ignore[index]

        wt.join(timeout=3.0)
        self.assertFalse(wt.is_alive())
        self.assertLess(float(poll_box["elapsed"]), 2.0)  # type: ignore[arg-type]
        cmds = poll_box["body"]["data"]["commands"]  # type: ignore[index]
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0]["action"], "apply_config")
        self.assertEqual(cmds[0]["request_id"], sc_req_id)

        # 4. /api/updates 与 /api/updates/ack HTTP 路由验证（零外网请求）
        self.service.radar._state["pending_major_updates"]["arknights"] = {
            "target": "arknights",
            "task_name": "maa",
            "display_name": "明日方舟",
            "old_version": "2.4.0",
            "new_version": "2.5.0",
            "detected_at": "2026-12-17T18:00:00+08:00",
            "summary": "客户端大版本更新",
        }
        code, upd = self._request("/api/updates?tail=20")
        self.assertEqual(code, 200)
        self.assertIn("arknights", upd["data"]["pending_major_updates"])  # type: ignore[index]

        code, ack_upd = self._request("/api/updates/ack", method="POST", payload={"target": "arknights"})
        self.assertEqual(code, 200)
        self.assertEqual(ack_upd["data"]["pending_major_updates"], {})  # type: ignore[index]

        # 5. agent_offline 后状态回落为 offline
        code, _ = self._request("/api/event", method="POST", payload={"event": "agent_offline"})
        self.assertEqual(code, 200)
        _, dash_off = self._request("/api/dashboard")
        self.assertEqual(dash_off["data"]["device"]["state"], "offline")  # type: ignore[index]
        self.assertFalse(dash_off["data"]["device"]["agent_connected"])  # type: ignore[index]

    def test_heartbeat_recovers_from_stale_shutting_down_state(self) -> None:
        # 场景 A：关机/睡眠倒计时后 PC 断线，随后休眠唤醒直接发心跳（power_countdown=None）
        code, _ = self._request(
            "/api/event",
            method="POST",
            payload={"event": "power_scheduled", "action": "sleep", "delay_seconds": 60},
        )
        self.assertEqual(code, 200)
        _, dash_sd = self._request("/api/dashboard")
        self.assertEqual(dash_sd["data"]["device"]["state"], "shutting_down")  # type: ignore[index]

        # 唤醒后未先发 power_canceled，直接上报心跳（was_disconnected=True, power_countdown=None）
        code, _ = self._request(
            "/api/agent/heartbeat",
            method="POST",
            payload={
                "agent_id": "pc-wake",
                "hostname": "WAKE-PC",
                "batch_running": False,
                "power_countdown": None,
            },
        )
        self.assertEqual(code, 200)
        _, dash_ready = self._request("/api/dashboard")
        self.assertEqual(dash_ready["data"]["device"]["state"], "agent_ready")  # type: ignore[index]
        self.assertIsNone(dash_ready["data"]["batch"]["power_countdown"])  # type: ignore[index]
        wol_snap = dash_ready["data"]["wol"]  # type: ignore[index]
        self.assertEqual(wol_snap["device_state"], "online")
        self.assertEqual(wol_snap["pending_power_action"], "")
        self.assertIsNone(wol_snap["expected_power_at"])
        self.assertIsNone(wol_snap["expected_verify_at"])

        # 场景 B：Agent 保持连接状态下收到 power_scheduled，随后开始新任务（batch_running=True, power_countdown=None）
        code, _ = self._request(
            "/api/event",
            method="POST",
            payload={"event": "power_scheduled", "action": "shutdown", "delay_seconds": 60},
        )
        self.assertEqual(code, 200)
        code, _ = self._request(
            "/api/agent/heartbeat",
            method="POST",
            payload={
                "agent_id": "pc-wake",
                "hostname": "WAKE-PC",
                "batch_running": True,
                "power_countdown": None,
            },
        )
        self.assertEqual(code, 200)
        _, dash_running = self._request("/api/dashboard")
        self.assertEqual(dash_running["data"]["device"]["state"], "running")  # type: ignore[index]
        self.assertEqual(dash_running["data"]["wol"]["device_state"], "online")  # type: ignore[index]
        self.assertEqual(dash_running["data"]["wol"]["pending_power_action"], "")  # type: ignore[index]
        self.assertIsNone(dash_running["data"]["wol"]["expected_power_at"])  # type: ignore[index]
        self.assertIsNone(dash_running["data"]["wol"]["expected_verify_at"])  # type: ignore[index]

    def test_stale_script_ack_with_script_applied_does_not_clear_newer_desired(self) -> None:
        # 1. Agent 在线并上报初始 MAA 快照
        self._request(
            "/api/agent/heartbeat",
            method="POST",
            payload={
                "agent_id": "pc-race",
                "script_configs": {
                    "maa": {
                        "script": "maa",
                        "available": True,
                        "revision": "maa-rev-1",
                        "active_profile": "Default",
                        "tasks": [{"id": "5:Fight:活动关", "enabled": True}],
                    }
                },
            },
        )

        # 2. 在线连续两次提交同脚本补丁（cfg_maa_1 被 cfg_maa_2 覆盖）
        code1, put1 = self._request(
            "/api/shadow/script",
            method="PUT",
            payload={"script": "maa", "tasks": [{"id": "5:Fight:活动关", "fields": {"StagePlan": ["DS-6"]}}]},
        )
        self.assertEqual(code1, 200)
        req1 = put1["data"]["request_id"]  # type: ignore[index]

        code2, put2 = self._request(
            "/api/shadow/script",
            method="PUT",
            payload={"script": "maa", "tasks": [{"id": "5:Fight:活动关", "fields": {"StagePlan": ["DS-8"]}}]},
        )
        self.assertEqual(code2, 200)
        req2 = put2["data"]["request_id"]  # type: ignore[index]
        self.assertNotEqual(req1, req2)

        # 3. 旧的 cfg_maa_1 回执 completed 并携带 script_applied=["maa"]，严禁误清 cfg_maa_2
        code, _ = self._request(
            "/api/agent/ack",
            method="POST",
            payload={"request_id": req1, "status": "completed", "script_applied": ["maa"]},
        )
        self.assertEqual(code, 200)
        _, shadow_mid = self._request("/api/shadow")
        self.assertTrue(shadow_mid["data"]["maa"]["pending"])  # type: ignore[index]
        self.assertEqual(shadow_mid["data"]["maa"]["desired"]["request_id"], req2)  # type: ignore[index]
        self.assertEqual(shadow_mid["data"]["maa"]["desired"]["tasks"][0]["fields"]["StagePlan"], ["DS-8"])  # type: ignore[index]

        # 4. 即使以 dict 形式重复发旧 cfg_maa_1 回执也不应误清或篡改 revision
        self._request(
            "/api/agent/ack",
            method="POST",
            payload={"request_id": req1, "status": "completed", "script_applied": {"maa": {"ok": True, "revision": "maa-rev-old"}}},
        )
        _, shadow_mid2 = self._request("/api/shadow")
        self.assertTrue(shadow_mid2["data"]["maa"]["pending"])  # type: ignore[index]
        self.assertEqual(shadow_mid2["data"]["maa"]["reported"]["revision"], "maa-rev-1")  # type: ignore[index]

        # 5. 最新的 cfg_maa_2 回执 completed 后正常清理并更新 revision
        self._request(
            "/api/agent/ack",
            method="POST",
            payload={"request_id": req2, "status": "completed", "script_applied": {"maa": {"ok": True, "revision": "maa-rev-2"}}},
        )
        _, shadow_done = self._request("/api/shadow")
        self.assertFalse(shadow_done["data"]["maa"]["pending"])  # type: ignore[index]
        self.assertEqual(shadow_done["data"]["maa"]["reported"]["revision"], "maa-rev-2")  # type: ignore[index]

    def test_shadow_report_schedule_sync_and_server_chan_forwarding(self) -> None:
        # 1. POST /api/shadow/report 独立上报：更新 reported 与 local_versions，但不将 Agent 置为在线
        code, rep = self._request(
            "/api/shadow/report",
            method="POST",
            payload={
                "autogame_config": {
                    "revision": "desk-rev-1",
                    "data": {
                        "system": {"completion_action": "hibernate", "server_chan_enabled": False},
                        "task_order": ["skyland_sign", "maa"],
                        "hub": {
                            "enabled": True,
                            "schedule_mode": "nas",
                            "lead_minutes": 5,
                            "scheduled_times": ["07:30"],
                            "scheduled_completion_action": "sleep",
                        },
                    },
                },
                "local_versions": {
                    "arknights": "2.4.81",
                    "endfield": "1.1.0",
                    "maa_resource": "2026-12-19 12:00:00",
                },
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(rep["ok"])
        self.assertFalse(self.service.is_agent_connected())
        _, dash_after = self._request("/api/dashboard")
        self.assertFalse(dash_after["data"]["device"]["agent_connected"])  # type: ignore[index]
        self.assertEqual(dash_after["data"]["autogame_defaults"]["completion_action"], "hibernate")  # type: ignore[index]
        _, shadow_after = self._request("/api/shadow")
        self.assertEqual(shadow_after["data"]["local_versions"]["arknights"], "2.4.81")  # type: ignore[index]
        self.assertEqual(shadow_after["data"]["local_versions"]["endfield"], "1.1.0")  # type: ignore[index]
        self.assertEqual(shadow_after["data"]["local_versions"]["maa_resource"], "2026-12-19 12:00:00")  # type: ignore[index]

        # 2. PWA PUT /api/config 修改计划字段应向 desired.autogame.hub 暂存同步补丁
        code, cfg_web = self._request(
            "/api/config",
            method="PUT",
            payload={
                "source": "web-ui",
                "enabled": True,
                "schedule_times": ["08:30", "21:00"],
                "lead_minutes": 10,
                "schedule_mode": "nas",
                "scheduled_completion_action": "shutdown",
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(cfg_web["data"]["wol_times"], ["08:20", "20:50"])  # type: ignore[index]
        _, shadow_staged = self._request("/api/shadow")
        self.assertTrue(shadow_staged["data"]["autogame"]["pending"])  # type: ignore[index]
        hub_patch = shadow_staged["data"]["autogame"]["desired"]["patch"]["hub"]  # type: ignore[index]
        self.assertEqual(hub_patch["scheduled_times"], ["08:30", "21:00"])
        self.assertEqual(hub_patch["lead_minutes"], 10)
        self.assertEqual(hub_patch["scheduled_completion_action"], "shutdown")

        # 清除待同步后，来自 autogame-desktop 的 PUT /api/config 不应回写 desired.autogame.hub
        self._request("/api/shadow/pending?scope=autogame", method="DELETE")
        code, _ = self._request(
            "/api/config",
            method="PUT",
            payload={
                "source": "autogame-desktop",
                "enabled": True,
                "schedule_times": ["09:00"],
                "lead_minutes": 5,
            },
        )
        self.assertEqual(code, 200)
        _, shadow_no_echo = self._request("/api/shadow")
        self.assertFalse(shadow_no_echo["data"]["autogame"]["pending"])  # type: ignore[index]

        # 3. server_chan_enabled 仅在非单任务 run_all 中透传（置于 command.payload），单任务 run_task 剥离
        code, wr_all = self._request(
            "/api/wake-and-run",
            method="POST",
            payload={"completion_action": "sleep", "server_chan_enabled": False},
        )
        self.assertEqual(code, 200)
        self.assertIs(wr_all["data"]["command"]["payload"]["server_chan_enabled"], False)  # type: ignore[index]

        code, wr_single = self._request(
            "/api/wake-and-run",
            method="POST",
            payload={"task_name": "maa", "server_chan_enabled": False},
        )
        self.assertEqual(code, 200)
        self.assertNotIn("server_chan_enabled", wr_single["data"]["command"])  # type: ignore[index]
        self.assertNotIn("server_chan_enabled", wr_single["data"]["command"]["payload"])  # type: ignore[index]

        code, ctrl_all = self._request(
            "/api/control",
            method="POST",
            payload={"action": "run_all", "server_chan_enabled": True},
        )
        self.assertEqual(code, 200)
        self.assertIs(ctrl_all["data"]["command"]["payload"]["server_chan_enabled"], True)  # type: ignore[index]

        code, ctrl_single = self._request(
            "/api/control",
            method="POST",
            payload={"action": "run_task", "task_name": "maa", "server_chan_enabled": True},
        )
        self.assertEqual(code, 200)
        self.assertNotIn("server_chan_enabled", ctrl_single["data"]["command"])  # type: ignore[index]
        self.assertNotIn("server_chan_enabled", ctrl_single["data"]["command"]["payload"])  # type: ignore[index]

    def test_shutdown_verify_sync_and_unity_endfield_version_filter(self) -> None:
        # 1. 心跳上报 completion_action_delay_seconds=120 自动同步 shutdown_verify_seconds
        code, _ = self._request(
            "/api/agent/heartbeat",
            method="POST",
            payload={
                "agent_id": "pc-sync",
                "autogame_config": {
                    "revision": "ag-delay-1",
                    "data": {"system": {"completion_action_delay_seconds": 120}},
                },
                "local_versions": {"arknights": "2.7.01", "endfield": "2021.3.34"},
            },
        )
        self.assertEqual(code, 200)
        _, cfg1 = self._request("/api/config")
        self.assertEqual(cfg1["data"]["shutdown_verify_seconds"], 120)  # type: ignore[index]
        _, shadow1 = self._request("/api/shadow")
        self.assertEqual(shadow1["data"]["local_versions"]["arknights"], "2.7.01")  # type: ignore[index]
        self.assertEqual(shadow1["data"]["local_versions"]["endfield"], "")  # type: ignore[index]

        # 2. POST /api/shadow/report 上报 completion_action_delay_seconds=45 自动同步
        code, _ = self._request(
            "/api/shadow/report",
            method="POST",
            payload={
                "autogame_config": {
                    "revision": "ag-delay-2",
                    "data": {"system": {"completion_action_delay_seconds": 45}},
                }
            },
        )
        self.assertEqual(code, 200)
        _, cfg2 = self._request("/api/config")
        self.assertEqual(cfg2["data"]["shutdown_verify_seconds"], 45)  # type: ignore[index]

        # 3. PUT /api/shadow/autogame 暂存 90 秒后，旧心跳 45 秒不覆盖待下发补丁
        code, _ = self._request(
            "/api/shadow/autogame",
            method="PUT",
            payload={"patch": {"system": {"completion_action_delay_seconds": 90}}},
        )
        self.assertEqual(code, 200)
        _, cfg3 = self._request("/api/config")
        self.assertEqual(cfg3["data"]["shutdown_verify_seconds"], 90)  # type: ignore[index]

        self._request(
            "/api/agent/heartbeat",
            method="POST",
            payload={
                "agent_id": "pc-sync",
                "autogame_config": {
                    "revision": "ag-delay-2",
                    "data": {"system": {"completion_action_delay_seconds": 45}},
                },
            },
        )
        _, cfg4 = self._request("/api/config")
        self.assertEqual(cfg4["data"]["shutdown_verify_seconds"], 90)  # type: ignore[index]

        # 4. ShadowStore 启动加载自动清洗历史脏 Unity 版本号
        dirty_path = self.root / "dirty-shadow.json"
        dirty_path.write_text(
            json.dumps(
                {
                    "reported": {
                        "local_versions": {
                            "arknights": "2.7.01",
                            "endfield": "2021.3.34",
                            "maa_resource": "",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        healed = ShadowStore(dirty_path)
        self.assertEqual(healed.get_local_versions()["endfield"], "")
        self.assertEqual(json.loads(dirty_path.read_text(encoding="utf-8"))["reported"]["local_versions"]["endfield"], "")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)
