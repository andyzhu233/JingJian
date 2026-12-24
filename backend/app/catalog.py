"""Published templates and immutable snapshots, shared by admin and creation endpoints."""

import json

from sqlalchemy import column, func, select, table

from . import audit
from .api import not_found, problem
from .models import files, templates, utc, uuid

VERSIONS = table("jj_template_versions", column("template_id"), column("version"))
JOB_VERSIONS = table("jj_job_versions", column("job_id"), column("version"))


def install(conn):
    conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS jj_template_versions (
        template_id TEXT NOT NULL REFERENCES templates(id),
        version INTEGER NOT NULL CHECK(version>0),
        name TEXT NOT NULL, type TEXT NOT NULL, params TEXT NOT NULL,
        asset_file_id TEXT REFERENCES files(id),
        created_at TEXT NOT NULL, restored_from INTEGER,
        PRIMARY KEY(template_id,version))""")
    conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS jj_job_versions(
        job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
        template_id TEXT NOT NULL, version INTEGER NOT NULL,
        FOREIGN KEY(template_id,version) REFERENCES jj_template_versions(template_id,version))""")
    # Only initialise missing snapshots. Never infer versions for historical jobs.
    conn.exec_driver_sql("""INSERT INTO jj_template_versions
        (template_id,version,name,type,params,asset_file_id,created_at)
        SELECT id,1,name,type,params,asset_file_id,created_at FROM templates t
        WHERE NOT EXISTS (SELECT 1 FROM jj_template_versions v WHERE v.template_id=t.id)""")


def latest():
    return (
        select(func.max(VERSIONS.c.version))
        .where(VERSIONS.c.template_id == templates.c.id)
        .correlate(templates)
        .scalar_subquery()
        .label("version")
    )


def job_version(job):
    return (
        select(JOB_VERSIONS.c.version)
        .where(JOB_VERSIONS.c.job_id == job.c.id)
        .correlate(job)
        .scalar_subquery()
        .label("template_version")
    )


def pin_job(conn, jid, tid, version):
    conn.exec_driver_sql("INSERT INTO jj_job_versions VALUES(?,?,?)", (jid, tid, version))


def read(conn, tid):
    row = conn.execute(select(templates, latest()).where(templates.c.id == tid)).mappings().first()
    if not row:
        raise not_found()
    return dict(row)


def assert_version(item, expected):
    if expected is not None and item["version"] != expected:
        raise problem(409, "TEMPLATE_CHANGED", "模板已更新，请刷新后重新选择")


def public(item):
    return dict(
        item, preview_url=f"/api/v1/templates/{item['id']}/file" if item["asset_file_id"] else None
    )


def check_name(conn, name, tid):
    if conn.scalar(
        select(templates.c.id).where(
            templates.c.id != tid, func.lower(templates.c.name) == name.lower()
        )
    ):
        raise problem(409, "TEMPLATE_NAME_TAKEN", "模板名称已存在，请换一个名称")


def save(
    conn,
    actor,
    kind,
    name,
    params,
    *,
    tid=None,
    expected=None,
    image=None,
    drop_image=False,
    restored=None,
):
    previous = read(conn, tid) if tid else None
    if previous:
        if previous["type"] != kind:
            raise problem(422, "TEMPLATE_KIND", "已创建的模板不能更改类型")
        assert_version(previous, expected)
    tid = tid or uuid()
    check_name(conn, name, tid)
    current = previous["asset_file_id"] if previous else None
    fid = None if drop_image else current
    if image is not None:
        assert image["user_id"] is None
        conn.execute(files.insert().values(**image))
        fid = image["id"]
    if restored:
        fid = restored["asset_file_id"]
    if kind == "garment" and not fid:
        raise problem(422, "GARMENT_REQUIRED", "上装模板需要一张服装参考图")
    if fid is not None and not conn.scalar(
        select(files.c.id).where(files.c.id == fid, files.c.user_id.is_(None))
    ):
        raise problem(422, "INVALID_REFERENCE", "模板素材不可用")
    values = {"name": name, "params": params, "asset_file_id": fid}
    if previous:
        conn.execute(templates.update().where(templates.c.id == tid).values(**values))
    else:
        conn.execute(templates.insert().values(id=tid, type=kind, available=False, **values))
    version = previous["version"] + 1 if previous else 1
    origin = restored["version"] if restored else None
    conn.exec_driver_sql(
        """INSERT INTO jj_template_versions
        (template_id,version,name,type,params,asset_file_id,created_at,restored_from)
        VALUES(?,?,?,?,?,?,?,?)""",
        (tid, version, name, kind, json.dumps(params, ensure_ascii=False), fid, utc(), origin),
    )
    action = (
        "template.restore" if restored else ("template.update" if previous else "template.create")
    )
    audit.template_change(
        conn, actor, tid, name, action, version, f"从 v{origin} 恢复" if origin else None
    )
    return public(read(conn, tid))


def version_row(conn, tid, v):
    row = (
        conn.exec_driver_sql(
            "SELECT * FROM jj_template_versions WHERE template_id=? AND version=?", (tid, v)
        )
        .mappings()
        .first()
    )
    if row is None:
        raise not_found()
    return dict(row, params=json.loads(row["params"]))


def history(conn, tid, page, page_size):
    item = read(conn, tid)
    rows = conn.exec_driver_sql(
        """SELECT version,name,type,params,asset_file_id,created_at,restored_from
        FROM jj_template_versions WHERE template_id=? ORDER BY version DESC LIMIT ? OFFSET ?""",
        (tid, page_size, (page - 1) * page_size),
    ).mappings()
    items = []
    for r in rows:
        data = dict(r)
        data["params"] = json.loads(data["params"])
        data["preview_url"] = (
            f"/api/v1/admin/templates/{tid}/versions/{r['version']}/file"
            if data.pop("asset_file_id")
            else None
        )
        items.append(data)
    return {"page": page, "page_size": page_size, "total": item["version"], "items": items}
