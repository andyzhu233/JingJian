from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from .. import audit
from ..db import paginate, write
from ..models import api_usage, jobs
from . import Page, PageSize, not_found
from .auth import admin_id
from .templates import gpu_health

router = APIRouter(prefix="/admin", dependencies=[Depends(admin_id)])
audit.bind(router, admin_id)


class Availability(BaseModel):
    available: bool


class Switch(BaseModel):
    enabled: bool


@router.patch("/templates/{template_id}/availability")
def availability(
    template_id: str, body: Availability, request: Request, actor: str = Depends(admin_id)
):
    with write(request.app.state.engine) as conn:
        if not audit.availability(conn, actor, template_id, body.available):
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
def portrait_switch(body: Switch, request: Request, actor: str = Depends(admin_id)):
    audit.switch(request.app.state.engine, request.app.state.settings, actor, body.enabled)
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
# JJ-A04-v1 024b69266163d2f1036cc47079c5c18a52426f21 4c4fa0c1c662c6c334edb00b7208de4655e3e5942a45081125db567b348abfc9
