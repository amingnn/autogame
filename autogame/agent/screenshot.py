"""按需低体积桌面截图（纯 Win32 ctypes GDI / GDI+，零子进程、零第三方依赖、不落盘）。"""

from __future__ import annotations

import base64
import ctypes
import struct
import sys
import zlib
from datetime import datetime, timezone
from typing import Any


MAX_SCREENSHOT_BYTES = 1_500_000  # 1.5 MB 原始图像，Base64 后稳妥控制在 2 MiB 请求上限内

_MIN_WIDTH = 320
_MAX_WIDTH = 3840
_MIN_QUALITY = 25
_MAX_QUALITY = 90

_SRCCOPY = 0x00CC0020
_HALFTONE = 4
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_SM_CXSCREEN = 0
_SM_CYSCREEN = 1
_DESKTOPHORZRES = 118
_DESKTOPVERTRES = 117
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE = -3
_ENCODER_PARAM_TYPE_LONG = 4


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", ctypes.c_uint32),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", ctypes.c_int32),
        ("SuppressExternalCodecs", ctypes.c_int32),
    ]


class _EncoderParameter(ctypes.Structure):
    _fields_ = [
        ("Guid", _GUID),
        ("NumberOfValues", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("Value", ctypes.c_void_p),
    ]


class _EncoderParameters(ctypes.Structure):
    _fields_ = [
        ("Count", ctypes.c_uint32),
        ("Parameter", _EncoderParameter * 1),
    ]


_CLSID_JPEG_ENCODER = _GUID(
    0x557CF401,
    0x1A04,
    0x11D3,
    (ctypes.c_ubyte * 8)(0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E),
)

_ENCODER_QUALITY_GUID = _GUID(
    0x1D5BE4B5,
    0xFA4A,
    0x452D,
    (ctypes.c_ubyte * 8)(0x9C, 0xDD, 0x5D, 0xB3, 0x51, 0x05, 0xE7, 0xEB),
)


def _utc_now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _compute_scaled_size(src_w: int, src_h: int, max_width: int) -> tuple[int, int]:
    """按 max_width（钳制 320..3840）等比缩放，只缩小不放大。"""

    if src_w <= 0 or src_h <= 0:
        raise ValueError("无法获取主屏幕分辨率")
    safe_max = max(_MIN_WIDTH, min(int(max_width), _MAX_WIDTH))
    if src_w <= safe_max:
        return int(src_w), int(src_h)
    dst_h = max(1, int(round(src_h * (safe_max / float(src_w)))))
    return safe_max, dst_h


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack("!I", len(payload)) + tag + payload + struct.pack("!I", crc)


def _encode_bgr_dib_to_png(
    bgr_bytes: bytes | bytearray | memoryview,
    width: int,
    height: int,
) -> bytes:
    """将自顶向下 24 位 BGR DIB（每行 4 字节对齐）编码为标准 8 位 RGB PNG。"""

    if width <= 0 or height <= 0:
        raise ValueError("PNG 编码尺寸无效")
    row_bytes = width * 3
    stride = ((row_bytes + 3) // 4) * 4
    expected = stride * height
    view = memoryview(bgr_bytes)
    if len(view) < expected:
        raise ValueError(f"DIB 像素缓冲不足：期望 {expected} 字节，实际 {len(view)} 字节")

    raw_rows = bytearray((row_bytes + 1) * height)
    out_row_len = row_bytes + 1
    for y in range(height):
        src_offset = y * stride
        row = view[src_offset : src_offset + row_bytes]
        dst_offset = y * out_row_len
        raw_rows[dst_offset] = 0  # Filter type: None
        raw_rows[dst_offset + 1 : dst_offset + out_row_len : 3] = row[2:row_bytes:3]
        raw_rows[dst_offset + 2 : dst_offset + out_row_len : 3] = row[1:row_bytes:3]
        raw_rows[dst_offset + 3 : dst_offset + out_row_len : 3] = row[0:row_bytes:3]

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    compressed = zlib.compress(bytes(raw_rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _release_com_interface(ptr_value: int | ctypes.c_void_p | None) -> None:
    """通过 IUnknown vtable slot 2 安全释放 COM 接口指针。"""

    addr = ptr_value.value if isinstance(ptr_value, ctypes.c_void_p) else ptr_value
    if not addr:
        return
    try:
        vtable_ptr = ctypes.cast(addr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
        release_fn_addr = vtable_ptr[0][2]
        if release_fn_addr:
            release_fn = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(release_fn_addr)
            release_fn(ctypes.c_void_p(addr))
    except Exception:
        pass


def _encode_hbitmap_jpeg_gdiplus(hbmp: int, quality: int) -> bytes:
    """通过 Windows GDI+ 将 HBITMAP 内存编码为 JPEG 字节流。"""

    gdiplus = ctypes.WinDLL("gdiplus")
    ole32 = ctypes.WinDLL("ole32")
    kernel32 = ctypes.WinDLL("kernel32")

    gdiplus.GdiplusStartup.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(_GdiplusStartupInput),
        ctypes.c_void_p,
    ]
    gdiplus.GdiplusStartup.restype = ctypes.c_int32
    gdiplus.GdiplusShutdown.argtypes = [ctypes.c_void_p]
    gdiplus.GdiplusShutdown.restype = None
    gdiplus.GdipCreateBitmapFromHBITMAP.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    gdiplus.GdipCreateBitmapFromHBITMAP.restype = ctypes.c_int32
    gdiplus.GdipSaveImageToStream.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(_EncoderParameters),
    ]
    gdiplus.GdipSaveImageToStream.restype = ctypes.c_int32
    gdiplus.GdipDisposeImage.argtypes = [ctypes.c_void_p]
    gdiplus.GdipDisposeImage.restype = ctypes.c_int32

    ole32.CreateStreamOnHGlobal.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CreateStreamOnHGlobal.restype = ctypes.c_int32
    ole32.GetHGlobalFromStream.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.GetHGlobalFromStream.restype = ctypes.c_int32

    kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int32

    token = ctypes.c_void_p()
    startup_input = _GdiplusStartupInput(1, None, 0, 0)
    status = gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(startup_input), None)
    if status != 0 or not token.value:
        raise RuntimeError(f"GdiplusStartup 失败（status={status}）")

    gp_bitmap = ctypes.c_void_p()
    istream = ctypes.c_void_p()
    try:
        status = gdiplus.GdipCreateBitmapFromHBITMAP(
            ctypes.c_void_p(hbmp),
            None,
            ctypes.byref(gp_bitmap),
        )
        if status != 0 or not gp_bitmap.value:
            raise RuntimeError(f"GdipCreateBitmapFromHBITMAP 失败（status={status}）")

        hr = ole32.CreateStreamOnHGlobal(None, 1, ctypes.byref(istream))
        if hr != 0 or not istream.value:
            raise RuntimeError(f"CreateStreamOnHGlobal 失败（hr=0x{hr & 0xFFFFFFFF:08x}）")

        safe_quality = max(_MIN_QUALITY, min(int(quality), _MAX_QUALITY))
        quality_val = ctypes.c_uint32(safe_quality)
        enc_params = _EncoderParameters()
        enc_params.Count = 1
        enc_params.Parameter[0].Guid = _ENCODER_QUALITY_GUID
        enc_params.Parameter[0].NumberOfValues = 1
        enc_params.Parameter[0].Type = _ENCODER_PARAM_TYPE_LONG
        enc_params.Parameter[0].Value = ctypes.cast(ctypes.pointer(quality_val), ctypes.c_void_p)

        status = gdiplus.GdipSaveImageToStream(
            gp_bitmap,
            istream,
            ctypes.byref(_CLSID_JPEG_ENCODER),
            ctypes.byref(enc_params),
        )
        if status != 0:
            raise RuntimeError(f"GdipSaveImageToStream 失败（status={status}）")

        hglobal = ctypes.c_void_p()
        hr = ole32.GetHGlobalFromStream(istream, ctypes.byref(hglobal))
        if hr != 0 or not hglobal.value:
            raise RuntimeError(f"GetHGlobalFromStream 失败（hr=0x{hr & 0xFFFFFFFF:08x}）")

        size = int(kernel32.GlobalSize(hglobal))
        if size <= 0:
            raise RuntimeError("JPEG 编码输出为空")
        locked = kernel32.GlobalLock(hglobal)
        if not locked:
            raise RuntimeError("GlobalLock 失败")
        try:
            data = ctypes.string_at(locked, size)
        finally:
            kernel32.GlobalUnlock(hglobal)

        if data[:2] != b"\xff\xd8":
            raise RuntimeError("GDI+ 输出非有效 JPEG 数据")
        return data
    finally:
        if istream.value:
            _release_com_interface(istream)
        if gp_bitmap.value:
            gdiplus.GdipDisposeImage(gp_bitmap)
        gdiplus.GdiplusShutdown(token)


def _encode_hbitmap_png_gdi(gdi32: Any, screen_dc: int, hbmp: int, width: int, height: int) -> bytes:
    """回退编码：通过 GetDIBits 读取 24 位 BGR 像素并纯 Python 编码为 PNG。"""

    stride = ((width * 3 + 3) // 4) * 4
    buf = ctypes.create_string_buffer(stride * height)
    bmi = _BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.biWidth = width
    bmi.biHeight = -height  # 负高度表示自顶向下 DIB
    bmi.biPlanes = 1
    bmi.biBitCount = 24
    bmi.biCompression = _BI_RGB

    scan_lines = int(
        gdi32.GetDIBits(
            ctypes.c_void_p(screen_dc),
            ctypes.c_void_p(hbmp),
            0,
            height,
            buf,
            ctypes.byref(bmi),
            _DIB_RGB_COLORS,
        )
    )
    if scan_lines <= 0:
        raise RuntimeError("GetDIBits 读取位图像素失败")
    return _encode_bgr_dib_to_png(buf, width, height)


def _capture_windows_native(max_width: int, quality: int) -> tuple[bytes, str, int, int]:
    """使用原生 Win32 GDI 抓屏，优先 GDI+ 编码 JPEG，异常时回退 PNG。"""

    user32 = ctypes.WinDLL("user32")
    gdi32 = ctypes.WinDLL("gdi32")

    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetDC.argtypes = [ctypes.c_void_p]
    user32.GetDC.restype = ctypes.c_void_p
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.ReleaseDC.restype = ctypes.c_int

    set_dpi_fn = getattr(user32, "SetThreadDpiAwarenessContext", None)
    if set_dpi_fn is not None:
        set_dpi_fn.argtypes = [ctypes.c_void_p]
        set_dpi_fn.restype = ctypes.c_void_p

    gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi32.GetDeviceCaps.restype = ctypes.c_int
    gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.SetStretchBltMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi32.SetStretchBltMode.restype = ctypes.c_int
    gdi32.SetBrushOrgEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    gdi32.SetBrushOrgEx.restype = ctypes.c_int
    gdi32.BitBlt.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint32,
    ]
    gdi32.BitBlt.restype = ctypes.c_int
    gdi32.StretchBlt.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint32,
    ]
    gdi32.StretchBlt.restype = ctypes.c_int
    gdi32.GetDIBits.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFOHEADER),
        ctypes.c_uint32,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteObject.restype = ctypes.c_int
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.restype = ctypes.c_int

    old_dpi_ctx = None
    dpi_applied = False
    if set_dpi_fn is not None:
        for ctx_val in (
            _DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
            _DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE,
        ):
            prev = set_dpi_fn(ctypes.c_void_p(ctx_val))
            if prev:
                old_dpi_ctx = prev
                dpi_applied = True
                break

    screen_dc = None
    mem_dc = None
    hbmp = None
    old_obj = None
    try:
        screen_dc = user32.GetDC(None)
        if not screen_dc:
            raise RuntimeError("桌面截图失败（可能处于锁屏或无桌面会话）：无法获取屏幕 DC")

        src_w = int(user32.GetSystemMetrics(_SM_CXSCREEN))
        src_h = int(user32.GetSystemMetrics(_SM_CYSCREEN))
        if not dpi_applied:
            phys_w = int(gdi32.GetDeviceCaps(screen_dc, _DESKTOPHORZRES))
            phys_h = int(gdi32.GetDeviceCaps(screen_dc, _DESKTOPVERTRES))
            src_w = max(src_w, phys_w)
            src_h = max(src_h, phys_h)

        dst_w, dst_h = _compute_scaled_size(src_w, src_h, max_width)

        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            raise RuntimeError("CreateCompatibleDC 失败")
        hbmp = gdi32.CreateCompatibleBitmap(screen_dc, dst_w, dst_h)
        if not hbmp:
            raise RuntimeError("CreateCompatibleBitmap 失败")
        old_obj = gdi32.SelectObject(mem_dc, hbmp)

        if dst_w == src_w and dst_h == src_h:
            ok = int(gdi32.BitBlt(mem_dc, 0, 0, dst_w, dst_h, screen_dc, 0, 0, _SRCCOPY))
        else:
            gdi32.SetStretchBltMode(mem_dc, _HALFTONE)
            gdi32.SetBrushOrgEx(mem_dc, 0, 0, None)
            ok = int(
                gdi32.StretchBlt(
                    mem_dc,
                    0,
                    0,
                    dst_w,
                    dst_h,
                    screen_dc,
                    0,
                    0,
                    src_w,
                    src_h,
                    _SRCCOPY,
                )
            )
        if not ok:
            raise RuntimeError("桌面截图失败（可能处于锁屏或无桌面会话）")

        # 必须先从内存 DC 解绑 HBITMAP，再交给 GDI+ / GetDIBits 读取
        gdi32.SelectObject(mem_dc, old_obj)
        old_obj = None

        try:
            jpeg_bytes = _encode_hbitmap_jpeg_gdiplus(hbmp, quality)
            return jpeg_bytes, "image/jpeg", dst_w, dst_h
        except Exception:
            png_bytes = _encode_hbitmap_png_gdi(gdi32, screen_dc, hbmp, dst_w, dst_h)
            return png_bytes, "image/png", dst_w, dst_h
    finally:
        if mem_dc and old_obj:
            gdi32.SelectObject(mem_dc, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        if screen_dc:
            user32.ReleaseDC(None, screen_dc)
        if set_dpi_fn is not None and old_dpi_ctx:
            set_dpi_fn(ctypes.c_void_p(old_dpi_ctx))


def capture_desktop_screenshot(
    *,
    max_width: int = 1280,
    quality: int = 60,
    timeout_seconds: float = 10.0,
) -> dict[str, Any]:
    """按需抓取主屏幕低体积 JPEG（GDI+ 异常时回退 PNG）；非 Windows 环境安全返回不可用。"""

    del timeout_seconds  # 保留参数以兼容既有调用签名；原生 GDI 抓屏为毫秒级同步调用
    captured_at = _utc_now_iso()
    if sys.platform != "win32":
        return {
            "available": False,
            "captured_at": captured_at,
            "content_type": "image/jpeg",
            "width": 0,
            "height": 0,
            "data_base64": "",
            "error": "当前运行环境非 Windows，暂不支持桌面截图",
        }

    safe_width = max(_MIN_WIDTH, min(int(max_width), _MAX_WIDTH))
    safe_quality = max(_MIN_QUALITY, min(int(quality), _MAX_QUALITY))

    try:
        raw, content_type, width, height = _capture_windows_native(
            max_width=safe_width,
            quality=safe_quality,
        )
        if len(raw) > MAX_SCREENSHOT_BYTES:
            retry_width = min(safe_width, 960 if content_type == "image/jpeg" else 800)
            retry_quality = max(35, safe_quality - 20)
            raw, content_type, width, height = _capture_windows_native(
                max_width=retry_width,
                quality=retry_quality,
            )
    except Exception as exc:
        return {
            "available": False,
            "captured_at": captured_at,
            "content_type": "image/jpeg",
            "width": 0,
            "height": 0,
            "data_base64": "",
            "error": str(exc) or "桌面截图失败（可能处于锁屏或无桌面会话）",
        }

    if len(raw) > MAX_SCREENSHOT_BYTES:
        return {
            "available": False,
            "captured_at": captured_at,
            "content_type": content_type,
            "width": width,
            "height": height,
            "data_base64": "",
            "error": f"截图体积过大（{len(raw)} 字节），已拒绝上传",
        }

    b64 = base64.b64encode(raw).decode("ascii")
    return {
        "available": True,
        "captured_at": captured_at,
        "content_type": content_type,
        "width": width,
        "height": height,
        "data_base64": b64,
        "error": "",
    }
