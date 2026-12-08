import os
import subprocess
from pathlib import Path

DEFAULT_PATH = Path(r"D:\OneDrive\win\桌面\MAA.exe.lnk")
path = DEFAULT_PATH


def run(shortcut_path: str | None = None, process_name: str = "MAA.exe") -> None:
    target = Path(shortcut_path) if shortcut_path else path
    if not target.exists():
        raise FileNotFoundError(f"MAA shortcut not found: {target}")

    subprocess.run(
        ["taskkill", "/F", "/T", "/IM", process_name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    os.startfile(target)