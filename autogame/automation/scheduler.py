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
    DEFAULT_WOL_LEAD_MINUTES,
    VALID_COMPLETION_ACTIONS,
    VALID_SCHEDULE_MODES,
    _infer_config_path_for_schedule,
    _parse_lead_minutes,
    hub_to_wol_sync_config,
    mask_wol_sync_config,
    normalize_wol_sync_config,
    sync_schedule_to_wol,
)
from autogame.config import AppPaths, Config
from autogame.config_store import ConfigStore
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


def _resolve_config_path(
    config_path: Path | None,
    schedule_file: Path | None,
) -> Path | None:
    """推导本次计划操作对应的 config.yaml 路径，测试时避免串读仓库默认配置。"""

    return _infer_config_path_for_schedule(schedule_file, config_path)


def _load_app_config(
    config_path: Path | None,
    schedule_file: Path | None = None,
) -> Config:
    """读取关联的正式配置；若仅提供了临时 schedule_file 且无同目录 config.yaml，则返回默认配置。"""

    if config_path is not None:
        return Config.load(config_path)
    if schedule_file is None:
        return Config.load(None)
    inferred = _infer_config_path_for_schedule(schedule_file, None)
    if inferred is not None and inferred.is_file():
        return Config.load(inferred)
    return Config(paths=AppPaths(root=schedule_file.parent))


def remove_windows_scheduled_task() -> dict[str, object]:
    """自动停用/移除旧的 Windows 本机计划任务，防止与 NAS 中枢调度双重触发。"""

    try:
        message = _run_script("-Remove")
        return {"removed": True, "skipped": False, "message": message}
    except RuntimeError as exc:
        if sys.platform != "win32" and "仅支持 Windows" in str(exc):
            return {
                "removed": False,
                "skipped": True,
                "message": "非 Windows 环境已跳过本机计划任务清理",
            }
        mlog.warning(f"清理 Windows 本机计划任务失败：{exc}")
        return {"removed": False, "skipped": False, "error": str(exc)}


def get_schedule_config(
    *,
    schedule_file: Path | None = None,
    override_file: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, object]:
    """读取 GUI 计划任务完整配置（含 NAS 中枢调度与本机计划任务双模式信息）。"""

    target_schedule = schedule_file or SCHEDULE_CONFIG_FILE
    target_override = override_file or SCHEDULE_OVERRIDE_FILE
    if target_schedule.is_file():
        result = json.loads(target_schedule.read_text(encoding="utf-8"))
        if isinstance(result, dict):
            return _with_config_override(
                _with_detected_default_program(result),
                override_file=target_override,
                config_path=config_path,
                schedule_file=target_schedule,
            )
    try:
        result = json.loads(_run_script("-ListConfig"))
    except RuntimeError as exc:
        if sys.platform != "win32" and "仅支持 Windows" in str(exc):
            app_config = _load_app_config(config_path, target_schedule)
            result = {
                "enabled": bool(app_config.hub.scheduled_times),
                "times": list(app_config.hub.scheduled_times),
                "program": "",
                "arguments": "",
                "working_directory": "",
                "wake_to_run": True,
                "run_on_battery": True,
                "execution_limit_hours": 2,
                "multiple_instances": "IgnoreNew",
            }
        else:
            raise
    if not isinstance(result, dict):
        raise RuntimeError("计划任务脚本返回了无效配置")
    return _with_config_override(
        _with_detected_default_program(result),
        override_file=target_override,
        config_path=config_path,
        schedule_file=target_schedule,
    )


def _with_config_override(
    config: dict[str, object],
    *,
    override_file: Path | None = None,
    config_path: Path | None = None,
    schedule_file: Path | None = None,
) -> dict[str, object]:
    """附加计划任务的配置项复写列表、双调度模式字段与掩码后的中枢/WOL 配置。"""

    target_override = override_file or SCHEDULE_OVERRIDE_FILE
    app_config = _load_app_config(config_path, schedule_file)
    hub = app_config.hub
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
    normalized["current_config_options"] = _current_config_options(config_path, app_config=app_config)

    raw_wol = normalized.get("wol_sync")
    if hub.url:
        effective_wol = hub_to_wol_sync_config(hub)
    elif isinstance(raw_wol, dict):
        effective_wol = raw_wol
    else:
        effective_wol = None
    masked_wol = mask_wol_sync_config(effective_wol)
    normalized["wol_sync"] = masked_wol

    saved_mode = str(normalized.get("schedule_mode") or "").strip().lower()
    if hub.url or hub.enabled:
        schedule_mode = hub.schedule_mode
    elif saved_mode in VALID_SCHEDULE_MODES:
        schedule_mode = saved_mode
    elif normalized.get("enabled"):
        schedule_mode = "local"
    else:
        schedule_mode = hub.schedule_mode

    normalized["schedule_mode"] = schedule_mode
    saved_action = str(normalized.get("scheduled_completion_action") or "").strip().lower()
    if hub.url or hub.enabled or saved_action not in VALID_COMPLETION_ACTIONS:
        normalized["scheduled_completion_action"] = hub.scheduled_completion_action
    else:
        normalized["scheduled_completion_action"] = saved_action

    raw_lead = normalized.get("lead_minutes")
    if hub.url or hub.enabled:
        lead_minutes = hub.lead_minutes
    elif raw_lead is not None:
        try:
            lead_minutes = _parse_lead_minutes(raw_lead)
        except ValueError:
            lead_minutes = hub.lead_minutes
    else:
        lead_minutes = int(masked_wol.get("lead_minutes", DEFAULT_WOL_LEAD_MINUTES))
    normalized["lead_minutes"] = lead_minutes

    if schedule_mode == "nas" and hub.url:
        if hub.scheduled_times:
            normalized["times"] = list(hub.scheduled_times)
            normalized["enabled"] = True
        elif not normalized.get("times"):
            normalized["times"] = []
    elif schedule_mode == "nas" and not normalized.get("times") and hub.scheduled_times:
        normalized["times"] = list(hub.scheduled_times)
    normalized["hub"] = hub.safe_dict()
    return normalized


def _current_config_options(
    config_path: Path | None = None,
    *,
    app_config: Config | None = None,
) -> list[dict[str, object]]:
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

    loaded = app_config if app_config is not None else Config.load(config_path)
    flatten(loaded.system.model_dump(mode="python"), "system")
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
    """验证并更新计划任务：支持 NAS 中枢调度与本机 Windows 计划任务双模式。"""

    target_schedule = schedule_file or SCHEDULE_CONFIG_FILE
    target_override = override_file or SCHEDULE_OVERRIDE_FILE
    target_config = _resolve_config_path(config_path, schedule_file)

    raw_mode = config.get("schedule_mode")
    explicit_mode = raw_mode is not None
    if explicit_mode:
        schedule_mode = str(raw_mode).strip().lower()
        if schedule_mode not in VALID_SCHEDULE_MODES:
            raise ValueError("调度模式无效，必须是 nas 或 local")
    else:
        schedule_mode = "local"

    if schedule_mode == "nas":
        return _set_nas_schedule_config(
            config,
            target_schedule=target_schedule,
            target_override=target_override,
            target_config=target_config,
            explicit_config_path=config_path,
        )

    return _set_local_schedule_config(
        config,
        target_schedule=target_schedule,
        target_override=target_override,
        target_config=target_config,
        explicit_config_path=config_path,
        sync_mode_to_config=explicit_mode,
    )


def _set_nas_schedule_config(
    config: dict[str, object],
    *,
    target_schedule: Path,
    target_override: Path,
    target_config: Path | None,
    explicit_config_path: Path | None,
) -> dict[str, object]:
    """保存 NAS 中枢调度计划，写入 config.yaml，自动移除旧 Windows 本机计划并同步至 NAS。"""

    enabled = bool(config.get("enabled", True))
    raw_times = config.get("times", [])
    if not isinstance(raw_times, list):
        raise ValueError("计划任务时间列表格式无效")
    times = sorted(set(str(value).strip() for value in raw_times if str(value).strip()))
    if enabled and (not times or any(not TIME_PATTERN.fullmatch(value) for value in times)):
        raise ValueError("至少设置一个有效的每日触发时间（HH:mm）")
    if any(not TIME_PATTERN.fullmatch(value) for value in times):
        raise ValueError("每日触发时间格式无效（HH:mm）")

    app_config = _load_app_config(explicit_config_path, target_schedule)
    existing_saved = _read_saved_schedule_config(target_schedule)
    existing_wol = existing_saved.get("wol_sync")

    raw_lead = config.get("lead_minutes")
    if raw_lead is None and isinstance(config.get("wol_sync"), dict):
        raw_lead = config["wol_sync"].get("lead_minutes")  # type: ignore[index]
    if raw_lead is None:
        raw_lead = app_config.hub.lead_minutes
    lead_minutes = _parse_lead_minutes(raw_lead)

    completion_action = str(
        config.get("scheduled_completion_action")
        or app_config.hub.scheduled_completion_action
        or "sleep"
    ).strip().lower()
    if completion_action not in VALID_COMPLETION_ACTIONS:
        raise ValueError("定时完成后电源动作无效")

    base_wol = (
        hub_to_wol_sync_config(app_config.hub)
        if app_config.hub.url
        else (existing_wol if isinstance(existing_wol, dict) else None)
    )
    wol_sync = normalize_wol_sync_config(config.get("wol_sync"), base_wol)
    wol_sync["lead_minutes"] = lead_minutes
    wol_sync["schedule_mode"] = "nas"
    wol_sync["scheduled_completion_action"] = completion_action

    # 持久化至 config.yaml
    if target_config is not None:
        hub_patch: dict[str, object] = {
            "schedule_mode": "nas",
            "lead_minutes": lead_minutes,
            "scheduled_times": times if enabled else [],
            "scheduled_completion_action": completion_action,
        }
        if wol_sync.get("url") and not app_config.hub.url:
            hub_patch["url"] = wol_sync["url"]
            hub_patch["enabled"] = bool(wol_sync.get("enabled", False))
            if wol_sync.get("token"):
                hub_patch["token"] = wol_sync["token"]
        ConfigStore(target_config).update_hub(hub_patch)
        app_config = Config.load(target_config)

    # 停用/移除旧的 Windows 本机计划任务防止双重触发
    windows_task_cleanup = remove_windows_scheduled_task()

    preserved = dict(existing_saved)
    preserved.update(
        {
            "schedule_mode": "nas",
            "enabled": enabled,
            "times": times,
            "lead_minutes": lead_minutes,
            "scheduled_completion_action": completion_action,
            "wol_sync": wol_sync,
        }
    )
    preserved = _with_detected_default_program(preserved)
    _atomic_write_text(
        target_schedule,
        json.dumps(preserved, ensure_ascii=False, indent=2) + "\n",
    )

    sync_source = (
        hub_to_wol_sync_config(app_config.hub) if app_config.hub.url else wol_sync
    )
    sync_source["lead_minutes"] = lead_minutes
    wol_sync_result: dict[str, object]
    try:
        wol_sync_result = sync_schedule_to_wol(
            sync_source,
            schedule_enabled=enabled,
            schedule_times=times,
            schedule_mode="nas",
            scheduled_completion_action=completion_action,
            server_chan_key=app_config.system.server_chan_key_value or None,
            server_chan_enabled=app_config.system.server_chan_enabled,
        )
    except Exception as exc:
        mlog.warning(f"计划时间同步到 NAS 中枢服务失败：{exc}")
        wol_sync_result = {"synced": False, "skipped": False, "error": str(exc)}

    response = _with_config_override(
        preserved,
        override_file=target_override,
        config_path=target_config if target_config is not None and target_config.is_file() else explicit_config_path,
        schedule_file=target_schedule,
    )
    response["wol_sync_result"] = wol_sync_result
    response["windows_task_cleanup"] = windows_task_cleanup
    return response


def _set_local_schedule_config(
    config: dict[str, object],
    *,
    target_schedule: Path,
    target_override: Path,
    target_config: Path | None,
    explicit_config_path: Path | None,
    sync_mode_to_config: bool,
) -> dict[str, object]:
    """验证并更新本机 Windows 计划任务的触发器、程序动作及运行规则。"""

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
        config_path=explicit_config_path,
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
            config_path=explicit_config_path,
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

    app_config = _load_app_config(explicit_config_path, target_schedule)
    existing_saved = _read_saved_schedule_config(target_schedule)
    existing_wol = existing_saved.get("wol_sync")
    base_wol = (
        hub_to_wol_sync_config(app_config.hub)
        if app_config.hub.url and config.get("wol_sync") is None
        else (existing_wol if isinstance(existing_wol, dict) else None)
    )
    wol_sync = normalize_wol_sync_config(config.get("wol_sync"), base_wol)
    if config.get("lead_minutes") is not None:
        wol_sync["lead_minutes"] = _parse_lead_minutes(config.get("lead_minutes"))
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
        "schedule_mode": "local",
        "enabled": enabled, "times": times,
        "program": source_path, "arguments": source_arguments,
        "action_program": path, "action_arguments": arguments,
        "working_directory": working_directory or (str(Path(source_path).parent) if source_path else ""),
        "wake_to_run": bool(config.get("wake_to_run", True)),
        "run_on_battery": bool(config.get("run_on_battery", True)),
        "execution_limit_hours": limit_hours, "multiple_instances": multiple,
        "config_overrides": config_overrides,
        "lead_minutes": wol_sync["lead_minutes"],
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

    if sync_mode_to_config and target_config is not None:
        ConfigStore(target_config).update_hub(
            {
                "schedule_mode": "local",
                "lead_minutes": int(wol_sync["lead_minutes"]),
            }
        )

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
            schedule_mode="local",
        )
    except Exception as exc:
        mlog.warning(f"计划时间同步到 NAS WOL 服务失败：{exc}")
        wol_sync_result = {"synced": False, "skipped": False, "error": str(exc)}
    response = _with_config_override(
        normalized,
        override_file=target_override,
        config_path=target_config if (sync_mode_to_config and target_config is not None and target_config.is_file()) else explicit_config_path,
        schedule_file=target_schedule,
    )
    response["wol_sync_result"] = wol_sync_result
    return response


def sync_wol_schedule(
    config: dict[str, object] | None = None,
    *,
    schedule_file: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, object]:
    """手动立即同步当前计划任务时间与调度模式到 NAS 中枢服务。"""

    saved = _read_saved_schedule_config(schedule_file)
    app_config = _load_app_config(config_path, schedule_file)
    existing_wol = saved.get("wol_sync")
    hub_wol = hub_to_wol_sync_config(app_config.hub) if app_config.hub.url else None
    source = dict(config or {})
    wol_raw = source.get("wol_sync") if "wol_sync" in source else (hub_wol or existing_wol)
    wol_sync = normalize_wol_sync_config(
        wol_raw,
        hub_wol or (existing_wol if isinstance(existing_wol, dict) else None),
    )
    if source.get("lead_minutes") is not None:
        wol_sync["lead_minutes"] = _parse_lead_minutes(source.get("lead_minutes"))
    if not wol_sync.get("url"):
        raise ValueError("请先在「设置 → 中枢服务（NAS）」填写中枢服务地址")
    schedule_enabled = bool(source.get("enabled", saved.get("enabled", True)))
    raw_times = source.get("times", saved.get("times", app_config.hub.scheduled_times))
    if not isinstance(raw_times, list):
        raise ValueError("计划任务时间列表格式无效")
    times = sorted(set(str(value).strip() for value in raw_times if str(value).strip()))
    if schedule_enabled and (not times or any(not TIME_PATTERN.fullmatch(value) for value in times)):
        raise ValueError("至少设置一个有效的每日触发时间（HH:mm）")
    schedule_mode = str(
        source.get("schedule_mode")
        or saved.get("schedule_mode")
        or app_config.hub.schedule_mode
        or "nas"
    ).strip().lower()
    if schedule_mode not in VALID_SCHEDULE_MODES:
        schedule_mode = "nas"
    completion_action = str(
        source.get("scheduled_completion_action")
        or saved.get("scheduled_completion_action")
        or app_config.hub.scheduled_completion_action
        or "sleep"
    ).strip().lower()
    if completion_action not in VALID_COMPLETION_ACTIONS:
        completion_action = "sleep"
    return sync_schedule_to_wol(
        {**wol_sync, "enabled": True},
        schedule_enabled=schedule_enabled,
        schedule_times=times,
        schedule_mode=schedule_mode,
        scheduled_completion_action=completion_action,
        server_chan_key=app_config.system.server_chan_key_value or None,
        server_chan_enabled=app_config.system.server_chan_enabled,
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
