"""测试 PC 端只读本地版本探测、缓存脱敏与 ConfigSyncManager 磁盘重载/计划同步。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from autogame.agent.config_sync import ConfigSyncManager
from autogame.agent.local_versions import (
    CACHE_FILENAME,
    collect_local_versions,
    detect_arknights_local_version,
    detect_endfield_local_version,
    detect_hypergryph_launcher_local_version,
    detect_maa_resource_version,
)
from autogame.config_store import ConfigStore
from autogame.task_manager import TaskManager

try:
    from rich.console import Console
    from rich.panel import Panel
except ImportError:  # pragma: no cover
    Console = None  # type: ignore[assignment]
    Panel = None  # type: ignore[assignment]


def _print_preview(title: str, lines: list[str]) -> None:
    content = "\n".join(lines)
    if Console is not None and Panel is not None:
        Console(force_terminal=False, width=108).print(Panel(content, title=title, expand=False))
    else:
        print(f"=== {title} ===\n{content}\n")


class LocalVersionsAndSyncTests(unittest.TestCase):
    """覆盖本地版本探测、敏感信息零泄露、外部改盘自动重载与计划回写。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _create_maa_dir(
        self,
        *,
        client_type: str = "Official",
        adb_path: str = "adb",
        address: str = "127.0.0.1:16384",
        resource_version: str = "2026-12-19 18:30:00",
        activity_name: str = "辞岁行",
    ) -> Path:
        maa_dir = self.root / "MAA"
        (maa_dir / "config").mkdir(parents=True, exist_ok=True)
        (maa_dir / "resource").mkdir(parents=True, exist_ok=True)
        (maa_dir / "debug").mkdir(parents=True, exist_ok=True)
        (maa_dir / "config" / "gui.new.json").write_text(
            json.dumps(
                {
                    "Current": "Default",
                    "Configurations": {
                        "Default": {
                            "Gui": {
                                "RuntimeSettings": {"ClientType": client_type},
                                "ConnectSettings": {
                                    "AdbPath": adb_path,
                                    "Address": address,
                                },
                            }
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        if resource_version:
            (maa_dir / "resource" / "version.json").write_text(
                json.dumps(
                    {
                        "last_updated": resource_version,
                        "activity": {"name": activity_name},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        return maa_dir

    def test_detect_maa_resource_version(self) -> None:
        maa_dir = self._create_maa_dir()
        info = detect_maa_resource_version(maa_dir / "MAA.exe")
        self.assertEqual(info["version"], "2026-12-19 18:30:00")
        self.assertEqual(info["activity"], "辞岁行")
        self.assertEqual(info["label"], "辞岁行")
        self.assertEqual(info["source"], "version.json")

        # cache/resource/version.json 更新时优先取较新时间戳并生成 MAA 标签
        cache_res = maa_dir / "cache" / "resource"
        cache_res.mkdir(parents=True, exist_ok=True)
        (cache_res / "version.json").write_text(
            json.dumps(
                {
                    "activity": {"name": "未许之地·复刻", "time": 1797364800},
                    "gacha": {"pool": "跨年欢庆·中坚", "time": 1798056000},
                    "last_updated": "2026-12-23 20:25:03.000",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        newer = detect_maa_resource_version(maa_dir / "MAA.exe")
        self.assertEqual(newer["version"], "2026-12-23 20:25:03.000")
        self.assertEqual(newer["label"], "跨年欢庆·中坚#1224")
        self.assertEqual(newer["source"], "cache/resource/version.json")

        # 若 cache 文件时间戳反而比 resource/version.json 旧，则保留较新的 resource/version.json
        (cache_res / "version.json").write_text(
            json.dumps({"last_updated": "2026-12-10 08:00:00.000"}, ensure_ascii=False),
            encoding="utf-8",
        )
        older_cache = detect_maa_resource_version(maa_dir / "MAA.exe")
        self.assertEqual(older_cache["version"], "2026-12-19 18:30:00")
        self.assertEqual(older_cache["source"], "version.json")

    def test_detect_arknights_adb_port_gate_fallback_and_no_leak(self) -> None:
        secret_adb_addr = "127.0.0.1:55599"
        secret_adb_path = "adb"
        maa_dir = self._create_maa_dir(
            client_type="Bilibili",
            adb_path=secret_adb_path,
            address=secret_adb_addr,
        )
        adb_calls: list[tuple[str, str, str]] = []

        def fake_adb(adb_path: str, address: str, package_name: str) -> str:
            adb_calls.append((adb_path, address, package_name))
            return "Packages:\n  Package [com.hypergryph.arknights.bilibili]\n    versionName=2.4.81\n"

        # 1. 端口监听时调用 ADB，返回脱敏结果（不含 ConnectSettings / 地址）
        ak_adb = detect_arknights_local_version(
            maa_dir / "MAA.exe",
            adb_runner=fake_adb,
            port_checker=lambda host, port: True,
        )
        self.assertEqual(ak_adb, {"version": "2.4.81", "source": "adb"})
        self.assertEqual(adb_calls, [(secret_adb_path, secret_adb_addr, "com.hypergryph.arknights.bilibili")])
        self.assertNotIn(secret_adb_addr, json.dumps(ak_adb))

        # 2. 端口关闭时跳过 ADB，降级读取 debug/gui.log 尾部
        adb_calls.clear()
        (maa_dir / "debug" / "gui.log").write_text(
            "2026-12-19 12:00:00 | INFO | started clientVersion=2.4.80\n",
            encoding="utf-8",
        )
        ak_log = detect_arknights_local_version(
            maa_dir / "MAA.exe",
            adb_runner=fake_adb,
            port_checker=lambda host, port: False,
        )
        self.assertEqual(adb_calls, [])
        self.assertEqual(ak_log, {"version": "2.4.80", "source": "maa_log"})

        # 3. 无日志时回退本地缓存
        (maa_dir / "debug" / "gui.log").unlink()
        ak_cache = detect_arknights_local_version(
            maa_dir / "MAA.exe",
            cached={"arknights": {"version": "2.4.79"}},
            adb_runner=fake_adb,
            port_checker=lambda host, port: False,
        )
        self.assertEqual(ak_cache, {"version": "2.4.79", "source": "cache"})

    def test_detect_endfield_ini_json_and_process_path(self) -> None:
        game_dir = self.root / "Endfield"
        game_dir.mkdir(parents=True, exist_ok=True)
        maaend_exe = self.root / "MaaEnd" / "MaaEnd.exe"
        maaend_exe.parent.mkdir(parents=True, exist_ok=True)

        # 1. 标准 INI 格式 config.ini
        (game_dir / "config.ini").write_text("[General]\ngame_version=1.1.0\n", encoding="utf-8")
        ef_ini = detect_endfield_local_version(
            maaend_exe,
            process_paths_fn=lambda: [game_dir / "Endfield.exe"],
            registry_probe_fn=lambda: ([], ""),
        )
        self.assertEqual(ef_ini["version"], "1.1.0")
        self.assertEqual(ef_ini["source"], "config.ini")

        # 2. JSON 格式 config.ini
        (game_dir / "config.ini").write_text(json.dumps({"game_version": "1.1.2"}), encoding="utf-8")
        ef_ini_json = detect_endfield_local_version(
            maaend_exe,
            process_paths_fn=lambda: [game_dir / "Endfield.exe"],
            registry_probe_fn=lambda: ([], ""),
        )
        self.assertEqual(ef_ini_json["version"], "1.1.2")
        self.assertEqual(ef_ini_json["source"], "config.ini")

        # 3. 无 config.ini 时回退 version.json
        (game_dir / "config.ini").unlink()
        (game_dir / "version.json").write_text(json.dumps({"version": "1.1.5"}), encoding="utf-8")
        ef_json = detect_endfield_local_version(
            maaend_exe,
            process_paths_fn=lambda: [game_dir / "Endfield.exe"],
            registry_probe_fn=lambda: ([], ""),
        )
        self.assertEqual(ef_json["version"], "1.1.5")
        self.assertEqual(ef_json["source"], "version.json")

        # 4. U8Data/config/Launcher.meta
        (game_dir / "version.json").unlink()
        meta_dir = game_dir / "U8Data" / "config"
        meta_dir.mkdir(parents=True, exist_ok=True)
        (meta_dir / "Launcher.meta").write_text(json.dumps({"version": "1.7.2"}), encoding="utf-8")
        ef_meta = detect_endfield_local_version(
            maaend_exe,
            process_paths_fn=lambda: [game_dir / "Endfield.exe"],
            registry_probe_fn=lambda: ([], ""),
        )
        self.assertEqual(ef_meta["version"], "1.7.2")
        self.assertEqual(ef_meta["source"], "U8Data/config/Launcher.meta")

    def test_detect_endfield_from_launcher_exe_in_maaend_config(self) -> None:
        launcher_dir = self.root / "Hypergryph Launcher"
        game_dir = launcher_dir / "games" / "EndField Game"
        meta_dir = game_dir / "U8Data" / "config"
        meta_dir.mkdir(parents=True, exist_ok=True)
        (launcher_dir / "Launcher.exe").write_bytes(b"stub")
        (launcher_dir / "config.ini").write_text("[Launcher]\nversion=2.9.9\n", encoding="utf-8")
        (game_dir / "Endfield.exe").write_bytes(b"stub")
        (meta_dir / "Launcher.meta").write_text(json.dumps({"version": "1.7.2"}), encoding="utf-8")

        maaend_dir = self.root / "MaaEnd2"
        (maaend_dir / "config").mkdir(parents=True, exist_ok=True)
        (maaend_dir / "config" / "mxu-MaaEnd.json").write_text(
            json.dumps(
                {
                    "instances": [
                        {
                            "tasks": [
                                {
                                    "name": "LaunchGamePCLauncherExe",
                                    "values": {"LauncherExe": f'"{launcher_dir / "Launcher.exe"}"'},
                                }
                            ]
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        with (
            patch(
                "autogame.agent.local_versions._extract_paths_from_maaend_config",
                return_value=([], [launcher_dir]),
            ),
        ):
            ef_from_launcher = detect_endfield_local_version(
                maaend_dir / "MaaEnd.exe",
                process_paths_fn=lambda: [],
                registry_probe_fn=lambda: ([], ""),
            )
        self.assertEqual(ef_from_launcher["version"], "1.7.2")
        self.assertEqual(ef_from_launcher["source"], "U8Data/config/Launcher.meta")

        # 若游戏目录无版本文件但启动器 config/games.json 含有 endfield 子树版本，也能识别且不误读启动器自身版本
        (meta_dir / "Launcher.meta").unlink()
        (launcher_dir / "config").mkdir(parents=True, exist_ok=True)
        (launcher_dir / "config" / "games.json").write_text(
            json.dumps(
                {
                    "version": "2.9.9",
                    "endfield": {"version": "1.7.3"},
                }
            ),
            encoding="utf-8",
        )
        with (
            patch(
                "autogame.agent.local_versions._extract_paths_from_maaend_config",
                return_value=([], [launcher_dir]),
            ),
        ):
            ef_from_launcher_meta = detect_endfield_local_version(
                maaend_dir / "MaaEnd.exe",
                process_paths_fn=lambda: [],
                registry_probe_fn=lambda: ([], ""),
            )
        self.assertEqual(ef_from_launcher_meta["version"], "1.7.3")
        self.assertEqual(ef_from_launcher_meta["source"], "launcher:config/games.json")

    def test_endfield_skips_unity_engine_version_and_heals_cache(self) -> None:
        launcher_dir = self.root / "Hypergryph Launcher"
        game_dir = launcher_dir / "games" / "EndField Game"
        game_dir.mkdir(parents=True, exist_ok=True)
        (game_dir / "Endfield.exe").write_bytes(b"stub")
        (game_dir / "Endfield_Data").mkdir(parents=True, exist_ok=True)
        # app.info 若误含 Unity 版本号应被过滤
        (game_dir / "Endfield_Data" / "app.info").write_text("Hypergryph\nEndfield\n2021.3.34\n", encoding="utf-8")
        # 启动器目录中的通用 version 字段不应被误读为游戏版本
        (launcher_dir / "config.ini").write_text("[Launcher]\nversion=2.9.0\n", encoding="utf-8")
        maaend_exe = self.root / "MaaEnd" / "MaaEnd.exe"
        maaend_exe.parent.mkdir(parents=True, exist_ok=True)

        ef_empty = detect_endfield_local_version(
            maaend_exe,
            cached={"endfield": {"version": "2021.3.34", "source": "exe_version", "install_dir": str(game_dir)}},
            process_paths_fn=lambda: [game_dir / "Endfield.exe"],
            registry_probe_fn=lambda: ([], ""),
        )
        self.assertEqual(ef_empty, {})

        # 若启动器上两级 config.ini 提供显式 game_version 则正常识别
        (launcher_dir / "config.ini").write_text("[Launcher]\nversion=2.9.0\ngame_version=1.7.2\n", encoding="utf-8")
        ef_launcher = detect_endfield_local_version(
            maaend_exe,
            process_paths_fn=lambda: [game_dir / "Endfield.exe"],
            registry_probe_fn=lambda: ([], ""),
        )
        self.assertEqual(ef_launcher["version"], "1.7.2")
        self.assertEqual(ef_launcher["source"], "launcher:config.ini")

        # 缓存自愈：清理旧 exe_version / Unity 2021.3.34 脏版本号并保留 install_dir
        (launcher_dir / "config.ini").unlink()
        data_dir = self.root / "heal_data"
        data_dir.mkdir(parents=True, exist_ok=True)
        cache_file = data_dir / CACHE_FILENAME
        cache_file.write_text(
            json.dumps(
                {
                    "endfield": {
                        "version": "2021.3.34",
                        "source": "exe_version",
                        "install_dir": str(game_dir),
                    }
                }
            ),
            encoding="utf-8",
        )
        cfg_path = self.root / "heal_config.yaml"
        cfg_path.write_text(
            f"paths:\n  root: {self.root.as_posix()}\n",
            encoding="utf-8",
        )
        cfg = ConfigStore(cfg_path).load()
        # 指向 heal_data 测试自愈
        with (
            patch("autogame.config.AppPaths.data_dir", new_callable=lambda: property(lambda _self: data_dir)),
            patch("autogame.agent.local_versions.detect_endfield_local_version", return_value={}),
            patch("autogame.agent.local_versions.detect_arknights_local_version", return_value={}),
            patch("autogame.agent.local_versions.detect_maa_resource_version", return_value={}),
        ):
            res = collect_local_versions(cfg, allow_adb=False)
        self.assertEqual(res["endfield"], "")
        healed = json.loads(cache_file.read_text(encoding="utf-8"))
        self.assertEqual(healed["endfield"]["version"], "")
        self.assertEqual(healed["endfield"]["install_dir"], str(game_dir))

    def test_collect_local_versions_caches_and_config_sync_reloads_and_writes_schedule(self) -> None:
        secret_adb_addr = "127.0.0.1:44455"
        maa_dir = self._create_maa_dir(address=secret_adb_addr)
        game_dir = self.root / "Endfield"
        game_dir.mkdir(parents=True, exist_ok=True)
        (game_dir / "version.json").write_text(json.dumps({"version": "1.2.0"}), encoding="utf-8")

        config_path = self.root / "config.yaml"
        data_dir = self.root / "data"
        logs_dir = self.root / "logs"
        data_dir.mkdir(parents=True, exist_ok=True)
        logs_dir.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            "\n".join(
                [
                    "paths:",
                    f"  root: {self.root.as_posix()}",
                    "system:",
                    "  completion_action: none",
                    "tasks:",
                    "  maa:",
                    "    enabled: true",
                    f"    script_path: {(maa_dir / 'MAA.exe').as_posix()}",
                    "  maaend:",
                    "    enabled: true",
                    f"    script_path: {(self.root / 'MaaEnd' / 'MaaEnd.exe').as_posix()}",
                    "hub:",
                    "  enabled: true",
                    "  url: http://127.0.0.1:28864",
                    "  schedule_mode: nas",
                    "  lead_minutes: 5",
                    "  scheduled_times:",
                    "    - '07:00'",
                    "  scheduled_completion_action: sleep",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        store = ConfigStore(config_path)
        manager = TaskManager(store.load())

        with (
            patch(
                "autogame.agent.local_versions.detect_arknights_local_version",
                return_value={"version": "2.4.81", "source": "adb"},
            ),
            patch(
                "autogame.agent.local_versions.detect_endfield_local_version",
                return_value={"version": "1.2.0", "source": "version.json", "install_dir": str(game_dir)},
            ),
            patch(
                "autogame.agent.local_versions.detect_hypergryph_launcher_local_version",
                return_value={"version": "1.7.4.1704", "source": "launcher_exe", "install_dir": str(self.root / "Launcher")},
            ),
        ):
            versions = collect_local_versions(manager.config, allow_adb=True)

        self.assertEqual(
            versions,
            {
                "arknights": "2.4.81",
                "endfield": "1.2.0",
                "endfield_source": "version.json",
                "endfield_launcher": "1.7.4.1704",
                "endfield_launcher_source": "launcher_exe",
                "maa_resource": "2026-12-19 18:30:00",
                "maa_resource_label": "辞岁行",
            },
        )
        cache_file = data_dir / CACHE_FILENAME
        self.assertTrue(cache_file.is_file())
        cache_raw = cache_file.read_text(encoding="utf-8")
        self.assertNotIn(secret_adb_addr, cache_raw)
        self.assertNotIn("ConnectSettings", cache_raw)

        # 外部直接修改 config.yaml 后，collect_reported_state 在空闲时自动 reload
        updated_yaml = config_path.read_text(encoding="utf-8").replace(
            "completion_action: none", "completion_action: hibernate"
        )
        config_path.write_text(updated_yaml, encoding="utf-8")

        syncer = ConfigSyncManager(local_versions_fn=lambda _cfg: versions)
        reported = syncer.collect_reported_state(manager)
        self.assertEqual(
            reported["autogame_config"]["data"]["system"]["completion_action"],
            "hibernate",
        )
        self.assertEqual(reported["local_versions"], versions)

        # apply_autogame_patch 携带 hub 计划字段时应同步写入 data/schedule.json
        schedule_file = data_dir / "schedule.json"
        res = syncer.apply_autogame_patch(
            manager,
            {
                "patch": {
                    "hub": {
                        "schedule_mode": "nas",
                        "lead_minutes": 8,
                        "scheduled_times": ["20:30", "08:00"],
                        "scheduled_completion_action": "shutdown",
                    }
                }
            },
        )
        self.assertTrue(res["applied"])
        self.assertTrue(schedule_file.is_file())
        sched_data = json.loads(schedule_file.read_text(encoding="utf-8"))
        self.assertEqual(sched_data["times"], ["08:00", "20:30"])
        self.assertEqual(sched_data["lead_minutes"], 8)
        self.assertEqual(sched_data["scheduled_completion_action"], "shutdown")
        self.assertTrue(sched_data["enabled"])

        _print_preview(
            "PC 本地版本探测与配置同步预览",
            [
                f"明日方舟本地版本：{versions['arknights']}（已校验零 ADB 地址泄露）",
                f"终末地本地版本：{versions['endfield']}",
                f"MAA 资源版本：{versions['maa_resource']}",
                f"外部改盘重载：{reported['autogame_config']['data']['system']['completion_action']}",
                f"计划同步回写：{sched_data['times']} · 提前 {sched_data['lead_minutes']} 分钟 · {sched_data['scheduled_completion_action']}",
            ],
        )


    def test_detect_endfield_playerprefs_and_launcher_version(self) -> None:
        launcher_dir = self.root / "Hypergryph Launcher"
        game_dir = launcher_dir / "games" / "Arknights Endfield"
        game_dir.mkdir(parents=True, exist_ok=True)
        (launcher_dir / "Launcher.exe").write_bytes(b"stub")
        (launcher_dir / "1.7.4").mkdir(parents=True, exist_ok=True)

        maaend_exe = self.root / "MaaEnd" / "MaaEnd.exe"
        maaend_exe.parent.mkdir(parents=True, exist_ok=True)

        # 1. 无明文配置时兜底读取 Unity PlayerPrefs 标记
        ef_pp = detect_endfield_local_version(
            maaend_exe,
            cached={"endfield": {"install_dir": str(game_dir)}},
            process_paths_fn=lambda: [],
            registry_probe_fn=lambda: ([], ""),
            playerprefs_probe_fn=lambda: ("1.7.2", "registry:hg_warm_up_once"),
        )
        self.assertEqual(ef_pp["version"], "1.7.2")
        self.assertEqual(ef_pp["source"], "registry:hg_warm_up_once")
        self.assertEqual(ef_pp["install_dir"], str(game_dir))

        # 2. PlayerPrefs 若误为 Unity 引擎版本则忽略
        ef_unity = detect_endfield_local_version(
            maaend_exe,
            cached={"endfield": {"install_dir": str(game_dir)}},
            process_paths_fn=lambda: [],
            registry_probe_fn=lambda: ([], ""),
            playerprefs_probe_fn=lambda: ("2021.3.34", "registry:hg_warm_up_once"),
        )
        self.assertEqual(ef_unity, {})

        # 3. 优先读取 Launcher.exe PE 版本
        l_exe = detect_hypergryph_launcher_local_version(
            maaend_exe,
            cached={"endfield": {"install_dir": str(game_dir)}},
            registry_probe_fn=lambda: ([], ""),
            pe_version_fn=lambda _p: "1.7.4.1704",
        )
        self.assertEqual(l_exe["version"], "1.7.4.1704")
        self.assertEqual(l_exe["source"], "launcher_exe")
        self.assertEqual(l_exe["install_dir"], str(launcher_dir))

        # 4. PE 版本为空时兜底读取版本子目录
        l_dir = detect_hypergryph_launcher_local_version(
            maaend_exe,
            cached={"endfield": {"install_dir": str(game_dir)}},
            registry_probe_fn=lambda: ([], ""),
            pe_version_fn=lambda _p: "",
        )
        self.assertEqual(l_dir["version"], "1.7.4")
        self.assertEqual(l_dir["source"], "launcher_dir")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)
