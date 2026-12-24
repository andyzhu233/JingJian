from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from .. import retention
from ..db import paginate, write
from ..models import job_inputs, photos, uuid, works
from ..storage import library_query, owned, read_file, release_files
from . import Page, PageSize
from .auth import user_id

router = APIRouter(prefix="/works")


@router.get("")
def listing(
    request: Request, page: Page = 1, page_size: PageSize = 20, uid: str = Depends(user_id)
):
    with request.app.state.engine.connect() as conn:
        return paginate(conn, library_query(works, uid), page, page_size)


@router.get("/{work_id}/file")
def download(work_id: str, request: Request, uid: str = Depends(user_id)):
    return read_file(request, works, uid, work_id)


@router.post("/{work_id}/save-as-photo", status_code=201)
def save(work_id: str, request: Request, uid: str = Depends(user_id)):
    with write(request.app.state.engine) as conn:
        work = owned(conn, works, uid, work_id)
        pid = uuid()
        conn.execute(
            photos.insert().values(id=pid, user_id=uid, file_id=work["file_id"], name=work["kind"])
        )
        return dict(
            conn.execute(library_query(photos, uid).where(photos.c.id == pid)).mappings().one()
        )


@router.delete("/{work_id}", status_code=204)
def remove(work_id: str, request: Request, uid: str = Depends(user_id)):
    with write(request.app.state.engine) as conn:
        item = owned(conn, works, uid, work_id)
        conn.execute(works.delete().where(works.c.id == work_id))
        tickets = release_files(conn, [item["file_id"]])
    retention.drain(request.app.state.engine, request.app.state.settings.data, tickets)


@router.get("/{work_id}/source")
def source(work_id: str, request: Request, uid: str = Depends(user_id)):
    with request.app.state.engine.connect() as conn:
        work = owned(conn, works, uid, work_id)
        pid = conn.scalar(
            select(photos.c.id)
            .join(job_inputs, job_inputs.c.file_id == photos.c.file_id)
            .where(
                photos.c.user_id == uid,
                retention.visible(photos),
                job_inputs.c.job_id == work["job_id"],
                job_inputs.c.role == "person",
            )
            .order_by(job_inputs.c.position)
            .limit(1)
        )
        return {"photo_id": pid}
