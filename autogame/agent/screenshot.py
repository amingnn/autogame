"""按需低体积桌面截图（零额外第三方依赖，不保留历史截图文件）。"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any


MAX_SCREENSHOT_BYTES = 1_500_000  # 1.5 MB 原始 JPEG，Base64 后稳妥控制在 2 MiB 请求上限内


def _utc_now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _build_windows_capture_script(max_width: int, quality: int) -> str:
    """构造无文件落盘的 PowerShell System.Drawing JPEG 内存截图脚本。"""

    safe_width = max(320, min(int(max_width), 3840))
    safe_quality = max(25, min(int(quality), 90))
    return (
        "$ErrorActionPreference='Stop';"
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$bounds=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds;"
        "if($bounds.Width -le 0 -or $bounds.Height -le 0){throw '无法获取主屏幕分辨率';}"
        "$src=New-Object System.Drawing.Bitmap($bounds.Width,$bounds.Height);"
        "try{"
        "$g=[System.Drawing.Graphics]::FromImage($src);"
        "try{$g.CopyFromScreen($bounds.Location,[System.Drawing.Point]::Empty,$bounds.Size);}finally{$g.Dispose();}"
        f"$maxW={safe_width};"
        "$outW=$src.Width;$outH=$src.Height;"
        "if($outW -gt $maxW){$outH=[int][Math]::Round($src.Height*($maxW/[double]$src.Width));$outW=$maxW;}"
        "$dst=$src;"
        "if($outW -ne $src.Width){"
        "$dst=New-Object System.Drawing.Bitmap($outW,$outH);"
        "$g2=[System.Drawing.Graphics]::FromImage($dst);"
        "try{$g2.InterpolationMode=[System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic;"
        "$g2.DrawImage($src,0,0,$outW,$outH);}finally{$g2.Dispose();}"
        "}"
        "try{"
        "$codec=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders()|Where-Object{$_.MimeType -eq 'image/jpeg'}|Select-Object -First 1;"
        "$encParams=New-Object System.Drawing.Imaging.EncoderParameters(1);"
        f"$encParams.Param[0]=New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality,[long]{safe_quality});"
        "$ms=New-Object System.IO.MemoryStream;"
        "try{"
        "$dst.Save($ms,$codec,$encParams);"
        "$b64=[Convert]::ToBase64String($ms.ToArray());"
        "@{width=$outW;height=$outH;data_base64=$b64}|ConvertTo-Json -Compress;"
        "}finally{$ms.Dispose();}"
        "}finally{if($dst -ne $src){$dst.Dispose();}}"
        "}finally{$src.Dispose();}"
    )


def capture_desktop_screenshot(
    *,
    max_width: int = 1280,
    quality: int = 60,
    timeout_seconds: float = 10.0,
) -> dict[str, Any]:
    """按需抓取主屏幕低体积 JPEG；非 Windows 环境安全返回不可用。"""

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

    script = _build_windows_capture_script(max_width=max_width, quality=quality)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            creationflags=creationflags,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": False,
            "captured_at": captured_at,
            "content_type": "image/jpeg",
            "width": 0,
            "height": 0,
            "data_base64": "",
            "error": f"调用系统截图失败：{exc}",
        }

    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0 or not stdout:
        detail = stderr or f"PowerShell 退出码 {completed.returncode}"
        return {
            "available": False,
            "captured_at": captured_at,
            "content_type": "image/jpeg",
            "width": 0,
            "height": 0,
            "data_base64": "",
            "error": f"桌面截图失败（可能处于锁屏或无桌面会话）：{detail}",
        }

    try:
        parsed = json.loads(stdout)
        if not isinstance(parsed, dict):
            raise ValueError("截图结果格式无效")
        b64 = str(parsed.get("data_base64") or "").strip()
        width = int(parsed.get("width") or 0)
        height = int(parsed.get("height") or 0)
        if not b64:
            raise ValueError("截图数据为空")
        raw = base64.b64decode(b64, validate=True)
        if len(raw) > MAX_SCREENSHOT_BYTES:
            return {
                "available": False,
                "captured_at": captured_at,
                "content_type": "image/jpeg",
                "width": width,
                "height": height,
                "data_base64": "",
                "error": f"截图体积过大（{len(raw)} 字节），已拒绝上传",
            }
    except Exception as exc:
        return {
            "available": False,
            "captured_at": captured_at,
            "content_type": "image/jpeg",
            "width": 0,
            "height": 0,
            "data_base64": "",
            "error": f"解析截图输出失败：{exc}",
        }

    return {
        "available": True,
        "captured_at": captured_at,
        "content_type": "image/jpeg",
        "width": width,
        "height": height,
        "data_base64": b64,
        "error": "",
    }
