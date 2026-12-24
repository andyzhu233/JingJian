from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from ..db import paginate, write
from ..models import api_usage, jobs, templates, users, sessions, utc
from . import Page, PageSize, not_found, problem
from .auth import admin_id
from .templates import gpu_health

router = APIRouter(prefix="/admin", dependencies=[Depends(admin_id)])


class Availability(BaseModel):
    available: bool


class Switch(BaseModel):
    enabled: bool


@router.patch("/templates/{template_id}/availability")
def availability(template_id: str, body: Availability, request: Request):
    with write(request.app.state.engine) as conn:
        if not conn.execute(
            templates.update().where(templates.c.id == template_id).values(available=body.available)
        ).rowcount:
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
            conn, select(api_usage).order_by(api_usage.c.created_at.desc(), api_usage.c.id), page, page_size
        )
        totals = conn.execute(
            select(
                func.coalesce(func.sum(api_usage.c.reserved_microyuan), 0),
                func.coalesce(func.sum(api_usage.c.settled_microyuan), 0),
            )
        ).one()
    return dict(result, reserved_microyuan=totals[0], settled_microyuan=totals[1])


@router.put("/portrait-switch")
def portrait_switch(body: Switch, request: Request):
    with write(request.app.state.engine):
        request.app.state.settings.set_portrait_enabled(body.enabled)
    return body


@router.get("/health")
async def health(request: Request):
    settings = request.app.state.settings
    try:
        with request.app.state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        sqlite = "ok"
    except SQLAlchemyError:
        sqlite = "unavailable"
    return {
        "backend": {"status": "ok", "scheduler_running": not request.app.state.dispatch.done()},
        "sqlite": {"status": sqlite},
        "gpu_worker": await gpu_health(request),
        "portrait": {
            "enabled": settings.portrait_enabled(),
            "configured": bool(settings.api_host and settings.api_key),
            "model": settings.model,
        },
    }


@router.get("/users")
def user_list(request: Request, page: Page = 1, page_size: PageSize = 20):
    with request.app.state.engine.connect() as conn:
        return paginate(conn, select(
            users.c.id, users.c.username, users.c.nickname, users.c.disabled, users.c.is_admin
        ).order_by(users.c.created_at.desc(), users.c.id), page, page_size)


@router.put("/users/{uid}/enabled")
def set_user_enabled(uid: str, body: Switch, request: Request):
    with write(request.app.state.engine) as conn:
        if not conn.execute(users.update().where(
            users.c.id == uid, users.c.is_admin.is_(False)
        ).values(disabled=not body.enabled)).rowcount:
            raise problem(403, "PROTECTED", "只能管理普通用户")
        if not body.enabled:
            conn.execute(sessions.delete().where(sessions.c.user_id == uid))
    return body


@router.get("/jobs")
def job_list(request: Request, page: Page = 1, page_size: PageSize = 20):
    query = select(
        jobs.c.id, users.c.username, jobs.c.type, jobs.c.status, jobs.c.created_at,
        jobs.c.step, jobs.c.sample_step
    ).join(users).where(jobs.c.deleted_at.is_(None)).order_by(jobs.c.created_at.desc(), jobs.c.id)
    with request.app.state.engine.connect() as conn:
        return paginate(conn, query, page, page_size)


@router.post("/jobs/{jid}/cancel")
def cancel_queued(jid: str, request: Request):
    with write(request.app.state.engine) as conn:
        changed = conn.execute(jobs.update().where(
            jobs.c.id == jid, jobs.c.status == "queued", jobs.c.deleted_at.is_(None)
        ).values(status="cancelled", step="cancelled", updated_at=utc()))
        if not changed.rowcount:
            raise problem(409, "NOT_QUEUED", "任务已离开队列，请刷新")
        conn.execute(api_usage.update().where(api_usage.c.job_id == jid).values(
            reserved_microyuan=0, state="released"
        ))
    return {"status": "cancelled"}
