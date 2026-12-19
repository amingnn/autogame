"""MAA gui.new.json 解析、严格脱敏与安全原子补丁测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from autogame.tasks.maa_config import (
    ScriptConfigConflictError,
    ScriptRunningError,
    apply_maa_config_patch,
    load_maa_config_view,
)


def _sample_gui_new_json() -> dict:
    """贴近用户实测 v6.23.4 结构的 config/gui.new.json 样本（含受保护敏感字段）。"""

    return {
        "Current": "Default",
        "Update": {
            "Name": "v6.23.4",
            "GitHubToken": "ghp_SUPER_SECRET_TOKEN_12345",
            "MirrorChyanCdk": "CDK_SECRET_MIRRORCHYAN_999",
        },
        "Configurations": {
            "Default": {
                "Gui": {
                    "RuntimeSettings": {
                        "ClientType": "Official",
                    },
                    "ExternalNotification": {
                        "ServerChanSendKey": "SCT_DO_NOT_LEAK",
                        "DingTalkUrl": "https://secret.webhook.local/ding",
                    },
                    "RemoteControl": {
                        "UserId": "remote-secret-user",
                        "DeviceId": "remote-secret-device",
                    },
                    "ConnectSettings": {
                        "Address": "127.0.0.1:16384",
                        "AdbPath": "C:\\adb.exe",
                    },
                    "ThirdParty": {
                        "PenguinId": "secret-penguin-id",
                    },
                },
                "TaskQueue": [
                    {
                        "$type": "MaaWpfGui.ViewModels.UserData.UserDataUpdateTask, MaaWpfGui",
                        "Name": "更新数据",
                        "Enable": True,
                        "AutoUpdate": True,
                    },
                    {
                        "$type": "StartUpTask",
                        "Name": "开始唤醒",
                        "Enable": True,
                        "ClientType": "Official",
                        "StartEmulator": True,
                    },
                    {
                        "$type": "RecruitTask",
                        "Name": "自动公招",
                        "Enable": True,
                        "Refresh": True,
                        "SkipRobot": True,
                        "Times": 4,
                        "Select": [3, 4, 5, 6],
                        "Confirm": [3, 4],
                    },
                    {
                        "$type": "InfrastTask",
                        "Name": "基建换班",
                        "Enable": True,
                        "Mode": 10000,
                        "RoomList": ["Mfg", "Trade", "Power", "Control", "Reception", "Office", "Dorm"],
                        "Filename": "D:\\MAA\\resource\\custom_infrast.json",
                        "DormTrustEnabled": True,
                    },
                    {
                        "$type": "MallTask",
                        "Name": "信用收支",
                        "Enable": True,
                        "Shopping": True,
                        "BuyFirst": ["招聘许可", "龙门币"],
                        "Blacklist": ["加急许可", "碳"],
                    },
                    {
                        "$type": "FightTask",
                        "Name": "剿灭",
                        "Enable": True,
                        "StagePlan": ["Annihilation"],
                        "IsStageManually": False,
                        "UseMedicine": False,
                        "MedicineCount": 0,
                        "UseExpiringMedicine": False,
                        "MedicineExpireDays": 7,
                        "UseExpireMedicineForActivity": False,
                        "UseStone": False,
                        "StoneCount": 0,
                        "EnableTimesLimit": False,
                        "TimesLimit": 0,
                        "Series": 0,
                    },
                    {
                        "$type": "FightTask",
                        "Name": "活动关",
                        "Enable": True,
                        "StagePlan": ["DS-6"],
                        "IsStageManually": True,
                        "UseMedicine": True,
                        "MedicineCount": 2,
                        "UseExpiringMedicine": True,
                        "MedicineExpireDays": 5,
                        "UseExpireMedicineForActivity": True,
                        "UseStone": False,
                        "StoneCount": 0,
                        "EnableTimesLimit": False,
                        "TimesLimit": 0,
                        "Series": 6,
                    },
                    {
                        "$type": "FightTask",
                        "Name": "1-7",
                        "Enable": False,
                        "StagePlan": ["1-7"],
                        "IsStageManually": False,
                        "UseMedicine": False,
                        "MedicineCount": 0,
                        "UseExpiringMedicine": False,
                        "MedicineExpireDays": 7,
                        "UseExpireMedicineForActivity": False,
                        "UseStone": False,
                        "StoneCount": 0,
                        "EnableTimesLimit": True,
                        "TimesLimit": 10,
                        "Series": 6,
                    },
                    {
                        "$type": "DepotMaintainTask",
                        "Name": "库存保持",
                        "Enable": True,
                        "SkipDuringActivity": True,
                        "PlanList": [
                            {"ItemName": "固源岩", "Count": 200, "Stage": "1-7"},
                            {"ItemName": "酮凝集", "Count": 80, "Stage": "4-5"},
                        ],
                    },
                    {
                        "$type": "AwardTask",
                        "Name": "领取奖励",
                        "Enable": True,
                        "Award": True,
                        "Mail": True,
                    },
                    {
                        "$type": "FutureExperimentalPluginTask",
                        "Name": "未知新任务",
                        "Enable": False,
                        "CustomNote": "keep-me",
                        "SecretToken": "NEVER_EXPOSE_THIS",
                    },
                ],
            },
            "ActivityAlt": {
                "Gui": {
                    "RuntimeSettings": {
                        "ClientType": "Bilibili",
                    }
                },
                "TaskQueue": [
                    {
                        "$type": "FightTask",
                        "Name": "备选刷图",
                        "Enable": True,
                        "StagePlan": ["1-7"],
                    }
                ],
            },
        },
    }


class MaaConfigTests(unittest.TestCase):
    """验证 MAA gui.new.json 脱敏视图解析、多实例 FightTask 定位与安全原子写回。"""

    def _prepare_config(self, directory: str) -> Path:
        root = Path(directory)
        exe = root / "MAA.exe"
        exe.write_bytes(b"fake-exe")
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True)
        cfg_path = cfg_dir / "gui.new.json"
        cfg_path.write_text(
            json.dumps(_sample_gui_new_json(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return exe

    def test_parse_view_redacts_secrets_and_covers_all_task_types(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            exe = self._prepare_config(directory)
            view = load_maa_config_view(exe)

        self.assertTrue(view["available"])
        self.assertEqual(view["version"], "v6.23.4")
        self.assertEqual(view["client_type"], "Official")
        self.assertEqual(view["active_profile"], "Default")
        self.assertEqual([p["id"] for p in view["profiles"]], ["Default", "ActivityAlt"])
        self.assertEqual(len(view["tasks"]), 11)

        # 验证多个 FightTask 精确区分索引+类型+名称
        fight_tasks = [t for t in view["tasks"] if t["task_type"] == "Fight"]
        self.assertEqual(
            [t["id"] for t in fight_tasks],
            ["5:Fight:剿灭", "6:Fight:活动关", "7:Fight:1-7"],
        )
        activity_fight = fight_tasks[1]
        self.assertIn("DS-6", activity_fight["summary"])
        self.assertIn("吃理智药", activity_fight["summary"])
        fight_field_keys = [f["key"] for f in activity_fight["fields"]]
        for expected_key in (
            "StagePlan",
            "IsStageManually",
            "UseMedicine",
            "MedicineCount",
            "UseExpiringMedicine",
            "MedicineExpireDays",
            "UseExpireMedicineForActivity",
            "UseStone",
            "StoneCount",
            "EnableTimesLimit",
            "TimesLimit",
            "Series",
        ):
            self.assertIn(expected_key, fight_field_keys)

        # 验证 InfrastTask 包含 RoomList 与只读 Filename
        infrast = next(t for t in view["tasks"] if t["task_type"] == "Infrast")
        infrast_fields = {f["key"]: f for f in infrast["fields"]}
        self.assertEqual(infrast_fields["RoomList"]["control"], "room_list")
        self.assertTrue(infrast_fields["Filename"]["readonly"])
        self.assertEqual(infrast_fields["Filename"]["control"], "readonly")

        # 验证 DepotMaintainTask
        depot = next(t for t in view["tasks"] if t["task_type"] == "DepotMaintain")
        depot_fields = {f["key"]: f for f in depot["fields"]}
        self.assertTrue(depot_fields["SkipDuringActivity"]["value"])
        self.assertEqual(
            depot_fields["PlanList"]["value"],
            [{"name": "固源岩", "count": 200}, {"name": "酮凝集", "count": 80}],
        )

        # 验证未知 $type 优雅降级且不暴露敏感字段
        unknown = view["tasks"][-1]
        self.assertEqual(unknown["task_type"], "FutureExperimentalPlugin")
        self.assertEqual([f["key"] for f in unknown["fields"]], ["CustomNote"])
        self.assertTrue(unknown["fields"][0]["readonly"])

        # 严格红线：任何受保护凭据绝不能出现在上报视图中
        dumped = json.dumps(view, ensure_ascii=False)
        for forbidden in (
            "ghp_SUPER_SECRET_TOKEN_12345",
            "CDK_SECRET_MIRRORCHYAN_999",
            "SCT_DO_NOT_LEAK",
            "https://secret.webhook.local/ding",
            "remote-secret-user",
            "secret-penguin-id",
            "ExternalNotification",
            "RemoteControl",
            "ConnectSettings",
            "ThirdParty",
            "GitHubToken",
            "MirrorChyanCdk",
            "NEVER_EXPOSE_THIS",
        ):
            self.assertNotIn(forbidden, dumped)

        preview_lines = [
            f"版本：{view['version']} | 区服：{view['client_type']} | 当前方案：{view['active_profile']} | 修订：{view['revision']}",
            *[
                f"  {'[✓]' if t['enabled'] else '[ ]'} {t['id']} -> {t['summary']}"
                for t in view["tasks"]
            ],
        ]
        Console(width=110).print(
            Panel(Text("\n".join(preview_lines)), title="MAA 配置视图预览（已脱敏）", border_style="cyan")
        )

    def test_patch_creates_backup_updates_fight_and_preserves_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            exe = self._prepare_config(directory)
            cfg_path = exe.parent / "config" / "gui.new.json"
            before_view = load_maa_config_view(exe)

            updated_view = apply_maa_config_patch(
                exe,
                {
                    "tasks": [
                        {
                            "id": "6:Fight:活动关",
                            "enabled": True,
                            "fields": {
                                "StagePlan": ["DS-8"],
                                "UseMedicine": False,
                                "MedicineCount": 0,
                                "EnableTimesLimit": True,
                                "TimesLimit": 5,
                            },
                        },
                        {
                            "id": "8:DepotMaintain:库存保持",
                            "fields": {
                                "SkipDuringActivity": False,
                                "PlanList": [{"name": "固源岩", "count": 300}],
                            },
                        },
                    ]
                },
                base_revision=before_view["revision"],
                is_running_fn=lambda: False,
            )

            bak_path = cfg_path.with_name("gui.new.json.bak")
            self.assertTrue(bak_path.is_file())
            self.assertNotEqual(updated_view["revision"], before_view["revision"])

            disk_after = json.loads(cfg_path.read_text(encoding="utf-8"))
            # 验证目标字段精确更新且敏感字段完好无损
            fight_raw = disk_after["Configurations"]["Default"]["TaskQueue"][6]
            self.assertEqual(fight_raw["StagePlan"], ["DS-8"])
            self.assertFalse(fight_raw["UseMedicine"])
            self.assertTrue(fight_raw["EnableTimesLimit"])
            self.assertEqual(fight_raw["TimesLimit"], 5)

            # PlanList 保留了原始字段名 ItemName / Count 与附加字段 Stage
            depot_raw = disk_after["Configurations"]["Default"]["TaskQueue"][8]
            self.assertEqual(depot_raw["PlanList"][0]["ItemName"], "固源岩")
            self.assertEqual(depot_raw["PlanList"][0]["Count"], 300)
            self.assertEqual(depot_raw["PlanList"][0]["Stage"], "1-7")

            # 敏感区 100% 未被破坏
            self.assertEqual(disk_after["Update"]["GitHubToken"], "ghp_SUPER_SECRET_TOKEN_12345")
            self.assertEqual(disk_after["Update"]["MirrorChyanCdk"], "CDK_SECRET_MIRRORCHYAN_999")
            self.assertEqual(
                disk_after["Configurations"]["Default"]["Gui"]["ExternalNotification"]["ServerChanSendKey"],
                "SCT_DO_NOT_LEAK",
            )

            # 备份保留旧值 DS-6
            disk_bak = json.loads(bak_path.read_text(encoding="utf-8"))
            self.assertEqual(
                disk_bak["Configurations"]["Default"]["TaskQueue"][6]["StagePlan"],
                ["DS-6"],
            )

    def test_guards_reject_running_process_readonly_forbidden_and_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            exe = self._prepare_config(directory)
            view = load_maa_config_view(exe)

            with self.assertRaises(ScriptRunningError):
                apply_maa_config_patch(
                    exe,
                    {"active_profile": "ActivityAlt"},
                    is_running_fn=lambda: True,
                )

            with self.assertRaises(ScriptConfigConflictError):
                apply_maa_config_patch(
                    exe,
                    {"active_profile": "ActivityAlt"},
                    base_revision="deadbeef00000000",
                    is_running_fn=lambda: False,
                )

            with self.assertRaises(ValueError):
                apply_maa_config_patch(
                    exe,
                    {"tasks": [{"id": "3:Infrast:基建换班", "fields": {"Filename": "hacked.json"}}]},
                    base_revision=view["revision"],
                    is_running_fn=lambda: False,
                )

            with self.assertRaises(ValueError):
                apply_maa_config_patch(
                    exe,
                    {"Update": {"GitHubToken": "evil"}},
                    is_running_fn=lambda: False,
                )

            with self.assertRaises(ValueError):
                apply_maa_config_patch(
                    exe,
                    {"tasks": [{"id": "6:Fight:活动关", "fields": {"MedicineCount": "not-a-number"}}]},
                    is_running_fn=lambda: False,
                )

            # 切换方案成功
            switched = apply_maa_config_patch(
                exe,
                {"active_profile": "ActivityAlt"},
                is_running_fn=lambda: False,
            )
            self.assertEqual(switched["active_profile"], "ActivityAlt")
            self.assertEqual(switched["client_type"], "Bilibili")

    def test_is_enable_key_for_real_maa_gui_new_json(self) -> None:
        """真实 MAA gui.new.json 使用 IsEnable 表示任务开关，禁用项（如 1-7）必须读为 False 且原地写回 IsEnable。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exe = root / "MAA.exe"
            exe.write_bytes(b"fake")
            cfg_path = root / "config" / "gui.new.json"
            cfg_path.parent.mkdir(parents=True)
            sample = {
                "Current": "Default",
                "Update": {"Name": "v6.23.4"},
                "Configurations": {
                    "Default": {
                        "TaskQueue": [
                            {
                                "$type": "FightTask",
                                "TaskType": "Fight",
                                "Name": "1-7",
                                "IsEnable": False,
                                "StagePlan": ["1-7"],
                            },
                            {
                                "$type": "StartUpTask",
                                "TaskType": "StartUp",
                                "Name": "开始唤醒",
                                "IsEnable": True,
                            },
                        ]
                    }
                },
            }
            cfg_path.write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8")

            view = load_maa_config_view(exe)
            by_name = {item["name"]: item for item in view["tasks"]}
            self.assertFalse(by_name["1-7"]["enabled"])
            self.assertTrue(by_name["开始唤醒"]["enabled"])

            updated = apply_maa_config_patch(
                exe,
                {"tasks": [{"id": by_name["1-7"]["id"], "enabled": True}]},
                base_revision=view["revision"],
                is_running_fn=lambda: False,
            )
            updated_by_name = {item["name"]: item for item in updated["tasks"]}
            self.assertTrue(updated_by_name["1-7"]["enabled"])

            disk = json.loads(cfg_path.read_text(encoding="utf-8"))
            task_raw = disk["Configurations"]["Default"]["TaskQueue"][0]
            self.assertTrue(task_raw["IsEnable"])
            self.assertNotIn("Enable", task_raw)


if __name__ == "__main__":
    unittest.main()
