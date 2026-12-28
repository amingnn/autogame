"""PC 桌面端更新检测服务（支持 NAS 中枢协同与单机直连检查，不依赖 wol/）。"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from autogame.agent.client import HubClient, resolve_hub_settings
from autogame.agent.config_sync import ConfigSyncManager
from autogame.agent.local_versions import (
    _parse_resource_timestamp,
    collect_local_versions,
    format_maa_resource_label,
)
from autogame.task_manager import TaskManager


DESKTOP_UPDATES_FILENAME = "desktop-updates.json"
VALID_UPDATE_TARGETS = ("arknights", "endfield", "maa_resource")

ARKNIGHTS_VERSION_URL = "https://ak-conf.hypergryph.com/config/prod/official/Android/version"
ENDFIELD_LATEST_URL = (
    "https://launcher.hypergryph.com/api/game/get_latest"
    "?appcode=6LL0KJuqHBVz33WK&channel=1&sub_channel=1"
)
ENDFIELD_LAUNCHER_LATEST_URL = (
    "https://launcher.hypergryph.com/api/launcher/get_latest"
    "?appcode=abYeZZ16BPluCFyT&channel=1&sub_channel=1"
)
_LAUNCHER_BUILD_IN_URL_RE = re.compile(r"HypergryphLauncher_v(\d+(?:\.\d+){2,3})", re.IGNORECASE)
MAA_RESOURCE_REPO_URL = "https://github.com/MaaAssistantArknights/MaaResource"
MAA_RESOURCE_SOURCES = (
    ("MaaResource", "https://raw.githubusercontent.com/MaaAssistantArknights/MaaResource/main/resource/version.json"),
    ("MaaResource(jsDelivr)", "https://cdn.jsdelivr.net/gh/MaaAssistantArknights/MaaResource@main/resource/version.json"),
    ("MaaResource(Fastly)", "https://fastly.jsdelivr.net/gh/MaaAssistantArknights/MaaResource@main/resource/version.json"),
)

_BEIJING_TZ = timezone(timedelta(hours=8))


def _now_iso() -> str:
    return datetime.now(tz=_BEIJING_TZ).isoformat(timespec="seconds")


def _normalize_ver(version: str) -> str:
    return str(version or "").strip().lstrip("vV")


def _is_resource_outdated(local_ver: str, latest_ver: str) -> bool:
    local_clean = str(local_ver or "").strip()
    latest_clean = str(latest_ver or "").strip()
    if not local_clean or not latest_clean:
        return False
    local_dt = _parse_resource_timestamp(local_clean)
    latest_dt = _parse_resource_timestamp(latest_clean)
    if local_dt is not None and latest_dt is not None:
        return latest_dt > local_dt
    return _normalize_ver(local_clean) != _normalize_ver(latest_clean)


def _is_maa_resource_outdated(
    local_ver: str,
    latest_ver: str,
    local_label: str = "",
    latest_label: str = "",
) -> bool:
    ll = str(local_label or "").strip()
    rl = str(latest_label or "").strip()
    if ll and rl:
        return ll != rl
    return _is_resource_outdated(local_ver, latest_ver)


def _is_maa_resource_acked(card: Mapping[str, Any], latest_ver: str, latest_label: str) -> bool:
    acked_ver = str(card.get("acked_version") or "").strip()
    acked_label = str(card.get("acked_display_version") or "").strip()
    if latest_ver and acked_ver == latest_ver:
        return True
    if latest_label and acked_label == latest_label:
        return True
    return False


def _default_local_state() -> dict[str, Any]:
    return {
        "last_checked_at": None,
        "targets": {
            "arknights": {
                "target": "arknights",
                "name": "明日方舟",
                "channel": "official",
                "latest_version": "",
                "client_version": "",
                "res_version": "",
                "local_version": "",
                "acked_version": "",
                "has_update": False,
                "major_pending": False,
                "status": "unknown",
                "checked_at": None,
                "summary": "",
                "url": "",
                "error": "",
            },
            "endfield": {
                "target": "endfield",
                "name": "明日方舟：终末地",
                "channel": "1/1",
                "latest_version": "",
                "client_version": "",
                "pre_download_version": "",
                "pre_patch_version": "",
                "local_version": "",
                "local_source": "",
                "launcher_latest_version": "",
                "launcher_latest_build": "",
                "launcher_local_version": "",
                "launcher_local_source": "",
                "acked_version": "",
                "has_update": False,
                "major_pending": False,
                "status": "unknown",
                "checked_at": None,
                "summary": "",
                "url": "",
                "error": "",
            },
            "maa_resource": {
                "target": "maa_resource",
                "name": "MAA 资源",
                "source": "",
                "latest_version": "",
                "display_version": "",
                "local_version": "",
                "local_display_version": "",
                "acked_version": "",
                "acked_display_version": "",
                "has_update": False,
                "major_pending": False,
                "status": "unknown",
                "checked_at": None,
                "summary": "",
                "url": "",
                "error": "",
            },
        },
        "pending_major_updates": {},
    }


def _default_http_get_json(url: str, timeout: float = 10.0) -> dict[str, Any]:
    session = requests.Session()
    try:
        response = session.get(
            url,
            headers={
                "User-Agent": "AutoGameDesktop/1.0",
                "Accept": "application/json, text/plain, */*",
            },
            timeout=timeout,
        )
        response.raise_for_status()
        parsed = response.json()
        if not isinstance(parsed, dict):
            raise ValueError("响应不是 JSON 对象")
        return parsed
    finally:
        session.close()


class DesktopUpdateService:
    """为 PC 桌面端提供更新快照查询、立即检查与标记已更新能力。"""

    def __init__(
        self,
        *,
        hub_client_factory: Callable[[str, str], HubClient] | None = None,
        http_get_json: Callable[[str, float], dict[str, Any]] | None = None,
        local_versions_fn: Callable[..., dict[str, str]] | None = None,
    ) -> None:
        self._hub_client_factory = hub_client_factory or (lambda url, token: HubClient(url, token))
        self._http_get_json = http_get_json or _default_http_get_json
        self._local_versions_fn = local_versions_fn or collect_local_versions
        self._lock = threading.RLock()

    @staticmethod
    def _cache_path(manager: TaskManager) -> Path:
        return manager.config.paths.data_dir / DESKTOP_UPDATES_FILENAME

    def _load_local_cache(self, path: Path) -> dict[str, Any]:
        base = _default_local_state()
        if not path.is_file():
            return base
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return base
        if not isinstance(raw, dict):
            return base
        base["last_checked_at"] = raw.get("last_checked_at")
        raw_targets = raw.get("targets") if isinstance(raw.get("targets"), dict) else {}
        for key, default_card in base["targets"].items():
            if isinstance(raw_targets.get(key), dict):
                merged = {**default_card, **raw_targets[key]}
                merged["target"] = key
                base["targets"][key] = merged
        pending = raw.get("pending_major_updates")
        if isinstance(pending, dict):
            base["pending_major_updates"] = {
                str(k): copy.deepcopy(v)
                for k, v in pending.items()
                if str(k) in VALID_UPDATE_TARGETS and isinstance(v, dict)
            }
        return base

    @staticmethod
    def _save_local_cache(path: Path, state: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_name(path.name + ".tmp")
        temp_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, path)

    @staticmethod
    def _merge_local_versions_into_state(
        state: dict[str, Any],
        local_versions: Mapping[str, Any],
    ) -> bool:
        """把 PC 最新只读探测版本合并进展示快照，返回是否需要补报给中枢。"""

        targets = state.setdefault("targets", {})
        needs_report = False

        for key in ("arknights", "endfield"):
            local_ver = str(local_versions.get(key) or "").strip()
            card = targets.get(key)
            if not isinstance(card, dict):
                continue
            remote_local = str(card.get("local_version") or "").strip()
            if local_ver and local_ver != remote_local:
                card["local_version"] = local_ver
                needs_report = True
            latest_ver = str(card.get("latest_version") or "").strip()
            eff_local = str(card.get("local_version") or "").strip()
            acked_ver = str(card.get("acked_version") or "").strip()
            if eff_local and latest_ver:
                if _normalize_ver(eff_local) == _normalize_ver(latest_ver):
                    card["major_pending"] = False
                    card["has_update"] = False
                    card["status"] = "ok"
                    if isinstance(state.get("pending_major_updates"), dict):
                        state["pending_major_updates"].pop(key, None)
                elif acked_ver != latest_ver:
                    card["major_pending"] = True
                    card["has_update"] = True
                    card["status"] = "major_update"

        ef_card = targets.get("endfield")
        if isinstance(ef_card, dict):
            for lv_key, card_key in (
                ("endfield_source", "local_source"),
                ("endfield_launcher", "launcher_local_version"),
                ("endfield_launcher_source", "launcher_local_source"),
            ):
                extra_val = str(local_versions.get(lv_key) or "").strip()
                if extra_val and extra_val != str(ef_card.get(card_key) or "").strip():
                    ef_card[card_key] = extra_val
                    needs_report = True

        maa_card = targets.get("maa_resource")
        if isinstance(maa_card, dict):
            res_ver = str(local_versions.get("maa_resource") or "").strip()
            res_label = str(local_versions.get("maa_resource_label") or "").strip()
            remote_res_ver = str(maa_card.get("local_version") or "").strip()
            remote_res_label = str(maa_card.get("local_display_version") or "").strip()
            if res_ver and res_ver != remote_res_ver:
                maa_card["local_version"] = res_ver
                maa_card["local_display_version"] = res_label
                needs_report = True
            elif res_label and res_label != remote_res_label:
                maa_card["local_display_version"] = res_label
                needs_report = True

            eff_local = str(maa_card.get("local_version") or "").strip()
            eff_latest = str(maa_card.get("latest_version") or "").strip()
            eff_local_label = str(maa_card.get("local_display_version") or "").strip()
            eff_latest_label = str(maa_card.get("display_version") or "").strip()
            if eff_local and eff_latest:
                outdated = _is_maa_resource_outdated(eff_local, eff_latest, eff_local_label, eff_latest_label)
                acked = _is_maa_resource_acked(maa_card, eff_latest, eff_latest_label)
                has_update = bool(outdated and not acked)
                maa_card["has_update"] = has_update
                if not maa_card.get("major_pending") and maa_card.get("status") != "error":
                    maa_card["status"] = "update_available" if has_update else "ok"

        return needs_report

    def _report_shadow_async(
        self,
        manager: TaskManager,
        url: str,
        token: str,
    ) -> None:
        def worker() -> None:
            client = self._hub_client_factory(url, token)
            try:
                payload = ConfigSyncManager().collect_reported_state(manager)
                client.report_shadow(payload, timeout=5.0)
            except Exception:
                pass
            finally:
                client.close()

        threading.Thread(target=worker, name="desktop-updates-shadow-sync", daemon=True).start()

    def _collect_local(self, manager: TaskManager, *, allow_adb: bool) -> dict[str, str]:
        try:
            raw = self._local_versions_fn(manager.config, allow_adb=allow_adb) or {}
        except Exception:
            raw = {}
        return {
            "arknights": str(raw.get("arknights") or "").strip(),
            "endfield": str(raw.get("endfield") or "").strip(),
            "endfield_source": str(raw.get("endfield_source") or "").strip(),
            "endfield_launcher": str(raw.get("endfield_launcher") or "").strip(),
            "endfield_launcher_source": str(raw.get("endfield_launcher_source") or "").strip(),
            "maa_resource": str(raw.get("maa_resource") or "").strip(),
            "maa_resource_label": str(raw.get("maa_resource_label") or "").strip(),
        }

    def get_snapshot(self, manager: TaskManager, *, allow_adb: bool = True) -> dict[str, Any]:
        """获取更新雷达快照（优先走 NAS 中枢，未配置或不可达时回退单机缓存）。"""

        local_versions = self._collect_local(manager, allow_adb=allow_adb)
        settings = resolve_hub_settings(manager.config)
        hub_error = ""

        if settings["enabled"] and settings["url"]:
            client = self._hub_client_factory(str(settings["url"]), str(settings["token"]))
            try:
                hub_data = client.fetch_updates(timeout=5.0)
                snapshot = copy.deepcopy(hub_data)
                needs_report = self._merge_local_versions_into_state(snapshot, local_versions)
                if needs_report:
                    self._report_shadow_async(manager, str(settings["url"]), str(settings["token"]))
                snapshot["mode"] = "hub"
                snapshot["hub_error"] = ""
                return snapshot
            except Exception as exc:
                hub_error = str(exc)
            finally:
                client.close()

        cache_path = self._cache_path(manager)
        with self._lock:
            state = self._load_local_cache(cache_path)
            self._merge_local_versions_into_state(state, local_versions)
            state["mode"] = "local"
            state["hub_error"] = hub_error
            return state

    def check_now(self, manager: TaskManager, *, allow_adb: bool = True) -> dict[str, Any]:
        """立即执行更新检查（中枢可达时同步上报并触发 NAS 检查，否则本机直连检查）。"""

        local_versions = self._collect_local(manager, allow_adb=allow_adb)
        settings = resolve_hub_settings(manager.config)
        hub_error = ""

        if settings["enabled"] and settings["url"]:
            client = self._hub_client_factory(str(settings["url"]), str(settings["token"]))
            try:
                try:
                    reported = ConfigSyncManager().collect_reported_state(manager)
                    client.report_shadow(reported, timeout=5.0)
                except Exception:
                    pass
                hub_data = client.check_updates(timeout=20.0)
                snapshot = copy.deepcopy(hub_data)
                self._merge_local_versions_into_state(snapshot, local_versions)
                snapshot["mode"] = "hub"
                snapshot["hub_error"] = ""
                return snapshot
            except Exception as exc:
                hub_error = str(exc)
            finally:
                client.close()

        cache_path = self._cache_path(manager)
        now_iso = _now_iso()
        with self._lock:
            state = self._load_local_cache(cache_path)
            state["last_checked_at"] = now_iso
            self._check_arknights_local(state, now_iso)
            self._check_endfield_local(state, now_iso)
            self._check_maa_resource_local(state, now_iso)
            self._merge_local_versions_into_state(state, local_versions)
            self._save_local_cache(cache_path, state)
            snapshot = copy.deepcopy(state)
            snapshot["mode"] = "local"
            snapshot["hub_error"] = hub_error
            return snapshot

    def _check_arknights_local(self, state: dict[str, Any], now_iso: str) -> None:
        card = state["targets"]["arknights"]
        try:
            data = self._http_get_json(ARKNIGHTS_VERSION_URL, 10.0)
            client_ver = str(data.get("clientVersion") or "").strip()
            res_ver = str(data.get("resVersion") or "").strip()
            if not client_ver:
                raise ValueError("接口未返回 clientVersion")
            card["latest_version"] = client_ver
            card["client_version"] = client_ver
            card["res_version"] = res_ver
            card["checked_at"] = now_iso
            card["error"] = ""
            card["summary"] = f"资源版本 {res_ver}" if res_ver else ""
            local_ver = str(card.get("local_version") or "").strip()
            acked_ver = str(card.get("acked_version") or "").strip()
            if local_ver and _normalize_ver(local_ver) != _normalize_ver(client_ver) and acked_ver != client_ver:
                card["has_update"] = True
                card["major_pending"] = True
                card["status"] = "major_update"
                card["summary"] = f"本地 {local_ver} → 线上 {client_ver}"
                state.setdefault("pending_major_updates", {})["arknights"] = {
                    "target": "arknights",
                    "display_name": "明日方舟",
                    "old_version": local_ver,
                    "new_version": client_ver,
                    "detected_at": now_iso,
                    "summary": card["summary"],
                }
            else:
                card["has_update"] = False
                card["major_pending"] = False
                card["status"] = "ok"
                state.setdefault("pending_major_updates", {}).pop("arknights", None)
        except Exception as exc:
            card["checked_at"] = now_iso
            card["error"] = str(exc)
            if not card.get("latest_version"):
                card["status"] = "error"
                card["summary"] = f"检测失败：{exc}"

    def _check_endfield_local(self, state: dict[str, Any], now_iso: str) -> None:
        card = state["targets"]["endfield"]
        try:
            raw = self._http_get_json(ENDFIELD_LATEST_URL, 10.0)
            body = raw.get("data") if isinstance(raw.get("data"), dict) else raw
            pkg = body.get("pkg") if isinstance(body.get("pkg"), dict) else {}
            pre = body.get("pre_download") if isinstance(body.get("pre_download"), dict) else {}
            pre_patch = body.get("pre_patch") if isinstance(body.get("pre_patch"), dict) else {}
            version = str(body.get("version") or pkg.get("version") or "").strip()
            client_version = str(body.get("client_version") or "").strip()
            pre_patch_ver = str(pre_patch.get("version") or "").strip()
            pre_ver = str(pre.get("version") or body.get("pre_download_version") or pre_patch_ver or "").strip()
            if not version and not pre_ver:
                raise ValueError("接口未返回 version")
            if version:
                card["latest_version"] = version
            if client_version:
                card["client_version"] = client_version
            card["pre_download_version"] = pre_ver
            card["pre_patch_version"] = pre_patch_ver
            try:
                l_raw = self._http_get_json(ENDFIELD_LAUNCHER_LATEST_URL, 10.0)
                l_body = l_raw.get("data") if isinstance(l_raw.get("data"), dict) else l_raw
                l_ver = str(l_body.get("version") or "").strip()
                if l_ver:
                    card["launcher_latest_version"] = l_ver
                match = _LAUNCHER_BUILD_IN_URL_RE.search(str(l_body.get("zip_package_url") or ""))
                if match:
                    card["launcher_latest_build"] = match.group(1)
            except Exception:
                pass
            card["checked_at"] = now_iso
            card["error"] = ""
            card["summary"] = f"开放预下载 {pre_ver}" if pre_ver else ""
            local_ver = str(card.get("local_version") or "").strip()
            acked_ver = str(card.get("acked_version") or "").strip()
            if local_ver and version and _normalize_ver(local_ver) != _normalize_ver(version) and acked_ver != version:
                card["has_update"] = True
                card["major_pending"] = True
                card["status"] = "major_update"
                card["summary"] = f"本地 {local_ver} → 线上 {version}"
                state.setdefault("pending_major_updates", {})["endfield"] = {
                    "target": "endfield",
                    "display_name": "明日方舟：终末地",
                    "old_version": local_ver,
                    "new_version": version,
                    "detected_at": now_iso,
                    "summary": card["summary"],
                }
            else:
                card["has_update"] = False
                card["major_pending"] = False
                card["status"] = "ok"
                state.setdefault("pending_major_updates", {}).pop("endfield", None)
        except Exception as exc:
            card["checked_at"] = now_iso
            card["error"] = str(exc)
            if not card.get("latest_version"):
                card["status"] = "error"
                card["summary"] = f"检测失败：{exc}"

    def _check_maa_resource_local(self, state: dict[str, Any], now_iso: str) -> None:
        card = state["targets"]["maa_resource"]
        last_error: Exception | None = None
        for label, url in MAA_RESOURCE_SOURCES:
            try:
                data = self._http_get_json(url, 10.0)
                ver = str(
                    data.get("last_updated")
                    or data.get("resource_version")
                    or data.get("version")
                    or data.get("date")
                    or ""
                ).strip()
                if not ver:
                    raise ValueError("未找到版本号字段")
                display_ver = format_maa_resource_label(data)
                activity_info = data.get("activity")
                activity_name = (
                    str(activity_info.get("name") or "").strip()
                    if isinstance(activity_info, dict)
                    else ""
                )
                card["source"] = label
                card["latest_version"] = ver
                card["display_version"] = display_ver
                card["checked_at"] = now_iso
                card["url"] = MAA_RESOURCE_REPO_URL
                card["error"] = ""
                card["summary"] = f"适配活动：{activity_name}" if activity_name else ""
                local_ver = str(card.get("local_version") or "").strip()
                local_label = str(card.get("local_display_version") or "").strip()
                outdated = _is_maa_resource_outdated(local_ver, ver, local_label, display_ver)
                acked = _is_maa_resource_acked(card, ver, display_ver)
                has_update = bool(outdated and not acked)
                card["has_update"] = has_update
                card["major_pending"] = False
                card["status"] = "update_available" if has_update else "ok"
                return
            except Exception as exc:
                last_error = exc
        err_msg = str(last_error or "未知错误")
        card["checked_at"] = now_iso
        card["error"] = err_msg
        if not card.get("latest_version"):
            card["status"] = "error"
            card["summary"] = f"检测失败：{err_msg}"

    def ack_target(self, manager: TaskManager, target: str) -> dict[str, Any]:
        """标记指定目标已更新（中枢可达时同步至 NAS，否则写入单机缓存）。"""

        clean_target = str(target or "").strip().lower()
        if clean_target not in VALID_UPDATE_TARGETS:
            raise ValueError(f"不支持的更新目标：{target}")

        local_versions = self._collect_local(manager, allow_adb=False)
        settings = resolve_hub_settings(manager.config)
        hub_error = ""

        if settings["enabled"] and settings["url"]:
            client = self._hub_client_factory(str(settings["url"]), str(settings["token"]))
            try:
                hub_data = client.ack_update(clean_target, timeout=8.0)
                snapshot = copy.deepcopy(hub_data)
                self._merge_local_versions_into_state(snapshot, local_versions)
                snapshot["mode"] = "hub"
                snapshot["hub_error"] = ""
                return snapshot
            except Exception as exc:
                hub_error = str(exc)
            finally:
                client.close()

        cache_path = self._cache_path(manager)
        with self._lock:
            state = self._load_local_cache(cache_path)
            card = state["targets"][clean_target]
            latest = str(card.get("latest_version") or "").strip()
            if latest:
                card["acked_version"] = latest
            if clean_target == "maa_resource":
                latest_label = str(card.get("display_version") or "").strip()
                if latest_label:
                    card["acked_display_version"] = latest_label
            card["major_pending"] = False
            card["has_update"] = False
            card["status"] = "ok"
            state.setdefault("pending_major_updates", {}).pop(clean_target, None)
            self._save_local_cache(cache_path, state)
            self._merge_local_versions_into_state(state, local_versions)
            state["mode"] = "local"
            state["hub_error"] = hub_error
            return state
