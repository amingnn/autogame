"""MAA（config/gui.new.json）真实配置解析、脱敏视图与安全原子补丁器。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from autogame.runtime.process import find_processes


class ScriptConfigError(RuntimeError):
    """脚本配置解析或写回异常基类。"""


class ScriptRunningError(ScriptConfigError):
    """目标脚本进程正在运行，拒绝写回配置。"""


class ScriptConfigConflictError(ScriptConfigError):
    """脚本配置版本号已过期（发生并发修改冲突）。"""


FORBIDDEN_MAA_GUI_KEYS: frozenset[str] = frozenset(
    {
        "ExternalNotification",
        "RemoteControl",
        "ConnectSettings",
        "ThirdParty",
    }
)

FORBIDDEN_MAA_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "GitHubToken",
        "MirrorChyanCdk",
    }
)

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "externalnotification",
    "remotecontrol",
    "connectsettings",
    "thirdparty",
    "githubtoken",
    "mirrorchyancdk",
    "mirrorchyan",
    "webhook",
    "sendkey",
    "password",
    "secret",
    "apikey",
    "cookie",
    "token",
    "cdk",
)

_ENABLED_KEYS: tuple[str, ...] = ("IsEnable", "IsEnabled", "Enable", "IsChecked", "Enabled")

_TASK_TYPE_MAP: dict[str, tuple[str, str]] = {
    "StartUpTask": ("StartUp", "开始唤醒"),
    "StartUp": ("StartUp", "开始唤醒"),
    "RecruitTask": ("Recruit", "自动公招"),
    "Recruit": ("Recruit", "自动公招"),
    "InfrastTask": ("Infrast", "基建换班"),
    "Infrast": ("Infrast", "基建换班"),
    "MallTask": ("Mall", "信用收支"),
    "Mall": ("Mall", "信用收支"),
    "FightTask": ("Fight", "刷理智"),
    "Fight": ("Fight", "刷理智"),
    "DepotMaintainTask": ("DepotMaintain", "仓库库存保持"),
    "DepotMaintain": ("DepotMaintain", "仓库库存保持"),
    "AwardTask": ("Award", "领取奖励"),
    "Award": ("Award", "领取奖励"),
    "UserDataUpdateTask": ("UserDataUpdate", "更新数据"),
    "UserDataUpdate": ("UserDataUpdate", "更新数据"),
}

_CLIENT_TYPE_OPTIONS: list[dict[str, Any]] = [
    {"value": "Official", "label": "官服 (Official)"},
    {"value": "Bilibili", "label": "B服 (Bilibili)"},
    {"value": "YoStarEN", "label": "美服 (YoStarEN)"},
    {"value": "YoStarJP", "label": "日服 (YoStarJP)"},
    {"value": "YoStarKR", "label": "韩服 (YoStarKR)"},
    {"value": "Txwy", "label": "繁中服 (Txwy)"},
]

_INFRAST_ROOM_OPTIONS: list[dict[str, Any]] = [
    {"value": "Mfg", "label": "制造站"},
    {"value": "Trade", "label": "贸易站"},
    {"value": "Power", "label": "发电站"},
    {"value": "Control", "label": "控制中枢"},
    {"value": "Reception", "label": "会客室"},
    {"value": "Office", "label": "办公室"},
    {"value": "Dorm", "label": "宿舍"},
    {"value": "Training", "label": "训练室"},
]

_INFRAST_MODE_OPTIONS: list[dict[str, Any]] = [
    {"value": 0, "label": "常规模式"},
    {"value": 10000, "label": "自定义排班"},
    {"value": 20000, "label": "一键轮换"},
]

_RECRUIT_STAR_OPTIONS: list[dict[str, Any]] = [
    {"value": 3, "label": "3 星"},
    {"value": 4, "label": "4 星"},
    {"value": 5, "label": "5 星"},
    {"value": 6, "label": "6 星"},
]


def _is_sensitive_key(key: str) -> bool:
    lowered = str(key or "").strip().lower()
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


def resolve_maa_config_path(script_path: str | Path | None) -> Path | None:
    """根据 MAA 可执行文件路径、安装目录或配置文件路径解析 config/gui.new.json。"""

    if script_path is None:
        return None
    raw = str(script_path).strip()
    if not raw:
        return None
    path = Path(raw)
    if path.suffix.lower() == ".json":
        return path
    if path.is_dir():
        return path / "config" / "gui.new.json"
    return path.parent / "config" / "gui.new.json"


def compute_config_revision(raw_bytes: bytes) -> str:
    """计算配置文件的 SHA-256 前 16 位版本号。"""

    return hashlib.sha256(raw_bytes).hexdigest()[:16]


def is_maa_running(script_path: str | Path | None = None) -> bool:
    """检查 MAA.exe 当前是否正在运行。"""

    executable = None
    if script_path is not None:
        candidate = Path(str(script_path))
        if candidate.suffix.lower() == ".exe" and candidate.exists():
            executable = candidate
    return bool(find_processes("MAA.exe", executable_path=executable) or find_processes("MAA.exe"))


def _normalize_task_type(raw_task: Mapping[str, Any]) -> tuple[str, str, bool]:
    raw_type = str(raw_task.get("$type") or "").strip()
    short = raw_type.split(",", 1)[0].rsplit(".", 1)[-1].strip()
    if short in _TASK_TYPE_MAP:
        task_type, default_name = _TASK_TYPE_MAP[short]
        return task_type, default_name, True
    task_type_field = str(raw_task.get("TaskType") or "").strip()
    if task_type_field in _TASK_TYPE_MAP:
        task_type, default_name = _TASK_TYPE_MAP[task_type_field]
        return task_type, default_name, True
    fallback_raw = short or task_type_field
    fallback_type = (
        fallback_raw.removesuffix("Task")
        if fallback_raw.endswith("Task")
        else (fallback_raw or "Unknown")
    )
    return fallback_type, fallback_type, False


def _read_enabled(raw_task: Mapping[str, Any]) -> bool:
    for key in _ENABLED_KEYS:
        if key in raw_task:
            return bool(raw_task[key])
    return True


def _write_enabled(raw_task: dict[str, Any], value: bool) -> None:
    for key in _ENABLED_KEYS:
        if key in raw_task:
            raw_task[key] = value
            return
    raw_task["IsEnable"] = value


def _make_field(
    key: str,
    label: str,
    control: str,
    value: Any,
    *,
    options: list[dict[str, Any]] | None = None,
    readonly: bool = False,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "control": control,
        "value": value,
        "options": list(options) if options else [],
        "readonly": bool(readonly or control == "readonly"),
    }


def _normalize_str_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if "," in text:
            return [part.strip() for part in text.split(",") if part.strip()]
        return [text]
    return []


def _normalize_plan_list(raw_plans: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_plans, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw_plans:
        if not isinstance(item, Mapping):
            continue
        name = str(
            item.get("name")
            or item.get("Name")
            or item.get("ItemName")
            or item.get("Material")
            or item.get("item_name")
            or ""
        ).strip()
        raw_count = (
            item.get("count")
            if "count" in item
            else item.get("Count")
            if "Count" in item
            else item.get("Target")
            if "Target" in item
            else item.get("target", 0)
        )
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            count = 0
        if name:
            result.append({"name": name, "count": max(0, count)})
    return result


def _serialize_plan_list(
    new_plans: list[dict[str, Any]],
    existing_raw: Any,
) -> list[dict[str, Any]]:
    name_key = "Name"
    count_key = "Count"
    existing_by_name: dict[str, dict[str, Any]] = {}
    if isinstance(existing_raw, list):
        for item in existing_raw:
            if not isinstance(item, Mapping):
                continue
            for candidate in ("ItemName", "Name", "Material", "name"):
                if candidate in item:
                    name_key = candidate
                    break
            for candidate in ("Count", "Target", "count", "target"):
                if candidate in item:
                    count_key = candidate
                    break
            existing_name = str(item.get(name_key) or "").strip()
            if existing_name:
                existing_by_name[existing_name] = copy.deepcopy(dict(item))

    serialized: list[dict[str, Any]] = []
    for entry in new_plans:
        name = entry["name"]
        count = entry["count"]
        if name in existing_by_name:
            item = existing_by_name[name]
            item[name_key] = name
            item[count_key] = count
            serialized.append(item)
        else:
            serialized.append({name_key: name, count_key: count})
    return serialized


def _ensure_option_present(
    options: list[dict[str, Any]],
    value: Any,
) -> list[dict[str, Any]]:
    result = [dict(opt) for opt in options]
    if value not in {opt["value"] for opt in result}:
        result.append({"value": value, "label": str(value)})
    return result


def _build_fight_fields(raw_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        _make_field("StagePlan", "关卡名称", "stage_list", _normalize_str_list(raw_task.get("StagePlan"))),
        _make_field("IsStageManually", "手动输入关卡", "switch", bool(raw_task.get("IsStageManually", False))),
        _make_field("UseMedicine", "吃理智药", "switch", bool(raw_task.get("UseMedicine", False))),
        _make_field("MedicineCount", "理智药数量", "number", _safe_int(raw_task.get("MedicineCount"), 0)),
        _make_field("UseExpiringMedicine", "吃临期理智药", "switch", bool(raw_task.get("UseExpiringMedicine", False))),
        _make_field("MedicineExpireDays", "临期天数", "number", _safe_int(raw_task.get("MedicineExpireDays"), 7)),
        _make_field(
            "UseExpireMedicineForActivity",
            "活动期间才吃临期理智药",
            "switch",
            bool(raw_task.get("UseExpireMedicineForActivity", False)),
        ),
        _make_field("UseStone", "吃源石", "switch", bool(raw_task.get("UseStone", False))),
        _make_field("StoneCount", "源石数量", "number", _safe_int(raw_task.get("StoneCount"), 0)),
        _make_field("EnableTimesLimit", "限制刷图次数", "switch", bool(raw_task.get("EnableTimesLimit", False))),
        _make_field("TimesLimit", "刷图次数上限", "number", _safe_int(raw_task.get("TimesLimit"), 0)),
        _make_field("Series", "连战次数", "number", _safe_int(raw_task.get("Series"), 0)),
    ]


def _build_depot_fields(raw_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        _make_field("SkipDuringActivity", "活动期间跳过", "switch", bool(raw_task.get("SkipDuringActivity", False))),
        _make_field("PlanList", "库存保持计划", "plan_list", _normalize_plan_list(raw_task.get("PlanList"))),
    ]


def _build_infrast_fields(raw_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    if "Mode" in raw_task:
        mode_val = raw_task.get("Mode", 0)
        if isinstance(mode_val, int) and not isinstance(mode_val, bool):
            fields.append(
                _make_field(
                    "Mode",
                    "基建模式",
                    "select",
                    mode_val,
                    options=_ensure_option_present(_INFRAST_MODE_OPTIONS, mode_val),
                )
            )
        else:
            fields.append(_make_field("Mode", "基建模式", "text", str(mode_val)))
    fields.append(
        _make_field(
            "RoomList",
            "设施列表",
            "room_list",
            _normalize_str_list(raw_task.get("RoomList")),
            options=_INFRAST_ROOM_OPTIONS,
        )
    )
    fields.append(
        _make_field(
            "Filename",
            "自定义排班文件",
            "readonly",
            str(raw_task.get("Filename") or ""),
            readonly=True,
        )
    )
    optional_specs: tuple[tuple[str, str, str], ...] = (
        ("PlanIndex", "排班表索引", "number"),
        ("DormTrustEnabled", "宿舍信赖填充", "switch"),
        ("Replenish", "源石碎片补货", "switch"),
        ("MoodThreshold", "心情阈值", "number"),
        ("UseCustomInfrast", "使用自定义排班", "switch"),
        ("CustomInfrastEnabled", "启用自定义排班", "switch"),
    )
    for key, label, control in optional_specs:
        if key not in raw_task:
            continue
        val = raw_task[key]
        if control == "switch":
            fields.append(_make_field(key, label, "switch", bool(val)))
        elif control == "number":
            fields.append(_make_field(key, label, "number", _safe_number(val, 0)))
    if "DroneUsage" in raw_task:
        fields.append(_make_field("DroneUsage", "无人机用途", "text", str(raw_task["DroneUsage"])))
    return fields


def _build_startup_fields(raw_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    if "ClientType" in raw_task:
        client = str(raw_task.get("ClientType") or "Official")
        fields.append(
            _make_field(
                "ClientType",
                "客户端类型",
                "select",
                client,
                options=_ensure_option_present(_CLIENT_TYPE_OPTIONS, client),
            )
        )
    specs: tuple[tuple[str, str, str], ...] = (
        ("StartEmulator", "自动启动模拟器", "switch"),
        ("StartGame", "自动启动游戏", "switch"),
        ("CloseGame", "完成后关闭游戏", "switch"),
        ("AutoClose", "完成后自动关闭", "switch"),
        ("CloseEmulator", "完成后关闭模拟器", "switch"),
        ("AccountName", "账号名称", "text"),
    )
    for key, label, control in specs:
        if key not in raw_task:
            continue
        val = raw_task[key]
        if control == "switch":
            fields.append(_make_field(key, label, "switch", bool(val)))
        else:
            fields.append(_make_field(key, label, "text", str(val or "")))
    return fields


def _build_recruit_fields(raw_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    specs: tuple[tuple[str, str, str], ...] = (
        ("Refresh", "刷新三星 Tag", "switch"),
        ("SkipRobot", "跳过小车词条", "switch"),
        ("SetTime", "自动设置招募时长", "switch"),
        ("Level3ShortTime", "三星招募 7:40", "switch"),
        ("Times", "招募次数", "number"),
        ("MaxTimes", "最大招募次数", "number"),
        ("Expedite", "使用加急许可", "switch"),
        ("ExpediteTimes", "加急次数", "number"),
        ("AutoConfirm3", "自动确认 3 星", "switch"),
        ("AutoConfirm4", "自动确认 4 星", "switch"),
        ("AutoConfirm5", "自动确认 5 星", "switch"),
        ("AutoConfirm6", "自动确认 6 星", "switch"),
    )
    for key, label, control in specs:
        if key not in raw_task:
            continue
        val = raw_task[key]
        if control == "switch":
            fields.append(_make_field(key, label, "switch", bool(val)))
        elif control == "number":
            fields.append(_make_field(key, label, "number", _safe_int(val, 0)))

    for key, label in (
        ("Select", "选择星级"),
        ("SelectLevel", "选择星级"),
        ("Confirm", "自动确认星级"),
        ("ConfirmLevel", "自动确认星级"),
    ):
        if key in raw_task and isinstance(raw_task[key], list):
            values = [int(v) for v in raw_task[key] if isinstance(v, int) and not isinstance(v, bool)]
            fields.append(
                _make_field(key, label, "checkbox", values, options=_RECRUIT_STAR_OPTIONS)
            )
    return fields


def _build_mall_fields(raw_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    for key, label in (
        ("Shopping", "启用信用购物"),
        ("OnlyBuyDiscount", "仅购买打折商品"),
        ("ForceShoppingIfCreditFull", "信用溢出时无视黑名单"),
        ("ReserveMaxCredit", "保留最大信用"),
        ("CreditFight", "信用作战"),
    ):
        if key in raw_task:
            fields.append(_make_field(key, label, "switch", bool(raw_task[key])))
    for key, label in (("BuyFirst", "优先购买"), ("Blacklist", "黑名单")):
        if key in raw_task:
            val = raw_task[key]
            if isinstance(val, list):
                fields.append(_make_field(key, label, "stage_list", _normalize_str_list(val)))
            else:
                fields.append(_make_field(key, label, "text", str(val or "")))
    return fields


def _build_award_fields(raw_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    for key, label in (
        ("Award", "领取日常与周常奖励"),
        ("Mail", "领取邮件"),
        ("Recruit", "领取公招结果"),
        ("Orundum", "领取幸运墙合成玉"),
        ("Mining", "领取开采许可"),
        ("SpecialFront", "领取特殊战线奖励"),
        ("SkipAwardIfComplete", "完成时跳过"),
    ):
        if key in raw_task:
            fields.append(_make_field(key, label, "switch", bool(raw_task[key])))
    return fields


def _build_user_data_update_fields(raw_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    for key, label in (
        ("AutoUpdate", "自动更新数据"),
        ("UpdateStageData", "更新关卡数据"),
        ("UpdateActivityData", "更新活动数据"),
        ("ForceUpdate", "强制刷新数据"),
    ):
        if key in raw_task:
            fields.append(_make_field(key, label, "switch", bool(raw_task[key])))
    return fields


def _build_task_fields(
    task_type: str,
    raw_task: Mapping[str, Any],
    known_type: bool,
) -> list[dict[str, Any]]:
    builders: dict[str, Callable[[Mapping[str, Any]], list[dict[str, Any]]]] = {
        "Fight": _build_fight_fields,
        "DepotMaintain": _build_depot_fields,
        "Infrast": _build_infrast_fields,
        "StartUp": _build_startup_fields,
        "Recruit": _build_recruit_fields,
        "Mall": _build_mall_fields,
        "Award": _build_award_fields,
        "UserDataUpdate": _build_user_data_update_fields,
    }
    builder = builders.get(task_type)
    if builder is not None:
        return [field for field in builder(raw_task) if not _is_sensitive_key(field["key"])]
    if not known_type:
        # 未知 $type 优雅降级：保留原始 JSON 不破坏，仅以只读方式展示安全标量字段。
        readonly_fields: list[dict[str, Any]] = []
        skip_keys = {"$type", "Name", "TaskType", *_ENABLED_KEYS}
        for key, value in raw_task.items():
            if key in skip_keys or _is_sensitive_key(key):
                continue
            if isinstance(value, (str, int, float, bool)):
                readonly_fields.append(
                    _make_field(str(key), str(key), "readonly", str(value), readonly=True)
                )
        return readonly_fields
    return []


def _summarize_maa_task(
    task_type: str,
    raw_task: Mapping[str, Any],
    fields: list[dict[str, Any]],
    known_type: bool,
) -> str:
    if not known_type:
        return f"未适配类型（{task_type}），保留原配置"
    by_key = {field["key"]: field["value"] for field in fields}
    if task_type == "Fight":
        parts: list[str] = []
        stages = by_key.get("StagePlan") or []
        if stages:
            parts.append(", ".join(stages))
        if by_key.get("UseMedicine"):
            count = by_key.get("MedicineCount", 0)
            parts.append(f"吃理智药({count})" if count else "吃理智药")
        if by_key.get("UseExpiringMedicine"):
            parts.append("吃临期药")
        if by_key.get("UseStone"):
            count = by_key.get("StoneCount", 0)
            parts.append(f"吃源石({count})" if count else "吃源石")
        if by_key.get("EnableTimesLimit") and by_key.get("TimesLimit"):
            parts.append(f"限{by_key['TimesLimit']}次")
        return " · ".join(parts) if parts else "默认刷理智配置"
    if task_type == "DepotMaintain":
        plans = by_key.get("PlanList") or []
        parts = [f"{len(plans)} 项库存计划"]
        if by_key.get("SkipDuringActivity"):
            parts.append("活动期间跳过")
        return " · ".join(parts)
    if task_type == "Infrast":
        rooms = by_key.get("RoomList") or []
        filename = str(by_key.get("Filename") or "").strip()
        if filename:
            short_name = filename.replace("\\", "/").rsplit("/", 1)[-1]
            return f"自定义排班 · {short_name}"
        if rooms:
            return f"{len(rooms)} 个设施换班"
        return "基建换班"
    if task_type == "Recruit":
        parts = []
        if by_key.get("Refresh"):
            parts.append("刷新三星")
        if by_key.get("Expedite"):
            parts.append("加急")
        times = by_key.get("Times") or by_key.get("MaxTimes")
        if times:
            parts.append(f"{times}次")
        return " · ".join(parts) if parts else "自动公招"
    if task_type == "Mall":
        if by_key.get("Shopping"):
            return "信用购物已开启"
        return "收取信用"
    if task_type == "StartUp":
        client = str(by_key.get("ClientType") or "").strip()
        return f"客户端：{client}" if client else "启动游戏与唤醒"
    if task_type == "Award":
        return "领取日常与邮件奖励"
    if task_type == "UserDataUpdate":
        return "更新关卡与活动资源数据"
    return str(raw_task.get("Name") or task_type)


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_number(value: Any, default: int | float = 0) -> int | float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return value
    try:
        parsed = float(value)
        return int(parsed) if parsed.is_integer() else parsed
    except (TypeError, ValueError):
        return default


def load_maa_config_view(
    script_path_or_config: str | Path | None,
    *,
    profile_name: str | None = None,
) -> dict[str, Any]:
    """将 MAA config/gui.new.json 解析为严格脱敏的统一脚本配置视图。"""

    empty: dict[str, Any] = {
        "script": "maa",
        "available": False,
        "revision": "",
        "version": "",
        "client_type": "",
        "profile_label": "配置方案",
        "active_profile": "",
        "profiles": [],
        "tasks": [],
    }
    config_path = resolve_maa_config_path(script_path_or_config)
    if config_path is None or not config_path.is_file():
        return empty

    try:
        raw_bytes = config_path.read_bytes()
        data = json.loads(raw_bytes.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        empty["error"] = f"无法读取 MAA 配置文件：{exc}"
        return empty

    if not isinstance(data, dict):
        empty["error"] = "MAA 配置文件根节点格式无效"
        return empty

    revision = compute_config_revision(raw_bytes)
    update_node = data.get("Update")
    version = (
        str(update_node.get("Name") or "").strip()
        if isinstance(update_node, Mapping)
        else ""
    )

    configurations = data.get("Configurations")
    if not isinstance(configurations, Mapping):
        configurations = {}

    profiles = [{"id": str(name), "name": str(name)} for name in configurations]
    current_name = str(data.get("Current") or "").strip()
    target_profile = profile_name or current_name
    if target_profile not in configurations and profiles:
        target_profile = profiles[0]["id"]

    active_cfg = configurations.get(target_profile)
    if not isinstance(active_cfg, Mapping):
        active_cfg = {}

    # 仅读取 Gui.RuntimeSettings.ClientType，严禁访问 ExternalNotification 等敏感节点。
    gui_node = active_cfg.get("Gui")
    client_type = ""
    if isinstance(gui_node, Mapping):
        runtime_settings = gui_node.get("RuntimeSettings")
        if isinstance(runtime_settings, Mapping):
            client_type = str(runtime_settings.get("ClientType") or "").strip()

    raw_queue = active_cfg.get("TaskQueue")
    task_queue = raw_queue if isinstance(raw_queue, list) else []

    tasks: list[dict[str, Any]] = []
    for index, raw_task in enumerate(task_queue):
        if not isinstance(raw_task, Mapping):
            continue
        task_type, default_name, known_type = _normalize_task_type(raw_task)
        name = str(raw_task.get("Name") or "").strip() or default_name
        enabled = _read_enabled(raw_task)
        fields = _build_task_fields(task_type, raw_task, known_type)
        summary = _summarize_maa_task(task_type, raw_task, fields, known_type)
        tasks.append(
            {
                "id": f"{index}:{task_type}:{name}",
                "task_type": task_type,
                "name": name,
                "default_name": default_name,
                "enabled": enabled,
                "category": "task",
                "summary": summary,
                "editable": True,
                "fields": fields,
            }
        )

    return {
        "script": "maa",
        "available": True,
        "revision": revision,
        "version": version,
        "client_type": client_type,
        "profile_label": "配置方案",
        "active_profile": target_profile,
        "profiles": profiles,
        "tasks": tasks,
    }


def _coerce_maa_field_value(
    field_spec: Mapping[str, Any],
    raw_value: Any,
    existing_raw_value: Any,
) -> Any:
    control = str(field_spec["control"])
    key = str(field_spec["key"])
    if field_spec.get("readonly") or control == "readonly":
        raise ValueError(f"字段 {key} 为只读字段，不允许修改")
    if control == "switch":
        if not isinstance(raw_value, bool):
            raise ValueError(f"字段 {key} 必须为布尔值")
        return raw_value
    if control == "number":
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            raise ValueError(f"字段 {key} 必须为数字")
        if isinstance(existing_raw_value, int) and not isinstance(existing_raw_value, bool):
            return int(raw_value)
        if isinstance(raw_value, float) and raw_value.is_integer() and not isinstance(existing_raw_value, float):
            return int(raw_value)
        return raw_value
    if control == "text":
        if not isinstance(raw_value, str):
            raise ValueError(f"字段 {key} 必须为字符串")
        return raw_value
    if control == "select":
        options = field_spec.get("options") or []
        valid_values = [opt["value"] for opt in options if isinstance(opt, Mapping) and "value" in opt]
        if valid_values and all(isinstance(v, int) and not isinstance(v, bool) for v in valid_values):
            if isinstance(raw_value, bool) or not isinstance(raw_value, int):
                raise ValueError(f"字段 {key} 必须为整数选项")
            return raw_value
        if not isinstance(raw_value, (str, int)) or isinstance(raw_value, bool):
            raise ValueError(f"字段 {key} 选项类型无效")
        return raw_value
    if control == "checkbox":
        if not isinstance(raw_value, list):
            raise ValueError(f"字段 {key} 必须为列表")
        cleaned: list[Any] = []
        for item in raw_value:
            if isinstance(item, bool) or not isinstance(item, (int, str)):
                raise ValueError(f"字段 {key} 包含无效选项值")
            cleaned.append(item)
        return cleaned
    if control in {"stage_list", "room_list"}:
        if not isinstance(raw_value, list):
            raise ValueError(f"字段 {key} 必须为字符串列表")
        cleaned_str: list[str] = []
        for item in raw_value:
            if not isinstance(item, str):
                raise ValueError(f"字段 {key} 的每项都必须是字符串")
            text = item.strip()
            if text:
                cleaned_str.append(text)
        return cleaned_str
    if control == "plan_list":
        if not isinstance(raw_value, list):
            raise ValueError(f"字段 {key} 必须为材料计划列表")
        normalized_plans: list[dict[str, Any]] = []
        for entry in raw_value:
            if not isinstance(entry, Mapping):
                raise ValueError(f"字段 {key} 中的计划项必须为对象")
            name = str(
                entry.get("name")
                or entry.get("Name")
                or entry.get("ItemName")
                or entry.get("Material")
                or ""
            ).strip()
            raw_count = (
                entry.get("count")
                if "count" in entry
                else entry.get("Count")
                if "Count" in entry
                else entry.get("Target")
            )
            if not name:
                raise ValueError(f"字段 {key} 中的材料名称不能为空")
            if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 0:
                raise ValueError(f"字段 {key} 中的目标数量必须为非负整数")
            normalized_plans.append({"name": name, "count": raw_count})
        return _serialize_plan_list(normalized_plans, existing_raw_value)
    raise ValueError(f"不支持修改控件类型 {control}（字段 {key}）")


def _atomic_write_json_with_backup(config_path: Path, raw_bytes: bytes, data: dict[str, Any]) -> None:
    """写前创建 .bak 备份并通过同目录临时文件原子替换。"""

    backup_path = config_path.with_name(config_path.name + ".bak")
    backup_path.write_bytes(raw_bytes)

    serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp_path = config_path.with_name(f".{config_path.name}.{os.getpid()}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, config_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def apply_maa_config_patch(
    script_path_or_config: str | Path,
    patch: Mapping[str, Any],
    *,
    base_revision: str | None = None,
    is_running_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """校验并安全原子应用 MAA 配置补丁（进程运行中拒绝写回，写前备份 .bak）。"""

    if not isinstance(patch, Mapping):
        raise ValueError("MAA 配置补丁必须是对象")

    running_checker = is_running_fn or (lambda: is_maa_running(script_path_or_config))
    if running_checker():
        raise ScriptRunningError("MAA.exe 正在运行，已拒绝修改配置文件")

    config_path = resolve_maa_config_path(script_path_or_config)
    if config_path is None or not config_path.is_file():
        raise FileNotFoundError(f"未找到 MAA 配置文件：{config_path}")

    for key in patch:
        if key in FORBIDDEN_MAA_GUI_KEYS or key in FORBIDDEN_MAA_UPDATE_KEYS or key in {"Gui", "Update"}:
            raise ValueError(f"禁止通过补丁修改受保护字段：{key}")
        if _is_sensitive_key(str(key)):
            raise ValueError(f"禁止通过补丁修改敏感字段：{key}")

    raw_bytes = config_path.read_bytes()
    current_revision = compute_config_revision(raw_bytes)
    expected_revision = base_revision or (
        str(patch.get("base_revision") or "").strip() or None
    )
    if expected_revision and expected_revision != current_revision:
        raise ScriptConfigConflictError(
            f"MAA 配置版本冲突（期望 {expected_revision}，当前 {current_revision}）"
        )

    data = json.loads(raw_bytes.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("MAA 配置文件根节点格式无效")

    updated = copy.deepcopy(data)
    configurations = updated.get("Configurations")
    if not isinstance(configurations, dict):
        raise ValueError("MAA 配置文件缺少 Configurations 节点")

    requested_profile = patch.get("active_profile")
    if requested_profile is not None:
        profile_str = str(requested_profile).strip()
        if profile_str not in configurations:
            raise ValueError(f"MAA 配置方案不存在：{profile_str}")
        updated["Current"] = profile_str

    active_profile = str(updated.get("Current") or "").strip()
    if active_profile not in configurations:
        raise ValueError(f"MAA 当前配置方案无效：{active_profile}")

    profile_node = configurations[active_profile]
    if not isinstance(profile_node, dict):
        raise ValueError(f"MAA 配置方案节点格式无效：{active_profile}")
    task_queue = profile_node.get("TaskQueue")
    if not isinstance(task_queue, list):
        raise ValueError(f"MAA 配置方案 {active_profile} 缺少 TaskQueue")

    task_patches = patch.get("tasks")
    if task_patches is not None:
        if not isinstance(task_patches, list):
            raise ValueError("tasks 补丁必须是列表")

        # 为当前方案构建 task_id -> (index, task_type, fields_by_key) 映射
        index_map: dict[str, tuple[int, dict[str, dict[str, Any]]]] = {}
        for index, raw_task in enumerate(task_queue):
            if not isinstance(raw_task, dict):
                continue
            task_type, default_name, known_type = _normalize_task_type(raw_task)
            name = str(raw_task.get("Name") or "").strip() or default_name
            task_id = f"{index}:{task_type}:{name}"
            fields = _build_task_fields(task_type, raw_task, known_type)
            index_map[task_id] = (index, {f["key"]: f for f in fields})

        for item in task_patches:
            if not isinstance(item, Mapping):
                raise ValueError("任务补丁项必须是对象")
            task_id = str(item.get("id") or "").strip()
            if task_id not in index_map:
                raise ValueError(f"未找到目标 MAA 任务：{task_id}")
            task_index, field_specs = index_map[task_id]
            raw_task = task_queue[task_index]

            if "enabled" in item:
                if not isinstance(item["enabled"], bool):
                    raise ValueError(f"任务 {task_id} 的 enabled 必须为布尔值")
                _write_enabled(raw_task, item["enabled"])

            if "name" in item and item["name"] is not None:
                if not isinstance(item["name"], str) or not item["name"].strip():
                    raise ValueError(f"任务 {task_id} 的名称必须为非空字符串")
                raw_task["Name"] = item["name"].strip()

            fields_patch = item.get("fields")
            if fields_patch is not None:
                if not isinstance(fields_patch, Mapping):
                    raise ValueError(f"任务 {task_id} 的 fields 必须是对象")
                for field_key, field_val in fields_patch.items():
                    key_str = str(field_key)
                    if _is_sensitive_key(key_str) or key_str in FORBIDDEN_MAA_GUI_KEYS or key_str in FORBIDDEN_MAA_UPDATE_KEYS:
                        raise ValueError(f"禁止修改敏感字段：{key_str}")
                    if key_str == "Name":
                        if not isinstance(field_val, str) or not field_val.strip():
                            raise ValueError(f"任务 {task_id} 的 Name 必须为非空字符串")
                        raw_task["Name"] = field_val.strip()
                        continue
                    spec = field_specs.get(key_str)
                    if spec is None:
                        raise ValueError(f"任务 {task_id} 不支持修改字段：{key_str}")
                    coerced = _coerce_maa_field_value(spec, field_val, raw_task.get(key_str))
                    raw_task[key_str] = coerced

    _atomic_write_json_with_backup(config_path, raw_bytes, updated)
    return load_maa_config_view(config_path)
