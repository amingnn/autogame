"""测试原生 Win32 ctypes GDI/GDI+ 桌面截图模块（零 PowerShell / 零子进程）。"""

from __future__ import annotations

import ast
import base64
import ctypes
import struct
import sys
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from autogame.agent import screenshot as shot_mod
from autogame.agent.screenshot import (
    MAX_SCREENSHOT_BYTES,
    _BITMAPINFOHEADER,
    _EncoderParameter,
    _EncoderParameters,
    _GUID,
    _GdiplusStartupInput,
    _compute_scaled_size,
    _encode_bgr_dib_to_png,
    capture_desktop_screenshot,
)

try:
    from rich.console import Console
    from rich.panel import Panel
except ImportError:  # pragma: no cover
    Console = None  # type: ignore[assignment]
    Panel = None  # type: ignore[assignment]


def _print_preview(title: str, lines: list[str]) -> None:
    content = "\n".join(lines)
    if Console is not None and Panel is not None:
        Console(force_terminal=False, width=108).print(Panel(content, title=title, expand=False))
    else:
        print(f"=== {title} ===\n{content}\n")


def _parse_png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    chunks: list[tuple[bytes, bytes]] = []
    while pos < len(data):
        length = struct.unpack("!I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        stored_crc = struct.unpack("!I", data[pos + 8 + length : pos + 12 + length])[0]
        actual_crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        assert stored_crc == actual_crc, f"{tag!r} CRC 校验失败"
        chunks.append((tag, payload))
        pos += 12 + length
    assert pos == len(data)
    return chunks


class ScreenshotModuleTests(unittest.TestCase):
    """覆盖结构体 ABI、缩放、PNG 编码、JPEG/PNG 回退、超限重压与无 PowerShell 约束。"""

    def test_no_subprocess_or_powershell_dependency(self) -> None:
        source_path = PROJECT_ROOT / "autogame" / "agent" / "screenshot.py"
        source_text = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source_text, filename=str(source_path))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
        self.assertNotIn("subprocess", imported)
        self.assertNotIn("powershell.exe", source_text.lower())

    def test_win32_ctypes_struct_sizes(self) -> None:
        ptr_size = ctypes.sizeof(ctypes.c_void_p)
        self.assertEqual(ctypes.sizeof(_GUID), 16)
        self.assertEqual(ctypes.sizeof(_BITMAPINFOHEADER), 40)
        if ptr_size == 8:
            self.assertEqual(ctypes.sizeof(_GdiplusStartupInput), 24)
            self.assertEqual(ctypes.sizeof(_EncoderParameter), 32)
            self.assertEqual(ctypes.sizeof(_EncoderParameters), 40)
        else:
            self.assertEqual(ctypes.sizeof(_GdiplusStartupInput), 16)
            self.assertEqual(ctypes.sizeof(_EncoderParameter), 28)
            self.assertEqual(ctypes.sizeof(_EncoderParameters), 32)

    def test_compute_scaled_size(self) -> None:
        self.assertEqual(_compute_scaled_size(1920, 1080, 1280), (1280, 720))
        self.assertEqual(_compute_scaled_size(2560, 1440, 1280), (1280, 720))
        self.assertEqual(_compute_scaled_size(800, 600, 1280), (800, 600))
        self.assertEqual(_compute_scaled_size(1000, 500, 100), (320, 160))
        self.assertEqual(_compute_scaled_size(5000, 2500, 9000), (3840, 1920))
        with self.assertRaises(ValueError):
            _compute_scaled_size(0, 1080, 1280)

    def test_encode_bgr_dib_to_png_odd_width_exact_pixels(self) -> None:
        width, height = 5, 3
        stride = ((width * 3 + 3) // 4) * 4
        self.assertEqual(stride, 16)  # 15 像素字节 + 1 填充字节

        expected_rgb_rows: list[bytes] = []
        dib = bytearray()
        for y in range(height):
            rgb_row = bytearray()
            for x in range(width):
                r = (x * 40 + y * 20) & 0xFF
                g = (100 + y * 30 - x * 10) & 0xFF
                b = (220 - x * 25 - y * 15) & 0xFF
                rgb_row.extend((r, g, b))
                dib.extend((b, g, r))  # DIB 为 BGR 序
            dib.extend(b"\xaa" * (stride - width * 3))  # 模拟未清零对齐填充字节
            expected_rgb_rows.append(bytes(rgb_row))

        png_bytes = _encode_bgr_dib_to_png(dib, width, height)
        chunks = _parse_png_chunks(png_bytes)
        tags = [tag for tag, _ in chunks]
        self.assertEqual(tags, [b"IHDR", b"IDAT", b"IEND"])
        ihdr_w, ihdr_h, bit_depth, color_type, comp, flt, interlace = struct.unpack(
            "!IIBBBBB", chunks[0][1]
        )
        self.assertEqual((ihdr_w, ihdr_h, bit_depth, color_type, comp, flt, interlace), (5, 3, 8, 2, 0, 0, 0))
        raw_scanlines = zlib.decompress(chunks[1][1])
        expected_scanlines = b"".join(b"\x00" + row for row in expected_rgb_rows)
        self.assertEqual(raw_scanlines, expected_scanlines)

    def test_capture_paths_jpeg_png_oversize_retry_and_error(self) -> None:
        fake_jpeg = b"\xff\xd8\xff\xe0" + b"J" * 2048
        fake_png = b"\x89PNG\r\n\x1a\n" + b"P" * 1024

        # 1. 正常 JPEG 路径
        with (
            patch.object(shot_mod.sys, "platform", "win32"),
            patch.object(
                shot_mod,
                "_capture_windows_native",
                return_value=(fake_jpeg, "image/jpeg", 1280, 720),
            ) as mock_cap,
        ):
            res_jpeg = capture_desktop_screenshot(max_width=1280, quality=60)
        self.assertTrue(res_jpeg["available"])
        self.assertEqual(res_jpeg["content_type"], "image/jpeg")
        self.assertEqual((res_jpeg["width"], res_jpeg["height"]), (1280, 720))
        self.assertEqual(base64.b64decode(res_jpeg["data_base64"]), fake_jpeg)
        mock_cap.assert_called_once_with(max_width=1280, quality=60)

        # 2. GDI+ 异常回退 PNG 路径
        with (
            patch.object(shot_mod.sys, "platform", "win32"),
            patch.object(
                shot_mod,
                "_capture_windows_native",
                return_value=(fake_png, "image/png", 1280, 720),
            ),
        ):
            res_png = capture_desktop_screenshot()
        self.assertTrue(res_png["available"])
        self.assertEqual(res_png["content_type"], "image/png")
        self.assertEqual(base64.b64decode(res_png["data_base64"]), fake_png)

        # 3. 超限自动降分辨率与画质重试后成功
        oversize = b"\xff\xd8\xff" + b"X" * (MAX_SCREENSHOT_BYTES + 10)
        with (
            patch.object(shot_mod.sys, "platform", "win32"),
            patch.object(
                shot_mod,
                "_capture_windows_native",
                side_effect=[
                    (oversize, "image/jpeg", 1280, 720),
                    (fake_jpeg, "image/jpeg", 960, 540),
                ],
            ) as mock_retry,
        ):
            res_retry = capture_desktop_screenshot(max_width=1280, quality=60)
        self.assertTrue(res_retry["available"])
        self.assertEqual((res_retry["width"], res_retry["height"]), (960, 540))
        self.assertEqual(mock_retry.call_count, 2)
        self.assertEqual(mock_retry.call_args_list[1].kwargs, {"max_width": 960, "quality": 40})

        # 4. 重试后仍超限拒绝上传
        with (
            patch.object(shot_mod.sys, "platform", "win32"),
            patch.object(
                shot_mod,
                "_capture_windows_native",
                side_effect=[
                    (oversize, "image/jpeg", 1280, 720),
                    (oversize, "image/jpeg", 960, 540),
                ],
            ),
        ):
            res_too_big = capture_desktop_screenshot()
        self.assertFalse(res_too_big["available"])
        self.assertIn("体积过大", res_too_big["error"])
        self.assertEqual(res_too_big["data_base64"], "")

        # 5. 锁屏 / GDI 异常返回清晰中文错误
        with (
            patch.object(shot_mod.sys, "platform", "win32"),
            patch.object(
                shot_mod,
                "_capture_windows_native",
                side_effect=RuntimeError("桌面截图失败（可能处于锁屏或无桌面会话）"),
            ),
        ):
            res_err = capture_desktop_screenshot()
        self.assertFalse(res_err["available"])
        self.assertIn("锁屏", res_err["error"])
        self.assertEqual(res_err["data_base64"], "")

        _print_preview(
            "原生 Win32 桌面截图验证预览",
            [
                "依赖检查：零 subprocess / 零 powershell.exe / 零第三方依赖（规避 Defender AMSI 拦截）",
                f"JPEG 路径：{res_jpeg['width']}x{res_jpeg['height']} {res_jpeg['content_type']}（{len(fake_jpeg)} B）",
                f"PNG 回退：{res_png['width']}x{res_png['height']} {res_png['content_type']}（奇数宽 4 字节对齐逐像素校验通过）",
                f"超限重压：1280x720 -> {res_retry['width']}x{res_retry['height']}（quality=40）",
                f"错误透传：{res_err['error']}",
            ],
        )


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)
