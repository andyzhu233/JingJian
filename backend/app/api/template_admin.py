"""Administrator-only template authoring. Never accept file paths or user asset IDs."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
)
from sqlalchemy import select

from .. import catalog
from ..db import write
from ..models import files
from ..storage import store_upload, unlink_files
from . import Page, PageSize, not_found, problem
from .auth import admin_id
from .jobs import IDParams, PortraitParams, TryOnParams

router = APIRouter(prefix="/templates")


class TemplateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    type: Literal["id_photo", "portrait_style", "garment"]
    params: dict
    expected_version: int | None = Field(default=None, ge=1)
    remove_image: StrictBool = False


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)


def validate(spec):
    try:
        draft = TemplateSpec.model_validate_json(spec)
        schema = {"id_photo": IDParams, "portrait_style": PortraitParams, "garment": TryOnParams}[
            draft.type
        ]
        params = schema.model_validate(draft.params)
    except ValidationError as exc:
        field = ".".join(str(value) for value in exc.errors()[0]["loc"])
        raise problem(422, "INVALID_TEMPLATE", "请检查模板名称、类型和参数", field) from exc
    if draft.type == "portrait_style":
        if not params.prompt.strip():
            raise problem(422, "EMPTY_PROMPT", "请填写写真提示词")
        w, h = map(int, params.size.split("*"))
        if not (512**2 <= w * h <= 2048**2 and max(w, h) <= 8 * min(w, h)):
            raise problem(422, "INVALID_SIZE", "写真分辨率超出模型范围")
    if draft.type == "id_photo" and params.width * params.height > 40_000_000:
        raise problem(422, "INVALID_SIZE", "证件照不能超过 4000 万像素")
    return draft, params.model_dump(exclude_unset=True)


def save(request, actor, spec, image, tid=None):
    draft, values = validate(spec)
    if (tid is None) != (draft.expected_version is None):
        raise problem(422, "INVALID_VERSION", "编辑须提交当前版本，新建无需版本号")
    if image is not None and draft.remove_image:
        raise problem(422, "IMAGE_CONFLICT", "不能同时上传和移除参考图")
    root = request.app.state.settings.data
    asset = store_upload(image.file, root, None) if image is not None else None
    try:
        with write(request.app.state.engine) as conn:
            return catalog.save(
                conn,
                actor,
                draft.type,
                draft.name,
                values,
                tid=tid,
                expected=draft.expected_version,
                image=asset,
                drop_image=draft.remove_image,
            )
    except Exception:
        if asset:
            unlink_files(root, [asset["path"]])
        raise


@router.post("", status_code=201)
def new_template(
    request: Request,
    spec: Annotated[str, Form(description="JSON 格式的 name、type、params")],
    image: UploadFile | None = None,
    actor: str = Depends(admin_id),
):
    """创建下架的模板草稿。参考图只接受实际上传的 JPG、PNG 或 WebP。"""
    return save(request, actor, spec, image)


@router.put("/{tid}")
def edit_template(
    tid: str,
    request: Request,
    spec: Annotated[str, Form(description="JSON 格式，包含 expected_version")],
    image: UploadFile | None = None,
    actor: str = Depends(admin_id),
):
    """按当前版本编辑，保留历史记录及原上下架状态。"""
    return save(request, actor, spec, image, tid)


@router.get("/{tid}/versions")
def versions(tid: str, request: Request, page: Page = 1, page_size: PageSize = 10):
    with request.app.state.engine.connect() as conn:
        conn.exec_driver_sql("BEGIN")
        return catalog.history(conn, tid, page, page_size)


@router.get("/{tid}/versions/{version}/file", response_class=FileResponse)
def version_preview(tid: str, version: int, request: Request):
    with request.app.state.engine.connect() as conn:
        snapshot = catalog.version_row(conn, tid, version)
        rec = conn.execute(
            select(files.c.path, files.c.mime_type).where(
                files.c.id == snapshot["asset_file_id"], files.c.user_id.is_(None)
            )
        ).first()
        if not rec:
            raise not_found()
    return FileResponse(
        request.app.state.settings.data / rec.path,
        media_type=rec.mime_type,
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/{tid}/versions/{version}/restore")
def restore(
    tid: str, version: int, body: RestoreRequest, request: Request, actor: str = Depends(admin_id)
):
    """将旧版另存为新版本。现有任务、版本记录和上架状态均保持不变。"""
    with write(request.app.state.engine) as conn:
        prior = catalog.version_row(conn, tid, version)
        catalog.assert_version(catalog.read(conn, tid), body.expected_version)
        if version == body.expected_version:
            raise problem(409, "ALREADY_CURRENT", "已经是当前版本")
        return catalog.save(
            conn,
            actor,
            prior["type"],
            prior["name"],
            prior["params"],
            tid=tid,
            expected=body.expected_version,
            restored=prior,
        )
