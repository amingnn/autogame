import os
import subprocess
from pathlib import Path

DEFAULT_PATH = Path(r"C:\Users\GamerBot\Desktop\MaaEnd.exe.lnk")
path = DEFAULT_PATH


def run(shortcut_path: str | None = None, process_name: str = "MaaEnd.exe") -> None:
    target = Path(shortcut_path) if shortcut_path else path
    if not target.exists():
        raise FileNotFoundError(f"MaaEnd shortcut not found: {target}")

    subprocess.run(
        ["taskkill", "/F", "/T", "/IM", process_name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    os.startfile(target)
