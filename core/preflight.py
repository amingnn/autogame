"""Preflight config/code synchronization and pre-run update check hooks."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import shutil
import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

from core.common import HookItemConfig, SyncConfig
from core.logger import mlog

HookStatus = Literal["ok", "wait", "manual_required", "error"]


@dataclass
class SyncResult:
    ok: bool = True
    updated: bool = False
    code_changed: bool = False
    config_changed: bool = False
    message: str = ""


@dataclass
class HookResult:
    status: HookStatus = "ok"
    message: str = ""
    wait_seconds: float = 0.0


def _git_rev_parse(root: Path, timeout: int) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _git_diff_files(root: Path, old_rev: str, new_rev: str, timeout: int) -> list[str]:
    if not old_rev or not new_rev or old_rev == new_rev:
        return []
    proc = subprocess.run(
        ["git", "diff", "--name-only", old_rev, new_rev],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _sync_external_config(
    source: str,
    target: Path,
    *,
    headers: dict[str, str],
    timeout: int,
) -> tuple[bool, bool, str]:
    """Fetch and validate external YAML config before atomically replacing target."""
    src = source.strip()
    if not src:
        return True, False, ""

    try:
        if src.startswith(("http://", "https://")):
            req = urllib.request.Request(src, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_bytes = resp.read()
            new_text = raw_bytes.decode("utf-8")
        else:
            src_path = Path(src)
            if not src_path.is_file():
                return False, False, f"外部配置文件不存在: {src_path}"
            new_text = src_path.read_text(encoding="utf-8")

        parsed = yaml.safe_load(new_text)
        if parsed is not None and not isinstance(parsed, dict):
            return False, False, "外部配置文件 YAML 根节点必须为映射对象"

        old_text = target.read_text(encoding="utf-8") if target.exists() else None
        if old_text == new_text:
            return True, False, "外部配置无变化"

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(target.suffix + ".tmp")
        tmp_path.write_text(new_text, encoding="utf-8")
        tmp_path.replace(target)
        return True, True, f"已同步外部配置 → {target.name}"
    except Exception as e:
        return False, False, f"外部配置同步失败: {e}"


def run_preflight_sync(
    sync_cfg: SyncConfig,
    root: Path,
    cfg_path: Path,
) -> SyncResult:
    """Synchronize repository code (git pull) and/or external config before execution."""
    if not sync_cfg.enabled:
        return SyncResult(ok=True, updated=False, message="配置/代码同步未启用")

    messages: list[str] = []
    code_changed = False
    config_changed = False
    ok = True

    if sync_cfg.git_pull and (root / ".git").exists():
        old_rev = _git_rev_parse(root, sync_cfg.timeout_seconds)
        cmd = ["git", "pull", "--ff-only"]
        if sync_cfg.git_remote and sync_cfg.git_branch:
            cmd.extend([sync_cfg.git_remote, sync_cfg.git_branch])
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=sync_cfg.timeout_seconds,
                check=False,
            )
            if proc.returncode != 0:
                ok = False
                err = (proc.stderr or proc.stdout).strip()
                messages.append(f"git pull 失败(rc={proc.returncode}): {err}")
                mlog.warning(f"[sync] {messages[-1]}")
            else:
                new_rev = _git_rev_parse(root, sync_cfg.timeout_seconds)
                changed_files = _git_diff_files(root, old_rev, new_rev, sync_cfg.timeout_seconds)
                if new_rev and old_rev and new_rev != old_rev:
                    code_changed = True
                    messages.append(f"git 已更新 {old_rev[:7]} → {new_rev[:7]} ({len(changed_files)} 个文件)")
                    mlog.info(f"[sync] {messages[-1]}")
                    if sync_cfg.uv_sync_on_lock_change and "uv.lock" in changed_files:
                        uv_bin = shutil.which("uv")
                        if uv_bin:
                            uv_proc = subprocess.run(
                                [uv_bin, "sync"],
                                cwd=str(root),
                                capture_output=True,
                                text=True,
                                timeout=max(120, sync_cfg.timeout_seconds),
                                check=False,
                            )
                            if uv_proc.returncode != 0:
                                ok = False
                                messages.append(f"uv sync 失败: {(uv_proc.stderr or uv_proc.stdout).strip()}")
                                mlog.warning(f"[sync] {messages[-1]}")
                            else:
                                messages.append("uv.lock 变更，已自动执行 uv sync")
                else:
                    messages.append("git 仓库已是最新")
                    mlog.info("[sync] git 仓库已是最新")
        except Exception as e:
            ok = False
            messages.append(f"git pull 异常: {e}")
            mlog.warning(f"[sync] {messages[-1]}")

    if sync_cfg.external_config_source:
        ext_ok, ext_changed, ext_msg = _sync_external_config(
            sync_cfg.external_config_source,
            cfg_path,
            headers=sync_cfg.external_config_headers,
            timeout=sync_cfg.timeout_seconds,
        )
        if not ext_ok:
            ok = False
            mlog.warning(f"[sync] {ext_msg}")
        elif ext_msg:
            mlog.info(f"[sync] {ext_msg}")
        if ext_changed:
            config_changed = True
        if ext_msg:
            messages.append(ext_msg)

    return SyncResult(
        ok=ok,
        updated=code_changed or config_changed,
        code_changed=code_changed,
        config_changed=config_changed,
        message="; ".join(messages),
    )


def _normalize_hook_result(raw: object) -> HookResult:
    if isinstance(raw, HookResult):
        return raw
    if raw is None or raw is True:
        return HookResult(status="ok")
    if raw is False:
        return HookResult(status="error", message="钩子返回 False")
    if isinstance(raw, dict):
        status = str(raw.get("status", "ok"))
        if status not in ("ok", "wait", "manual_required", "error"):
            status = "error"
        return HookResult(
            status=status,  # type: ignore[arg-type]
            message=str(raw.get("message", "")),
            wait_seconds=float(raw.get("wait_seconds", 0.0)),
        )
    return HookResult(status="ok", message=str(raw))


async def _run_single_hook(hook: HookItemConfig, root: Path) -> HookResult:
    if hook.type == "python":
        parts = hook.target.rsplit(".", 1)
        if len(parts) != 2:
            return HookResult(status="error", message=f"钩子 target 格式无效: {hook.target}")
        module_name, func_name = parts
        try:
            try:
                module = importlib.import_module(f"tasks.{module_name}")
            except ModuleNotFoundError:
                module = importlib.import_module(module_name)
            fn = getattr(module, func_name, None)
            if fn is None:
                return HookResult(status="error", message=f"钩子函数未找到: {hook.target}")
            if inspect.iscoroutinefunction(fn):
                raw = await asyncio.wait_for(fn(), timeout=hook.timeout_seconds)
            else:
                raw = await asyncio.wait_for(asyncio.to_thread(fn), timeout=hook.timeout_seconds)
            return _normalize_hook_result(raw)
        except Exception as e:
            return HookResult(status="error", message=f"钩子 [{hook.name}] 执行异常: {e}")

    # command hook: exit 0=ok, exit 10 or [MANUAL_UPDATE]=manual_required, exit 11=wait
    try:
        proc = await asyncio.wait_for(
            asyncio.to_thread(
                subprocess.run,
                hook.target,
                shell=True,
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
            ),
            timeout=hook.timeout_seconds,
        )
        output = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode == 0:
            return HookResult(status="ok", message=output)
        if proc.returncode == 10 or "[MANUAL_UPDATE]" in output:
            return HookResult(
                status="manual_required",
                message=output or f"钩子 [{hook.name}] 检测到需手动处理的更新",
            )
        if proc.returncode == 11:
            return HookResult(
                status="wait",
                message=output or f"钩子 [{hook.name}] 等待启动器/更新完成",
                wait_seconds=30.0,
            )
        return HookResult(
            status="error",
            message=f"钩子 [{hook.name}] 退出码 {proc.returncode}: {output}",
        )
    except Exception as e:
        return HookResult(status="error", message=f"钩子 [{hook.name}] 执行超时或异常: {e}")


async def run_pre_hooks(
    hooks: list[HookItemConfig],
    root: Path,
    *,
    sleep_fn=asyncio.sleep,
) -> HookResult:
    """Execute pre-run update check hooks sequentially."""
    for hook in hooks:
        if not hook.enabled:
            continue
        mlog.info(f"[hook] 执行前置检查钩子: {hook.name} ({hook.type})")
        attempts = 0
        while True:
            res = await _run_single_hook(hook, root)
            if res.status == "ok":
                if res.message:
                    mlog.info(f"[hook] [{hook.name}] 通过: {res.message}")
                break
            if res.status == "wait" and attempts < hook.max_wait_retries:
                attempts += 1
                wait_s = max(1.0, min(res.wait_seconds or 30.0, 300.0))
                mlog.info(
                    f"[hook] [{hook.name}] 等待中 ({attempts}/{hook.max_wait_retries})，"
                    f"{wait_s:.0f}s 后复查: {res.message}"
                )
                await sleep_fn(wait_s)
                continue
            if res.status == "wait":
                return HookResult(
                    status="manual_required",
                    message=f"钩子 [{hook.name}] 等待更新超时，需要人工介入: {res.message}",
                )
            mlog.warning(f"[hook] [{hook.name}] 阻断执行 ({res.status}): {res.message}")
            return res
    return HookResult(status="ok")
