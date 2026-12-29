import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy import or_, select

from .. import audit, catalog, qwen_provider
from ..config import CONSENT_VERSION, id_photo_ready, studio_status
from ..db import paginate
from ..models import files, templates, users
from . import Page, PageSize, not_found
from .auth import admin_id, user_id

router = APIRouter(prefix="/templates")


async def gpu_health(request):
    settings = request.app.state.settings
    if not settings.worker_token:
        return {"status": "unconfigured", "model_loaded": False}
    try:
        result = await request.app.state.client.get(
            settings.gpu_url + "/internal/health",
            headers={"Authorization": "Bearer " + settings.worker_token},
            timeout=2.0,
        )
        result.raise_for_status()
    except httpx.HTTPError:
        return {"status": "unavailable", "model_loaded": False}
    return result.json()


@router.get(
    "",
    responses={403: {"description": "FORBIDDEN，只有管理员可使用 include_unavailable=true"}},
)
async def listing(
    request: Request,
    type: str | None = None,
    include_unavailable: bool = False,
    page: Page = 1,
    page_size: PageSize = 20,
    uid: str = Depends(user_id),
):
    """默认只列出已上架模板。管理员可用 include_unavailable=true 包含已下架模板。

    preview_url 为参考图的相对路径，没有参考图时为 null。预览请求需携带登录 Cookie。
    """
    settings = request.app.state.settings
    query = select(templates, catalog.latest()).order_by(templates.c.created_at, templates.c.id)
    if include_unavailable:
        admin_id(request)
        query = query.order_by(None).order_by(templates.c.created_at.desc(), templates.c.id.desc())
    else:
        query = query.where(templates.c.available.is_(True))
    if type is not None:
        query = query.where(templates.c.type == type)
    with request.app.state.engine.connect() as conn:
        result = paginate(conn, query, page, page_size)
        switches = {
            "virtual_tryon": audit.tryon_enabled(conn),
            "portrait": settings.portrait_enabled(),
        }
    result["items"] = [catalog.public(item) for item in result["items"]]
    gpu = await gpu_health(request)
    caps = {
        "id_photo": {"available": id_photo_ready(), "execution": "local", "studio": studio_status()},
        "virtual_tryon": {"available": gpu["status"] == "ok", "execution": "local"},
        "portrait": {
            "available": bool(
                settings.api_host
                and settings.api_key
                and settings.job_budget > 0
                and settings.daily_budget > 0
            ),
            "execution": "cloud",
            "provider": "bailian",
            "model": settings.model,
            "input_microyuan": qwen_provider.estimate_portrait_microyuan(1, 0),
            "output_microyuan": qwen_provider.estimate_portrait_microyuan(0, 1),
            "consent_version": CONSENT_VERSION,
        },
    }
    for kind in settings.mock_types:
        caps[kind] = {
            "available": True,
            "execution": "local",
            "mock": True,
        }
    for kind, enabled in switches.items():
        caps[kind]["enabled"] = enabled
        caps[kind]["available"] &= enabled
    return dict(result, capabilities=caps)


@router.get(
    "/{tid}/file",
    response_class=FileResponse,
    responses={
        200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}},
        404: {"description": "模板不存在、不可见或没有参考图"},
    },
)
def preview(tid: str, request: Request, uid: str = Depends(user_id)):
    """登录用户可预览已上架模板。下架模板仅管理员可预览，其他用户收到 404。"""
    is_admin = select(users.c.is_admin).where(users.c.id == uid).scalar_subquery()
    query = (
        select(files.c.path, files.c.mime_type)
        .join(templates, templates.c.asset_file_id == files.c.id)
        .where(
            templates.c.id == tid, files.c.user_id.is_(None), or_(templates.c.available, is_admin)
        )
    )
    with request.app.state.engine.connect() as conn:
        file = conn.execute(query).one_or_none()
    if file is None:
        raise not_found()
    return FileResponse(
        request.app.state.settings.data / file.path,
        media_type=file.mime_type,
        headers={"Cache-Control": "private, no-store"},
    )
