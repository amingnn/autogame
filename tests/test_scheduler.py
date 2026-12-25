"""测试计划任务时间列表处理。"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# 同时支持直接运行文件和 unittest discover。
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from autogame.automation.scheduler import (
    SCHEDULE_SCRIPT,
    _run_script,
    get_schedule_config,
    set_schedule_config,
)
from autogame.automation.wol_sync import load_saved_wol_sync_config
from autogame.config import Config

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


class SchedulerTests(unittest.TestCase):
    def test_reads_schedule_config_from_script_when_json_missing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            schedule_file = root / "schedule.json"
            override_file = root / "schedule-override.yaml"
            script_payload = json.dumps({
                "enabled": True,
                "times": ["19:00", "07:30"],
                "program": "",
                "arguments": "",
                "working_directory": str(root),
                "wake_to_run": True,
                "run_on_battery": True,
                "execution_limit_hours": 2,
                "multiple_instances": "IgnoreNew",
            })
            with patch(
                "autogame.automation.scheduler._run_script",
                return_value=script_payload,
            ) as run_script:
                result = get_schedule_config(
                    schedule_file=schedule_file,
                    override_file=override_file,
                    config_path=root / "config.yaml",
                )
        self.assertEqual(result["times"], ["19:00", "07:30"])
        self.assertEqual(result["arguments"], "-a -s")
        self.assertTrue(result["enabled"])
        run_script.assert_called_once_with("-ListConfig")

    def test_strips_legacy_force_flag_from_saved_schedule_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            schedule_file = root / "schedule.json"
            schedule_file.write_text(
                json.dumps({
                    "enabled": True,
                    "times": ["08:00"],
                    "program": str(root / "main.py"),
                    "arguments": "-a -f -s",
                    "working_directory": str(root),
                }),
                encoding="utf-8",
            )
            result = get_schedule_config(
                schedule_file=schedule_file,
                override_file=root / "schedule-override.yaml",
                config_path=root / "config.yaml",
            )
        self.assertEqual(result["arguments"], "-a -s")

    def test_saves_deduplicated_sorted_times_and_writes_json_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_program = root / "main.py"
            fake_program.write_text("# stub\n", encoding="utf-8")
            schedule_file = root / "schedule.json"
            override_file = root / "schedule-override.yaml"
            with patch(
                "autogame.automation.scheduler._run_script",
                return_value="计划任务配置已更新。",
            ) as run_script:
                result = set_schedule_config(
                    {
                        "enabled": True,
                        "times": ["19:00", "07:30", "19:00"],
                        "program": str(fake_program),
                        "arguments": "-a -s",
                        "working_directory": str(root),
                        "wake_to_run": True,
                        "run_on_battery": True,
                        "execution_limit_hours": 2,
                        "multiple_instances": "IgnoreNew",
                        "config_overrides": [],
                    },
                    schedule_file=schedule_file,
                    override_file=override_file,
                    config_path=root / "config.yaml",
                )

            self.assertEqual(result["times"], ["07:30", "19:00"])
            self.assertTrue(schedule_file.is_file())
            saved = json.loads(schedule_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["times"], ["07:30", "19:00"])
            self.assertEqual(run_script.call_args_list[0].args[0], "-ConfigPath")

    def test_rejects_empty_or_invalid_time_without_running_script(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_program = root / "main.py"
            fake_program.write_text("# stub\n", encoding="utf-8")
            with patch("autogame.automation.scheduler._run_script") as run_script:
                for times in ([], ["25:61"]):
                    with self.subTest(times=times), self.assertRaises(ValueError):
                        set_schedule_config(
                            {
                                "enabled": True,
                                "times": times,
                                "program": str(fake_program),
                                "working_directory": str(root),
                            },
                            schedule_file=root / "schedule.json",
                            override_file=root / "schedule-override.yaml",
                            config_path=root / "config.yaml",
                        )
            run_script.assert_not_called()

    def test_nas_schedule_mode_writes_config_removes_windows_task_and_syncs_hub(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.yaml"
            config_path.write_text(
                "system:\n"
                "  server_chan_enabled: true\n"
                "  server_chan_key: SCT-demo-key\n"
                "hub:\n"
                "  enabled: true\n"
                "  url: 'http://192.168.1.10:28864'\n"
                "  token: 'hub-secret-token'\n"
                "  lead_minutes: 5\n",
                encoding="utf-8",
            )
            schedule_file = root / "data" / "schedule.json"
            override_file = root / "data" / "schedule-override.yaml"
            captured: dict[str, object] = {}

            class FakeResp:
                status_code = 200
                text = ""

                def json(self) -> dict[str, object]:
                    return {
                        "ok": True,
                        "data": {
                            "wol_times": ["07:50", "19:50"],
                            "schedule_mode": "nas",
                            "scheduled_completion_action": "shutdown",
                            "mac": "AA:BB:CC:DD:EE:FF",
                        },
                    }

            def fake_post(url: str, *, json: dict[str, object], headers: dict[str, str], timeout: float) -> FakeResp:
                captured["url"] = url
                captured["payload"] = json
                captured["headers"] = headers
                captured["timeout"] = timeout
                return FakeResp()

            with (
                patch("autogame.automation.scheduler._run_script", return_value="计划任务已移除。") as run_script,
                patch("autogame.automation.wol_sync.requests.post", side_effect=fake_post),
                patch("autogame.automation.wol_sync.detect_local_wol_network", return_value={"mac": "AA:BB:CC:DD:EE:FF"}),
            ):
                result = set_schedule_config(
                    {
                        "schedule_mode": "nas",
                        "enabled": True,
                        "times": ["20:00", "08:00", "08:00"],
                        "lead_minutes": 10,
                        "scheduled_completion_action": "shutdown",
                    },
                    schedule_file=schedule_file,
                    override_file=override_file,
                    config_path=config_path,
                )

            run_script.assert_called_once_with("-Remove")
            self.assertEqual(result["schedule_mode"], "nas")
            self.assertEqual(result["times"], ["08:00", "20:00"])
            self.assertEqual(result["lead_minutes"], 10)
            self.assertEqual(result["scheduled_completion_action"], "shutdown")
            self.assertTrue(result["wol_sync_result"]["synced"])  # type: ignore[index]
            self.assertEqual(result["wol_sync_result"]["message"], "已同步计划时间（08:00、20:00，提前唤醒 07:50、19:50）")  # type: ignore[index]
            self.assertTrue(result["windows_task_cleanup"]["removed"])  # type: ignore[index]

            reloaded = Config.load(config_path)
            self.assertEqual(reloaded.hub.schedule_mode, "nas")
            self.assertEqual(reloaded.hub.scheduled_times, ["08:00", "20:00"])
            self.assertEqual(reloaded.hub.lead_minutes, 10)
            self.assertEqual(reloaded.hub.scheduled_completion_action, "shutdown")
            self.assertEqual(reloaded.hub.token_value, "hub-secret-token")

            self.assertEqual(captured["url"], "http://192.168.1.10:28864/api/schedule")
            self.assertEqual(captured["headers"]["X-WOL-Token"], "hub-secret-token")  # type: ignore[index]
            payload = captured["payload"]
            assert isinstance(payload, dict)
            self.assertEqual(payload["schedule_mode"], "nas")
            self.assertEqual(payload["scheduled_completion_action"], "shutdown")
            self.assertEqual(payload["wol_times"], ["07:50", "19:50"])
            self.assertEqual(payload["server_chan_key"], "SCT-demo-key")
            self.assertTrue(payload["server_chan_enabled"])

            _print_preview(
                "NAS 中枢调度保存与防双触发预览",
                [
                    f"调度模式：{result['schedule_mode']}  触发时间：{result['times']}  提前唤醒：{result['lead_minutes']} 分钟",
                    f"定时完成后动作：{result['scheduled_completion_action']}  推送目标：{captured['url']}",
                    f"实际唤醒时间：{payload['wol_times']}  Server 酱 Key 同步：已附带",
                    f"Windows 旧本机计划清理：removed={result['windows_task_cleanup']['removed']}",  # type: ignore[index]
                ],
            )

    def test_nas_schedule_mode_gracefully_handles_non_windows_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.yaml"
            config_path.write_text(
                "hub:\n  enabled: false\n  url: ''\n",
                encoding="utf-8",
            )
            with (
                patch("autogame.automation.scheduler.sys.platform", "linux"),
                patch(
                    "autogame.automation.scheduler._run_script",
                    side_effect=RuntimeError("计划任务设置仅支持 Windows"),
                ),
            ):
                result = set_schedule_config(
                    {
                        "schedule_mode": "nas",
                        "enabled": True,
                        "times": ["09:00"],
                        "lead_minutes": 5,
                        "scheduled_completion_action": "sleep",
                    },
                    schedule_file=root / "data" / "schedule.json",
                    override_file=root / "data" / "schedule-override.yaml",
                    config_path=config_path,
                )
            self.assertTrue(result["windows_task_cleanup"]["skipped"])  # type: ignore[index]
            self.assertEqual(Config.load(config_path).hub.scheduled_times, ["09:00"])

    def test_wol_sync_prefers_config_hub_and_falls_back_to_schedule_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            schedule_file = root / "data" / "schedule.json"
            schedule_file.parent.mkdir(parents=True, exist_ok=True)
            schedule_file.write_text(
                json.dumps(
                    {
                        "wol_sync": {
                            "enabled": True,
                            "url": "http://192.168.1.20:28864",
                            "lead_minutes": 6,
                            "token": "legacy-token",
                        }
                    }
                ),
                encoding="utf-8",
            )
            config_path = root / "config.yaml"

            # 无 config.yaml 时自动回退 schedule.json
            from_legacy = load_saved_wol_sync_config(schedule_file, config_path=config_path)
            self.assertEqual(from_legacy["url"], "http://192.168.1.20:28864")
            self.assertEqual(from_legacy["token"], "legacy-token")

            # 有 config.hub.url 时优先读取 config.hub
            config_path.write_text(
                "hub:\n"
                "  enabled: true\n"
                "  url: 'http://192.168.1.88:28864'\n"
                "  token: 'hub-token'\n"
                "  lead_minutes: 9\n",
                encoding="utf-8",
            )
            from_hub = load_saved_wol_sync_config(schedule_file, config_path=config_path)
            self.assertEqual(from_hub["url"], "http://192.168.1.88:28864")
            self.assertEqual(from_hub["token"], "hub-token")
            self.assertEqual(from_hub["lead_minutes"], 9)


@unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell.exe"), "需要 Windows PowerShell")
class SchedulerEncodingTests(unittest.TestCase):
    """使用真实 PowerShell 验证编码；替换系统任务命令，避免注册真实任务。"""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "中文目录"
        self.root.mkdir()
        self.program = self.root / "游伴.exe"
        self.program.touch()
        self.config_path = self.root / "计划.json"
        self.config_path.write_text(json.dumps({
            "enabled": True, "times": ["07:00"],
            "program": str(self.program), "arguments": "--说明 中文参数",
            "working_directory": str(self.root), "wake_to_run": True,
            "run_on_battery": True, "execution_limit_hours": 2,
            "multiple_instances": "IgnoreNew",
        }, ensure_ascii=False), encoding="utf-8")
        wrapper = self.root / "test-schedule.ps1"
        wrapper.write_text("""param([string]$ConfigPath, [switch]$Remove, [switch]$TestError)
$ErrorActionPreference = 'Stop'
# 模拟中文 Windows 的默认控制台代码页，不能依赖测试主机恰好使用 UTF-8。
[Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding(936)
function Get-ScheduledTask { return $null }
function New-ScheduledTaskTrigger { return 'test-trigger' }
function New-ScheduledTaskAction {
    param($Execute, $Argument, $WorkingDirectory)
    if ($TestError) { throw '计划任务启动失败：中文错误详情' }
    $action = @{ program = $Execute; arguments = $Argument; working_directory = $WorkingDirectory }
    [IO.File]::WriteAllText((Join-Path $PSScriptRoot 'action.json'), ($action | ConvertTo-Json), [Text.Encoding]::UTF8)
    return $action
}
function New-ScheduledTaskSettingsSet {
    [CmdletBinding()]
    param([switch]$WakeToRun, [switch]$AllowStartIfOnBatteries,
          [switch]$DontStopIfGoingOnBatteries, $ExecutionTimeLimit, $MultipleInstances)
    return @{}
}
function New-ScheduledTaskPrincipal { return @{} }
function Register-ScheduledTask { }
function Set-ScheduledTask { }
function Enable-ScheduledTask { }
function Disable-ScheduledTask { }
function Unregister-ScheduledTask { }
& '__SCRIPT__' -ProjectDir $PSScriptRoot -ConfigPath $ConfigPath -Remove:$Remove
""".replace("__SCRIPT__", str(SCHEDULE_SCRIPT).replace("'", "''")), encoding="utf-8-sig")
        mocked_script = patch("autogame.automation.scheduler.SCHEDULE_SCRIPT", wrapper)
        mocked_script.start()
        self.addCleanup(mocked_script.stop)

    def test_enable_schedule_preserves_chinese_paths_and_success_message(self) -> None:
        message = _run_script("-ConfigPath", str(self.config_path))
        self.assertEqual(message, "计划任务配置已更新。")
        action = json.loads((self.root / "action.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(action["program"], str(self.program))
        self.assertEqual(action["arguments"], "--说明 中文参数")
        self.assertEqual(action["working_directory"], str(self.root))
        print(f"计划任务启用预览：{message} 中文路径和参数完整保留。")

    def test_remove_message_is_utf8(self) -> None:
        message = _run_script("-Remove")
        self.assertEqual(message, "计划任务已移除。")
        print(f"计划任务通知预览：{message}")

    def test_error_message_is_utf8(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "计划任务启动失败：中文错误详情"):
            _run_script("-ConfigPath", str(self.config_path), "-TestError")
        print("计划任务错误通知预览：计划任务启动失败：中文错误详情")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)
