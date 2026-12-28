"""测试 NAS 更新雷达（四方版本巡检、PRTS 降级、大版本提醒自动清除与 notify.log 业务预览）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from wol.hub_notify import HubNotifier, build_server_chan_url
from wol.service import WolService
from wol.store import WolStateStore
from wol.update_radar import (
    ARKNIGHTS_VERSION_URL_TEMPLATE,
    ENDFIELD_LAUNCHER_LATEST_URL_TEMPLATE,
    ENDFIELD_LATEST_URL_TEMPLATE,
    MAA_OTA_STABLE_URL,
    MAA_RESOURCE_FASTLY_URL,
    MAA_RESOURCE_JSDELIVR_URL,
    MAA_RESOURCE_PRIMARY_URL,
    MAA_RESOURCE_VERSION_URL,
    PRTS_CURRENT_ACTIVITY_URL,
    UpdateRadar,
    apply_github_proxy,
    format_maa_resource_label,
    parse_prts_activity_candidates,
)

try:
    from rich.console import Console
    from rich.panel import Panel
except ImportError:  # pragma: no cover
    Console = None  # type: ignore[assignment]
    Panel = None  # type: ignore[assignment]


BEIJING_TZ = timezone(timedelta(hours=8))


def _print_notify_log_preview(log_path: Path) -> None:
    content = log_path.read_text(encoding="utf-8").strip() if log_path.is_file() else "(empty)"
    if Console is not None and Panel is not None:
        Console(force_terminal=False, width=108).print(
            Panel(content, title="更新雷达 notify.log 业务输出预览", expand=False)
        )
    else:
        print(f"=== 更新雷达 notify.log 业务输出预览 ===\n{content}\n")


class UpdateRadarTests(unittest.TestCase):
    """全程 mock 外网与 Server 酱请求，严禁发出任何真实公网请求。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.current_now = datetime(2026, 12, 17, 19, 30, 0, tzinfo=BEIJING_TZ)

    def test_github_proxy_and_prts_parser(self) -> None:
        proxied = apply_github_proxy(MAA_RESOURCE_VERSION_URL, "https://ghproxy.net")
        self.assertEqual(proxied, f"https://ghproxy.net/{MAA_RESOURCE_VERSION_URL}")
        self.assertEqual(apply_github_proxy("https://ota.maa.plus/x.json", "https://ghproxy.net"), "https://ota.maa.plus/x.json")
        self.assertEqual(build_server_chan_url("SCT12345abc"), "https://sctapi.ftqq.com/SCT12345abc.send")
        self.assertEqual(build_server_chan_url("sctp9876tXYZ"), "https://9876.push.ft07.com/send/sctp9876tXYZ.send")

        activity, candidates = parse_prts_activity_candidates(
            {
                "parse": {
                    "title": "模板:当前活动",
                    "wikitext": {
                        "*": "| 活动名称 = 孤星复刻\n推荐刷图：DS-6、DS-7、DS-8，忽略 UTF-8 与 HTTP-1。"
                    },
                }
            }
        )
        self.assertEqual(activity, "孤星复刻")
        self.assertEqual([item["stage"] for item in candidates], ["DS-6", "DS-7", "DS-8"])
        self.assertEqual(candidates[0]["label"], "DS-6 · 孤星复刻")

    def test_four_sources_diff_dedup_prts_degradation_and_notify_log(self) -> None:
        # 严格禁止真实外发：默认测试配置关闭 server_chan_enabled，并注入 mock sender 监控调用次数
        pushed_calls: list[dict[str, Any]] = []
        requested_urls: list[tuple[str, str]] = []

        def fake_sender(url: str, payload: dict[str, Any], http_proxy: str, timeout: float) -> tuple[int, str]:
            pushed_calls.append({"url": url, "payload": payload, "proxy": http_proxy})
            return 200, '{"code":0}'

        upstream_state: dict[str, Any] = {
            "ak": {"clientVersion": "2.4.61", "resVersion": "26-12-01-10-00-00-aaaa"},
            "prts_ok": True,
            "prts": {
                "parse": {
                    "title": "模板:当前活动",
                    "wikitext": {"*": "活动名称 = 矢量突破\n关卡：DS-6 / DS-7 / DS-8"},
                }
            },
            "ef": {"version": "1.0.10", "pre_download": {}},
            "maa_res_primary_ok": True,
            "maa_res_primary": {"last_updated": "2026-12-17 12:00:00", "activity": {"name": "矢量突破"}},
            "maa_res_root": {"version": "2026-12-17 20:00:00", "details": "MaaResource 备用源活动适配"},
            "maa_ota": {"version": "v6.23.4", "details": "常规干员与基建数据更新"},
        }

        ak_url = ARKNIGHTS_VERSION_URL_TEMPLATE.format(channel="official")
        ef_url = ENDFIELD_LATEST_URL_TEMPLATE.format(channel="1", sub_channel="1")
        proxied_maa_primary = apply_github_proxy(MAA_RESOURCE_PRIMARY_URL, "https://ghproxy.net/")
        proxied_maa_root = apply_github_proxy(MAA_RESOURCE_VERSION_URL, "https://ghproxy.net/")

        def fake_getter(url: str, http_proxy: str, timeout: float) -> tuple[int, str]:
            requested_urls.append((url, http_proxy))
            if url == ak_url:
                return 200, json.dumps(upstream_state["ak"])
            if url == PRTS_CURRENT_ACTIVITY_URL:
                if not upstream_state["prts_ok"]:
                    raise RuntimeError("PRTS 503 Service Unavailable")
                return 200, json.dumps(upstream_state["prts"])
            if url == ef_url:
                return 200, json.dumps(upstream_state["ef"])
            if url in {proxied_maa_primary, MAA_RESOURCE_PRIMARY_URL}:
                if not upstream_state["maa_res_primary_ok"]:
                    raise RuntimeError("MaaResource primary 404")
                return 200, json.dumps(upstream_state["maa_res_primary"])
            if url in {MAA_RESOURCE_JSDELIVR_URL, MAA_RESOURCE_FASTLY_URL}:
                if not upstream_state["maa_res_primary_ok"]:
                    raise RuntimeError("jsDelivr 503")
                return 200, json.dumps(upstream_state["maa_res_primary"])
            if url in {proxied_maa_root, MAA_RESOURCE_VERSION_URL}:
                return 200, json.dumps(upstream_state["maa_res_root"])
            if url == MAA_OTA_STABLE_URL:
                return 200, json.dumps(upstream_state["maa_ota"])
            raise AssertionError(f"未预期的外网请求：{url}")

        store = WolStateStore(
            self.root / "wol-config.json",
            defaults={
                "server_chan_enabled": False,
                "server_chan_key": "SCT_FAKE_DO_NOT_SEND",
                "http_proxy": "http://127.0.0.1:7890",
                "github_proxy_prefix": "https://ghproxy.net/",
                "arknights_channel": "official",
                "endfield_channel": "1",
                "endfield_sub_channel": "1",
            },
        )
        notifier = HubNotifier(
            self.root / "notify.log",
            settings_provider=lambda: {
                "server_chan_enabled": bool(store.read()["server_chan_enabled"]),
                "server_chan_key": str(store.read()["server_chan_key"]),
                "http_proxy": str(store.read()["http_proxy"]),
            },
            now_fn=lambda: self.current_now,
            http_sender=fake_sender,
        )
        service = WolService(
            store,
            notifier=notifier,
            radar=UpdateRadar(
                self.root / "update-radar.json",
                notifier=notifier,
                settings_provider=lambda: {
                    "arknights_channel": store.read()["arknights_channel"],
                    "endfield_channel": store.read()["endfield_channel"],
                    "endfield_sub_channel": store.read()["endfield_sub_channel"],
                    "http_proxy": store.read()["http_proxy"],
                    "github_proxy_prefix": store.read()["github_proxy_prefix"],
                },
                now_fn=lambda: self.current_now,
                http_getter=fake_getter,
            ),
            now_fn=lambda: self.current_now,
            tz_name="Asia/Shanghai",
            auto_radar=False,
        )
        # 模拟 PC 本地版本已上报（双游戏 + MAA 资源），同时 MAA 今日已经成功 1 次（用于验证基线防误清）
        service.handle_agent_heartbeat(
            {
                "agent_id": "pc-radar",
                "tool_versions": {"maa": "v6.23.4", "maaend": "v1.0.0"},
                "local_versions": {
                    "arknights": "2.4.61",
                    "endfield": "1.0.10",
                    "maa_resource": "2026-12-17 12:00:00",
                },
                "tasks": [
                    {"name": "maa", "state": "succeeded", "today_success_count": 1},
                    {"name": "maaend", "state": "idle", "today_success_count": 0},
                ],
            }
        )

        # 第 1 轮：基线采样，不产生大版本误报，记录 PRTS 活动候选，且 targets 不包含 maaend
        snap1 = service.check_updates_now()
        self.assertEqual(set(snap1["targets"].keys()), {"arknights", "endfield", "maa_resource"})
        self.assertEqual(snap1["pending_major_updates"], {})
        self.assertEqual(snap1["targets"]["maa_resource"]["summary"], "适配活动：矢量突破")
        self.assertFalse(snap1["targets"]["maa_resource"]["has_update"])
        self.assertEqual([c["stage"] for c in snap1["activity_candidates"]], ["DS-6", "DS-7", "DS-8"])
        self.assertTrue(any(url == proxied_maa_primary and proxy == "http://127.0.0.1:7890" for url, proxy in requested_urls))

        # 第 2 轮：明日方舟仅 resVersion 热更 + 终末地开放预下载 -> 不置位 pending_major_updates
        self.current_now += timedelta(minutes=30)
        upstream_state["ak"]["resVersion"] = "26-12-17-12-00-00-bbbb"
        upstream_state["ef"]["pre_download"] = {"version": "1.1.0"}
        snap2 = service.check_updates_now()
        self.assertEqual(snap2["pending_major_updates"], {})
        self.assertEqual(snap2["targets"]["arknights"]["status"], "hot_update")
        self.assertEqual(snap2["targets"]["endfield"]["pre_download_version"], "1.1.0")
        self.assertEqual(len(pushed_calls), 0, "server_chan_enabled=False 时绝不能触发 Server 酱推送")

        # 第 3 轮：明日方舟 clientVersion 大版本强更 + PRTS 故障静默降级 + 终末地大版本更新 + MAA 主源失败回退 root version.json
        self.current_now += timedelta(minutes=30)
        upstream_state["ak"]["clientVersion"] = "2.5.01"
        upstream_state["prts_ok"] = False
        upstream_state["ef"]["version"] = "1.1.0"
        upstream_state["maa_res_primary_ok"] = False
        snap3 = service.check_updates_now()

        self.assertIn("arknights", snap3["pending_major_updates"])
        self.assertIn("endfield", snap3["pending_major_updates"])
        # PRTS 故障时保留既有候选，且不影响明日方舟版本检测
        self.assertEqual([c["stage"] for c in snap3["activity_candidates"]], ["DS-6", "DS-7", "DS-8"])
        self.assertEqual(snap3["targets"]["maa_resource"]["latest_version"], "2026-12-17 20:00:00")
        self.assertTrue(snap3["targets"]["maa_resource"]["has_update"])
        self.assertEqual(len(pushed_calls), 0)

        # 验证确认 maa_resource 后不会在旧本地版本再次上报时反复弹窗
        service.ack_update({"target": "maa_resource"})
        service.handle_agent_heartbeat(
            {"agent_id": "pc-radar", "local_versions": {"maa_resource": "2026-12-17 12:00:00"}}
        )
        self.assertFalse(service.get_updates()["targets"]["maa_resource"]["has_update"])

        # 第 4 轮：重复巡检相同版本应去重，不再追加重复事件
        self.current_now += timedelta(minutes=30)
        snap4 = service.check_updates_now()
        self.assertEqual(snap4["new_events"], [])

        # 第 5 步：测试开启 server_chan_enabled=True 时走 mock Server 酱推送（仍零真实请求）
        service.update_config({"server_chan_enabled": True})
        self.current_now += timedelta(minutes=30)
        upstream_state["ak"]["resVersion"] = "26-12-17-21-00-00-cccc"
        service.check_updates_now()
        self.assertEqual(len(pushed_calls), 1)
        self.assertEqual(pushed_calls[0]["url"], "https://sctapi.ftqq.com/SCT_FAKE_DO_NOT_SEND.send")

        # 第 6 步：验证 pending_major_updates 清除逻辑
        # 6a. 旧基线 count=1 再次心跳不应误清 arknights
        service.handle_agent_heartbeat(
            {"agent_id": "pc-radar", "tasks": [{"name": "maa", "state": "succeeded", "today_success_count": 1}]}
        )
        self.assertIn("arknights", service.get_updates()["pending_major_updates"])

        # 6b. 手动 /api/updates/ack 清除 arknights
        self.current_now += timedelta(minutes=5)
        acked = service.ack_update({"target": "arknights"})
        self.assertNotIn("arknights", acked["pending_major_updates"])
        self.assertFalse(acked["targets"]["arknights"]["major_pending"])

        # 6c. 终末地任务新成功上报（today_success_count 0 -> 1）自动清除 endfield
        self.current_now += timedelta(minutes=5)
        service.handle_agent_heartbeat(
            {"agent_id": "pc-radar", "tasks": [{"name": "maaend", "state": "succeeded", "today_success_count": 1}]}
        )
        final_updates = service.get_updates()
        self.assertEqual(final_updates["pending_major_updates"], {})
        self.assertFalse(final_updates["targets"]["endfield"]["major_pending"])
        self.assertTrue(len(final_updates["notify_log_tail"]) > 0)

        # 按 AGENT.md 规范打印 notify.log 业务输出预览
        _print_notify_log_preview(self.root / "notify.log")

    def test_space_separated_last_success_at_clears_iso_detected_major_update(self) -> None:
        store = WolStateStore(self.root / "ts-config.json", defaults={"server_chan_enabled": False})
        notifier = HubNotifier(
            self.root / "ts-notify.log",
            settings_provider=lambda: {"server_chan_enabled": False, "server_chan_key": "", "http_proxy": ""},
            now_fn=lambda: self.current_now,
        )
        radar = UpdateRadar(
            self.root / "ts-radar.json",
            notifier=notifier,
            settings_provider=lambda: {},
            now_fn=lambda: self.current_now,
        )
        radar._state["pending_major_updates"]["arknights"] = {
            "target": "arknights",
            "task_name": "maa",
            "display_name": "明日方舟",
            "old_version": "2.4.61",
            "new_version": "2.5.01",
            "detected_at": "2026-12-17T20:30:00+08:00",
            "summary": "客户端大版本更新",
            "baseline_success_count": 1,
            "baseline_date": "2026-12-17",
        }
        radar._state["targets"]["arknights"]["major_pending"] = True

        # 同一天早于 detected_at 的空格分隔时间戳不应清除提醒
        cleared_early = radar.clear_major_update_on_task_success(
            [
                {
                    "name": "maa",
                    "state": "succeeded",
                    "today_success_count": 1,
                    "last_success_at": "2026-12-17 20:00:00",
                }
            ],
            now=datetime(2026, 12, 17, 20, 35, 0, tzinfo=BEIJING_TZ),
        )
        self.assertEqual(cleared_early, [])
        self.assertIn("arknights", radar.get_summary()["pending_major_updates"])

        # 同一天晚于 detected_at 的空格分隔时间戳应正确解析并自动清除提醒
        cleared_later = radar.clear_major_update_on_task_success(
            [
                {
                    "name": "maa",
                    "state": "succeeded",
                    "today_success_count": 1,
                    "last_success_at": "2026-12-17 21:00:00",
                }
            ],
            now=datetime(2026, 12, 17, 21, 1, 0, tzinfo=BEIJING_TZ),
        )
        self.assertEqual(cleared_later, ["arknights"])
        self.assertEqual(radar.get_summary()["pending_major_updates"], {})
        self.assertFalse(radar.get_summary()["targets"]["arknights"]["major_pending"])

    def test_endfield_unity_engine_version_sanitized_on_load_and_sync(self) -> None:
        radar_path = self.root / "dirty-radar.json"
        radar_path.write_text(
            json.dumps(
                {
                    "targets": {
                        "endfield": {
                            "target": "endfield",
                            "name": "明日方舟：终末地",
                            "latest_version": "1.7.2",
                            "local_version": "2021.3.34",
                            "major_pending": True,
                            "has_update": True,
                            "status": "major_update",
                            "summary": "本地 2021.3.34 → 线上 1.7.2",
                        }
                    },
                    "pending_major_updates": {
                        "endfield": {
                            "target": "endfield",
                            "task_name": "maaend",
                            "display_name": "明日方舟：终末地",
                            "old_version": "2021.3.34",
                            "new_version": "1.7.2",
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        notifier = HubNotifier(
            self.root / "dirty-notify.log",
            settings_provider=lambda: {"server_chan_enabled": False, "server_chan_key": "", "http_proxy": ""},
            now_fn=lambda: self.current_now,
        )
        radar = UpdateRadar(
            radar_path,
            notifier=notifier,
            settings_provider=lambda: {"endfield_channel": "1", "endfield_sub_channel": "1"},
            now_fn=lambda: self.current_now,
            http_getter=lambda _u, _p, _t: (200, json.dumps({"version": "1.7.2", "pre_download": {}})),
        )
        summary = radar.get_summary()
        self.assertEqual(summary["targets"]["endfield"]["local_version"], "")
        self.assertEqual(summary["pending_major_updates"], {})
        self.assertEqual(summary["targets"]["endfield"]["status"], "ok")
        self.assertFalse(summary["targets"]["endfield"]["major_pending"])
        self.assertEqual(summary["targets"]["endfield"]["summary"], "")

        # 再次同步 Unity 引擎版本号应被过滤，不产生误报
        radar.sync_local_versions({"endfield": "2021.3.34f5"})
        after_sync = radar.get_summary()
        self.assertEqual(after_sync["targets"]["endfield"]["local_version"], "")
        self.assertEqual(after_sync["pending_major_updates"], {})
        self.assertEqual(after_sync["targets"]["endfield"]["status"], "ok")

        # 正常巡检无预下载时 summary 保持为空，避免重复显示当前版本
        checked = radar.check_now()
        self.assertEqual(checked["targets"]["endfield"]["summary"], "")

    def test_maa_resource_label_and_jsdelivr_fallback(self) -> None:
        sample = {
            "activity": {"name": "未许之地·复刻", "time": 1797364800},
            "gacha": {"pool": "跨年欢庆·中坚", "time": 1798056000},
            "last_updated": "2026-12-23 20:25:03.000",
        }
        self.assertEqual(format_maa_resource_label(sample), "跨年欢庆·中坚#1224")

        def fake_getter(url: str, _proxy: str, _timeout: float) -> tuple[int, str]:
            if url == MAA_RESOURCE_PRIMARY_URL:
                raise RuntimeError("HTTP 503: Backend.max_conn reached")
            if url == MAA_RESOURCE_JSDELIVR_URL:
                return 200, json.dumps(sample)
            if url.startswith("https://ak-conf.hypergryph.com/"):
                return 200, json.dumps({"clientVersion": "2.8.01", "resVersion": "26-12-23-16-37-55-81331393"})
            if url.startswith("https://launcher.hypergryph.com/"):
                return 200, json.dumps({"version": "1.7.2", "pre_download": {}})
            raise AssertionError(f"未预期请求：{url}")

        notifier = HubNotifier(
            self.root / "maa-notify.log",
            settings_provider=lambda: {"server_chan_enabled": False, "server_chan_key": "", "http_proxy": ""},
            now_fn=lambda: self.current_now,
        )
        radar = UpdateRadar(
            self.root / "maa-radar.json",
            notifier=notifier,
            settings_provider=lambda: {"arknights_channel": "official", "endfield_channel": "1", "endfield_sub_channel": "1"},
            now_fn=lambda: self.current_now,
            http_getter=fake_getter,
        )
        radar.sync_local_versions(
            {
                "maa_resource": "2026-12-18 13:01:48.000",
                "maa_resource_label": "未许之地·复刻#1216",
            }
        )
        checked = radar.check_now()
        card = checked["targets"]["maa_resource"]
        self.assertEqual(card["source"], "MaaResource(jsDelivr)")
        self.assertEqual(card["display_version"], "跨年欢庆·中坚#1224")
        self.assertEqual(card["local_display_version"], "未许之地·复刻#1216")
        self.assertEqual(card["latest_version"], "2026-12-23 20:25:03.000")
        self.assertEqual(card["error"], "")
        self.assertTrue(card["has_update"])

        # 上报新本地版本但未附带标签时，应清空旧 local_display_version 避免残留
        radar.sync_local_versions({"maa_resource": "2026-12-23 20:25:03.000"})
        updated_card = radar.get_summary()["targets"]["maa_resource"]
        self.assertEqual(updated_card["local_display_version"], "")
        self.assertFalse(updated_card["has_update"])

    def test_maa_resource_same_label_different_timestamp_suppresses_server_chan_and_update(self) -> None:
        pushed_calls: list[dict[str, Any]] = []
        upstream_res: dict[str, Any] = {
            "activity": {"name": "未许之地·复刻", "time": 1797364800},
            "gacha": {"pool": "跨年欢庆·中坚", "time": 1798056000},
            "last_updated": "2026-12-23 20:25:03.000",
        }

        def fake_sender(url: str, payload: dict[str, Any], _proxy: str, _timeout: float) -> tuple[int, str]:
            pushed_calls.append({"url": url, "payload": payload})
            return 200, '{"code":0}'

        def fake_getter(url: str, _proxy: str, _timeout: float) -> tuple[int, str]:
            if url == MAA_RESOURCE_PRIMARY_URL:
                return 200, json.dumps(upstream_res)
            if url.startswith("https://ak-conf.hypergryph.com/"):
                return 200, json.dumps({"clientVersion": "2.8.01", "resVersion": "26-12-23"})
            if url.startswith("https://launcher.hypergryph.com/"):
                return 200, json.dumps({"version": "1.7.2", "pre_download": {}})
            raise AssertionError(f"未预期请求：{url}")

        notifier = HubNotifier(
            self.root / "dedup-notify.log",
            settings_provider=lambda: {
                "server_chan_enabled": True,
                "server_chan_key": "SCT_FAKE_DO_NOT_SEND",
                "http_proxy": "",
            },
            now_fn=lambda: self.current_now,
            http_sender=fake_sender,
        )
        radar = UpdateRadar(
            self.root / "dedup-radar.json",
            notifier=notifier,
            settings_provider=lambda: {"arknights_channel": "official", "endfield_channel": "1", "endfield_sub_channel": "1"},
            now_fn=lambda: self.current_now,
            http_getter=fake_getter,
        )
        radar.sync_local_versions(
            {
                "maa_resource": "2026-12-23 20:25:03.000",
                "maa_resource_label": "跨年欢庆·中坚#1224",
            }
        )

        # 第 1 轮建立基线
        snap1 = radar.check_now()
        self.assertEqual(snap1["targets"]["maa_resource"]["status"], "ok")
        self.assertFalse(snap1["targets"]["maa_resource"]["has_update"])
        self.assertEqual(len(pushed_calls), 0)

        # 第 2、3 轮仅 last_updated 时间戳更新，标签仍为 跨年欢庆·中坚#1224 -> 绝不推送 Server 酱，也不标有新版本
        upstream_res["last_updated"] = "2026-12-25 20:06:01.000"
        snap2 = radar.check_now()
        upstream_res["last_updated"] = "2026-12-27 20:27:12.000"
        snap3 = radar.check_now()
        self.assertEqual(len(pushed_calls), 0)
        self.assertEqual(snap2["new_events"], [])
        self.assertEqual(snap3["new_events"], [])
        self.assertFalse(snap3["targets"]["maa_resource"]["has_update"])
        self.assertEqual(snap3["targets"]["maa_resource"]["status"], "ok")

        # 第 4 轮标签真正变化为新活动/卡池 -> 正常推送一次并标为 update_available
        upstream_res["gacha"] = {"pool": "新春欢庆", "time": 1798747200}
        upstream_res["last_updated"] = "2027-01-01 04:00:00.000"
        snap4 = radar.check_now()
        self.assertEqual(len(pushed_calls), 1)
        self.assertEqual(snap4["targets"]["maa_resource"]["display_version"], "新春欢庆#0101")
        self.assertTrue(snap4["targets"]["maa_resource"]["has_update"])
        self.assertEqual(snap4["targets"]["maa_resource"]["status"], "update_available")

        # 确认新标签后，即使时间戳变化也不再标为有新版本
        radar.ack_major_update("maa_resource")
        upstream_res["last_updated"] = "2027-01-01 08:00:00.000"
        snap5 = radar.check_now()
        self.assertFalse(snap5["targets"]["maa_resource"]["has_update"])
        self.assertEqual(len(pushed_calls), 1)

    def test_endfield_launcher_and_client_version_observation(self) -> None:
        ef_game_url = ENDFIELD_LATEST_URL_TEMPLATE.format(channel="1", sub_channel="1")
        ef_launcher_url = ENDFIELD_LAUNCHER_LATEST_URL_TEMPLATE.format(channel="1", sub_channel="1")

        def fake_getter(url: str, _proxy: str, _timeout: float) -> tuple[int, str]:
            if url.startswith("https://ak-conf.hypergryph.com/"):
                return 200, json.dumps({"clientVersion": "2.8.01", "resVersion": "26-12-23"})
            if url == ef_game_url:
                return 200, json.dumps(
                    {
                        "version": "1.7.2",
                        "client_version": "1.7.2",
                        "pre_patch": {"version": "1.8.0"},
                    }
                )
            if url == ef_launcher_url:
                return 200, json.dumps(
                    {
                        "version": "1.7.4",
                        "zip_package_url": "https://launcher-sign.hycdn.cn/abYeZZ16BPluCFyT/HypergryphLauncher_v1.7.4.1711_1_1_official.zip",
                    }
                )
            if "MaaResource" in url:
                return 200, json.dumps({"last_updated": "2026-12-23 20:25:03.000"})
            raise AssertionError(f"未预期请求：{url}")

        notifier = HubNotifier(
            self.root / "ef-obs-notify.log",
            settings_provider=lambda: {"server_chan_enabled": False, "server_chan_key": "", "http_proxy": ""},
            now_fn=lambda: self.current_now,
        )
        radar = UpdateRadar(
            self.root / "ef-obs-radar.json",
            notifier=notifier,
            settings_provider=lambda: {"arknights_channel": "official", "endfield_channel": "1", "endfield_sub_channel": "1"},
            now_fn=lambda: self.current_now,
            http_getter=fake_getter,
        )
        radar.sync_local_versions(
            {
                "endfield": "1.7.2",
                "endfield_source": "registry:hg_warm_up_once",
                "endfield_launcher": "1.7.4.1704",
                "endfield_launcher_source": "launcher_exe",
            }
        )
        checked = radar.check_now()
        card = checked["targets"]["endfield"]
        self.assertEqual(card["latest_version"], "1.7.2")
        self.assertEqual(card["client_version"], "1.7.2")
        self.assertEqual(card["pre_patch_version"], "1.8.0")
        self.assertEqual(card["pre_download_version"], "1.8.0")
        self.assertEqual(card["local_version"], "1.7.2")
        self.assertEqual(card["local_source"], "registry:hg_warm_up_once")
        self.assertEqual(card["launcher_latest_version"], "1.7.4")
        self.assertEqual(card["launcher_latest_build"], "1.7.4.1711")
        self.assertEqual(card["launcher_local_version"], "1.7.4.1704")
        self.assertEqual(card["launcher_local_source"], "launcher_exe")
        # 启动器构建号不同不得误触发游戏 major_pending
        self.assertFalse(card["major_pending"])
        self.assertEqual(card["status"], "ok")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)
