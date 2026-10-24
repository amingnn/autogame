"""MAA 任务适配器。"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from autogame.tasks.core.process_script import (
    LogObservation,
    ProcessScriptAdapter,
    ProcessScriptSpec,
    TaskLogLine,
)


class MaaAdapter(ProcessScriptAdapter):
    """启动 MAA，并以 gui.log 的整轮完成文本作为完成标志。"""

    description = "监听 MAA 的 gui.log，读取到任务已全部完成后结束"

    _prefix_pattern = re.compile(
        r"^\[[^\]]+\]\[[^\]]+\]\[[^\]]+\]\s*<[^>]+>\s*(?P<message>.*)$"
    )
    _timestamp_pattern = re.compile(
        r"^\[(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\]"
    )
    _inventory_pattern = re.compile(
        r"#(?P<index>\d+)：(?P<material>.+?) (?P<status>已充足|不足) (?P<count>[\d,]+/[\d,]+)"
    )
    _stage_pattern = re.compile(r"selected (?P<stage>[A-Z0-9-]+)")

    def __init__(self) -> None:
        super().__init__(
            ProcessScriptSpec(
                process_name="MAA.exe",
                log_patterns=("gui.log",),
                completion_mode="log_marker",
                # MAA OTA updates may hand off to MAA.Updater.exe, replace
                # runtime files, then start the new GUI after the old PID exits.
                # Keep tracking the configured exe path during that handoff.
                startup_timeout_seconds=60.0,
            )
        )
        self._previous_message: str | None = None
        self._successful_task_count = 0
        self._failed_task_count = 0
        self._task_started_at: dict[str, datetime] = {}
        self._inventory_details: dict[str, str] = {}
        self._activity_stage: str | None = None

    def observe_logs(self, records: list[tuple[Path, str]]) -> LogObservation:
        """清洗并筛选任务结果和专精等级信息。"""

        messages: list[TaskLogLine] = []
        completed = False
        for path, line in records:
            message = self._clean_message(line)
            key = f"{path.name}:{line}"
            timestamp_match = self._timestamp_pattern.match(line.strip())
            timestamp = None
            if timestamp_match:
                try:
                    timestamp = datetime.strptime(
                        timestamp_match.group("timestamp"), "%Y-%m-%d %H:%M:%S.%f"
                    )
                except ValueError:
                    pass

            started = re.search(r"开始任务: (?P<task>.+)$", message)
            if started:
                task_name = started.group("task").strip()
                if timestamp:
                    self._task_started_at[task_name] = timestamp
                if task_name.startswith("活动关"):
                    self._activity_stage = None

            inventory = self._inventory_pattern.search(message)
            if inventory:
                self._inventory_details[inventory.group("index")] = (
                    f"{inventory.group('material')} {inventory.group('status')} "
                    f"{inventory.group('count')}"
                )

            stage = self._stage_pattern.search(message)
            if stage and self._task_started_at:
                current_task = next(reversed(self._task_started_at), "")
                if current_task.startswith("活动关"):
                    self._activity_stage = stage.group("stage")

            if "任务已全部完成" in message or "All tasks completed" in message:
                completed = True
                messages.append(TaskLogLine(key, "任务已全部完成"))
            elif "任务出错" in message:
                self._failed_task_count += 1
                detail = self._extract_detail(message, "任务出错")
                messages.append(TaskLogLine(key, f"[ERR] 任务出错: {detail}"))
            elif "任务跳过" in message:
                messages.append(TaskLogLine(key, f"[SKIP] {message}"))
            elif "完成任务" in message:
                self._successful_task_count += 1
                task_match = re.search(r"完成任务: (?P<task>.+)$", message)
                task_name = task_match.group("task").strip() if task_match else ""
                details: list[str] = []
                if task_name.startswith("剿灭") or task_name.startswith("活动关"):
                    started_at = self._task_started_at.pop(task_name, None)
                    if timestamp and started_at:
                        details.append(f"用时 {self._format_duration(timestamp - started_at)}")
                    if task_name.startswith("活动关") and self._activity_stage:
                        details.insert(0, self._activity_stage)
                    if task_name.startswith("活动关"):
                        self._activity_stage = None
                inventory_match = re.search(r"库存保持 #(?P<index>\d+)", task_name)
                if inventory_match:
                    detail = self._inventory_details.pop(
                        inventory_match.group("index"), None
                    )
                    if detail:
                        details.insert(0, detail)
                enriched = f"{message}（{'，'.join(details)}）" if details else message
                messages.append(TaskLogLine(key, enriched))
            elif "专精等级" in message:
                mastery = message
                if self._previous_message and "专精等级" not in self._previous_message:
                    mastery = f"{self._previous_message}，{message}"
                messages.append(TaskLogLine(key, mastery))
            self._previous_message = message

        failure_message = None
        if completed and self._failed_task_count and not self._successful_task_count:
            failure_message = "整轮任务失败：所有实际执行任务均报错"

        return LogObservation(
            activity_seen=bool(messages),
            completion_seen=completed,
            failure_message=failure_message,
            messages=tuple(messages),
        )

    @classmethod
    def _clean_message(cls, line: str) -> str:
        """移除 MAA 自带的时间、级别、组件和线程前缀。"""

        stripped = line.strip()
        match = cls._prefix_pattern.match(stripped)
        if match:
            return match.group("message").strip()
        return stripped

    @staticmethod
    def _extract_detail(message: str, marker: str) -> str:
        """提取任务标记后的说明并统一冒号格式。"""

        detail = message.split(marker, 1)[1].lstrip("：: ")
        return detail or "未提供错误说明"

    @staticmethod
    def _format_duration(duration) -> str:
        """用短格式展示 MAA 任务实际开始到完成的耗时。"""

        seconds = max(0, int(duration.total_seconds()))
        minutes, seconds = divmod(seconds, 60)
        if minutes:
            return f"{minutes}分{seconds}秒" if seconds else f"{minutes}分"
        return f"{seconds}秒"
