"""统一构造自动化与桌面批量运行的通知报告段落。"""

from __future__ import annotations

import re
from datetime import datetime

from autogame.config import Config
from autogame.registry import get_task_definition
from autogame.report_time import format_report_datetime


STATE_NAMES: dict[str, str] = {
    "completed": "完成",
    "failed": "失败",
    "timed_out": "超时",
    "cooldown": "次数已满",
    "disabled": "已关闭",
}

_ERROR_LINE_PATTERN = re.compile(r"^(?:(?:\[\d{2}:\d{2}\]|\d{2}:\d{2})\s+)?\[ERR\]")


def format_duration(seconds: float | int) -> str:
    """把秒数转换为便于阅读的分钟和秒。"""

    rounded_seconds = max(0, int(round(seconds)))
    minutes, remaining_seconds = divmod(rounded_seconds, 60)
    return f"{minutes} 分 {remaining_seconds} 秒"


def count_error_lines(lines: object) -> int:
    """统计业务报告中的可预期子任务错误。"""

    if not isinstance(lines, (list, tuple)):
        return 0
    return sum(_ERROR_LINE_PATTERN.match(str(line)) is not None for line in lines)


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
        state = STATE_NAMES.get(str(result["state"]), str(result["state"]))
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
            state = STATE_NAMES.get(str(result["state"]), str(result["state"]))
            duration = format_duration(float(result["elapsed_seconds"]))
            error_count = count_error_lines(result.get("lines", ()))
            error_suffix = f"，有 {error_count} 个 [ERR]" if error_count else ""
            error = result.get("error")
            definition = get_task_definition(name)
            if (
                definition is not None
                and definition.include_error_in_summary
                and error
                and str(result["state"]) in {"failed", "timed_out"}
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

    return ["\n".join(summary_section), *detail_sections]
