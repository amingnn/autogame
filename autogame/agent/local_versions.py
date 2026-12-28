"""PC 端本地游戏（明日方舟 / 终末地）与 MAA 资源版本只读自动探测与持久化缓存。

严格遵循安全边界：
- 只做只读探测，绝不启动模拟器、游戏或任何修改操作；
- 仅在本机读取 MAA ConnectSettings 用于探测运行中的模拟器，绝不写入缓存或返回值；
- 单项探测失败时静默降级并保留缓存，绝不阻断 Agent 心跳上报。
"""

from __future__ import annotations

import configparser
import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from autogame.config import Config
from autogame.runtime.process import find_processes
from autogame.tasks.maa_config import resolve_maa_config_path
from autogame.tasks.maaend_config import load_jsonc_file, resolve_maaend_config_path


CACHE_FILENAME = "local-versions.json"
_MAX_LOG_TAIL_BYTES = 512 * 1024
_MAX_CONFIG_FILE_BYTES = 2 * 1024 * 1024

_VERSION_NAME_PATTERN = re.compile(r"versionName=([0-9]+(?:\.[0-9]+)+[^\s]*)")
_LOG_VERSION_PATTERNS = (
    re.compile(r"versionName[=:\s]+([0-9]+(?:\.[0-9]+)+[^\s,;\"']*)"),
    re.compile(r"clientVersion[\"'\s:=]+([0-9]+(?:\.[0-9]+)+[^\s,;\"']*)"),
)
_SEMVER_EXTRACT_PATTERN = re.compile(r"([0-9]+(?:\.[0-9]+){1,3})")
_UNITY_ENGINE_VERSION_PATTERN = re.compile(r"^20\d{2}\.\d+")
_HOST_PORT_PATTERN = re.compile(r"^([A-Za-z0-9._-]+):(\d{1,5})$")
_ENDFIELD_EXE_PATH_PATTERN = re.compile(
    r"([A-Za-z]:[\\/][^\"'\r\n]*?Endfield\.exe)", re.IGNORECASE
)
_LAUNCHER_EXE_PATH_PATTERN = re.compile(
    r"([A-Za-z]:[\\/][^\"'\r\n]*?(?:Launcher|HGLauncher|Games)\.exe)", re.IGNORECASE
)
_LAUNCHER_VERSION_DIR_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:\.\d+)?$")
_PLAYERPREFS_WARMUP_KEY_PATTERN = re.compile(r"^hg_warm_up_once(?:_h\d+)?$", re.IGNORECASE)
_BEIJING_TZ = timezone(timedelta(hours=8))


def _is_unity_engine_version(version: str) -> bool:
    """识别形如 2021.3.34 的 Unity 引擎版本号，避免误当成游戏客户端版本。"""

    return bool(_UNITY_ENGINE_VERSION_PATTERN.match(str(version or "").strip()))


def _utc_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


def _load_cache(cache_path: Path) -> dict[str, Any]:
    if not cache_path.is_file():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache_path: Path, data: dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = cache_path.with_name(cache_path.name + ".tmp")
        temp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, cache_path)
    except OSError:
        pass


def _resolve_root_from_script(script_path: str | Path | None) -> Path | None:
    if script_path is None:
        return None
    raw = str(script_path).strip()
    if not raw:
        return None
    path = Path(raw)
    if path.is_dir():
        return path
    if path.suffix.lower() == ".json":
        return path.parent.parent if path.parent.name.lower() == "config" else path.parent
    return path.parent


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_CONFIG_FILE_BYTES:
            return None
        parsed = json.loads(path.read_text(encoding="utf-8-sig"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _parse_unix_timestamp(raw: Any) -> float | None:
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    if val > 1e11:
        val /= 1000.0
    return val


def format_maa_resource_label(data: Mapping[str, Any]) -> str:
    """按 MAA 客户端规则生成资源可读标签（如 跨年欢庆·中坚#1224）。"""

    if not isinstance(data, Mapping):
        return ""
    candidates: list[tuple[int, float, str]] = []
    activity_info = data.get("activity")
    if isinstance(activity_info, Mapping):
        act_name = str(activity_info.get("name") or "").strip()
        if act_name:
            candidates.append((0, _parse_unix_timestamp(activity_info.get("time")) or 0.0, act_name))
    gacha_info = data.get("gacha")
    if isinstance(gacha_info, Mapping):
        pool_name = str(gacha_info.get("pool") or gacha_info.get("name") or "").strip()
        if pool_name:
            candidates.append((1, _parse_unix_timestamp(gacha_info.get("time")) or 0.0, pool_name))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: (item[1], -item[0]), reverse=True)
    _, ts, label = candidates[0]
    if ts > 0:
        try:
            dt = datetime.fromtimestamp(ts, tz=_BEIJING_TZ)
            return f"{label}#{dt.strftime('%m%d')}"
        except (OSError, OverflowError, ValueError):
            pass
    return label


def _parse_resource_timestamp(raw: str) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_BEIJING_TZ)
    return parsed.astimezone(_BEIJING_TZ)


def detect_maa_resource_version(maa_script_path: str | Path | None) -> dict[str, str]:
    """从 MAA 本地 cache / resource 目录的 version.json 读取最新资源版本与可读标签。"""

    root = _resolve_root_from_script(maa_script_path)
    if root is None:
        return {}
    candidates = (
        (root / "cache" / "resource" / "version.json", "cache/resource/version.json"),
        (root / "cache" / "version.json", "cache/version.json"),
        (root / "resource" / "version.json", "version.json"),
        (root / "version.json", "version.json"),
    )
    best: tuple[int, float, int, dict[str, str]] | None = None
    for priority_idx, (path, source_name) in enumerate(candidates):
        data = _read_json_safe(path)
        if not data:
            continue
        ver = str(
            data.get("last_updated")
            or data.get("resource_version")
            or data.get("version")
            or data.get("date")
            or ""
        ).strip()
        if not ver:
            continue
        result: dict[str, str] = {"version": ver, "source": source_name}
        label = format_maa_resource_label(data)
        if label:
            result["label"] = label
        activity = data.get("activity")
        if isinstance(activity, dict) and activity.get("name"):
            result["activity"] = str(activity["name"]).strip()
        dt = _parse_resource_timestamp(ver)
        sort_key = (1 if dt is not None else 0, dt.timestamp() if dt is not None else 0.0, -priority_idx)
        if best is None or sort_key > best[:3]:
            best = (*sort_key, result)
    return best[3] if best is not None else {}


def _is_tcp_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _default_adb_runner(
    adb_path: str,
    address: str,
    package_name: str,
    timeout: float = 3.0,
) -> str:
    cmd = [adb_path, "-s", address, "shell", "dumpsys", "package", package_name]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    completed = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creationflags,
        check=False,
    )
    return completed.stdout or ""


def _scan_maa_logs_for_arknights_version(root: Path) -> str:
    log_paths = (
        root / "debug" / "gui.log",
        root / "debug" / "asst.log",
    )
    for path in log_paths:
        try:
            if not path.is_file():
                continue
            size = path.stat().st_size
            with path.open("rb") as handle:
                if size > _MAX_LOG_TAIL_BYTES:
                    handle.seek(size - _MAX_LOG_TAIL_BYTES)
                chunk = handle.read()
        except OSError:
            continue
        text = chunk.decode("utf-8", errors="replace")
        for line in reversed(text.splitlines()):
            for pattern in _LOG_VERSION_PATTERNS:
                match = pattern.search(line)
                if match:
                    return match.group(1).strip()
    return ""


def detect_arknights_local_version(
    maa_script_path: str | Path | None,
    *,
    cached: Mapping[str, Any] | None = None,
    allow_adb: bool = True,
    adb_runner: Callable[[str, str, str], str] | None = None,
    port_checker: Callable[[str, int], bool] | None = None,
) -> dict[str, str]:
    """探测明日方舟本地客户端版本（仅本机读取 ADB 配置且仅在模拟器端口监听时调用 ADB）。"""

    cached_ak = cached.get("arknights") if isinstance(cached, Mapping) else None
    fallback_ver = (
        str(cached_ak.get("version") or "").strip()
        if isinstance(cached_ak, Mapping)
        else ""
    )

    config_path = resolve_maa_config_path(maa_script_path)
    root = _resolve_root_from_script(maa_script_path)
    client_type = "Official"
    adb_path = ""
    address = ""

    if config_path is not None and config_path.is_file():
        data = _read_json_safe(config_path)
        if data:
            current_name = str(data.get("Current") or "").strip()
            configs = data.get("Configurations")
            active_cfg = configs.get(current_name) if isinstance(configs, dict) else None
            if not isinstance(active_cfg, dict) and isinstance(configs, dict) and configs:
                active_cfg = next(iter(configs.values()))
            if isinstance(active_cfg, dict):
                gui_node = active_cfg.get("Gui")
                if isinstance(gui_node, dict):
                    runtime = gui_node.get("RuntimeSettings")
                    if isinstance(runtime, dict):
                        client_type = str(runtime.get("ClientType") or "Official").strip()
                    connect = gui_node.get("ConnectSettings")
                    if isinstance(connect, dict):
                        adb_path = str(connect.get("AdbPath") or "").strip()
                        address = str(connect.get("Address") or "").strip()

    package_name = (
        "com.hypergryph.arknights.bilibili"
        if client_type.lower() == "bilibili"
        else "com.hypergryph.arknights"
    )

    # 1. 模拟器当前在线时通过 ADB 只读查询 versionName（严禁把 adb_path/address 写入返回或缓存）
    if allow_adb and address:
        match_addr = _HOST_PORT_PATTERN.match(address)
        if match_addr:
            host, port_str = match_addr.groups()
            port = int(port_str)
            checker = port_checker or _is_tcp_port_open
            if 1 <= port <= 65535 and checker(host, port):
                effective_adb = adb_path or "adb"
                if effective_adb == "adb" or Path(effective_adb).is_file():
                    runner = adb_runner or _default_adb_runner
                    try:
                        output = runner(effective_adb, address, package_name)
                        ver_match = _VERSION_NAME_PATTERN.search(output or "")
                        if ver_match:
                            return {"version": ver_match.group(1).strip(), "source": "adb"}
                    except Exception:
                        pass

    # 2. 从 MAA 日志尾部匹配历史记录的版本号
    if root is not None:
        log_ver = _scan_maa_logs_for_arknights_version(root)
        if log_ver:
            return {"version": log_ver, "source": "maa_log"}

    # 3. 回退到本地缓存（绝不包含 ADB 地址等敏感信息）
    if fallback_ver:
        return {"version": fallback_ver, "source": "cache"}
    return {}


def _extract_version_from_ini(path: Path, *, allow_generic_version: bool = True) -> str:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_CONFIG_FILE_BYTES:
            return ""
        text = path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError:
        return ""
    if not text:
        return ""
    # 部分新版本启动器 config.ini 实际内容为 JSON
    if text.startswith("{"):
        return _extract_version_from_json_text(text, allow_generic_version=allow_generic_version)
    keys = (
        ("game_version", "client_version", "pkg_version", "version")
        if allow_generic_version
        else ("game_version", "client_version", "pkg_version")
    )
    parser = configparser.ConfigParser()
    try:
        parser.read_string(text)
        for section in parser.sections():
            for key in keys:
                if parser.has_option(section, key):
                    val = parser.get(section, key).strip().strip('"').strip("'")
                    if val and not _is_unity_engine_version(val):
                        return val
    except configparser.Error:
        pass
    # 兜底正则逐行解析无 section header 的键值对
    key_set = set(keys)
    for line in text.splitlines():
        clean = line.strip()
        if not clean or clean.startswith(("#", ";", "[")):
            continue
        if "=" not in clean:
            continue
        k, v = clean.split("=", 1)
        if k.strip().lower() in key_set:
            val = v.strip().strip('"').strip("'")
            if val and not _is_unity_engine_version(val):
                return val
    return ""


def _extract_version_from_json_data(
    data: dict[str, Any],
    *,
    allow_generic_version: bool = True,
) -> str:
    keys = (
        ("game_version", "client_version", "version", "pkg_version", "Version")
        if allow_generic_version
        else ("game_version", "client_version", "pkg_version")
    )
    for key in keys:
        val = data.get(key)
        if isinstance(val, str) and val.strip() and not _is_unity_engine_version(val):
            return val.strip()
    pkg = data.get("pkg")
    if isinstance(pkg, dict) and isinstance(pkg.get("version"), str):
        ver = pkg["version"].strip()
        if ver and not _is_unity_engine_version(ver):
            return ver
    nested = data.get("data")
    if isinstance(nested, dict):
        nested_keys = ("version", "game_version") if allow_generic_version else ("game_version", "client_version", "pkg_version")
        for key in nested_keys:
            val = nested.get(key)
            if isinstance(val, str) and val.strip() and not _is_unity_engine_version(val):
                return val.strip()
    if not allow_generic_version:
        for k, v in data.items():
            if isinstance(v, dict) and any(kw in str(k).lower() for kw in ("endfield", "6ll0kjuqhbvz33wk")):
                sub_ver = _extract_version_from_json_data(v, allow_generic_version=True)
                if sub_ver:
                    return sub_ver
    return ""


def _extract_version_from_json_text(text: str, *, allow_generic_version: bool = True) -> str:
    try:
        parsed = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(parsed, dict):
        return ""
    return _extract_version_from_json_data(parsed, allow_generic_version=allow_generic_version)


def _extract_version_from_json_file(path: Path, *, allow_generic_version: bool = True) -> str:
    data = _read_json_safe(path)
    if not data:
        return ""
    return _extract_version_from_json_data(data, allow_generic_version=allow_generic_version)


def _extract_version_from_app_info(path: Path) -> str:
    try:
        if not path.is_file() or path.stat().st_size > 65536:
            return ""
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""
    match = _SEMVER_EXTRACT_PATTERN.search(text)
    if not match:
        return ""
    ver = match.group(1)
    return "" if _is_unity_engine_version(ver) else ver


def _probe_endfield_registry() -> tuple[list[Path], str]:
    if sys.platform != "win32":
        return [], ""
    dirs: list[Path] = []
    reg_version = ""
    try:
        import winreg
    except ImportError:
        return dirs, reg_version

    direct_keys = (
        (winreg.HKEY_CURRENT_USER, r"Software\Hypergryph\Endfield"),
        (winreg.HKEY_CURRENT_USER, r"Software\Gryphline\Endfield"),
        (winreg.HKEY_CURRENT_USER, r"Software\GRYPHLINK\Endfield"),
        (winreg.HKEY_CURRENT_USER, r"Software\Hypergryph\Launcher"),
        (winreg.HKEY_CURRENT_USER, r"Software\Hypergryph\HGLauncher"),
    )
    for hive, subkey in direct_keys:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                for val_name in ("InstallLocation", "InstallPath", "GameInstallPath", "Path"):
                    try:
                        val, _ = winreg.QueryValueEx(key, val_name)
                        if isinstance(val, str) and val.strip():
                            dirs.append(Path(val.strip()))
                    except OSError:
                        continue
                if not reg_version:
                    for val_name in ("DisplayVersion", "Version", "GameVersion"):
                        try:
                            val, _ = winreg.QueryValueEx(key, val_name)
                            if isinstance(val, str) and val.strip():
                                reg_version = val.strip()
                                break
                        except OSError:
                            continue
        except OSError:
            continue

    uninstall_roots = (
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, root_key in uninstall_roots:
        try:
            with winreg.OpenKey(hive, root_key) as root_handle:
                idx = 0
                while True:
                    try:
                        child_name = winreg.EnumKey(root_handle, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_handle, child_name) as child:
                            display_name = ""
                            try:
                                raw_name, _ = winreg.QueryValueEx(child, "DisplayName")
                                display_name = str(raw_name or "")
                            except OSError:
                                pass
                            if not any(kw in display_name.lower() for kw in ("endfield", "终末地")):
                                continue
                            for loc_key in ("InstallLocation", "DisplayIcon"):
                                try:
                                    raw_loc, _ = winreg.QueryValueEx(child, loc_key)
                                    loc_str = str(raw_loc or "").strip().strip('"').split(",", 1)[0]
                                    if loc_str:
                                        p = Path(loc_str)
                                        dirs.append(p.parent if p.suffix.lower() == ".exe" else p)
                                except OSError:
                                    continue
                            if not reg_version:
                                try:
                                    raw_ver, _ = winreg.QueryValueEx(child, "DisplayVersion")
                                    if isinstance(raw_ver, str) and raw_ver.strip():
                                        reg_version = raw_ver.strip()
                                except OSError:
                                    continue
                    except OSError:
                        continue
        except OSError:
            continue

    return dirs, reg_version


def _expand_launcher_game_dirs(launcher_dir: Path) -> list[Path]:
    """从启动器目录展开可能的终末地游戏安装目录（兼容 games/EndField Game 等结构）。"""

    expanded: list[Path] = []
    if not launcher_dir.is_dir():
        return expanded
    for rel in (
        Path("games") / "EndField Game",
        Path("games") / "Arknights Endfield",
        Path("games") / "Endfield",
    ):
        candidate = launcher_dir / rel
        if candidate.is_dir():
            expanded.append(candidate)
    games_root = launcher_dir / "games"
    if games_root.is_dir():
        try:
            for child in games_root.iterdir():
                if not child.is_dir():
                    continue
                if child in expanded:
                    continue
                if (child / "Endfield.exe").is_file() or (child / "Endfield_Data").is_dir():
                    expanded.append(child)
        except OSError:
            pass
    return expanded


def _extract_paths_from_maaend_config(
    maaend_script_path: str | Path | None,
) -> tuple[list[Path], list[Path]]:
    config_path = resolve_maaend_config_path(maaend_script_path)
    if config_path is None or not config_path.is_file():
        return [], []
    try:
        data = load_jsonc_file(config_path)
    except (OSError, ValueError):
        return [], []
    if not isinstance(data, dict):
        return [], []

    game_dirs: list[Path] = []
    launcher_dirs: list[Path] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            for match in _ENDFIELD_EXE_PATH_PATTERN.finditer(node):
                game_dirs.append(Path(match.group(1)).parent)
            for match in _LAUNCHER_EXE_PATH_PATTERN.finditer(node):
                launcher_dirs.append(Path(match.group(1)).parent)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for key, val in node.items():
                if "mirrorchyan" in str(key).lower():
                    continue
                walk(val)

    instances = data.get("instances")
    if isinstance(instances, list):
        walk(instances)
    return game_dirs, launcher_dirs


def _extract_endfield_version_in_launcher_dir(launcher_dir: Path) -> tuple[str, str]:
    """在启动器目录及其 1~2 级配置目录只读查找终末地版本（禁止误读启动器自身 version）。"""

    if not launcher_dir.is_dir():
        return "", ""
    scan_dirs = [launcher_dir]
    for sub_name in ("config", "data", "Data", "Config", "meta"):
        sub = launcher_dir / sub_name
        if sub.is_dir():
            scan_dirs.append(sub)
    scanned = 0
    for scan_dir in scan_dirs:
        try:
            entries = sorted(scan_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for file_path in entries:
            if scanned >= 40:
                return "", ""
            if not file_path.is_file():
                continue
            suffix = file_path.suffix.lower()
            if suffix not in {".ini", ".json", ".meta"}:
                continue
            scanned += 1
            try:
                if file_path.stat().st_size > _MAX_CONFIG_FILE_BYTES:
                    continue
            except OSError:
                continue
            ver = (
                _extract_version_from_json_file(file_path, allow_generic_version=False)
                if suffix == ".json"
                else _extract_version_from_ini(file_path, allow_generic_version=False)
            )
            if ver and not _is_unity_engine_version(ver):
                try:
                    rel = file_path.relative_to(launcher_dir).as_posix()
                except ValueError:
                    rel = file_path.name
                return ver, f"launcher:{rel}"
    return "", ""


def _collect_launcher_appdata_versions() -> list[tuple[Path, str]]:
    results: list[tuple[Path, str]] = []
    for env_key in ("LOCALAPPDATA", "APPDATA"):
        base_str = os.environ.get(env_key, "").strip()
        if not base_str:
            continue
        for vendor in ("Hypergryph", "Hypergryph Launcher", "GRYPHLINK"):
            vendor_dir = Path(base_str) / vendor
            if not vendor_dir.is_dir():
                continue
            for suffix in ("*.json", "*.ini", "*.meta"):
                try:
                    files = list(vendor_dir.rglob(suffix))[:30]
                except OSError:
                    continue
                for file_path in files:
                    try:
                        if file_path.stat().st_size > _MAX_CONFIG_FILE_BYTES:
                            continue
                    except OSError:
                        continue
                    path_lower = str(file_path).lower()
                    is_endfield_file = any(kw in path_lower for kw in ("endfield", "6ll0kjuqhbvz33wk"))
                    if not is_endfield_file:
                        try:
                            text_lower = file_path.read_text(encoding="utf-8-sig", errors="replace").lower()
                        except OSError:
                            continue
                        if not any(kw in text_lower for kw in ("endfield", "6ll0kjuqhbvz33wk")):
                            continue
                    ver = (
                        _extract_version_from_json_file(
                            file_path, allow_generic_version=is_endfield_file
                        )
                        if file_path.suffix.lower() == ".json"
                        else _extract_version_from_ini(
                            file_path, allow_generic_version=is_endfield_file
                        )
                    )
                    if ver and not _is_unity_engine_version(ver):
                        results.append((file_path.parent, ver))
    return results


def _scan_maaend_logs_for_endfield_version(maaend_script_path: str | Path | None) -> str:
    root = _resolve_root_from_script(maaend_script_path)
    if root is None:
        return ""
    patterns = (
        re.compile(r"(?:clientVersion|game_version|client_version|pkg_version)[\"'\s:=]+([0-9]+(?:\.[0-9]+)+[^\s,;\"']*)"),
    )
    for path in (root / "debug" / "maa.log", root / "debug" / "asst.log"):
        try:
            if not path.is_file():
                continue
            size = path.stat().st_size
            with path.open("rb") as handle:
                if size > _MAX_LOG_TAIL_BYTES:
                    handle.seek(size - _MAX_LOG_TAIL_BYTES)
                chunk = handle.read()
        except OSError:
            continue
        text = chunk.decode("utf-8", errors="replace")
        for line in reversed(text.splitlines()):
            for pattern in patterns:
                match = pattern.search(line)
                if match:
                    ver = match.group(1).strip()
                    if ver and not _is_unity_engine_version(ver):
                        return ver
    return ""


def _default_endfield_process_paths() -> list[Path]:
    paths: list[Path] = []
    for proc in find_processes("Endfield.exe"):
        try:
            exe = proc.exe()
            if exe:
                paths.append(Path(exe))
        except Exception:
            continue
    return paths


def _extract_endfield_version_in_dir(install_dir: Path) -> tuple[str, str]:
    # 1. 游戏目录 config.ini
    ini_ver = _extract_version_from_ini(install_dir / "config.ini", allow_generic_version=True)
    if ini_ver and not _is_unity_engine_version(ini_ver):
        return ini_ver, "config.ini"

    # 2. 常见版本 JSON / Launcher.meta 文件
    for rel in (
        Path("U8Data") / "config" / "Launcher.meta",
        Path("version.json"),
        Path("config.json"),
        Path("game_config.json"),
        Path("Endfield_Data") / "StreamingAssets" / "version.json",
        Path("Endfield_Data") / "StreamingAssets" / "Version.json",
        Path("Endfield_Data") / "StreamingAssets" / "version_info.json",
        Path("Endfield_Data") / "StreamingAssets" / "config.json",
        Path("Endfield_Data") / "Persistent" / "version.json",
        Path("Endfield_Data") / "Persistent" / "local_version.json",
    ):
        candidate = install_dir / rel
        if rel.suffix.lower() == ".meta":
            ver = _extract_version_from_ini(candidate, allow_generic_version=True)
        else:
            ver = _extract_version_from_json_file(candidate, allow_generic_version=True)
        if ver and not _is_unity_engine_version(ver):
            return ver, rel.as_posix()

    # 3. 上两级启动器目录 config.ini / launcher_config.json（兼容 <Launcher>/games/EndField Game/）
    # 仅读取显式 game_version / client_version / pkg_version 或终末地子树，避免误读启动器自身版本
    seen_parents: set[str] = {os.path.normcase(str(install_dir))}
    for parent in (install_dir.parent, install_dir.parent.parent):
        parent_key = os.path.normcase(str(parent))
        if parent_key in seen_parents:
            continue
        seen_parents.add(parent_key)
        for name in ("config.ini", "launcher_config.json"):
            candidate = parent / name
            ver = (
                _extract_version_from_ini(candidate, allow_generic_version=False)
                if candidate.suffix.lower() == ".ini"
                else _extract_version_from_json_file(candidate, allow_generic_version=False)
            )
            if ver and not _is_unity_engine_version(ver):
                return ver, f"launcher:{name}"

    # 4. app.info 兜底（仅当包含非 Unity 引擎的语义化版本号）
    for rel in (Path("app.info"), Path("Endfield_Data") / "app.info"):
        ver = _extract_version_from_app_info(install_dir / rel)
        if ver and not _is_unity_engine_version(ver):
            return ver, rel.as_posix()

    return "", ""


def _probe_endfield_playerprefs_version() -> tuple[str, str]:
    """只读读取终末地 Unity PlayerPrefs 中的版本标记（如 hg_warm_up_once_h* = 1.7.2）。"""

    if sys.platform != "win32":
        return "", ""
    try:
        import winreg
    except ImportError:
        return "", ""

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Hypergryph\Endfield") as key:
            idx = 0
            while True:
                try:
                    name, value, _reg_type = winreg.EnumValue(key, idx)
                    idx += 1
                except OSError:
                    break
                if not _PLAYERPREFS_WARMUP_KEY_PATTERN.match(str(name or "").strip()):
                    continue
                if isinstance(value, (bytes, bytearray)):
                    text = bytes(value).decode("utf-8", errors="ignore").rstrip("\x00").strip()
                elif isinstance(value, str):
                    text = value.strip()
                else:
                    continue
                match = _SEMVER_EXTRACT_PATTERN.search(text)
                if match:
                    ver = match.group(1).strip()
                    if ver and not _is_unity_engine_version(ver):
                        return ver, "registry:hg_warm_up_once"
    except OSError:
        return "", ""
    return "", ""


def _read_pe_file_version(exe_path: Path) -> str:
    """Windows 下只读读取可执行文件 VS_FIXEDFILEINFO 的 FileVersion（不启动外部进程）。"""

    if sys.platform != "win32" or not exe_path.is_file():
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        class _VSFixedFileInfo(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
                ("dwProductVersionMS", wintypes.DWORD),
                ("dwProductVersionLS", wintypes.DWORD),
                ("dwFileFlagsMask", wintypes.DWORD),
                ("dwFileFlags", wintypes.DWORD),
                ("dwFileOS", wintypes.DWORD),
                ("dwFileType", wintypes.DWORD),
                ("dwFileSubtype", wintypes.DWORD),
                ("dwFileDateMS", wintypes.DWORD),
                ("dwFileDateLS", wintypes.DWORD),
            ]

        version_dll = ctypes.windll.version
        size = version_dll.GetFileVersionInfoSizeW(str(exe_path), None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(str(exe_path), 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = wintypes.UINT(0)
        if not version_dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        if not ptr.value or length.value < ctypes.sizeof(_VSFixedFileInfo):
            return ""
        info = ctypes.cast(ptr, ctypes.POINTER(_VSFixedFileInfo)).contents
        if info.dwSignature != 0xFEEF04BD:
            return ""
        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        minor = info.dwFileVersionMS & 0xFFFF
        build = (info.dwFileVersionLS >> 16) & 0xFFFF
        revision = info.dwFileVersionLS & 0xFFFF
        parts = [str(major), str(minor), str(build)]
        if revision:
            parts.append(str(revision))
        return ".".join(parts)
    except Exception:
        return ""


def _extract_launcher_version_in_dir(
    launcher_dir: Path,
    *,
    pe_version_fn: Callable[[Path], str] | None = None,
) -> tuple[str, str]:
    """在鹰角启动器目录中只读探测启动器自身版本（优先 Launcher.exe 文件版本，兜底版本子目录）。"""

    if not launcher_dir.is_dir():
        return "", ""
    exe_candidate = launcher_dir / "Launcher.exe"
    reader = pe_version_fn or _read_pe_file_version
    if exe_candidate.is_file():
        pe_ver = str(reader(exe_candidate) or "").strip()
        if pe_ver and not _is_unity_engine_version(pe_ver):
            return pe_ver, "launcher_exe"
    try:
        version_dirs = sorted(
            (
                child.name.strip()
                for child in launcher_dir.iterdir()
                if child.is_dir()
                and _LAUNCHER_VERSION_DIR_PATTERN.match(child.name.strip())
                and not _is_unity_engine_version(child.name.strip())
            ),
            reverse=True,
        )
        if version_dirs:
            return version_dirs[0], "launcher_dir"
    except OSError:
        pass
    return "", ""


def _infer_launcher_dirs_from_game_dir(game_dir: Path) -> list[Path]:
    """由终末地游戏目录反推启动器根目录（如 <Launcher>/games/Arknights Endfield -> <Launcher>）。"""

    results: list[Path] = []
    for parent in (game_dir.parent, game_dir.parent.parent):
        if parent == game_dir:
            continue
        if (parent / "Launcher.exe").is_file() or (parent / "games").is_dir():
            results.append(parent)
    return results


def detect_hypergryph_launcher_local_version(
    maaend_script_path: str | Path | None,
    *,
    cached: Mapping[str, Any] | None = None,
    registry_probe_fn: Callable[[], tuple[list[Path], str]] | None = None,
    pe_version_fn: Callable[[Path], str] | None = None,
) -> dict[str, str]:
    """只读探测鹰角启动器本地版本（用于与线上启动器接口对比观察）。"""

    cached_launcher = cached.get("endfield_launcher") if isinstance(cached, Mapping) else None
    cached_ef = cached.get("endfield") if isinstance(cached, Mapping) else None

    launcher_dirs: list[Path] = []
    seen: set[str] = set()

    def push_launcher(path: Path) -> None:
        raw = str(path).strip()
        if not raw:
            return
        key = os.path.normcase(raw)
        if key in seen:
            return
        seen.add(key)
        launcher_dirs.append(path)

    if isinstance(cached_launcher, Mapping) and cached_launcher.get("install_dir"):
        push_launcher(Path(str(cached_launcher["install_dir"]).strip()))
    if isinstance(cached_ef, Mapping) and cached_ef.get("install_dir"):
        for parent in _infer_launcher_dirs_from_game_dir(Path(str(cached_ef["install_dir"]).strip())):
            push_launcher(parent)

    cfg_game_dirs, cfg_launcher_dirs = _extract_paths_from_maaend_config(maaend_script_path)
    for l_dir in cfg_launcher_dirs:
        push_launcher(l_dir)
    for g_dir in cfg_game_dirs:
        for parent in _infer_launcher_dirs_from_game_dir(g_dir):
            push_launcher(parent)

    reg_fn = registry_probe_fn or _probe_endfield_registry
    try:
        reg_dirs, _ = reg_fn()
    except Exception:
        reg_dirs = []
    for reg_dir in reg_dirs:
        if (reg_dir / "Launcher.exe").is_file() or (reg_dir / "games").is_dir():
            push_launcher(reg_dir)
        else:
            for parent in _infer_launcher_dirs_from_game_dir(reg_dir):
                push_launcher(parent)

    for l_dir in launcher_dirs:
        ver, source = _extract_launcher_version_in_dir(l_dir, pe_version_fn=pe_version_fn)
        if ver:
            return {"version": ver, "source": source, "install_dir": str(l_dir)}

    if isinstance(cached_launcher, Mapping):
        fallback_ver = str(cached_launcher.get("version") or "").strip()
        if fallback_ver and not _is_unity_engine_version(fallback_ver):
            out = {"version": fallback_ver, "source": "cache"}
            if cached_launcher.get("install_dir"):
                out["install_dir"] = str(cached_launcher["install_dir"]).strip()
            return out
    return {}


def detect_endfield_local_version(
    maaend_script_path: str | Path | None,
    *,
    cached: Mapping[str, Any] | None = None,
    process_paths_fn: Callable[[], list[Path]] | None = None,
    registry_probe_fn: Callable[[], tuple[list[Path], str]] | None = None,
    playerprefs_probe_fn: Callable[[], tuple[str, str]] | None = None,
) -> dict[str, str]:
    """只读探测终末地 PC 本地客户端版本（支持运行进程、缓存目录、配置与注册表）。"""

    cached_ef = cached.get("endfield") if isinstance(cached, Mapping) else None
    cached_source = (
        str(cached_ef.get("source") or "").strip()
        if isinstance(cached_ef, Mapping)
        else ""
    )
    cached_ver = (
        str(cached_ef.get("version") or "").strip()
        if isinstance(cached_ef, Mapping)
        else ""
    )
    if cached_source == "exe_version" or _is_unity_engine_version(cached_ver):
        cached_ver = ""
    cached_dir = (
        str(cached_ef.get("install_dir") or "").strip()
        if isinstance(cached_ef, Mapping)
        else ""
    )

    candidates: list[Path] = []
    seen_dirs: set[str] = set()
    launcher_candidates: list[Path] = []
    seen_launchers: set[str] = set()

    def push_dir(path: Path) -> None:
        raw = str(path).strip()
        if not raw:
            return
        key = os.path.normcase(raw)
        if key in seen_dirs:
            return
        seen_dirs.add(key)
        candidates.append(path)

    def push_launcher(path: Path) -> None:
        raw = str(path).strip()
        if not raw:
            return
        key = os.path.normcase(raw)
        if key in seen_launchers:
            return
        seen_launchers.add(key)
        launcher_candidates.append(path)
        for game_dir in _expand_launcher_game_dirs(path):
            push_dir(game_dir)

    # 1. 运行中的 Endfield.exe 进程目录
    proc_fn = process_paths_fn or _default_endfield_process_paths
    try:
        for exe_path in proc_fn():
            push_dir(exe_path.parent if exe_path.suffix.lower() == ".exe" else exe_path)
    except Exception:
        pass

    # 2. 缓存的安装目录
    if cached_dir:
        push_dir(Path(cached_dir))

    # 3. mxu-MaaEnd.json 中记录的 Endfield.exe 或 Launcher.exe 路径
    cfg_game_dirs, cfg_launcher_dirs = _extract_paths_from_maaend_config(maaend_script_path)
    for cfg_dir in cfg_game_dirs:
        push_dir(cfg_dir)
    for l_dir in cfg_launcher_dirs:
        push_launcher(l_dir)

    # 4. Windows 注册表
    reg_fn = registry_probe_fn or _probe_endfield_registry
    reg_dirs, reg_version = reg_fn()
    for reg_dir in reg_dirs:
        push_dir(reg_dir)
        if (reg_dir / "Launcher.exe").is_file() or (reg_dir / "games").is_dir():
            push_launcher(reg_dir)

    for install_dir in candidates:
        if not install_dir.is_dir():
            continue
        ver, source = _extract_endfield_version_in_dir(install_dir)
        if ver:
            return {"version": ver, "source": source, "install_dir": str(install_dir)}

    # 4b. 启动器目录中的显式终末地元数据（不读通用 version）
    for l_dir in launcher_candidates:
        ver, source = _extract_endfield_version_in_launcher_dir(l_dir)
        if ver:
            return {"version": ver, "source": source, "install_dir": str(l_dir)}

    # 5. 启动器 AppData 小型配置
    for _dir, ver in _collect_launcher_appdata_versions():
        if ver and not _is_unity_engine_version(ver):
            return {"version": ver, "source": "appdata"}

    if reg_version and not _is_unity_engine_version(reg_version):
        return {"version": reg_version, "source": "registry"}

    # 5b. 终末地注册表 Unity PlayerPrefs 预热标记（如 hg_warm_up_once_h* = 1.7.2）
    pp_fn = playerprefs_probe_fn or _probe_endfield_playerprefs_version
    try:
        pp_ver, pp_source = pp_fn()
    except Exception:
        pp_ver, pp_source = "", ""
    if pp_ver and not _is_unity_engine_version(pp_ver):
        out = {"version": pp_ver, "source": pp_source or "registry:hg_warm_up_once"}
        fallback_dir = next((str(p) for p in candidates if p.is_dir()), cached_dir)
        if fallback_dir:
            out["install_dir"] = fallback_dir
        return out

    # 6. MaaEnd 日志尾部匹配
    log_ver = _scan_maaend_logs_for_endfield_version(maaend_script_path)
    if log_ver:
        return {"version": log_ver, "source": "maaend_log"}

    if cached_ver:
        out = {"version": cached_ver, "source": "cache"}
        if cached_dir:
            out["install_dir"] = cached_dir
        return out
    return {}


def collect_local_versions(
    config: Config,
    *,
    allow_adb: bool = True,
) -> dict[str, str]:
    """统一收集并缓存明日方舟、终末地与 MAA 资源本地版本（仅返回脱敏版本号映射）。"""

    cache_path = config.paths.data_dir / CACHE_FILENAME
    cached = _load_cache(cache_path)
    next_cache = dict(cached)
    cache_dirty = False
    now_iso = _utc_iso()

    maa_task = config.tasks.get("maa")
    maaend_task = config.tasks.get("maaend")
    maa_path = maa_task.script_path if maa_task else ""
    maaend_path = maaend_task.script_path if maaend_task else ""

    result = {
        "arknights": "",
        "endfield": "",
        "endfield_source": "",
        "endfield_launcher": "",
        "endfield_launcher_source": "",
        "maa_resource": "",
        "maa_resource_label": "",
    }

    try:
        res_info = detect_maa_resource_version(maa_path)
        if res_info.get("version"):
            result["maa_resource"] = res_info["version"]
            result["maa_resource_label"] = res_info.get("label", "")
            prev = cached.get("maa_resource") if isinstance(cached.get("maa_resource"), dict) else {}
            if (
                prev.get("version") != res_info["version"]
                or prev.get("label", "") != res_info.get("label", "")
                or prev.get("source") != res_info.get("source")
            ):
                next_cache["maa_resource"] = {
                    "version": res_info["version"],
                    "label": res_info.get("label", ""),
                    "source": res_info.get("source", ""),
                    "updated_at": now_iso,
                }
                cache_dirty = True
    except Exception:
        pass

    try:
        ak_info = detect_arknights_local_version(
            maa_path,
            cached=cached,
            allow_adb=allow_adb,
        )
        if ak_info.get("version"):
            result["arknights"] = ak_info["version"]
            prev = cached.get("arknights") if isinstance(cached.get("arknights"), dict) else {}
            if prev.get("version") != ak_info["version"]:
                next_cache["arknights"] = {
                    "version": ak_info["version"],
                    "source": ak_info.get("source", ""),
                    "updated_at": now_iso,
                }
                cache_dirty = True
    except Exception:
        pass

    try:
        ef_info = detect_endfield_local_version(
            maaend_path,
            cached=cached,
        )
        prev = cached.get("endfield") if isinstance(cached.get("endfield"), dict) else {}
        prev_ver = str(prev.get("version") or "").strip()
        prev_source = str(prev.get("source") or "").strip()
        prev_dirty = bool(prev_source == "exe_version" or _is_unity_engine_version(prev_ver))

        detected_ver = str(ef_info.get("version") or "").strip()
        detected_src = str(ef_info.get("source") or "").strip()
        if detected_ver and not _is_unity_engine_version(detected_ver):
            result["endfield"] = detected_ver
            result["endfield_source"] = detected_src
            new_dir = ef_info.get("install_dir", prev.get("install_dir", ""))
            if (
                prev_ver != detected_ver
                or prev_source != detected_src
                or prev.get("install_dir") != new_dir
                or prev_dirty
            ):
                entry: dict[str, Any] = {
                    "version": detected_ver,
                    "source": detected_src,
                    "updated_at": now_iso,
                }
                if new_dir:
                    entry["install_dir"] = new_dir
                next_cache["endfield"] = entry
                cache_dirty = True
        elif prev_dirty:
            cleaned_entry: dict[str, Any] = {"version": "", "source": "", "updated_at": now_iso}
            if prev.get("install_dir"):
                cleaned_entry["install_dir"] = prev["install_dir"]
            next_cache["endfield"] = cleaned_entry
            cache_dirty = True
    except Exception:
        pass

    try:
        launcher_info = detect_hypergryph_launcher_local_version(
            maaend_path,
            cached=next_cache,
        )
        l_ver = str(launcher_info.get("version") or "").strip()
        l_src = str(launcher_info.get("source") or "").strip()
        if l_ver and not _is_unity_engine_version(l_ver):
            result["endfield_launcher"] = l_ver
            result["endfield_launcher_source"] = l_src
            prev_l = (
                cached.get("endfield_launcher")
                if isinstance(cached.get("endfield_launcher"), dict)
                else {}
            )
            new_l_dir = launcher_info.get("install_dir", prev_l.get("install_dir", ""))
            if (
                str(prev_l.get("version") or "").strip() != l_ver
                or str(prev_l.get("source") or "").strip() != l_src
                or prev_l.get("install_dir") != new_l_dir
            ):
                l_entry: dict[str, Any] = {
                    "version": l_ver,
                    "source": l_src,
                    "updated_at": now_iso,
                }
                if new_l_dir:
                    l_entry["install_dir"] = new_l_dir
                next_cache["endfield_launcher"] = l_entry
                cache_dirty = True
    except Exception:
        pass

    if cache_dirty:
        _save_cache(cache_path, next_cache)

    return result
