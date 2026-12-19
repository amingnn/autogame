"""统一构造自动化与桌面批量运行的通知报告段落，并提供失败归因分析。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from autogame.config import Config
from autogame.registry import get_task_definition
from autogame.report_time import format_report_datetime
from autogame.tasks.maa import detect_maa_log_update_clues
from autogame.tasks.maaend import detect_maaend_log_update_clues


STATE_NAMES: dict[str, str] = {
    "completed": "完成",
    "failed": "失败",
    "timed_out": "超时",
    "cooldown": "次数已满",
    "disabled": "已关闭",
    "skipped": "已跳过",
}

TASK_TO_RADAR_TARGET: dict[str, tuple[str, str]] = {
    "maa": ("arknights", "明日方舟"),
    "maaend": ("endfield", "明日方舟：终末地"),
}

_CONFIDENCE_LABELS: dict[str, str] = {
    "high": "高",
    "medium": "中",
    "low": "低",
}

_ERROR_LINE_PATTERN = re.compile(r"^(?:(?:\[\d{2}:\d{2}\]|\d{2}:\d{2})\s+)?\[ERR\]")


def format_duration(seconds: float | int, *, precise_seconds: bool = False) -> str:
    """把秒数转换为便于阅读的时、分、秒。"""

    clamped = max(0.0, float(seconds))
    rounded_seconds = max(0, int(round(clamped)))
    if rounded_seconds < 60:
        if precise_seconds:
            return f"{clamped:.1f} 秒"
        return f"{rounded_seconds} 秒"
    hours, rem = divmod(rounded_seconds, 3600)
    minutes, remaining_seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours} 小时 {minutes} 分 {remaining_seconds} 秒"
    return f"{minutes} 分 {remaining_seconds} 秒"


def count_error_lines(lines: object) -> int:
    """统计业务报告中的可预期子任务错误。"""

    if not isinstance(lines, (list, tuple)):
        return 0
    return sum(_ERROR_LINE_PATTERN.match(str(line)) is not None for line in lines)


def _format_version_change(old_ver: str, new_ver: str) -> str:
    if old_ver and new_ver and old_ver != new_ver:
        return f"{old_ver} → {new_ver}"
    if new_ver:
        return new_ver
    return ""


def get_pending_major_update(
    task_name: str,
    update_radar: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """从更新雷达摘要中查找任务对应的未处理游戏大版本强更。"""

    if not isinstance(update_radar, Mapping):
        return None
    mapping = TASK_TO_RADAR_TARGET.get(task_name)
    if mapping is None:
        return None
    target_key, default_display = mapping

    pending_node = update_radar.get("pending_major_updates")
    if isinstance(pending_node, Mapping):
        item = pending_node.get(target_key)
        if isinstance(item, Mapping):
            if item.get("pending", True) is False:
                return None
            return {
                "target": target_key,
                "display_name": str(item.get("display_name") or default_display),
                "old_version": str(item.get("old_version") or item.get("previous_version") or ""),
                "new_version": str(item.get("new_version") or item.get("latest_version") or ""),
                "detected_at": str(item.get("detected_at") or ""),
                "summary": str(item.get("summary") or ""),
            }
        if item is True:
            return {
                "target": target_key,
                "display_name": default_display,
                "old_version": "",
                "new_version": "",
                "detected_at": "",
                "summary": "",
            }
    elif isinstance(pending_node, (list, tuple, set)) and target_key in pending_node:
        return {
            "target": target_key,
            "display_name": default_display,
            "old_version": "",
            "new_version": "",
            "detected_at": "",
            "summary": "",
        }

    targets_node = update_radar.get("targets")
    if isinstance(targets_node, Mapping):
        target_info = targets_node.get(target_key)
        if isinstance(target_info, Mapping) and target_info.get("major_pending"):
            return {
                "target": target_key,
                "display_name": str(target_info.get("name") or default_display),
                "old_version": str(target_info.get("local_version") or ""),
                "new_version": str(
                    target_info.get("client_version")
                    or target_info.get("latest_version")
                    or ""
                ),
                "detected_at": str(target_info.get("checked_at") or ""),
                "summary": str(target_info.get("summary") or ""),
            }
    return None


def get_maa_resource_update_info(
    update_radar: Mapping[str, Any] | None,
    maa_resource_status: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """读取 MAA 资源更新状态（优先采用显式状态，否则从更新雷达提取）。"""

    if isinstance(maa_resource_status, Mapping):
        if maa_resource_status.get("has_update") or maa_resource_status.get("outdated") or maa_resource_status.get("major_pending"):
            return {
                "local_version": str(maa_resource_status.get("local_version") or ""),
                "latest_version": str(maa_resource_status.get("latest_version") or ""),
                "summary": str(maa_resource_status.get("summary") or "MAA 资源有新版本待更新"),
            }

    if not isinstance(update_radar, Mapping):
        return None
    pending_node = update_radar.get("pending_major_updates")
    if isinstance(pending_node, Mapping):
        item = pending_node.get("maa_resource")
        if isinstance(item, Mapping) and item.get("pending", True) is not False:
            return {
                "local_version": str(item.get("old_version") or item.get("local_version") or ""),
                "latest_version": str(item.get("new_version") or item.get("latest_version") or ""),
                "summary": str(item.get("summary") or "MAA 资源存在未处理更新"),
            }
        if item is True:
            return {"local_version": "", "latest_version": "", "summary": "MAA 资源存在未处理更新"}

    targets_node = update_radar.get("targets")
    if isinstance(targets_node, Mapping):
        res_info = targets_node.get("maa_resource")
        if isinstance(res_info, Mapping) and (res_info.get("has_update") or res_info.get("major_pending")):
            return {
                "local_version": str(res_info.get("local_version") or ""),
                "latest_version": str(res_info.get("latest_version") or ""),
                "summary": str(res_info.get("summary") or "MAA 资源有新版本"),
            }
    return None


def attribute_task_failure(
    result: Mapping[str, Any],
    *,
    update_radar: Mapping[str, Any] | None = None,
    maa_resource_status: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """结合任务日志线索、更新雷达大版本强更标记与 MAA 资源状态进行失败归因。"""

    state = str(result.get("state") or "")
    existing = result.get("attribution")
    if state == "skipped":
        return dict(existing) if isinstance(existing, Mapping) else None
    if state not in {"failed", "timed_out"}:
        return None

    name = str(result.get("name") or "")
    error_text = str(result.get("error") or "").strip()
    raw_lines = [str(line) for line in (result.get("lines") or ())]
    combined_lines = [*raw_lines, *([error_text] if error_text else [])]
    combined_text = "\n".join(combined_lines)

    # 1. 服务器维护（最高确定性）
    if "服务器正在维护" in combined_text or "维护中" in error_text:
        return {
            "category": "maintenance",
            "confidence": "high",
            "summary": "游戏服务器维护中",
            "reason": error_text or "日志已识别服务器维护弹窗",
            "suggestion": "等待官方维护结束后重新运行任务",
            "clues": ["日志识别到维护弹窗"],
        }

    # 2. 锁屏或窗口句柄失效
    if "锁屏" in combined_text or "Win32 1400" in combined_text:
        return {
            "category": "environment",
            "confidence": "high",
            "summary": "桌面锁屏或游戏窗口失效",
            "reason": error_text or "检测到锁屏或目标窗口句柄已失效",
            "suggestion": "请保持系统处于解锁桌面状态并确认游戏窗口正常运行",
            "clues": ["系统环境阻断（锁屏/窗口失效）"],
        }

    # 3. 提取日志中的游戏更新 / 卡住未进主界面 / 资源异常特征
    log_clues: list[str] = []
    if name == "maa":
        log_clues = detect_maa_log_update_clues(combined_lines)
    elif name == "maaend":
        log_clues = detect_maaend_log_update_clues(combined_lines)

    has_client_update_clue = any(
        "客户端版本过旧" in clue or "客户端过旧或更新弹窗" in clue
        for clue in log_clues
    )
    has_resource_clue = any("资源" in clue or "关卡" in clue for clue in log_clues)
    has_stuck_or_all_fail = (
        state == "timed_out"
        or any(
            "未进入主界面" in clue
            or "全部失败" in clue
            or "开始唤醒" in clue
            or "无有效业务进展" in clue
            for clue in log_clues
        )
        or "全部报错" in error_text
        or "全部失败" in error_text
        or "无有效业务日志" in error_text
        or "超时" in error_text
    )

    major_update = get_pending_major_update(name, update_radar)
    game_label = TASK_TO_RADAR_TARGET.get(name, ("", name))[1]

    # 4. 游戏大版本更新归因
    if major_update is not None:
        ver_change = _format_version_change(
            str(major_update.get("old_version") or ""),
            str(major_update.get("new_version") or ""),
        )
        radar_desc = f"NAS 更新雷达检测到{major_update['display_name']}大版本强更"
        if ver_change:
            radar_desc += f"（{ver_change}）"
        elif major_update.get("summary"):
            radar_desc += f"（{major_update['summary']}）"

        clues = [radar_desc, *log_clues]
        if has_client_update_clue or has_stuck_or_all_fail:
            confidence = "high"
            summary = f"高概率由{major_update['display_name']}大版本更新导致"
        else:
            confidence = "medium"
            summary = f"疑似受{major_update['display_name']}大版本更新影响"

        return {
            "category": "major_game_update",
            "confidence": confidence,
            "summary": summary,
            "reason": "；".join(clues),
            "suggestion": "请手动更新游戏客户端并进入主界面验证，完成后在更新页点击「标记已更新」",
            "clues": clues,
        }

    if has_client_update_clue:
        return {
            "category": "major_game_update",
            "confidence": "high",
            "summary": f"检测到{game_label}客户端需要更新",
            "reason": "；".join(log_clues),
            "suggestion": "请手动更新游戏客户端后重新运行任务",
            "clues": log_clues,
        }

    # 5. MAA 资源滞后归因
    if name == "maa":
        maa_res = get_maa_resource_update_info(update_radar, maa_resource_status)
        if maa_res is not None or has_resource_clue:
            clues = []
            if maa_res is not None:
                ver_change = _format_version_change(
                    str(maa_res.get("local_version") or ""),
                    str(maa_res.get("latest_version") or ""),
                )
                desc = "MAA 资源存在可用更新"
                if ver_change:
                    desc += f"（{ver_change}）"
                clues.append(desc)
            clues.extend(log_clues)
            return {
                "category": "script_resource_update",
                "confidence": "high" if (maa_res is not None and has_resource_clue) else "medium",
                "summary": "疑似 MAA 资源或客户端版本滞后",
                "reason": "；".join(clues) if clues else "MAA 资源需要更新",
                "suggestion": "请打开 MAA 完成资源热更或升级 MAA 版本后再重试",
                "clues": clues,
            }

    # 6. 超时 / 静默归因
    if state == "timed_out" or "无有效业务日志" in error_text or "超时" in error_text:
        reason = error_text or "任务在限定时间内未能完成"
        if log_clues:
            reason = f"{reason}；{'；'.join(log_clues)}"
        return {
            "category": "timeout",
            "confidence": "low",
            "summary": "任务长时间未完成（超时）",
            "reason": reason,
            "suggestion": "建议按需截一张图确认当前卡住的画面（如登录失效、网络弹窗或热更下载中）",
            "clues": log_clues or [reason],
        }

    # 7. 兜底一般失败归因
    return {
        "category": "unknown",
        "confidence": "low",
        "summary": "任务执行异常",
        "reason": error_text or "任务返回失败状态，请查看上方日志明细",
        "suggestion": "查看任务日志或按需截图定位失败步骤",
        "clues": log_clues or ([error_text] if error_text else []),
    }


def build_failure_attribution_section(
    results: list[dict[str, object]],
    *,
    update_radar: Mapping[str, Any] | None = None,
    maa_resource_status: Mapping[str, Any] | None = None,
) -> str | None:
    """为失败/超时任务构建可读的 [原因归纳] 段落；无失败时返回 None。"""

    entries: list[str] = []
    for result in results:
        state = str(result.get("state") or "")
        if state not in {"failed", "timed_out"}:
            continue
        name = str(result.get("name") or "")
        attribution = attribute_task_failure(
            result,
            update_radar=update_radar,
            maa_resource_status=maa_resource_status,
        )
        if not attribution:
            continue
        confidence_text = _CONFIDENCE_LABELS.get(str(attribution.get("confidence")), "低")
        entries.append(f"- {name}：{attribution['summary']}（置信度：{confidence_text}）")
        if attribution.get("reason"):
            entries.append(f"  依据：{attribution['reason']}")
        if attribution.get("suggestion"):
            entries.append(f"  建议：{attribution['suggestion']}")

    if not entries:
        return None
    return "\n".join(["[原因归纳]", *entries])


def build_session_report_sections(
    config: Config,
    results: list[dict[str, object]],
    elapsed_seconds: int,
    *,
    timed_out: bool = False,
    completion_action: str | None = None,
    completion_action_enabled: bool | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    update_radar: Mapping[str, Any] | None = None,
    maa_resource_status: Mapping[str, Any] | None = None,
) -> list[str]:
    """生成需要分别包装为 Markdown 代码块的通知段落。"""

    effective_action = (
        completion_action
        if completion_action is not None
        else config.system.completion_action
    )
    if completion_action_enabled is None:
        completion_action_enabled = bool(results) and (
            config.system.stop_processes_after_completion or effective_action != "none"
        )

    results_by_name: dict[str, dict[str, object]] = {}
    detail_sections: list[str] = []
    for result in results:
        name = str(result["name"])
        raw_state = str(result["state"])
        state = STATE_NAMES.get(raw_state, raw_state)
        duration = format_duration(float(result["elapsed_seconds"]))
        lines = [str(line) for line in result.get("lines", ())]
        results_by_name[name] = result
        body = [f"{name}：{state} ({duration})", *lines]
        if result.get("error"):
            body.append(f"错误：{result['error']}")
        detail_sections.append("\n".join(body))

    task_names = list(config.ordered_task_names)
    task_names.extend(name for name in results_by_name if name not in config.tasks)

    summary_section = ["任务总结"]
    start_text = format_report_datetime(started_at)
    finish_text = format_report_datetime(finished_at)
    if start_text:
        summary_section.append(f"开始时间：{start_text}")
    if finish_text:
        summary_section.append(f"结束时间：{finish_text}")
    summary_section.append("任务列表：")
    for name in task_names:
        result = results_by_name.get(name)
        if result is not None:
            raw_state = str(result["state"])
            state = STATE_NAMES.get(raw_state, raw_state)
            if raw_state == "skipped":
                reason = str(result.get("error") or "").strip()
                suffix = f"（{reason}）" if reason else ""
                summary_section.append(f"- {name}：{state}{suffix}")
                continue
            duration = format_duration(float(result["elapsed_seconds"]))
            error_count = count_error_lines(result.get("lines", ()))
            error_suffix = f"，有 {error_count} 个 [ERR]" if error_count else ""
            error = result.get("error")
            definition = get_task_definition(name)
            if (
                definition is not None
                and definition.include_error_in_summary
                and error
                and raw_state in {"failed", "timed_out"}
            ):
                error_suffix += f"，原因：{error}"
            summary_section.append(f"- {name}：{state}（用时 {duration}{error_suffix}）")
        elif config.tasks[name].enabled:
            summary_section.append(f"- {name}：当期次数已满")
        else:
            summary_section.append(f"- {name}：已关闭")
    if not task_names:
        summary_section.append("- 无任务")

    if timed_out:
        summary_section.append("自动化会话：达到全局超时")
    summary_section.append(f"总用时：{format_duration(elapsed_seconds)}")

    if completion_action_enabled:
        completion_steps: list[str] = []
        if config.system.stop_processes_after_completion:
            completion_steps.append("停止全部进程")
        if effective_action != "none":
            completion_steps.append(
                f"{effective_action}，延迟 "
                f"{config.system.completion_action_delay_seconds} 秒"
            )
        summary_section.append("完成后动作：" + " → ".join(completion_steps))
    elif not results:
        summary_section.append("完成后动作：未执行（没有到期任务）")
    else:
        summary_section.append("完成后动作：未执行（配置为 none）")

    sections = ["\n".join(summary_section), *detail_sections]
    attribution_section = build_failure_attribution_section(
        results,
        update_radar=update_radar,
        maa_resource_status=maa_resource_status,
    )
    if attribution_section:
        sections.append(attribution_section)
    return sections
