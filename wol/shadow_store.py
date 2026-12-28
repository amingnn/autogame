"""配置影子存储与待执行指令队列持久化（hub-shadow.json，纯 Python 标准库）。"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


VALID_SCRIPTS = ("maa", "maaend")
VALID_LOCAL_VERSION_KEYS = (
    "arknights",
    "endfield",
    "endfield_source",
    "endfield_launcher",
    "endfield_launcher_source",
    "maa_resource",
    "maa_resource_label",
)
_UNITY_ENGINE_VERSION_RE = re.compile(r"^20\d{2}\.\d+")


def _sanitize_local_version(key: str, value: Any) -> str:
    """清洗本地版本号：过滤误读的 Unity 引擎版本（如终末地 2021.3.34）。"""

    ver = str(value or "").strip()
    if key == "endfield" and ver and _UNITY_ENGINE_VERSION_RE.match(ver):
        return ""
    return ver
VALID_SCOPES = ("all", "autogame", "maa", "maaend")
VALID_CONTROL_ACTIONS = (
    "run_all",
    "run_task",
    "stop_task",
    "stop_all",
    "kill_processes",
    "cancel_power",
    "capture_screenshot",
    "apply_config",
)
VALID_ACK_STATUSES = ("accepted", "completed", "failed")
MAX_RECENT_ACKS = 50


class RevisionConflictError(ValueError):
    """提交配置补丁时 base_revision 与当前 Reported 版本不一致。"""

    def __init__(self, message: str, *, scope: str, current_revision: str) -> None:
        super().__init__(message)
        self.scope = scope
        self.current_revision = current_revision


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """递归合并字典补丁（列表和非字典值直接覆盖）。"""

    result = copy.deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _merge_script_tasks(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按任务 id 合并离线累积的脚本任务补丁。"""

    order: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    for item in existing:
        task_id = str(item.get("id") or "")
        if not task_id:
            continue
        order.append(task_id)
        by_id[task_id] = copy.deepcopy(item)
    for item in incoming:
        task_id = str(item.get("id") or "")
        if not task_id:
            continue
        if task_id not in by_id:
            order.append(task_id)
            by_id[task_id] = copy.deepcopy(item)
            continue
        target = by_id[task_id]
        if "enabled" in item:
            target["enabled"] = bool(item["enabled"])
        if "name" in item:
            target["name"] = str(item["name"])
        if isinstance(item.get("fields"), dict):
            existing_fields = target.get("fields") if isinstance(target.get("fields"), dict) else {}
            merged_fields = dict(existing_fields)
            merged_fields.update(copy.deepcopy(item["fields"]))
            target["fields"] = merged_fields
    return [by_id[tid] for tid in order if tid in by_id]


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def _default_shadow_state() -> dict[str, Any]:
    return {
        "reported": {
            "autogame": {
                "revision": "",
                "updated_at": None,
                "data": {},
            },
            "scripts": {
                "maa": None,
                "maaend": None,
            },
            "tool_versions": {
                "maa": "",
                "maaend": "",
            },
            "local_versions": {
                "arknights": "",
                "endfield": "",
                "endfield_source": "",
                "endfield_launcher": "",
                "endfield_launcher_source": "",
                "maa_resource": "",
                "maa_resource_label": "",
            },
        },
        "desired": {
            "autogame": None,
            "scripts": {
                "maa": None,
                "maaend": None,
            },
        },
        "commands": [],
        "recent_acks": [],
    }


class ShadowStore:
    """持久化游伴与脚本配置影子（Reported / Desired）及待执行指令队列。"""

    def __init__(self, shadow_path: Path) -> None:
        self.shadow_path = Path(shadow_path)
        self._lock = threading.RLock()
        self._state = self._load_or_init()
        self._config_version = 1 if self._has_any_desired_locked() else 0
        self._agent_dispatched_version: dict[str, int] = {}

    def _load_or_init(self) -> dict[str, Any]:
        with self._lock:
            base = _default_shadow_state()
            if not self.shadow_path.is_file():
                self._write_locked(base)
                return base
            try:
                raw = json.loads(self.shadow_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._write_locked(base)
                return base
            if not isinstance(raw, dict):
                self._write_locked(base)
                return base
            reported = raw.get("reported") if isinstance(raw.get("reported"), dict) else {}
            ag_rep = reported.get("autogame") if isinstance(reported.get("autogame"), dict) else {}
            base["reported"]["autogame"] = {
                "revision": str(ag_rep.get("revision") or ""),
                "updated_at": ag_rep.get("updated_at"),
                "data": copy.deepcopy(ag_rep.get("data")) if isinstance(ag_rep.get("data"), dict) else {},
            }
            scripts_rep = reported.get("scripts") if isinstance(reported.get("scripts"), dict) else {}
            for script in VALID_SCRIPTS:
                val = scripts_rep.get(script)
                base["reported"]["scripts"][script] = copy.deepcopy(val) if isinstance(val, dict) else None
            tv_rep = reported.get("tool_versions") if isinstance(reported.get("tool_versions"), dict) else {}
            for script in VALID_SCRIPTS:
                base["reported"]["tool_versions"][script] = str(tv_rep.get(script) or "")
            lv_rep = reported.get("local_versions") if isinstance(reported.get("local_versions"), dict) else {}
            lv_dirty = False
            for key in VALID_LOCAL_VERSION_KEYS:
                raw_ver = str(lv_rep.get(key) or "")
                clean_ver = _sanitize_local_version(key, raw_ver)
                base["reported"]["local_versions"][key] = clean_ver
                if raw_ver.strip() != clean_ver:
                    lv_dirty = True

            desired = raw.get("desired") if isinstance(raw.get("desired"), dict) else {}
            ag_des = desired.get("autogame")
            base["desired"]["autogame"] = copy.deepcopy(ag_des) if isinstance(ag_des, dict) else None
            scripts_des = desired.get("scripts") if isinstance(desired.get("scripts"), dict) else {}
            for script in VALID_SCRIPTS:
                val = scripts_des.get(script)
                base["desired"]["scripts"][script] = copy.deepcopy(val) if isinstance(val, dict) else None

            commands = raw.get("commands")
            if isinstance(commands, list):
                base["commands"] = [copy.deepcopy(c) for c in commands if isinstance(c, dict) and c.get("request_id")]
            recent_acks = raw.get("recent_acks")
            if isinstance(recent_acks, list):
                base["recent_acks"] = [copy.deepcopy(a) for a in recent_acks if isinstance(a, dict)][:MAX_RECENT_ACKS]
            if lv_dirty:
                self._write_locked(base)
            return base

    def _write_locked(self, data: dict[str, Any]) -> None:
        self.shadow_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.shadow_path.with_name(self.shadow_path.name + ".tmp")
        temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp_path, self.shadow_path)

    def _has_any_desired_locked(self) -> bool:
        desired = self._state["desired"]
        return bool(
            desired.get("autogame") is not None
            or desired["scripts"].get("maa") is not None
            or desired["scripts"].get("maaend") is not None
        )

    def get_shadow_status(self) -> dict[str, Any]:
        with self._lock:
            desired = self._state["desired"]
            ag = desired.get("autogame") is not None
            maa = desired["scripts"].get("maa") is not None
            maaend = desired["scripts"].get("maaend") is not None
            return {
                "autogame_pending": ag,
                "maa_pending": maa,
                "maaend_pending": maaend,
                "total_pending": int(ag) + int(maa) + int(maaend),
            }

    def get_shadow_snapshot(self) -> dict[str, Any]:
        """返回符合契约的 Reported + Desired 配置影子快照。"""

        with self._lock:
            reported = self._state["reported"]
            desired = self._state["desired"]
            summary = self.get_shadow_status()
            return {
                "autogame": {
                    "reported": copy.deepcopy(reported["autogame"]),
                    "desired": copy.deepcopy(desired["autogame"]),
                    "pending": desired["autogame"] is not None,
                },
                "maa": {
                    "reported": copy.deepcopy(reported["scripts"]["maa"]),
                    "desired": copy.deepcopy(desired["scripts"]["maa"]),
                    "pending": desired["scripts"]["maa"] is not None,
                },
                "maaend": {
                    "reported": copy.deepcopy(reported["scripts"]["maaend"]),
                    "desired": copy.deepcopy(desired["scripts"]["maaend"]),
                    "pending": desired["scripts"]["maaend"] is not None,
                },
                "tool_versions": copy.deepcopy(reported["tool_versions"]),
                "local_versions": copy.deepcopy(reported["local_versions"]),
                "summary": summary,
            }

    def get_pending_config(self) -> dict[str, Any]:
        """返回待同步给 PC Agent 的配置补丁结构。"""

        with self._lock:
            desired = self._state["desired"]
            return {
                "autogame": copy.deepcopy(desired["autogame"]),
                "maa": copy.deepcopy(desired["scripts"]["maa"]),
                "maaend": copy.deepcopy(desired["scripts"]["maaend"]),
            }

    def get_tool_versions(self) -> dict[str, str]:
        with self._lock:
            return dict(self._state["reported"]["tool_versions"])

    def get_local_versions(self) -> dict[str, str]:
        with self._lock:
            return dict(self._state["reported"]["local_versions"])

    def update_reported(
        self,
        *,
        autogame_config: dict[str, Any] | None = None,
        script_configs: dict[str, Any] | None = None,
        tool_versions: dict[str, Any] | None = None,
        local_versions: dict[str, Any] | None = None,
        now_iso: str,
    ) -> bool:
        """更新 PC 上报的 Reported 快照，仅在内容变化时落盘。"""

        with self._lock:
            changed = False
            reported = self._state["reported"]

            if isinstance(autogame_config, dict):
                new_rev = str(autogame_config.get("revision") or "")
                new_data = autogame_config.get("data")
                if not isinstance(new_data, dict):
                    new_data = {k: v for k, v in autogame_config.items() if k not in {"revision", "updated_at"}}
                cur = reported["autogame"]
                if cur.get("revision") != new_rev or cur.get("data") != new_data:
                    reported["autogame"] = {
                        "revision": new_rev,
                        "updated_at": now_iso,
                        "data": copy.deepcopy(new_data),
                    }
                    changed = True

            if isinstance(script_configs, dict):
                for script in VALID_SCRIPTS:
                    if script not in script_configs:
                        continue
                    incoming = script_configs[script]
                    if incoming is None:
                        continue
                    if not isinstance(incoming, dict):
                        continue
                    if reported["scripts"].get(script) != incoming:
                        reported["scripts"][script] = copy.deepcopy(incoming)
                        changed = True
                    ver = str(incoming.get("version") or "").strip()
                    if ver and reported["tool_versions"].get(script) != ver:
                        reported["tool_versions"][script] = ver
                        changed = True

            if isinstance(tool_versions, dict):
                for script in VALID_SCRIPTS:
                    if script not in tool_versions:
                        continue
                    ver = str(tool_versions.get(script) or "").strip()
                    if ver and reported["tool_versions"].get(script) != ver:
                        reported["tool_versions"][script] = ver
                        changed = True

            if isinstance(local_versions, dict):
                for key in VALID_LOCAL_VERSION_KEYS:
                    if key not in local_versions:
                        continue
                    ver = _sanitize_local_version(key, local_versions.get(key))
                    cur_ver = str(reported["local_versions"].get(key) or "")
                    if ver and cur_ver != ver:
                        reported["local_versions"][key] = ver
                        changed = True
                    elif not ver and key == "endfield" and _UNITY_ENGINE_VERSION_RE.match(cur_ver):
                        reported["local_versions"][key] = ""
                        changed = True

            if changed:
                self._write_locked(self._state)
            return changed

    def set_autogame_desired(self, payload: dict[str, Any], *, now_iso: str) -> dict[str, Any]:
        """校验并暂存游伴配置补丁。"""

        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        raw_patch = payload.get("patch")
        if not isinstance(raw_patch, dict) or not raw_patch:
            raise ValueError("patch 必须是非空 JSON 对象")
        for key in ("system", "tasks", "hub"):
            if key in raw_patch and not isinstance(raw_patch[key], dict):
                raise ValueError(f"patch.{key} 必须是对象")
        if "task_order" in raw_patch and not isinstance(raw_patch["task_order"], list):
            raise ValueError("patch.task_order 必须是任务名数组")

        base_revision = str(payload.get("base_revision") or "").strip()
        with self._lock:
            current_rev = str(self._state["reported"]["autogame"].get("revision") or "").strip()
            if base_revision and current_rev and base_revision != current_rev:
                raise RevisionConflictError(
                    f"游伴配置版本冲突：提交基于 {base_revision}，当前 PC 最新版本为 {current_rev}",
                    scope="autogame",
                    current_revision=current_rev,
                )
            existing = self._state["desired"].get("autogame")
            if isinstance(existing, dict) and isinstance(existing.get("patch"), dict):
                merged_patch = _deep_merge(existing["patch"], raw_patch)
                created_at = existing.get("created_at") or now_iso
            else:
                merged_patch = copy.deepcopy(raw_patch)
                created_at = now_iso
            request_id = f"cfg_ag_{uuid.uuid4().hex[:12]}"
            entry = {
                "request_id": request_id,
                "scope": "autogame",
                "base_revision": base_revision or current_rev,
                "patch": merged_patch,
                "created_at": created_at,
                "updated_at": now_iso,
                "last_error": "",
            }
            self._state["desired"]["autogame"] = entry
            self._config_version += 1
            self._write_locked(self._state)
            return copy.deepcopy(entry)

    def set_script_desired(self, payload: dict[str, Any], *, now_iso: str) -> dict[str, Any]:
        """校验并暂存 MAA / MaaEnd 脚本配置补丁。"""

        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        script = str(payload.get("script") or "").strip().lower()
        if script not in VALID_SCRIPTS:
            raise ValueError(f"script 仅支持 {' / '.join(VALID_SCRIPTS)}")
        has_profile = "active_profile" in payload and payload["active_profile"] is not None
        has_tasks = "tasks" in payload and payload["tasks"] is not None
        if not has_profile and not has_tasks:
            raise ValueError("至少需要提供 active_profile 或 tasks")

        active_profile = str(payload["active_profile"]).strip() if has_profile else None
        normalized_tasks: list[dict[str, Any]] = []
        if has_tasks:
            raw_tasks = payload["tasks"]
            if not isinstance(raw_tasks, list):
                raise ValueError("tasks 必须是数组")
            for idx, item in enumerate(raw_tasks):
                if not isinstance(item, dict):
                    raise ValueError(f"tasks[{idx}] 必须是对象")
                task_id = str(item.get("id") or "").strip()
                if not task_id:
                    raise ValueError(f"tasks[{idx}].id 不能为空")
                cleaned: dict[str, Any] = {"id": task_id}
                if "enabled" in item and item["enabled"] is not None:
                    cleaned["enabled"] = bool(item["enabled"])
                if "name" in item and item["name"] is not None:
                    cleaned["name"] = str(item["name"])
                if "fields" in item and item["fields"] is not None:
                    if not isinstance(item["fields"], dict):
                        raise ValueError(f"tasks[{idx}].fields 必须是对象")
                    cleaned["fields"] = copy.deepcopy(item["fields"])
                normalized_tasks.append(cleaned)

        base_revision = str(payload.get("base_revision") or "").strip()
        with self._lock:
            rep_script = self._state["reported"]["scripts"].get(script)
            current_rev = str(rep_script.get("revision") or "").strip() if isinstance(rep_script, dict) else ""
            if base_revision and current_rev and base_revision != current_rev:
                raise RevisionConflictError(
                    f"{script.upper()} 配置版本冲突：提交基于 {base_revision}，当前 PC 最新版本为 {current_rev}",
                    scope=script,
                    current_revision=current_rev,
                )
            existing = self._state["desired"]["scripts"].get(script)
            if isinstance(existing, dict):
                merged_profile = active_profile if has_profile else existing.get("active_profile")
                existing_tasks = existing.get("tasks") if isinstance(existing.get("tasks"), list) else []
                merged_tasks = (
                    _merge_script_tasks(existing_tasks, normalized_tasks) if has_tasks else copy.deepcopy(existing_tasks)
                )
                created_at = existing.get("created_at") or now_iso
            else:
                merged_profile = active_profile
                merged_tasks = normalized_tasks
                created_at = now_iso

            request_id = f"cfg_{script}_{uuid.uuid4().hex[:12]}"
            entry: dict[str, Any] = {
                "request_id": request_id,
                "scope": script,
                "script": script,
                "base_revision": base_revision or current_rev,
                "tasks": merged_tasks,
                "created_at": created_at,
                "updated_at": now_iso,
                "last_error": "",
            }
            if merged_profile is not None:
                entry["active_profile"] = merged_profile
            self._state["desired"]["scripts"][script] = entry
            self._config_version += 1
            self._write_locked(self._state)
            return copy.deepcopy(entry)

    def clear_pending(self, scope: str = "all") -> dict[str, Any]:
        """丢弃尚未同步到 PC 的暂存配置修改。"""

        normalized = str(scope or "all").strip().lower()
        if normalized not in VALID_SCOPES:
            raise ValueError(f"scope 仅支持 {' / '.join(VALID_SCOPES)}")
        with self._lock:
            changed = False
            desired = self._state["desired"]
            cleared_scopes: set[str] = set()
            if normalized in {"all", "autogame"} and desired.get("autogame") is not None:
                desired["autogame"] = None
                cleared_scopes.add("autogame")
                changed = True
            for script in VALID_SCRIPTS:
                if normalized in {"all", script} and desired["scripts"].get(script) is not None:
                    desired["scripts"][script] = None
                    cleared_scopes.add(script)
                    changed = True

            # 同时移除对应尚未消费的 apply_config 指令
            if cleared_scopes or normalized == "all":
                target_scopes = {"autogame", "maa", "maaend"} if normalized == "all" else {normalized}
                kept_commands = []
                for cmd in self._state["commands"]:
                    if cmd.get("action") == "apply_config":
                        cmd_scope = str((cmd.get("payload") or {}).get("scope") or "")
                        cmd_script = str((cmd.get("payload") or {}).get("script") or "")
                        if cmd_scope in target_scopes or cmd_script in target_scopes:
                            changed = True
                            continue
                    kept_commands.append(cmd)
                self._state["commands"] = kept_commands

            if changed:
                self._write_locked(self._state)
            return {
                "scope": normalized,
                "cleared": sorted(cleared_scopes),
                "summary": self.get_shadow_status(),
            }

    def enqueue_command(
        self,
        *,
        action: str,
        now: datetime,
        task_name: str | None = None,
        completion_action: str | None = None,
        completion_action_once: bool | None = None,
        stop_processes: bool | None = None,
        payload: dict[str, Any] | None = None,
        ttl_seconds: int = 300,
        request_id: str | None = None,
        source: str = "api",
    ) -> dict[str, Any]:
        """向队列写入带唯一 request_id 与有效期的下行指令。"""

        clean_action = str(action or "").strip()
        if clean_action not in VALID_CONTROL_ACTIONS:
            raise ValueError(f"不支持的控制指令：{action!r}")
        ttl = max(5, min(86400, int(ttl_seconds)))
        created_iso = now.isoformat(timespec="seconds")
        expires_iso = (now + timedelta(seconds=ttl)).isoformat(timespec="seconds")
        req_id = str(request_id or "").strip() or f"cmd_{uuid.uuid4().hex[:12]}"

        command: dict[str, Any] = {
            "request_id": req_id,
            "action": clean_action,
            "source": source,
            "created_at": created_iso,
            "expires_at": expires_iso,
            "ttl_seconds": ttl,
            "status": "pending",
            "dispatched_at": None,
            "acked_at": None,
            "ack_message": "",
            "payload": copy.deepcopy(payload) if isinstance(payload, dict) else {},
        }
        if task_name:
            command["task_name"] = str(task_name).strip()
        if completion_action:
            command["completion_action"] = str(completion_action).strip().lower()
        if completion_action_once is not None:
            command["completion_action_once"] = bool(completion_action_once)
        if stop_processes is not None:
            command["stop_processes"] = bool(stop_processes)

        with self._lock:
            self._prune_expired_locked(now)
            # 若同一 request_id 已存在则替换为最新内容
            self._state["commands"] = [
                item for item in self._state["commands"] if item.get("request_id") != req_id
            ]
            self._state["commands"].append(command)
            self._write_locked(self._state)
            return copy.deepcopy(command)

    def _prune_expired_locked(self, now: datetime) -> int:
        kept: list[dict[str, Any]] = []
        removed = 0
        for cmd in self._state["commands"]:
            exp = _parse_iso(cmd.get("expires_at"))
            if exp is not None:
                now_cmp = now
                if exp.tzinfo is None and now_cmp.tzinfo is not None:
                    exp = exp.replace(tzinfo=now_cmp.tzinfo)
                elif exp.tzinfo is not None and now_cmp.tzinfo is None:
                    now_cmp = now_cmp.replace(tzinfo=exp.tzinfo)
                if exp <= now_cmp:
                    removed += 1
                    continue
            kept.append(cmd)
        if removed:
            self._state["commands"] = kept
        return removed

    def prune_expired_commands(self, now: datetime) -> int:
        with self._lock:
            removed = self._prune_expired_locked(now)
            if removed:
                self._write_locked(self._state)
            return removed

    def list_pending_commands(self, now: datetime) -> list[dict[str, Any]]:
        """返回尚未过期且尚未完成/失败的待执行指令。"""

        with self._lock:
            removed = self._prune_expired_locked(now)
            if removed:
                self._write_locked(self._state)
            return [
                copy.deepcopy(cmd)
                for cmd in self._state["commands"]
                if cmd.get("status") in {"pending", "dispatched", "accepted"}
            ]

    def has_undispatched_work(self, agent_id: str, now: datetime) -> bool:
        """检查是否有尚未派发给当前 Agent 的新指令或新配置补丁。"""

        with self._lock:
            removed = self._prune_expired_locked(now)
            if removed:
                self._write_locked(self._state)
            if any(cmd.get("status") == "pending" for cmd in self._state["commands"]):
                return True
            if self._has_any_desired_locked():
                dispatched_ver = self._agent_dispatched_version.get(agent_id, -1)
                if dispatched_ver < self._config_version:
                    return True
            return False

    def pop_poll_payload(
        self,
        agent_id: str,
        now: datetime,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """取出待派发指令并标记为 dispatched，同时返回当前 pending_config。"""

        now_iso = now.isoformat(timespec="seconds")
        with self._lock:
            changed = bool(self._prune_expired_locked(now))
            dispatched: list[dict[str, Any]] = []
            for cmd in self._state["commands"]:
                if cmd.get("status") == "pending":
                    cmd["status"] = "dispatched"
                    cmd["dispatched_at"] = now_iso
                    cmd["dispatched_to"] = agent_id
                    dispatched.append(copy.deepcopy(cmd))
                    changed = True
            if self._has_any_desired_locked():
                self._agent_dispatched_version[agent_id] = self._config_version
            if changed:
                self._write_locked(self._state)
            pending_config = self.get_pending_config()
            return dispatched, pending_config

    def reset_agent_dispatch(self, agent_id: str = "") -> None:
        """Agent 重新上线时重置配置下发水位，并将未回执指令重新置为 pending。"""

        with self._lock:
            if agent_id:
                self._agent_dispatched_version.pop(agent_id, None)
            else:
                self._agent_dispatched_version.clear()
            changed = False
            for cmd in self._state["commands"]:
                if cmd.get("status") == "dispatched":
                    cmd["status"] = "pending"
                    cmd["dispatched_at"] = None
                    changed = True
            if changed:
                self._write_locked(self._state)

    def ack_ids_batch(self, ack_ids: list[str], *, now_iso: str) -> None:
        """处理长轮询附带的 ack_ids，将已领取指令标记为 accepted。"""

        if not ack_ids:
            return
        targets = {str(item).strip() for item in ack_ids if str(item).strip()}
        if not targets:
            return
        with self._lock:
            changed = False
            for cmd in self._state["commands"]:
                if cmd.get("request_id") in targets and cmd.get("status") in {"pending", "dispatched"}:
                    cmd["status"] = "accepted"
                    cmd["acked_at"] = now_iso
                    changed = True
            if changed:
                self._write_locked(self._state)

    def ack_request(
        self,
        *,
        request_id: str,
        status: str,
        message: str = "",
        applied_revision: str | None = None,
        script_applied: Any = None,
        now_iso: str,
    ) -> dict[str, Any]:
        """处理 PC Agent 的指令或配置回执。"""

        req_id = str(request_id or "").strip()
        if not req_id:
            raise ValueError("request_id 不能为空")
        clean_status = str(status or "").strip().lower()
        if clean_status not in VALID_ACK_STATUSES:
            raise ValueError(f"status 仅支持 {' / '.join(VALID_ACK_STATUSES)}")
        clean_msg = str(message or "").strip()
        clean_rev = str(applied_revision or "").strip() if applied_revision is not None else ""

        with self._lock:
            changed = False
            matched_command = False
            matched_command_action = ""
            matched_configs: list[str] = []

            # 1. 更新指令队列
            remaining_commands: list[dict[str, Any]] = []
            for cmd in self._state["commands"]:
                if cmd.get("request_id") == req_id:
                    matched_command = True
                    matched_command_action = str(cmd.get("action") or "")
                    changed = True
                    cmd["status"] = clean_status
                    cmd["acked_at"] = now_iso
                    cmd["ack_message"] = clean_msg
                    if clean_status == "accepted":
                        remaining_commands.append(cmd)
                    else:
                        self._record_ack_locked(
                            {
                                "request_id": req_id,
                                "action": matched_command_action,
                                "status": clean_status,
                                "message": clean_msg,
                                "acked_at": now_iso,
                            }
                        )
                else:
                    remaining_commands.append(cmd)
            self._state["commands"] = remaining_commands

            is_config_request = req_id.startswith("cfg_") or matched_command_action == "apply_config"

            # 2. 更新配置影子 Desired（按 request_id 精确匹配，避免误清更新中的新补丁）
            desired = self._state["desired"]
            ag_des = desired.get("autogame")
            if isinstance(ag_des, dict) and ag_des.get("request_id") == req_id:
                matched_configs.append("autogame")
                if clean_status == "completed":
                    desired["autogame"] = None
                    if clean_rev:
                        self._state["reported"]["autogame"]["revision"] = clean_rev
                        self._state["reported"]["autogame"]["updated_at"] = now_iso
                    changed = True
                elif clean_status == "failed":
                    ag_des["last_error"] = clean_msg or "应用游伴配置失败"
                    changed = True

            for script in VALID_SCRIPTS:
                sc_des = desired["scripts"].get(script)
                if isinstance(sc_des, dict) and sc_des.get("request_id") == req_id:
                    matched_configs.append(script)
                    if clean_status == "completed":
                        desired["scripts"][script] = None
                        if clean_rev and isinstance(self._state["reported"]["scripts"].get(script), dict):
                            self._state["reported"]["scripts"][script]["revision"] = clean_rev
                        changed = True
                    elif clean_status == "failed":
                        sc_des["last_error"] = clean_msg or f"应用 {script.upper()} 配置失败"
                        changed = True

            # 3. 兼容 script_applied 回执字段（字符串、列表或字典）
            #    若 req_id 属于旧配置补丁（cfg_*）或其他 apply_config 指令，禁止误清更新中的 desired。
            if clean_status == "completed" and script_applied:
                applied_map: dict[str, str] = {}
                if isinstance(script_applied, str):
                    key = script_applied.strip().lower()
                    if key in VALID_SCRIPTS:
                        applied_map[key] = clean_rev
                elif isinstance(script_applied, list):
                    for item in script_applied:
                        key = str(item or "").strip().lower()
                        if key in VALID_SCRIPTS:
                            applied_map[key] = ""
                elif isinstance(script_applied, dict):
                    for raw_key, info in script_applied.items():
                        key = str(raw_key or "").strip().lower()
                        if key not in VALID_SCRIPTS:
                            continue
                        if isinstance(info, dict):
                            if info.get("ok", True):
                                applied_map[key] = str(info.get("revision") or info.get("applied_revision") or "")
                        elif bool(info):
                            applied_map[key] = ""
                for script, new_rev in applied_map.items():
                    sc_des = desired["scripts"].get(script)
                    can_clear_desired = False
                    if isinstance(sc_des, dict):
                        if sc_des.get("request_id") == req_id:
                            can_clear_desired = True
                        elif not is_config_request and not matched_configs:
                            can_clear_desired = True
                        if can_clear_desired:
                            desired["scripts"][script] = None
                            if script not in matched_configs:
                                matched_configs.append(script)
                            changed = True
                    if new_rev and isinstance(self._state["reported"]["scripts"].get(script), dict):
                        if script in matched_configs or (sc_des is None and not is_config_request):
                            self._state["reported"]["scripts"][script]["revision"] = new_rev
                            changed = True

            if not matched_command and clean_status in {"completed", "failed"}:
                self._record_ack_locked(
                    {
                        "request_id": req_id,
                        "action": "apply_config" if matched_configs else "unknown",
                        "status": clean_status,
                        "message": clean_msg,
                        "acked_at": now_iso,
                    }
                )
                changed = True

            if changed:
                self._write_locked(self._state)

            return {
                "request_id": req_id,
                "status": clean_status,
                "message": clean_msg,
                "matched_command": matched_command,
                "matched_configs": matched_configs,
                "shadow_status": self.get_shadow_status(),
            }

    def _record_ack_locked(self, entry: dict[str, Any]) -> None:
        acks = list(self._state.get("recent_acks") or [])
        acks.insert(0, entry)
        self._state["recent_acks"] = acks[:MAX_RECENT_ACKS]
