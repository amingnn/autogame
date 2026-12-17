"""MaaEnd 任务适配器和详细业务日志解析器。"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Literal

from autogame.logger import get_task_logger
from autogame.report_time import to_beijing_time
from autogame.tasks.core.base import StartResult, TaskContext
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
    "请更新游戏",
    "请通过启动器更新",
    "前往更新客户端",
    "前往下载新版本",
    "需要更新客户端",
    "发现新版本客户端",
    "版本过旧",
    "检测到游戏大版本更新",
    "版本不匹配",
    "client outdated",
    "client version too old",
    "update required",
)

_STUCK_MAIN_SCREEN_KEYWORDS: tuple[str, ...] = (
    "长时间未进入主界面",
    "未能进入主界面",
    "未能进入游戏主界面",
    "启动游戏超时",
    "等待进入主界面超时",
    "登录超时",
)


def detect_maaend_log_update_clues(lines: Iterable[str]) -> list[str]:
    """从 MaaEnd 日志或报告行中提取客户端更新或未进主界面特征（排除 expected 误报）。"""

    clues: list[str] = []

    def add_clue(text: str) -> None:
        if text not in clues:
            clues.append(text)

    for raw_line in lines:
        line = str(raw_line or "").strip()
        if not line or "param_.expected=" in line or "Node.Recognition.Failed" in line:
            continue
        lowered = line.lower()
        if any(keyword in lowered for keyword in _CLIENT_UPDATE_KEYWORDS):
            add_clue("日志检测到游戏客户端过旧或更新弹窗提示")
        if any(keyword in lowered for keyword in _STUCK_MAIN_SCREEN_KEYWORDS):
            add_clue("日志显示启动游戏后长时间未进入主界面")
        if "无有效业务日志" in line:
            add_clue("日志长时间无有效业务进展（任务停滞）")
        if "业务子任务全部失败" in line:
            add_clue("前段业务子任务全部失败，游戏可能未进入可操作主界面")
    return clues


class MaaEndAdapter(ProcessScriptAdapter):
    """启动 MaaEnd，以前段业务任务 ID 全部终态作为完成信号。"""

    description = "监听 MaaEnd 业务日志，按配置时长判定失败"

    _control_entry_names = {  # noqa: RUF012
        "EndProcess": "结束进程",
        "ExitProcess": "结束进程",
        "CloseProcess": "结束进程",
        "MXU_KILLPROC": "结束进程",
        "__MXU_KILLPROC__": "结束进程",
    }
    _primary_task_ids_pattern = re.compile(
        r"前段任务已提交.*?(?:task_ids|taskIds)\s*:\s*\[([0-9,\s]+)\]"
    )
    _task_event_pattern = re.compile(
        r"Tasker\.Task\.(Starting|Succeeded|Failed).*?details=(\{.*\})"
    )
    _timestamp_pattern = re.compile(
        r"(?:^|\[)(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)"
    )
    _maintenance_date_pattern = re.compile(
        r"(?<!\d)(?P<year>20\d{2})\s*[./-]\s*(?P<month>\d{1,2})\s*[./-]\s*(?P<day>\d{1,2})(?!\d)"
    )
    _maintenance_time_pattern = re.compile(
        r"(?<!\d)(?P<hour>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)(?!\d)"
    )
    _maintenance_node = "__ScenePrivateLoginMaintenance"
    _update_dialog_nodes = frozenset(
        {
            "__ScenePrivateLoginUpdate",
            "__SceneLoginUpdate",
            "ClientUpdateDialog",
            "VersionUpdateDialog",
        }
    )
    _recognition_success = re.compile(
        r"\[(?:msg|message)=Node\.Recognition\.Succeeded\]\s+\[(?:details|details_json)=(\{.*\})\]"
    )

    def __init__(self, failure_timeout_minutes: int = 15) -> None:
        super().__init__(
            ProcessScriptSpec(
                process_name="MaaEnd.exe",
                # MaaEnd 的业务提交信息在日期命名的应用日志中，Tasker 终态
                # 事件在 maafw.log 中；不同版本的 MaaEnd 会把后者写在根目录
                # 或 cpp-algo/debug 子目录中，这两个来源正好对应“任务列表”和“任务终态”。
                log_patterns=(
                    "maafw.log",
                    "maafw.bak.*.log",
                    "cpp-algo/debug/maafw.log",
                    "cpp-algo/debug/maafw.bak.*.log",
                    "????-??-??-*.log",
                ),
                completion_mode="log_marker",
                # MaaEnd 启动时会依据自身配置自动运行本轮任务；已有实例
                # 必须先安全重启，不能只接管后等待，否则不会产生本轮日志。
                restart_existing=True,
                allow_existing=False,
                # 手动停止不再单独解析；如果停止后日志持续配置时长没有刷新，
                # 由通用监控逻辑结束本轮任务。
                inactivity_completion_seconds=failure_timeout_minutes * 60,
            )
        )
        self._entry_names = dict(self._control_entry_names)
        self._primary_task_ids: set[int] = set()
        self._terminal_task_ids: set[int] = set()
        self._failed_task_ids: set[int] = set()
        self._completion_logged = False
        self._completion_started_seen = False
        self._completion_succeeded_seen = False
        self._update_clues: list[str] = []

    async def start(self, context: TaskContext) -> StartResult:
        """先读取 MaaEnd 自己的任务名称映射，再启动并监听脚本。"""

        loaded_count = self._load_entry_names(context.script_path)
        get_task_logger(context.task_name).debug(
            "MaaEnd 任务名称映射：从脚本目录加载 {} 条 entry 映射",
            loaded_count,
        )
        return await super().start(context)

    def _load_entry_names(self, script_path: Path | None) -> int:
        """从 MaaEnd 的任务定义和中文本地化文件读取 entry 显示名。"""

        if script_path is None:
            return 0

        root = script_path.parent
        locale_path = root / "locales" / "interface" / "zh_cn.json"
        task_directory = root / "tasks"
        try:
            locale_data = self._load_json_file(locale_path)
        except (OSError, json.JSONDecodeError):
            return 0

        loaded: dict[str, str] = {}
        try:
            task_files = sorted(task_directory.glob("*.json"))
        except OSError:
            return 0

        for task_file in task_files:
            try:
                task_data = self._load_json_file(task_file)
            except (OSError, json.JSONDecodeError):
                continue

            task_items = task_data.get("task", [])
            if isinstance(task_items, dict):
                task_items = [task_items]
            if not isinstance(task_items, list):
                continue

            for task in task_items:
                if not isinstance(task, dict):
                    continue
                entry = task.get("entry")
                label_ref = task.get("label")
                if not isinstance(entry, str) or not isinstance(label_ref, str):
                    continue
                label_key = label_ref.removeprefix("$")
                label = locale_data.get(label_key)
                if isinstance(label, str) and label.strip():
                    loaded[entry] = label.strip()

        self._entry_names.update(loaded)
        return len(loaded)

    @staticmethod
    def _load_json_file(path: Path) -> object:
        """读取 MaaEnd 的 JSONC 配置，兼容任务文件中的行注释。"""

        text = path.read_text(encoding="utf-8-sig")
        return json.loads(MaaEndAdapter._strip_json_comments(text))

    @staticmethod
    def _strip_json_comments(text: str) -> str:
        """移除字符串外的 ``//`` 注释，不破坏 URL 和普通文本。"""

        result: list[str] = []
        in_string = False
        escaped = False
        index = 0
        while index < len(text):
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

            if char == "/" and index + 1 < len(text) and text[index + 1] == "/":
                while index < len(text) and text[index] not in "\r\n":
                    index += 1
                continue

            result.append(char)
            index += 1
        return "".join(result)

    def observe_logs(self, records: list[tuple[Path, str]]) -> LogObservation:
        """把 MaaEnd 事件日志转换为可读的任务进度。

        MaaEnd 会把前段业务任务和两个收尾特殊任务一起提交。这里仅记录
        前段任务 ID 的终态；前段任务失败仍按单个业务错误记录，不会让整轮
        MaaEnd 失败。手动停止日志不再单独判定任务失败，停止后由日志静默
        规则统一处理。
        """

        activity = False
        completion_started = False
        completion_seen = False
        failure_message = None
        maintenance_detected = False
        update_dialog_detected = False
        last_event_at: datetime | None = None
        messages: list[TaskLogLine] = []

        ordered_records = self._sort_records(records)

        # 先扫描提交信息，再解析 Tasker 事件。
        submitted_ids_in_batch: set[int] = set()
        for _, line in ordered_records:
            submitted_ids = self._extract_primary_task_ids(line)
            if submitted_ids:
                submitted_ids_in_batch.update(submitted_ids)

        if submitted_ids_in_batch:
            self._primary_task_ids.update(submitted_ids_in_batch)
            activity = True
            messages.append(
                TaskLogLine(
                    "primary-submitted:" + ",".join(
                        str(task_id) for task_id in sorted(submitted_ids_in_batch)
                    ),
                    f"前段业务任务已提交：{len(submitted_ids_in_batch)} 个",
                    reportable=False,
                )
            )

        for _, line in ordered_records:
            maintenance = self._maintenance_failure_message(line)
            if maintenance is not None:
                activity = True
                maintenance_detected = True
                failure_message = maintenance
                messages.append(
                    TaskLogLine(
                        f"server-maintenance:{line}",
                        failure_message,
                        reportable=False,
                    )
                )
                break

            update_failure = self._update_failure_message(line)
            if update_failure is not None:
                activity = True
                update_dialog_detected = True
                failure_message = update_failure
                if "日志检测到游戏客户端过旧或更新弹窗提示" not in self._update_clues:
                    self._update_clues.append("日志检测到游戏客户端过旧或更新弹窗提示")
                messages.append(
                    TaskLogLine(
                        f"client-update:{line}",
                        f"[WARN] {failure_message}",
                        event_at=self._parse_event_time(line),
                    )
                )
                break

            if (
                "param_.expected=" not in line
                and "Node.Recognition." not in line
                and any(keyword in line.lower() for keyword in _STUCK_MAIN_SCREEN_KEYWORDS)
            ):
                activity = True
                cleaned = self._clean_line(line)
                if "日志显示启动游戏后长时间未进入主界面" not in self._update_clues:
                    self._update_clues.append("日志显示启动游戏后长时间未进入主界面")
                messages.append(
                    TaskLogLine(
                        f"stuck-main:{line}",
                        f"[WARN] {cleaned}",
                        event_at=self._parse_event_time(line),
                    )
                )
                continue

            if "检测到电脑处于锁屏状态" in line:
                activity = True
                failure_message = (
                    "MaaEnd 启动失败：检测到电脑处于锁屏状态，请先解锁后再运行任务"
                )
                messages.append(
                    TaskLogLine(
                        f"locked-session:{line}",
                        failure_message,
                        reportable=False,
                    )
                )
                continue

            if "GetWindowRect failed" in line and "1400" in line:
                activity = True
                if (
                    completion_started
                    or completion_seen
                    or self._completion_started_seen
                    or self._completion_succeeded_seen
                ):
                    continue
                failure_message = (
                    "MaaEnd 截图失败：目标窗口句柄已失效（Win32 1400）；"
                    "请确认游戏窗口仍在运行并已进入可操作界面"
                )
                messages.append(
                    TaskLogLine(
                        f"invalid-window:{line}",
                        failure_message,
                        reportable=False,
                    )
                )
                continue

            event = self._task_event_pattern.search(line)
            if event:
                action, payload = event.groups()
                event_at = self._parse_event_time(line)
                if event_at is not None:
                    last_event_at = event_at
                try:
                    details = json.loads(payload)
                except json.JSONDecodeError:
                    details = {}
                entry = str(details.get("entry", "未知任务"))
                label = self._entry_names.get(entry, entry)
                event_key = f"{action}:{entry}:{details.get('uuid', line)}"
                task_id = self._parse_task_id(details.get("task_id"))
                is_primary = task_id in self._primary_task_ids
                is_control = entry in self._control_entry_names or label == "结束进程"
                activity = True
                if action == "Starting":
                    if is_control:
                        completion_started = True
                        self._completion_started_seen = True
                        messages.append(
                            TaskLogLine(
                                event_key,
                                f"任务开始: {label}（等待脚本退出）",
                                reportable=False,
                            )
                        )
                    else:
                        # MaaEnd 版本间提交清单格式并不稳定；Tasker 事件本身
                        # 仍能提供有用的执行明细，即使 task_id 未匹配清单。
                        messages.append(
                            TaskLogLine(
                                event_key,
                                f"任务开始: {label}",
                                reportable=False,
                            )
                        )
                elif action == "Succeeded":
                    if is_control:
                        completion_seen = True
                        self._completion_succeeded_seen = True
                        messages.append(
                            TaskLogLine(
                                event_key,
                                f"任务完成: {label}",
                                reportable=False,
                            )
                        )
                    else:
                        if is_primary:
                            self._terminal_task_ids.add(task_id)
                        messages.append(
                            TaskLogLine(
                                event_key,
                                f"任务完成: {label}",
                                event_at=event_at,
                            )
                        )
                else:
                    if is_primary:
                        # MaaEnd 的单个 Tasker 任务失败不代表整轮 MaaEnd 失败。
                        # 失败本身也是该 task_id 的终态，继续等待其余业务任务。
                        self._terminal_task_ids.add(task_id)
                        self._failed_task_ids.add(task_id)
                    if not is_control:
                        messages.append(
                            TaskLogLine(
                                event_key,
                                f"[ERR] 任务出错: {label}",
                                event_at=event_at,
                            )
                        )
                continue

            if self._is_detail_line(line):
                activity = True
                messages.append(
                    TaskLogLine(line, self._clean_line(line), reportable=False)
                )

        business_completed = (
            bool(self._primary_task_ids)
            and self._primary_task_ids <= self._terminal_task_ids
        )
        completed = business_completed or completion_seen
        if (
            business_completed
            and not self._completion_logged
            and not maintenance_detected
            and not update_dialog_detected
        ):
            failed_count = len(self._failed_task_ids & self._primary_task_ids)
            suffix = f"，包含 {failed_count} 个子任务错误" if failed_count else ""
            if failed_count == len(self._primary_task_ids):
                failure_message = (
                    f"MaaEnd 本轮失败：{failed_count} 个业务子任务全部失败；"
                    "请检查游戏是否已进入可操作界面"
                )
            messages.append(
                TaskLogLine(
                    "primary-complete",
                    f"业务阶段完成：{len(self._primary_task_ids)} 个前段任务已进入终态{suffix}",
                    event_at=last_event_at,
                )
            )
            self._completion_logged = True

        return LogObservation(
            activity_seen=activity,
            completion_started=completion_started,
            completion_seen=completed,
            failure_message=failure_message,
            stop_process=maintenance_detected or update_dialog_detected,
            messages=tuple(messages),
        )

    @classmethod
    def _maintenance_failure_message(cls, line: str) -> str | None:
        """只采信维护弹窗节点识别成功的事件，从实际 OCR 结果提取结束时间。"""

        if cls._maintenance_node not in line:
            return None
        match = cls._recognition_success.search(line)
        if not match:
            return None
        try:
            event = json.loads(match[1])
        except json.JSONDecodeError:
            return None
        if not isinstance(event, dict) or event.get("name") != cls._maintenance_node:
            return None

        # 此节点同时验证维护文字和确认按钮。expected 中的文字在识别失败时也会打印。
        recognition = event.get("reco_details") or {}
        children = recognition.get("detail") if isinstance(recognition, dict) else None
        ocr_words: list[str] = []
        for child in children if isinstance(children, list) else ():
            if not isinstance(child, dict) or child.get("name") != cls._maintenance_node + "Text":
                continue
            detail = child.get("detail")
            words = detail.get("all") if isinstance(detail, dict) else None
            if isinstance(words, list):
                ocr_words.extend(
                    word["text"] for word in words
                    if isinstance(word, dict) and isinstance(word.get("text"), str)
                )
        ocr_text = " ".join(ocr_words)
        date_match = cls._maintenance_date_pattern.search(ocr_text)
        if not date_match:
            return "MaaEnd 检测到服务器正在维护中"

        time_match = cls._maintenance_time_pattern.search(
            ocr_text[date_match.end() :]
        )
        if not time_match:
            return "MaaEnd 检测到服务器正在维护中"

        try:
            end_at = datetime(
                int(date_match.group("year")),
                int(date_match.group("month")),
                int(date_match.group("day")),
                int(time_match.group("hour")),
                int(time_match.group("minute")),
            )
        except ValueError:
            return "MaaEnd 检测到服务器正在维护中"

        return (
            "MaaEnd 检测到服务器正在维护中，预计于 "
            f"{end_at:%Y-%m-%d %H:%M} (UTC+8) 结束"
        )

    @classmethod
    def _extract_ocr_words_from_event(cls, event: object) -> list[str]:
        """递归从 Node.Recognition.Succeeded 的实际识别结果 all 中提取文字，绝不读取 expected。"""

        words: list[str] = []

        def visit(node: object) -> None:
            if isinstance(node, dict):
                all_items = node.get("all")
                if isinstance(all_items, list):
                    for entry in all_items:
                        if isinstance(entry, dict) and isinstance(entry.get("text"), str):
                            words.append(entry["text"])
                for key in ("reco_details", "detail"):
                    if key in node:
                        visit(node[key])
            elif isinstance(node, list):
                for item in node:
                    visit(item)

        visit(event)
        return words

    @classmethod
    def _update_failure_message(cls, line: str) -> str | None:
        """检测已确认的客户端过旧/更新弹窗（仅采信成功识别的 OCR 文本或明确业务日志）。"""

        if "param_.expected=" in line or "Node.Recognition.Failed" in line:
            return None

        match = cls._recognition_success.search(line)
        if match:
            try:
                event = json.loads(match[1])
            except json.JSONDecodeError:
                return None
            if not isinstance(event, dict):
                return None
            node_name = str(event.get("name") or "")
            if node_name == cls._maintenance_node or node_name == cls._maintenance_node + "Text":
                return None
            ocr_text = " ".join(cls._extract_ocr_words_from_event(event)).strip()
            if node_name in cls._update_dialog_nodes:
                if ocr_text:
                    return f"MaaEnd 检测到游戏客户端更新弹窗：{ocr_text}"
                return "MaaEnd 检测到游戏客户端更新弹窗，请先通过启动器更新游戏"
            if ocr_text and any(keyword in ocr_text.lower() for keyword in _CLIENT_UPDATE_KEYWORDS):
                return f"MaaEnd 检测到游戏客户端更新提示：{ocr_text}"
            return None

        if "Node.Recognition." in line:
            return None

        lowered = line.lower()
        if any(keyword in lowered for keyword in _CLIENT_UPDATE_KEYWORDS):
            cleaned = cls._clean_line(line)
            return f"MaaEnd 检测到游戏客户端更新提示：{cleaned}"
        return None

    @classmethod
    def _parse_event_time(cls, line: str) -> datetime | None:
        """解析 MaaEnd 日志前缀中的事件时间。"""

        match = cls._timestamp_pattern.search(line)
        if not match:
            return None
        timestamp = match.group(1)
        try:
            try:
                parsed = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S.%f")
            except ValueError:
                parsed = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
        return to_beijing_time(parsed)

    def _inactivity_outcome(
        self,
        inactivity_seconds: float,
    ) -> tuple[Literal["completed", "failed"], str]:
        """MaaEnd 静默时不能代替前段任务完成。"""

        minutes = inactivity_seconds / 60
        base = f"失败依据：连续 {minutes:g} 分钟无有效业务日志，前段业务任务未全部进入终态"
        if self._update_clues:
            base += f"（{self._update_clues[0]}）"
        return ("failed", base)

    @classmethod
    def _extract_primary_task_ids(cls, line: str) -> set[int]:
        match = cls._primary_task_ids_pattern.search(line)
        if not match:
            return set()
        return {
            int(value)
            for value in re.findall(r"\d+", match.group(1))
        }

    @staticmethod
    def _parse_task_id(value: object) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _sort_records(
        cls,
        records: list[tuple[Path, str]],
    ) -> list[tuple[Path, str]]:
        """按外部日志中的时间排序，修正轮转文件的读取顺序。"""

        def sort_key(item: tuple[int, tuple[Path, str]]) -> tuple[bool, object, int]:
            index, (_, line) = item
            match = cls._timestamp_pattern.search(line)
            if not match:
                return (True, "", index)
            return (False, match.group(1), index)

        return [record for _, record in sorted(enumerate(records), key=sort_key)]

    @staticmethod
    def _is_detail_line(line: str) -> bool:
        """判断是否为用户关心的业务过程日志。"""

        cleaned = MaaEndAdapter._clean_line(line)
        if re.fullmatch(r"\|\s+(?:enter|leave)(?:,\s*\d+ms)?", cleaned):
            return False

        return any(
            keyword in cleaned
            for keyword in (
                "检查物资",
                "不匹配",
                "价格变动较大",
                "任务完成:",
            )
        ) or bool(re.search(r"\d+\s*>=\s*\d+", cleaned))

    @staticmethod
    def _clean_line(line: str) -> str:
        """去除底层日志前缀，保留业务文本。"""

        parts = line.rsplit("] ", 1)
        return parts[-1].strip()
