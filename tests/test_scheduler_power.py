import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from core.common import Config, IdleConfig, SystemConfig, TaskConfig
from core.idle import IdleMonitor
from core.notify import Notifier
from core.scheduler import Scheduler, SessionState


class FakeIdleBackend:
    def __init__(self, *, idle_seconds: float = 900.0, uptime_seconds: float = 3600.0, tick: int = 1000) -> None:
        self.supported = True
        self.idle_seconds = idle_seconds
        self.uptime_seconds = uptime_seconds
        self.tick = tick

    def get_uptime_seconds(self) -> float:
        return self.uptime_seconds

    def get_last_input_tick_ms(self) -> int:
        return self.tick

    def get_idle_seconds(self) -> float:
        return self.idle_seconds


class SchedulerPowerTests(unittest.TestCase):
    def _make_config(self, tmp: str, **sys_kwargs) -> Config:
        return Config(
            db_path=Path(tmp) / "state.json",
            log_dir=Path(tmp) / "logs",
            system=SystemConfig(**sys_kwargs),
            idle=IdleConfig(enabled=False),
            tasks={
                "maa": TaskConfig(
                    enabled=True,
                    interval_hours=12,
                    entry="",
                    done_on="webhook",
                )
            },
        )

    def test_manual_session_never_shuts_down_even_when_shutdown_on_complete_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._make_config(
                tmp,
                shutdown_on_complete=True,
                shutdown_delay_seconds=60,
                completion_action="shutdown",
            )
            commands: list[str] = []
            scheduler = Scheduler(
                config,
                auto_shutdown=False,
                trigger_source="manual",
                notifier=Notifier([]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            with patch("core.scheduler.platform.system", return_value="Windows"):
                scheduler.mark_done("maa")

            self.assertEqual(commands, [])
            self.assertEqual(scheduler.state, SessionState.COMPLETED)
            self.assertTrue(scheduler.stop_requested)

    def test_auto_shutdown_without_human_intervention_runs_shutdown_60(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._make_config(
                tmp,
                shutdown_on_complete=True,
                shutdown_delay_seconds=60,
                completion_action="shutdown",
            )
            commands: list[str] = []
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                notifier=Notifier([]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            with patch("core.scheduler.platform.system", return_value="Windows"):
                scheduler.mark_done("maa")

            self.assertEqual(commands, ["shutdown /s /t 60"])
            self.assertTrue(scheduler.shutdown_lock_satisfied)
            self.assertTrue(scheduler.stop_requested)

    def test_human_intervention_revokes_shutdown_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._make_config(
                tmp,
                shutdown_on_complete=True,
                shutdown_delay_seconds=60,
                completion_action="shutdown",
            )
            commands: list[str] = []
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                notifier=Notifier([]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            scheduler.mark_human_intervened("测试人工移动鼠标")
            with patch("core.scheduler.platform.system", return_value="Windows"):
                scheduler.mark_done("maa")

            self.assertFalse(scheduler.shutdown_lock_satisfied)
            self.assertEqual(commands, [])
            self.assertTrue(scheduler.stop_requested)

    def test_completion_action_sleep_requires_auto_shutdown_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._make_config(
                tmp,
                shutdown_on_complete=True,
                shutdown_delay_seconds=0,
                completion_action="sleep",
            )
            commands: list[str] = []
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                notifier=Notifier([]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            with patch("core.scheduler.platform.system", return_value="Windows"):
                scheduler.mark_done("maa")

            self.assertEqual(len(commands), 1)
            self.assertIn("SetSuspendState", commands[0])
            self.assertNotIn("shutdown /s", commands[0])
            self.assertTrue(scheduler.stop_requested)

    def test_completion_action_none_requests_stop_without_power_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._make_config(
                tmp,
                shutdown_on_complete=True,
                completion_action="none",
            )
            commands: list[str] = []
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                notifier=Notifier([]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            with patch("core.scheduler.platform.system", return_value="Windows"):
                scheduler.mark_done("maa")

            self.assertEqual(commands, [])
            self.assertTrue(scheduler.stop_requested)


class SchedulerPollLoopAndCountdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_poll_loop_triggers_completion_when_all_enabled_tasks_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Config(
                db_path=Path(tmp) / "state.json",
                log_dir=Path(tmp) / "logs",
                system=SystemConfig(shutdown_on_complete=True),
                idle=IdleConfig(enabled=False),
                tasks={
                    "maa": TaskConfig(
                        enabled=True,
                        interval_hours=12,
                        entry="",
                        done_on="webhook",
                    )
                },
            )
            config.db_path.write_text(
                json.dumps({"maa": datetime.now(tz=timezone.utc).isoformat()}),
                encoding="utf-8",
            )
            scheduler = Scheduler(config, auto_shutdown=True, notifier=Notifier([]))

            with patch.object(scheduler, "_trigger_shutdown") as trigger_shutdown:
                await scheduler.poll_loop()

            trigger_shutdown.assert_called_once()

    async def test_poll_loop_reports_no_pending_tasks_when_all_enabled_tasks_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Config(
                db_path=Path(tmp) / "state.json",
                log_dir=Path(tmp) / "logs",
                system=SystemConfig(shutdown_on_complete=True, completion_action="none"),
                idle=IdleConfig(enabled=False),
                tasks={
                    "maa": TaskConfig(
                        enabled=True,
                        interval_hours=12,
                        entry="",
                        done_on="webhook",
                    )
                },
            )
            config.db_path.write_text(
                json.dumps({"maa": datetime.now(tz=timezone.utc).isoformat()}),
                encoding="utf-8",
            )
            scheduler = Scheduler(config, auto_shutdown=False, notifier=Notifier([]))

            with patch("core.scheduler.report") as report_mock:
                await scheduler.poll_loop()

            report_mock.assert_called_once()
            self.assertIn("本次没有待执行任务", report_mock.call_args.args[0])

    async def test_shutdown_countdown_aborts_on_human_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backend = FakeIdleBackend(tick=1000)
            now_clock = [0.0]

            async def fake_sleep(dt: float) -> None:
                now_clock[0] += dt
                # 在倒计时第 2 秒模拟人工移动鼠标
                if now_clock[0] >= 2.0:
                    backend.tick = 2500

            monitor = IdleMonitor(
                backend=backend,
                sleep_fn=fake_sleep,
                monotonic_fn=lambda: now_clock[0],
            )
            commands: list[str] = []
            config = Config(
                db_path=Path(tmp) / "state.json",
                log_dir=Path(tmp) / "logs",
                system=SystemConfig(
                    shutdown_on_complete=True,
                    shutdown_delay_seconds=60,
                    completion_action="shutdown",
                ),
                idle=IdleConfig(enabled=True, monitor_interval_seconds=1.0),
                tasks={"maa": TaskConfig(enabled=True, entry="", done_on="webhook")},
            )
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                idle_monitor=monitor,
                notifier=Notifier([]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            with patch("core.scheduler.platform.system", return_value="Windows"):
                scheduler.mark_done("maa")
                aborted = await scheduler.await_shutdown_guard()

            self.assertTrue(aborted)
            self.assertEqual(commands, ["shutdown /s /t 60", "shutdown /a"])
            self.assertTrue(scheduler.human_intervened)


class ConfigExampleTests(unittest.TestCase):
    def test_maa_and_maaend_tasks_configured_in_example(self) -> None:
        config_path = Path(__file__).resolve().parent.parent / "config.example.yaml"
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))

        self.assertEqual(data["tasks"]["maa"]["entry"], "maa.run")
        self.assertEqual(data["tasks"]["maaend"]["params"]["process_name"], "MaaEnd.exe")
        self.assertEqual(data["idle"]["threshold_seconds"], 600)
        self.assertEqual(data["fuse"]["action"], "keep_awake")


if __name__ == "__main__":
    unittest.main()
