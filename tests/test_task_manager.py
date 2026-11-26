"""测试共享任务管理器和自动化策略。"""

from __future__ import annotations

import tempfile
import unittest
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

from autogame.automation.runner import (
    AutomationRunner,
)
from autogame.config import AppPaths, Config, SystemConfig, TaskConfig
from autogame.registry import TaskDefinition
from autogame.task_manager import TaskManager
from autogame.tasks.core.base import AdapterResult, StartResult, TaskContext


class ImmediateTask:
    """测试用立即完成任务。"""

    description = "立即完成"
    requires_script = False

    async def start(self, context: TaskContext) -> StartResult:
        return StartResult(None, AdapterResult("completed"))

    async def poll(self, context: TaskContext, handle: object) -> AdapterResult:
        return AdapterResult("completed")

    async def stop(self, context: TaskContext, handle: object) -> None:
        return None


class PolledTask:
    """测试用轮询后完成任务。"""

    description = "轮询完成"
    requires_script = False

    async def start(self, context: TaskContext) -> StartResult:
        return StartResult(object(), AdapterResult("running", waiting_for_completion=True))

    async def poll(self, context: TaskContext, handle: object) -> AdapterResult:
        return AdapterResult("completed")

    async def stop(self, context: TaskContext, handle: object) -> None:
        return None


class FailedTask(ImmediateTask):
    """测试用立即失败任务。"""

    async def start(self, context: TaskContext) -> StartResult:
        return StartResult(None, AdapterResult("failed", "测试失败"))


class ReportingTask(ImmediateTask):
    """测试用带业务摘要的成功任务。"""

    async def start(self, context: TaskContext) -> StartResult:
        return StartResult(
            None,
            AdapterResult("completed", report_lines=("完成任务: 测试任务",)),
        )


class TaskManagerTests(unittest.IsolatedAsyncioTestCase):
    """验证统一任务状态流转。"""

    def setUp(self) -> None:
        process_stop = patch(
            "autogame.automation.runner.stop_completion_processes",
            return_value=(0, ()),
        )
        process_stop.start()
        self.addCleanup(process_stop.stop)
        mute = patch("autogame.automation.runner.RuntimeMuteController")
        mute.start()
        self.addCleanup(mute.stop)

    def make_config(self, root: Path, enabled: bool = True) -> Config:
        return Config(
            paths=AppPaths(root=root),
            system=SystemConfig(
                automation_start_delay_seconds=0,
                completion_action="none",
            ),
            tasks={"demo": TaskConfig(enabled=enabled)},
        )

    async def test_immediate_task_completes_and_saves_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config(Path(directory))
            manager = TaskManager(config)
            definition = TaskDefinition(
                "demo",
                lambda _config: ImmediateTask(),
                "立即完成",
                False,
            )
            with patch(
                "autogame.task_manager.get_task_definition",
                return_value=definition,
            ):
                self.assertTrue(await manager.run_task("demo", force=True))
            self.assertEqual(manager.get_task_state("demo"), "completed")
            self.assertTrue(config.db_path.exists())

    async def test_polled_task_stays_running_until_monitor_check(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(self.make_config(Path(directory)))
            definition = TaskDefinition(
                "demo",
                lambda _config: PolledTask(),
                "轮询完成",
                False,
            )
            with patch(
                "autogame.task_manager.get_task_definition",
                return_value=definition,
            ):
                self.assertTrue(await manager.run_task("demo", force=True))
                self.assertEqual(manager.get_task_state("demo"), "running")
                await manager.poll_active_tasks()
            self.assertEqual(manager.get_task_state("demo"), "completed")

    async def test_automation_with_no_due_tasks_exits_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config(Path(directory), enabled=False)
            runner = AutomationRunner(config)
            self.assertTrue(await runner.run())

    async def test_automation_waits_before_starting_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config(Path(directory))
            config.system.automation_start_delay_seconds = 5
            runner = AutomationRunner(config)
            definition = TaskDefinition(
                "demo",
                lambda _config: ImmediateTask(),
                "立即完成",
                False,
            )

            with (
                patch(
                    "autogame.automation.runner.asyncio.sleep",
                    new=AsyncMock(),
                ) as wait,
                patch(
                    "autogame.task_manager.get_task_definition",
                    return_value=definition,
                ),
            ):
                self.assertTrue(await runner.run())

            wait.assert_awaited_once_with(config.system.automation_start_delay_seconds)

    async def test_cancelling_start_delay_releases_instance_lock(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config(Path(directory))
            runner = AutomationRunner(config)
            delay_started = asyncio.Event()

            async def wait_for_cancel(_seconds: int) -> None:
                delay_started.set()
                await asyncio.Future()

            with (
                patch(
                    "autogame.automation.runner.asyncio.sleep",
                    side_effect=wait_for_cancel,
                ),
            ):
                run_task = asyncio.create_task(runner.run())
                await asyncio.wait_for(delay_started.wait(), timeout=1)
                run_task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await run_task

            lease = runner._instance_lock.acquire("automation-instance")
            self.assertIsNotNone(lease)
            if lease is not None:
                lease.release()

    async def test_automation_starts_due_tasks_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            started: set[str] = set()
            all_started = asyncio.Event()

            class ConcurrentTask(ImmediateTask):
                async def start(self, context: TaskContext) -> StartResult:
                    started.add(context.task_name)
                    if len(started) == 2:
                        all_started.set()
                    await asyncio.wait_for(all_started.wait(), timeout=0.2)
                    return StartResult(None, AdapterResult("completed"))

            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(completion_action="none"),
                tasks={
                    "first": TaskConfig(enabled=True),
                    "second": TaskConfig(enabled=True),
                },
            )
            runner = AutomationRunner(config)

            def definition(name: str) -> TaskDefinition:
                return TaskDefinition(name, lambda _config: ConcurrentTask(), name, False)

            with patch(
                "autogame.task_manager.get_task_definition",
                side_effect=definition,
            ):
                self.assertTrue(await runner.run())
            self.assertEqual(started, {"first", "second"})

    async def test_forced_automation_still_skips_full_quota_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config(Path(directory))
            runner = AutomationRunner(config, force=True)
            definition = TaskDefinition(
                "demo",
                lambda _config: ImmediateTask(),
                "立即完成",
                False,
            )

            with (
                patch.object(runner.manager, "should_run", return_value=False),
                patch(
                    "autogame.task_manager.get_task_definition",
                    return_value=definition,
                ) as get_definition,
            ):
                self.assertTrue(await runner.run())
            get_definition.assert_not_called()
            self.assertEqual(runner.manager.get_task_state("demo"), "pending")
            print("全部运行：即使指定 force，次数已满的任务仍跳过")

    async def test_failed_task_still_executes_completion_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(completion_action="hibernate"),
                tasks={
                    "success": TaskConfig(enabled=True),
                    "failure": TaskConfig(enabled=True),
                },
            )
            runner = AutomationRunner(config)
            runner._power.execute = AsyncMock()  # type: ignore[method-assign]

            def definition(name: str) -> TaskDefinition:
                task_type = FailedTask if name == "failure" else ImmediateTask
                return TaskDefinition(name, lambda _config: task_type(), name, False)

            with patch(
                "autogame.task_manager.get_task_definition",
                side_effect=definition,
            ):
                self.assertFalse(await runner.run())
            runner._power.execute.assert_awaited_once_with("hibernate", 60)  # type: ignore[attr-defined]

    async def test_timed_out_task_still_executes_completion_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(completion_action="hibernate"),
                tasks={"long_running": TaskConfig(enabled=True)},
            )
            runner = AutomationRunner(config)
            runner._power.execute = AsyncMock()  # type: ignore[method-assign]

            class NeverEndingTask(PolledTask):
                async def poll(
                    self,
                    context: TaskContext,
                    handle: object,
                ) -> AdapterResult:
                    return AdapterResult("running", waiting_for_completion=True)

            runner.manager.wait_for_tasks = AsyncMock(return_value=False)  # type: ignore[method-assign]
            definition = TaskDefinition(
                "long_running",
                lambda _config: NeverEndingTask(),
                "持续运行",
                False,
            )

            with patch(
                "autogame.task_manager.get_task_definition",
                return_value=definition,
            ):
                self.assertFalse(await runner.run())

            runner._power.execute.assert_awaited_once_with("hibernate", 60)  # type: ignore[attr-defined]

    async def test_runtime_mute_is_restored_after_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    completion_action="none",
                    mute_during_automation=True,
                ),
                tasks={"long_running": TaskConfig(enabled=True)},
            )
            runner = AutomationRunner(config)
            runner.manager.wait_for_tasks = AsyncMock(return_value=False)  # type: ignore[method-assign]
            definition = TaskDefinition(
                "long_running",
                lambda _config: PolledTask(),
                "持续运行",
                False,
            )

            with (
                patch(
                    "autogame.task_manager.get_task_definition",
                    return_value=definition,
                ),
                patch(
                    "autogame.automation.runner.RuntimeMuteController"
                ) as mute_type,
            ):
                self.assertFalse(await runner.run())

            mute_type.return_value.mute.assert_called_once_with()
            mute_type.return_value.restore.assert_called_once_with()

    async def test_disabled_server_chan_skips_notification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    completion_action="none",
                    server_chan_enabled=False,
                    server_chan_key="secret-value",
                ),
                tasks={"demo": TaskConfig(enabled=True)},
            )
            runner = AutomationRunner(config)
            definition = TaskDefinition(
                "demo",
                lambda _config: ImmediateTask(),
                "立即完成",
                False,
            )

            with (
                patch("autogame.task_manager.get_task_definition", return_value=definition),
                patch("autogame.automation.runner.push_wechat") as push_wechat,
                patch("autogame.automation.runner.report_sections"),
            ):
                self.assertTrue(await runner.run())

            push_wechat.assert_not_called()

    async def test_server_chan_skips_when_only_some_enabled_tasks_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    completion_action="none",
                    server_chan_enabled=True,
                    server_chan_key="secret-value",
                ),
                tasks={
                    "demo": TaskConfig(enabled=True),
                    "cooldown": TaskConfig(enabled=True),
                },
            )
            runner = AutomationRunner(config)
            definition = TaskDefinition(
                "demo",
                lambda _config: ImmediateTask(),
                "立即完成",
                False,
            )

            with (
                patch.object(runner.manager, "should_run", side_effect=lambda name: name == "demo"),
                patch("autogame.task_manager.get_task_definition", return_value=definition),
                patch("autogame.automation.runner.push_wechat") as push_wechat,
                patch("autogame.automation.runner.report_sections"),
            ):
                self.assertTrue(await runner.run())

            push_wechat.assert_not_called()

    async def test_server_chan_sends_when_all_enabled_tasks_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    completion_action="none",
                    server_chan_enabled=True,
                    server_chan_key="secret-value",
                ),
                tasks={"demo": TaskConfig(enabled=True)},
            )
            runner = AutomationRunner(config)
            definition = TaskDefinition(
                "demo",
                lambda _config: ImmediateTask(),
                "立即完成",
                False,
            )

            with (
                patch("autogame.task_manager.get_task_definition", return_value=definition),
                patch("autogame.automation.runner.push_wechat") as push_wechat,
                patch("autogame.automation.runner.report_sections"),
            ):
                self.assertTrue(await runner.run())

            push_wechat.assert_called_once_with("secret-value")

    async def test_server_chan_flag_overrides_config_and_partial_run_guard(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    completion_action="none",
                    server_chan_enabled=False,
                    server_chan_key="secret-value",
                ),
                tasks={
                    "demo": TaskConfig(enabled=True),
                    "cooldown": TaskConfig(enabled=True),
                },
            )
            runner = AutomationRunner(config, server_chan=True)
            definition = TaskDefinition(
                "demo",
                lambda _config: ImmediateTask(),
                "立即完成",
                False,
            )

            with (
                patch.object(
                    runner.manager,
                    "should_run",
                    side_effect=lambda name: name == "demo",
                ),
                patch(
                    "autogame.task_manager.get_task_definition",
                    return_value=definition,
                ),
                patch("autogame.automation.runner.push_wechat") as push_wechat,
                patch("autogame.automation.runner.report_sections"),
            ):
                self.assertTrue(await runner.run())

            push_wechat.assert_called_once_with("secret-value")

    async def test_successful_tasks_execute_action_and_report_details(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    completion_action="hibernate",
                    completion_action_delay_seconds=15,
                ),
                tasks={"reporting": TaskConfig(enabled=True)},
            )
            runner = AutomationRunner(config)
            runner._power.execute = AsyncMock()  # type: ignore[method-assign]
            definition = TaskDefinition(
                "reporting",
                lambda _config: ReportingTask(),
                "报告任务",
                False,
            )

            with (
                patch(
                    "autogame.task_manager.get_task_definition",
                    return_value=definition,
                ),
                patch("autogame.automation.runner.report_sections") as write_report,
            ):
                self.assertTrue(await runner.run())

            runner._power.execute.assert_awaited_once_with("hibernate", 15)  # type: ignore[attr-defined]
            report_sections = write_report.call_args.args[0]
            self.assertTrue(
                any("完成任务: 测试任务" in section for section in report_sections)
            )

    async def test_completion_actions_run_in_configured_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    stop_processes_after_completion=True,
                    completion_action="sleep",
                    server_chan_enabled=True,
                    server_chan_key="secret-value",
                ),
                tasks={"demo": TaskConfig(enabled=True)},
            )
            runner = AutomationRunner(config)
            events: list[str] = []

            async def enter_power(*_args: object, **_kwargs: object) -> None:
                events.append("power")

            runner._power.execute = AsyncMock(side_effect=enter_power)  # type: ignore[method-assign]
            definition = TaskDefinition(
                "demo",
                lambda _config: ImmediateTask(),
                "立即完成",
                False,
            )

            with (
                patch("autogame.task_manager.get_task_definition", return_value=definition),
                patch(
                    "autogame.automation.runner.stop_completion_processes",
                    side_effect=lambda: events.append("stop"),
                ),
                patch(
                    "autogame.automation.runner.push_wechat",
                    side_effect=lambda _key: events.append("notify"),
                ),
                patch("autogame.automation.runner.report_sections"),
            ):
                self.assertTrue(await runner.run())

            self.assertEqual(events, ["stop", "notify", "power"])
