import hashlib
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select

from .. import quality, accounts, audit, catalog, qwen_provider, retention
from ..billing import day_window
from ..config import CONSENT_VERSION, id_photo_ready, studio_status
from ..db import paginate, write
from ..models import api_usage, job_inputs, jobs, photos, templates, utc, uuid, works
from ..storage import read_file, drop_inputs, owned, release_files
from . import Page, PageSize, not_found, problem
from .auth import user_id

router = APIRouter(prefix="/jobs")


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StudioOptions(Params):
    outfit: Literal["original", "tie", "blazer"] = "original"
    lighting_strength: int = Field(default=100, ge=0, le=200)
    zoom: float = Field(default=1, ge=0.65, le=1.8)
    x: float = Field(default=0, ge=-0.5, le=0.5)
    y: float = Field(default=0, ge=-0.5, le=0.5)
    collar_y: float = Field(default=0, ge=-0.2, le=0.2)
    outfit_scale: float = Field(default=1, ge=0.8, le=1.2)


class IDParams(Params):
    studio: StudioOptions | None = None
    width: int = Field(default=295, ge=1, le=8000)
    height: int = Field(default=413, ge=1, le=8000)
    dpi: int = Field(default=300, ge=1, le=1200)
    background: str = Field(default="#438EDB", pattern="^#[0-9A-Fa-f]{6}$")
    max_file_kb: int | None = Field(default=None, gt=0)
    export_transparent: bool = True
    generate_print_layout: bool = False


def validate_studio(params):
    if not (100 <= params["width"] <= 1200 and 100 <= params["height"] <= 1600):
        raise problem(422, "INVALID_PARAMS", "智能构图支持宽 100～1200、高 100～1600 像素")
    if params["export_transparent"]:
        raise problem(422, "INVALID_PARAMS", "智能构图仅输出合成图，透明底请使用标准模式")
    status = studio_status()
    if not status["original"]:
        raise problem(503, "MODEL_UNAVAILABLE", "智能构图模型缺失，请关闭智能构图使用标准模式")
    if not status[params["studio"]["outfit"]]:
        raise problem(503, "MODEL_UNAVAILABLE", "所选正装的模型或素材缺失，请改用原衣")


@router.post("/id-preview")
def id_preview(photo_id: str, body: IDParams, request: Request, uid: str = Depends(user_id)):
    from ..studio_bridge import preview

    params = body.model_dump()
    if not params["studio"]:
        raise problem(422, "INVALID_PARAMS", "请先开启智能构图")
    validate_studio(params)
    source = read_file(request, photos, uid, photo_id)
    quality.check_person(source.body)
    try:
        data, warning = preview(source.body, params)
    except ValueError as exc:
        raise problem(422, "INVALID_PHOTO", str(exc)) from exc
    return Response(data, media_type="image/jpeg", headers={
        "Cache-Control": "private, no-store",
        "X-Framing-Warning": json.dumps(warning, ensure_ascii=True),
    })


class TryOnParams(Params):
    category: Literal["tops"] = "tops"
    garment_photo_type: Literal["flat-lay", "model"] = "flat-lay"
    seed: int = Field(default=42, ge=0, le=2147483647)
    num_timesteps: Literal[30] = 30


class PortraitParams(Params):
    prompt: str = Field(min_length=1, max_length=8000)
    negative_prompt: str = Field(default="", max_length=8000)
    size: str = Field(default="1024*1024", pattern=r"^[1-9]\d{1,4}\*[1-9]\d{1,4}$")
    n: int = Field(default=1, ge=1, le=6)
    seed: int | None = Field(default=None, ge=0, le=2147483647)


class Input(Params):
    role: Literal["person", "garment", "style"]
    photo_id: str


class JobRequest(Params):
    type: Literal["id_photo", "virtual_tryon", "portrait"]
    inputs: list[Input] = Field(
        description=(
            "写真模板带 asset_file_id 时只提交一张 person，服务端自动将模板图作为第二张 style。"
            "其他写真可提交 1–3 张 person 或 style，至少含一张 person。"
            "角色或数量不符时返回 422 INVALID_INPUTS。"
        ),
        json_schema_extra={"minItems": 1, "maxItems": 3},
    )
    params: dict = Field(default_factory=dict)
    template_id: str | None = None
    template_version: int | None = Field(default=None, ge=1)
    consent_version: str | None = None


PUBLIC = [
    jobs.c.id,
    jobs.c.type,
    jobs.c.status,
    jobs.c.step,
    jobs.c.sample_step,
    jobs.c.params,
    jobs.c.template_id,
    catalog.job_version(jobs),
    jobs.c.mock,
    jobs.c.error,
    jobs.c.output_count,
    jobs.c.created_at,
    jobs.c.updated_at,
]


def retry_allowed(conn, jid, uid):
    # A failed download may already have been charged. Never regenerate it here.
    return not conn.scalar(select(api_usage.c.job_id).where(
        api_usage.c.job_id == jid, api_usage.c.user_id == uid, api_usage.c.state != "released"
    ))


def detail(conn, jid, uid):
    row = (
        conn.execute(
            select(*PUBLIC).where(
                jobs.c.id == jid, jobs.c.user_id == uid, jobs.c.deleted_at.is_(None)
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    outputs = [
        dict(w)
        for w in conn.execute(
            select(works.c.id, works.c.kind, works.c.position, retention.expires_at(works))
            .where(works.c.job_id == jid, works.c.user_id == uid, retention.visible(works))
            .order_by(works.c.position)
        ).mappings()
    ]
    requested = row["params"].get("n", 1)
    if row["type"] == "id_photo":
        requested += row["params"]["export_transparent"] + row["params"]["generate_print_layout"]
    warnings = []
    if row["mock"]:
        warnings.append("开发 Mock，仅用于接口联调")
    if (
        row["type"] == "portrait"
        and row["status"] == "succeeded"
        and row["output_count"] < requested
    ):
        warnings.append("可用写真数量少于请求数量")
    started = conn.exec_driver_sql(
        "SELECT started_at FROM jj_job_start WHERE job_id=?", (jid,)
    ).scalar()
    retryable = False
    retry_cost = 0
    if row["status"] == "failed":
        key = conn.scalar(select(jobs.c.idempotency_key).where(jobs.c.id == jid))
        retryable = retry_allowed(conn, jid, uid) and not key.startswith("retry:") and not conn.scalar(
            select(jobs.c.id).where(jobs.c.user_id == uid, jobs.c.idempotency_key == "retry:" + jid)
        )
        if row["type"] == "portrait" and not row["mock"]:
            count = conn.scalar(select(func.count()).select_from(job_inputs).where(job_inputs.c.job_id == jid))
            retry_cost = qwen_provider.estimate_portrait_microyuan(count, requested)
            if not retry_allowed(conn, jid, uid):
                warnings.append("原任务已计费或待核对，请先检查账单，避免重复生成。")
    return dict(row, works=outputs, requested_count=requested, warnings=warnings,
                started_at=started, retryable=retryable, retry_cost=retry_cost)


def trial_balance(conn, uid, day, limit):
    used = conn.exec_driver_sql(
        "SELECT count(*) FROM jj_trial_usage WHERE user_id=? AND day=?", (uid, day)
    ).scalar_one()
    return {"used": used, "limit": limit or None,
            "remaining": max(0, limit-used) if limit else None}


def charge_trial(conn, uid, jid, day, limit):
    # This runs inside the same BEGIN IMMEDIATE as job creation and API reservation.
    if limit and trial_balance(conn, uid, day, limit)["remaining"] == 0:
        raise problem(429, "TRIAL_EXHAUSTED", "今日体验次数已用完，符合条件的失败任务仍可重试一次")
    conn.exec_driver_sql(
        "INSERT INTO jj_trial_usage(root_job_id,user_id,day) VALUES (?,?,?)", (jid, uid, day)
    )


@router.get("/budget")
def budget(request: Request, uid: str = Depends(user_id)):
    cfg = request.app.state.settings
    today, start, end = day_window()
    costs = select(
        func.coalesce(func.sum(api_usage.c.settled_microyuan), 0),
        func.coalesce(func.sum(api_usage.c.reserved_microyuan), 0),
    ).where(api_usage.c.created_at >= start, api_usage.c.created_at < end)
    with request.app.state.engine.connect() as conn:
        # Show the user's numbers and the shared budget at the same instant.
        conn.exec_driver_sql("BEGIN")
        trials = trial_balance(conn, uid, today, cfg.daily_trials)
        spent, reserved = conn.execute(costs).one()
        personal, held = conn.execute(costs.where(api_usage.c.user_id == uid)).one()
    return {
        "day": today,
        "trials": trials,
        "personal": personal,
        "held": held,
        "spent": spent,
        "reserved": reserved,
        "daily": cfg.daily_budget,
        "per_job": cfg.job_budget,
        "remaining": max(0, cfg.daily_budget - spent - reserved),
    }


def reserve(conn, settings, uid, jid, inputs, n, created):
    cost = qwen_provider.estimate_portrait_microyuan(inputs, n)
    _, start, end = day_window(created)
    daily = conn.scalar(
        select(
            func.coalesce(
                func.sum(api_usage.c.reserved_microyuan + api_usage.c.settled_microyuan), 0
            )
        ).where(api_usage.c.created_at >= start, api_usage.c.created_at < end)
    )
    if cost > settings.job_budget or daily + cost > settings.daily_budget:
        raise problem(429, "BUDGET_EXCEEDED", "写真预算不足")
    conn.execute(
        api_usage.insert().values(
            user_id=uid,
            job_id=jid,
            provider="bailian",
            created_at=created,
            model=settings.model,
            reserved_microyuan=cost,
            state="reserved",
        )
    )


@router.post("", status_code=202)
def submit(
    body: JobRequest,
    request: Request,
    response: Response,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)],
    uid: str = Depends(user_id),
):
    if key.startswith("retry:"):
        raise problem(422, "INVALID_KEY", "请使用任务重试入口")
    return _submit(body, request, response, key, uid)


def _submit(body, request, response, key, uid, retry_of=None):
    settings = request.app.state.settings
    if body.template_version is not None and not body.template_id:
        raise problem(422, "INVALID_TEMPLATE_VERSION", "指定模板版本时必须选择模板")
    identity = body.model_dump()
    if body.template_version is None:
        identity.pop("template_version")
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    # Keep face inference outside SQLite's writer lock. Re-check ownership below.
    with request.app.state.engine.connect() as conn:
        existing = conn.scalar(select(jobs.c.id).where(
            jobs.c.user_id == uid, jobs.c.idempotency_key == key))
    if not existing and len(body.inputs) <= 3:
        for item in body.inputs:
            if item.role == "person":
                quality.check_person(read_file(request, photos, uid, item.photo_id).body)
    with write(request.app.state.engine) as conn:
        if retry_of and not conn.scalar(select(jobs.c.id).where(
            jobs.c.id == retry_of, jobs.c.user_id == uid, jobs.c.status == "failed",
            jobs.c.deleted_at.is_(None)
        )):
            raise not_found()
        if not conn.scalar(select(accounts.enabled(uid))):
            raise problem(403, "ACCOUNT_DISABLED", "该账号已被禁用，请联系管理员")
        old = (
            conn.execute(
                select(jobs.c.id, jobs.c.digest, jobs.c.deleted_at).where(
                    jobs.c.user_id == uid, jobs.c.idempotency_key == key
                )
            )
            .mappings()
            .one_or_none()
        )
        if old is not None:
            if old["deleted_at"]:
                raise problem(410, "JOB_DELETED", "原任务已删除")
            if old["digest"] != digest:
                raise problem(409, "IDEMPOTENCY_CONFLICT", "该键已用于其他请求")
            response.status_code = 200
            return detail(conn, old["id"], uid)

        kind = body.type
        mock = kind in settings.mock_types
        params = body.params.copy()
        asset_file_id = None
        if body.template_id:
            expected = {
                "id_photo": "id_photo",
                "virtual_tryon": "garment",
                "portrait": "portrait_style",
            }[kind]
            template = (
                conn.execute(
                    select(templates, catalog.latest()).where(
                        templates.c.id == body.template_id,
                        templates.c.available.is_(True),
                        templates.c.type == expected,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if template is None:
                raise not_found()
            catalog.assert_version(template, body.template_version)
            if not retry_of and kind == "portrait" and "prompt" in params and template["params"].get("prompt"):
                params["prompt"] = template["params"]["prompt"] + "\n" + params["prompt"]
            params = {**template["params"], **params}
            if kind != "id_photo":
                asset_file_id = template["asset_file_id"]
        roles = sorted(item.role for item in body.inputs)
        valid = {
            "id_photo": roles == ["person"] and not asset_file_id,
            "virtual_tryon": roles == (["person"] if asset_file_id else ["garment", "person"]),
            "portrait": (
                roles == ["person"]
                if asset_file_id
                else len(roles) <= 3 and "person" in roles and "garment" not in roles
            ),
        }
        if not valid[kind]:
            raise problem(422, "INVALID_INPUTS", "输入图片角色或数量不符合任务要求", "inputs")
        inputs = [
            (item.role, owned(conn, photos, uid, item.photo_id)["file_id"]) for item in body.inputs
        ]
        if asset_file_id:
            inputs.append(("garment" if kind == "virtual_tryon" else "style", asset_file_id))
        schema = {"id_photo": IDParams, "virtual_tryon": TryOnParams, "portrait": PortraitParams}[
            kind
        ]
        try:
            params = schema.model_validate(params).model_dump()
            if kind == "id_photo" and params["studio"] is None:
                del params["studio"]
        except ValidationError as exc:
            issue = exc.errors()[0]
            raise problem(
                422, "INVALID_PARAMS", issue["msg"], "params." + str(issue["loc"][0])
            ) from exc

        if kind == "id_photo" and params["width"] * params["height"] > 40_000_000:
            raise problem(422, "INVALID_PARAMS", "输出像素超过上限", "params.width")
        if kind == "id_photo" and params.get("studio"):
            validate_studio(params)
        if kind == "id_photo" and not mock and not id_photo_ready():
            raise problem(503, "MODEL_UNAVAILABLE", "证件照模型文件尚未就绪")
        if kind == "portrait":
            w, h = map(int, params["size"].split("*"))
            if not (512**2 <= w * h <= 2048**2 and max(w, h) <= 8 * min(w, h)):
                raise problem(422, "INVALID_PARAMS", "写真分辨率超出模型范围", "params.size")
            if not settings.portrait_enabled():
                raise problem(503, "PORTRAIT_DISABLED", "写真提交已关闭")
            if not mock:
                if body.consent_version != CONSENT_VERSION:
                    raise problem(
                        422, "CLOUD_CONSENT_REQUIRED", "请确认当前百炼外发告知", "consent_version"
                    )
                if not (settings.api_key and settings.api_host):
                    raise problem(503, "PROVIDER_UNAVAILABLE", "百炼未配置或适配器未就绪")
        if kind == "virtual_tryon" and not audit.tryon_enabled(conn):
            raise problem(503, "TRYON_DISABLED", "虚拟试穿已暂停接单")
        if kind == "virtual_tryon" and not mock and not settings.worker_token:
            raise problem(503, "WORKER_UNAVAILABLE", "GPU Worker 未配置")
        jid = uuid()
        created = utc()
        conn.execute(
            jobs.insert().values(
                id=jid,
                created_at=created,
                user_id=uid,
                type=kind,
                params=params,
                status="queued",
                step="queued",
                idempotency_key=key,
                digest=digest,
                template_id=body.template_id,
                consent_version=body.consent_version,
                mock=mock,
            )
        )
        if not mock and retry_of is None:
            charge_trial(conn, uid, jid, day_window(created)[0], settings.daily_trials)
        if body.template_id:
            catalog.pin_job(conn, jid, body.template_id, template["version"])
        if kind == "portrait" and not mock:
            reserve(conn, settings, uid, jid, len(inputs), params["n"], created)
        conn.execute(
            job_inputs.insert(),
            [
                {"job_id": jid, "role": role, "file_id": fid, "position": i}
                for i, (role, fid) in enumerate(inputs)
            ],
        )
        return detail(conn, jid, uid)


class RetryRequest(Params):
    consent_version: str | None = None


@router.post("/{jid}/retry", status_code=202)
def retry(jid: str, body: RetryRequest, request: Request, response: Response, uid: str = Depends(user_id)):
    with request.app.state.engine.connect() as conn:
        old = detail(conn, jid, uid)
        key = conn.scalar(select(jobs.c.idempotency_key).where(jobs.c.id == jid))
        if old["status"] != "failed" or key.startswith("retry:"):
            raise problem(409, "NOT_RETRYABLE", "仅明确失败的原任务可重试一次")
        if not retry_allowed(conn, jid, uid):
            raise problem(409, "CHECK_USAGE", "原任务已计费或待核对，不能重复生成")
        if old["mock"] != (old["type"] in request.app.state.settings.mock_types):
            raise problem(409, "SERVICE_CHANGED", "制作方式已变化，请重新创建任务")
        if old["template_id"] and not old["template_version"]:
            raise problem(409, "TEMPLATE_CHANGED", "无法确认原模板版本，请重新选择模板")
        inputs = []
        for role, fid in conn.execute(select(job_inputs.c.role, job_inputs.c.file_id)
                                     .where(job_inputs.c.job_id == jid).order_by(job_inputs.c.position)):
            pid = conn.scalar(select(photos.c.id).where(
                photos.c.file_id == fid, photos.c.user_id == uid, retention.visible(photos)))
            if not pid:
                if old["template_id"] and role != "person" and conn.scalar(
                    select(templates.c.id).where(templates.c.id == old["template_id"],
                                                 templates.c.asset_file_id == fid)
                ):
                    continue
                raise problem(410, "SOURCE_GONE", "原素材已删除、到期或模板已变更，请重新制作")
            inputs.append(Input(role=role, photo_id=pid))
    replay = JobRequest(type=old["type"], inputs=inputs, params=old["params"],
                        template_id=old["template_id"], template_version=old["template_version"],
                        consent_version=body.consent_version)
    return _submit(replay, request, response, "retry:" + jid, uid, retry_of=jid)


@router.get("")
def listing(
    request: Request, page: Page = 1, page_size: PageSize = 20, uid: str = Depends(user_id)
):
    with request.app.state.engine.connect() as conn:
        return paginate(
            conn,
            select(*PUBLIC)
            .where(jobs.c.user_id == uid, jobs.c.deleted_at.is_(None))
            .order_by(jobs.c.created_at.desc(), jobs.c.id.desc()),
            page,
            page_size,
        )


@router.get("/{jid}")
def get_job(jid: str, request: Request, uid: str = Depends(user_id)):
    with request.app.state.engine.connect() as conn:
        return detail(conn, jid, uid)


@router.delete("/{jid}", status_code=204)
def remove(jid: str, request: Request, uid: str = Depends(user_id)):
    with write(request.app.state.engine) as conn:
        job = owned(conn, jobs, uid, jid)
        if job["deleted_at"]:
            raise not_found()
        changes = {"deleted_at": utc(), "updated_at": utc()}
        refs = list(
            conn.scalars(
                works.delete()
                .where(works.c.job_id == jid, works.c.user_id == uid)
                .returning(works.c.file_id)
            )
        )
        if job["status"] != "running":
            refs.extend(drop_inputs(conn, jid))
        if job["status"] == "queued":
            changes.update(status="cancelled", step="cancelled")
            conn.execute(
                api_usage.update()
                .where(api_usage.c.job_id == jid)
                .values(reserved_microyuan=0, state="released")
            )
        conn.execute(jobs.update().where(jobs.c.id == jid).values(**changes))
        tickets = release_files(conn, refs)
    retention.drain(request.app.state.engine, request.app.state.settings.data, tickets)
