"""NAS 端三方更新雷达：明日方舟/PRTS、终末地、MAA 资源定时巡检（纯标准库）。"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

from wol.hub_notify import HubNotifier, build_urllib_opener


logger = logging.getLogger("autogame.wol")

DEFAULT_FETCH_TIMEOUT_SECONDS = 12.0
MAX_NOTIFIED_KEYS = 200
MAX_ACTIVITY_CANDIDATES = 16

ARKNIGHTS_VERSION_URL_TEMPLATE = "https://ak-conf.hypergryph.com/config/prod/{channel}/Android/version"
PRTS_CURRENT_ACTIVITY_URL = (
    "https://prts.wiki/api.php?action=parse&page=%E6%A8%A1%E6%9D%BF:%E5%BD%93%E5%89%8D%E6%B4%BB%E5%8A%A8"
    "&prop=wikitext&format=json"
)
ENDFIELD_LATEST_URL_TEMPLATE = (
    "https://launcher.hypergryph.com/api/game/get_latest"
    "?appcode=6LL0KJuqHBVz33WK&channel={channel}&sub_channel={sub_channel}"
)
ENDFIELD_LAUNCHER_LATEST_URL_TEMPLATE = (
    "https://launcher.hypergryph.com/api/launcher/get_latest"
    "?appcode=abYeZZ16BPluCFyT&channel={channel}&sub_channel={sub_channel}"
)
_LAUNCHER_BUILD_IN_URL_RE = re.compile(r"HypergryphLauncher_v(\d+(?:\.\d+){2,3})", re.IGNORECASE)


def _extract_launcher_build_version(zip_url: str) -> str:
    """从鹰角启动器 zip_package_url 提取完整构建号（如 1.7.4.1711）。"""

    match = _LAUNCHER_BUILD_IN_URL_RE.search(str(zip_url or ""))
    return match.group(1) if match else ""
MAA_RESOURCE_REPO_URL = "https://github.com/MaaAssistantArknights/MaaResource"
MAA_RESOURCE_PRIMARY_URL = "https://raw.githubusercontent.com/MaaAssistantArknights/MaaResource/main/resource/version.json"
MAA_RESOURCE_JSDELIVR_URL = "https://cdn.jsdelivr.net/gh/MaaAssistantArknights/MaaResource@main/resource/version.json"
MAA_RESOURCE_FASTLY_URL = "https://fastly.jsdelivr.net/gh/MaaAssistantArknights/MaaResource@main/resource/version.json"
MAA_OTA_STABLE_URL = "https://ota.maa.plus/MaaAssistantArknights/api/version/stable.json"
MAA_RESOURCE_VERSION_URL = "https://raw.githubusercontent.com/MaaAssistantArknights/MaaResource/main/version.json"
MAA_GITHUB_RELEASE_URL = "https://api.github.com/repos/MaaAssistantArknights/MaaAssistantArknights/releases/latest"

_BEIJING_TZ = timezone(timedelta(hours=8))

VALID_ACK_TARGETS = ("arknights", "endfield", "maa_resource")
TASK_TO_RADAR_TARGETS = {
    "maa": ("arknights", "maa_resource"),
    "maaend": ("endfield",),
}

_STAGE_CODE_PATTERN = re.compile(r"\b([A-Z]{2,4}-\d{1,2})\b")
_UNITY_ENGINE_VERSION_RE = re.compile(r"^20\d{2}\.\d+")


def _is_unity_engine_version(version: str) -> bool:
    """识别形如 2021.3.34 的 Unity 引擎版本号，防止误触发终末地更新提醒。"""

    return bool(_UNITY_ENGINE_VERSION_RE.match(str(version or "").strip()))
_IGNORED_STAGE_PREFIXES = {
    "UTF",
    "HTTP",
    "HTTPS",
    "ISO",
    "PRTS",
    "HTML",
    "JSON",
    "YAML",
    "PNG",
    "JPG",
    "WEBP",
    "RGB",
    "RGBA",
    "CSS",
    "API",
    "URL",
    "URI",
    "GMT",
    "UTC",
    "CST",
    "MD5",
    "SHA",
    "CPU",
    "GPU",
    "RAM",
    "ROM",
    "FPS",
    "JDK",
    "SDK",
}


def apply_github_proxy(url: str, github_proxy_prefix: str = "") -> str:
    """为 GitHub 相关地址可选拼接镜像代理前缀。"""

    prefix = str(github_proxy_prefix or "").strip()
    if not prefix:
        return url
    parsed = urllib.parse.urlparse(url)
    if parsed.hostname in {"github.com", "raw.githubusercontent.com", "api.github.com"}:
        return prefix.rstrip("/") + "/" + url
    return url


def _parse_comparable_datetime(raw: str, default_tz: tzinfo | None = None) -> datetime | None:
    """将 ISO 格式或空格分隔的时间字符串解析为时区对齐的 datetime。"""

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
    if default_tz is not None:
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=default_tz)
        return parsed.astimezone(default_tz)
    return parsed


def _normalize_ver(version: str) -> str:
    return str(version or "").strip().lstrip("vV")


def _versions_differ(local_ver: str, latest_ver: str) -> bool:
    a = _normalize_ver(local_ver)
    b = _normalize_ver(latest_ver)
    if not a or not b:
        return False
    return a != b


def _is_resource_outdated(local_ver: str, latest_ver: str, default_tz: tzinfo | None = None) -> bool:
    """比较 MAA 资源版本：若双方均可解析为时间戳，仅在远端严格更新时判定需要更新。"""

    local_clean = str(local_ver or "").strip()
    latest_clean = str(latest_ver or "").strip()
    if not local_clean or not latest_clean:
        return False
    local_dt = _parse_comparable_datetime(local_clean, default_tz)
    latest_dt = _parse_comparable_datetime(latest_clean, default_tz)
    if local_dt is not None and latest_dt is not None:
        return latest_dt > local_dt
    return _versions_differ(local_clean, latest_clean)


def _is_maa_resource_outdated(
    local_ver: str,
    latest_ver: str,
    local_label: str = "",
    latest_label: str = "",
    default_tz: tzinfo | None = None,
) -> bool:
    """比较 MAA 资源版本：若双方可读标签相同（如同为 跨年欢庆·中坚#1224），忽略单纯的时间戳变化。"""

    ll = str(local_label or "").strip()
    rl = str(latest_label or "").strip()
    if ll and rl:
        return ll != rl
    return _is_resource_outdated(local_ver, latest_ver, default_tz)


def _is_maa_resource_acked(card: dict[str, Any], latest_ver: str, latest_label: str) -> bool:
    """判断当前远端 MAA 资源是否已被用户确认过（兼容版本号与可读标签）。"""

    acked_ver = str(card.get("acked_version") or "").strip()
    acked_label = str(card.get("acked_display_version") or "").strip()
    if latest_ver and acked_ver == latest_ver:
        return True
    if latest_label and acked_label == latest_label:
        return True
    return False


def _parse_unix_timestamp(raw: Any) -> float | None:
    """解析秒级或毫秒级 Unix 时间戳为秒数；无效或非正数返回 None。"""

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


def format_maa_resource_label(data: dict[str, Any]) -> str:
    """按 MAA 客户端规则生成资源可读标签（如 跨年欢庆·中坚#1224）。"""

    if not isinstance(data, dict):
        return ""
    candidates: list[tuple[int, float, str]] = []
    # priority: 0 表示 activity，1 表示 gacha；时间相同时优先 activity
    activity_info = data.get("activity")
    if isinstance(activity_info, dict):
        act_name = str(activity_info.get("name") or "").strip()
        if act_name:
            candidates.append((0, _parse_unix_timestamp(activity_info.get("time")) or 0.0, act_name))
    gacha_info = data.get("gacha")
    if isinstance(gacha_info, dict):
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


def _truncate_summary(text: str, limit: int = 240) -> str:
    cleaned = re.sub(r"\r\n?", "\n", str(text or "")).strip()
    lines = [re.sub(r"^#+\s*", "", line).strip() for line in cleaned.splitlines() if line.strip()]
    joined = " | ".join(lines[:4])
    if len(joined) > limit:
        return joined[: limit - 1].rstrip() + "…"
    return joined


def parse_prts_activity_candidates(raw_data: Any) -> tuple[str, list[dict[str, str]]]:
    """从 PRTS Wiki API 响应或 wikitext 解析当前活动名称与关卡候选列表。"""

    wikitext = ""
    explicit_activity = ""
    explicit_stages: list[str] = []

    if isinstance(raw_data, dict):
        if isinstance(raw_data.get("stages"), list):
            explicit_activity = str(raw_data.get("activity") or raw_data.get("activity_name") or "").strip()
            for item in raw_data["stages"]:
                code = str(item or "").strip().upper()
                if _STAGE_CODE_PATTERN.fullmatch(code) and code not in explicit_stages:
                    explicit_stages.append(code)
        parse_obj = raw_data.get("parse")
        if isinstance(parse_obj, dict):
            wt = parse_obj.get("wikitext")
            if isinstance(wt, dict):
                wikitext = str(wt.get("*") or wt.get("text") or "")
            elif isinstance(wt, str):
                wikitext = wt
            if not explicit_activity:
                title = str(parse_obj.get("title") or "").strip()
                if title and not title.startswith("模板:"):
                    explicit_activity = title
        elif isinstance(raw_data.get("query"), dict):
            pages = raw_data["query"].get("pages")
            if isinstance(pages, dict):
                for page in pages.values():
                    if not isinstance(page, dict):
                        continue
                    revs = page.get("revisions")
                    if isinstance(revs, list) and revs and isinstance(revs[0], dict):
                        wikitext = str(revs[0].get("*") or revs[0].get("slots", {}).get("main", {}).get("*") or "")
                        break
    elif isinstance(raw_data, str):
        wikitext = raw_data

    activity_name = explicit_activity
    if not activity_name and wikitext:
        for pattern in (
            r"(?:活动名称|活动名|name|title)\s*=\s*([^\n|{}<>]+)",
            r"==+\s*([^=\n]+?)\s*==+",
            r"\[\[([^|\]:#]+?)(?:\|([^\]]+?))?\]\]",
        ):
            for match in re.finditer(pattern, wikitext):
                candidate = (match.group(2) if match.lastindex and match.lastindex >= 2 and match.group(2) else match.group(1)).strip()
                if not candidate:
                    continue
                if any(candidate.startswith(bad) for bad in ("File:", "文件:", "Category:", "分类:", "模板:", "Template:")):
                    continue
                if _STAGE_CODE_PATTERN.fullmatch(candidate.upper()):
                    continue
                if len(candidate) >= 2:
                    activity_name = candidate
                    break
            if activity_name:
                break

    stages = list(explicit_stages)
    if wikitext:
        for match in _STAGE_CODE_PATTERN.finditer(wikitext):
            code = match.group(1).upper()
            prefix = code.split("-", 1)[0]
            if prefix in _IGNORED_STAGE_PREFIXES:
                continue
            if code not in stages:
                stages.append(code)
            if len(stages) >= MAX_ACTIVITY_CANDIDATES:
                break

    items = [
        {
            "stage": code,
            "activity": activity_name,
            "label": f"{code} · {activity_name}" if activity_name else code,
        }
        for code in stages[:MAX_ACTIVITY_CANDIDATES]
    ]
    return activity_name, items


def _default_radar_state() -> dict[str, Any]:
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
                "summary": "尚未检查",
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
                "summary": "尚未检查",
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
                "summary": "尚未检查",
                "url": "",
                "error": "",
            },
        },
        "pending_major_updates": {},
        "activity_candidates": [],
        "activity_name": "",
        "activity_updated_at": None,
        "activity_error": "",
        "notified_keys": [],
    }


class UpdateRadar:
    """定时巡检四方版本更新，维护未处理大版本标记并触发中文日志/Server 酱提醒。"""

    def __init__(
        self,
        state_path: Path,
        *,
        notifier: HubNotifier,
        settings_provider: Callable[[], dict[str, Any]],
        now_fn: Callable[[], datetime],
        task_counts_provider: Callable[[], dict[str, int]] | None = None,
        http_getter: Callable[[str, str, float], tuple[int, str]] | None = None,
        timeout: float = DEFAULT_FETCH_TIMEOUT_SECONDS,
    ) -> None:
        self.state_path = Path(state_path)
        self.notifier = notifier
        self._settings_provider = settings_provider
        self._now_fn = now_fn
        self._has_custom_task_counts_provider = task_counts_provider is not None
        self._task_counts_provider = task_counts_provider or (lambda: {})
        self._http_getter = http_getter or self._default_http_get
        self._timeout = max(1.0, float(timeout))
        self._lock = threading.RLock()
        self._check_lock = threading.Lock()
        self._checking = False
        self._state = self._load_or_init()
        self._prev_task_states: dict[str, str] = {}

    def set_task_counts_provider(self, provider: Callable[[], dict[str, int]]) -> None:
        """绑定任务成功次数查询回调，供大版本提醒基线对比使用。"""

        self._task_counts_provider = provider
        self._has_custom_task_counts_provider = True

    @staticmethod
    def _default_http_get(url: str, http_proxy: str, timeout: float) -> tuple[int, str]:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "AutoGameHub/1.0",
                "Accept": "application/json, text/plain, */*",
            },
            method="GET",
        )
        opener = build_urllib_opener(http_proxy)
        with opener.open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            body = response.read().decode("utf-8", errors="replace")
            return status, body

    def _fetch_json(self, url: str, *, http_proxy: str) -> dict[str, Any]:
        status, body = self._http_getter(url, http_proxy, self._timeout)
        if not 200 <= status < 300:
            raise RuntimeError(f"HTTP {status}")
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            raise ValueError("响应不是 JSON 对象")
        return parsed

    def _fetch_github_json(self, url: str, *, http_proxy: str, github_proxy_prefix: str) -> dict[str, Any]:
        proxied = apply_github_proxy(url, github_proxy_prefix)
        if proxied != url:
            try:
                return self._fetch_json(proxied, http_proxy=http_proxy)
            except Exception as exc:
                logger.debug("GitHub 代理地址请求失败（%s），回退直连：%s", proxied, exc)
        return self._fetch_json(url, http_proxy=http_proxy)

    def _load_or_init(self) -> dict[str, Any]:
        with self._lock:
            base = _default_radar_state()
            if not self.state_path.is_file():
                self._write_locked(base)
                return base
            try:
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._write_locked(base)
                return base
            if not isinstance(raw, dict):
                self._write_locked(base)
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
                    if str(k) in VALID_ACK_TARGETS and isinstance(v, dict)
                }
            candidates = raw.get("activity_candidates")
            if isinstance(candidates, list):
                base["activity_candidates"] = copy.deepcopy(candidates)[:MAX_ACTIVITY_CANDIDATES]
            base["activity_name"] = str(raw.get("activity_name") or "")
            base["activity_updated_at"] = raw.get("activity_updated_at")
            base["activity_error"] = str(raw.get("activity_error") or "")
            notified = raw.get("notified_keys")
            if isinstance(notified, list):
                base["notified_keys"] = [str(item) for item in notified][-MAX_NOTIFIED_KEYS:]
            dirty = False
            ef_card = base["targets"]["endfield"]
            if _is_unity_engine_version(str(ef_card.get("local_version") or "")):
                ef_card["local_version"] = ""
                dirty = True
            ef_pending = base["pending_major_updates"].get("endfield")
            if isinstance(ef_pending, dict) and _is_unity_engine_version(str(ef_pending.get("old_version") or "")):
                base["pending_major_updates"].pop("endfield", None)
                ef_card["major_pending"] = False
                ef_card["has_update"] = False
                ef_card["status"] = "ok" if ef_card.get("latest_version") else "unknown"
                pre_ver = str(ef_card.get("pre_download_version") or "").strip()
                ef_card["summary"] = f"开放预下载 {pre_ver}" if pre_ver else ""
                dirty = True
            if dirty:
                self._write_locked(base)
            return base

    def _write_locked(self, data: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.state_path.with_name(self.state_path.name + ".tmp")
        temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp_path, self.state_path)

    def _record_notified_key_locked(self, key: str) -> bool:
        """若 key 未推送过则记录并返回 True，否则返回 False（去重）。"""

        keys = self._state.setdefault("notified_keys", [])
        if key in keys:
            return False
        keys.append(key)
        if len(keys) > MAX_NOTIFIED_KEYS:
            self._state["notified_keys"] = keys[-MAX_NOTIFIED_KEYS:]
        return True

    def sync_local_tool_versions(self, tool_versions: dict[str, Any]) -> None:
        """兼容入口：将 PC 上报的工具版本转发给 sync_local_versions。"""

        self.sync_local_versions(tool_versions=tool_versions)

    def sync_local_versions(
        self,
        local_versions: dict[str, Any] | None = None,
        *,
        tool_versions: dict[str, Any] | None = None,
    ) -> None:
        """同步 PC 上报的双游戏与 MAA 资源本地版本，并刷新更新状态与大版本提醒。"""

        lv = local_versions if isinstance(local_versions, dict) else {}
        tv = tool_versions if isinstance(tool_versions, dict) else {}
        if not lv and not tv:
            return

        now = self._now_fn()
        now_iso = now.isoformat(timespec="seconds")
        today_str = now.strftime("%Y-%m-%d")
        task_counts = self._task_counts_provider() or {}

        with self._lock:
            changed = False
            game_specs = (
                ("arknights", "maa", "明日方舟"),
                ("endfield", "maaend", "明日方舟：终末地"),
            )
            for target_key, task_name, display_name in game_specs:
                card = self._state["targets"][target_key]
                ver = str(lv.get(target_key) or "").strip()
                if target_key == "endfield" and _is_unity_engine_version(ver):
                    ver = ""
                if target_key == "endfield" and _is_unity_engine_version(str(card.get("local_version") or "")):
                    card["local_version"] = ""
                    card["local_source"] = ""
                    changed = True
                    ef_pending = self._state["pending_major_updates"].get("endfield")
                    if isinstance(ef_pending, dict) and _is_unity_engine_version(str(ef_pending.get("old_version") or "")):
                        self._state["pending_major_updates"].pop("endfield", None)
                        card["major_pending"] = False
                        card["has_update"] = False
                        card["status"] = "ok" if card.get("latest_version") else "unknown"
                        pre_ver = str(card.get("pre_download_version") or "").strip()
                        card["summary"] = f"开放预下载 {pre_ver}" if pre_ver else ""
                if ver and card.get("local_version") != ver:
                    card["local_version"] = ver
                    changed = True
                if target_key == "endfield":
                    for lv_key, card_key in (
                        ("endfield_source", "local_source"),
                        ("endfield_launcher", "launcher_local_version"),
                        ("endfield_launcher_source", "launcher_local_source"),
                    ):
                        extra_val = str(lv.get(lv_key) or "").strip()
                        if extra_val and card.get(card_key) != extra_val:
                            card[card_key] = extra_val
                            changed = True

                local_ver = str(card.get("local_version") or "").strip()
                latest_ver = str(card.get("latest_version") or "").strip()
                if not local_ver or not latest_ver:
                    continue

                acked_ver = str(card.get("acked_version") or "").strip()
                if _normalize_ver(local_ver) == _normalize_ver(latest_ver):
                    if target_key in self._state["pending_major_updates"]:
                        self._state["pending_major_updates"].pop(target_key, None)
                        changed = True
                    if card.get("major_pending") or card.get("has_update") or card.get("status") == "major_update":
                        card["major_pending"] = False
                        card["has_update"] = False
                        card["status"] = "ok"
                        if target_key == "arknights":
                            card["summary"] = f"资源版本 {card['res_version']}" if card.get("res_version") else ""
                        elif target_key == "endfield":
                            pre_ver = str(card.get("pre_download_version") or "").strip()
                            card["summary"] = f"开放预下载 {pre_ver}" if pre_ver else ""
                        changed = True
                elif acked_ver != latest_ver:
                    summary = f"本地 {local_ver} → 线上 {latest_ver}"
                    if not card.get("major_pending") or not card.get("has_update") or card.get("status") != "major_update":
                        card["major_pending"] = True
                        card["has_update"] = True
                        card["status"] = "major_update"
                        card["summary"] = summary
                        changed = True
                    if target_key not in self._state["pending_major_updates"]:
                        self._state["pending_major_updates"][target_key] = {
                            "target": target_key,
                            "task_name": task_name,
                            "display_name": display_name,
                            "channel": str(card.get("channel") or ""),
                            "old_version": local_ver,
                            "new_version": latest_ver,
                            "detected_at": now_iso,
                            "summary": summary,
                            "baseline_success_count": int(task_counts.get(task_name, 0)),
                            "baseline_date": today_str,
                        }
                        changed = True

            # MAA 资源：使用本地 resource/version.json（或 cache 更新目录）及对应可读标签
            maa_card = self._state["targets"]["maa_resource"]
            res_local = str(lv.get("maa_resource") or "").strip()
            has_label_key = "maa_resource_label" in lv
            res_local_label = str(lv.get("maa_resource_label") or "").strip()
            prev_res_local = str(maa_card.get("local_version") or "").strip()
            if res_local and prev_res_local != res_local:
                maa_card["local_version"] = res_local
                if has_label_key:
                    maa_card["local_display_version"] = res_local_label
                else:
                    maa_card["local_display_version"] = ""
                changed = True
            elif has_label_key and res_local_label and maa_card.get("local_display_version") != res_local_label:
                maa_card["local_display_version"] = res_local_label
                changed = True

            eff_local = str(maa_card.get("local_version") or "").strip()
            eff_latest = str(maa_card.get("latest_version") or "").strip()
            eff_local_label = str(maa_card.get("local_display_version") or "").strip()
            eff_latest_label = str(maa_card.get("display_version") or "").strip()
            if eff_local and eff_latest:
                outdated = _is_maa_resource_outdated(
                    eff_local, eff_latest, eff_local_label, eff_latest_label, now.tzinfo
                )
                acked = _is_maa_resource_acked(maa_card, eff_latest, eff_latest_label)
                new_has = bool(outdated and not acked)
                if maa_card.get("has_update") != new_has:
                    maa_card["has_update"] = new_has
                    changed = True
                if not maa_card.get("major_pending"):
                    new_status = "update_available" if new_has else "ok"
                    if maa_card.get("status") != new_status and maa_card.get("status") != "error":
                        maa_card["status"] = new_status
                        changed = True

            if changed:
                self._write_locked(self._state)

    def clear_major_update_on_task_success(
        self,
        tasks: list[dict[str, Any]],
        *,
        now: datetime | None = None,
    ) -> list[str]:
        """当对应任务在检测到大版本更新后有新的成功记录时，自动清除未处理标记。"""

        if not isinstance(tasks, list):
            return []
        current = now or self._now_fn()
        today_str = current.strftime("%Y-%m-%d")
        cleared_targets: list[str] = []

        with self._lock:
            pending = self._state.get("pending_major_updates") or {}
            if not pending:
                # 仍记录任务状态，便于下次识别 running -> succeeded 跳变
                for item in tasks:
                    if isinstance(item, dict) and item.get("name"):
                        self._prev_task_states[str(item["name"])] = str(item.get("state") or "").lower()
                return []

            for item in tasks:
                if not isinstance(item, dict):
                    continue
                task_name = str(item.get("name") or "").strip().lower()
                if not task_name:
                    continue
                cur_state = str(item.get("state") or "").strip().lower()
                prev_state = self._prev_task_states.get(task_name, "")
                self._prev_task_states[task_name] = cur_state

                related = TASK_TO_RADAR_TARGETS.get(task_name, ())
                if not related:
                    continue

                try:
                    cur_count = int(item.get("today_success_count") or 0)
                except (TypeError, ValueError):
                    cur_count = 0
                last_success_at = str(item.get("last_success_at") or "").strip()

                for target in related:
                    info = pending.get(target)
                    if not isinstance(info, dict):
                        continue
                    detected_at = str(info.get("detected_at") or "")
                    baseline_count = int(info.get("baseline_success_count") or 0)
                    baseline_date = str(info.get("baseline_date") or "")

                    is_new_success = False
                    last_success_dt = _parse_comparable_datetime(last_success_at, current.tzinfo)
                    detected_dt = _parse_comparable_datetime(detected_at, current.tzinfo)
                    if last_success_dt is not None and detected_dt is not None and last_success_dt > detected_dt:
                        is_new_success = True
                    elif baseline_date and today_str != baseline_date and cur_count > 0:
                        is_new_success = True
                    elif cur_count > baseline_count:
                        is_new_success = True
                    elif prev_state == "running" and cur_state in {"succeeded", "completed"}:
                        is_new_success = True

                    if is_new_success:
                        cleared_targets.append(target)

            if cleared_targets:
                for target in cleared_targets:
                    info = self._state["pending_major_updates"].pop(target, None)
                    card = self._state["targets"].get(target)
                    if isinstance(card, dict):
                        latest = str(card.get("latest_version") or "").strip()
                        if latest:
                            card["acked_version"] = latest
                        card["major_pending"] = False
                        if target in {"arknights", "endfield"}:
                            card["has_update"] = False
                        if card.get("status") == "major_update":
                            card["status"] = "update_available" if card.get("has_update") else "ok"
                    if isinstance(info, dict):
                        display = str(info.get("display_name") or target)
                        self.notifier.notify(
                            category="大版本提醒清除",
                            title=f"{display} 对应任务已成功执行，自动清除大版本更新提醒",
                            lines=[
                                f"目标：{display}（{target}）",
                                f"版本：{info.get('new_version') or '-'}",
                                "触发原因：收到 PC 端任务新成功上报",
                            ],
                            send_server_chan=False,
                        )
                self._write_locked(self._state)

        return cleared_targets

    def ack_major_update(self, target: str) -> dict[str, Any]:
        """手动确认已处理某个大版本更新提醒。"""

        clean_target = str(target or "").strip().lower()
        if clean_target not in VALID_ACK_TARGETS:
            raise ValueError(f"不支持的确认目标：{target!r}（仅支持 {' / '.join(VALID_ACK_TARGETS)}）")

        with self._lock:
            removed = self._state["pending_major_updates"].pop(clean_target, None)
            card = self._state["targets"].get(clean_target)
            if isinstance(card, dict):
                latest = str(card.get("latest_version") or "").strip()
                if latest:
                    card["acked_version"] = latest
                if clean_target == "maa_resource":
                    latest_label = str(card.get("display_version") or "").strip()
                    if latest_label:
                        card["acked_display_version"] = latest_label
                card["major_pending"] = False
                card["has_update"] = False
                if card.get("status") in {"major_update", "update_available", "hot_update"}:
                    card["status"] = "ok"
            self._write_locked(self._state)

        if isinstance(removed, dict):
            display = str(removed.get("display_name") or clean_target)
            self.notifier.notify(
                category="大版本提醒确认",
                title=f"{display} 大版本更新已标记为已处理",
                lines=[
                    f"目标：{display}（{clean_target}）",
                    f"版本：{removed.get('new_version') or '-'}",
                ],
                send_server_chan=False,
            )
        return self.get_full_snapshot()

    def check_now(self) -> dict[str, Any]:
        """立即执行一轮四方更新巡检并持久化结果。"""

        with self._check_lock:
            with self._lock:
                self._checking = True
            try:
                settings = self._settings_provider() or {}
                now = self._now_fn()
                now_iso = now.isoformat(timespec="seconds")
                today_str = now.strftime("%Y-%m-%d")
                http_proxy = str(settings.get("http_proxy") or "").strip()
                github_proxy_prefix = str(settings.get("github_proxy_prefix") or "").strip()
                arknights_channel = str(settings.get("arknights_channel") or "official").strip().lower()
                endfield_channel = str(settings.get("endfield_channel") or "1").strip() or "1"
                endfield_sub_channel = str(settings.get("endfield_sub_channel") or "1").strip() or "1"
                task_counts = self._task_counts_provider() or {}

                events: list[dict[str, Any]] = []

                events.extend(
                    self._check_arknights_and_prts(
                        channel=arknights_channel,
                        http_proxy=http_proxy,
                        now_iso=now_iso,
                        today_str=today_str,
                        baseline_maa_count=int(task_counts.get("maa", 0)),
                    )
                )
                events.extend(
                    self._check_endfield(
                        channel=endfield_channel,
                        sub_channel=endfield_sub_channel,
                        http_proxy=http_proxy,
                        now_iso=now_iso,
                        today_str=today_str,
                        baseline_maaend_count=int(task_counts.get("maaend", 0)),
                    )
                )
                events.extend(
                    self._check_maa_resource(
                        http_proxy=http_proxy,
                        github_proxy_prefix=github_proxy_prefix,
                        now_iso=now_iso,
                    )
                )

                with self._lock:
                    self._state["last_checked_at"] = now_iso
                    self._write_locked(self._state)

                snapshot = self.get_full_snapshot()
                snapshot["new_events"] = events
                return snapshot
            finally:
                with self._lock:
                    self._checking = False

    def _check_arknights_and_prts(
        self,
        *,
        channel: str,
        http_proxy: str,
        now_iso: str,
        today_str: str,
        baseline_maa_count: int,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        version_url = ARKNIGHTS_VERSION_URL_TEMPLATE.format(channel=urllib.parse.quote(channel))
        try:
            data = self._fetch_json(version_url, http_proxy=http_proxy)
            client_ver = str(data.get("clientVersion") or "").strip()
            res_ver = str(data.get("resVersion") or "").strip()
            if not client_ver and not res_ver:
                raise ValueError("版本接口未返回 clientVersion 或 resVersion")

            pending_notifies: list[dict[str, Any]] = []
            with self._lock:
                card = self._state["targets"]["arknights"]
                prev_channel = str(card.get("channel") or "")
                prev_client = str(card.get("client_version") or "")
                prev_res = str(card.get("res_version") or "")
                same_channel = (not prev_channel) or (prev_channel == channel)

                card["channel"] = channel
                card["checked_at"] = now_iso
                card["error"] = ""
                if client_ver:
                    card["client_version"] = client_ver
                    card["latest_version"] = client_ver
                if res_ver:
                    card["res_version"] = res_ver

                local_ver = str(card.get("local_version") or "").strip()
                acked_ver = str(card.get("acked_version") or "").strip()
                local_matches = bool(local_ver and client_ver and _normalize_ver(local_ver) == _normalize_ver(client_ver))
                local_outdated = bool(
                    local_ver and client_ver and _normalize_ver(local_ver) != _normalize_ver(client_ver) and acked_ver != client_ver
                )

                if local_matches:
                    self._state["pending_major_updates"].pop("arknights", None)
                    card["major_pending"] = False
                    card["has_update"] = False
                    card["status"] = "ok"
                    card["summary"] = f"资源版本 {res_ver}" if res_ver else ""
                elif (same_channel and prev_client and client_ver and client_ver != prev_client) or local_outdated:
                    old_ver = local_ver if local_outdated else prev_client
                    summary = f"客户端大版本更新：{old_ver} → {client_ver}"
                    card["has_update"] = True
                    card["major_pending"] = True
                    card["status"] = "major_update"
                    card["summary"] = summary
                    existing_pending = self._state["pending_major_updates"].get("arknights")
                    if not isinstance(existing_pending, dict) or existing_pending.get("new_version") != client_ver:
                        self._state["pending_major_updates"]["arknights"] = {
                            "target": "arknights",
                            "task_name": "maa",
                            "display_name": "明日方舟",
                            "channel": channel,
                            "old_version": old_ver,
                            "new_version": client_ver,
                            "res_version": res_ver,
                            "detected_at": now_iso,
                            "summary": summary,
                            "baseline_success_count": baseline_maa_count,
                            "baseline_date": today_str,
                        }
                    dedup_key = f"arknights:client:{channel}:{client_ver}"
                    if self._record_notified_key_locked(dedup_key):
                        pending_notifies.append(
                            {
                                "category": "大版本更新",
                                "title": f"明日方舟 客户端大版本更新（{old_ver} → {client_ver}）",
                                "lines": [
                                    f"渠道：{channel}",
                                    f"客户端版本：{old_ver} → {client_ver}",
                                    f"资源版本：{res_ver or '-'}",
                                    "提醒：检测到客户端强更，可能需要手动更新安装包/模拟器；已置位大版本提醒标记。",
                                ],
                            }
                        )
                        events.append({"target": "arknights", "kind": "major_update", "version": client_ver})
                else:
                    if not card.get("major_pending"):
                        card["status"] = "ok"
                        card["has_update"] = False
                        card["summary"] = f"资源版本 {res_ver}" if res_ver else ""

                if same_channel and prev_res and res_ver and res_ver != prev_res:
                    if not card.get("major_pending"):
                        card["status"] = "hot_update"
                        card["summary"] = f"资源热更：{res_ver}"
                    dedup_key = f"arknights:res:{channel}:{res_ver}"
                    if self._record_notified_key_locked(dedup_key):
                        pending_notifies.append(
                            {
                                "category": "热更新",
                                "title": f"明日方舟 资源热更新（{res_ver}）",
                                "lines": [
                                    f"渠道：{channel}",
                                    f"客户端版本：{client_ver or prev_client or '-'}",
                                    f"资源版本：{prev_res} → {res_ver}",
                                    "说明：常规热更新，通常无需手动更新客户端。",
                                ],
                            }
                        )
                        events.append({"target": "arknights", "kind": "hot_update", "version": res_ver})
                self._write_locked(self._state)

            for args in pending_notifies:
                self.notifier.notify(**args)
        except Exception as exc:
            logger.warning("明日方舟版本检查失败：%s", exc)
            with self._lock:
                card = self._state["targets"]["arknights"]
                card["checked_at"] = now_iso
                card["error"] = str(exc)
                if not card.get("latest_version"):
                    card["status"] = "error"
                    card["summary"] = f"检测失败：{exc}"
                self._write_locked(self._state)

        # PRTS Wiki 活动关解析（单源失败静默降级，绝不影响主版本检查）
        try:
            prts_data = self._fetch_json(PRTS_CURRENT_ACTIVITY_URL, http_proxy=http_proxy)
            activity_name, candidates = parse_prts_activity_candidates(prts_data)
            with self._lock:
                if candidates:
                    self._state["activity_candidates"] = candidates
                    self._state["activity_name"] = activity_name
                    self._state["activity_updated_at"] = now_iso
                self._state["activity_error"] = ""
                self._write_locked(self._state)
        except Exception as exc:
            logger.debug("PRTS Wiki 活动关解析降级忽略：%s", exc)
            with self._lock:
                self._state["activity_error"] = str(exc)
                self._write_locked(self._state)

        return events

    def _check_endfield(
        self,
        *,
        channel: str,
        sub_channel: str,
        http_proxy: str,
        now_iso: str,
        today_str: str,
        baseline_maaend_count: int,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        url = ENDFIELD_LATEST_URL_TEMPLATE.format(
            channel=urllib.parse.quote(channel),
            sub_channel=urllib.parse.quote(sub_channel),
        )
        channel_tag = f"{channel}/{sub_channel}"
        try:
            raw = self._fetch_json(url, http_proxy=http_proxy)
            body = raw.get("data") if isinstance(raw.get("data"), dict) else raw
            pkg = body.get("pkg") if isinstance(body.get("pkg"), dict) else {}
            pre = body.get("pre_download") if isinstance(body.get("pre_download"), dict) else {}
            pre_patch = body.get("pre_patch") if isinstance(body.get("pre_patch"), dict) else {}
            version = str(body.get("version") or pkg.get("version") or "").strip()
            client_version = str(body.get("client_version") or "").strip()
            pre_patch_ver = str(pre_patch.get("version") or "").strip()
            pre_ver = str(pre.get("version") or body.get("pre_download_version") or pre_patch_ver or "").strip()
            if not version and not pre_ver:
                raise ValueError("终末地接口未返回 version")

            # 同步只读探测鹰角启动器线上版本（仅作观测对照，失败静默降级且不触发游戏大版本强更）
            launcher_latest_ver = ""
            launcher_latest_build = ""
            launcher_url = ENDFIELD_LAUNCHER_LATEST_URL_TEMPLATE.format(
                channel=urllib.parse.quote(channel),
                sub_channel=urllib.parse.quote(sub_channel),
            )
            try:
                l_raw = self._fetch_json(launcher_url, http_proxy=http_proxy)
                l_body = l_raw.get("data") if isinstance(l_raw.get("data"), dict) else l_raw
                launcher_latest_ver = str(l_body.get("version") or "").strip()
                launcher_latest_build = _extract_launcher_build_version(
                    str(l_body.get("zip_package_url") or "")
                )
            except Exception as exc:
                logger.debug("鹰角启动器版本检查降级忽略：%s", exc)

            pending_notifies: list[dict[str, Any]] = []
            with self._lock:
                card = self._state["targets"]["endfield"]
                prev_channel = str(card.get("channel") or "")
                prev_ver = str(card.get("latest_version") or "")
                prev_pre = str(card.get("pre_download_version") or "")
                same_channel = (not prev_channel) or (prev_channel == channel_tag)

                card["channel"] = channel_tag
                card["checked_at"] = now_iso
                card["error"] = ""
                if version:
                    card["latest_version"] = version
                if client_version:
                    card["client_version"] = client_version
                card["pre_download_version"] = pre_ver
                card["pre_patch_version"] = pre_patch_ver
                if launcher_latest_ver:
                    card["launcher_latest_version"] = launcher_latest_ver
                if launcher_latest_build:
                    card["launcher_latest_build"] = launcher_latest_build

                local_ver = str(card.get("local_version") or "").strip()
                acked_ver = str(card.get("acked_version") or "").strip()
                local_matches = bool(local_ver and version and _normalize_ver(local_ver) == _normalize_ver(version))
                local_outdated = bool(
                    local_ver and version and _normalize_ver(local_ver) != _normalize_ver(version) and acked_ver != version
                )

                if local_matches:
                    self._state["pending_major_updates"].pop("endfield", None)
                    card["major_pending"] = False
                    card["has_update"] = False
                    card["status"] = "ok"
                    card["summary"] = f"开放预下载 {pre_ver}" if pre_ver else ""
                elif (same_channel and prev_ver and version and version != prev_ver) or local_outdated:
                    old_ver = local_ver if local_outdated else prev_ver
                    summary = f"游戏版本更新：{old_ver} → {version}"
                    card["has_update"] = True
                    card["major_pending"] = True
                    card["status"] = "major_update"
                    card["summary"] = summary
                    existing_pending = self._state["pending_major_updates"].get("endfield")
                    if not isinstance(existing_pending, dict) or existing_pending.get("new_version") != version:
                        self._state["pending_major_updates"]["endfield"] = {
                            "target": "endfield",
                            "task_name": "maaend",
                            "display_name": "明日方舟：终末地",
                            "channel": channel_tag,
                            "old_version": old_ver,
                            "new_version": version,
                            "detected_at": now_iso,
                            "summary": summary,
                            "baseline_success_count": baseline_maaend_count,
                            "baseline_date": today_str,
                        }
                    dedup_key = f"endfield:version:{channel_tag}:{version}"
                    if self._record_notified_key_locked(dedup_key):
                        pending_notifies.append(
                            {
                                "category": "大版本更新",
                                "title": f"明日方舟：终末地 版本更新（{old_ver} → {version}）",
                                "lines": [
                                    f"渠道：{channel_tag}",
                                    f"游戏版本：{old_ver} → {version}",
                                    "提醒：检测到终末地版本更新，可能需要启动器更新客户端；已置位大版本提醒标记。",
                                ],
                            }
                        )
                        events.append({"target": "endfield", "kind": "major_update", "version": version})
                elif not card.get("major_pending"):
                    card["status"] = "ok"
                    card["has_update"] = False
                    card["summary"] = f"开放预下载 {pre_ver}" if pre_ver else ""

                if pre_ver and pre_ver != prev_pre:
                    dedup_pre = f"endfield:predownload:{channel_tag}:{pre_ver}"
                    if self._record_notified_key_locked(dedup_pre):
                        pending_notifies.append(
                            {
                                "category": "预下载提醒",
                                "title": f"明日方舟：终末地 开放预下载（{pre_ver}）",
                                "lines": [
                                    f"渠道：{channel_tag}",
                                    f"当前正式版本：{version or prev_ver or '-'}",
                                    f"预下载版本：{pre_ver}",
                                ],
                            }
                        )
                        events.append({"target": "endfield", "kind": "pre_download", "version": pre_ver})

                self._write_locked(self._state)

            for args in pending_notifies:
                self.notifier.notify(**args)
        except Exception as exc:
            logger.warning("终末地版本检查失败：%s", exc)
            with self._lock:
                card = self._state["targets"]["endfield"]
                card["checked_at"] = now_iso
                card["error"] = str(exc)
                if not card.get("latest_version"):
                    card["status"] = "error"
                    card["summary"] = f"检测失败：{exc}"
                self._write_locked(self._state)
        return events

    def _check_maa_resource(
        self,
        *,
        http_proxy: str,
        github_proxy_prefix: str,
        now_iso: str,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        last_error: Exception | None = None
        parsed_version = ""
        parsed_display_version = ""
        parsed_summary = ""
        parsed_url = ""
        source_label = ""

        # 依次尝试 MaaResource 主源 -> jsDelivr -> Fastly -> 根目录 version.json
        sources = (
            ("MaaResource", MAA_RESOURCE_PRIMARY_URL, True),
            ("MaaResource(jsDelivr)", MAA_RESOURCE_JSDELIVR_URL, False),
            ("MaaResource(Fastly)", MAA_RESOURCE_FASTLY_URL, False),
            ("MaaResource(root)", MAA_RESOURCE_VERSION_URL, True),
        )
        for label, url, use_gh_proxy in sources:
            try:
                data = (
                    self._fetch_github_json(url, http_proxy=http_proxy, github_proxy_prefix=github_proxy_prefix)
                    if use_gh_proxy
                    else self._fetch_json(url, http_proxy=http_proxy)
                )
                ver = str(
                    data.get("last_updated")
                    or data.get("resource_version")
                    or data.get("version")
                    or data.get("tag_name")
                    or data.get("date")
                    or ""
                ).strip()
                if not ver:
                    raise ValueError("未找到版本号字段")
                parsed_version = ver
                parsed_display_version = format_maa_resource_label(data)
                parsed_url = str(data.get("html_url") or data.get("url") or "").strip() or MAA_RESOURCE_REPO_URL
                activity_info = data.get("activity")
                activity_name = (
                    str(activity_info.get("name") or "").strip()
                    if isinstance(activity_info, dict)
                    else ""
                )
                raw_desc = str(data.get("details") or data.get("body") or data.get("name") or "").strip()
                if activity_name:
                    parsed_summary = f"适配活动：{activity_name}"
                elif raw_desc:
                    parsed_summary = _truncate_summary(raw_desc)
                else:
                    parsed_summary = f"来源 {label} · {ver}"
                source_label = label
                break
            except Exception as exc:
                last_error = exc
                logger.debug("MAA 更新源 %s 检测失败：%s", label, exc)

        if not parsed_version:
            err_msg = str(last_error or "未知错误")
            logger.warning("MAA 资源更新检查全部源失败：%s", err_msg)
            with self._lock:
                card = self._state["targets"]["maa_resource"]
                card["checked_at"] = now_iso
                card["error"] = err_msg
                if not card.get("latest_version"):
                    card["status"] = "error"
                    card["summary"] = f"检测失败：{err_msg}"
                self._write_locked(self._state)
            return events

        notify_args: dict[str, Any] | None = None
        now_tz = self._now_fn().tzinfo
        with self._lock:
            card = self._state["targets"]["maa_resource"]
            prev_ver = str(card.get("latest_version") or "")
            prev_display_ver = str(card.get("display_version") or "").strip()
            local_ver = str(card.get("local_version") or "")
            local_display_ver = str(card.get("local_display_version") or "").strip()
            card["source"] = source_label
            card["latest_version"] = parsed_version
            card["display_version"] = parsed_display_version
            card["checked_at"] = now_iso
            card["summary"] = parsed_summary
            card["url"] = parsed_url
            card["error"] = ""
            outdated = _is_maa_resource_outdated(
                local_ver, parsed_version, local_display_ver, parsed_display_version, now_tz
            )
            acked = _is_maa_resource_acked(card, parsed_version, parsed_display_version)
            has_update = bool(outdated and not acked)
            card["has_update"] = has_update
            if not card.get("major_pending"):
                card["status"] = "update_available" if has_update else "ok"

            should_notify = False
            dedup_key = ""
            if parsed_display_version:
                # 若存在可读版本标签（如 跨年欢庆·中坚#1224），仅在标签真实变化且与本地不同时推送
                if (
                    prev_ver
                    and parsed_display_version != prev_display_ver
                    and parsed_display_version != local_display_ver
                ):
                    should_notify = True
                    dedup_key = f"maa_resource:label:{parsed_display_version}"
            elif prev_ver and parsed_version != prev_ver:
                should_notify = True
                dedup_key = f"maa_resource:version:{parsed_version}"

            if should_notify and self._record_notified_key_locked(dedup_key):
                title_ver = parsed_display_version or parsed_version
                local_display = local_display_ver or local_ver or "未上报"
                notify_args = {
                    "category": "资源更新",
                    "title": f"MAA 资源更新（{title_ver}）",
                    "lines": [
                        f"来源：{source_label}",
                        f"最新版本：{parsed_display_version}（{parsed_version}）" if parsed_display_version else f"最新版本：{parsed_version}",
                        f"PC 本地：{local_display}",
                        f"摘要：{parsed_summary}",
                    ],
                }
                events.append(
                    {
                        "target": "maa_resource",
                        "kind": "resource_update",
                        "version": parsed_display_version or parsed_version,
                    }
                )
            self._write_locked(self._state)

        if notify_args:
            self.notifier.notify(**notify_args)
        return events

    def get_summary(self) -> dict[str, Any]:
        """返回仪表盘与 Agent 长轮询共用的更新雷达摘要。"""

        with self._lock:
            pending_clean: dict[str, Any] = {}
            for key, info in (self._state.get("pending_major_updates") or {}).items():
                if not isinstance(info, dict):
                    continue
                pending_clean[key] = {
                    k: v
                    for k, v in info.items()
                    if k not in {"baseline_success_count", "baseline_date"}
                }
            return {
                "last_checked_at": self._state.get("last_checked_at"),
                "checking": self._checking,
                "targets": copy.deepcopy(self._state.get("targets") or {}),
                "pending_major_updates": pending_clean,
                "activity_name": str(self._state.get("activity_name") or ""),
                "activity_candidates": copy.deepcopy(self._state.get("activity_candidates") or []),
            }

    def get_full_snapshot(self, *, log_tail_lines: int = 100) -> dict[str, Any]:
        """返回 `/api/updates` 完整快照，包含 notify_log_tail。"""

        summary = self.get_summary()
        with self._lock:
            summary["activity_updated_at"] = self._state.get("activity_updated_at")
            summary["activity_error"] = str(self._state.get("activity_error") or "")
        summary["notify_log_tail"] = self.notifier.read_tail(log_tail_lines)
        return summary
