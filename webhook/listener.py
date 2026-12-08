import asyncio
import hmac
import re
from typing import TYPE_CHECKING

from fastapi import Body, FastAPI, Header, HTTPException, Request

from core.logger import mlog
from core.notify import notify_wrapper, report

if TYPE_CHECKING:
    from core.scheduler import Scheduler


def _refine_maa_message(payload: dict) -> str:
    """清洗 MAA 推送的日志内容，减少冗余信息。"""
    content = payload.get("content", payload.get("msg", ""))

    content = content.replace("[TraceLogBrush]", " ")

    content = re.sub(
        r'^.*?Resource Time:\s*\n\d{4}/\d{1,2}/\d{1,2} \d{2}:\d{2}:\d{2}\s*\n',
        "",
        content,
        flags=re.DOTALL,
    )

    facilities = re.findall(r'(\[\d{2}:\d{2}:\d{2}\])当前设施:', content)
    if facilities:
        start_ts = facilities[0]
        end_ts = facilities[-1]
        summary = f"{start_ts} - {end_ts}查看当前设备...\n"
        content = re.sub(
            r'\[\d{2}:\d{2}:\d{2}\]当前设施:.*\[\d{2}:\d{2}:\d{2}\]当前设施:.*?\n',
            summary,
            content,
            flags=re.DOTALL,
        )

    end_keyword = "任务已全部完成！"
    end_pos = content.find(end_keyword)
    if end_pos != -1:
        content = content[: end_pos + len(end_keyword)]

    title = payload.get("title", "明日方舟任务报告")
    return notify_wrapper(content=content, title=title)


def _verify_bearer(expected_token: str, authorization: str | None) -> None:
    if not expected_token:
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少 Bearer Token")
    provided = authorization[len("Bearer ") :].strip()
    if not hmac.compare_digest(provided, expected_token):
        raise HTTPException(status_code=403, detail="Token 校验失败")


def create_app(scheduler: "Scheduler") -> FastAPI:
    app = FastAPI(title="AutoGame Webhook")

    @app.get("/health")
    async def health():
        return {"status": "ok", **scheduler.status_snapshot()}

    @app.post("/trigger")
    async def trigger(
        payload: dict = Body(...),
        authorization: str | None = Header(default=None),
    ):
        """通用任务触发接口。
        请求体: {"trigger": "<task_name>", "force": true}
        """
        _verify_bearer(scheduler.config.system.webhook_api_token, authorization)
        task_name = payload.get("trigger", "")
        force = bool(payload.get("force", False))

        if not task_name:
            return {"status": "error", "message": "缺少 trigger 字段"}

        if task_name not in scheduler.config.tasks:
            return {"status": "error", "message": f"未知任务: {task_name}"}

        mlog.info(f"Webhook 触发任务: {task_name} (force={force})")
        asyncio.create_task(scheduler.run_task(task_name, force=force))
        return {"status": "accepted", "task": task_name}

    @app.post("/done")
    async def done(
        payload: dict = Body(...),
        authorization: str | None = Header(default=None),
    ):
        """通用任务完成/异常回调接口。
        请求体: {"task": "<name>", "status": "ok"|"failed"|"manual_update", "message": "..."}
        """
        _verify_bearer(scheduler.config.system.webhook_api_token, authorization)
        task_name = str(payload.get("task", "")).strip()
        if not task_name:
            return {"status": "error", "message": "缺少 task 字段"}

        status = str(payload.get("status", "ok")).strip().lower()
        message = str(payload.get("message", "")).strip()
        if message:
            report(notify_wrapper(message, title=f"任务回调: {task_name}"))

        if status in ("failed", "error"):
            scheduler.mark_done(
                task_name,
                success=False,
                reason=message or f"任务 [{task_name}] 回调报告失败",
            )
        elif status in ("manual_update", "update_required"):
            scheduler.mark_done(
                task_name,
                success=False,
                reason=message or f"任务 [{task_name}] 需要手动更新",
                manual_update=True,
            )
        else:
            verdict, kw = scheduler.inspect_callback_text(message)
            if verdict == "ok":
                scheduler.mark_done(task_name, success=True)
            else:
                scheduler.mark_done(
                    task_name,
                    success=False,
                    reason=f"任务 [{task_name}] 回调命中关键字 '{kw}'",
                    manual_update=(verdict == "manual_update"),
                )
        return {"status": "ok", "task": task_name}

    @app.api_route("/maa", methods=["GET", "POST"])
    async def maa(request: Request, payload: dict | None = Body(None)):
        """MAA / 终末地回调接口。
        POST /maa  → MAA 明日方舟任务完成回调，标记 maa 任务完成
        GET  /maa  → 终末地任务完成回调，标记 maaend 任务完成
        """
        if request.method == "GET":
            params = dict(request.query_params)
            log_msg = params.get("msg", "无")
            report(notify_wrapper(log_msg, title="终末地自动化任务"))
            verdict, kw = scheduler.inspect_callback_text(log_msg)
            if verdict == "ok":
                scheduler.mark_done("maaend", success=True)
            else:
                scheduler.mark_done(
                    "maaend",
                    success=False,
                    reason=f"终末地回调命中异常/更新关键字 '{kw}': {log_msg[:200]}",
                    manual_update=(verdict == "manual_update"),
                )
            return {"status": "ok"}

        if request.method == "POST" and payload:
            raw_text = str(payload.get("content", payload.get("msg", "")))
            report(_refine_maa_message(payload))
            verdict, kw = scheduler.inspect_callback_text(raw_text)
            if verdict == "ok":
                scheduler.mark_done("maa", success=True)
            else:
                scheduler.mark_done(
                    "maa",
                    success=False,
                    reason=f"MAA 回调命中异常/更新关键字 '{kw}'",
                    manual_update=(verdict == "manual_update"),
                )
            return {"status": "ok"}

        return {"status": "fail"}

    return app
