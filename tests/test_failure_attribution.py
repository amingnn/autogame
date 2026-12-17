"""游戏大版本更新日志特征、失败归因 [原因归纳] 与可选跳过测试。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from autogame.automation.runner import (
    AutomationRunner,
    filter_targets_for_major_updates,
)
from autogame.config import AppPaths, Config, SystemConfig, TaskConfig
from autogame.notify import build_push_payload
from autogame.report_builder import (
    attribute_task_failure,
    build_session_report_sections,
)
from autogame.tasks.maa import MaaAdapter
from autogame.tasks.maaend import MaaEndAdapter


class FailureAttributionTests(unittest.TestCase):
    """验证 MAA/MaaEnd 更新特征识别、战报 [原因归纳] 与大版本跳过策略。"""

    def test_maa_detects_client_outdated_log_and_builds_high_confidence_attribution(self) -> None:
        raw_log = "\n".join(
            [
                "[2026-12-18 08:01:02.100][INF][TaskQueueViewModel]     <2> 开始任务: 开始唤醒",
                "[2026-12-18 08:01:25.400][WRN][TaskQueueViewModel]     <2> 检测到客户端版本过低，请前往应用商店更新",
                "[2026-12-18 08:01:28.500][ERR][TaskQueueViewModel]     <2> 任务出错: 开始唤醒",
            ]
        )
        records = [(Path("gui.log"), line) for line in raw_log.splitlines()]
        obs = MaaAdapter().observe_logs(records)
        self.assertTrue(obs.stop_process)
        self.assertIsNotNone(obs.failure_message)
        self.assertIn("客户端更新", obs.failure_message or "")

        update_radar = {
            "pending_major_updates": {
                "arknights": {
                    "target": "arknights",
                    "task_name": "maa",
                    "display_name": "明日方舟",
                    "old_version": "2.3.81",
                    "new_version": "2.4.01",
                    "detected_at": "2026-12-18T00:00:00Z",
                    "summary": "明日方舟客户端大版本强更 2.3.81 -> 2.4.01",
                }
            },
            "targets": {
                "maa_resource": {
                    "has_update": False,
                    "local_version": "v6.23.4",
                    "latest_version": "v6.23.4",
                }
            },
        }
        result = {
            "name": "maa",
            "state": "failed",
            "elapsed_seconds": 95.0,
            "error": obs.failure_message,
            "lines": [item.message for item in obs.messages if item.reportable],
        }
        attr = attribute_task_failure(result, update_radar=update_radar)
        self.assertIsNotNone(attr)
        self.assertEqual(attr["category"], "major_game_update")
        self.assertEqual(attr["confidence"], "high")
        self.assertIn("2.3.81 → 2.4.01", attr["reason"])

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
            sections = build_session_report_sections(
                config,
                [
                    {
                        "name": "skyland_sign",
                        "state": "completed",
                        "elapsed_seconds": 1.2,
                        "error": None,
                        "lines": ["[明日方舟]签到成功"],
                    },
                    result,
                    {
                        "name": "maaend",
                        "state": "timed_out",
                        "elapsed_seconds": 900.0,
                        "error": "失败依据：连续 15 分钟无有效业务日志，前段业务任务未全部进入终态",
                        "lines": [],
                    },
                ],
                elapsed_seconds=905,
                timed_out=False,
                completion_action="none",
                completion_action_enabled=False,
                update_radar=update_radar,
            )

        payload = build_push_payload(sections)
        self.assertIn("[原因归纳]", payload["desp"])
        self.assertIn("高概率由明日方舟大版本更新导致", payload["desp"])
        self.assertIn("2.3.81 → 2.4.01", payload["desp"])
        self.assertIn("maaend：任务长时间未完成（超时）", payload["desp"])

        Console(width=110).print(
            Panel(
                Text(payload["desp"]),
                title="失败归因战报预览（无真实 Server 酱推送）",
                border_style="yellow",
            )
        )

    def test_maa_resource_outdated_attribution(self) -> None:
        result = {
            "name": "maa",
            "state": "failed",
            "elapsed_seconds": 120.0,
            "error": "整轮任务失败：所有实际执行任务均报错",
            "lines": ["[WARN] 未能识别关卡 DS-8"],
        }
        attr = attribute_task_failure(
            result,
            update_radar={
                "pending_major_updates": {},
                "targets": {
                    "maa_resource": {
                        "has_update": True,
                        "local_version": "v6.23.4",
                        "latest_version": "v6.24.0",
                    }
                },
            },
        )
        self.assertIsNotNone(attr)
        self.assertEqual(attr["category"], "script_resource_update")
        self.assertEqual(attr["confidence"], "high")
        self.assertIn("v6.23.4 → v6.24.0", attr["reason"])

    def test_maaend_update_dialog_detection_ignores_expected_text(self) -> None:
        adapter = MaaEndAdapter()
        # expected 文本不能误报
        false_positive_line = '[param_.expected=["客户端版本过低","前往更新客户端"]] [all=[]] [best=null]'
        obs_safe = adapter.observe_logs([(Path("maafw.log"), false_positive_line)])
        self.assertIsNone(obs_safe.failure_message)
        self.assertFalse(obs_safe.stop_process)

        # 真实 OCR 识别成功的更新弹窗立即停止并上报
        dialog_line = (
            '[msg=Node.Recognition.Succeeded] [details={"name":"__ScenePrivateLoginUpdate",'
            '"reco_details":{"detail":[{"name":"Text","detail":{"all":[{"text":"发现新版本客户端，请通过启动器更新"}]}}]}}]'
        )
        obs_real = adapter.observe_logs([(Path("maafw.log"), dialog_line)])
        self.assertTrue(obs_real.stop_process)
        self.assertIsNotNone(obs_real.failure_message)
        self.assertIn("客户端更新", obs_real.failure_message or "")

    def test_skip_on_major_game_update_in_runner(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Config(
                paths=AppPaths(root=Path(directory)),
                system=SystemConfig(
                    automation_start_delay_seconds=0,
                    completion_action="none",
                    stop_processes_after_completion=False,
                    mute_during_automation=False,
                    server_chan_enabled=False,
                ),
                tasks={
                    "skyland_sign": TaskConfig(enabled=True),
                    "maa": TaskConfig(enabled=True),
                    "maaend": TaskConfig(enabled=True),
                },
            )
            # 模拟 config.hub.skip_on_major_game_update = True（兼容尚未或已经添加 HubConfig）
            object.__setattr__(
                config,
                "hub",
                SimpleNamespace(skip_on_major_game_update=True, enabled=False, url="", token=""),
            ) if hasattr(config, "hub") else None

            radar = {
                "pending_major_updates": {
                    "arknights": {
                        "target": "arknights",
                        "display_name": "明日方舟",
                        "old_version": "2.3.81",
                        "new_version": "2.4.01",
                    }
                }
            }
            fake_config = SimpleNamespace(
                hub=SimpleNamespace(skip_on_major_game_update=True),
            )
            run_targets, skipped = filter_targets_for_major_updates(
                fake_config,  # type: ignore[arg-type]
                ["skyland_sign", "maa", "maaend"],
                radar,
            )
            self.assertEqual(run_targets, ["skyland_sign", "maaend"])
            self.assertEqual(len(skipped), 1)
            self.assertEqual(skipped[0]["name"], "maa")
            self.assertEqual(skipped[0]["state"], "skipped")
            self.assertIn("2.3.81 → 2.4.01", str(skipped[0]["error"]))

            # 验证 AutomationRunner 端到端跳过 maa 并写入报告（严禁发出任何真实网络/Server酱请求）
            runner = AutomationRunner(config, server_chan=False, update_radar=radar)
            executed_targets: list[str] = []

            async def fake_execute_batch(manager, cfg, targets, **kwargs):
                executed_targets.extend(targets)
                for name in targets:
                    manager._runtime[name].state = "completed"
                return False

            captured_sections: list[list[str]] = []
            with (
                patch("autogame.automation.runner.should_skip_on_major_game_update", return_value=True),
                patch("autogame.automation.runner.execute_task_batch", side_effect=fake_execute_batch),
                patch("autogame.automation.runner.notify_wol_event_safely", return_value=False),
                patch("autogame.automation.runner.report_sections", side_effect=lambda s: captured_sections.append(list(s))),
                patch("autogame.automation.runner.push_wechat") as mock_push,
            ):
                ok = asyncio.run(runner.run())

            self.assertTrue(ok)
            self.assertEqual(executed_targets, ["skyland_sign", "maaend"])
            mock_push.assert_not_called()
            self.assertEqual(len(captured_sections), 1)
            self.assertIn("- maa：已跳过（检测到未处理的明日方舟大版本更新（2.3.81 → 2.4.01），按配置跳过本次执行）", captured_sections[0][0])


if __name__ == "__main__":
    unittest.main()
