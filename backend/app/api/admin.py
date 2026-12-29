from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from .. import accounts, audit, catalog, management, retention
from ..config import ROOT, id_photo_ready, studio_status
from ..db import paginate, write
from ..models import api_usage, jobs, sessions, users, utc
from ..storage import drop_inputs, release_files
from . import Page, PageSize, not_found, problem
from .auth import admin_id
from .template_admin import router as template_admin_router
from .templates import gpu_health


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/admin", dependencies=[Depends(admin_id), Depends(private_response)])
audit.bind(router, admin_id)
router.include_router(template_admin_router)


class Availability(BaseModel):
    available: StrictBool
    expected_version: int | None = Field(default=None, ge=1)


class Switch(BaseModel):
    enabled: StrictBool


class CleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Literal["expired-only"]


@router.get("/overview")
def overview(request: Request):
    """汇总有效照片、文件占用、最近七天的真实制作量与清理状态。"""
    with request.app.state.engine.connect() as conn:
        conn.exec_driver_sql("BEGIN")
        return management.overview(conn, auto_running=not request.app.state.cleanup_task.done())


@router.get("/performance", response_class=FileResponse)
def performance():
    """打开随版本发布的脱敏并发测试报告。查看不会在用户库运行压力测试。"""
    document = ROOT / "docs" / "n01" / "report.html"
    if not document.is_file():
        raise not_found()
    return FileResponse(
        document,
        media_type="text/html",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
        },
    )


@router.get("/cleanup/runs")
def cleanup_runs(request: Request, page: Page = 1, page_size: PageSize = 20):
    """按执行顺序倒序列出清理结果，不返回文件信息。"""
    with request.app.state.engine.connect() as conn:
        conn.exec_driver_sql("BEGIN")
        return management.runs(conn, page, page_size)


@router.post("/cleanup/run", responses={409: {"description": "已有清理任务正在执行"}})
def run_cleanup(body: CleanupRequest, request: Request, actor: str = Depends(admin_id)):
    """按服务端时间执行同一套到期与撤销清理，不接受文件名、指定用户或自定义时间。"""
    result = request.app.state.cleanup_runner.run("manual", actor)
    if result is None:
        raise problem(409, "CLEANUP_BUSY", "正在清理，请稍后刷新记录")
    return result


@router.put("/tryon-switch")
def tryon_switch(body: Switch, request: Request, actor: str = Depends(admin_id)):
    """控制新提交的试穿任务，保留已受理任务。"""
    with write(request.app.state.engine) as conn:
        audit.switch_tryon(conn, actor, body.enabled)
    return body


@router.patch("/templates/{template_id}/availability")
def availability(
    template_id: str,
    body: Availability,
    request: Request,
    actor: str = Depends(admin_id),
):
    with write(request.app.state.engine) as conn:
        item = catalog.read(conn, template_id)
        catalog.assert_version(item, body.expected_version)
        if not audit.availability(
            conn, actor, template_id, body.available, name=item["name"], revision=item["version"]
        ):
            raise not_found()
    return {"id": template_id, "available": body.available}


@router.get("/jobs/failed")
def failed(request: Request, page: Page = 1, page_size: PageSize = 20):
    with request.app.state.engine.connect() as conn:
        query = (
            select(
                jobs.c.id,
                jobs.c.user_id,
                jobs.c.type,
                jobs.c.status,
                jobs.c.error,
                jobs.c.external_task_id,
                jobs.c.updated_at,
            )
            .where(jobs.c.status.in_(["failed", "unknown"]))
            .order_by(jobs.c.updated_at.desc(), jobs.c.id)
        )
        return paginate(conn, query, page, page_size)


@router.get("/usage")
def usage(request: Request, page: Page = 1, page_size: PageSize = 20):
    with request.app.state.engine.connect() as conn:
        result = paginate(
            conn,
            select(api_usage).order_by(api_usage.c.created_at.desc(), api_usage.c.id),
            page,
            page_size,
        )
        totals = conn.execute(
            select(
                func.coalesce(func.sum(api_usage.c.reserved_microyuan), 0),
                func.coalesce(func.sum(api_usage.c.settled_microyuan), 0),
            )
        ).one()
    return dict(result, reserved_microyuan=totals[0], settled_microyuan=totals[1])


@router.put("/portrait-switch")
def portrait_switch(body: Switch, request: Request, actor: str = Depends(admin_id)):
    audit.switch(request.app.state.engine, request.app.state.settings, actor, body.enabled)
    return body


@router.get("/health")
async def health(request: Request):
    settings = request.app.state.settings
    tryon_enabled = False
    try:
        with request.app.state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            tryon_enabled = audit.tryon_enabled(conn)
        sqlite = "ok"
    except SQLAlchemyError:
        sqlite = "unavailable"
    return {
        "backend": {
            "status": "ok",
            "scheduler_running": not request.app.state.dispatch.done(),
        },
        "sqlite": {"status": sqlite},
        "gpu_worker": await gpu_health(request),
        "id_photo": {
            "ready": id_photo_ready(),
            "studio": studio_status(),
            "mock": "id_photo" in settings.mock_types,
        },
        "tryon": {
            "enabled": tryon_enabled,
            "mock": "virtual_tryon" in settings.mock_types,
        },
        "portrait": {
            "enabled": settings.portrait_enabled(),
            "configured": bool(settings.api_host and settings.api_key),
            "budget_ready": settings.daily_budget > 0 and settings.job_budget > 0,
            "mock": "portrait" in settings.mock_types,
            "model": settings.model,
        },
    }


class EnableUser(Switch):
    # Existing Studio callers may omit this optional audit note.
    reason: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
        | None
    ) = None


@router.get("/users")
def user_list(
    request: Request, page: Page = 1, page_size: PageSize = 20, q: str = Query("", max_length=80)
):
    """保留工作室账号字段，添加用户搜索和用量统计。"""
    with request.app.state.engine.connect() as conn:
        conn.exec_driver_sql("BEGIN")
        return management.directory(conn, q, page, page_size)


@router.put("/users/{uid}/enabled")
def set_user_enabled(uid: str, body: EnableUser, request: Request, actor: str = Depends(admin_id)):
    with write(request.app.state.engine) as conn:
        row = conn.execute(
            select(users.c.username, users.c.disabled).where(
                users.c.id == uid, users.c.is_admin.is_(False)
            )
        ).first()
        if not row or uid == actor:
            raise problem(403, "PROTECTED", "只能管理普通用户")
        was_enabled = not row.disabled
        if was_enabled != body.enabled:
            conn.execute(users.update().where(users.c.id == uid).values(disabled=not body.enabled))
            if not body.enabled:
                conn.execute(sessions.delete().where(sessions.c.user_id == uid))
            accounts.clear_limit(conn, row.username)
            audit.account_status(
                conn, actor, uid, row.username, was_enabled, body.enabled, body.reason
            )
    return {"enabled": body.enabled}


@router.get("/jobs")
def job_list(request: Request, page: Page = 1, page_size: PageSize = 20):
    query = (
        select(
            jobs.c.id,
            users.c.username,
            jobs.c.type,
            jobs.c.status,
            jobs.c.created_at,
            jobs.c.step,
            jobs.c.sample_step,
        )
        .join(users)
        .where(jobs.c.deleted_at.is_(None))
        .order_by(jobs.c.created_at.desc(), jobs.c.id)
    )
    with request.app.state.engine.connect() as conn:
        return paginate(conn, query, page, page_size)


@router.post("/jobs/{jid}/cancel")
def cancel_queued(jid: str, request: Request, actor: str = Depends(admin_id)):
    with write(request.app.state.engine) as conn:
        changed = conn.execute(
            jobs.update()
            .where(jobs.c.id == jid, jobs.c.status == "queued", jobs.c.deleted_at.is_(None))
            .values(status="cancelled", step="cancelled", updated_at=utc())
        )
        if not changed.rowcount:
            raise problem(409, "NOT_QUEUED", "任务已离开队列，请刷新")
        conn.execute(
            api_usage.update()
            .where(api_usage.c.job_id == jid)
            .values(reserved_microyuan=0, state="released")
        )
        tickets = release_files(conn, drop_inputs(conn, jid))
        audit.job_cancelled(conn, actor, jid)
    retention.drain(request.app.state.engine, request.app.state.settings.data, tickets)
    return {"status": "cancelled"}
