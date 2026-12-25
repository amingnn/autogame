"""PC 轻量后台 Agent、本机回环 IPC、长轮询指令消费、幂等防重与配置同步测试。"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import unittest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

import requests
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

import main as main_entry
from autogame.agent.client import HubClient, resolve_hub_settings
from autogame.agent.config_sync import ConfigSyncManager
from autogame.agent.local_ipc import default_ipc_file, probe_local_agent
from autogame.agent.runner import AgentRunner
from autogame.agent.screenshot import capture_desktop_screenshot
from autogame.agent.tray import AgentTray, launch_agent_process, launch_desktop_window
from autogame.config import AppPaths, Config, SystemConfig, TaskConfig


class _MockNasHubServer:
    """仅监听 127.0.0.1 随机端口的模拟 NAS 中枢，用于真 HTTP 链路联调测试。"""

    def __init__(self, expected_token: str = "test-hub-token") -> None:
        self.expected_token = expected_token
        self.heartbeats: list[dict[str, Any]] = []
        self.acks: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.screenshots: list[dict[str, Any]] = []
        self.poll_responses: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def enqueue_poll_response(self, response: dict[str, Any]) -> None:
        with self._cond:
            self.poll_responses.append(response)
            self._cond.notify_all()

    def start(self) -> None:
        hub = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def _check_auth(self) -> bool:
                return (self.headers.get("X-WOL-Token") or "") == hub.expected_token

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/health":
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": {"service": "autogame-hub"}})
                    return
                if not self._check_auth():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
                    return
                if self.path == "/api/updates":
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "data": {"pending_major_updates": {}, "targets": {}}},
                    )
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_auth():
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
                    return
                body = self._read_json()
                if self.path == "/api/agent/heartbeat":
                    with hub._cond:
                        hub.heartbeats.append(body)
                        hub._cond.notify_all()
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": {"received": True}})
                    return
                if self.path == "/api/agent/poll":
                    with hub._cond:
                        if not hub.poll_responses:
                            hub._cond.wait(timeout=0.3)
                        resp = (
                            hub.poll_responses.pop(0)
                            if hub.poll_responses
                            else {"commands": [], "pending_config": {}, "update_radar_summary": {}}
                        )
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": resp})
                    return
                if self.path == "/api/agent/ack":
                    with hub._cond:
                        hub.acks.append(body)
                        hub._cond.notify_all()
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": {"acked": True}})
                    return
                if self.path == "/api/agent/screenshot":
                    with hub._cond:
                        hub.screenshots.append(body)
                        hub._cond.notify_all()
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": {"stored": True}})
                    return
                if self.path == "/api/event":
                    with hub._cond:
                        hub.events.append(body)
                        hub._cond.notify_all()
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": {"recorded": True}})
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None


def _write_sample_maa_config(root: Path) -> Path:
    maa_dir = root / "maa"
    (maa_dir / "config").mkdir(parents=True)
    exe = maa_dir / "MAA.exe"
    exe.write_bytes(b"maa")
    cfg = {
        "Current": "Default",
        "Update": {"Name": "v6.23.4", "GitHubToken": "SECRET_GH_TOKEN"},
        "Configurations": {
            "Default": {
                "Gui": {
                    "RuntimeSettings": {"ClientType": "Official"},
                    "ExternalNotification": {"SendKey": "SECRET_EXT"},
                },
                "TaskQueue": [
                    {
                        "$type": "FightTask",
                        "Name": "活动关",
                        "Enable": True,
                        "StagePlan": ["DS-6"],
                        "UseMedicine": True,
                        "MedicineCount": 1,
                    }
                ],
            }
        },
    }
    (maa_dir / "config" / "gui.new.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return exe


class AgentRunnerTests(unittest.TestCase):
    """验证 Agent 启动参数、零 pywebview 依赖、心跳、长轮询指令、配置同步与本机 IPC。"""

    def test_cli_flags_no_pywebview_and_scripts_exist(self) -> None:
        parsed = main_entry._parse_args(["--agent", "--no-tray"])
        self.assertTrue(parsed.agent)
        self.assertTrue(parsed.no_tray)
        self.assertFalse(parsed.automation)
        self.assertNotIn("webview", sys.modules)

        with self.assertRaises(SystemExit):
            main_entry.main(["--no-tray"])
        with self.assertRaises(SystemExit):
            main_entry.main(["--agent", "--automation"])

        project_root = Path(__file__).resolve().parents[1]
        vbs = (project_root / "scripts" / "launch-agent.vbs").read_text(encoding="utf-8")
        ps1 = (project_root / "scripts" / "register-agent-startup.ps1").read_text(encoding="utf-8")
        self.assertIn("pythonw.exe", vbs)
        self.assertIn("--agent", vbs)
        for switch in ("-Install", "-Remove", "-Status"):
            self.assertIn(switch.lstrip("-"), ps1)
        self.assertIn("launch-agent.vbs", ps1)

        # 非 Windows 下托盘与截图安全降级
        tray = AgentTray(project_root=project_root, enabled=True)
        if sys.platform != "win32":
            self.assertFalse(tray.start())
            shot = capture_desktop_screenshot()
            self.assertFalse(shot["available"])
            self.assertTrue(bool(shot["error"]))

    def test_launch_desktop_window_windows_flags_suppress_console_flash(self) -> None:
        import autogame.agent.tray as tray_mod

        class _FakeStartupInfo:
            def __init__(self) -> None:
                self.dwFlags = 0
                self.wShowWindow = 99

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").write_text("# stub\n", encoding="utf-8")
            venv_pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
            venv_pythonw.parent.mkdir(parents=True)
            venv_pythonw.write_bytes(b"stub")

            captured: dict[str, Any] = {}

            def _fake_popen(args: list[str], **kwargs: Any) -> None:
                captured["args"] = args
                captured["kwargs"] = kwargs

            create_no_window = 0x08000000
            detached_process = 0x00000008
            new_group = 0x00000200
            startf_show = 0x00000001
            sw_hide = 0

            with (
                patch.object(tray_mod.sys, "platform", "win32"),
                patch.object(tray_mod.subprocess, "CREATE_NO_WINDOW", create_no_window, create=True),
                patch.object(tray_mod.subprocess, "DETACHED_PROCESS", detached_process, create=True),
                patch.object(tray_mod.subprocess, "CREATE_NEW_PROCESS_GROUP", new_group, create=True),
                patch.object(tray_mod.subprocess, "STARTF_USESHOWWINDOW", startf_show, create=True),
                patch.object(tray_mod.subprocess, "SW_HIDE", sw_hide, create=True),
                patch.object(tray_mod.subprocess, "STARTUPINFO", _FakeStartupInfo, create=True),
                patch.object(tray_mod.subprocess, "Popen", side_effect=_fake_popen),
            ):
                launch_desktop_window(root)

            kwargs = captured["kwargs"]
            self.assertEqual(captured["args"], [str(venv_pythonw), str(root / "main.py")])
            self.assertEqual(kwargs["creationflags"], create_no_window | new_group)
            self.assertEqual(kwargs["creationflags"] & detached_process, 0)
            self.assertEqual(kwargs["startupinfo"].dwFlags & startf_show, startf_show)
            self.assertEqual(kwargs["startupinfo"].wShowWindow, sw_hide)
            self.assertEqual(kwargs["stdin"], tray_mod.subprocess.DEVNULL)
            self.assertEqual(kwargs["stdout"], tray_mod.subprocess.DEVNULL)
            self.assertEqual(kwargs["stderr"], tray_mod.subprocess.DEVNULL)
            Console(width=100).print(
                Panel(
                    Text(
                        f"启动程序：{captured['args'][0]}\n"
                        f"creationflags：0x{kwargs['creationflags']:08X}（含 CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP，无 DETACHED_PROCESS）\n"
                        f"startupinfo：dwFlags={kwargs['startupinfo'].dwFlags}, wShowWindow={kwargs['startupinfo'].wShowWindow}（SW_HIDE）\n"
                        "标准流：stdin/stdout/stderr 均重定向至 DEVNULL"
                    ),
                    title="托盘拉起桌面窗口静默参数核验",
                    border_style="green",
                )
            )

    def test_resolve_hub_settings_falls_back_to_schedule_wol_sync(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data").mkdir(parents=True)
            (root / "data" / "schedule.json").write_text(
                json.dumps(
                    {
                        "wol_sync": {
                            "enabled": True,
                            "url": "http://192.168.1.10:28864/",
                            "lead_minutes": 7,
                            "token": "legacy-secret-token",
                        }
                    }
                ),
                encoding="utf-8",
            )
            config = Config(paths=AppPaths(root=root))
            resolved = resolve_hub_settings(config)

        self.assertTrue(resolved["enabled"])
        self.assertEqual(resolved["url"], "http://192.168.1.10:28864")
        self.assertEqual(resolved["token"], "legacy-secret-token")
        self.assertEqual(resolved["lead_minutes"], 7)

    def test_loopback_agent_heartbeat_commands_idempotency_config_sync_and_local_ipc(self) -> None:
        hub = _MockNasHubServer(expected_token="token-abc")
        hub.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                maa_exe = _write_sample_maa_config(root)
                config_yaml = root / "config.yaml"
                config_yaml.write_text(
                    "\n".join(
                        [
                            "system:",
                            "  completion_action: none",
                            "  stop_processes_after_completion: false",
                            "  mute_during_automation: false",
                            "  server_chan_enabled: false",
                            "  server_chan_key: SCT_TEST_SECRET_NEVER_SEND",
                            "tasks:",
                            "  maa:",
                            "    enabled: true",
                            f"    script_path: {maa_exe.as_posix()}",
                            "task_order:",
                            "  - maa",
                        ]
                    )
                    + "\n",
                    encoding="utf-8",
                )
                config = Config.load(config_yaml)
                client = HubClient(hub.url, "token-abc")
                sync_mgr = ConfigSyncManager(
                    maa_is_running_fn=lambda: False,
                    maaend_is_running_fn=lambda: False,
                )

                executed_batches: list[list[str]] = []
                stage_at_run_time: list[list[str]] = []

                async def fake_execute_batch(manager, cfg, targets, **kwargs):
                    executed_batches.append(list(targets))
                    disk_maa = json.loads((maa_exe.parent / "config" / "gui.new.json").read_text(encoding="utf-8"))
                    stage_at_run_time.append(
                        list(disk_maa["Configurations"]["Default"]["TaskQueue"][0]["StagePlan"])
                    )
                    for name in targets:
                        manager._runtime[name].state = "completed"
                    return False

                runner = AgentRunner(
                    config,
                    enable_tray=False,
                    enable_ipc=True,
                    hub_client=client,
                    config_sync=sync_mgr,
                    screenshot_fn=lambda: {
                        "available": True,
                        "captured_at": "2026-12-18T02:00:00+00:00",
                        "content_type": "image/jpeg",
                        "width": 640,
                        "height": 360,
                        "data_base64": "ZmFrZS1qcGVn",
                        "error": "",
                    },
                    detect_network_fn=lambda _url: {
                        "mac": "AA:BB:CC:DD:EE:FF",
                        "ip": "192.168.1.50",
                        "broadcast": "255.255.255.255, 192.168.1.255",
                    },
                    heartbeat_interval_idle=0.2,
                    heartbeat_interval_active=0.1,
                    poll_timeout_seconds=1,
                    agent_id="test-pc",
                )

                # 先入队：离线待同步的 MAA 补丁 + run_all（并重复投递同一 request_id 验证幂等）+ capture_screenshot + cancel_power
                hub.enqueue_poll_response(
                    {
                        "pending_config": {
                            "maa": {
                                "tasks": [
                                    {
                                        "id": "0:Fight:活动关",
                                        "fields": {"StagePlan": ["DS-9"]},
                                    }
                                ]
                            }
                        },
                        "commands": [
                            {
                                "request_id": "req-run-1",
                                "action": "run_all",
                                "completion_action": "none",
                                "stop_processes": False,
                            },
                            {
                                "request_id": "req-run-1",
                                "action": "run_all",
                                "completion_action": "none",
                            },
                            {
                                "request_id": "req-shot-1",
                                "action": "capture_screenshot",
                            },
                            {
                                "request_id": "req-cancel-1",
                                "action": "cancel_power",
                            },
                        ],
                        "update_radar_summary": {
                            "pending_major_updates": {},
                        },
                    }
                )

                ipc_checks: dict[str, Any] = {}

                async def scenario() -> None:
                    with (
                        patch("autogame.agent.runner.execute_task_batch", side_effect=fake_execute_batch),
                        patch("autogame.agent.runner.push_wechat") as mock_push,
                    ):
                        agent_task = asyncio.create_task(runner.run())
                        try:
                            # 等待 IPC 启动、心跳上报与全部指令执行完毕
                            deadline = asyncio.get_running_loop().time() + 8.0
                            while asyncio.get_running_loop().time() < deadline:
                                if (
                                    runner.ipc_info is not None
                                    and len(hub.heartbeats) >= 1
                                    and len(executed_batches) >= 1
                                    and len(hub.screenshots) >= 1
                                    and any(a.get("request_id") == "req-cancel-1" for a in hub.acks)
                                    and not runner.batch_running
                                ):
                                    break
                                await asyncio.sleep(0.05)

                            # 验证本机 IPC 鉴权与接口（在工作线程中发起同步 HTTP 请求，避免阻塞当前测试事件循环）
                            ipc_path = default_ipc_file(config.paths.data_dir)
                            self.assertTrue(ipc_path.is_file())

                            def _check_ipc() -> dict[str, Any]:
                                unauth = requests.get(
                                    f"http://127.0.0.1:{runner.ipc_info['port']}/ipc/status",
                                    headers={"X-Agent-Token": "wrong-token"},
                                    timeout=2,
                                )
                                ipc_client = probe_local_agent(ipc_path)
                                if ipc_client is None:
                                    return {"unauth_status": unauth.status_code, "client": None}
                                try:
                                    return {
                                        "unauth_status": unauth.status_code,
                                        "client": True,
                                        "health": ipc_client.health(),
                                        "status": ipc_client.get_status(),
                                        "cancel_power": ipc_client.cancel_power(),
                                        "reload": ipc_client.reload_config(),
                                    }
                                finally:
                                    ipc_client.close()

                            ipc_checks.update(await asyncio.to_thread(_check_ipc))
                            self.assertTrue(ipc_checks.get("client"))
                        finally:
                            runner.request_stop()
                            await asyncio.wait_for(agent_task, timeout=8.0)
                            client.close()
                        mock_push.assert_not_called()

                asyncio.run(scenario())

                # 退出后自动清理 agent-ipc.json
                self.assertFalse(default_ipc_file(config.paths.data_dir).exists())

                # 验证任务执行前已经自动应用了 MAA 补丁（DS-6 -> DS-9）并生成 .bak
                self.assertEqual(executed_batches, [["maa"]])
                self.assertEqual(stage_at_run_time, [["DS-9"]])
                self.assertTrue((maa_exe.parent / "config" / "gui.new.json.bak").is_file())

                # 验证心跳严格脱敏：不包含 Server酱 Key、GitHubToken、ExternalNotification
                first_hb_json = json.dumps(hub.heartbeats[0], ensure_ascii=False)
                self.assertNotIn("SCT_TEST_SECRET_NEVER_SEND", first_hb_json)
                self.assertNotIn("SECRET_GH_TOKEN", first_hb_json)
                self.assertNotIn("SECRET_EXT", first_hb_json)
                self.assertEqual(hub.heartbeats[0]["tool_versions"]["maa"], "v6.23.4")
                self.assertEqual(hub.heartbeats[0]["detected_network"]["mac"], "AA:BB:CC:DD:EE:FF")

                # 验证截图上传与全部回执
                self.assertEqual(len(hub.screenshots), 1)
                self.assertEqual(hub.screenshots[0]["request_id"], "req-shot-1")
                self.assertEqual(hub.screenshots[0]["data_base64"], "ZmFrZS1qcGVn")
                ack_ids = [a["request_id"] for a in hub.acks]
                self.assertIn("req-run-1", ack_ids)
                self.assertIn("req-shot-1", ack_ids)
                self.assertIn("req-cancel-1", ack_ids)

                # 验证本机 IPC 鉴权与状态返回
                self.assertEqual(ipc_checks["unauth_status"], 401)
                self.assertTrue(ipc_checks["health"]["ok"])
                self.assertTrue(ipc_checks["status"]["ok"])
                self.assertTrue(ipc_checks["cancel_power"]["ok"])
                self.assertTrue(ipc_checks["reload"]["ok"])

                preview = "\n".join(
                    [
                        f"Agent ID: {runner.agent_id} | 收到心跳: {len(hub.heartbeats)} 次 | 收到回执: {len(hub.acks)} 条",
                        f"执行前配置同步验证: MAA StagePlan = {stage_at_run_time[0]}（已生成 gui.new.json.bak）",
                        f"幂等防重验证: 重复投递 req-run-1 实际执行次数 = {len(executed_batches)}",
                        f"按需截图上传: {hub.screenshots[0]['width']}x{hub.screenshots[0]['height']} (request_id={hub.screenshots[0]['request_id']})",
                        f"本机 IPC 校验: 无效 Token -> HTTP {ipc_checks['unauth_status']} | 合法 Token -> ok={ipc_checks['status']['ok']} | 退出清理={not default_ipc_file(config.paths.data_dir).exists()}",
                    ]
                )
                Console(width=110).print(
                    Panel(Text(preview), title="PC 轻量 Agent 端到端回环验证预览", border_style="green")
                )
        finally:
            hub.stop()

    def test_online_apply_config_nested_payload_deferred_running_and_control_actions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            maa_exe = _write_sample_maa_config(root)
            config_yaml = root / "config.yaml"
            config_yaml.write_text(
                "\n".join(
                    [
                        "system:",
                        "  completion_action: sleep",
                        "  stop_processes_after_completion: false",
                        "  mute_during_automation: false",
                        "  server_chan_enabled: false",
                        "tasks:",
                        "  maa:",
                        "    enabled: true",
                        f"    script_path: {maa_exe.as_posix()}",
                        "task_order:",
                        "  - maa",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            config = Config.load(config_yaml)
            maa_running = {"flag": True}
            sync_mgr = ConfigSyncManager(
                maa_is_running_fn=lambda: maa_running["flag"],
                maaend_is_running_fn=lambda: False,
            )
            runner = AgentRunner(
                config,
                enable_tray=False,
                enable_ipc=False,
                config_sync=sync_mgr,
            )

            async def exercise() -> None:
                # 1. NAS 在线 apply_config 嵌套格式（autogame）
                ag_res = await runner.handle_command(
                    {
                        "request_id": "cfg_ag_1",
                        "action": "apply_config",
                        "payload": {
                            "scope": "autogame",
                            "autogame": {
                                "request_id": "cfg_ag_1",
                                "scope": "autogame",
                                "patch": {"system": {"completion_action": "none"}},
                            },
                        },
                    }
                )
                self.assertTrue(ag_res["ok"])
                self.assertEqual(runner.manager.config.system.completion_action, "none")

                # 2. MAA 运行中时下发嵌套脚本补丁 -> 安全拒绝并暂存延后
                maa_cmd = {
                    "request_id": "cfg_maa_1",
                    "action": "apply_config",
                    "payload": {
                        "scope": "maa",
                        "script": "maa",
                        "maa": {
                            "request_id": "cfg_maa_1",
                            "scope": "maa",
                            "script": "maa",
                            "tasks": [{"id": "0:Fight:活动关", "fields": {"StagePlan": ["DS-10"]}}],
                        },
                    },
                }
                deferred_res = await runner.handle_command(maa_cmd)
                self.assertFalse(deferred_res["ok"])
                self.assertIn("暂存", deferred_res["message"])

                # 3. MAA 退出后 flush_pending_config 自动落盘
                maa_running["flag"] = False
                flushed = await runner.flush_pending_config()
                self.assertTrue(flushed["ok"])
                self.assertIn("maa", flushed["applied_scopes"])
                disk = json.loads((maa_exe.parent / "config" / "gui.new.json").read_text(encoding="utf-8"))
                self.assertEqual(disk["Configurations"]["Default"]["TaskQueue"][0]["StagePlan"], ["DS-10"])

                # 4. stop_task / stop_all / kill_processes 指令回执
                with patch("autogame.agent.runner.stop_completion_processes", return_value=(2, ())):
                    r_stop_task = await runner.handle_command(
                        {"request_id": "req-st-1", "action": "stop_task", "task_name": "maa"}
                    )
                    r_stop_all = await runner.handle_command(
                        {"request_id": "req-sa-1", "action": "stop_all"}
                    )
                    r_kill = await runner.handle_command(
                        {"request_id": "req-kp-1", "action": "kill_processes"}
                    )
                self.assertTrue(r_stop_task["ok"])
                self.assertTrue(r_stop_all["ok"])
                self.assertTrue(r_kill["ok"])
                self.assertIn("已停止 2 个目标进程", r_kill["message"])

            asyncio.run(exercise())

    def test_verifier_regressions_attribution_str_flush_before_ack_deferred_ack_and_skyland_guard(self) -> None:
        hub = _MockNasHubServer(expected_token="token-reg")
        hub.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                maa_exe = _write_sample_maa_config(root)
                config_yaml = root / "config.yaml"
                config_yaml.write_text(
                    "\n".join(
                        [
                            "system:",
                            "  completion_action: none",
                            "  stop_processes_after_completion: false",
                            "  mute_during_automation: false",
                            "  server_chan_enabled: false",
                            "tasks:",
                            "  skyland_sign:",
                            "    enabled: true",
                            "  maa:",
                            "    enabled: true",
                            f"    script_path: {maa_exe.as_posix()}",
                            "task_order:",
                            "  - skyland_sign",
                            "  - maa",
                        ]
                    )
                    + "\n",
                    encoding="utf-8",
                )
                config = Config.load(config_yaml)
                client = HubClient(hub.url, "token-reg")
                maa_running = {"flag": True}
                sync_mgr = ConfigSyncManager(
                    maa_is_running_fn=lambda: maa_running["flag"],
                    maaend_is_running_fn=lambda: False,
                )
                runner = AgentRunner(
                    config,
                    enable_tray=False,
                    enable_ipc=False,
                    hub_client=client,
                    config_sync=sync_mgr,
                    heartbeat_interval_idle=60.0,
                    heartbeat_interval_active=60.0,
                )

                # 1. 上报快照包含 allow_custom_daily_limit，且补丁对 skyland_sign 安全剥离 daily_success_limit
                reported = sync_mgr.collect_reported_state(runner.manager)
                self.assertFalse(reported["autogame_config"]["data"]["tasks"]["skyland_sign"]["allow_custom_daily_limit"])
                self.assertTrue(reported["autogame_config"]["data"]["tasks"]["maa"]["allow_custom_daily_limit"])
                ag_patch_res = sync_mgr.apply_autogame_patch(
                    runner.manager,
                    {
                        "patch": {
                            "tasks": {
                                "skyland_sign": {"enabled": True, "daily_success_limit": 1},
                                "maa": {"daily_success_limit": 2},
                            }
                        }
                    },
                )
                self.assertTrue(ag_patch_res["applied"])

                # 2. 验证失败批次在 ack("completed") 前已主动推送含最终战报和 str 类型 attribution 的心跳
                timeline: list[str] = []
                orig_hb = client.send_heartbeat
                orig_ack = client.send_ack

                def tracked_hb(payload, **kwargs):
                    if payload.get("last_report"):
                        timeline.append("heartbeat_with_report")
                    return orig_hb(payload, **kwargs)

                def tracked_ack(req_id, status, **kwargs):
                    if req_id == "req-fail-batch" and status == "completed":
                        timeline.append("ack_completed")
                    return orig_ack(req_id, status, **kwargs)

                async def fake_failed_batch(manager, cfg, targets, **kwargs):
                    manager._runtime["skyland_sign"].state = "completed"
                    manager._runtime["maa"].state = "failed"
                    manager._runtime["maa"].last_error = "MAA 检测到游戏客户端更新提示：客户端版本过低"
                    manager._task_report_lines["maa"] = ["[08:01] [WARN] 检测到客户端更新提示: 客户端版本过低"]
                    return False

                async def run_checks() -> None:
                    runner._update_radar_summary = {
                        "pending_major_updates": {
                            "arknights": {
                                "target": "arknights",
                                "display_name": "明日方舟",
                                "old_version": "2.3.81",
                                "new_version": "2.4.01",
                            }
                        }
                    }
                    # 3. 先触发一次运行中延后的 apply_config，验证记录了 request_id 且空闲后自动回执 completed
                    defer_res = await runner.handle_command(
                        {
                            "request_id": "cfg_maa_defer_99",
                            "action": "apply_config",
                            "payload": {
                                "scope": "maa",
                                "script": "maa",
                                "maa": {
                                    "request_id": "cfg_maa_defer_99",
                                    "scope": "maa",
                                    "script": "maa",
                                    "tasks": [{"id": "0:Fight:活动关", "fields": {"StagePlan": ["DS-11"]}}],
                                },
                            },
                        }
                    )
                    self.assertFalse(defer_res["ok"])
                    self.assertEqual(runner._pending_config_ack_ids.get("maa"), "cfg_maa_defer_99")

                    # 空闲后运行失败批次 -> 自动 flush 延后配置并 ack cfg_maa_defer_99，再在 ack req-fail-batch 前推送心跳战报
                    maa_running["flag"] = False
                    with (
                        patch.object(client, "send_heartbeat", side_effect=tracked_hb),
                        patch.object(client, "send_ack", side_effect=tracked_ack),
                        patch("autogame.agent.runner.execute_task_batch", side_effect=fake_failed_batch),
                        patch("autogame.agent.runner.report_sections"),
                        patch("autogame.agent.runner.push_wechat"),
                    ):
                        await runner.handle_command(
                            {
                                "request_id": "req-fail-batch",
                                "action": "run_all",
                                "completion_action": "none",
                                "stop_processes": False,
                            }
                        )
                        if runner._batch_task is not None:
                            await runner._batch_task

                asyncio.run(run_checks())
                client.close()

                # 校验 heartbeat_with_report 严格发生在 ack_completed 之前
                self.assertIn("heartbeat_with_report", timeline)
                self.assertIn("ack_completed", timeline)
                self.assertLess(timeline.index("heartbeat_with_report"), timeline.index("ack_completed"))

                # 校验心跳 tasks[].attribution 均为可读 str（绝非 dict）
                report_hb = next(hb for hb in hub.heartbeats if hb.get("last_report"))
                self.assertIn("[原因归纳]", report_hb["last_report"]["text"])
                for task_item in report_hb["tasks"]:
                    self.assertIsInstance(task_item["attribution"], str)
                maa_card = next(t for t in report_hb["tasks"] if t["name"] == "maa")
                self.assertIn("明日方舟大版本更新", maa_card["attribution"])
                self.assertIsInstance(maa_card["attribution_detail"], dict)

                # 校验延后的 cfg_maa_defer_99 在空闲应用后自动发出了 completed 回执
                completed_defer_acks = [
                    a for a in hub.acks
                    if a.get("request_id") == "cfg_maa_defer_99" and a.get("status") == "completed"
                ]
                self.assertEqual(len(completed_defer_acks), 1)
        finally:
            hub.stop()

    def test_ipc_shutdown_and_restart_releases_lock_before_spawning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg_path = root / "config.yaml"
            cfg_path.write_text(
                "system:\n  completion_action: none\n  mute_during_automation: false\nhub:\n  enabled: false\n",
                encoding="utf-8",
            )
            config = Config.load(cfg_path)
            events: list[str] = []

            from autogame.runtime.execution_lock import ExecutionLock

            def _fake_spawn(project_root: Path, *, no_tray: bool = False) -> None:
                # 验证在调用 launch_agent_process 时 agent-instance 文件锁已释放
                lease = ExecutionLock(config.paths.lock_dir).acquire("agent-instance")
                self.assertIsNotNone(lease, "重启拉起新进程前必须先释放 agent-instance 锁")
                if lease is not None:
                    lease.release()
                events.append(f"spawn:{project_root.name}:no_tray={no_tray}")

            async def _run_restart_and_shutdown() -> None:
                # 1. 验证 /ipc/restart
                runner_restart = AgentRunner(config, enable_tray=False, enable_ipc=True)
                with patch("autogame.agent.runner.launch_agent_process", side_effect=_fake_spawn):
                    task = asyncio.create_task(runner_restart.run())
                    ipc_file = default_ipc_file(config.paths.data_dir)
                    for _ in range(50):
                        if ipc_file.is_file():
                            break
                        await asyncio.sleep(0.05)
                    client = await asyncio.to_thread(probe_local_agent, ipc_file)
                    self.assertIsNotNone(client)
                    assert client is not None
                    try:
                        res = await asyncio.to_thread(client.restart)
                        self.assertTrue(res["ok"])
                        await asyncio.wait_for(task, timeout=5.0)
                    finally:
                        client.close()

                # 2. 验证 /ipc/shutdown（不拉起新进程）
                runner_stop = AgentRunner(config, enable_tray=False, enable_ipc=True)
                with patch("autogame.agent.runner.launch_agent_process", side_effect=_fake_spawn):
                    task2 = asyncio.create_task(runner_stop.run())
                    ipc_file = default_ipc_file(config.paths.data_dir)
                    for _ in range(50):
                        if ipc_file.is_file():
                            break
                        await asyncio.sleep(0.05)
                    client2 = await asyncio.to_thread(probe_local_agent, ipc_file)
                    self.assertIsNotNone(client2)
                    assert client2 is not None
                    try:
                        res2 = await asyncio.to_thread(client2.shutdown)
                        self.assertTrue(res2["ok"])
                        await asyncio.wait_for(task2, timeout=5.0)
                    finally:
                        client2.close()

            asyncio.run(_run_restart_and_shutdown())
            self.assertEqual(events, [f"spawn:{root.name}:no_tray=True"])

        # 3. 验证 launch_agent_process Windows 静默参数
        import autogame.agent.tray as tray_mod

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").write_text("# stub\n", encoding="utf-8")
            venv_pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
            venv_pythonw.parent.mkdir(parents=True)
            venv_pythonw.write_bytes(b"stub")
            captured: dict[str, Any] = {}

            def _fake_popen(args: list[str], **kwargs: Any) -> None:
                captured["args"] = args
                captured["kwargs"] = kwargs

            with (
                patch.object(tray_mod.sys, "platform", "win32"),
                patch.object(tray_mod.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
                patch.object(tray_mod.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, create=True),
                patch.object(tray_mod.subprocess, "Popen", side_effect=_fake_popen),
            ):
                launch_agent_process(root, no_tray=False)
            self.assertEqual(captured["args"], [str(venv_pythonw), str(root / "main.py"), "--agent"])
            self.assertEqual(captured["kwargs"]["creationflags"], 0x08000200)

    def test_launch_desktop_window_is_single_instance_and_activates_existing(self) -> None:
        import ctypes
        import os
        from ctypes import wintypes
        from unittest.mock import MagicMock

        import autogame.agent.tray as tray_mod
        from autogame.runtime.execution_lock import ExecutionLock

        class _FakeProc:
            def __init__(self, alive: bool = True) -> None:
                self.alive = alive

            def poll(self) -> int | None:
                return None if self.alive else 0

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").write_text("# stub\n", encoding="utf-8")
            fake_proc = _FakeProc(alive=True)

            with (
                patch.dict(tray_mod._DESKTOP_PROCS, {}, clear=True),
                patch.object(tray_mod.subprocess, "Popen", return_value=fake_proc) as mock_popen,
                patch.object(tray_mod, "activate_existing_desktop_window", return_value=False) as mock_activate,
            ):
                # 1. 首次拉起成功；子进程仍在运行时再次点击不再 Popen，而是尝试唤起前置
                self.assertTrue(launch_desktop_window(root))
                self.assertFalse(launch_desktop_window(root))
                self.assertEqual(mock_popen.call_count, 1)
                self.assertEqual(mock_activate.call_count, 2)

                # 2. 子进程退出后允许重新拉起
                fake_proc.alive = False
                self.assertTrue(launch_desktop_window(root))
                self.assertEqual(mock_popen.call_count, 2)

            # 3. 已有外部启动的存活 desktop-window.json 时不再 Popen
            tray_mod.write_desktop_window_state(root, pid=os.getpid(), hwnd=0)
            with (
                patch.dict(tray_mod._DESKTOP_PROCS, {}, clear=True),
                patch.object(tray_mod.subprocess, "Popen", return_value=_FakeProc()) as mock_popen,
                patch.object(tray_mod, "psutil") as mock_psutil,
            ):
                mock_psutil.pid_exists.return_value = True
                self.assertFalse(launch_desktop_window(root))
                mock_popen.assert_not_called()

            # 4. 陈旧 desktop-window.json（死 PID）自动清理后正常拉起
            tray_mod.write_desktop_window_state(root, pid=999999, hwnd=12345)
            with (
                patch.dict(tray_mod._DESKTOP_PROCS, {}, clear=True),
                patch.object(tray_mod.subprocess, "Popen", return_value=_FakeProc()) as mock_popen,
                patch.object(tray_mod, "psutil") as mock_psutil,
            ):
                mock_psutil.pid_exists.return_value = False
                self.assertTrue(launch_desktop_window(root))
                mock_popen.assert_called_once()
                self.assertFalse(tray_mod.desktop_window_state_file(root).exists())

            # 5. desktop-window 文件锁被占用时不再 Popen
            lease = ExecutionLock(root / "data" / "locks").acquire("desktop-window")
            self.assertIsNotNone(lease)
            try:
                with (
                    patch.dict(tray_mod._DESKTOP_PROCS, {}, clear=True),
                    patch.object(tray_mod.subprocess, "Popen", return_value=_FakeProc()) as mock_popen,
                ):
                    self.assertFalse(launch_desktop_window(root))
                    mock_popen.assert_not_called()
            finally:
                assert lease is not None
                lease.release()

        # 6. 验证 Windows _activate_windows_hwnd 64 位安全签名与前置调用链
        fake_user32 = MagicMock()
        fake_user32.IsWindow.return_value = True
        fake_user32.IsIconic.return_value = True
        fake_windll = MagicMock(user32=fake_user32)
        hwnd = 0x1_0000_2222
        with (
            patch.object(tray_mod.sys, "platform", "win32"),
            patch.object(ctypes, "windll", fake_windll, create=True),
        ):
            self.assertTrue(tray_mod._activate_windows_hwnd(hwnd, pid=4321))
            self.assertEqual(fake_user32.ShowWindow.argtypes, [wintypes.HWND, ctypes.c_int])
            fake_user32.ShowWindow.assert_called_once_with(hwnd, tray_mod._SW_RESTORE)
            fake_user32.AllowSetForegroundWindow.assert_called_once_with(4321)
            fake_user32.BringWindowToTop.assert_called_once_with(hwnd)
            fake_user32.SetForegroundWindow.assert_called_once_with(hwnd)


if __name__ == "__main__":
    unittest.main()
