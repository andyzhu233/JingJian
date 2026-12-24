from pathlib import Path
from threading import Lock

from fastapi import Response
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select

from . import retention
from .api import not_found, problem
from .models import files, job_inputs, uuid

MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000
FORMATS = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
}
# Windows cannot unlink a file while its contents are being read.
_file_access = Lock()


def store_upload(stream, root, uid):
    stream.seek(0, 2)
    size_bytes = stream.tell()
    stream.seek(0)
    if size_bytes > MAX_BYTES:
        raise problem(413, "FILE_TOO_LARGE", "单张照片上限为 20 MB")
    try:
        with Image.open(stream, formats=list(FORMATS)) as source:
            fmt = source.format
            if source.width * source.height > MAX_PIXELS:
                raise problem(413, "TOO_MANY_PIXELS", "照片上限为 4000 万像素")
            source.load()
            image = ImageOps.exif_transpose(source)
            image = image.convert(
                "RGBA"
                if fmt != "JPEG" and ("A" in image.getbands() or "transparency" in image.info)
                else "RGB"
            )
            image.info.clear()
    except Image.DecompressionBombError as exc:
        raise problem(413, "TOO_MANY_PIXELS", "照片上限为 4000 万像素") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise problem(422, "INVALID_IMAGE", "请上传可解码的 JPEG、PNG 或 WebP 文件") from exc
    fid = uuid()
    suffix, mime = FORMATS[fmt]
    directory = root / "uploads" / uid if uid is not None else root / "materials" / "managed"
    path = directory / (fid + suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        image.save(path, format=fmt)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {
        "id": fid,
        "user_id": uid,
        "path": path.relative_to(root).as_posix(),
        "mime_type": mime,
        "width": image.width,
        "height": image.height,
        "size_bytes": path.stat().st_size,
    }


def owned(conn, table, uid, item_id):
    row = (
        conn.execute(
            retention.restrict(select(table), table).where(
                table.c.user_id == uid, table.c.id == item_id
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    return row


def library_query(table, uid):
    return (
        select(
            table,
            files.c.width,
            files.c.height,
            files.c.mime_type,
            files.c.size_bytes,
            retention.expires_at(table),
        )
        .join(files, table.c.file_id == files.c.id)
        .where(table.c.user_id == uid, retention.visible(table))
        .order_by(table.c.created_at.desc(), table.c.id.desc())
    )


def read_file(request, table, uid, item_id):
    with _file_access, request.app.state.engine.connect() as conn:
        row = owned(conn, table, uid, item_id)
        file = owned(conn, files, uid, row["file_id"])
        try:
            content = (request.app.state.settings.data / file["path"]).read_bytes()
        except FileNotFoundError:
            raise not_found() from None
    return Response(
        content, media_type=file["mime_type"], headers={"Cache-Control": "private, no-store"}
    )


def release_files(conn, ids):
    # Return durable tickets, never paths. Drain only after the logical deletion commits.
    return retention.queue_files(conn, ids)


def drop_inputs(conn, jid):
    return list(
        conn.scalars(
            job_inputs.delete().where(job_inputs.c.job_id == jid).returning(job_inputs.c.file_id)
        )
    )


def unlink_files(root: Path, paths):
    with _file_access:
        for path in paths:
            (root / path).unlink(missing_ok=True)
