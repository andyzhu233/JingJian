from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request, UploadFile

from .. import quality, retention
from ..db import paginate, write
from ..models import files, photos, uuid
from ..storage import (
    library_query,
    owned,
    read_file,
    release_files,
    store_upload,
    unlink_files,
)
from . import Page, PageSize, problem
from .auth import user_id

router = APIRouter(prefix="/photos")


@router.post("", status_code=201)
def upload(file: UploadFile, request: Request, uid: str = Depends(user_id),
           role: Literal["person", "garment", "style"] = "person"):
    if file.size is not None and file.size > quality.MAX_BYTES:
        raise problem(413, "FILE_TOO_LARGE", "上传照片不能超过 10 MB")
    root = request.app.state.settings.data
    item = store_upload(file.file, root, uid)
    pid = uuid()
    try:
        report = quality.check_person((root / item["path"]).read_bytes()) if role == "person" else None
        with write(request.app.state.engine) as conn:
            conn.execute(files.insert().values(**item))
            conn.execute(
                photos.insert().values(
                    id=pid, user_id=uid, file_id=item["id"], name=Path(file.filename or "photo").name[:255]
                )
            )
            result = dict(conn.execute(library_query(photos, uid).where(photos.c.id == pid)).mappings().one())
            return dict(result, quality=report)
    except Exception:
        unlink_files(root, [item["path"]])
        raise


@router.get("")
def listing(request: Request, page: Page = 1, page_size: PageSize = 20, uid: str = Depends(user_id)):
    with request.app.state.engine.connect() as conn:
        return paginate(conn, library_query(photos, uid), page, page_size)


@router.get("/{photo_id}/quality")
def inspect_photo(photo_id: str, request: Request, uid: str = Depends(user_id)):
    return quality.check_person(read_file(request, photos, uid, photo_id).body)


@router.get("/{photo_id}/file")
def download(photo_id: str, request: Request, uid: str = Depends(user_id)):
    return read_file(request, photos, uid, photo_id)


@router.delete("/{photo_id}", status_code=204)
def remove(photo_id: str, request: Request, uid: str = Depends(user_id)):
    with write(request.app.state.engine) as conn:
        item = owned(conn, photos, uid, photo_id)
        conn.execute(photos.delete().where(photos.c.id == photo_id))
        tickets = release_files(conn, [item["file_id"]])
    retention.drain(request.app.state.engine, request.app.state.settings.data, tickets)
# JJ-A04-v1 1ecfd76104e50ccf891ba3385a492f805f3f6119 2b76eed1cf258f2d0e32f12cebbddde469c945066d4e91430843b0fe42dbe7d8
