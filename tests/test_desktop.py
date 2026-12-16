"""测试桌面 Bridge 和入口解耦。"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from autogame.config import AppPaths, Config, SystemConfig, TaskConfig
from autogame.desktop.app import DesktopBackend
from autogame.desktop.bridge import DesktopBridge
from autogame.task_manager import TaskManager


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
