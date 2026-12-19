"""MaaEnd（config/mxu-MaaEnd.json）真实配置解析、脱敏视图与安全原子补丁器。"""

from __future__ import annotations

import copy
import json
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from autogame.runtime.process import find_processes
from autogame.tasks.maa_config import (
    ScriptConfigConflictError,
    ScriptConfigError,
    ScriptRunningError,
    _atomic_write_json_with_backup,
    compute_config_revision,
)


FORBIDDEN_MAAEND_SETTINGS_KEYS: frozenset[str] = frozenset({"mirrorChyan"})

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "mirrorchyan",
    "cdk",
    "token",
    "secret",
    "password",
    "apikey",
    "webhook",
    "sendkey",
    "cookie",
)

_CONTROL_TASK_LABELS: dict[str, str] = {
    "__MXU_STARTUP__": "启动程序",
    "__MXU_KILLPROC__": "结束进程",
    "__MXU_STOP__": "停止脚本",
    "__MXU_SHUTDOWN__": "系统电源动作",
    "__MXU_DELAY__": "等待延迟",
}

_TRAILING_COMMA_PATTERN = re.compile(r",(\s*[}\]])")


def _is_sensitive_key(key: str) -> bool:
    lowered = str(key or "").strip().lower()
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


def strip_jsonc(text: str) -> str:
    """移除 JSONC 中的 // 行注释、/* */ 块注释与尾部多余逗号（不破坏字符串内容）。"""

    result: list[str] = []
    in_string = False
    escaped = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if in_string:
            result.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue

        if char == '"':
            in_string = True
            result.append(char)
            index += 1
            continue

        if char == "/" and index + 1 < length and text[index + 1] == "/":
            index += 2
            while index < length and text[index] not in "\r\n":
                index += 1
            continue

        if char == "/" and index + 1 < length and text[index + 1] == "*":
            index += 2
            while index + 1 < length and not (text[index] == "*" and text[index + 1] == "/"):
                index += 1
            index = min(length, index + 2)
            continue

        result.append(char)
        index += 1

    without_comments = "".join(result)
    # 仅在字符串外清除尾逗号：逐字符扫描确保不误伤字符串内 ",}" 或 ",]"。
    out: list[str] = []
    in_string = False
    escaped = False
    i = 0
    n = len(without_comments)
    while i < n:
        ch = without_comments[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and without_comments[j] in " \t\r\n":
                j += 1
            if j < n and without_comments[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def load_jsonc_file(path: Path) -> Any:
    """读取 JSON / JSONC 文件（兼容 UTF-8 BOM）。"""

    text = path.read_text(encoding="utf-8-sig")
    return json.loads(strip_jsonc(text))


def resolve_maaend_config_path(script_path: str | Path | None) -> Path | None:
    """根据 MaaEnd 可执行文件路径、安装目录或配置文件路径解析 config/mxu-MaaEnd.json。"""

    if script_path is None:
        return None
    raw = str(script_path).strip()
    if not raw:
        return None
    path = Path(raw)
    if path.suffix.lower() == ".json":
        return path
    if path.is_dir():
        return path / "config" / "mxu-MaaEnd.json"
    return path.parent / "config" / "mxu-MaaEnd.json"


def _resolve_maaend_root(config_path: Path) -> Path:
    if config_path.parent.name.lower() == "config":
        return config_path.parent.parent
    return config_path.parent


def is_maaend_running(script_path: str | Path | None = None) -> bool:
    """检查 MaaEnd.exe 当前是否正在运行。"""

    executable = None
    if script_path is not None:
        candidate = Path(str(script_path))
        if candidate.suffix.lower() == ".exe" and candidate.exists():
            executable = candidate
    return bool(find_processes("MaaEnd.exe", executable_path=executable) or find_processes("MaaEnd.exe"))


def _resolve_locale_text(value: Any, locales: Mapping[str, str]) -> str:
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    if not stripped:
        return ""
    if stripped.startswith("$"):
        key = stripped[1:]
        localized = locales.get(key)
        if isinstance(localized, str) and localized.strip():
            return localized.strip()
        return key
    return stripped


def _load_maaend_metadata(root: Path) -> dict[str, Any]:
    """从 interface.json、tasks/*.json 和 locales/interface/zh_cn.json 提取元信息。"""

    locales: dict[str, str] = {}
    locale_path = root / "locales" / "interface" / "zh_cn.json"
    if locale_path.is_file():
        try:
            raw_locales = load_jsonc_file(locale_path)
            if isinstance(raw_locales, Mapping):
                locales = {
                    str(k): str(v)
                    for k, v in raw_locales.items()
                    if isinstance(v, str)
                }
        except (OSError, ValueError):
            pass

    task_defs: dict[str, dict[str, Any]] = {}
    option_defs: dict[str, dict[str, Any]] = {}
    interface_version = ""

    def ingest_definition_doc(doc: Any) -> None:
        nonlocal interface_version
        if not isinstance(doc, Mapping):
            return
        if not interface_version and isinstance(doc.get("version"), str):
            interface_version = doc["version"].strip()

        raw_tasks = doc.get("task")
        if isinstance(raw_tasks, Mapping):
            raw_tasks = [raw_tasks]
        if isinstance(raw_tasks, list):
            for task_item in raw_tasks:
                if not isinstance(task_item, Mapping):
                    continue
                name = str(task_item.get("name") or "").strip()
                entry = str(task_item.get("entry") or "").strip()
                label = _resolve_locale_text(task_item.get("label"), locales) or name or entry
                opt_order = [
                    str(o).strip()
                    for o in (task_item.get("option") or [])
                    if isinstance(o, str) and o.strip()
                ] if isinstance(task_item.get("option"), list) else []
                record = {
                    "name": name or entry,
                    "entry": entry or name,
                    "label": label,
                    "option_order": opt_order,
                }
                if name:
                    task_defs[name] = record
                if entry and entry not in task_defs:
                    task_defs[entry] = record

        raw_options = doc.get("option")
        if isinstance(raw_options, Mapping):
            for opt_key, opt_val in raw_options.items():
                if not isinstance(opt_val, Mapping):
                    continue
                key_str = str(opt_key).strip()
                if not key_str or _is_sensitive_key(key_str):
                    continue
                opt_label = _resolve_locale_text(opt_val.get("label"), locales) or key_str
                opt_type = str(opt_val.get("type") or "").strip().lower()
                cases: list[dict[str, Any]] = []
                raw_cases = opt_val.get("cases")
                if isinstance(raw_cases, list):
                    for case in raw_cases:
                        if not isinstance(case, Mapping):
                            continue
                        case_name = str(case.get("name") or "").strip()
                        if not case_name:
                            continue
                        case_label = _resolve_locale_text(case.get("label"), locales) or case_name
                        cases.append({"value": case_name, "label": case_label})
                inputs_meta: dict[str, str] = {}
                raw_inputs = opt_val.get("inputs")
                if isinstance(raw_inputs, list):
                    for inp in raw_inputs:
                        if not isinstance(inp, Mapping):
                            continue
                        inp_name = str(inp.get("name") or "").strip()
                        if inp_name:
                            inputs_meta[inp_name] = (
                                _resolve_locale_text(inp.get("label"), locales) or inp_name
                            )
                option_defs[key_str] = {
                    "label": opt_label,
                    "type": opt_type,
                    "cases": cases,
                    "inputs": inputs_meta,
                }

    interface_path = root / "interface.json"
    if interface_path.is_file():
        try:
            ingest_definition_doc(load_jsonc_file(interface_path))
        except (OSError, ValueError):
            pass

    tasks_dir = root / "tasks"
    if tasks_dir.is_dir():
        try:
            task_files = sorted(tasks_dir.glob("*.json"))
        except OSError:
            task_files = []
        for task_file in task_files:
            try:
                ingest_definition_doc(load_jsonc_file(task_file))
            except (OSError, ValueError):
                continue

    return {
        "version": interface_version,
        "locales": locales,
        "tasks": task_defs,
        "options": option_defs,
    }


def _map_option_to_fields(
    opt_key: str,
    raw_entry: Any,
    option_meta: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    if _is_sensitive_key(opt_key):
        return []

    label = str(option_meta.get("label") if option_meta else "") or opt_key
    meta_cases = list(option_meta.get("cases") or []) if option_meta else []
    meta_inputs = dict(option_meta.get("inputs") or {}) if option_meta else {}
    meta_type = str(option_meta.get("type") if option_meta else "").strip().lower()

    if isinstance(raw_entry, Mapping) and "type" in raw_entry and "value" in raw_entry:
        raw_type = str(raw_entry.get("type") or meta_type).strip().lower()
        value = raw_entry.get("value")
    elif isinstance(raw_entry, Mapping) and "value" in raw_entry and len(raw_entry) <= 2:
        raw_type = meta_type
        value = raw_entry.get("value")
    else:
        raw_type = meta_type
        value = raw_entry

    if not raw_type:
        if isinstance(value, bool):
            raw_type = "switch"
        elif isinstance(value, list):
            raw_type = "checkbox"
        elif meta_cases:
            raw_type = "select"
        else:
            raw_type = "input"

    if raw_type == "switch":
        return [
            {
                "key": opt_key,
                "label": label,
                "control": "switch",
                "value": bool(value),
                "options": [],
                "readonly": False,
            }
        ]

    if raw_type == "select":
        str_val = str(value if value is not None else "")
        options = [dict(c) for c in meta_cases]
        if str_val and str_val not in {opt["value"] for opt in options}:
            options.append({"value": str_val, "label": str_val})
        return [
            {
                "key": opt_key,
                "label": label,
                "control": "select",
                "value": str_val,
                "options": options,
                "readonly": False,
            }
        ]

    if raw_type == "checkbox":
        vals = [str(v) for v in value] if isinstance(value, list) else []
        options = [dict(c) for c in meta_cases]
        existing_values = {opt["value"] for opt in options}
        for v in vals:
            if v not in existing_values:
                options.append({"value": v, "label": v})
                existing_values.add(v)
        return [
            {
                "key": opt_key,
                "label": label,
                "control": "checkbox",
                "value": vals,
                "options": options,
                "readonly": False,
            }
        ]

    if raw_type == "input":
        if isinstance(value, Mapping):
            sub_fields: list[dict[str, Any]] = []
            for sub_key, sub_val in value.items():
                sub_key_str = str(sub_key)
                if _is_sensitive_key(sub_key_str):
                    continue
                sub_label = meta_inputs.get(sub_key_str, sub_key_str)
                full_label = f"{label} · {sub_label}" if sub_label != label else label
                sub_fields.append(
                    {
                        "key": f"{opt_key}.{sub_key_str}",
                        "label": full_label,
                        "control": "text",
                        "value": "" if sub_val is None else str(sub_val),
                        "options": [],
                        "readonly": False,
                    }
                )
            return sub_fields
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return [
                {
                    "key": opt_key,
                    "label": label,
                    "control": "number",
                    "value": value,
                    "options": [],
                    "readonly": False,
                }
            ]
        return [
            {
                "key": opt_key,
                "label": label,
                "control": "text",
                "value": "" if value is None else str(value),
                "options": [],
                "readonly": False,
            }
        ]

    return [
        {
            "key": opt_key,
            "label": label,
            "control": "readonly",
            "value": str(value if value is not None else ""),
            "options": [],
            "readonly": True,
        }
    ]


def _summarize_maaend_task(
    task_name: str,
    category: str,
    fields: list[dict[str, Any]],
) -> str:
    if category == "control":
        return "流程控制步骤"
    if not fields:
        return "无附加参数"
    parts: list[str] = []
    for field in fields:
        control = field["control"]
        val = field["value"]
        label = field["label"]
        if control == "switch":
            if val:
                parts.append(label)
        elif control == "select":
            opt_map = {opt["value"]: opt["label"] for opt in field.get("options") or []}
            if val:
                parts.append(f"{label}：{opt_map.get(val, val)}")
        elif control == "checkbox":
            if isinstance(val, list) and val:
                opt_map = {opt["value"]: opt["label"] for opt in field.get("options") or []}
                shown = "、".join(str(opt_map.get(v, v)) for v in val[:3])
                if len(val) > 3:
                    shown += f" 等{len(val)}项"
                parts.append(f"{label}：{shown}")
        elif control in {"text", "number"} and str(val).strip():
            parts.append(f"{label}：{val}")
        if len(parts) >= 2:
            break
    return " · ".join(parts) if parts else f"{len(fields)} 项参数"


def _resolve_active_instance(
    data: Mapping[str, Any],
    instances: list[dict[str, Any]],
    requested_profile: str | None = None,
) -> dict[str, Any] | None:
    if not instances:
        return None
    by_id = {str(inst.get("id") or ""): inst for inst in instances if isinstance(inst, Mapping)}
    if requested_profile and requested_profile in by_id:
        return by_id[requested_profile]
    settings = data.get("settings")
    auto_id = (
        str(settings.get("autoStartInstanceId") or "").strip()
        if isinstance(settings, Mapping)
        else ""
    )
    if auto_id and auto_id in by_id:
        return by_id[auto_id]
    last_id = str(data.get("lastActiveInstanceId") or "").strip()
    if last_id and last_id in by_id:
        return by_id[last_id]
    return instances[0]


def _read_maaend_task_enabled(raw_task: Mapping[str, Any], controller_name: str) -> bool:
    ebc = raw_task.get("enabledByController")
    if controller_name and isinstance(ebc, Mapping) and controller_name in ebc:
        return bool(ebc[controller_name])
    return bool(raw_task.get("enabled", False))


def load_maaend_config_view(
    script_path_or_config: str | Path | None,
    *,
    profile_id: str | None = None,
) -> dict[str, Any]:
    """将 MaaEnd config/mxu-MaaEnd.json 解析为严格脱敏的统一脚本配置视图。"""

    empty: dict[str, Any] = {
        "script": "maaend",
        "available": False,
        "revision": "",
        "version": "",
        "client_type": "",
        "profile_label": "配置实例",
        "active_profile": "",
        "profiles": [],
        "tasks": [],
    }
    config_path = resolve_maaend_config_path(script_path_or_config)
    if config_path is None or not config_path.is_file():
        return empty

    try:
        raw_bytes = config_path.read_bytes()
        data = json.loads(strip_jsonc(raw_bytes.decode("utf-8-sig")))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        empty["error"] = f"无法读取 MaaEnd 配置文件：{exc}"
        return empty

    if not isinstance(data, dict):
        empty["error"] = "MaaEnd 配置文件根节点格式无效"
        return empty

    revision = compute_config_revision(raw_bytes)
    root = _resolve_maaend_root(config_path)
    meta = _load_maaend_metadata(root)
    version = str(meta.get("version") or data.get("version") or "").strip()

    raw_instances = data.get("instances")
    instances = [item for item in raw_instances if isinstance(item, dict)] if isinstance(raw_instances, list) else []
    profiles = [
        {
            "id": str(inst.get("id") or ""),
            "name": str(inst.get("name") or inst.get("id") or ""),
        }
        for inst in instances
        if str(inst.get("id") or "")
    ]

    active_inst = _resolve_active_instance(data, instances, requested_profile=profile_id)
    active_profile = str(active_inst.get("id") or "") if active_inst else ""
    client_type = str(active_inst.get("resourceName") or "").strip() if active_inst else ""
    controller_name = str(active_inst.get("controllerName") or "").strip() if active_inst else ""

    task_defs: dict[str, dict[str, Any]] = meta.get("tasks", {})
    option_defs: dict[str, dict[str, Any]] = meta.get("options", {})

    tasks: list[dict[str, Any]] = []
    raw_tasks = active_inst.get("tasks") if isinstance(active_inst, Mapping) else []
    if isinstance(raw_tasks, list):
        for index, raw_task in enumerate(raw_tasks):
            if not isinstance(raw_task, Mapping):
                continue
            task_id = str(raw_task.get("id") or f"task-{index}")
            task_name = str(raw_task.get("taskName") or "").strip() or f"Task{index}"
            is_control = task_name.startswith("__MXU_")
            category = "control" if is_control else "task"

            tdef = task_defs.get(task_name)
            if tdef and tdef.get("label"):
                display_name = str(tdef["label"])
            elif task_name in _CONTROL_TASK_LABELS:
                display_name = _CONTROL_TASK_LABELS[task_name]
            else:
                display_name = task_name

            raw_options = raw_task.get("optionValues")
            option_values = raw_options if isinstance(raw_options, Mapping) else {}
            ordered_keys: list[str] = []
            if tdef and tdef.get("option_order"):
                for key in tdef["option_order"]:
                    if key in option_values and key not in ordered_keys:
                        ordered_keys.append(key)
            for key in option_values:
                key_str = str(key)
                if key_str not in ordered_keys:
                    ordered_keys.append(key_str)

            fields: list[dict[str, Any]] = []
            for opt_key in ordered_keys:
                fields.extend(
                    _map_option_to_fields(opt_key, option_values[opt_key], option_defs.get(opt_key))
                )

            tasks.append(
                {
                    "id": task_id,
                    "task_type": task_name,
                    "name": display_name,
                    "default_name": display_name,
                    "enabled": _read_maaend_task_enabled(raw_task, controller_name),
                    "category": category,
                    "summary": _summarize_maaend_task(task_name, category, fields),
                    "editable": True,
                    "fields": fields,
                }
            )

    return {
        "script": "maaend",
        "available": True,
        "revision": revision,
        "version": version,
        "client_type": client_type,
        "profile_label": "配置实例",
        "active_profile": active_profile,
        "profiles": profiles,
        "tasks": tasks,
    }


def _apply_option_value(
    option_values: dict[str, Any],
    field_key: str,
    new_value: Any,
    field_specs: Mapping[str, Mapping[str, Any]],
) -> None:
    if _is_sensitive_key(field_key):
        raise ValueError(f"禁止修改敏感字段：{field_key}")

    spec = field_specs.get(field_key)
    if spec is None:
        raise ValueError(f"不支持修改 MaaEnd 选项：{field_key}")
    if spec.get("readonly") or spec.get("control") == "readonly":
        raise ValueError(f"字段 {field_key} 为只读字段，不允许修改")

    control = str(spec["control"])
    if control == "switch":
        if not isinstance(new_value, bool):
            raise ValueError(f"字段 {field_key} 必须为布尔值")
        coerced: Any = new_value
    elif control == "select":
        if not isinstance(new_value, str):
            raise ValueError(f"字段 {field_key} 必须为字符串选项")
        options = spec.get("options") or []
        allowed = {str(opt["value"]) for opt in options if isinstance(opt, Mapping) and "value" in opt}
        if allowed and new_value not in allowed:
            raise ValueError(f"字段 {field_key} 的值 {new_value!r} 不在允许候选项中")
        coerced = new_value
    elif control == "checkbox":
        if not isinstance(new_value, list) or not all(isinstance(v, str) for v in new_value):
            raise ValueError(f"字段 {field_key} 必须为字符串列表")
        options = spec.get("options") or []
        allowed = {str(opt["value"]) for opt in options if isinstance(opt, Mapping) and "value" in opt}
        if allowed:
            invalid = [v for v in new_value if v not in allowed]
            if invalid:
                raise ValueError(f"字段 {field_key} 包含无效多选项：{invalid}")
        coerced = list(new_value)
    elif control == "number":
        if isinstance(new_value, bool) or not isinstance(new_value, (int, float)):
            raise ValueError(f"字段 {field_key} 必须为数字")
        coerced = new_value
    elif control == "text":
        if not isinstance(new_value, str):
            raise ValueError(f"字段 {field_key} 必须为字符串")
        coerced = new_value
    else:
        raise ValueError(f"不支持修改控件类型 {control}（字段 {field_key}）")

    # 兼容 multi-input 展平键 "opt_key.sub_key"
    if "." in field_key and field_key not in option_values:
        parent_key, sub_key = field_key.split(".", 1)
        if parent_key in option_values:
            existing_parent = option_values[parent_key]
            if isinstance(existing_parent, dict) and isinstance(existing_parent.get("value"), dict):
                existing_parent["value"][sub_key] = coerced
                return
            if isinstance(existing_parent, dict):
                existing_parent[sub_key] = coerced
                return

    existing = option_values.get(field_key)
    if isinstance(existing, dict) and "value" in existing:
        existing["value"] = coerced
    else:
        option_values[field_key] = coerced


def apply_maaend_config_patch(
    script_path_or_config: str | Path,
    patch: Mapping[str, Any],
    *,
    base_revision: str | None = None,
    is_running_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """校验并安全原子应用 MaaEnd 配置补丁（进程运行中拒绝写回，写前备份 .bak）。"""

    if not isinstance(patch, Mapping):
        raise ValueError("MaaEnd 配置补丁必须是对象")

    running_checker = is_running_fn or (lambda: is_maaend_running(script_path_or_config))
    if running_checker():
        raise ScriptRunningError("MaaEnd.exe 正在运行，已拒绝修改配置文件")

    config_path = resolve_maaend_config_path(script_path_or_config)
    if config_path is None or not config_path.is_file():
        raise FileNotFoundError(f"未找到 MaaEnd 配置文件：{config_path}")

    for key in patch:
        if key in FORBIDDEN_MAAEND_SETTINGS_KEYS or key == "settings" or _is_sensitive_key(str(key)):
            raise ValueError(f"禁止通过补丁修改受保护字段：{key}")

    raw_bytes = config_path.read_bytes()
    current_revision = compute_config_revision(raw_bytes)
    expected_revision = base_revision or (
        str(patch.get("base_revision") or "").strip() or None
    )
    if expected_revision and expected_revision != current_revision:
        raise ScriptConfigConflictError(
            f"MaaEnd 配置版本冲突（期望 {expected_revision}，当前 {current_revision}）"
        )

    data = json.loads(strip_jsonc(raw_bytes.decode("utf-8-sig")))
    if not isinstance(data, dict):
        raise ValueError("MaaEnd 配置文件根节点格式无效")

    updated = copy.deepcopy(data)
    instances = updated.get("instances")
    if not isinstance(instances, list):
        raise ValueError("MaaEnd 配置文件缺少 instances 列表")

    instances_by_id: dict[str, dict[str, Any]] = {
        str(inst.get("id") or ""): inst
        for inst in instances
        if isinstance(inst, dict) and str(inst.get("id") or "")
    }

    requested_profile = patch.get("active_profile")
    if requested_profile is not None:
        profile_str = str(requested_profile).strip()
        if profile_str not in instances_by_id:
            raise ValueError(f"MaaEnd 配置实例不存在：{profile_str}")
        settings = updated.get("settings")
        if not isinstance(settings, dict):
            settings = {}
            updated["settings"] = settings
        # 切换实例时必须同步更新 settings.autoStartInstanceId 和 lastActiveInstanceId
        settings["autoStartInstanceId"] = profile_str
        updated["lastActiveInstanceId"] = profile_str

    active_inst = _resolve_active_instance(updated, [inst for inst in instances if isinstance(inst, dict)])
    if active_inst is None:
        raise ValueError("MaaEnd 配置中没有可用的实例")

    task_patches = patch.get("tasks")
    if task_patches is not None:
        if not isinstance(task_patches, list):
            raise ValueError("tasks 补丁必须是列表")

        root = _resolve_maaend_root(config_path)
        meta = _load_maaend_metadata(root)
        option_defs = meta.get("options", {})
        controller_name = str(active_inst.get("controllerName") or "").strip()

        raw_tasks = active_inst.get("tasks")
        if not isinstance(raw_tasks, list):
            raise ValueError("当前 MaaEnd 实例缺少 tasks 列表")

        tasks_by_id: dict[str, dict[str, Any]] = {}
        for idx, raw_task in enumerate(raw_tasks):
            if isinstance(raw_task, dict):
                tid = str(raw_task.get("id") or f"task-{idx}")
                tasks_by_id[tid] = raw_task

        for item in task_patches:
            if not isinstance(item, Mapping):
                raise ValueError("任务补丁项必须是对象")
            task_id = str(item.get("id") or "").strip()
            raw_task = tasks_by_id.get(task_id)
            if raw_task is None:
                raise ValueError(f"未找到目标 MaaEnd 任务：{task_id}")

            if "enabled" in item:
                if not isinstance(item["enabled"], bool):
                    raise ValueError(f"任务 {task_id} 的 enabled 必须为布尔值")
                raw_task["enabled"] = item["enabled"]
                # 修改任务 enabled 时同步更新 enabledByController[controllerName]
                ebc = raw_task.get("enabledByController")
                if not isinstance(ebc, dict):
                    ebc = {}
                    raw_task["enabledByController"] = ebc
                if controller_name:
                    ebc[controller_name] = item["enabled"]

            fields_patch = item.get("fields")
            if fields_patch is not None:
                if not isinstance(fields_patch, Mapping):
                    raise ValueError(f"任务 {task_id} 的 fields 必须是对象")
                option_values = raw_task.get("optionValues")
                if not isinstance(option_values, dict):
                    option_values = {}
                    raw_task["optionValues"] = option_values

                # 构建当前任务字段规格映射用于强类型与候选项校验
                field_specs: dict[str, dict[str, Any]] = {}
                for opt_key, opt_val in option_values.items():
                    for spec in _map_option_to_fields(str(opt_key), opt_val, option_defs.get(str(opt_key))):
                        field_specs[spec["key"]] = spec

                for field_key, field_val in fields_patch.items():
                    _apply_option_value(option_values, str(field_key), field_val, field_specs)

    _atomic_write_json_with_backup(config_path, raw_bytes, updated)
    return load_maaend_config_view(config_path)


__all__ = [
    "FORBIDDEN_MAAEND_SETTINGS_KEYS",
    "ScriptConfigConflictError",
    "ScriptConfigError",
    "ScriptRunningError",
    "apply_maaend_config_patch",
    "is_maaend_running",
    "load_jsonc_file",
    "load_maaend_config_view",
    "resolve_maaend_config_path",
    "strip_jsonc",
]
