"""Admin-only reports with bounded action metadata, never credentials or image data."""

from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime

from .retention import _write, utc_string

Action = Literal[
    "admin.login",
    "template.availability",
    "portrait.switch",
    "tryon.switch",
    "cleanup.run",
    "account.status",
    "job.cancel",
    "template.create",
    "template.update",
    "template.restore",
]
Outcome = Literal["succeeded", "failed", "pending", "unknown"]
_SWITCH_LOCK = Lock()


def install(conn):
    """Called at startup with the existing single-process database lock held."""
    # SQLite cannot extend CHECK lists in place. The caller wraps the copy, validation
    # and index rebuild in one BEGIN IMMEDIATE transaction, including on old A04 DBs.
    old = conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name='jj_audit'").scalar()
    upgrade = old is not None and "'job.cancel'" not in old
    if upgrade:
        conn.exec_driver_sql("ALTER TABLE jj_audit RENAME TO jj_audit_a04")
    conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS jj_audit(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_id TEXT NOT NULL, target_id TEXT,
        action TEXT NOT NULL CHECK(action IN (
            'admin.login','template.availability','portrait.switch','tryon.switch','cleanup.run',
            'account.status','job.cancel','template.create','template.update','template.restore')),
        outcome TEXT NOT NULL CHECK(outcome IN ('succeeded','failed','pending','unknown')),
        created_at TEXT NOT NULL,
        before_value INTEGER CHECK(before_value IN (0,1)),
        after_value INTEGER CHECK(after_value IN (0,1)),
        target_name TEXT, reason TEXT, revision INTEGER)""")
    if upgrade:
        fields = "id,actor_id,target_id,action,outcome,created_at,before_value,after_value"
        old_fields = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(jj_audit_a04)")}
        for extra in ("target_name", "reason", "revision"):
            if extra in old_fields:
                fields += "," + extra
        conn.exec_driver_sql(f"INSERT INTO jj_audit({fields}) SELECT {fields} FROM jj_audit_a04")
        if conn.exec_driver_sql(
            f"SELECT {fields} FROM jj_audit_a04 EXCEPT SELECT {fields} FROM jj_audit LIMIT 1"
        ).first():
            raise RuntimeError("Cannot safely migrate admin events")
        conn.exec_driver_sql("DROP TABLE jj_audit_a04")
    conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS jj_tryon_switch(
        id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))""")
    conn.exec_driver_sql("INSERT OR IGNORE INTO jj_tryon_switch(id,enabled) VALUES (1,1)")
    for key in ("actor_id", "target_id", "action"):
        conn.exec_driver_sql(
            f"CREATE INDEX IF NOT EXISTS jj_audit_{key} ON jj_audit({key},created_at DESC,id DESC)"
        )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS jj_audit_latest ON jj_audit(created_at DESC,id DESC)"
    )
    # A file switch cannot be part of a SQLite commit. Be honest about a crash.
    conn.exec_driver_sql("UPDATE jj_audit SET outcome='unknown' WHERE outcome='pending'")


def _record(
    conn,
    actor,
    action,
    *,
    target=None,
    before=None,
    after=None,
    status="succeeded",
    now=None,
    target_name=None,
    reason=None,
    revision=None,
):
    # Legacy events keep the original schema and wire format, including on upgrade.
    fields = "actor_id,target_id,action,outcome,created_at,before_value,after_value"
    values = (
        str(UUID(str(actor))),
        str(UUID(str(target))) if target is not None else None,
        action,
        status,
        utc_string(now),
        before,
        after,
    )
    if any(v is not None for v in (target_name, reason, revision)):
        fields += ",target_name,reason,revision"
        values += (target_name, reason, revision)
    marks = ",".join("?" for _ in values)
    return conn.exec_driver_sql(
        f"INSERT INTO jj_audit({fields}) VALUES ({marks})", values
    ).lastrowid


def job_cancelled(conn, actor, jid):
    _record(conn, actor, "job.cancel", target=jid)


def admin_login(conn, actor, *, now=None):
    _record(conn, actor, "admin.login", now=now)


def account_status(conn, actor, uid, name, before, after, reason):
    _record(
        conn,
        actor,
        "account.status",
        target=uid,
        before=before,
        after=after,
        target_name=name,
        reason=reason,
    )


def template_change(conn, actor, tid, name, action, revision, reason=None):
    _record(conn, actor, action, target=tid, target_name=name, revision=revision, reason=reason)


def tryon_enabled(conn):
    return bool(conn.exec_driver_sql("SELECT enabled FROM jj_tryon_switch WHERE id=1").scalar_one())


def switch_tryon(conn, actor, enabled):
    old = tryon_enabled(conn)
    conn.exec_driver_sql("UPDATE jj_tryon_switch SET enabled=? WHERE id=1", (enabled,))
    _record(conn, actor, "tryon.switch", before=old, after=enabled)


def cleanup_started(conn, actor):
    return _record(conn, actor, "cleanup.run", status="pending")


def cleanup_finished(conn, event_id, success):
    conn.exec_driver_sql(
        "UPDATE jj_audit SET outcome=? WHERE id=?",
        ("succeeded" if success else "failed", event_id),
    )


def availability(conn, actor, template_id, available, *, now=None, name=None, revision=None):
    """The caller's transaction includes both the template change and the event."""
    row = conn.exec_driver_sql("SELECT available FROM templates WHERE id=?", (template_id,)).first()
    if row is None:
        return False
    conn.exec_driver_sql("UPDATE templates SET available=? WHERE id=?", (available, template_id))
    _record(
        conn,
        actor,
        "template.availability",
        target=template_id,
        target_name=name,
        revision=revision,
        before=bool(row[0]),
        after=available,
        now=now,
    )
    return True


def switch(engine, settings, actor, enabled):
    """Serialize file updates, journal intent durably, then record the observed result."""
    with _SWITCH_LOCK:
        with _write(engine) as conn:
            row_id = _record(
                conn,
                actor,
                "portrait.switch",
                before=settings.portrait_enabled(),
                after=enabled,
                status="pending",
            )
        error = None
        with _write(engine) as conn:
            try:
                settings.set_portrait_enabled(enabled)
                outcome = "succeeded"
            except OSError as exc:
                error, outcome = exc, "failed"
            conn.exec_driver_sql("UPDATE jj_audit SET outcome=? WHERE id=?", (outcome, row_id))
        if error is not None:
            raise error


def _bound(value):
    # Persisted events have millisecond precision. Round up both [start, end) bounds.
    return utc_string(value + timedelta(microseconds=(-value.microsecond) % 1000))


def history(
    request: Request,
    response: Response,
    actor_id: UUID | None = None,
    target_id: UUID | None = None,
    action: Action | None = None,
    outcome: Outcome | None = None,
    start: AwareDatetime | None = None,
    end: AwareDatetime | None = None,
    page: int = Query(1, ge=1, le=10_000_000),
    page_size: int = Query(20, ge=1, le=100),
):
    response.headers["Cache-Control"] = "private, no-store"
    if start and end and start >= end:
        raise HTTPException(status_code=422, detail="start must precede end")
    clauses, args = [], []
    for key, value in (
        ("actor_id", actor_id),
        ("target_id", target_id),
        ("action", action),
        ("outcome", outcome),
    ):
        if value is not None:
            clauses.append(f"{key}=?")
            args.append(str(value))
    try:
        if start:
            clauses.append("created_at>=?")
            args.append(_bound(start))
        if end:
            clauses.append("created_at<?")
            args.append(_bound(end))
    except OverflowError as exc:
        raise HTTPException(status_code=422, detail="Timestamp out of range") from exc
    suffix = " WHERE " + " AND ".join(clauses) if clauses else ""
    with request.app.state.engine.connect() as conn:
        # One SQLite snapshot for the total and page, even during incoming events.
        conn.exec_driver_sql("BEGIN")
        count = conn.exec_driver_sql(
            "SELECT count(*) FROM jj_audit" + suffix, tuple(args)
        ).scalar_one()
        rows = (
            conn.exec_driver_sql(
                """SELECT id,actor_id,target_id,action,outcome,created_at,before_value,after_value,
                          target_name,reason,revision
               FROM jj_audit"""
                + suffix
                + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                (*args, page_size, (page - 1) * page_size),
            )
            .mappings()
            .all()
        )
    items = [dict(row) for row in rows]
    for item in items:
        for field in ("target_name", "reason", "revision"):
            if item[field] is None:
                del item[field]
        for field in ("before_value", "after_value"):
            if item[field] is not None:
                item[field] = bool(item[field])
    return {"items": items, "total": count, "page": page, "page_size": page_size}


def cleanup_counts(conn, now):
    row = (
        conn.exec_driver_sql(
            """SELECT count(*) FILTER (WHERE cleaned_at IS NULL) AS pending,
                  count(*) FILTER (WHERE cleaned_at IS NULL AND error_code IS NOT NULL) AS failed,
                  count(*) FILTER (WHERE cleaned_at IS NULL AND queued_at<=?) AS overdue_24h,
                  count(*) FILTER (WHERE cleaned_at IS NOT NULL AND
                    cleaned_at > strftime('%Y-%m-%dT%H:%M:%fZ',queued_at,'+24 hours')) AS late_cleaned_24h,
                  count(*) FILTER (WHERE cleaned_at IS NOT NULL) AS cleaned,
                  (SELECT count(*) FROM jj_deadlines WHERE expires_at<=?) AS expired_waiting
           FROM jj_reclaim""",
            (utc_string(now - timedelta(hours=24)), utc_string(now)),
        )
        .mappings()
        .one()
    )
    return dict(row)


def cleanup_status(request: Request, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    with request.app.state.engine.connect() as conn:
        return cleanup_counts(conn, datetime.now(UTC))


def bind(router, admin_dependency):
    for path, endpoint in (("/audit", history), ("/cleanup", cleanup_status)):
        router.add_api_route(
            path, endpoint, methods=["GET"], dependencies=[Depends(admin_dependency)]
        )
