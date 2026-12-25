"""测试配置保存、路径和日志保留。"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from autogame.config import AppPaths, Config, HubConfig, SystemConfig
from autogame.config_store import ConfigConflictError, ConfigStore
from autogame.logger import _cleanup_old_logs


class ConfigTests(unittest.TestCase):
    """验证正式配置编辑行为。"""

    def test_paths_keep_runtime_data_outside_source_package(self) -> None:
        paths = AppPaths(root=Path("D:/demo"))
        self.assertEqual(paths.config_file, Path("D:/demo/config.yaml"))
        self.assertEqual(paths.state_file, Path("D:/demo/data/state.json"))
        self.assertEqual(
            paths.skyland_token_file,
            Path("D:/demo/data/skyland_sign/token.txt"),
        )

    def test_explicit_config_path_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            custom_path = root / "custom.yaml"
            config = Config.load(custom_path)
            self.assertEqual(config.cfg_path, custom_path)

            data_config = Config.load(root / "data" / "config.yaml")
            self.assertEqual(data_config.db_path, root / "data" / "state.json")

    def test_save_preserves_comments_backup_and_revision(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(
                "system:\n"
                "  log_level: INFO\n"
                "tasks:\n"
                "  demo:\n"
                "    enabled: true # 任务注释\n"
                "    interval_hours: 1\n",
                encoding="utf-8",
            )
            store = ConfigStore(path)
            revision = store.revision()
            store.update_task(
                "demo",
                {"start_delay_seconds": 2, "script_path": "C:/demo.exe"},
                expected_revision=revision,
            )

            text = path.read_text(encoding="utf-8")
            self.assertIn("任务注释", text)
            self.assertIn("start_delay_seconds: 2", text)
            self.assertNotIn("interval_hours:", text)
            self.assertTrue(path.with_name("config.yaml.bak").exists())
            with self.assertRaises(ConfigConflictError):
                store.update_task(
                    "demo",
                    {"start_delay_seconds": 3},
                    expected_revision=revision,
                )

    def test_removed_webhook_port_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(
                "system:\n  webhook_port: 8000\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                Config.load(path)

    def test_completion_action_uses_minute_timeout(self) -> None:
        config = SystemConfig(
            automation_timeout_minutes=30,
            completion_action="hibernate",
            completion_action_delay_seconds=60,
        )

        self.assertEqual(config.automation_timeout_minutes, 30)
        self.assertTrue(config.stop_processes_after_completion)
        self.assertTrue(config.mute_during_automation)
        self.assertTrue(config.server_chan_enabled)
        self.assertFalse(hasattr(config, "shutdown_on_complete"))

    def test_server_chan_enabled_can_be_updated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(
                "system:\n  server_chan_enabled: true\n",
                encoding="utf-8",
            )

            ConfigStore(path).update_system({"server_chan_enabled": False})

            self.assertFalse(Config.load(path).system.server_chan_enabled)

    def test_stop_processes_after_completion_can_be_updated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text("system:\n  stop_processes_after_completion: true\n", encoding="utf-8")

            ConfigStore(path).update_system({"stop_processes_after_completion": False})

            self.assertFalse(Config.load(path).system.stop_processes_after_completion)

    def test_skyland_account_patch_keeps_existing_password_when_blank(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(
                "tasks:\n  skyland_sign:\n    account:\n"
                "      phone: '13800000000'\n      password: existing-secret\n",
                encoding="utf-8",
            )
            ConfigStore(path).update_task(
                "skyland_sign", {"account": {"phone": "13900000000"}}
            )
            account = Config.load(path).tasks["skyland_sign"].account
            self.assertIsNotNone(account)
            assert account is not None
            self.assertEqual(account.phone, "13900000000")
            self.assertEqual(account.password.get_secret_value(), "existing-secret")

    def test_cleanup_keeps_recent_logs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log_dir = Path(directory)
            old_log = log_dir / "old.log"
            recent_log = log_dir / "recent.log"
            old_log.write_text("old", encoding="utf-8")
            recent_log.write_text("recent", encoding="utf-8")
            old_time = time.time() - 8 * 24 * 60 * 60
            os.utime(old_log, (old_time, old_time))

            _cleanup_old_logs(log_dir)

            self.assertFalse(old_log.exists())
            self.assertTrue(recent_log.exists())

    def test_hub_config_defaults_validation_and_safe_dict(self) -> None:
        paths = AppPaths(root=Path("D:/demo"))
        self.assertEqual(paths.agent_ipc_file, Path("D:/demo/data/agent-ipc.json"))

        default_hub = HubConfig()
        self.assertFalse(default_hub.enabled)
        self.assertEqual(default_hub.url, "")
        self.assertEqual(default_hub.token_value, "")
        self.assertEqual(default_hub.lead_minutes, 5)
        self.assertEqual(default_hub.schedule_mode, "nas")
        self.assertEqual(default_hub.scheduled_times, [])
        self.assertEqual(default_hub.scheduled_completion_action, "sleep")
        self.assertFalse(default_hub.skip_on_major_game_update)

        hub = HubConfig(
            enabled=True,
            url="http://192.168.1.10:28864/",
            token="hub-secret-key",
            lead_minutes=8,
            schedule_mode="nas",
            scheduled_times=["20:00", "08:00", "08:00"],
            scheduled_completion_action="shutdown",
            skip_on_major_game_update=True,
        )
        self.assertEqual(hub.url, "http://192.168.1.10:28864")
        self.assertEqual(hub.token_value, "hub-secret-key")
        self.assertEqual(hub.scheduled_times, ["08:00", "20:00"])
        safe = hub.safe_dict()
        self.assertNotIn("token", safe)
        self.assertTrue(safe["token_configured"])
        self.assertNotIn("hub-secret-key", str(safe))

        with self.assertRaises(ValueError):
            HubConfig(url="ftp://192.168.1.10:28864")
        with self.assertRaises(ValueError):
            HubConfig(scheduled_times=["25:61"])

    def test_hub_config_auto_migrates_from_legacy_schedule_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.yaml"
            config_path.write_text("system:\n  log_level: INFO\n", encoding="utf-8")
            schedule_path = root / "data" / "schedule.json"
            schedule_path.parent.mkdir(parents=True, exist_ok=True)
            schedule_path.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "times": ["20:30", "07:30"],
                        "wol_sync": {
                            "enabled": True,
                            "url": "http://192.168.1.10:28864/",
                            "lead_minutes": 10,
                            "token": "legacy-secret",
                        },
                    }
                ),
                encoding="utf-8",
            )

            loaded = Config.load(config_path)
            self.assertTrue(loaded.hub.enabled)
            self.assertEqual(loaded.hub.url, "http://192.168.1.10:28864")
            self.assertEqual(loaded.hub.token_value, "legacy-secret")
            self.assertEqual(loaded.hub.lead_minutes, 10)
            self.assertEqual(loaded.hub.scheduled_times, ["07:30", "20:30"])

            # config.yaml 显式填写 hub.url 时优先使用 config.yaml
            config_path.write_text(
                "hub:\n"
                "  enabled: false\n"
                "  url: 'http://192.168.1.99:28864'\n"
                "  token: 'new-secret'\n",
                encoding="utf-8",
            )
            overridden = Config.load(config_path)
            self.assertFalse(overridden.hub.enabled)
            self.assertEqual(overridden.hub.url, "http://192.168.1.99:28864")
            self.assertEqual(overridden.hub.token_value, "new-secret")

    def test_update_hub_preserves_legacy_migrated_fields_when_writing_partial_patch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.yaml"
            config_path.write_text("system:\n  log_level: INFO\n", encoding="utf-8")
            schedule_path = root / "data" / "schedule.json"
            schedule_path.parent.mkdir(parents=True, exist_ok=True)
            schedule_path.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "times": ["20:30", "07:30"],
                        "wol_sync": {
                            "enabled": True,
                            "url": "http://192.168.1.10:28864",
                            "lead_minutes": 10,
                            "token": "legacy-secret-token",
                        },
                    }
                ),
                encoding="utf-8",
            )

            # 模拟桌面设置页仅切换开关（提交 url 与开关，不提交 token）
            store = ConfigStore(config_path)
            updated = store.update_hub(
                {
                    "enabled": True,
                    "url": "http://192.168.1.10:28864",
                    "skip_on_major_game_update": True,
                }
            )
            self.assertTrue(updated.hub.enabled)
            self.assertEqual(updated.hub.url, "http://192.168.1.10:28864")
            self.assertEqual(updated.hub.token_value, "legacy-secret-token")
            self.assertEqual(updated.hub.lead_minutes, 10)
            self.assertEqual(updated.hub.scheduled_times, ["07:30", "20:30"])
            self.assertTrue(updated.hub.skip_on_major_game_update)

            # 删除旧 schedule.json 后再次加载，确认迁移字段已真实落盘到 config.yaml
            schedule_path.unlink()
            reloaded = Config.load(config_path)
            self.assertEqual(reloaded.hub.token_value, "legacy-secret-token")
            self.assertEqual(reloaded.hub.lead_minutes, 10)
            self.assertEqual(reloaded.hub.scheduled_times, ["07:30", "20:30"])

            # 显式清空密钥时仍可正常覆盖
            cleared = store.update_hub({"token": ""})
            self.assertEqual(cleared.hub.token_value, "")

    def test_config_store_update_hub_preserves_masked_token_and_comments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "config.yaml"
            path.write_text(
                "system:\n"
                "  log_level: INFO # 保留注释\n"
                "  server_chan_key: sc-real-key\n",
                encoding="utf-8",
            )
            store = ConfigStore(path)
            rev1 = store.revision()
            updated = store.update_hub(
                {
                    "enabled": True,
                    "url": "http://192.168.1.10:28864/",
                    "token": "real-hub-token",
                    "lead_minutes": 7,
                    "schedule_mode": "nas",
                    "scheduled_times": ["21:00", "08:00"],
                    "scheduled_completion_action": "hibernate",
                    "skip_on_major_game_update": True,
                },
                expected_revision=rev1,
            )
            self.assertEqual(updated.hub.url, "http://192.168.1.10:28864")
            self.assertEqual(updated.hub.token_value, "real-hub-token")
            self.assertEqual(updated.hub.scheduled_times, ["08:00", "21:00"])
            self.assertTrue(updated.hub.skip_on_major_game_update)
            self.assertIn("保留注释", path.read_text(encoding="utf-8"))

            with self.assertRaises(ConfigConflictError):
                store.update_hub({"enabled": False}, expected_revision=rev1)

            # 提交掩码 ******** 时必须保留真实密钥，不覆盖为星号
            kept = store.update_hub(
                {"enabled": False, "token": "********"},
                expected_revision=store.revision(),
            )
            self.assertFalse(kept.hub.enabled)
            self.assertEqual(kept.hub.token_value, "real-hub-token")
            self.assertNotIn("********", path.read_text(encoding="utf-8"))

            # 系统 SendKey 提交掩码时同样不覆盖
            sys_kept = store.update_system({"server_chan_key": "********"})
            self.assertEqual(sys_kept.system.server_chan_key_value, "sc-real-key")

            # 显式清空密钥
            cleared = store.update_hub({"token": ""})
            self.assertEqual(cleared.hub.token_value, "")

    def test_example_config_yaml_loads_and_documents_hub_port_28864(self) -> None:
        example_path = Path(__file__).resolve().parents[1] / "examples" / "config.example.yaml"
        raw_text = example_path.read_text(encoding="utf-8")
        self.assertIn("hub:", raw_text)
        self.assertIn("28864", raw_text)
        loaded = Config.load(example_path)
        self.assertEqual(loaded.hub.schedule_mode, "nas")
        self.assertEqual(loaded.hub.lead_minutes, 5)

    def test_close_window_action_defaults_to_tray_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text("system:\n  log_level: INFO\n", encoding="utf-8")
            store = ConfigStore(path)
            self.assertEqual(store.load().system.close_window_action, "tray")
            updated = store.update_system({"close_window_action": "exit"})
            self.assertEqual(updated.system.close_window_action, "exit")
            self.assertEqual(Config.load(path).system.close_window_action, "exit")
            with self.assertRaises(Exception):
                store.update_system({"close_window_action": "invalid"})
