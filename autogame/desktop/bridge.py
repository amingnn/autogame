"""向 pywebview 页面暴露受控的任务和配置操作。"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from autogame.automation.scheduler import (
    get_schedule_config,
    set_schedule_config,
    sync_wol_schedule,
)
from autogame.automation.wol_sync import check_wol_server_status

if TYPE_CHECKING:
    from autogame.desktop.app import DesktopBackend


_RUN_START_PREFIXES = (
    "任务开始，任务类型",
    "任务开始, 任务类型",
    "任务开始：任务类型",
    "任务开始: 任务类型",
)
_RUN_END_PREFIXES = ("任务完成，耗时 ", "任务失败：", "任务失败:")


class DesktopBridge:
    """把页面调用转换为后台 TaskManager 操作。"""

    def __init__(self, backend: "DesktopBackend") -> None:
        self._backend = backend
        self._window: Any = None
        self._maximized = False
        self._log_session_started_at = datetime.now()
        # 按文件 (mtime_ns, size) 缓存已过滤的组件日志行，避免高频轮询重复全量扫描 7 天日志。
        self._task_log_cache: dict[Path, tuple[int, int, list[tuple[str, str, str]]]] = {}

    def _bind_window(self, window: Any) -> None:
        """绑定 pywebview 窗口，供自绘标题栏控制窗口状态。"""

        self._window = window

    def _schedule_paths(self) -> tuple[Path | None, Path | None, Path | None]:
        """当存在后端实例时从 AppPaths 读取计划任务路径，测试无后端时回退默认路径。"""

        if self._backend is None:
            return None, None, None
        paths = self._backend.call(lambda: self._backend.manager.config.paths)
        return paths.schedule_file, paths.schedule_override_file, paths.config_file

    def minimize_window(self) -> dict[str, object]:
        """最小化桌面窗口。"""

        return self._window_action("minimize")

    def toggle_maximize_window(self) -> dict[str, object]:
        """切换桌面窗口的最大化和还原状态。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            if self._maximized:
                self._window.restore()
            else:
                self._window.maximize()
            self._maximized = not self._maximized
            return {"ok": True, "maximized": self._maximized}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def stop_task(self, task_name: str) -> dict[str, object]:
        """停止指定任务及其进程树。"""

        try:
            cancel_task = getattr(self._backend, "cancel_task", None)
            if callable(cancel_task):
                cancel_task(task_name)
            stopped = self._backend.submit(
                self._backend.manager.stop_task(task_name, "用户点击暂停")
            )
            return {
                "ok": True,
                "stopped": stopped,
                "message": "任务已暂停" if stopped else "任务当前未运行",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def close_window(self) -> dict[str, object]:
        """关闭桌面窗口。"""

        return self._window_action("destroy")

    def get_status(self) -> dict[str, object]:
        """返回当前任务和系统状态。"""

        result = self._execute(self._backend.manager.get_status_snapshot)
        data = result.get("data")
        if result.get("ok") and isinstance(data, dict):
            data["batch_running"] = bool(
                getattr(self._backend, "batch_running", False)
            )
            data["power_pending"] = bool(
                getattr(self._backend, "power_pending", False)
            )
            data["power_pending_action"] = getattr(
                self._backend, "power_pending_action", None
            )
        return result

    def get_schedule_config(self) -> dict[str, object]:
        """读取计划任务完整配置与 WOL 同步状态。"""

        try:
            schedule_file, override_file, config_file = self._schedule_paths()
            return {
                "ok": True,
                "data": get_schedule_config(
                    schedule_file=schedule_file,
                    override_file=override_file,
                    config_path=config_file,
                ),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_schedule_config(self, payload: dict[str, object]) -> dict[str, object]:
        """保存计划任务配置并同步到可选的 NAS WOL 服务。"""

        try:
            schedule_file, override_file, config_file = self._schedule_paths()
            saved = set_schedule_config(
                dict(payload or {}),
                schedule_file=schedule_file,
                override_file=override_file,
                config_path=config_file,
            )
            wol_result = saved.get("wol_sync_result")
            message = "计划任务已保存"
            if isinstance(wol_result, dict):
                if wol_result.get("synced") and wol_result.get("message"):
                    message = f"计划任务已保存；{wol_result['message']}"
                elif wol_result.get("error"):
                    message = f"计划任务已保存，但 WOL 同步失败：{wol_result['error']}"
            return {"ok": True, "data": saved, "message": message}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def sync_wol_schedule(self, payload: dict[str, object] | None = None) -> dict[str, object]:
        """立即把当前计划任务时间同步到 NAS 端 WOL 服务。"""

        try:
            schedule_file, _, _ = self._schedule_paths()
            result = sync_wol_schedule(
                dict(payload or {}) if payload is not None else None,
                schedule_file=schedule_file,
            )
            return {
                "ok": True,
                "data": result,
                "message": str(result.get("message") or "已同步到 NAS WOL 服务"),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_wol_status(self, payload: dict[str, object] | None = None) -> dict[str, object]:
        """检测 NAS WOL 服务连通性；支持传入未保存的表单地址进行即时测试。"""

        try:
            schedule_file, _, _ = self._schedule_paths()
            if payload is not None:
                data = check_wol_server_status(
                    wol_sync=dict(payload),
                    schedule_file=schedule_file,
                    check_when_disabled=True,
                )
            else:
                data = check_wol_server_status(schedule_file=schedule_file)
            return {"ok": True, "data": data}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_server_chan_key(self) -> dict[str, object]:
        """仅在用户主动查看时返回已保存的 Server 酱 Key。"""

        try:
            key = self._backend.call(
                lambda: self._backend.manager.config.system.server_chan_key_value
            )
            return {"ok": True, "data": {"key": key}}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def run_task(self, task_name: str, allow_over_quota: bool = False) -> dict[str, object]:
        """从桌面手动启动指定任务。"""

        try:
            accepted = self._backend.start_batch(
                "none",
                task_names=[task_name],
                allow_over_quota=bool(allow_over_quota),
            )
            return {
                "ok": True,
                "accepted": accepted,
                "message": "任务已启动" if accepted else "已有任务正在运行",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def run_all_tasks(self, completion_action: str = "") -> dict[str, object]:
        """启动由桌面端协调的批量任务，并应用本次完成后动作。"""

        try:
            action = str(completion_action or "")
            if action and action not in {"none", "sleep", "hibernate", "shutdown"}:
                raise ValueError("无效的完成后动作")
            eligible = self._backend.call(self._collect_eligible_tasks)
            if not eligible:
                return {
                    "ok": True,
                    "accepted": False,
                    "message": "今日没有剩余次数可运行",
                }
            accepted = self._backend.start_batch(action or None)
            return {
                "ok": True,
                "accepted": accepted,
                "message": "批量任务已启动" if accepted else "批量任务正在运行",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _collect_eligible_tasks(self) -> list[str]:
        """在后台事件循环线程内安全筛选当前仍有额度的已启用任务。"""

        manager = self._backend.manager
        return [
            name
            for name in manager.config.ordered_task_names
            if manager.config.tasks[name].enabled and manager.should_run(name)
        ]

    def stop_all_tasks(self) -> dict[str, object]:
        """停止桌面模式当前启动的全部任务及其进程树。"""

        try:
            stopped, _ = self._backend.submit(self._backend.stop_batch())
            return {
                "ok": True,
                "stopped": stopped,
                "message": f"已停止 {stopped} 个运行中的任务",
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def stop_target_processes(self) -> dict[str, object]:
        """取消桌面批次，关闭全部目标进程。"""

        try:
            stopped, remaining = self._backend.submit(self._backend.stop_batch(close_processes=True))
            message = f"已停止 {stopped} 个目标进程"
            if remaining:
                message += "；未能停止：" + "、".join(remaining)
            return {
                "ok": True,
                "stopped": stopped,
                "remaining": list(remaining),
                "message": message,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def cancel_power_action(self) -> dict[str, object]:
        """立即取消待执行的电源倒计时或系统关机计划。"""

        try:
            cancelled_batch, cancelled_os = self._backend.submit(
                self._backend.cancel_power_action()
            )
            if cancelled_batch and cancelled_os:
                message = "已取消待执行的电源动作与系统关机倒计时"
            elif cancelled_os:
                message = "已取消系统关机倒计时"
            elif cancelled_batch:
                message = "已取消待执行的电源动作"
            else:
                message = "当前没有待执行的电源动作"
            return {
                "ok": True,
                "cancelled": bool(cancelled_batch or cancelled_os),
                "cancelled_batch": bool(cancelled_batch),
                "cancelled_os": bool(cancelled_os),
                "message": message,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_task_config(
        self,
        task_name: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        """保存页面提交的任务配置。"""

        data = dict(payload or {})
        revision = data.pop("config_revision", None)
        return self._execute(
            self._backend.manager.update_task_config,
            task_name,
            data,
            revision,
        )

    def update_task_order(self, order: list[str], config_revision: str | None = None) -> dict[str, object]:
        """保存首页任务顺序，并同步更新后端执行顺序。"""

        return self._execute(
            self._backend.manager.update_task_order,
            list(order or []),
            config_revision,
        )

    def update_system_config(self, payload: dict[str, object]) -> dict[str, object]:
        """保存全局配置，并按页面约定处理 SendKey。"""

        data = dict(payload or {})
        revision = data.pop("config_revision", None)
        clear_key = bool(data.pop("clear_server_chan_key", False))
        if clear_key:
            data["server_chan_key"] = ""
        elif not data.get("server_chan_key"):
            data.pop("server_chan_key", None)
        return self._execute(
            self._backend.manager.update_system_config,
            data,
            revision,
        )

    def reload_config(self) -> dict[str, object]:
        """重新加载正式配置文件。"""

        return self._execute(self._backend.manager.reload_config)

    def get_recent_logs(self, limit: int = 100) -> dict[str, object]:
        """读取最近主日志的末尾内容。"""

        try:
            log_dir = self._backend.call(lambda: self._backend.manager.config.log_dir)
            return {
                "ok": True,
                "data": self._read_recent_logs(
                    log_dir,
                    limit,
                    since=self._log_session_started_at,
                ),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_recent_task_logs(self) -> dict[str, object]:
        """读取各任务最近一次运行的完整日志（未变更的日志文件直接命中缓存）。"""

        try:
            log_dir, task_names = self._backend.call(
                lambda: (
                    self._backend.manager.config.log_dir,
                    set(self._backend.manager.config.tasks),
                )
            )
            return {
                "ok": True,
                "data": self._read_recent_task_logs_cached(log_dir, task_names),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_logs_folder(self) -> dict[str, object]:
        """打开当前配置的日志目录。"""

        try:
            log_dir = self._backend.call(lambda: self._backend.manager.config.log_dir)
            log_dir.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(log_dir))  # type: ignore[attr-defined]
            elif os.name == "posix":
                subprocess.Popen(["xdg-open", str(log_dir)])  # noqa: S603
            else:
                raise RuntimeError("当前系统不支持打开日志文件夹")
            return {"ok": True, "message": "日志文件夹已打开"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pick_path(
        self,
        mode: str = "file",
        initial_path: str = "",
        file_types: list[str] | None = None,
    ) -> dict[str, object]:
        """调用系统原生文件或目录选择框，返回用户选中的路径。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            import webview

            normalized_mode = str(mode or "file").strip().lower()
            if normalized_mode not in {"file", "folder"}:
                raise ValueError("无效的路径选择模式")
            dialog_enum = getattr(webview, "FileDialog", None)
            if dialog_enum is not None:
                dialog_type = (
                    dialog_enum.FOLDER
                    if normalized_mode == "folder"
                    else dialog_enum.OPEN
                )
            else:
                dialog_type = (
                    webview.FOLDER_DIALOG
                    if normalized_mode == "folder"
                    else webview.OPEN_DIALOG
                )

            directory = ""
            raw_initial = str(initial_path or "").strip()
            if raw_initial:
                candidate = Path(raw_initial)
                if candidate.is_dir():
                    directory = str(candidate)
                elif candidate.parent.is_dir():
                    directory = str(candidate.parent)

            kwargs: dict[str, Any] = {
                "directory": directory,
                "allow_multiple": False,
            }
            if normalized_mode == "file" and file_types:
                kwargs["file_types"] = tuple(str(item) for item in file_types)

            selection = self._window.create_file_dialog(dialog_type, **kwargs)
            chosen = ""
            if isinstance(selection, str):
                chosen = selection
            elif selection:
                chosen = str(selection[0])
            return {"ok": True, "data": {"path": chosen}}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_window_size(self) -> dict[str, object]:
        """返回当前窗口尺寸，供无边框缩放热区使用。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            return {
                "ok": True,
                "width": int(self._window.width),
                "height": int(self._window.height),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def resize_window(self, width: int, height: int, edge: str) -> dict[str, object]:
        """按页面边缘拖拽结果调整无边框窗口尺寸。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            from webview.window import FixPoint

            direction = str(edge or "se").lower()
            if direction not in {"n", "e", "s", "w", "ne", "se", "sw", "nw"}:
                raise ValueError("无效的窗口缩放方向")
            min_width, min_height = self._window.min_size
            target_width = max(int(width), int(min_width))
            target_height = max(int(height), int(min_height))
            fix_point = FixPoint.SOUTH if "n" in direction else FixPoint.NORTH
            fix_point |= FixPoint.EAST if "w" in direction else FixPoint.WEST
            self._window.resize(target_width, target_height, fix_point)
            return {
                "ok": True,
                "width": target_width,
                "height": target_height,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _execute(self, function: Any, *args: object) -> dict[str, object]:
        """统一执行同步操作并转换错误。"""

        try:
            return {"ok": True, "data": self._backend.call(function, *args)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _window_action(self, action: str) -> dict[str, object]:
        """执行一个自绘标题栏所需的窗口动作。"""

        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未初始化"}
        try:
            getattr(self._window, action)()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _read_recent_task_logs_cached(
        self,
        log_dir: Path,
        task_names: set[str],
    ) -> list[str]:
        files = sorted(
            path
            for path in log_dir.glob("*.log")
            if not path.name.startswith("notify-")
        )
        existing_set = set(files)
        for stale in list(self._task_log_cache):
            if stale not in existing_set:
                del self._task_log_cache[stale]

        parsed_files: list[list[tuple[str, str, str]]] = []
        for path in files:
            try:
                stat = path.stat()
            except OSError:
                continue
            cached = self._task_log_cache.get(path)
            if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                parsed_files.append(cached[2])
                continue
            entries: list[tuple[str, str, str]] = []
            try:
                raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in raw_lines:
                parts = line.split(" | ", 3)
                if len(parts) != 4:
                    continue
                component = parts[2].strip()
                if component != "autogame":
                    entries.append((component, parts[3], line))
            self._task_log_cache[path] = (stat.st_mtime_ns, stat.st_size, entries)
            parsed_files.append(entries)

        return self._assemble_latest_task_runs(parsed_files, task_names)

    @staticmethod
    def _assemble_latest_task_runs(
        parsed_files: list[list[tuple[str, str, str]]],
        task_names: set[str],
    ) -> list[str]:
        latest_runs: dict[str, list[str]] = {}
        fallback_lines: dict[str, str] = {}
        active_runs: set[str] = set()

        for entries in parsed_files:
            for component, message, line in entries:
                if component not in task_names:
                    continue
                if message.startswith(_RUN_START_PREFIXES):
                    latest_runs[component] = [line]
                    active_runs.add(component)
                elif component in active_runs:
                    latest_runs[component].append(line)
                    if message.startswith(_RUN_END_PREFIXES):
                        active_runs.remove(component)
                elif component not in latest_runs:
                    fallback_lines[component] = line

        lines: list[str] = []
        for task_name in sorted(task_names):
            task_logs = latest_runs.get(task_name)
            if not task_logs and task_name in fallback_lines:
                task_logs = [fallback_lines[task_name]]
            lines.extend(task_logs or [])
        return lines

    @staticmethod
    def _read_recent_logs(
        log_dir: Path,
        limit: int,
        since: datetime | None = None,
    ) -> list[str]:
        """读取最近一个主日志文件。"""

        files = sorted(
            (
                path
                for path in log_dir.glob("*.log")
                if not path.name.startswith("notify-")
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if not files:
            return []
        lines = files[0].read_text(
            encoding="utf-8",
            errors="replace",
        ).splitlines()
        if since is not None:
            current_lines: list[str] = []
            for line in lines:
                try:
                    timestamp = datetime.fromisoformat(line.split(" | ", 1)[0])
                except (ValueError, IndexError):
                    continue
                if timestamp >= since:
                    current_lines.append(line)
            lines = current_lines
        return lines[-max(1, min(int(limit), 1000)) :]

    @staticmethod
    def _read_recent_task_logs(log_dir: Path, task_names: set[str]) -> list[str]:
        """跨日志文件收集每个任务最近一次运行的完整日志。"""

        files = sorted(
            path
            for path in log_dir.glob("*.log")
            if not path.name.startswith("notify-")
        )
        parsed_files: list[list[tuple[str, str, str]]] = []
        for path in files:
            entries: list[tuple[str, str, str]] = []
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split(" | ", 3)
                if len(parts) == 4:
                    entries.append((parts[2].strip(), parts[3], line))
            parsed_files.append(entries)
        return DesktopBridge._assemble_latest_task_runs(parsed_files, task_names)
