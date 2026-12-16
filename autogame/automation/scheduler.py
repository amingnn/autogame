"""调用项目计划任务脚本读取或更新每日运行时间与配置。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from io import StringIO
from pathlib import Path

from ruamel.yaml import YAML

from autogame.automation.wol_sync import (
    mask_wol_sync_config,
    normalize_wol_sync_config,
    sync_schedule_to_wol,
)
from autogame.config import AppPaths, Config
from autogame.logger import mlog


TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
SCHEDULE_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "register-autogame-task.ps1"
SCHEDULE_CONFIG_FILE = AppPaths.default().schedule_file
SCHEDULE_OVERRIDE_FILE = AppPaths.default().schedule_override_file
SENSITIVE_CONFIG_KEYS = {"server_chan_key", "password", "phone"}
CONFIG_FIELD_LABELS = {
    "log_level": "日志级别",
    "automation_timeout_minutes": "自动化超时（分钟）",
    "automation_start_delay_seconds": "启动前等待（秒）",
    "task_execution_mode": "任务执行方式",
    "stop_processes_after_completion": "完成后停止全部进程",
    "completion_action": "完成后动作",
    "completion_action_delay_seconds": "完成后动作延时（秒）",
    "mute_during_automation": "运行时静音",
    "server_chan_enabled": "Server 酱通知",
    "server_chan_key": "Server 酱 Key",
    "enabled": "启用",
    "script_path": "脚本路径",
    "phone": "手机号",
    "password": "密码",
}


def _atomic_write_text(path: Path, content: str) -> None:
    """把文本写入同目录临时文件后原子替换目标文件。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f"{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temp_name = stream.name
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        if temp_name:
            temp_path = Path(temp_name)
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)


def _read_saved_schedule_config(schedule_file: Path | None = None) -> dict[str, object]:
    """读取本地保存的计划任务 JSON 原始配置。"""

    target = schedule_file or SCHEDULE_CONFIG_FILE
    if not target.is_file():
        return {}
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def get_schedule_config(
    *,
    schedule_file: Path | None = None,
    override_file: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, object]:
    """读取 GUI 计划任务完整配置。"""

    target_schedule = schedule_file or SCHEDULE_CONFIG_FILE
    target_override = override_file or SCHEDULE_OVERRIDE_FILE
    if target_schedule.is_file():
        result = json.loads(target_schedule.read_text(encoding="utf-8"))
        if isinstance(result, dict):
            return _with_config_override(
                _with_detected_default_program(result),
                override_file=target_override,
                config_path=config_path,
            )
    result = json.loads(_run_script("-ListConfig"))
    if not isinstance(result, dict):
        raise RuntimeError("计划任务脚本返回了无效配置")
    return _with_config_override(
        _with_detected_default_program(result),
        override_file=target_override,
        config_path=config_path,
    )


def _with_config_override(
    config: dict[str, object],
    *,
    override_file: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, object]:
    """附加计划任务的配置项复写列表与掩码后的 WOL 同步配置。"""

    target_override = override_file or SCHEDULE_OVERRIDE_FILE
    normalized = dict(config)
    overrides = normalized.get("config_overrides")
    if not isinstance(overrides, list):
        overrides = []
        if normalized.get("config_override_enabled") and target_override.is_file():
            loader = YAML(typ="safe")
            with target_override.open("r", encoding="utf-8") as stream:
                legacy = loader.load(stream) or {}
            if isinstance(legacy, dict):
                def flatten(value: object, prefix: str = "") -> None:
                    if isinstance(value, dict):
                        for key, child in value.items():
                            flatten(child, f"{prefix}.{key}" if prefix else str(key))
                    else:
                        overrides.append({"path": prefix, "value": value})

                flatten(legacy)
    global_overrides = [
        item for item in overrides
        if isinstance(item, dict) and str(item.get("path", "")).startswith("system.")
    ]
    normalized["config_overrides"] = _mask_override_values(global_overrides)
    normalized.pop("config_override_enabled", None)
    normalized.pop("config_override_yaml", None)
    normalized["current_config_options"] = _current_config_options(config_path)
    raw_wol = normalized.get("wol_sync")
    normalized["wol_sync"] = mask_wol_sync_config(raw_wol if isinstance(raw_wol, dict) else None)
    return normalized


def _current_config_options(config_path: Path | None = None) -> list[dict[str, object]]:
    """返回可选配置项及其当前值，敏感值只返回已配置标记。"""

    options: list[dict[str, object]] = []

    def flatten(value: object, prefix: str = "") -> None:
        if value is None:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                flatten(child, f"{prefix}.{key}" if prefix else str(key))
            return

        key = prefix.rsplit(".", 1)[-1]
        sensitive = key in SENSITIVE_CONFIG_KEYS
        if hasattr(value, "get_secret_value"):
            value = value.get_secret_value()
        if sensitive and value:
            value = "********"
        value_type = "boolean" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) else "string"
        label = CONFIG_FIELD_LABELS.get(key, key)
        options.append({"path": prefix, "label": label, "value": value, "type": value_type, "sensitive": sensitive})

    flatten(Config.load(config_path).system.model_dump(mode="python"), "system")
    return options


def _mask_override_values(overrides: list[object]) -> list[dict[str, object]]:
    """屏蔽复写列表中的密钥、手机号和密码。"""

    safe: list[dict[str, object]] = []
    for item in overrides:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path", ""))
        value = item.get("value")
        key = path.rsplit(".", 1)[-1]
        if key in SENSITIVE_CONFIG_KEYS and value:
            value = "********"
        safe.append({"path": path, "value": value})
    return safe


def _strip_removed_force_flag(arguments: str) -> str:
    """清理旧计划任务中已移除的 -f/--force 参数，保留其余参数不变。"""

    cleaned = re.sub(r"(?:(?<=^)|(?<=\s))(?:-f|--force)(?=$|\s)", "", arguments)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _with_detected_default_program(config: dict[str, object]) -> dict[str, object]:
    """未设置计划程序时，默认安排当前程序以自动化模式启动。"""

    normalized = dict(config)
    raw_arguments = str(normalized.get("arguments", "")).strip()
    if raw_arguments:
        normalized["arguments"] = _strip_removed_force_flag(raw_arguments)
    if str(normalized.get("program", "")).strip():
        if not str(normalized.get("working_directory", "")).strip():
            normalized["working_directory"] = str(
                Path(str(normalized["program"])).resolve().parent
            )
        return normalized

    if getattr(sys, "frozen", False):
        program = str(Path(sys.executable).resolve())
    else:
        source_entry = Path(__file__).resolve().parents[2] / "main.py"
        program = str(source_entry if source_entry.is_file() else Path(sys.executable).resolve())
    normalized["program"] = program
    normalized["working_directory"] = str(Path(program).resolve().parent)
    if not str(normalized.get("arguments", "")).strip():
        normalized["arguments"] = "-a -s"
    return normalized


def set_schedule_config(
    config: dict[str, object],
    *,
    schedule_file: Path | None = None,
    override_file: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, object]:
    """验证并更新计划任务的触发器、程序动作及运行规则。"""

    target_schedule = schedule_file or SCHEDULE_CONFIG_FILE
    target_override = override_file or SCHEDULE_OVERRIDE_FILE

    path = str(config.get("program", "")).strip()
    source_path = path
    arguments = str(config.get("arguments", ""))
    source_arguments = arguments
    working_directory = str(config.get("working_directory", "")).strip()
    config_overrides = config.get("config_overrides", [])
    if not isinstance(config_overrides, list):
        raise ValueError("配置复写项无效")
    config_override_yaml = _build_config_override_yaml(
        config_overrides,
        override_file=target_override,
        config_path=config_path,
    )
    times = sorted(set(str(value).strip() for value in config.get("times", []) if str(value).strip()))
    enabled = bool(config.get("enabled", True))
    if enabled and (not times or any(not TIME_PATTERN.fullmatch(value) for value in times)):
        raise ValueError("至少设置一个有效的每日触发时间（HH:mm）")
    if enabled and (not path or not Path(path).is_file()):
        raise ValueError("程序或脚本路径不存在，请检查路径后重试")
    extension = Path(path).suffix.lower() if path else ""
    if extension == ".ps1":
        path, arguments = shutil.which("powershell.exe") or "powershell.exe", f'-NoProfile -ExecutionPolicy Bypass -File "{source_path}" {arguments}'.strip()
    elif extension in {".bat", ".cmd"}:
        path, arguments = os.environ.get("COMSPEC", "cmd.exe"), f'/c "{source_path}" {arguments}'.strip()
    elif extension == ".vbs":
        path = str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "wscript.exe")
        arguments = f'"{source_path}" {arguments}'.strip()
    elif extension == ".py":
        path, arguments = sys.executable, f'"{source_path}" {arguments}'.strip()
    if enabled and working_directory and not Path(working_directory).is_dir():
        raise ValueError("起始目录不存在，请检查路径后重试")
    if config_overrides:
        if not _is_autogame_program(source_path, arguments, working_directory):
            raise ValueError("配置复写仅支持当前 AutoGame 程序")
        _validate_config_override(
            config_override_yaml,
            work_dir=target_schedule.parent,
            config_path=config_path,
        )
    try:
        limit_hours = int(config.get("execution_limit_hours", 2))
    except (TypeError, ValueError) as exc:
        raise ValueError("最长运行时间必须是 1 到 168 小时") from exc
    if not 1 <= limit_hours <= 168:
        raise ValueError("最长运行时间必须是 1 到 168 小时")
    multiple = str(config.get("multiple_instances", "IgnoreNew"))
    if multiple not in {"IgnoreNew", "StopExisting", "Queue", "Parallel"}:
        raise ValueError("重复触发规则无效")

    existing_saved = _read_saved_schedule_config(target_schedule)
    existing_wol = existing_saved.get("wol_sync")
    wol_sync = normalize_wol_sync_config(
        config.get("wol_sync"),
        existing_wol if isinstance(existing_wol, dict) else None,
    )
    target_schedule.parent.mkdir(parents=True, exist_ok=True)
    previous_override = (
        target_override.read_text(encoding="utf-8")
        if target_override.is_file()
        else None
    )
    if config_override_yaml.strip():
        _atomic_write_text(target_override, config_override_yaml)
    else:
        target_override.unlink(missing_ok=True)
    if enabled and config_overrides:
        arguments = f'{arguments} --config-override "{target_override}"'.strip()
    normalized = {
        "enabled": enabled, "times": times,
        "program": source_path, "arguments": source_arguments,
        "action_program": path, "action_arguments": arguments,
        "working_directory": working_directory or (str(Path(source_path).parent) if source_path else ""),
        "wake_to_run": bool(config.get("wake_to_run", True)),
        "run_on_battery": bool(config.get("run_on_battery", True)),
        "execution_limit_hours": limit_hours, "multiple_instances": multiple,
        "config_overrides": config_overrides,
        "wol_sync": wol_sync,
    }
    try:
        if normalized["enabled"]:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as stream:
                task_config = {**normalized, "program": path, "arguments": arguments}
                json.dump(task_config, stream, ensure_ascii=False)
                temp_config_path = Path(stream.name)
            try:
                _run_script("-ConfigPath", str(temp_config_path))
            finally:
                temp_config_path.unlink(missing_ok=True)
        else:
            _run_script("-Remove")
    except Exception:
        if previous_override is None:
            target_override.unlink(missing_ok=True)
        else:
            _atomic_write_text(target_override, previous_override)
        raise

    _atomic_write_text(
        target_schedule,
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
    )
    wol_sync_result: dict[str, object]
    try:
        wol_sync_result = sync_schedule_to_wol(
            wol_sync,
            schedule_enabled=enabled,
            schedule_times=times,
        )
    except Exception as exc:
        mlog.warning(f"计划时间同步到 NAS WOL 服务失败：{exc}")
        wol_sync_result = {"synced": False, "skipped": False, "error": str(exc)}
    response = _with_config_override(
        normalized,
        override_file=target_override,
        config_path=config_path,
    )
    response["wol_sync_result"] = wol_sync_result
    return response


def sync_wol_schedule(
    config: dict[str, object] | None = None,
    *,
    schedule_file: Path | None = None,
) -> dict[str, object]:
    """手动立即同步当前计划任务时间到 NAS WOL 服务。"""

    saved = _read_saved_schedule_config(schedule_file)
    existing_wol = saved.get("wol_sync")
    source = dict(config or {})
    wol_raw = source.get("wol_sync") if "wol_sync" in source else existing_wol
    wol_sync = normalize_wol_sync_config(
        wol_raw,
        existing_wol if isinstance(existing_wol, dict) else None,
    )
    if not wol_sync.get("url"):
        raise ValueError("请先填写 NAS WOL 服务地址")
    schedule_enabled = bool(source.get("enabled", saved.get("enabled", True)))
    raw_times = source.get("times", saved.get("times", []))
    if not isinstance(raw_times, list):
        raise ValueError("计划任务时间列表格式无效")
    times = sorted(set(str(value).strip() for value in raw_times if str(value).strip()))
    if schedule_enabled and (not times or any(not TIME_PATTERN.fullmatch(value) for value in times)):
        raise ValueError("至少设置一个有效的每日触发时间（HH:mm）")
    return sync_schedule_to_wol(
        {**wol_sync, "enabled": True},
        schedule_enabled=schedule_enabled,
        schedule_times=times,
    )


def _build_config_override_yaml(
    items: list[object],
    *,
    override_file: Path | None = None,
    config_path: Path | None = None,
) -> str:
    """把列表形式的配置项转换成可校验的嵌套 YAML 复写。"""

    if not items:
        return ""
    target_override = override_file or SCHEDULE_OVERRIDE_FILE
    options = {str(option["path"]): option for option in _current_config_options(config_path)}
    previous: dict[str, object] = {}
    if target_override.is_file():
        loader = YAML(typ="safe")
        with target_override.open("r", encoding="utf-8") as stream:
            value = loader.load(stream) or {}
        if isinstance(value, dict):
            previous = value

    override: dict[str, object] = {}
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("配置复写项无效")
        path = str(item.get("path", ""))
        if path not in options:
            raise ValueError(f"未知配置项：{path}")
        if path in seen:
            raise ValueError(f"配置项重复：{path}")
        seen.add(path)
        option = options[path]
        value = item.get("value")
        value_type = option["type"]
        if value == "********" and option.get("sensitive"):
            existing = previous
            for segment in path.split("."):
                existing = existing.get(segment) if isinstance(existing, dict) else None
            value = existing if existing is not None else "********"
        elif value_type == "boolean" and not isinstance(value, bool):
            raise ValueError(f"配置项 {path} 必须是布尔值")
        elif value_type == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError(f"配置项 {path} 必须是数字")
        elif value_type == "string" and not isinstance(value, str):
            raise ValueError(f"配置项 {path} 必须是文本")

        target = override
        segments = path.split(".")
        for segment in segments[:-1]:
            target = target.setdefault(segment, {})  # type: ignore[assignment]
        target[segments[-1]] = value

    stream = StringIO()
    YAML().dump(override, stream)
    return stream.getvalue()


def _is_autogame_program(path: str, arguments: str, working_directory: str) -> bool:
    """确认配置复写只传给当前 AutoGame 启动入口。"""

    candidate = Path(path).resolve()
    if getattr(sys, "frozen", False):
        return candidate == Path(sys.executable).resolve()
    project_root = Path(__file__).resolve().parents[2]
    if candidate == (project_root / "main.py").resolve():
        return True
    if candidate.name.lower() not in {"python.exe", "pythonw.exe", "uv.exe"}:
        return False
    entry = str((project_root / "main.py").resolve()).lower()
    if entry in arguments.lower():
        return True
    return "main.py" in arguments.lower() and Path(working_directory or project_root).resolve() == project_root


def _validate_config_override(
    value: str,
    *,
    work_dir: Path | None = None,
    config_path: Path | None = None,
) -> None:
    """用真实配置模型验证复写 YAML，并在数据目录建立安全的临时文件。"""

    target_dir = work_dir or SCHEDULE_CONFIG_FILE.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".yaml", delete=False,
        dir=target_dir,
    ) as stream:
        stream.write(value)
        override_path = Path(stream.name)
    try:
        Config.load_with_override(override_path, path=config_path)
    finally:
        override_path.unlink(missing_ok=True)


def _run_script(*arguments: str) -> str:
    """在 Windows PowerShell 中调用项目自带计划任务模板。"""

    powershell = "powershell.exe"
    if sys.platform != "win32":
        raise RuntimeError("计划任务设置仅支持 Windows")
    command = [
        powershell,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCHEDULE_SCRIPT),
        *arguments,
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(
        command,
        cwd=SCHEDULE_SCRIPT.parent.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(detail or f"计划任务脚本退出码：{result.returncode}")
    return result.stdout.strip()
