"""MaaEnd mxu-MaaEnd.json 解析、JSONC 汉化映射、严格脱敏与安全原子补丁测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from autogame.tasks.maaend_config import (
    ScriptConfigConflictError,
    ScriptRunningError,
    apply_maaend_config_patch,
    load_maaend_config_view,
)


def _prepare_maaend_dir(root: Path) -> Path:
    exe = root / "MaaEnd.exe"
    exe.write_bytes(b"fake-maaend")
    (root / "config").mkdir(parents=True)
    (root / "tasks").mkdir(parents=True)
    (root / "locales" / "interface").mkdir(parents=True)

    # JSONC 本地化文件（含注释和尾逗号）
    (root / "locales" / "interface" / "zh_cn.json").write_text(
        """// MaaEnd 中文语言包
{
  "task.VisitFriends.label": "🤝拜访好友",
  "task.DijiangRewards.label": "🎁基建任务",
  "opt.auto_claim.label": "自动领取",
  "opt.battle_stage.label": "作战关卡",
  "opt.battle_stage.exp": "经验本",
  "opt.battle_stage.gold": "金币本",
  "opt.reward_types.label": "领取项目",
  "opt.reward_types.mail": "邮件",
  "opt.reward_types.daily": "日常",
  "opt.custom_note.label": "自定义备注",
}
""",
        encoding="utf-8",
    )

    # JSONC interface.json
    (root / "interface.json").write_text(
        """/* MaaEnd Interface */
{
  "version": "v1.4.2",
  "option": {
    "auto_claim": { "type": "switch", "label": "$opt.auto_claim.label" },
    "battle_stage": {
      "type": "select",
      "label": "$opt.battle_stage.label",
      "cases": [
        { "name": "exp", "label": "$opt.battle_stage.exp" },
        { "name": "gold", "label": "$opt.battle_stage.gold" },
      ]
    },
    "reward_types": {
      "type": "checkbox",
      "label": "$opt.reward_types.label",
      "cases": [
        { "name": "mail", "label": "$opt.reward_types.mail" },
        { "name": "daily", "label": "$opt.reward_types.daily" },
      ]
    },
    "custom_note": { "type": "input", "label": "$opt.custom_note.label" }
  }
}
""",
        encoding="utf-8",
    )

    # JSONC tasks/*.json
    (root / "tasks" / "Daily.json").write_text(
        """// 日常任务定义
{
  "task": [
    { "name": "VisitFriends", "entry": "VisitFriendsMain", "label": "$task.VisitFriends.label", "option": ["auto_claim", "custom_note"] },
    { "name": "DijiangRewards", "entry": "DijiangRewards", "label": "$task.DijiangRewards.label", "option": ["battle_stage", "reward_types"] },
  ]
}
""",
        encoding="utf-8",
    )

    mxu_config = {
        "version": "1.0",
        "lastActiveInstanceId": "inst-auto",
        "settings": {
            "autoStartInstanceId": "inst-auto",
            "mirrorChyan": {
                "cdk": "MIRRORCHYAN_SUPER_SECRET_KEY",
                "enabled": True,
            },
        },
        "instances": [
            {
                "id": "inst-auto",
                "name": "自动化",
                "controllerName": "Win32",
                "resourceName": "官服",
                "tasks": [
                    {
                        "id": "t-start",
                        "taskName": "__MXU_STARTUP__",
                        "enabled": True,
                        "enabledByController": {"Win32": True},
                        "optionValues": {},
                    },
                    {
                        "id": "t-friends",
                        "taskName": "VisitFriends",
                        "enabled": True,
                        "enabledByController": {"Win32": True},
                        "optionValues": {
                            "auto_claim": {"type": "switch", "value": True},
                            "custom_note": {"type": "input", "value": "每日拜访"},
                        },
                    },
                    {
                        "id": "t-dijiang",
                        "taskName": "DijiangRewards",
                        "enabled": True,
                        "enabledByController": {"Win32": True},
                        "optionValues": {
                            "battle_stage": {"type": "select", "value": "exp"},
                            "reward_types": {"type": "checkbox", "value": ["mail"]},
                        },
                    },
                    {
                        "id": "t-kill",
                        "taskName": "__MXU_KILLPROC__",
                        "enabled": True,
                        "enabledByController": {"Win32": True},
                        "optionValues": {},
                    },
                ],
            },
            {
                "id": "inst-bili",
                "name": "B服小号",
                "controllerName": "Win32Bili",
                "resourceName": "B服",
                "tasks": [
                    {
                        "id": "t-bili-friends",
                        "taskName": "VisitFriends",
                        "enabled": False,
                        "enabledByController": {"Win32Bili": False},
                        "optionValues": {
                            "auto_claim": {"type": "switch", "value": False},
                        },
                    }
                ],
            },
        ],
    }

    (root / "config" / "mxu-MaaEnd.json").write_text(
        json.dumps(mxu_config, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return exe


class MaaEndConfigTests(unittest.TestCase):
    """验证 MaaEnd 配置解析、中文化候选、实例切换联动、脱敏与原子写回。"""

    def test_parse_view_extracts_chinese_labels_control_category_and_redacts_mirrorchyan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            exe = _prepare_maaend_dir(Path(directory))
            view = load_maaend_config_view(exe)

        self.assertTrue(view["available"])
        self.assertEqual(view["version"], "v1.4.2")
        self.assertEqual(view["client_type"], "官服")
        self.assertEqual(view["active_profile"], "inst-auto")
        self.assertEqual([p["id"] for p in view["profiles"]], ["inst-auto", "inst-bili"])

        # __MXU_* 标记为 control，其余为 task
        by_id = {t["id"]: t for t in view["tasks"]}
        self.assertEqual(by_id["t-start"]["category"], "control")
        self.assertEqual(by_id["t-kill"]["category"], "control")
        self.assertEqual(by_id["t-friends"]["category"], "task")
        self.assertEqual(by_id["t-friends"]["name"], "🤝拜访好友")
        self.assertEqual(by_id["t-dijiang"]["name"], "🎁基建任务")

        # 选项中文标签与下拉/多选候选项
        dijiang_fields = {f["key"]: f for f in by_id["t-dijiang"]["fields"]}
        self.assertEqual(dijiang_fields["battle_stage"]["label"], "作战关卡")
        self.assertEqual(dijiang_fields["battle_stage"]["control"], "select")
        self.assertEqual(
            dijiang_fields["battle_stage"]["options"],
            [{"value": "exp", "label": "经验本"}, {"value": "gold", "label": "金币本"}],
        )
        self.assertEqual(dijiang_fields["reward_types"]["control"], "checkbox")
        self.assertEqual(dijiang_fields["reward_types"]["value"], ["mail"])

        friends_fields = {f["key"]: f for f in by_id["t-friends"]["fields"]}
        self.assertEqual(friends_fields["auto_claim"]["control"], "switch")
        self.assertEqual(friends_fields["custom_note"]["control"], "text")

        # 严格红线：settings.mirrorChyan 绝不出现在上报视图中
        dumped = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("mirrorChyan", dumped)
        self.assertNotIn("MIRRORCHYAN_SUPER_SECRET_KEY", dumped)

        preview_lines = [
            f"版本：{view['version']} | 区服：{view['client_type']} | 实例：{view['active_profile']} | 修订：{view['revision']}",
            *[
                f"  {'[✓]' if t['enabled'] else '[ ]'} [{t['category']}] {t['name']} ({t['id']}) -> {t['summary']}"
                for t in view["tasks"]
            ],
        ]
        Console(width=110).print(
            Panel(Text("\n".join(preview_lines)), title="MaaEnd 配置视图预览（已脱敏）", border_style="magenta")
        )

    def test_patch_syncs_instance_ids_enabled_by_controller_and_creates_bak(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exe = _prepare_maaend_dir(root)
            cfg_path = root / "config" / "mxu-MaaEnd.json"
            before = load_maaend_config_view(exe)

            # 修改任务开关与各类型 optionValues
            after_edit = apply_maaend_config_patch(
                exe,
                {
                    "tasks": [
                        {
                            "id": "t-friends",
                            "enabled": False,
                            "fields": {
                                "auto_claim": False,
                                "custom_note": "已通过手机修改",
                            },
                        },
                        {
                            "id": "t-dijiang",
                            "fields": {
                                "battle_stage": "gold",
                                "reward_types": ["mail", "daily"],
                            },
                        },
                    ]
                },
                base_revision=before["revision"],
                is_running_fn=lambda: False,
            )

            bak_path = cfg_path.with_name("mxu-MaaEnd.json.bak")
            self.assertTrue(bak_path.is_file())
            self.assertNotEqual(after_edit["revision"], before["revision"])

            disk = json.loads(cfg_path.read_text(encoding="utf-8"))
            inst0 = disk["instances"][0]
            self.assertFalse(inst0["tasks"][1]["enabled"])
            # 同步更新 enabledByController[controllerName]
            self.assertFalse(inst0["tasks"][1]["enabledByController"]["Win32"])
            self.assertEqual(inst0["tasks"][1]["optionValues"]["auto_claim"], {"type": "switch", "value": False})
            self.assertEqual(inst0["tasks"][1]["optionValues"]["custom_note"], {"type": "input", "value": "已通过手机修改"})
            self.assertEqual(inst0["tasks"][2]["optionValues"]["battle_stage"], {"type": "select", "value": "gold"})
            self.assertEqual(inst0["tasks"][2]["optionValues"]["reward_types"], {"type": "checkbox", "value": ["mail", "daily"]})
            # mirrorChyan 完好保留在磁盘，从未被修改
            self.assertEqual(disk["settings"]["mirrorChyan"]["cdk"], "MIRRORCHYAN_SUPER_SECRET_KEY")

            # 切换实例同时更新 autoStartInstanceId 和 lastActiveInstanceId
            switched = apply_maaend_config_patch(
                exe,
                {"active_profile": "inst-bili"},
                base_revision=after_edit["revision"],
                is_running_fn=lambda: False,
            )
            self.assertEqual(switched["active_profile"], "inst-bili")
            self.assertEqual(switched["client_type"], "B服")
            disk2 = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(disk2["settings"]["autoStartInstanceId"], "inst-bili")
            self.assertEqual(disk2["lastActiveInstanceId"], "inst-bili")

    def test_guards_reject_running_process_invalid_option_and_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            exe = _prepare_maaend_dir(Path(directory))
            view = load_maaend_config_view(exe)

            with self.assertRaises(ScriptRunningError):
                apply_maaend_config_patch(
                    exe,
                    {"active_profile": "inst-bili"},
                    is_running_fn=lambda: True,
                )

            with self.assertRaises(ScriptConfigConflictError):
                apply_maaend_config_patch(
                    exe,
                    {"active_profile": "inst-bili"},
                    base_revision="00000000deadbeef",
                    is_running_fn=lambda: False,
                )

            with self.assertRaises(ValueError):
                apply_maaend_config_patch(
                    exe,
                    {"tasks": [{"id": "t-dijiang", "fields": {"battle_stage": "not_in_cases"}}]},
                    base_revision=view["revision"],
                    is_running_fn=lambda: False,
                )

            with self.assertRaises(ValueError):
                apply_maaend_config_patch(
                    exe,
                    {"mirrorChyan": {"cdk": "evil"}},
                    is_running_fn=lambda: False,
                )

    def test_enabled_by_controller_takes_precedence_over_top_level_enabled(self) -> None:
        """当前实例 controllerName 在 enabledByController 中有配置时，视图应优先读取对应控制器的开关状态。"""

        with tempfile.TemporaryDirectory() as directory:
            exe = _prepare_maaend_dir(Path(directory))
            cfg_path = Path(directory) / "config" / "mxu-MaaEnd.json"
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            # 顶层 enabled=True，但当前控制器 Win32 下为 False
            data["instances"][0]["tasks"][1]["enabled"] = True
            data["instances"][0]["tasks"][1]["enabledByController"] = {"Win32": False}
            cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

            view = load_maaend_config_view(exe)
            by_id = {item["id"]: item for item in view["tasks"]}
            self.assertFalse(by_id["t-friends"]["enabled"])


if __name__ == "__main__":
    unittest.main()
