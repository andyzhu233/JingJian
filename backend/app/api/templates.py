import httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from .. import qwen_provider
from ..config import CONSENT_VERSION, id_photo_ready
from ..db import paginate
from ..models import templates
from . import Page, PageSize
from .auth import user_id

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


@router.get("")
async def listing(
    request: Request,
    type: str | None = None,
    page: Page = 1,
    page_size: PageSize = 20,
    uid: str = Depends(user_id),
):
    settings = request.app.state.settings
    query = select(templates).where(templates.c.available.is_(True)).order_by(templates.c.id)
    if type is not None:
        query = query.where(templates.c.type == type)
    with request.app.state.engine.connect() as conn:
        result = paginate(conn, query, page, page_size)
    gpu = await gpu_health(request)
    caps = {
        "id_photo": {"available": id_photo_ready(), "execution": "local"},
        "virtual_tryon": {"available": gpu["status"] == "ok", "execution": "local"},
        "portrait": {
            "available": bool(
                settings.api_host
                and settings.api_key
                and settings.job_budget > 0
                and settings.daily_budget > 0
                and settings.portrait_enabled()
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
            "available": kind != "portrait" or settings.portrait_enabled(),
            "execution": "local",
            "mock": True,
        }
    return dict(result, capabilities=caps)
