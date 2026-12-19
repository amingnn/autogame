"""使用三个任务的真实日志样本展示整轮自动化通知。"""

from __future__ import annotations

import asyncio
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

# 直接运行测试文件时，允许导入项目代码和相邻测试样本。
PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for search_path in (PROJECT_ROOT, TEST_ROOT):
    if str(search_path) not in sys.path:
        sys.path.insert(0, str(search_path))

# 摘自 2026-08-14 最近一次森空岛重复签到日志。
SKYLAND_SIGN_REPEATED = (
    (
        "2026-08-14 15:56:27.500",
        "[明日方舟]角色阿铭#5977(官服)签到失败了！原因：请勿重复签到！",
    ),
    (
        "2026-08-14 15:56:27.677",
        "[明日方舟：终末地]角色Aming(官服)签到失败了！原因:请勿重复签到！",
    ),
)

# 摘自 2026-08-17 最近一轮 MAA gui.log 的业务输出。
MAA_RECENT_LOG = """[2026-08-17 19:44:25.429][INF][TaskQueueViewModel]     <2> 更新数据: 更新数据 任务跳过
[2026-08-17 19:44:27.436][INF][TaskQueueViewModel]     <2> 完成任务: 开始唤醒
[2026-08-17 19:44:29.443][INF][TaskQueueViewModel]     <2> 完成任务: 自动公招
[2026-08-17 19:52:26.352][INF][TaskQueueViewModel]     <2> 完成任务: 基建换班
[2026-08-17 19:52:44.371][INF][TaskQueueViewModel]     <2> 完成任务: 信用收支
[2026-08-17 19:53:36.427][INF][TaskQueueViewModel]     <2> 完成任务: 剿灭
[2026-08-17 20:02:05.017][INF][TaskQueueViewModel]     <2> 任务已全部完成！"""

# 摘自 2026-08-17 19:44—19:45 项目实际记录的 MaaEnd 事件；追加前段提交记录和后续
# Succeeded 事件用于回归验证：前一个子任务失败后仍必须继续监听成功任务。
MAAEND_RECENT_LOG = """[2026-08-17 19:44:35.500][INF][Task] 实例 自动化: 前段任务已提交, task_ids: [200000021,200000022]
[2026-08-17 19:44:35.513][INF][Px31536][Tx2471][Utils/EventDispatcher.hpp][L65][MaaNS::EventDispatcher::notify] !!!OnEventNotify!!! [handle=true] [msg=Tasker.Task.Starting] [details={"entry":"VisitFriendsMain","hash":"dc281c00a9d17e86","task_id":200000021,"uuid":"00000000007E0F1A"}]
[2026-08-17 19:45:39.847][INF][Px31536][Tx2471][Utils/EventDispatcher.hpp][L65][MaaNS::EventDispatcher::notify] !!!OnEventNotify!!! [handle=true] [msg=Tasker.Task.Failed] [details={"entry":"VisitFriendsMain","hash":"dc281c00a9d17e86","task_id":200000021,"uuid":"00000000007E0F1A"}]
[2026-08-17 19:45:39.853][INF][Px31536][Tx2471][Utils/EventDispatcher.hpp][L65][MaaNS::EventDispatcher::notify] !!!OnEventNotify!!! [handle=true] [msg=Tasker.Task.Starting] [details={"entry":"DijiangRewards","hash":"dc281c00a9d17e86","task_id":200000022,"uuid":"00000000007E0F1A"}]
[2026-08-17 19:46:12.104][INF][Px31536][Tx2471][Utils/EventDispatcher.hpp][L65][MaaNS::EventDispatcher::notify] !!!OnEventNotify!!! [handle=true] [msg=Tasker.Task.Succeeded] [details={"entry":"DijiangRewards","hash":"dc281c00a9d17e86","task_id":200000022,"uuid":"00000000007E0F1A"}]"""

from autogame.automation.runner import AutomationRunner
from autogame.config import AppPaths, Config, SystemConfig, TaskConfig
from autogame.notify import build_push_payload
from autogame.tasks.maa import MaaAdapter
from autogame.tasks.maaend import MaaEndAdapter
from autogame.runtime.process import ProcessHandle
from autogame.tasks.core.base import TaskContext
from autogame.tasks.core.process_script import (
    LogObservation,
    ProcessRun,
    ProcessScriptAdapter,
    TaskLogLine,
)


TIMESTAMP_PATTERN = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\]"
)


class FullNotificationOutputTests(unittest.TestCase):
    """验证三个任务组合后的日志文件内容和通知正文。"""

    def test_three_task_notification_preview(self) -> None:
        maa_records = self._records("gui.log", MAA_RECENT_LOG)
        maa_observation = MaaAdapter().observe_logs(maa_records)
        maa_lines = self._report_lines(MaaAdapter(), maa_observation)

        maaend_records = self._records("maafw.log", MAAEND_RECENT_LOG)
        maaend_adapter = self._maaend_adapter_with_localized_tasks()
        maaend_observation = maaend_adapter.observe_logs(maaend_records)
        maaend_lines = self._report_lines(maaend_adapter, maaend_observation)

        project_log_lines = [
            *[
                f"{timestamp} | INFO     | skyland_sign | {message}"
                for timestamp, message in SKYLAND_SIGN_REPEATED
            ],
            *self._format_maa_loguru_lines(maa_records, maa_observation.messages),
            *self._format_sequential_loguru_lines(
                "maaend",
                maaend_records,
                [item.message for item in maaend_observation.messages if item.reportable],
            ),
        ]

        notification_sections = self._build_notification_sections(
            SKYLAND_SIGN_REPEATED,
            maa_lines,
            maaend_lines,
            maaend_observation.failure_message,
        )
        notification_payload = build_push_payload(notification_sections)

        if __name__ == "__main__":
            self._print_preview(project_log_lines, notification_payload)

        self.assertTrue(maa_observation.completion_seen)
        self.assertIsNone(maa_observation.failure_message)
        self.assertTrue(maaend_observation.completion_seen)
        self.assertIsNone(maaend_observation.failure_message)
        self.assertIn("[19:45] [ERR] 任务出错: 🤝拜访好友", maaend_lines)
        self.assertFalse(any("任务开始: 🤝拜访好友" in line for line in maaend_lines))
        self.assertIn("[19:46] 任务完成: 🎁基建任务", maaend_lines)
        self.assertFalse(any("任务开始: 🎁基建任务" in line for line in maaend_lines))
        for line in [*maa_lines, *maaend_lines]:
            self.assertRegex(line, r"^\[\d{2}:\d{2}\] ")
        self.assertEqual(notification_payload["title"], "自动化任务报告")
        self.assertEqual(len(notification_sections), 4)
        self.assertEqual(notification_payload["desp"].count("```"), 8)
        self.assertTrue(notification_payload["desp"].startswith("```\n"))
        self.assertTrue(notification_payload["desp"].endswith("\n```"))
        self.assertIn("任务总结\n任务列表：", notification_payload["desp"])
        self.assertIn(
            "- skyland_sign：完成（用时 1 秒）",
            notification_payload["desp"],
        )
        self.assertIn("请勿重复签到", notification_payload["desp"])
        self.assertIn(
            "- maa：完成（用时 10 分 50 秒）",
            notification_payload["desp"],
        )
        self.assertIn(
            "- maaend：完成（用时 51 分 31 秒，有 1 个 [ERR]）",
            notification_payload["desp"],
        )
        self.assertIn(
            "skyland_sign：完成 (1 秒)",
            notification_payload["desp"],
        )
        self.assertIn("maa：完成 (10 分 50 秒)", notification_payload["desp"])
        self.assertIn("maaend：完成 (51 分 31 秒)", notification_payload["desp"])
        self.assertIn("总用时：51 分 31 秒", notification_payload["desp"])
        self.assertIn(
            "完成后动作：停止全部进程 → hibernate，延迟 60 秒",
            notification_payload["desp"],
        )

    def test_summary_includes_cooldown_and_disabled_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                tasks={
                    "maa": TaskConfig(enabled=True),
                    "maaend": TaskConfig(enabled=True),
                    "skyland_sign": TaskConfig(enabled=False),
                },
            )
            sections = AutomationRunner(config)._build_report_sections(
                [
                    {
                        "name": "maa",
                        "state": "completed",
                        "elapsed_seconds": 650.2,
                        "error": None,
                        "lines": [],
                    }
                ],
                elapsed_seconds=651,
                timed_out=False,
                completion_action_enabled=False,
            )

        self.assertEqual(
            sections[0],
            "\n".join(
                [
                    "任务总结",
                    "任务列表：",
                    "- maa：完成（用时 10 分 50 秒）",
                    "- maaend：当期次数已满",
                    "- skyland_sign：已关闭",
                    "总用时：10 分 51 秒",
                    "完成后动作：未执行（配置为 none）",
                ]
            ),
        )

    @staticmethod
    def _records(file_name: str, raw_log: str) -> list[tuple[Path, str]]:
        return [(Path(file_name), line) for line in raw_log.splitlines()]

    @staticmethod
    def _maaend_adapter_with_localized_tasks() -> MaaEndAdapter:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "MaaEnd.exe"
            executable.write_bytes(b"test")
            (root / "locales" / "interface").mkdir(parents=True)
            (root / "tasks").mkdir()
            (root / "locales" / "interface" / "zh_cn.json").write_text(
                '{"task.VisitFriends.label":"🤝拜访好友",'
                '"task.DijiangRewards.label":"🎁基建任务"}',
                encoding="utf-8",
            )
            (root / "tasks" / "VisitFriends.json").write_text(
                '{"task":[{"name":"VisitFriends","entry":"VisitFriendsMain",'
                '"label":"$task.VisitFriends.label"}]}',
                encoding="utf-8",
            )
            (root / "tasks" / "DijiangRewards.json").write_text(
                '{"task":[{"name":"DijiangRewards","entry":"DijiangRewards",'
                '"label":"$task.DijiangRewards.label"}]}',
                encoding="utf-8",
            )
            adapter = MaaEndAdapter()
            adapter._load_entry_names(executable)
            return adapter

    def test_error_count_accepts_time_prefix_and_untimed_lines(self) -> None:
        lines = [
            "[19:45] [ERR] 任务出错: 拜访好友",
            "19:46 [ERR] 任务出错: 理智作战",
            "[ERR] 没有时间的错误",
            "[19:47] 任务完成: 基建任务",
            "说明中提到 [ERR] 不算错误",
        ]
        self.assertEqual(AutomationRunner._count_error_lines(lines), 3)
        print("错误统计预览：带方括号时间、旧时间和无时间的错误合计 3 条。")

    def test_failure_report_renders_attribution_section_preview(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(completion_action="none", stop_processes_after_completion=False),
                tasks={
                    "skyland_sign": TaskConfig(enabled=True),
                    "maa": TaskConfig(enabled=True),
                    "maaend": TaskConfig(enabled=True),
                },
            )
            runner = AutomationRunner(config)
            sections = runner._build_report_sections(
                [
                    {
                        "name": "skyland_sign",
                        "state": "completed",
                        "elapsed_seconds": 1.1,
                        "error": None,
                        "lines": ["[明日方舟]签到成功"],
                    },
                    {
                        "name": "maa",
                        "state": "failed",
                        "elapsed_seconds": 88.0,
                        "error": "MAA 检测到游戏客户端更新提示：客户端版本过低，请前往应用商店更新",
                        "lines": ["[08:01] [WARN] 检测到客户端更新提示: 客户端版本过低，请前往应用商店更新"],
                    },
                ],
                elapsed_seconds=90,
                timed_out=False,
                completion_action_enabled=False,
                update_radar={
                    "pending_major_updates": {
                        "arknights": {
                            "target": "arknights",
                            "display_name": "明日方舟",
                            "old_version": "2.3.81",
                            "new_version": "2.4.01",
                        }
                    }
                },
            )
            payload = build_push_payload(sections)

        self.assertIn("[原因归纳]", payload["desp"])
        self.assertIn("高概率由明日方舟大版本更新导致", payload["desp"])
        self.assertIn("2.3.81 → 2.4.01", payload["desp"])
        Console(width=110).print(
            Panel(
                Text(payload["desp"]),
                title="整轮战报含 [原因归纳] 预览（零真实推送）",
                border_style="bright_blue",
            )
        )

    @staticmethod
    def _report_lines(
        adapter: ProcessScriptAdapter, observation: LogObservation,
    ) -> list[str]:
        # 通过正式 poll 流程生成通知行，确保预览覆盖实际的时间格式。
        handle = ProcessRun(
            script_process=ProcessHandle(1, adapter.spec.process_name, 1.0, True),
            log_reader=Mock(read_lines=Mock(return_value=[])),
            started_at_monotonic=0,
        )
        context = TaskContext("preview", TaskConfig(enabled=True), datetime.now(timezone.utc))
        with (
            patch.object(adapter, "observe_logs", return_value=observation),
            patch("autogame.tasks.core.process_script.process_is_running", return_value=True),
        ):
            result = asyncio.run(adapter.poll(context, handle))
        return list(result.report_lines)

    @staticmethod
    def _format_maa_loguru_lines(
        records: list[tuple[Path, str]],
        messages: tuple[TaskLogLine, ...],
    ) -> list[str]:
        timestamps: dict[str, str] = {}
        current_timestamp = "0000-00-00 00:00:00.000"
        for _, line in records:
            match = TIMESTAMP_PATTERN.match(line)
            if match:
                current_timestamp = match.group(1)
            timestamps[line] = current_timestamp

        return [
            f"{timestamps[item.key.partition(':')[2]]} | INFO     | maa | "
            f"{item.message}"
            for item in messages
            if item.reportable
        ]

    @staticmethod
    def _format_sequential_loguru_lines(
        task_name: str,
        records: list[tuple[Path, str]],
        messages: list[str],
    ) -> list[str]:
        timestamps = [
            match.group(1)
            for _, line in records
            if (match := TIMESTAMP_PATTERN.match(line))
        ]
        if messages:
            timestamps = timestamps[-len(messages) :]
        if messages and timestamps:
            timestamps.extend([timestamps[-1]] * (len(messages) - len(timestamps)))
        return [
            f"{timestamp} | INFO     | {task_name} | {message}"
            for timestamp, message in zip(timestamps, messages, strict=True)
        ]

    @staticmethod
    def _build_notification_sections(
        skyland_messages: tuple[tuple[str, str], ...],
        maa_lines: list[str],
        maaend_lines: list[str],
        maaend_error: str | None,
    ) -> list[str]:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    completion_action="hibernate",
                    completion_action_delay_seconds=60,
                ),
                tasks={
                    "skyland_sign": TaskConfig(enabled=True),
                    "maa": TaskConfig(enabled=True),
                    "maaend": TaskConfig(enabled=True),
                },
            )
            runner = AutomationRunner(config)
            results: list[dict[str, object]] = [
                {
                    "name": "skyland_sign",
                    "state": "completed",
                    "elapsed_seconds": 1.4,
                    "error": None,
                    "lines": [message for _, message in skyland_messages],
                },
                {
                    "name": "maa",
                    "state": "completed",
                    "elapsed_seconds": 650.2,
                    "error": None,
                    "lines": maa_lines,
                },
                {
                    "name": "maaend",
                    "state": "completed",
                    "elapsed_seconds": 3090.6,
                    "error": maaend_error,
                    "lines": maaend_lines,
                },
            ]
            return runner._build_report_sections(
                results,
                elapsed_seconds=3091,
                timed_out=False,
                completion_action_enabled=True,
            )

    @staticmethod
    def _print_preview(
        project_log_lines: list[str],
        notification_payload: dict[str, str],
    ) -> None:
        reconfigure = getattr(sys.stdout, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8")
        console = Console(
            width=140,
            force_terminal=True,
            color_system="truecolor",
            legacy_windows=False,
        )
        console.print(
            Panel(
                Text("\n".join(project_log_lines)),
                title="项目日志预览（Loguru 文件格式）",
                border_style="bright_green",
            )
        )
        console.print(
            Panel(
                Text(notification_payload["desp"]),
                title=f"Notify 通知预览｜{notification_payload['title']}",
                border_style="bright_blue",
            )
        )

    def test_format_duration_rolls_over_to_minutes_and_hours(self) -> None:
        from autogame.report_builder import format_duration

        self.assertEqual(format_duration(0), "0 秒")
        self.assertEqual(format_duration(1.2, precise_seconds=True), "1.2 秒")
        self.assertEqual(format_duration(45), "45 秒")
        self.assertEqual(format_duration(60), "1 分 0 秒")
        self.assertEqual(format_duration(125), "2 分 5 秒")
        self.assertEqual(format_duration(3600), "1 小时 0 分 0 秒")
        self.assertEqual(format_duration(3725), "1 小时 2 分 5 秒")
        self.assertEqual(format_duration(3725.4, precise_seconds=True), "1 小时 2 分 5 秒")


if __name__ == "__main__":
    unittest.main()
