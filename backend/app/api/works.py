from fastapi import APIRouter, Depends, Request

from .. import retention
from ..db import paginate, write
from ..models import photos, uuid, works
from ..storage import library_query, owned, read_file, release_files
from . import Page, PageSize
from .auth import user_id

router = APIRouter(prefix="/works")


@router.get("")
def listing(request: Request, page: Page = 1, page_size: PageSize = 20, uid: str = Depends(user_id)):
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
        return dict(conn.execute(library_query(photos, uid).where(photos.c.id == pid)).mappings().one())


@router.delete("/{work_id}", status_code=204)
def remove(work_id: str, request: Request, uid: str = Depends(user_id)):
    with write(request.app.state.engine) as conn:
        item = owned(conn, works, uid, work_id)
        conn.execute(works.delete().where(works.c.id == work_id))
        tickets = release_files(conn, [item["file_id"]])
    retention.drain(request.app.state.engine, request.app.state.settings.data, tickets)
# JJ-A04-v1 6fd802367a3ba0e4b3a6cf2f1c7608b8a74b50e4 648e493afa0fad07347f8cb7c5ebd84f21c299ee6919cd0126d749c552cd3b87
