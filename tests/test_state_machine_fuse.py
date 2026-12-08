import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.common import (
    Config,
    FuseConfig,
    HookItemConfig,
    HooksConfig,
    IdleConfig,
    SyncConfig,
    SystemConfig,
    TaskConfig,
)
from core.idle import IdleMonitor
from core.notify import Notifier
from core.preflight import run_preflight_sync
from core.scheduler import Scheduler, SessionState


class RecordingChannel:
    name = "recording"

    def __init__(self) -> None:
        self.messages: list[tuple[str, str, str]] = []

    def send(
        self,
        title: str,
        content: str,
        *,
        level: str = "info",
        is_code_report: bool = False,
    ) -> bool:
        self.messages.append((title, content, level))
        return True


class ControllableIdleBackend:
    def __init__(self, *, idle_seconds: float, uptime_seconds: float, tick: int = 100) -> None:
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


class StateMachineAndFuseTests(unittest.IsolatedAsyncioTestCase):
    async def test_idle_wait_backs_off_until_threshold_reached(self) -> None:
        backend = ControllableIdleBackend(idle_seconds=120.0, uptime_seconds=7200.0)
        clock = [0.0]
        sleeps: list[float] = []

        async def fake_sleep(dt: float) -> None:
            sleeps.append(dt)
            clock[0] += dt
            backend.idle_seconds += dt

        monitor = IdleMonitor(backend=backend, sleep_fn=fake_sleep, monotonic_fn=lambda: clock[0])
        ok, reason = await monitor.wait_until_idle(
            threshold_seconds=600,
            poll_interval_seconds=30,
            max_wait_minutes=30,
        )

        self.assertTrue(ok)
        self.assertEqual(reason, "idle_reached")
        self.assertEqual(len(sleeps), 16)  # 480s / 30s = 16 polls

    async def test_wol_cold_boot_proceeds_after_observation_window_without_input(self) -> None:
        backend = ControllableIdleBackend(idle_seconds=25.0, uptime_seconds=25.0, tick=500)
        clock = [0.0]

        async def fake_sleep(dt: float) -> None:
            clock[0] += dt
            backend.idle_seconds += dt
            backend.uptime_seconds += dt

        interventions: list[str] = []
        monitor = IdleMonitor(backend=backend, sleep_fn=fake_sleep, monotonic_fn=lambda: clock[0])
        ok, reason = await monitor.wait_until_idle(
            threshold_seconds=600,
            poll_interval_seconds=30,
            max_wait_minutes=10,
            is_wol_boot=True,
            wol_boot_observe_seconds=60,
            on_human_input=interventions.append,
        )

        self.assertTrue(ok)
        self.assertEqual(reason, "wol_cold_boot_unattended")
        self.assertEqual(interventions, [])
        self.assertLess(clock[0], 70.0)

    async def test_wol_cold_boot_human_touch_revokes_lock_and_falls_back_to_backoff(self) -> None:
        backend = ControllableIdleBackend(idle_seconds=20.0, uptime_seconds=20.0, tick=500)
        clock = [0.0]

        async def fake_sleep(dt: float) -> None:
            clock[0] += dt
            if clock[0] == 5.0:
                backend.tick = 999  # 人工动了鼠标
                backend.idle_seconds = 0.0
            else:
                backend.idle_seconds += dt

        interventions: list[str] = []
        monitor = IdleMonitor(backend=backend, sleep_fn=fake_sleep, monotonic_fn=lambda: clock[0])
        ok, reason = await monitor.wait_until_idle(
            threshold_seconds=600,
            poll_interval_seconds=60,
            max_wait_minutes=20,
            is_wol_boot=True,
            wol_boot_observe_seconds=60,
            on_human_input=interventions.append,
        )

        self.assertTrue(ok)
        self.assertEqual(reason, "idle_reached")
        self.assertEqual(len(interventions), 1)
        self.assertGreaterEqual(clock[0], 605.0)

    async def test_idle_wait_timeout_trips_fuse_and_cancels_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backend = ControllableIdleBackend(idle_seconds=10.0, uptime_seconds=3600.0)
            clock = [0.0]

            async def fake_sleep(dt: float) -> None:
                clock[0] += dt
                # 模拟用户持续活动，idle 始终小于阈值
                backend.idle_seconds = 5.0

            channel = RecordingChannel()
            commands: list[str] = []
            config = Config(
                db_path=Path(tmp) / "state.json",
                log_dir=Path(tmp) / "logs",
                idle=IdleConfig(enabled=True, threshold_seconds=600, poll_interval_seconds=30, max_wait_minutes=2),
                fuse=FuseConfig(action="keep_awake"),
                tasks={"maa": TaskConfig(enabled=True, entry="", done_on="webhook")},
            )
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                idle_monitor=IdleMonitor(backend=backend, sleep_fn=fake_sleep, monotonic_fn=lambda: clock[0]),
                notifier=Notifier([channel]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            ok = await scheduler.run_preflight()

            self.assertFalse(ok)
            self.assertTrue(scheduler.fuse_tripped)
            self.assertEqual(scheduler.state, SessionState.FUSE_TRIPPED)
            self.assertEqual(commands, [])
            self.assertEqual(len(channel.messages), 1)
            self.assertIn("熔断告警", channel.messages[0][0])

    async def test_pre_hook_manual_update_trips_fuse_keep_awake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            channel = RecordingChannel()
            commands: list[str] = []
            config = Config(
                root=Path(tmp),
                db_path=Path(tmp) / "state.json",
                log_dir=Path(tmp) / "logs",
                idle=IdleConfig(enabled=False),
                fuse=FuseConfig(action="keep_awake"),
                hooks=HooksConfig(
                    pre_run=[
                        HookItemConfig(
                            name="check_game_update",
                            type="command",
                            target=f'{sys.executable} -c "import sys; print(\'[MANUAL_UPDATE] 游戏大版本更新\'); sys.exit(10)"',
                        )
                    ]
                ),
                tasks={"maa": TaskConfig(enabled=True, entry="", done_on="webhook")},
            )
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                notifier=Notifier([channel]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            ok = await scheduler.run_preflight()

            self.assertFalse(ok)
            self.assertTrue(scheduler.fuse_tripped)
            self.assertTrue(scheduler.manual_update_required)
            self.assertEqual(commands, [])
            self.assertIn("需手动处理更新", channel.messages[0][0])

    async def test_task_failure_with_delay_shutdown_fuse_schedules_30min_delay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            channel = RecordingChannel()
            commands: list[str] = []
            config = Config(
                db_path=Path(tmp) / "state.json",
                log_dir=Path(tmp) / "logs",
                idle=IdleConfig(enabled=False),
                fuse=FuseConfig(action="delay_shutdown", delay_shutdown_seconds=1800),
                tasks={"maa": TaskConfig(enabled=True, entry="", done_on="webhook")},
            )
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                notifier=Notifier([channel]),
                power_executor=lambda cmd: commands.append(cmd) or 0,
            )

            with patch("core.scheduler.platform.system", return_value="Windows"):
                scheduler.mark_done("maa", success=False, reason="MAA 启动器报错")

            self.assertTrue(scheduler.fuse_tripped)
            self.assertEqual(commands, ["shutdown /s /t 1800"])
            self.assertEqual(len(channel.messages), 1)
            self.assertIn("延迟 30 分钟", channel.messages[0][1])

    async def test_callback_keyword_inspection_detects_update_and_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Config(
                db_path=Path(tmp) / "state.json",
                log_dir=Path(tmp) / "logs",
                idle=IdleConfig(enabled=False),
                tasks={"maa": TaskConfig(enabled=True, entry="", done_on="webhook")},
            )
            scheduler = Scheduler(config, notifier=Notifier([]))

            verdict1, kw1 = scheduler.inspect_callback_text("客户端版本过低，请手动更新")
            verdict2, kw2 = scheduler.inspect_callback_text("ADB 连接失败，请检查模拟器")
            verdict3, kw3 = scheduler.inspect_callback_text("任务已全部完成！")

            self.assertEqual(verdict1, "manual_update")
            self.assertTrue(kw1)
            self.assertEqual(verdict2, "failed")
            self.assertTrue(kw2)
            self.assertEqual((verdict3, kw3), ("ok", ""))

    async def test_external_config_sync_copies_valid_yaml_and_rejects_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ext_cfg = root / "onedrive_config.yaml"
            local_cfg = root / "config.yaml"
            ext_cfg.write_text("system:\n  log_level: DEBUG\n", encoding="utf-8")

            res = run_preflight_sync(
                SyncConfig(enabled=True, git_pull=False, external_config_source=str(ext_cfg)),
                root,
                local_cfg,
            )
            self.assertTrue(res.ok)
            self.assertTrue(res.config_changed)
            self.assertIn("DEBUG", local_cfg.read_text(encoding="utf-8"))

            # 写入非法根节点（列表而非字典），应拒绝覆盖
            ext_cfg.write_text("- not-a-mapping\n", encoding="utf-8")
            bad_res = run_preflight_sync(
                SyncConfig(enabled=True, git_pull=False, external_config_source=str(ext_cfg)),
                root,
                local_cfg,
            )
            self.assertFalse(bad_res.ok)
            self.assertIn("DEBUG", local_cfg.read_text(encoding="utf-8"))

    async def test_human_input_watchdog_marks_intervention_unless_paused(self) -> None:
        backend = ControllableIdleBackend(idle_seconds=900.0, uptime_seconds=3600.0, tick=100)
        stop_event = asyncio.Event()
        events: list[str] = []
        paused = [True]
        step = [0]

        async def fake_sleep(_dt: float) -> None:
            step[0] += 1
            if step[0] == 1:
                # 暂停期间发生 tick 变化，不应误判
                backend.tick = 200
            elif step[0] == 2:
                paused[0] = False
                backend.tick = 300

        monitor = IdleMonitor(backend=backend, sleep_fn=fake_sleep)
        await monitor.watch_human_intervention(
            stop_event,
            on_intervention=events.append,
            interval_seconds=0.1,
            is_paused=lambda: paused[0],
        )

        self.assertEqual(len(events), 1)


class WebhookListenerAndConfigLoadTests(unittest.IsolatedAsyncioTestCase):
    async def _asgi_request(
        self,
        app,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict]:
        import json as _json

        raw_body = _json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        req_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
        if json_body is not None:
            req_headers.append((b"content-type", b"application/json"))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": req_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }
        body_sent = False

        async def receive():
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        status_code = 0
        chunks: list[bytes] = []

        async def send(event):
            nonlocal status_code
            if event["type"] == "http.response.start":
                status_code = event["status"]
            elif event["type"] == "http.response.body":
                chunks.append(event.get("body", b""))

        await app(scope, receive, send)
        payload = _json.loads(b"".join(chunks).decode("utf-8")) if chunks else {}
        return status_code, payload

    async def test_maa_webhook_update_keyword_trips_fuse(self) -> None:
        from webhook import create_app

        with tempfile.TemporaryDirectory() as tmp:
            channel = RecordingChannel()
            config = Config(
                db_path=Path(tmp) / "state.json",
                log_dir=Path(tmp) / "logs",
                system=SystemConfig(webhook_api_token="wh-token"),
                idle=IdleConfig(enabled=False),
                tasks={
                    "maa": TaskConfig(enabled=True, entry="", done_on="webhook"),
                    "maaend": TaskConfig(enabled=True, entry="", done_on="webhook"),
                },
            )
            scheduler = Scheduler(
                config,
                auto_shutdown=True,
                trigger_source="hub_wol",
                notifier=Notifier([channel]),
            )
            app = create_app(scheduler)

            # /health 正常返回状态机快照
            code, health = await self._asgi_request(app, "GET", "/health")
            self.assertEqual(code, 200)
            self.assertEqual(health["state"], "INIT")

            # /done 无 Bearer Token 被拒 401
            code_unauth, _ = await self._asgi_request(app, "POST", "/done", json_body={"task": "maa"})
            self.assertEqual(code_unauth, 401)

            # /maa 回调正文命中更新关键字 → 立即熔断并推送告警
            code_maa, _ = await self._asgi_request(
                app,
                "POST",
                "/maa",
                json_body={"title": "MAA", "content": "游戏客户端版本过低，需要更新后重试"},
            )
            self.assertEqual(code_maa, 200)
            self.assertTrue(scheduler.fuse_tripped)
            self.assertTrue(scheduler.manual_update_required)
            self.assertEqual(len(channel.messages), 1)

    async def test_example_configs_load_cleanly(self) -> None:
        from hub.config import HubConfig

        repo_root = Path(__file__).resolve().parent.parent
        pc_cfg = Config.load(cfg_path=repo_root / "config.example.yaml")
        self.assertEqual(pc_cfg.agent.port, 8001)
        self.assertEqual(pc_cfg.idle.threshold_seconds, 600)

        hub_cfg = HubConfig.load(cfg_path=repo_root / "hub" / "config.example.yaml")
        self.assertEqual(hub_cfg.online_policy.mode, "ask")
        self.assertEqual(hub_cfg.server.port, 8090)
        self.assertEqual(len(hub_cfg.jobs), 2)


if __name__ == "__main__":
    unittest.main()
