"""MAA 任务适配器。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from autogame.report_time import to_beijing_time
from autogame.tasks.core.process_script import (
    LogObservation,
    ProcessScriptAdapter,
    ProcessScriptSpec,
    TaskLogLine,
)


_CLIENT_UPDATE_KEYWORDS: tuple[str, ...] = (
    "客户端版本过低",
    "客户端过旧",
    "游戏版本过旧",
    "请更新客户端",
    "请前往商店更新",
    "请前往应用商店",
    "前往下载更新",
    "需要更新客户端",
    "有新版本客户端",
    "客户端需要更新",
    "版本过旧",
    "检测到游戏大版本更新",
    "client outdated",
    "client version too old",
    "update client",
)

_STUCK_MAIN_SCREEN_KEYWORDS: tuple[str, ...] = (
    "长时间未进入主界面",
    "未能进入主界面",
    "未能进入游戏主界面",
    "启动游戏超时",
    "启动客户端超时",
    "等待进入主界面超时",
)

_RESOURCE_MISMATCH_KEYWORDS: tuple[str, ...] = (
    "资源版本不匹配",
    "资源文件过旧",
    "资源文件版本过低",
    "未能识别关卡",
    "未找到关卡",
)

_IGNORE_UPDATE_PHRASES: tuple[str, ...] = (
    "更新数据: 更新数据 任务跳过",
    "完成任务: 更新数据",
    "开始任务: 更新数据",
)


def detect_maa_log_update_clues(lines: Iterable[str]) -> list[str]:
    """从 MAA 日志或报告行中提取客户端更新、卡住未进主界面或资源滞后特征。"""

    clues: list[str] = []

    def add_clue(text: str) -> None:
        if text not in clues:
            clues.append(text)

    for raw_line in lines:
        line = str(raw_line or "").strip()
        if not line or any(ignored in line for ignored in _IGNORE_UPDATE_PHRASES):
            continue
        lowered = line.lower()
        if any(keyword in lowered for keyword in _CLIENT_UPDATE_KEYWORDS):
            add_clue("日志出现客户端版本过旧或强制更新弹窗提示")
        if any(keyword in lowered for keyword in _STUCK_MAIN_SCREEN_KEYWORDS):
            add_clue("日志显示启动游戏后长时间未进入主界面")
        if any(keyword in lowered for keyword in _RESOURCE_MISMATCH_KEYWORDS):
            add_clue("日志出现 MAA 资源版本不匹配或关卡无法识别提示")
        if "任务出错" in line and ("开始唤醒" in line or "startup" in lowered):
            add_clue("开始唤醒阶段报错，游戏可能停留在更新弹窗或未进主界面")
    return clues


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
        self._startup_failed = False
        self._update_clues: list[str] = []

    def observe_logs(self, records: list[tuple[Path, str]]) -> LogObservation:
        """清洗并筛选任务结果、专精等级与游戏更新异常特征。"""

        messages: list[TaskLogLine] = []
        completed = False
        client_update_failure: str | None = None
        for path, line in records:
            message = self._clean_message(line)
            key = f"{path.name}:{line}"
            timestamp_match = self._timestamp_pattern.match(line.strip())
            timestamp = None
            if timestamp_match:
                try:
                    timestamp = to_beijing_time(
                        datetime.strptime(
                            timestamp_match.group("timestamp"),
                            "%Y-%m-%d %H:%M:%S.%f",
                        )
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

            line_clues = detect_maa_log_update_clues((message,))
            for clue in line_clues:
                if clue not in self._update_clues:
                    self._update_clues.append(clue)

            lowered = message.lower()
            is_ignored_update = any(phrase in message for phrase in _IGNORE_UPDATE_PHRASES)
            is_client_update = (
                not is_ignored_update
                and any(keyword in lowered for keyword in _CLIENT_UPDATE_KEYWORDS)
            )
            is_stuck_or_resource = (
                not is_ignored_update
                and (
                    any(keyword in lowered for keyword in _STUCK_MAIN_SCREEN_KEYWORDS)
                    or any(keyword in lowered for keyword in _RESOURCE_MISMATCH_KEYWORDS)
                )
            )

            if "任务已全部完成" in message or "All tasks completed" in message:
                completed = True
                messages.append(
                    TaskLogLine(key, "任务已全部完成", event_at=timestamp)
                )
            elif "任务出错" in message:
                self._failed_task_count += 1
                detail = self._extract_detail(message, "任务出错")
                if "开始唤醒" in detail or "startup" in detail.lower():
                    self._startup_failed = True
                messages.append(
                    TaskLogLine(
                        key,
                        f"[ERR] 任务出错: {detail}",
                        event_at=timestamp,
                    )
                )
            elif "任务跳过" in message:
                messages.append(
                    TaskLogLine(key, f"[SKIP] {message}", event_at=timestamp)
                )
            elif "完成任务" in message:
                self._successful_task_count += 1
                task_match = re.search(r"完成任务: (?P<task>.+)$", message)
                task_name = task_match.group("task").strip() if task_match else ""
                details: list[str] = []
                if task_name.startswith("剿灭") or task_name.startswith("活动关"):
                    self._task_started_at.pop(task_name, None)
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
                messages.append(TaskLogLine(key, enriched, event_at=timestamp))
            elif "专精等级" in message:
                mastery = message
                if self._previous_message and "专精等级" not in self._previous_message:
                    mastery = f"{self._previous_message}，{message}"
                messages.append(TaskLogLine(key, mastery, event_at=timestamp))
            elif is_client_update:
                messages.append(
                    TaskLogLine(
                        f"client-update:{key}",
                        f"[WARN] 检测到客户端更新提示: {message}",
                        event_at=timestamp,
                    )
                )
                if not self._successful_task_count:
                    client_update_failure = f"MAA 检测到游戏客户端更新提示：{message}"
            elif is_stuck_or_resource:
                messages.append(
                    TaskLogLine(
                        f"update-hint:{key}",
                        f"[WARN] {message}",
                        event_at=timestamp,
                    )
                )
            self._previous_message = message

        failure_message = None
        stop_process = False
        if client_update_failure and not self._successful_task_count:
            failure_message = client_update_failure
            stop_process = True
        elif completed and self._failed_task_count and not self._successful_task_count:
            failure_message = "整轮任务失败：所有实际执行任务均报错"
            if self._update_clues:
                failure_message += f"（{self._update_clues[0]}）"
            elif self._startup_failed:
                failure_message += "（开始唤醒阶段报错，请检查游戏是否需要更新）"

        return LogObservation(
            activity_seen=bool(messages),
            completion_seen=completed,
            failure_message=failure_message,
            stop_process=stop_process,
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
