"""Minimalist 5-field Cron scheduler, WOL orchestration, and interactive online decision manager."""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from core.notify import Notifier
from hub.config import HubConfig, JobConfig
from hub.network import (
    ProbeResult,
    Transport,
    TriggerRequest,
    TriggerResponse,
    create_transport,
    probe_pc,
    send_wol,
)

hlog = logging.getLogger("AutoGameHub")


# ── 极简 5 字段 Cron 解析器（纯标准库）──────────────────────────────────────────

def _parse_cron_field(expr: str, min_val: int, max_val: int, *, wrap_sunday: bool = False) -> set[int]:
    values: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            step = int(step_str)
            if step <= 0:
                raise ValueError(f"Cron 步长必须大于 0: {expr}")
        else:
            base = part

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            s_str, e_str = base.split("-", 1)
            start, end = int(s_str), int(e_str)
        else:
            start = end = int(base)

        for v in range(start, end + 1, step):
            if wrap_sunday and v == 7:
                v = 0
            if v < min_val or v > max_val:
                raise ValueError(f"Cron 数值越界 ({min_val}-{max_val}): {expr}")
            values.add(v)
    if not values:
        raise ValueError(f"Cron 字段为空: {expr}")
    return values


class CronMatcher:
    """Standard 5-field cron matcher: minute hour day-of-month month day-of-week.

    Day-of-week uses standard cron convention: 0 or 7 = Sunday, 1 = Monday ... 6 = Saturday.
    """

    def __init__(self, expression: str) -> None:
        fields = expression.strip().split()
        if len(fields) != 5:
            raise ValueError(f"Cron 表达式必须为 5 段: {expression!r}")
        self.expression = expression.strip()
        self.minutes = _parse_cron_field(fields[0], 0, 59)
        self.hours = _parse_cron_field(fields[1], 0, 23)
        self.days = _parse_cron_field(fields[2], 1, 31)
        self.months = _parse_cron_field(fields[3], 1, 12)
        self.weekdays = _parse_cron_field(fields[4], 0, 7, wrap_sunday=True)
        self._dom_wildcard = fields[2].strip() == "*"
        self._dow_wildcard = fields[4].strip() == "*"

    def matches(self, dt: datetime) -> bool:
        if dt.minute not in self.minutes:
            return False
        if dt.hour not in self.hours:
            return False
        if dt.month not in self.months:
            return False

        # Python weekday(): Mon=0..Sun=6 -> Cron dow: Sun=0, Mon=1..Sat=6
        cron_dow = (dt.weekday() + 1) % 7
        dom_match = dt.day in self.days
        dow_match = cron_dow in self.weekdays

        if self._dom_wildcard and self._dow_wildcard:
            return True
        if self._dom_wildcard:
            return dow_match
        if self._dow_wildcard:
            return dom_match
        # Standard Vixie cron semantics: if both DOM and DOW are restricted, either match fires
        return dom_match or dow_match


# ── 在线冲突待确认决策 ────────────────────────────────────────────────────────

@dataclass
class PendingDecision:
    decision_id: str
    token: str
    job_name: str
    tasks: list[str] | None
    force: bool
    created_at: str
    expires_at: str
    status: str = "pending"  # pending / approved_now / approved_idle / skipped / expired
    pc_idle_seconds: float | None = None
    pc_busy: bool = False
    probe_detail: str = ""
    retry_count: int = 0
    resolved_at: str = ""
    result_message: str = ""

    def public_view(self) -> dict[str, Any]:
        """Return safe view without exposing one-time secret token."""
        data = asdict(self)
        data.pop("token", None)
        return data


@dataclass
class DelayedRetry:
    job_name: str
    run_at: str
    retry_count: int


# ── 中枢调度引擎 ──────────────────────────────────────────────────────────────

class HubScheduler:
    """Centralized scheduler: online detection, interactive user decision, WOL & trigger."""

    def __init__(
        self,
        config: HubConfig,
        *,
        probe_fn: Callable[[Any], ProbeResult] | None = None,
        wol_fn: Callable[..., bytes] | None = None,
        transport: Transport | None = None,
        notifier: Notifier | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self._tz = ZoneInfo(config.timezone)
        self._probe_fn = probe_fn or probe_pc
        self._wol_fn = wol_fn or send_wol
        self.transport: Transport = transport or create_transport(config.pc)
        self.notifier: Notifier = notifier or Notifier.from_config(config.notify)
        self._sleep = sleep_fn or time.sleep
        self._now_fn = now_fn or (lambda: datetime.now(tz=self._tz))

        self._lock = threading.Lock()
        self._matchers: dict[str, CronMatcher] = {}
        for job in config.jobs:
            if job.enabled and job.cron:
                self._matchers[job.name] = CronMatcher(job.cron)

        self._last_fired_minute: dict[str, str] = {}
        self._decisions: dict[str, PendingDecision] = {}
        self._retries: list[DelayedRetry] = []
        self._load_state()

    def now(self) -> datetime:
        dt = self._now_fn()
        return dt.astimezone(self._tz) if dt.tzinfo else dt.replace(tzinfo=self._tz)

    def get_job(self, job_name: str) -> JobConfig | None:
        for job in self.config.jobs:
            if job.name == job_name:
                return job
        return None

    # ── 状态持久化（支持容器重启与 CLI 查看待确认决策）─────────────────────────

    def _load_state(self) -> None:
        path = self.config.state_path
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for item in data.get("decisions", []):
                dec = PendingDecision(**item)
                self._decisions[dec.decision_id] = dec
            for r in data.get("retries", []):
                self._retries.append(DelayedRetry(**r))
            self._last_fired_minute = dict(data.get("last_fired_minute") or {})
        except Exception as e:
            hlog.warning(f"[hub] 加载中枢状态失败，使用空状态: {e}")

    def _save_state_unlocked(self) -> None:
        path = self.config.state_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 仅保留最近 50 条决策记录
            recent = sorted(
                self._decisions.values(),
                key=lambda d: d.created_at,
                reverse=True,
            )[:50]
            payload = {
                "last_fired_minute": self._last_fired_minute,
                "decisions": [asdict(d) for d in recent],
                "retries": [asdict(r) for r in self._retries],
            }
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        except Exception as e:
            hlog.error(f"[hub] 保存中枢状态失败: {e}")

    def list_decisions(self, *, only_pending: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            items = sorted(
                self._decisions.values(),
                key=lambda d: d.created_at,
                reverse=True,
            )
            if only_pending:
                items = [d for d in items if d.status == "pending"]
            return [d.public_view() for d in items]

    def get_decision_for_page(
        self,
        decision_id: str,
        token: str,
    ) -> tuple[PendingDecision | None, str]:
        """Validate token for read-only GET confirmation page."""
        with self._lock:
            dec = self._decisions.get(decision_id)
            if dec is None:
                return None, "未找到该确认请求"
            if not token or not hmac.compare_digest(token, dec.token):
                return None, "确认链接凭证无效"
            if dec.status == "pending" and self._is_expired(dec):
                dec.status = "expired"
                dec.resolved_at = self.now().isoformat()
                dec.result_message = "已超时失效"
                self._save_state_unlocked()
            return PendingDecision(**asdict(dec)), ""

    def _is_expired(self, dec: PendingDecision) -> bool:
        try:
            exp = datetime.fromisoformat(dec.expires_at)
            return self.now() >= exp
        except ValueError:
            return False

    # ── 在线交互确认处理 ──────────────────────────────────────────────────────

    def _create_online_decision(
        self,
        job: JobConfig,
        probe: ProbeResult,
        *,
        retry_count: int = 0,
    ) -> PendingDecision:
        now = self.now()
        timeout_min = max(1, self.config.online_policy.confirm_timeout_minutes)
        dec = PendingDecision(
            decision_id=secrets.token_hex(6),
            token=secrets.token_urlsafe(24),
            job_name=job.name,
            tasks=job.tasks,
            force=job.force,
            created_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=timeout_min)).isoformat(),
            pc_idle_seconds=probe.idle_seconds,
            pc_busy=probe.busy,
            probe_detail=probe.detail,
            retry_count=retry_count,
        )
        with self._lock:
            self._decisions[dec.decision_id] = dec
            self._save_state_unlocked()
        return dec

    def _format_confirm_url(self, dec: PendingDecision) -> str:
        base = self.config.server.public_base_url
        if not base:
            return ""
        return f"{base}/confirm/{dec.decision_id}?token={dec.token}"

    def _notify_online_ask(self, dec: PendingDecision, probe: ProbeResult) -> None:
        idle_text = (
            f"{probe.idle_seconds:.0f} 秒"
            if probe.idle_seconds is not None
            else "未知（PC Agent 未就绪或无法获取）"
        )
        busy_text = "执行中" if probe.busy else "空闲"
        confirm_url = self._format_confirm_url(dec)

        lines = [
            f"定时任务 `{dec.job_name}` 已到点，但检测到电脑 **{self.config.pc.name}** 当前**已在线**（疑似人工使用中）。",
            "",
            f"- 探测方式: `{probe.method}`（{probe.detail}）",
            f"- 键鼠空闲时长: {idle_text}",
            f"- Agent 状态: {busy_text}",
            f"- 确认有效期: {self.config.online_policy.confirm_timeout_minutes} 分钟（到期策略: `{self.config.online_policy.on_confirm_timeout}`）",
            "",
            "**为防止抢占键鼠，中枢未强行启动任务。** 请选择是否执行（人工开机模式下无论怎么选，跑完都绝不关机）：",
        ]
        if confirm_url:
            lines.append(f"\n👉 [点击打开决策页（立即执行 / 空闲后执行 / 跳过）]({confirm_url})")
        else:
            lines.append(
                "\n（未配置 `server.public_base_url`，可通过 Docker CLI 决策："
                f"`docker exec autogame-hub python -m hub decide {dec.decision_id} run_now|run_when_idle|skip`）"
            )

        self.notifier.send_alert(
            f"🖥️ 电脑在线，是否执行任务 [{dec.job_name}]？",
            "\n".join(lines),
            level="warning",
        )

    def resolve_decision(
        self,
        decision_id: str,
        action: str,
        *,
        token: str | None = None,
        authorized: bool = False,
    ) -> tuple[bool, str]:
        """Execute user's interactive decision for an online PC prompt.

        action:
          - "run_now": trigger PC immediately with auto_shutdown=False, skip_idle_wait=True
          - "run_when_idle": trigger PC with auto_shutdown=False, skip_idle_wait=False
          - "skip": cancel this run without touching PC
        """
        if action not in ("run_now", "run_when_idle", "skip"):
            return False, f"不支持的操作: {action}"

        with self._lock:
            dec = self._decisions.get(decision_id)
            if dec is None:
                return False, "未找到该确认请求"
            if not authorized:
                if not token or not hmac.compare_digest(token, dec.token):
                    return False, "凭证校验失败"
            if dec.status != "pending":
                return False, f"该请求已处理（当前状态: {dec.status}，{dec.result_message}）"
            if self._is_expired(dec):
                dec.status = "expired"
                dec.resolved_at = self.now().isoformat()
                dec.result_message = "确认已超时失效"
                self._save_state_unlocked()
                return False, dec.result_message

            if action == "skip":
                dec.status = "skipped"
                dec.resolved_at = self.now().isoformat()
                dec.result_message = "用户选择跳过本次执行"
                self._save_state_unlocked()
                hlog.info(f"[hub] 决策 {decision_id} ({dec.job_name}): 用户选择跳过")
                return True, f"已跳过任务 [{dec.job_name}]"

            # 标记处理状态防止重复点击
            dec.status = "approved_now" if action == "run_now" else "approved_idle"
            dec.resolved_at = self.now().isoformat()
            self._save_state_unlocked()

        # 触发 PC 执行（硬约束：在线确认触发绝不携带 auto_shutdown）
        skip_idle = action == "run_now"
        req = TriggerRequest(
            job_name=dec.job_name,
            auto_shutdown=False,
            source="hub_online_approved",
            tasks=dec.tasks,
            force=dec.force,
            skip_idle_wait=skip_idle,
        )
        resp = self.transport.trigger(req)
        mode_desc = "立即执行（不关机）" if skip_idle else "等空闲后执行（不关机）"
        msg = (
            f"已触发任务 [{dec.job_name}]：{mode_desc}"
            + (f"（session={resp.session_id}）" if resp.session_id else "")
            if resp.ok
            else f"触发 PC 执行失败: {resp.message}"
        )
        with self._lock:
            if decision_id in self._decisions:
                self._decisions[decision_id].result_message = msg
                self._save_state_unlocked()
        if resp.ok:
            hlog.info(f"[hub] 决策 {decision_id}: {msg}")
        else:
            hlog.error(f"[hub] 决策 {decision_id}: {msg}")
        return resp.ok, msg

    # ── 延迟重试队列 ──────────────────────────────────────────────────────────

    def _enqueue_retry(self, job_name: str, retry_count: int) -> datetime:
        delay_min = max(1, self.config.online_policy.retry_interval_minutes)
        run_at = self.now() + timedelta(minutes=delay_min)
        with self._lock:
            self._retries.append(
                DelayedRetry(
                    job_name=job_name,
                    run_at=run_at.isoformat(),
                    retry_count=retry_count,
                )
            )
            self._save_state_unlocked()
        return run_at

    # ── 核心调度流：探测 → 在线冲突策略 或 离线 WOL 唤醒 → 触发 ──────────────

    def _wait_pc_ready(self) -> bool:
        timeout = max(10, self.config.pc.wake_timeout_seconds)
        poll = max(1, self.config.pc.wake_poll_seconds)
        deadline = time.monotonic() + timeout
        attempt = 0
        while time.monotonic() < deadline:
            attempt += 1
            if self.transport.check_ready():
                hlog.info(f"[hub] PC 已就绪（第 {attempt} 次轮询）")
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._sleep(min(poll, remaining))
        return False

    def _finish_wol_and_trigger(self, job: JobConfig) -> dict[str, Any]:
        hlog.info(
            f"[hub] 等待 PC 唤醒就绪（最长 {self.config.pc.wake_timeout_seconds}s，"
            f"每 {self.config.pc.wake_poll_seconds}s 探测一次）..."
        )
        if not self._wait_pc_ready():
            msg = (
                f"已向 {self.config.pc.mac} 发送 WOL 魔术包，但等待 "
                f"{self.config.pc.wake_timeout_seconds}s 后 PC 仍未就绪。"
                "请检查网线/BIOS WOL/Windows 自动登录，必要时通过智能插座硬重启。"
            )
            hlog.error(f"[hub] {msg}")
            self.notifier.send_alert(f"⚠️ WOL 唤醒 PC 超时 [{job.name}]", msg, level="error")
            return {"status": "wake_timeout", "message": msg}

        resp = self.transport.trigger(
            TriggerRequest(
                job_name=job.name,
                auto_shutdown=True,
                source="hub_wol",
                tasks=job.tasks,
                force=job.force,
                skip_idle_wait=False,
            )
        )
        if not resp.ok:
            self.notifier.send_alert(
                f"⚠️ 唤醒后触发 PC 执行失败 [{job.name}]",
                f"PC 已被 WOL 唤醒，但远程触发失败：{resp.message}\n请检查 PC 端日志与鉴权配置。",
                level="error",
            )
        return self._format_trigger_outcome(job.name, resp, auto_shutdown=True)

    def dispatch_job(
        self,
        job_name: str,
        *,
        allow_online_run: bool = False,
        skip_idle_wait: bool = False,
        retry_count: int = 0,
        background_wol: bool = False,
    ) -> dict[str, Any]:
        job = self.get_job(job_name)
        if job is None:
            return {"status": "error", "message": f"未知任务计划: {job_name}"}

        hlog.info(f"[hub] 开始调度计划 [{job.name}] (retry={retry_count})")
        probe = self._probe_fn(self.config.pc)
        hlog.info(
            f"[hub] 在线探测结果: online={probe.online}, agent_ready={probe.agent_ready}, "
            f"method={probe.method}, idle={probe.idle_seconds}, busy={probe.busy}"
        )

        # 分支 1：PC 已在线
        if probe.online:
            if probe.busy:
                msg = f"PC 当前已有 AutoGame 会话运行中，跳过重复触发 [{job.name}]"
                hlog.info(f"[hub] {msg}")
                return {"status": "busy", "message": msg}

            if allow_online_run:
                resp = self.transport.trigger(
                    TriggerRequest(
                        job_name=job.name,
                        auto_shutdown=False,
                        source="hub_online_approved",
                        tasks=job.tasks,
                        force=job.force,
                        skip_idle_wait=skip_idle_wait,
                    )
                )
                return self._format_trigger_outcome(job.name, resp, auto_shutdown=False)

            mode = job.on_online_mode or self.config.online_policy.mode
            if mode == "ask":
                dec = self._create_online_decision(job, probe, retry_count=retry_count)
                self._notify_online_ask(dec, probe)
                return {
                    "status": "awaiting_confirmation",
                    "decision_id": dec.decision_id,
                    "confirm_url": self._format_confirm_url(dec),
                    "message": "PC 当前在线，已创建确认请求（可在控制台或通知链接中选择是否执行）",
                }

            if mode == "run_when_idle":
                resp = self.transport.trigger(
                    TriggerRequest(
                        job_name=job.name,
                        auto_shutdown=False,
                        source="hub_online",
                        tasks=job.tasks,
                        force=job.force,
                        skip_idle_wait=False,
                    )
                )
                return self._format_trigger_outcome(job.name, resp, auto_shutdown=False)

            if mode == "notify_and_retry":
                max_retries = self.config.online_policy.max_retries
                if retry_count < max_retries:
                    next_time = self._enqueue_retry(job.name, retry_count + 1)
                    self.notifier.send_alert(
                        f"🖥️ 电脑在线，延迟重试 [{job.name}]",
                        (
                            f"检测到电脑 **{self.config.pc.name}** 当前在线，未强行夺权。\n"
                            f"将在 {next_time.strftime('%H:%M')} 进行第 {retry_count + 1}/{max_retries} 次重试。"
                        ),
                        level="info",
                    )
                    return {
                        "status": "delayed_retry",
                        "next_retry_at": next_time.isoformat(),
                        "retry_count": retry_count + 1,
                    }
                self.notifier.send_alert(
                    f"⏭️ 任务跳过 [{job.name}]（电脑持续在线）",
                    f"已达最大重试次数 ({max_retries})，电脑仍在线，跳过本次计划。",
                    level="info",
                )
                return {"status": "skipped_max_retries", "message": "已达最大重试次数"}

            # notify_only
            self.notifier.send_alert(
                f"🖥️ 电脑在线，本次跳过 [{job.name}]",
                f"检测到电脑 **{self.config.pc.name}** 当前在线（{probe.detail}），已跳过本次计划。",
                level="info",
            )
            return {"status": "skipped_online", "message": "PC 在线，仅通知并跳过"}

        # 分支 2：PC 离线 → WOL 唤醒 → 等待就绪 → 携带 auto_shutdown=True 触发
        if not self.config.pc.mac:
            msg = "PC 离线但未配置 pc.mac，无法发送 WOL 魔术包"
            hlog.error(f"[hub] {msg}")
            self.notifier.send_alert("⚠️ AutoGame WOL 失败", msg, level="error")
            return {"status": "error", "message": msg}

        try:
            self._wol_fn(
                self.config.pc.mac,
                broadcast=self.config.pc.broadcast,
                port=self.config.pc.wol_port,
                count=self.config.pc.wol_packets,
            )
        except Exception as e:
            msg = f"发送 WOL 魔术包异常: {e}"
            hlog.error(f"[hub] {msg}")
            self.notifier.send_alert("⚠️ AutoGame WOL 发送异常", msg, level="error")
            return {"status": "error", "message": msg}

        if background_wol:
            worker = threading.Thread(
                target=self._finish_wol_and_trigger,
                args=(job,),
                daemon=True,
                name=f"hub-wol-{job.name}",
            )
            worker.start()
            return {
                "status": "waking",
                "job_name": job.name,
                "auto_shutdown": True,
                "message": f"已向 {self.config.pc.mac} 发送 WOL 魔术包，正在后台等待 PC 就绪并触发执行",
            }

        return self._finish_wol_and_trigger(job)

    def wake_pc(self) -> tuple[bool, str]:
        """Manually send WOL magic packet to target PC without scheduling a task."""
        if not self.config.pc.mac:
            return False, "未配置 pc.mac，无法发送 WOL 魔术包"
        try:
            self._wol_fn(
                self.config.pc.mac,
                broadcast=self.config.pc.broadcast,
                port=self.config.pc.wol_port,
                count=self.config.pc.wol_packets,
            )
            return True, f"已向 {self.config.pc.name} ({self.config.pc.mac}) 发送 WOL 唤醒包"
        except Exception as e:
            return False, f"发送 WOL 失败: {e}"

    def cancel_active_on_pc(self) -> tuple[bool, str]:
        """Cancel active session on PC and attempt shutdown /a."""
        resp = self.transport.cancel()
        return resp.ok, resp.message

    def overview(self) -> dict[str, Any]:
        """Snapshot used by the Hub Web Console."""
        probe = self._probe_fn(self.config.pc)
        all_decisions = self.list_decisions(only_pending=False)
        pending = [d for d in all_decisions if d.get("status") == "pending"]
        recent = [d for d in all_decisions if d.get("status") != "pending"][:15]
        with self._lock:
            last_fired = dict(self._last_fired_minute)
            retries = [asdict(r) for r in self._retries]

        return {
            "status": "ok",
            "server_time": self.now().strftime("%Y-%m-%d %H:%M:%S"),
            "timezone": self.config.timezone,
            "pc": {
                "name": self.config.pc.name,
                "ip": self.config.pc.ip,
                "mac": self.config.pc.mac,
                "transport": self.config.pc.transport,
                "online": probe.online,
                "agent_ready": probe.agent_ready,
                "method": probe.method,
                "idle_seconds": probe.idle_seconds,
                "busy": probe.busy,
                "detail": probe.detail,
            },
            "online_policy": {
                "mode": self.config.online_policy.mode,
                "confirm_timeout_minutes": self.config.online_policy.confirm_timeout_minutes,
                "on_confirm_timeout": self.config.online_policy.on_confirm_timeout,
                "retry_interval_minutes": self.config.online_policy.retry_interval_minutes,
                "max_retries": self.config.online_policy.max_retries,
            },
            "jobs": [
                {
                    "name": j.name,
                    "cron": j.cron,
                    "enabled": j.enabled,
                    "tasks": j.tasks,
                    "force": j.force,
                    "on_online_mode": j.on_online_mode or self.config.online_policy.mode,
                    "last_fired": last_fired.get(j.name, ""),
                }
                for j in self.config.jobs
            ],
            "pending_decisions": pending,
            "recent_decisions": recent,
            "pending_retries": retries,
        }

    def _format_trigger_outcome(
        self,
        job_name: str,
        resp: TriggerResponse,
        *,
        auto_shutdown: bool,
    ) -> dict[str, Any]:
        if resp.ok:
            hlog.info(
                f"[hub] 已成功触发 [{job_name}] | auto_shutdown={auto_shutdown} | "
                f"session={resp.session_id} | msg={resp.message}"
            )
        else:
            hlog.error(f"[hub] 触发 [{job_name}] 失败: {resp.message}")
        return {
            "status": "triggered" if resp.ok else "trigger_failed",
            "job_name": job_name,
            "auto_shutdown": auto_shutdown,
            "session_id": resp.session_id,
            "message": resp.message,
        }

    # ── 定时循环单步 Tick（Cron + 决策超时 + 延迟重试）─────────────────────────

    def tick(self, *, async_dispatch: bool = True) -> list[str]:
        """Evaluate cron jobs, decision timeouts, and delayed retries for current minute."""
        now = self.now()
        minute_key = now.strftime("%Y-%m-%d %H:%M")
        triggered_jobs: list[tuple[str, int]] = []

        with self._lock:
            changed = False

            # 1. 处理过期的待确认决策
            for dec in self._decisions.values():
                if dec.status == "pending" and self._is_expired(dec):
                    dec.status = "expired"
                    dec.resolved_at = now.isoformat()
                    if (
                        self.config.online_policy.on_confirm_timeout == "retry"
                        and dec.retry_count < self.config.online_policy.max_retries
                    ):
                        dec.result_message = "确认超时，转入延迟重试"
                        self._retries.append(
                            DelayedRetry(
                                job_name=dec.job_name,
                                run_at=now.isoformat(),
                                retry_count=dec.retry_count + 1,
                            )
                        )
                    else:
                        dec.result_message = "确认超时，已自动跳过"
                    hlog.info(f"[hub] 决策 {dec.decision_id} ({dec.job_name}) {dec.result_message}")
                    changed = True

            # 2. 提取到期的延迟重试
            remaining_retries: list[DelayedRetry] = []
            for retry in self._retries:
                try:
                    due = datetime.fromisoformat(retry.run_at)
                except ValueError:
                    due = now
                if now >= due:
                    triggered_jobs.append((retry.job_name, retry.retry_count))
                    changed = True
                else:
                    remaining_retries.append(retry)
            self._retries = remaining_retries

            # 3. 匹配 Cron 计划（每分钟每任务最多触发一次）
            for job in self.config.jobs:
                if not job.enabled:
                    continue
                matcher = self._matchers.get(job.name)
                if matcher is None:
                    continue
                if self._last_fired_minute.get(job.name) == minute_key:
                    continue
                if matcher.matches(now):
                    self._last_fired_minute[job.name] = minute_key
                    triggered_jobs.append((job.name, 0))
                    changed = True

            if changed:
                self._save_state_unlocked()

        dispatched_names: list[str] = []
        for job_name, retry_count in triggered_jobs:
            dispatched_names.append(job_name)
            if async_dispatch:
                t = threading.Thread(
                    target=self.dispatch_job,
                    kwargs={"job_name": job_name, "retry_count": retry_count},
                    daemon=True,
                    name=f"hub-dispatch-{job_name}",
                )
                t.start()
            else:
                self.dispatch_job(job_name, retry_count=retry_count)
        return dispatched_names
