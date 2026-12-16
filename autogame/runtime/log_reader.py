"""提供按文件偏移读取外部程序日志的能力。"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path


class IncrementalLogReader:
    """只读取日志文件自上次检查以来新增的完整文本行。"""

    def __init__(self, patterns: Iterable[Path]) -> None:
        self.patterns = tuple(patterns)
        self._offsets: dict[Path, int] = {}

    def prime(self) -> None:
        """记录当前文件末尾，避免把历史日志误判为本次任务结果。"""

        for path in self._files():
            try:
                self._offsets[path] = path.stat().st_size
            except OSError:
                continue

    def read_lines(self, *, flush_incomplete: bool = False) -> list[tuple[Path, str]]:
        """以字节偏移读取所有日志文件新增的完整行，避免截断正在写入的半行。"""

        result: list[tuple[Path, str]] = []
        for path in self._files():
            try:
                size = path.stat().st_size
                offset = self._offsets.get(path, 0)
                if size < offset:
                    offset = 0
                if size == offset:
                    continue
                with path.open("rb") as stream:
                    stream.seek(offset)
                    chunk = stream.read()
            except OSError:
                continue
            if not chunk:
                continue
            if flush_incomplete:
                complete = chunk
                consumed = len(chunk)
            else:
                last_newline = chunk.rfind(b"\n")
                if last_newline == -1:
                    continue
                consumed = last_newline + 1
                complete = chunk[:consumed]
            self._offsets[path] = offset + consumed
            text = complete.decode("utf-8", errors="replace")
            result.extend((path, line) for line in text.splitlines() if line.strip())
        return result

    def _files(self) -> list[Path]:
        """展开日志路径并去除重复文件。"""

        files: dict[Path, None] = {}
        for pattern in self.patterns:
            if pattern.exists() and pattern.is_file():
                files[pattern] = None
                continue
            for path in pattern.parent.glob(pattern.name):
                if path.is_file():
                    files[path] = None
        return sorted(files, key=lambda path: path.stat().st_mtime_ns if path.exists() else 0)
