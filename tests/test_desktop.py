"""测试桌面 Bridge 和入口解耦。"""

from __future__ import annotations

import argparse
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import main
from autogame.config import AppPaths, Config, SystemConfig, TaskConfig
from autogame.desktop.app import (
    DesktopBackend,
    _WINDOW_ICON_HANDLES,
    _WINDOW_ICON_REFS,
    _apply_windows_window_icon,
    _find_process_top_window,
)
from autogame.desktop.bridge import DesktopBridge
from autogame.task_manager import TaskManager

try:
    from rich.console import Console
    from rich.panel import Panel
except ImportError:  # pragma: no cover
    Console = None  # type: ignore[assignment]
    Panel = None  # type: ignore[assignment]


def _print_preview(title: str, lines: list[str]) -> None:
    content = "\n".join(lines)
    if Console is not None and Panel is not None:
        Console(force_terminal=False, width=100).print(Panel(content, title=title, expand=False))
    else:
        print(f"=== {title} ===\n{content}\n")


class DirectBackend:
    """不启动线程的 Bridge 测试后端。"""

    def __init__(self, manager: TaskManager) -> None:
        self.manager = manager
        self.cancelled = False

    def cancel_batch(self) -> None:
        self.cancelled = True

    def call(self, function: object, *args: object, timeout: float = 30) -> object:
        return function(*args)  # type: ignore[operator]

    def submit(self, coroutine: object, timeout: float = 300) -> object:
        return asyncio.run(coroutine)  # type: ignore[arg-type]


class DesktopTests(unittest.TestCase):
    """验证无 HTTP 桌面接口。"""

    def make_config_file(self, root: Path) -> Config:
        path = root / "config.yaml"
        path.write_text(
            "system:\n"
            "  completion_action: none\n"
            "  server_chan_key: secret-value\n"
            "tasks:\n"
            "  skyland_sign:\n"
            "    enabled: true\n"
            "    interval_hours: 1\n",
            encoding="utf-8",
        )
        return Config.load(path)

    def test_bridge_updates_config_without_exposing_send_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(self.make_config_file(Path(directory)))
            bridge = DesktopBridge(DirectBackend(manager))  # type: ignore[arg-type]
            status = bridge.get_status()
            self.assertTrue(status["ok"])
            self.assertNotIn("secret-value", str(status))
            revealed = bridge.get_server_chan_key()
            self.assertEqual(revealed["data"]["key"], "secret-value")  # type: ignore[index]
            revision = status["data"]["config_revision"]  # type: ignore[index]

            result = bridge.update_task_config(
                "skyland_sign",
                {"start_delay_seconds": 2, "config_revision": revision},
            )
            self.assertTrue(result["ok"])

    def test_bridge_stops_targets_and_cancels_pending_batch_actions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(completion_action="none"),
                tasks={},
            )
            backend = DesktopBackend(config)
            bridge = DesktopBridge(backend)  # type: ignore[arg-type]

            with patch(
                "autogame.desktop.app.stop_completion_processes",
                return_value=(3, ()),
            ) as stop_processes:
                backend.start()
                try:
                    result = bridge.stop_target_processes()
                finally:
                    backend.stop()

            self.assertTrue(result["ok"])
            self.assertTrue(backend._batch_cancel_requested.is_set())
            self.assertEqual(result["stopped"], 3)
            stop_processes.assert_called_once_with()

    def test_desktop_backend_does_not_start_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(completion_action="none"),
                tasks={"demo": TaskConfig(enabled=True)},
            )
            backend = DesktopBackend(config)
            with patch.object(backend.manager, "run_task") as run_task:
                backend.start()
                backend.stop()
                run_task.assert_not_called()

    def test_automation_entry_does_not_import_desktop(self) -> None:
        config = Config(
            paths=AppPaths(root=Path.cwd()),
            system=SystemConfig(completion_action="none"),
            tasks={},
        )
        sys.modules.pop("autogame.desktop", None)

        def close_coroutine(coroutine: object) -> None:
            coroutine.close()  # type: ignore[attr-defined]

        with (
            patch.object(
                main,
                "_parse_args",
                return_value=argparse.Namespace(
                    automation=True,
                    agent=False,
                    no_tray=False,
                    server_chan=False,
                    completion_action_once=None,
                    config_override=None,
                ),
            ),
            patch.object(main.Config, "load", return_value=config),
            patch("asyncio.run", side_effect=close_coroutine),
        ):
            main.main()
        self.assertNotIn("autogame.desktop", sys.modules)

    def test_short_automation_argument(self) -> None:
        with patch.object(sys, "argv", ["main.py", "-a"]):
            arguments = main._parse_args()

        self.assertTrue(arguments.automation)
        self.assertFalse(arguments.server_chan)

    def test_removed_force_argument_is_rejected(self) -> None:
        with patch.object(sys, "argv", ["main.py", "-a", "-f"]):
            with self.assertRaises(SystemExit) as ctx:
                main._parse_args()
        self.assertEqual(ctx.exception.code, 2)

    def test_server_chan_automation_argument(self) -> None:
        with patch.object(sys, "argv", ["main.py", "-a", "-s"]):
            arguments = main._parse_args()

        self.assertTrue(arguments.automation)
        self.assertTrue(arguments.server_chan)

    def test_bridge_pick_path_file_and_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sample_exe = root / "demo.exe"
            sample_exe.write_text("", encoding="utf-8")

            calls: list[tuple[object, dict[str, object]]] = []

            class FakeWindow:
                def create_file_dialog(self, dialog_type: object, **kwargs: object) -> tuple[str, ...]:
                    calls.append((dialog_type, kwargs))
                    return (str(sample_exe),)

            bridge = DesktopBridge(None)  # type: ignore[arg-type]
            unready = bridge.pick_path("file")
            self.assertFalse(unready["ok"])

            bridge._bind_window(FakeWindow())
            file_res = bridge.pick_path("file", str(sample_exe), ["可执行文件 (*.exe)"])
            self.assertTrue(file_res["ok"])
            self.assertEqual(file_res["data"], {"path": str(sample_exe)})
            self.assertEqual(calls[0][1]["directory"], str(root))
            self.assertEqual(calls[0][1]["file_types"], ("可执行文件 (*.exe)",))

            folder_res = bridge.pick_path("folder", str(root))
            self.assertTrue(folder_res["ok"])
            self.assertEqual(folder_res["data"], {"path": str(sample_exe)})
            self.assertEqual(calls[1][1]["directory"], str(root))
            self.assertNotIn("file_types", calls[1][1])

            invalid = bridge.pick_path("invalid")
            self.assertFalse(invalid["ok"])

    def test_ui_bridge_and_dom_ids_match(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "autogame" / "desktop" / "ui"
        html = (ui_dir / "index.html").read_text(encoding="utf-8")
        js = (ui_dir / "app.js").read_text(encoding="utf-8")

        bridge_calls = set(re.findall(r'callDesktop\("([a-zA-Z0-9_]+)"', js))
        self.assertTrue(bridge_calls)
        for method_name in bridge_calls:
            self.assertTrue(
                callable(getattr(DesktopBridge, method_name, None)),
                f"DesktopBridge 缺少前端调用的方法：{method_name}",
            )

        defined_ids = set(re.findall(r'\bid="([^"]+)"', html)) | set(
            re.findall(r'\bid="([^"$]+)"', js)
        )
        referenced_ids = set(re.findall(r'getElementById\("([^"]+)"\)', js))
        missing_ids = referenced_ids - defined_ids
        self.assertEqual(missing_ids, set(), f"前端引用了未定义的 DOM id：{missing_ids}")

    def test_create_shortcut_script_uses_utf8_bom(self) -> None:
        root = Path(__file__).resolve().parent.parent
        script = root / "scripts" / "create-shortcut.ps1"
        raw = script.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf"))
        text = raw.decode("utf-8-sig")
        self.assertTrue(text.startswith("param("))
        self.assertIn("wscript.exe", text)
        self.assertIn("launch-desktop.vbs", text)
        self.assertIn("autogame.ico", text)
        self.assertIn("SHChangeNotify", text)
        launcher = root / "scripts" / "launch-desktop.vbs"
        self.assertTrue(launcher.is_file())
        self.assertIn("pythonw.exe", launcher.read_text(encoding="utf-8"))
        assets = root / "autogame" / "desktop" / "ui" / "assets"
        ico = (assets / "autogame.ico").read_bytes()
        self.assertEqual(ico[:4], b"\x00\x00\x01\x00")
        png = (assets / "autogame.png").read_bytes()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_bridge_cancel_power_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(completion_action="shutdown"),
                tasks={},
            )
            backend = DesktopBackend(config)
            bridge = DesktopBridge(backend)  # type: ignore[arg-type]

            with (
                patch.object(backend._power, "abort_system_shutdown", side_effect=[False, True]) as abort_os,
                patch("autogame.desktop.app.notify_wol_event_safely") as notify_wol,
            ):
                backend.start()
                try:
                    idle_result = bridge.cancel_power_action()
                    os_result = bridge.cancel_power_action()
                finally:
                    backend.stop()

            self.assertTrue(idle_result["ok"])
            self.assertFalse(idle_result["cancelled"])
            self.assertIn("没有待执行", str(idle_result["message"]))
            self.assertTrue(os_result["ok"])
            self.assertTrue(os_result["cancelled"])
            self.assertTrue(os_result["cancelled_os"])
            self.assertIn("系统关机", str(os_result["message"]))
            self.assertEqual(abort_os.call_count, 2)
            notify_wol.assert_called_once()

    def test_bridge_get_wol_status_states(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(
                paths=AppPaths(root=root),
                system=SystemConfig(completion_action="none"),
                tasks={},
            )
            manager = TaskManager(config)
            bridge = DesktopBridge(DirectBackend(manager))  # type: ignore[arg-type]

            unconfigured = bridge.get_wol_status()
            self.assertTrue(unconfigured["ok"])
            self.assertEqual(unconfigured["data"]["status"], "unconfigured")  # type: ignore[index]

            schedule_file = config.paths.schedule_file
            schedule_file.parent.mkdir(parents=True, exist_ok=True)
            schedule_file.write_text(
                '{"wol_sync": {"enabled": false, "url": "http://192.168.1.10:8090", "lead_minutes": 5}}',
                encoding="utf-8",
            )
            disabled = bridge.get_wol_status()
            self.assertTrue(disabled["ok"])
            self.assertEqual(disabled["data"]["status"], "disabled")  # type: ignore[index]

            schedule_file.write_text(
                '{"wol_sync": {"enabled": true, "url": "http://192.168.1.10:8090", "lead_minutes": 5}}',
                encoding="utf-8",
            )

            class FakeResp:
                status_code = 200

                def json(self) -> dict[str, object]:
                    return {"ok": True, "service": "autogame-wol"}

            with patch("autogame.automation.wol_sync.requests.get", return_value=FakeResp()):
                online = bridge.get_wol_status()
                ad_hoc = bridge.get_wol_status({"url": "http://192.168.1.99:8090", "enabled": False})
            self.assertTrue(online["ok"])
            self.assertEqual(online["data"]["status"], "online")  # type: ignore[index]
            self.assertIsInstance(online["data"]["latency_ms"], int)  # type: ignore[index]
            self.assertTrue(ad_hoc["ok"])
            self.assertEqual(ad_hoc["data"]["status"], "online")  # type: ignore[index]

            import requests

            with patch(
                "autogame.automation.wol_sync.requests.get",
                side_effect=requests.ConnectionError("refused"),
            ):
                offline = bridge.get_wol_status()
            self.assertTrue(offline["ok"])
            self.assertEqual(offline["data"]["status"], "offline")  # type: ignore[index]

    def test_bridge_hub_config_mask_reveal_and_clear_token(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manager = TaskManager(self.make_config_file(root))
            bridge = DesktopBridge(DirectBackend(manager))  # type: ignore[arg-type]

            initial = bridge.get_status()
            self.assertTrue(initial["ok"])
            revision = initial["data"]["config_revision"]  # type: ignore[index]

            saved = bridge.update_hub_config(
                {
                    "enabled": True,
                    "url": "http://192.168.1.10:28864/",
                    "token": "super-secret-hub-token",
                    "skip_on_major_game_update": True,
                    "config_revision": revision,
                }
            )
            self.assertTrue(saved["ok"], saved)
            self.assertNotIn("super-secret-hub-token", str(saved))
            self.assertTrue(saved["data"]["token_configured"])  # type: ignore[index]

            status = bridge.get_status()
            self.assertTrue(status["ok"])
            self.assertNotIn("super-secret-hub-token", str(status))
            self.assertEqual(status["data"]["hub"]["url"], "http://192.168.1.10:28864")  # type: ignore[index]
            self.assertTrue(status["data"]["hub"]["skip_on_major_game_update"])  # type: ignore[index]

            revealed = bridge.get_hub_token()
            self.assertTrue(revealed["ok"])
            self.assertEqual(revealed["data"]["token"], "super-secret-hub-token")  # type: ignore[index]

            # 保存掩码不覆盖真实密钥
            keep = bridge.update_hub_config(
                {"enabled": False, "token": "********"}
            )
            self.assertTrue(keep["ok"])
            self.assertEqual(bridge.get_hub_token()["data"]["token"], "super-secret-hub-token")  # type: ignore[index]

            # 显式清空密钥
            cleared = bridge.update_hub_config({"clear_token": True})
            self.assertTrue(cleared["ok"])
            self.assertEqual(bridge.get_hub_token()["data"]["token"], "")  # type: ignore[index]

    def test_bridge_agent_startup_graceful_and_mocked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(self.make_config_file(Path(directory)))
            bridge = DesktopBridge(DirectBackend(manager))  # type: ignore[arg-type]

            # 非 Windows 或脚本未就绪时优雅返回不崩溃
            with patch(
                "autogame.desktop.bridge._run_agent_startup_script",
                side_effect=RuntimeError("开机静默自启仅支持 Windows"),
            ):
                status = bridge.get_agent_status()
                self.assertTrue(status["ok"])
                self.assertFalse(status["data"]["running"])  # type: ignore[index]
                self.assertFalse(status["data"]["startup_supported"])  # type: ignore[index]
                toggle = bridge.set_agent_startup(True)
                self.assertFalse(toggle["ok"])
                self.assertIn("Windows", str(toggle["error"]))

            # 脚本可用时正确透传状态与开关
            with patch(
                "autogame.desktop.bridge._run_agent_startup_script",
                side_effect=[
                    {"installed": True, "enabled": True, "task_name": "AutoGameAgent", "message": "已启用"},
                    {"installed": True, "enabled": True, "task_name": "AutoGameAgent", "message": "已安装自启"},
                    {"installed": False, "enabled": False, "task_name": "AutoGameAgent", "message": "已移除自启"},
                ],
            ) as run_ps:
                st = bridge.get_agent_status()
                self.assertTrue(st["ok"])
                self.assertTrue(st["data"]["startup_supported"])  # type: ignore[index]
                self.assertTrue(st["data"]["startup_enabled"])  # type: ignore[index]

                en = bridge.set_agent_startup(True)
                self.assertTrue(en["ok"])
                self.assertTrue(en["data"]["enabled"])  # type: ignore[index]

                dis = bridge.set_agent_startup(False)
                self.assertTrue(dis["ok"])
                self.assertFalse(dis["data"]["enabled"])  # type: ignore[index]
            self.assertEqual([c.args for c in run_ps.call_args_list], [("-Status",), ("-Install",), ("-Remove",)])

    def test_desktop_local_ipc_delegation_and_window_close_preserves_agent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config_file(root)
            ipc_token = "local-ipc-test-token"
            recorded: list[tuple[str, str, dict[str, object]]] = []

            class FakeAgentHandler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: object) -> None:
                    return None

                def _send_json(self, code: int, body: dict[str, object]) -> None:
                    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)

                def _authorized(self) -> bool:
                    if self.headers.get("X-Agent-Token") != ipc_token:
                        self._send_json(401, {"ok": False, "error": "unauthorized"})
                        return False
                    return True

                def do_GET(self) -> None:  # noqa: N802
                    if not self._authorized():
                        return
                    recorded.append(("GET", self.path, {}))
                    if self.path == "/ipc/health":
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "data": {
                                    "pid": 43210,
                                    "started_at": "2026-12-18T00:00:00Z",
                                    "hub_connected": True,
                                    "batch_running": True,
                                },
                            },
                        )
                        return
                    if self.path == "/ipc/status":
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "data": {
                                    "status": "running",
                                    "batch_running": True,
                                    "power_pending": True,
                                    "power_pending_action": "sleep",
                                    "agent_pid": 43210,
                                    "hub_connected": True,
                                    "config_revision": "rev-from-agent",
                                    "system": {"log_level": "INFO", "completion_action": "sleep"},
                                    "tasks": [{"name": "skyland_sign", "enabled": True, "state": "running"}],
                                },
                            },
                        )
                        return
                    self._send_json(404, {"ok": False, "error": "not found"})

                def do_POST(self) -> None:  # noqa: N802
                    if not self._authorized():
                        return
                    length = int(self.headers.get("Content-Length") or "0")
                    body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                    recorded.append(("POST", self.path, body))
                    responses: dict[str, dict[str, object]] = {
                        "/ipc/run-all": {"ok": True, "accepted": True, "message": "Agent 已启动全部任务"},
                        "/ipc/run-task": {"ok": True, "accepted": True, "message": "Agent 已启动单任务"},
                        "/ipc/stop-task": {"ok": True, "stopped": True, "message": "Agent 已暂停单任务"},
                        "/ipc/stop-all": {"ok": True, "stopped": 1, "message": "Agent 已停止全部任务"},
                        "/ipc/kill-processes": {"ok": True, "stopped": 2, "remaining": [], "message": "Agent 已关闭目标进程"},
                        "/ipc/cancel-power": {"ok": True, "cancelled": True, "cancelled_batch": True, "cancelled_os": False, "message": "Agent 已取消电源倒计时"},
                        "/ipc/reload-config": {"ok": True, "message": "Agent 已重载配置"},
                    }
                    self._send_json(200, responses.get(self.path, {"ok": False, "error": "unknown"}))

            server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAgentHandler)
            port = int(server.server_address[1])
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                ipc_file = config.paths.agent_ipc_file
                ipc_file.parent.mkdir(parents=True, exist_ok=True)
                ipc_file.write_text(
                    json.dumps(
                        {
                            "pid": 43210,
                            "port": port,
                            "token": ipc_token,
                            "started_at": "2026-12-18T00:00:00Z",
                        }
                    ),
                    encoding="utf-8",
                )

                backend = DesktopBackend(config)
                bridge = DesktopBridge(backend)
                with (
                    patch.object(backend, "start_batch") as standalone_start,
                    patch.object(backend.manager, "shutdown") as standalone_shutdown,
                ):
                    backend.start()
                    try:
                        self.assertTrue(backend.agent_attached)

                        status = bridge.get_status()
                        self.assertTrue(status["ok"])
                        self.assertTrue(status["data"]["batch_running"])  # type: ignore[index]
                        self.assertTrue(status["data"]["agent"]["running"])  # type: ignore[index]
                        self.assertEqual(status["data"]["agent"]["pid"], 43210)  # type: ignore[index]
                        self.assertTrue(status["data"]["agent"]["hub_connected"])  # type: ignore[index]

                        self.assertTrue(bridge.run_all_tasks("sleep")["accepted"])
                        self.assertTrue(bridge.run_task("skyland_sign", True)["accepted"])
                        self.assertTrue(bridge.stop_task("skyland_sign")["stopped"])
                        self.assertEqual(bridge.stop_all_tasks()["stopped"], 1)
                        self.assertEqual(bridge.stop_target_processes()["stopped"], 2)
                        self.assertTrue(bridge.cancel_power_action()["cancelled"])
                        self.assertTrue(bridge.update_system_config({"log_level": "DEBUG"})["ok"])
                        standalone_start.assert_not_called()
                    finally:
                        # 关闭桌面窗口时不得调用 standalone shutdown，也不得通知 Agent 退出
                        backend.stop()
                    standalone_shutdown.assert_not_called()

                forwarded_paths = [path for _, path, _ in recorded]
                for expected in (
                    "/ipc/health",
                    "/ipc/status",
                    "/ipc/run-all",
                    "/ipc/run-task",
                    "/ipc/stop-task",
                    "/ipc/stop-all",
                    "/ipc/kill-processes",
                    "/ipc/cancel-power",
                    "/ipc/reload-config",
                ):
                    self.assertIn(expected, forwarded_paths)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3.0)

            # Agent 停止后，桌面端自动无痛回退独立模式
            fallback_backend = DesktopBackend(config)
            fallback_bridge = DesktopBridge(fallback_backend)
            fallback_backend.start()
            try:
                fallback_status = fallback_bridge.get_status()
                self.assertTrue(fallback_status["ok"])
                self.assertFalse(fallback_status["data"]["agent"]["running"])  # type: ignore[index]
                self.assertEqual(fallback_status["data"]["agent"]["mode"], "standalone")  # type: ignore[index]
            finally:
                fallback_backend.stop()

            _print_preview(
                "桌面端与后台 Agent 本机 IPC 协同预览",
                [
                    f"IPC 回环地址：127.0.0.1:{port}（X-Agent-Token 鉴权通过）",
                    f"已验证转发路径：{', '.join(sorted(set(forwarded_paths)))}",
                    "窗口关闭保护：协同模式下关闭窗口未调用本地 shutdown，后台 Agent 保持运行",
                    "离线降级验证：Agent 停止后自动回退 standalone 独立 TaskManager 模式",
                ],
            )

    def test_ui_templates_use_hub_port_28864_and_dual_schedule_controls(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "autogame" / "desktop" / "ui"
        html = (ui_dir / "index.html").read_text(encoding="utf-8")
        js = (ui_dir / "app.js").read_text(encoding="utf-8")
        self.assertIn("28864", html)
        self.assertNotIn("8090", html)
        self.assertIn("中枢服务（NAS）", html)
        self.assertIn("NAS 中枢调度", html)
        self.assertIn("本机计划任务", html)
        self.assertIn("agentStartupEnabled", html)
        self.assertIn("hubSkipOnMajorGameUpdate", html)
        self.assertIn("update_hub_config", js)
        self.assertIn("set_agent_startup", js)
        self.assertIn("仅本次批量运行使用当前完成后设置，不覆盖默认配置", html)
        self.assertIn("completionSettingsBeforeOnce", js)
        self.assertIn("delete patch.stop_processes_after_completion", js)
        self.assertIn("delete patch.server_chan_enabled", js)

    def test_single_task_skips_completion_actions_and_once_overrides_all_post_run(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, patch

        from autogame.config import AppPaths, Config, SystemConfig, TaskConfig

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config(
                paths=AppPaths(root=root),
                system=SystemConfig(
                    stop_processes_after_completion=True,
                    completion_action="shutdown",
                    completion_action_delay_seconds=5,
                    server_chan_enabled=True,
                    server_chan_key="SCT_TEST_KEY",
                    mute_during_automation=False,
                ),
                tasks={
                    "maa": TaskConfig(enabled=True, daily_success_limit=2),
                },
            )
            backend = DesktopBackend(config)

            async def _fake_execute_batch(*_args, **_kwargs) -> bool:
                return False

            # 1) 单任务启动：即使显式传入完成后动作，也不触发停止进程 / Server 酱 / 电源动作
            with (
                patch("autogame.desktop.app.execute_task_batch", side_effect=_fake_execute_batch),
                patch("autogame.desktop.app.stop_completion_processes") as mock_stop_procs,
                patch("autogame.desktop.app.push_wechat") as mock_push,
                patch.object(backend._power, "execute", new=AsyncMock(return_value=True)) as mock_power,
                patch("autogame.desktop.app.notify_wol_event_safely"),
            ):
                asyncio.run(
                    backend._run_batch(
                        completion_action="shutdown",
                        task_names=["maa"],
                        allow_over_quota=True,
                        stop_processes=True,
                        server_chan_enabled=True,
                    )
                )
                mock_stop_procs.assert_not_called()
                mock_push.assert_not_called()
                mock_power.assert_not_awaited()

            # 2) 批量启动（仅本次覆盖关闭全部完成后动作）：不停止进程、不发 Server 酱、不执行电源动作
            with (
                patch("autogame.desktop.app.execute_task_batch", side_effect=_fake_execute_batch),
                patch("autogame.desktop.app.stop_completion_processes") as mock_stop_procs,
                patch("autogame.desktop.app.push_wechat") as mock_push,
                patch.object(backend._power, "execute", new=AsyncMock(return_value=True)) as mock_power,
                patch("autogame.desktop.app.notify_wol_event_safely"),
            ):
                asyncio.run(
                    backend._run_batch(
                        completion_action="none",
                        task_names=None,
                        allow_over_quota=False,
                        stop_processes=False,
                        server_chan_enabled=False,
                    )
                )
                mock_stop_procs.assert_not_called()
                mock_push.assert_not_called()
                mock_power.assert_not_awaited()

    def test_apply_windows_window_icon_sets_64bit_types_winforms_and_class_icons(self) -> None:
        import ctypes
        import os
        from ctypes import wintypes
        from unittest.mock import MagicMock

        import autogame.desktop.app as desktop_app

        with tempfile.TemporaryDirectory() as directory:
            icon_path = Path(directory) / "autogame.ico"
            icon_path.write_bytes(b"\x00\x00\x01\x00")

            big_handle = 0x1_0000_1234
            small_handle = 0x1_0000_5678
            own_hwnd = 0x1_0000_9999
            other_pid_hwnd = 0x1_0000_AAAA

            sent_messages: list[tuple[int, int, int, int]] = []
            class_long_calls: list[tuple[int, int, int]] = []

            fake_user32 = MagicMock()
            fake_user32.GetSystemMetrics.side_effect = lambda idx: {11: 32, 12: 32, 49: 16, 50: 16}[idx]
            fake_user32.LoadImageW.side_effect = [big_handle, small_handle]
            fake_user32.SendMessageW.side_effect = lambda hwnd, msg, wp, lp: (
                sent_messages.append((hwnd, msg, wp, lp)) or 0
            )
            fake_user32.SetClassLongPtrW.side_effect = lambda hwnd, idx, val: (
                class_long_calls.append((hwnd, idx, val)) or 0
            )

            # 模拟 EnumWindows：存在其他 PID 同名窗口 + 当前 PID 标题匹配可见窗口
            cur_pid = os.getpid()
            windows = [
                (other_pid_hwnd, cur_pid + 999, True, "游伴"),
                (own_hwnd, cur_pid, True, "游伴"),
            ]
            win_by_hwnd = {h: (p, v, t) for h, p, v, t in windows}

            def _fake_is_visible(hwnd: int) -> bool:
                return win_by_hwnd[hwnd][1]

            def _fake_get_pid(hwnd: int, pid_ptr: Any) -> int:
                pid_ptr._obj.value = win_by_hwnd[hwnd][0]
                return 1

            def _fake_get_len(hwnd: int) -> int:
                return len(win_by_hwnd[hwnd][2])

            def _fake_get_text(hwnd: int, buf: Any, _max: int) -> int:
                buf.value = win_by_hwnd[hwnd][2]
                return len(buf.value)

            def _fake_enum(cb: Any, _lp: int) -> bool:
                for h, _, _, _ in windows:
                    if not cb(h, 0):
                        break
                return True

            fake_user32.IsWindowVisible.side_effect = _fake_is_visible
            fake_user32.GetWindowThreadProcessId.side_effect = _fake_get_pid
            fake_user32.GetWindowTextLengthW.side_effect = _fake_get_len
            fake_user32.GetWindowTextW.side_effect = _fake_get_text
            fake_user32.EnumWindows.side_effect = _fake_enum

            class _FakeHandle:
                def ToInt64(self) -> int:
                    return own_hwnd

            class _FakeNative:
                Handle = _FakeHandle()

            class _FakeWindow:
                native = _FakeNative()

            fake_windll = MagicMock(user32=fake_user32)
            with (
                patch.object(desktop_app.sys, "platform", "win32"),
                patch.object(ctypes, "windll", fake_windll, create=True),
                patch.dict(_WINDOW_ICON_HANDLES, {}, clear=True),
                patch.dict(_WINDOW_ICON_REFS, {}, clear=True),
            ):
                found = _find_process_top_window(fake_user32, "游伴")
                self.assertEqual(found, own_hwnd)

                ok = _apply_windows_window_icon("游伴", icon_path, window=_FakeWindow())
                self.assertTrue(ok)
                # 64 位签名已显式设置
                self.assertEqual(
                    fake_user32.SendMessageW.argtypes,
                    [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
                )
                self.assertEqual(fake_user32.SendMessageW.restype, ctypes.c_ssize_t)
                self.assertEqual(
                    fake_user32.SetClassLongPtrW.argtypes,
                    [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t],
                )
                self.assertEqual(fake_user32.SetClassLongPtrW.restype, ctypes.c_ssize_t)
                self.assertEqual(
                    sent_messages,
                    [
                        (own_hwnd, 0x0080, 0, small_handle),
                        (own_hwnd, 0x0080, 1, big_handle),
                        (own_hwnd, 0x0080, 2, small_handle),
                    ],
                )
                self.assertEqual(
                    class_long_calls,
                    [
                        (own_hwnd, -14, big_handle),
                        (own_hwnd, -34, small_handle),
                    ],
                )
                # 再次调用应复用缓存，不重复 LoadImageW
                ok_cached = _apply_windows_window_icon("游伴", icon_path, window=None)
                self.assertTrue(ok_cached)
                self.assertEqual(fake_user32.LoadImageW.call_count, 2)

            _print_preview(
                "Windows 64 位窗口与任务栏图标设置核验",
                [
                    f"过滤跨进程同名窗口：{hex(other_pid_hwnd)} 已忽略，命中本进程 {hex(own_hwnd)}",
                    f"WM_SETICON：ICON_SMALL(0)={hex(small_handle)}, ICON_BIG(1)={hex(big_handle)}, ICON_SMALL2(2)={hex(small_handle)}",
                    f"SetClassLongPtrW：GCLP_HICON(-14)={hex(big_handle)}, GCLP_HICONSM(-34)={hex(small_handle)}",
                    "句柄缓存复用：二次调用 LoadImageW 次数保持 2",
                ],
            )

    def test_ensure_agent_running_and_close_window_action_and_bridge_lifecycle(self) -> None:
        from autogame.desktop.app import _handle_desktop_window_closed, ensure_agent_running

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config_file(root)

            # 1. 已存活时不重复拉起
            with (
                patch("autogame.desktop.app.LocalAgentClient.probe", return_value={"pid": 111, "running": True}),
                patch("autogame.desktop.app.launch_agent_process") as mock_launch,
            ):
                info = ensure_agent_running(config, timeout=0.5, poll_interval=0.05)
                self.assertEqual(info["pid"], 111)  # type: ignore[index]
                mock_launch.assert_not_called()

            # 2. 未存活时静默拉起并轮询等待就绪
            with (
                patch("autogame.desktop.app.LocalAgentClient.probe", side_effect=[None, None, {"pid": 222, "running": True}]),
                patch("autogame.desktop.app.launch_agent_process") as mock_launch,
            ):
                info2 = ensure_agent_running(config, timeout=1.0, poll_interval=0.01)
                self.assertEqual(info2["pid"], 222)  # type: ignore[index]
                mock_launch.assert_called_once_with(config.paths.root)

            # 3. 关闭窗口策略：默认 tray 不发 shutdown，exit 时发送 /ipc/shutdown
            backend = DesktopBackend(config)
            with (
                patch("autogame.desktop.app.LocalAgentClient.probe", return_value={"pid": 222}),
                patch("autogame.desktop.app.LocalAgentClient.post_action") as mock_post,
            ):
                self.assertFalse(_handle_desktop_window_closed(backend))
                mock_post.assert_not_called()

            backend.manager.update_system_config({"close_window_action": "exit"})
            with (
                patch("autogame.desktop.app.LocalAgentClient.probe", side_effect=[{"pid": 222}, None]),
                patch("autogame.desktop.app.LocalAgentClient.post_action", return_value={"ok": True}) as mock_post,
            ):
                self.assertTrue(_handle_desktop_window_closed(backend, wait_timeout=0.3))
                mock_post.assert_called_once_with("/ipc/shutdown", {}, timeout=2.0)

            # 4. DesktopBridge start/restart/stop_agent 协调
            bridge = DesktopBridge(DirectBackend(backend.manager))  # type: ignore[arg-type]
            with (
                patch("autogame.desktop.app.ensure_agent_running", return_value={"pid": 333, "running": True}),
                patch.object(bridge, "get_agent_status", return_value={"ok": True, "data": {"running": True, "pid": 333}}),
            ):
                started = bridge.start_agent()
                self.assertTrue(started["ok"])
                self.assertEqual(started["data"]["pid"], 333)  # type: ignore[index]

            with (
                patch("autogame.desktop.bridge.LocalAgentClient.probe", side_effect=[
                    {"pid": 333, "started_at": "t1"},
                    None,
                    {"pid": 444, "started_at": "t2"},
                ]),
                patch("autogame.desktop.bridge.LocalAgentClient.post_action", return_value={"ok": True}) as mock_post,
                patch.object(bridge, "get_agent_status", return_value={"ok": True, "data": {"running": True, "pid": 444}}),
            ):
                restarted = bridge.restart_agent(timeout=1.5)
                self.assertTrue(restarted["ok"])
                self.assertEqual(restarted["data"]["pid"], 444)  # type: ignore[index]
                mock_post.assert_called_once_with("/ipc/restart", {}, timeout=2.0)

            with (
                patch("autogame.desktop.bridge.LocalAgentClient.probe", side_effect=[{"pid": 444}, None]),
                patch("autogame.desktop.bridge.LocalAgentClient.post_action", return_value={"ok": True}) as mock_post,
                patch.object(bridge, "get_agent_status", return_value={"ok": True, "data": {"running": False}}),
            ):
                stopped = bridge.stop_agent(timeout=1.0)
                self.assertTrue(stopped["ok"])
                self.assertFalse(stopped["data"]["running"])  # type: ignore[index]
                mock_post.assert_called_once_with("/ipc/shutdown", {}, timeout=2.0)

    def test_run_desktop_app_blocks_duplicate_instance_and_activates_existing(self) -> None:
        from autogame.desktop.app import run_desktop_app
        from autogame.runtime.execution_lock import ExecutionLock

        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config_file(Path(directory))
            lease = ExecutionLock(config.paths.lock_dir).acquire("desktop-window")
            self.assertIsNotNone(lease)
            try:
                with (
                    patch("autogame.desktop.app.activate_existing_desktop_window") as mock_activate,
                    patch("autogame.desktop.app.ensure_agent_running") as mock_ensure,
                ):
                    run_desktop_app(config)
                    mock_activate.assert_called_once_with(config.paths.root)
                    mock_ensure.assert_not_called()
            finally:
                assert lease is not None
                lease.release()

    def test_desktop_updates_local_and_hub_modes_and_open_url(self) -> None:
        from autogame.desktop.updates import (
            ARKNIGHTS_VERSION_URL,
            ENDFIELD_LAUNCHER_LATEST_URL,
            ENDFIELD_LATEST_URL,
            DesktopUpdateService,
        )

        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config_file(Path(directory))
            manager = TaskManager(config)
            bridge = DesktopBridge(DirectBackend(manager))  # type: ignore[arg-type]

            # 1. 单机直检模式（全 mock，禁止真实公网请求）
            def fake_get(url: str, _timeout: float) -> dict[str, object]:
                if url == ARKNIGHTS_VERSION_URL:
                    return {"clientVersion": "2.8.01", "resVersion": "26-12-23-16-37-55-81331393"}
                if url == ENDFIELD_LATEST_URL:
                    return {"version": "1.7.2", "client_version": "1.7.2", "pre_download": {}}
                if url == ENDFIELD_LAUNCHER_LATEST_URL:
                    return {
                        "version": "1.7.4",
                        "zip_package_url": "https://launcher-sign.hycdn.cn/abYeZZ16BPluCFyT/HypergryphLauncher_v1.7.4.1711_1_1_official.zip",
                    }
                if "raw.githubusercontent.com" in url:
                    raise RuntimeError("HTTP 503")
                if "cdn.jsdelivr.net" in url:
                    return {
                        "activity": {"name": "未许之地·复刻", "time": 1797364800},
                        "gacha": {"pool": "跨年欢庆·中坚", "time": 1798056000},
                        "last_updated": "2026-12-23 20:25:03.000",
                    }
                raise AssertionError(f"未预期请求：{url}")

            bridge._updates = DesktopUpdateService(
                http_get_json=fake_get,
                local_versions_fn=lambda _cfg, allow_adb=True: {
                    "arknights": "2.8.01",
                    "endfield": "1.7.2",
                    "endfield_source": "registry:hg_warm_up_once",
                    "endfield_launcher": "1.7.4.1704",
                    "endfield_launcher_source": "launcher_exe",
                    "maa_resource": "2026-12-18 13:01:48.000",
                    "maa_resource_label": "未许之地·复刻#1216",
                },
            )
            checked = bridge.check_updates()
            self.assertTrue(checked["ok"])
            self.assertEqual(checked["data"]["mode"], "local")  # type: ignore[index]
            ef_card = checked["data"]["targets"]["endfield"]  # type: ignore[index]
            self.assertEqual(ef_card["local_version"], "1.7.2")
            self.assertEqual(ef_card["local_source"], "registry:hg_warm_up_once")
            self.assertEqual(ef_card["launcher_latest_version"], "1.7.4")
            self.assertEqual(ef_card["launcher_latest_build"], "1.7.4.1711")
            self.assertEqual(ef_card["launcher_local_version"], "1.7.4.1704")
            self.assertFalse(ef_card["major_pending"])
            maa_card = checked["data"]["targets"]["maa_resource"]  # type: ignore[index]
            self.assertEqual(maa_card["display_version"], "跨年欢庆·中坚#1224")
            self.assertEqual(maa_card["local_display_version"], "未许之地·复刻#1216")
            self.assertTrue(maa_card["has_update"])

            acked = bridge.ack_update("maa_resource")
            self.assertTrue(acked["ok"])
            self.assertFalse(acked["data"]["targets"]["maa_resource"]["has_update"])  # type: ignore[index]

            # 1b. 同标签不同时间戳时不误标为有新版本
            bridge._updates = DesktopUpdateService(
                http_get_json=fake_get,
                local_versions_fn=lambda _cfg, allow_adb=True: {
                    "arknights": "2.8.01",
                    "endfield": "",
                    "maa_resource": "2026-12-23 20:00:00.000",
                    "maa_resource_label": "跨年欢庆·中坚#1224",
                },
            )
            same_label = bridge.check_updates()
            self.assertTrue(same_label["ok"])
            same_card = same_label["data"]["targets"]["maa_resource"]  # type: ignore[index]
            self.assertFalse(same_card["has_update"])
            self.assertEqual(same_card["status"], "ok")

            # 2. 中枢模式：拉取快照并合并本机最新探测值
            manager.config.hub.enabled = True
            manager.config.hub.url = "http://127.0.0.1:28864"

            class _FakeHubClient:
                def fetch_updates(self, timeout: float = 5.0) -> dict[str, object]:
                    return {
                        "last_checked_at": "2026-12-25T12:00:00+08:00",
                        "targets": {
                            "arknights": {"name": "明日方舟", "latest_version": "2.8.01", "local_version": "2.8.01", "status": "ok"},
                            "endfield": {"name": "明日方舟：终末地", "latest_version": "1.7.2", "local_version": "", "status": "ok"},
                            "maa_resource": {
                                "name": "MAA 资源",
                                "latest_version": "2026-12-23 20:25:03.000",
                                "display_version": "跨年欢庆·中坚#1224",
                                "local_version": "2026-12-18 13:01:48.000",
                                "status": "update_available",
                                "has_update": True,
                            },
                        },
                        "pending_major_updates": {},
                    }

                def report_shadow(self, _payload: dict[str, object], timeout: float = 5.0) -> dict[str, object]:
                    return {"ok": True}

                def close(self) -> None:
                    return None

            bridge._updates = DesktopUpdateService(
                hub_client_factory=lambda _u, _t: _FakeHubClient(),  # type: ignore[return-value,arg-type]
                local_versions_fn=lambda _cfg, allow_adb=True: {
                    "arknights": "2.8.01",
                    "endfield": "",
                    "maa_resource": "2026-12-23 20:25:03.000",
                    "maa_resource_label": "跨年欢庆·中坚#1224",
                },
            )
            with patch.object(bridge._updates, "_report_shadow_async") as mock_sync:
                hub_snap = bridge.get_updates()
                self.assertTrue(hub_snap["ok"])
                self.assertEqual(hub_snap["data"]["mode"], "hub")  # type: ignore[index]
                merged_maa = hub_snap["data"]["targets"]["maa_resource"]  # type: ignore[index]
                self.assertEqual(merged_maa["local_display_version"], "跨年欢庆·中坚#1224")
                self.assertFalse(merged_maa["has_update"])
                mock_sync.assert_called_once()

            # 3. open_external_url 安全校验
            with patch("autogame.desktop.bridge.webbrowser.open") as mock_open:
                self.assertTrue(bridge.open_external_url("https://github.com/MaaAssistantArknights/MaaResource")["ok"])
                mock_open.assert_called_once_with("https://github.com/MaaAssistantArknights/MaaResource")
                self.assertFalse(bridge.open_external_url("javascript:alert(1)")["ok"])
