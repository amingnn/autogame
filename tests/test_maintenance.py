"""维护日志回归，运行命令 python -m unittest tests.test_maintenance -v。"""

import json
import unittest
from pathlib import Path

from autogame.tasks.maaend import MaaEndAdapter


class MaintenanceTests(unittest.TestCase):
    def observe(self, *lines):
        return MaaEndAdapter().observe_logs([(Path("maafw.log"), line) for line in lines])

    def event(self, name, status="Succeeded", details=None, agent=False):
        payload = {"name": name, "reco_details": {"detail": details or []}}
        msg, key = ("message", "details_json") if agent else ("msg", "details")
        return f"[{msg}=Node.Recognition.{status}] [{key}={json.dumps(payload, ensure_ascii=False)}]"

    def test_expected_text_and_failed_ocr_do_not_stop_task(self):
        # 20:33 误判行的关键结构：expected 是匹配条件，all/filtered 是识别结果。
        line = '[param_.expected=["服务器正在维护中"]] [all=[]] [filtered=[]] [best=null]'
        failed = self.event("__ScenePrivateLoginMaintenance", "Failed")
        result = self.observe(line, failed)
        self.assertIsNone(result.failure_message)
        self.assertFalse(result.stop_process)
        print("维护回归：expected 含维护文字且 OCR 结果为空 → 继续任务")

    def test_text_node_alone_is_not_maintenance_dialog(self):
        result = self.observe(self.event("__ScenePrivateLoginMaintenanceText"))
        self.assertIsNone(result.failure_message)
        self.assertFalse(result.stop_process)

    def test_successful_dialog_reports_actual_ocr_end_time(self):
        details = [{"name": "__ScenePrivateLoginMaintenanceText", "detail": {
            "all": [{"text": "服务器正在维护中 预计 2026/11/25 12:00 结束"}]
        }}]
        for agent in (False, True):
            with self.subTest(agent=agent):
                result = self.observe(self.event("__ScenePrivateLoginMaintenance", details=details, agent=agent))
                self.assertTrue(result.stop_process)
                self.assertIn("2026-11-25 12:00", result.failure_message)
        print("维护回归：维护弹窗节点成功 → 停止并显示 OCR 中的预计结束时间")

    def test_unrelated_success_and_malformed_json_are_ignored(self):
        for line in (
            self.event("SomeOtherNode", details=[{"text": "服务器正在维护中"}]),
            '[msg=Node.Recognition.Succeeded] [details={__ScenePrivateLoginMaintenance}]',
        ):
            self.assertIsNone(self.observe(line).failure_message)

    def test_successful_dialog_without_time_still_stops(self):
        result = self.observe(self.event("__ScenePrivateLoginMaintenance"))
        self.assertTrue(result.stop_process)
        self.assertEqual(result.failure_message, "MaaEnd 检测到服务器正在维护中")

    def test_expected_update_text_does_not_false_positive_while_ocr_dialog_stops(self):
        expected_only = '[param_.expected=["客户端版本过低","请通过启动器更新"]] [all=[]] [filtered=[]]'
        self.assertIsNone(self.observe(expected_only).failure_message)
        details = [{"name": "UpdateText", "detail": {
            "all": [{"text": "客户端版本过低，请通过启动器更新至最新版本"}]
        }}]
        result = self.observe(self.event("__ScenePrivateLoginUpdate", details=details))
        self.assertTrue(result.stop_process)
        self.assertIn("客户端更新", result.failure_message or "")
        print("更新弹窗回归：expected 不误报，OCR 命中更新弹窗立即停止")


if __name__ == "__main__":
    unittest.main()
