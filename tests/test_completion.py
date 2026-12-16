"""验证完成动作开关、顺序与取消竞态，所有外部动作均模拟执行。"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from autogame.config import AppPaths, Config, SystemConfig, TaskConfig
from autogame.desktop.app import DesktopBackend
from autogame.runtime.execution_lock import ExecutionLock
from autogame.runtime.power import PowerController


class CompletionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Config(
            paths=AppPaths(root=Path(self.directory.name)),
            system=SystemConfig(automation_start_delay_seconds=0, mute_during_automation=False,
                                completion_action="sleep", server_chan_key="test-key"),
            tasks={"demo": TaskConfig(enabled=True)},
        )
        self.backend = DesktopBackend(self.config)
        self.backend._loop = asyncio.get_running_loop()
        self.backend._batch_cancel_event = asyncio.Event()
        manager = self.backend.manager
        manager.run_task = AsyncMock(return_value=True)
        manager.wait_for_tasks = AsyncMock(return_value=True)
        manager.stop_active_tasks = AsyncMock(return_value=1)
        self.events = []
        for target, replacement in (
            ("autogame.desktop.app.stop_completion_processes", lambda: self.record("stop")),
            ("autogame.desktop.app.push_wechat", lambda _key: self.record("notify")),
            ("autogame.desktop.app.report_sections", lambda _sections: None),
        ):
            mock = patch(target, side_effect=replacement)
            mock.start()
            self.addCleanup(mock.stop)
        self.backend._power.execute = AsyncMock(side_effect=lambda *_args, **_kw: self.record("power"))

    def record(self, action):
        self.events.append(action)
        return 1, ()

    async def test_optional_steps_and_order(self):
        for stop in (False, True):
            for notify in (False, True):
                for power in ("none", "sleep"):
                    with self.subTest(stop=stop, notify=notify, power=power):
                        self.events.clear()
                        self.config.system.stop_processes_after_completion = stop
                        self.config.system.server_chan_enabled = notify
                        await self.backend._run_batch(power, None, False)
                        expected = (["stop"] if stop else []) + (["notify"] if notify else []) + (["power"] if power == "sleep" else [])
                        self.assertEqual(self.events, expected)
        print("完成动作：8 种开关组合通过，执行顺序为 stop → notify → power")

    async def test_no_due_tasks_and_single_task_skip_completion(self):
        with patch.object(self.backend.manager, "should_run", return_value=False):
            await self.backend._run_batch(None, None, False)
        await self.backend._run_batch("none", ["demo"], True)
        self.assertEqual(self.events, [])

    async def test_stop_during_start_waits_for_handle_then_cleans(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def starting(*_args, **_kw):
            entered.set()
            await release.wait()
            return True

        self.backend.manager.run_task.side_effect = starting
        batch = asyncio.create_task(self.backend._run_batch(None, None, False))
        self.backend._batch_task = batch
        self.backend._batch_lease = self.backend._instance_lock.acquire("automation-instance")
        await entered.wait()
        stopping = asyncio.create_task(self.backend.stop_batch(close_processes=True))
        await asyncio.sleep(0)
        self.assertFalse(stopping.done())
        self.assertIsNone(ExecutionLock(self.config.paths.lock_dir).acquire("automation-instance"))
        release.set()
        await asyncio.wait_for(stopping, 2)
        self.assertEqual(self.events, ["stop"])
        self.assertEqual(self.backend.manager.stop_active_tasks.await_count, 2)
        self.assertTrue(batch.done())
        print("启动中点击立即：等待启动返回、关闭目标，后续通知与电源均未执行")

    async def test_stop_all_cancels_waiting_batch(self):
        entered = asyncio.Event()
        async def waiting(*_args):
            entered.set()
            await self.backend._batch_cancel_event.wait()
            return True
        self.backend.manager.wait_for_tasks.side_effect = waiting
        self.backend._batch_task = asyncio.create_task(self.backend._run_batch(None, None, False))
        await entered.wait()
        await asyncio.wait_for(self.backend.stop_batch(), 2)
        self.assertEqual(self.events, [])

    async def test_cancel_power_countdown(self):
        cancel = asyncio.Event()
        controller = PowerController()
        with patch("autogame.runtime.power._enter_sleep_state") as sleep, patch(
            "autogame.runtime.power.platform.system", return_value="Windows"
        ):
            task = asyncio.create_task(controller.execute("sleep", 60, cancel))
            await asyncio.sleep(0)
            cancel.set()
            await asyncio.wait_for(task, 1)
            await controller.execute("sleep", 0, cancel)
            sleep.assert_not_called()
        print("电源倒计时取消：立即退出等待，零延时也遵守取消标记")

    async def test_cancel_power_action_aborts_countdown_and_os_shutdown(self):
        entered = asyncio.Event()

        async def fake_execute(action, delay_seconds, cancel_event=None):
            entered.set()
            assert cancel_event is not None
            await cancel_event.wait()
            return False

        self.backend._power.execute = AsyncMock(side_effect=fake_execute)
        with (
            patch.object(self.backend._power, "abort_system_shutdown", return_value=True) as abort_os,
            patch("autogame.desktop.app.notify_wol_event_safely") as notify_wol,
        ):
            batch = asyncio.create_task(self.backend._run_batch("shutdown", None, False))
            await asyncio.wait_for(entered.wait(), 2)
            self.assertTrue(self.backend.power_pending)
            self.assertEqual(self.backend.power_pending_action, "shutdown")
            cancelled_batch, cancelled_os = await self.backend.cancel_power_action()
            await asyncio.wait_for(batch, 2)

        self.assertTrue(cancelled_batch)
        self.assertTrue(cancelled_os)
        self.assertFalse(self.backend.power_pending)
        abort_os.assert_called_once_with()
        events = [call.args[0] for call in notify_wol.call_args_list]
        self.assertIn("power_canceled", events)
        print("电源动作立即取消：已中断倒计时、调用 shutdown /a 并上报 power_canceled")


if __name__ == "__main__":
    unittest.main()
