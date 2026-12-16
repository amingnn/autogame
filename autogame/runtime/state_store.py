"""以加锁和原子替换方式保存任务成功时间与每日成功次数。"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from filelock import FileLock


class StateStore:
    """管理任务最近成功时间和每日额度周期计数。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = FileLock(str(path) + ".lock")

    def load_snapshot(self) -> tuple[dict[str, str], dict[str, dict[str, object]]]:
        """单次加锁读取全部任务最近成功时间与每日额度周期计数。"""

        with self._lock:
            records = self._read_records()
        last_success = {
            name: str(record["last_success_at"])
            for name, record in records.items()
            if isinstance(record.get("last_success_at"), str)
        }
        daily_counts = {
            name: {
                "cycle_key": record["daily_cycle_key"],
                "count": record["daily_success_count"],
            }
            for name, record in records.items()
            if isinstance(record.get("daily_cycle_key"), str)
            and isinstance(record.get("daily_success_count"), int)
            and not isinstance(record.get("daily_success_count"), bool)
        }
        return last_success, daily_counts

    def load(self) -> dict[str, str]:
        """读取有效的任务最近成功时间，兼容旧版平面 JSON。"""

        last_success, _ = self.load_snapshot()
        return last_success

    def load_daily_counts(self) -> dict[str, dict[str, object]]:
        """读取有效的额度周期计数。"""

        _, daily_counts = self.load_snapshot()
        return daily_counts

    def record_success(
        self,
        task_name: str,
        completed_at: datetime,
        daily_cycle_key: str | None = None,
        daily_success_count: int | None = None,
    ) -> None:
        """合并并原子保存一次成功结果及可选的每日计数。"""

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            records = self._read_records()
            record = records.setdefault(task_name, {})
            record["last_success_at"] = completed_at.isoformat()
            if daily_cycle_key is not None and daily_success_count is not None:
                record["daily_cycle_key"] = daily_cycle_key
                record["daily_success_count"] = daily_success_count
            self._write_atomic({"version": 2, "tasks": records})

    def record_daily_count(
        self,
        task_name: str,
        daily_cycle_key: str,
        daily_success_count: int,
    ) -> None:
        """保存迁移或周期切换后的额度计数，同时保留最近成功时间。"""

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            records = self._read_records()
            record = records.setdefault(task_name, {})
            record["daily_cycle_key"] = daily_cycle_key
            record["daily_success_count"] = max(0, daily_success_count)
            self._write_atomic({"version": 2, "tasks": records})

    def _read_records(self) -> dict[str, dict[str, Any]]:
        """读取新旧两种状态结构并转成统一记录格式。"""

        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}

        stored_tasks = data.get("tasks")
        if data.get("version") == 2 and isinstance(stored_tasks, dict):
            records: dict[str, dict[str, Any]] = {}
            for name, value in stored_tasks.items():
                if not isinstance(value, dict):
                    continue
                record: dict[str, Any] = {}
                last_success = value.get("last_success_at")
                if isinstance(last_success, str):
                    record["last_success_at"] = last_success
                cycle_key = value.get("daily_cycle_key")
                count = value.get("daily_success_count")
                if (
                    isinstance(cycle_key, str)
                    and isinstance(count, int)
                    and not isinstance(count, bool)
                    and count >= 0
                ):
                    record["daily_cycle_key"] = cycle_key
                    record["daily_success_count"] = count
                records[str(name)] = record
            return records

        # Legacy structure: {task_name: "ISO timestamp"}.
        return {
            str(name): {"last_success_at": value}
            for name, value in data.items()
            if isinstance(value, str)
        }

    def _write_atomic(self, state: dict[str, object]) -> None:
        """写入同目录临时文件后替换正式状态文件。"""

        temp_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f"{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temp_name = stream.name
                json.dump(state, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, self.path)
        finally:
            if temp_name:
                temp_path = Path(temp_name)
                if temp_path.exists():
                    temp_path.unlink()
