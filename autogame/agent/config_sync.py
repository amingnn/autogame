"""游伴配置与 MAA/MaaEnd 脚本配置快照上报与安全补丁同步器。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import os
from pathlib import Path
from typing import Any

from autogame.agent.client import resolve_hub_settings
from autogame.agent.local_versions import collect_local_versions
from autogame.config import Config
from autogame.logger import mlog
from autogame.registry import get_task_definition
from autogame.task_manager import TaskManager
from autogame.tasks.maa_config import (
    ScriptConfigConflictError,
    ScriptRunningError,
    apply_maa_config_patch,
    load_maa_config_view,
)
from autogame.tasks.maaend_config import (
    apply_maaend_config_patch,
    load_maaend_config_view,
)


MASKED_SECRET = "********"


def build_safe_autogame_config(config: Config) -> dict[str, Any]:
    """构建不包含任何明文密钥的游伴配置快照，供上报 NAS 影子存储。"""

    system_data = config.system.model_dump()
    system_data.pop("server_chan_key", None)
    key_configured = bool(config.system.server_chan_key_value)
    system_data["server_chan_key"] = MASKED_SECRET if key_configured else ""
    system_data["server_chan_key_configured"] = key_configured

    tasks_data: dict[str, Any] = {}
    for name in config.ordered_task_names:
        task_cfg = config.tasks[name]
        definition = get_task_definition(name)
        item: dict[str, Any] = {
            "enabled": task_cfg.enabled,
            "daily_success_limit": task_cfg.daily_success_limit,
            "allow_custom_daily_limit": bool(definition.allow_custom_daily_limit) if definition else False,
            "allow_failure_timeout": bool(definition.allow_failure_timeout) if definition else False,
            "start_delay_seconds": task_cfg.start_delay_seconds,
            "script_path": task_cfg.script_path,
            "failure_timeout_minutes": task_cfg.failure_timeout_minutes,
        }
        if task_cfg.account is not None:
            item["account_configured"] = bool(task_cfg.account.is_complete)
        tasks_data[name] = item

    hub_settings = resolve_hub_settings(config)
    token_configured = bool(hub_settings["token"])
    hub_data = {
        "enabled": hub_settings["enabled"],
        "url": hub_settings["url"],
        "token": MASKED_SECRET if token_configured else "",
        "token_configured": token_configured,
        "lead_minutes": hub_settings["lead_minutes"],
        "schedule_mode": hub_settings["schedule_mode"],
        "scheduled_times": list(hub_settings["scheduled_times"]),
        "scheduled_completion_action": hub_settings["scheduled_completion_action"],
        "skip_on_major_game_update": hub_settings["skip_on_major_game_update"],
    }

    return {
        "system": system_data,
        "tasks": tasks_data,
        "task_order": list(config.ordered_task_names),
        "hub": hub_data,
    }


def _strip_masked_secrets_from_system(patch: Mapping[str, Any]) -> dict[str, Any]:
    cleaned = dict(patch)
    cleaned.pop("server_chan_key_configured", None)
    clear_key = bool(cleaned.pop("clear_server_chan_key", False))
    if clear_key:
        cleaned["server_chan_key"] = ""
    elif "server_chan_key" in cleaned:
        val = str(cleaned["server_chan_key"] or "")
        if not val or val == MASKED_SECRET:
            cleaned.pop("server_chan_key", None)
    return cleaned


def _strip_masked_secrets_from_task(patch: Mapping[str, Any], task_name: str = "") -> dict[str, Any]:
    cleaned = dict(patch)
    cleaned.pop("allow_custom_daily_limit", None)
    cleaned.pop("allow_failure_timeout", None)
    if task_name:
        definition = get_task_definition(task_name)
        if definition is None or not definition.allow_custom_daily_limit:
            cleaned.pop("daily_success_limit", None)
        if definition is None or not definition.allow_failure_timeout:
            cleaned.pop("failure_timeout_minutes", None)
    cleaned.pop("account_configured", None)
    account = cleaned.get("account")
    if isinstance(account, Mapping):
        acc = {
            key: value
            for key, value in account.items()
            if key not in {"account_configured", "credential_configured"}
            and value not in ("", MASKED_SECRET)
        }
        if acc:
            cleaned["account"] = acc
        else:
            cleaned.pop("account", None)
    return cleaned


def _strip_masked_secrets_from_hub(patch: Mapping[str, Any]) -> dict[str, Any]:
    cleaned = dict(patch)
    cleaned.pop("token_configured", None)
    clear_token = bool(cleaned.pop("clear_token", False))
    if clear_token:
        cleaned["token"] = ""
    elif "token" in cleaned:
        val = str(cleaned["token"] or "")
        if not val or val == MASKED_SECRET:
            cleaned.pop("token", None)
    return cleaned


class ConfigSyncManager:
    """负责收集本地配置视图并在安全时机应用远端补丁。"""

    def __init__(
        self,
        *,
        maa_is_running_fn: Callable[[], bool] | None = None,
        maaend_is_running_fn: Callable[[], bool] | None = None,
        local_versions_fn: Callable[[Config], dict[str, str]] | None = None,
    ) -> None:
        self._maa_is_running_fn = maa_is_running_fn
        self._maaend_is_running_fn = maaend_is_running_fn
        self._local_versions_fn = local_versions_fn or collect_local_versions

    @staticmethod
    def _sync_hub_schedule_to_schedule_file(
        schedule_file: Path,
        cleaned_hub: Mapping[str, Any],
    ) -> None:
        schedule_keys = {
            "schedule_mode",
            "lead_minutes",
            "scheduled_times",
            "scheduled_completion_action",
        }
        if not schedule_keys.intersection(cleaned_hub):
            return
        try:
            existing: dict[str, Any] = {}
            if schedule_file.is_file():
                parsed = json.loads(schedule_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    existing = parsed
            if "schedule_mode" in cleaned_hub:
                existing["schedule_mode"] = str(cleaned_hub["schedule_mode"])
            if "lead_minutes" in cleaned_hub:
                existing["lead_minutes"] = int(cleaned_hub["lead_minutes"])
            if "scheduled_completion_action" in cleaned_hub:
                existing["scheduled_completion_action"] = str(cleaned_hub["scheduled_completion_action"])
            if "scheduled_times" in cleaned_hub and isinstance(cleaned_hub["scheduled_times"], list):
                times = [str(item).strip() for item in cleaned_hub["scheduled_times"] if str(item).strip()]
                existing["times"] = sorted(set(times))
                existing["enabled"] = bool(existing["times"])
            schedule_file.parent.mkdir(parents=True, exist_ok=True)
            temp_path = schedule_file.with_name(schedule_file.name + ".tmp")
            temp_path.write_text(
                json.dumps(existing, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temp_path, schedule_file)
        except Exception as exc:
            mlog.warning("同步计划到 data/schedule.json 失败：{}", exc)

    def collect_reported_state(self, manager: TaskManager) -> dict[str, Any]:
        """收集游伴脱敏配置、MAA/MaaEnd 脱敏配置视图与本地版本。"""

        disk_revision = manager._config_store.revision()
        loaded_revision = getattr(manager, "_loaded_config_revision", None)
        if (
            disk_revision
            and loaded_revision is not None
            and disk_revision != loaded_revision
            and not getattr(manager, "active_task_names", ())
        ):
            try:
                manager.reload_config()
            except Exception as exc:
                mlog.warning("检测到 config.yaml 外部变更但重载失败：{}", exc)

        config = manager.config
        revision = manager._config_store.revision()
        maa_task = config.tasks.get("maa")
        maaend_task = config.tasks.get("maaend")

        maa_view = load_maa_config_view(maa_task.script_path if maa_task else None)
        maaend_view = load_maaend_config_view(
            maaend_task.script_path if maaend_task else None
        )
        try:
            raw_local = self._local_versions_fn(config) or {}
        except Exception as exc:
            mlog.debug("收集本地游戏/资源版本失败：{}", exc)
            raw_local = {}
        local_versions = {
            "arknights": str(raw_local.get("arknights") or "").strip(),
            "endfield": str(raw_local.get("endfield") or "").strip(),
            "endfield_source": str(raw_local.get("endfield_source") or "").strip(),
            "endfield_launcher": str(raw_local.get("endfield_launcher") or "").strip(),
            "endfield_launcher_source": str(raw_local.get("endfield_launcher_source") or "").strip(),
            "maa_resource": str(raw_local.get("maa_resource") or "").strip(),
            "maa_resource_label": str(raw_local.get("maa_resource_label") or "").strip(),
        }

        return {
            "autogame_config": {
                "revision": revision,
                "data": build_safe_autogame_config(config),
            },
            "script_configs": {
                "maa": maa_view,
                "maaend": maaend_view,
            },
            "tool_versions": {
                "maa": str(maa_view.get("version") or ""),
                "maaend": str(maaend_view.get("version") or ""),
            },
            "local_versions": local_versions,
        }

    def apply_autogame_patch(
        self,
        manager: TaskManager,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        """应用游伴配置补丁（兼容 system/tasks/task_order/hub）。"""

        if not isinstance(payload, Mapping):
            raise ValueError("游伴配置补丁格式无效")

        raw_patch = payload.get("patch") if isinstance(payload.get("patch"), Mapping) else payload
        base_revision = str(payload.get("base_revision") or raw_patch.get("base_revision") or "").strip() or None
        current_revision = manager._config_store.revision()
        if base_revision and current_revision and base_revision != current_revision:
            raise ScriptConfigConflictError(
                f"游伴配置版本冲突（期望 {base_revision}，当前 {current_revision}）"
            )

        changed = False
        system_patch = raw_patch.get("system")
        if isinstance(system_patch, Mapping):
            cleaned_sys = _strip_masked_secrets_from_system(system_patch)
            if cleaned_sys:
                manager.update_system_config(cleaned_sys)
                changed = True

        tasks_patch = raw_patch.get("tasks")
        if isinstance(tasks_patch, Mapping):
            for task_name, item in tasks_patch.items():
                if not isinstance(item, Mapping):
                    continue
                if str(task_name) not in manager.config.tasks:
                    raise ValueError(f"未知游伴任务：{task_name}")
                cleaned_task = _strip_masked_secrets_from_task(item, str(task_name))
                if cleaned_task:
                    manager.update_task_config(str(task_name), cleaned_task)
                    changed = True

        task_order = raw_patch.get("task_order")
        if isinstance(task_order, list) and task_order:
            manager.update_task_order([str(item) for item in task_order])
            changed = True

        hub_patch = raw_patch.get("hub")
        if isinstance(hub_patch, Mapping):
            cleaned_hub = _strip_masked_secrets_from_hub(hub_patch)
            if cleaned_hub:
                update_hub = getattr(manager._config_store, "update_hub", None)
                if callable(update_hub):
                    update_hub(cleaned_hub)
                    manager.reload_config()
                    self._sync_hub_schedule_to_schedule_file(
                        manager.config.paths.schedule_file,
                        cleaned_hub,
                    )
                    changed = True
                else:
                    mlog.debug("当前 ConfigStore 尚未提供 update_hub，跳过 hub 字段写入")

        new_revision = manager._config_store.revision()
        return {
            "applied": changed,
            "revision": new_revision,
        }

    def apply_script_patch(
        self,
        manager: TaskManager,
        script: str,
        patch: Mapping[str, Any],
    ) -> dict[str, Any]:
        """应用 MAA 或 MaaEnd 配置文件补丁（运行中拒绝，写前 .bak 备份原子替换）。"""

        normalized = str(script or "").strip().lower()
        task_cfg = manager.config.tasks.get(normalized)
        if task_cfg is None or not task_cfg.script_path:
            raise FileNotFoundError(f"未配置 {normalized} 脚本路径")

        actual_patch = patch.get("patch") if isinstance(patch.get("patch"), Mapping) else patch
        base_revision = (
            str(patch.get("base_revision") or actual_patch.get("base_revision") or "").strip()
            or None
        )

        if normalized == "maa":
            view = apply_maa_config_patch(
                task_cfg.script_path,
                actual_patch,
                base_revision=base_revision,
                is_running_fn=self._maa_is_running_fn,
            )
            return {"script": "maa", "applied": True, "revision": view.get("revision", ""), "view": view}

        if normalized == "maaend":
            view = apply_maaend_config_patch(
                task_cfg.script_path,
                actual_patch,
                base_revision=base_revision,
                is_running_fn=self._maaend_is_running_fn,
            )
            return {"script": "maaend", "applied": True, "revision": view.get("revision", ""), "view": view}

        raise ValueError(f"不支持的脚本类型：{script}")

    def apply_pending_bundle(
        self,
        manager: TaskManager,
        bundle: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """批量应用待同步配置（游伴 / MAA / MaaEnd），区分立即失败与进程运行中延后重试。"""

        if not isinstance(bundle, Mapping) or not bundle:
            return {
                "ok": True,
                "applied_revision": None,
                "script_applied": {},
                "applied_scopes": [],
                "deferred": {},
                "errors": [],
            }

        # 兼容单条 apply_config 形态：
        # 1) {scope: "autogame", autogame: {patch, base_revision, request_id}}
        # 2) {scope: "maa", script: "maa", maa: {active_profile?, tasks, base_revision, request_id}}
        # 3) {scope: "maa", tasks: [...]} / {script: "maa", tasks: [...]}
        # 4) {autogame: ..., maa: ..., maaend: ...}
        normalized_bundle: dict[str, Any] = {}
        if "scope" in bundle and isinstance(bundle.get("scope"), str):
            scope = bundle["scope"].strip().lower()
            inner = bundle.get(scope)
            normalized_bundle[scope] = dict(inner) if isinstance(inner, Mapping) else dict(bundle)
        elif "script" in bundle and isinstance(bundle.get("script"), str):
            script_name = bundle["script"].strip().lower()
            inner = bundle.get(script_name)
            normalized_bundle[script_name] = dict(inner) if isinstance(inner, Mapping) else dict(bundle)
        elif any(k in bundle for k in ("autogame", "maa", "maaend")):
            for scope in ("autogame", "maa", "maaend"):
                if isinstance(bundle.get(scope), Mapping) and bundle.get(scope):
                    normalized_bundle[scope] = dict(bundle[scope])
        elif any(k in bundle for k in ("system", "tasks", "task_order", "hub", "patch")):
            normalized_bundle["autogame"] = dict(bundle)

        applied_revision: str | None = None
        script_applied: dict[str, Any] = {}
        applied_scopes: list[str] = []
        deferred: dict[str, Any] = {}
        errors: list[str] = []
        scope_errors: dict[str, str] = {}
        scope_revisions: dict[str, str] = {}

        autogame_item = normalized_bundle.get("autogame")
        if isinstance(autogame_item, Mapping):
            try:
                res = self.apply_autogame_patch(manager, autogame_item)
                rev = str(res.get("revision") or "")
                applied_revision = rev
                scope_revisions["autogame"] = rev
                applied_scopes.append("autogame")
            except Exception as exc:
                msg = f"游伴配置同步失败：{exc}"
                errors.append(msg)
                scope_errors["autogame"] = msg

        for script_name in ("maa", "maaend"):
            script_item = normalized_bundle.get(script_name)
            if not isinstance(script_item, Mapping):
                continue
            try:
                res = self.apply_script_patch(manager, script_name, script_item)
                new_rev = str(res.get("revision") or "")
                script_applied[script_name] = {"ok": True, "revision": new_rev}
                scope_revisions[script_name] = new_rev
                if applied_revision is None:
                    applied_revision = new_rev
                applied_scopes.append(script_name)
            except ScriptRunningError as exc:
                script_applied[script_name] = {"ok": False, "deferred": True, "error": str(exc)}
                deferred[script_name] = dict(script_item)
                mlog.info("延后应用 {} 配置补丁：{}", script_name, exc)
            except Exception as exc:
                msg = f"{script_name} 配置同步失败：{exc}"
                script_applied[script_name] = {"ok": False, "error": msg}
                errors.append(msg)
                scope_errors[script_name] = msg

        return {
            "ok": not errors,
            "applied_revision": applied_revision,
            "script_applied": script_applied,
            "applied_scopes": applied_scopes,
            "scope_revisions": scope_revisions,
            "scope_errors": scope_errors,
            "deferred": deferred,
            "errors": errors,
        }
