"""A04. Expire individual grants first, reclaim a physical file only after its last use."""

import asyncio
import logging
import stat
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import column, exists, select, table

LOG = logging.getLogger(__name__)
MEDIA = ("photos", "works")
DEADLINES = table("jj_deadlines", column("kind"), column("item_id"), column("expires_at"))
INTERVAL = 900
BATCH_SIZE = 64
RETENTION_DAYS = 7


def utc_string(now=None):
    dt = now if now is not None else datetime.now(UTC)
    if dt.tzinfo is None:
        raise ValueError("Use a timezone-aware timestamp.")
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def install(conn):
    """Idempotent additive SQLite schema. Called after the team's Alembic upgrade.

    Only future inserts acquire deadlines. Never synthesize dates for existing users.
    The monotonic seq is separate from the random UUIDs used by the public API.
    """
    for ddl in (
        """CREATE TABLE IF NOT EXISTS jj_deadlines(
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK(kind IN ('photos','works')),
            item_id TEXT NOT NULL, expires_at TEXT NOT NULL, UNIQUE(kind,item_id))""",
        "CREATE INDEX IF NOT EXISTS jj_due ON jj_deadlines(expires_at,seq)",
        """CREATE TABLE IF NOT EXISTS jj_reclaim(
            ticket INTEGER PRIMARY KEY AUTOINCREMENT, file_id TEXT NOT NULL UNIQUE,
            queued_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            tried_at TEXT, error_code TEXT, cleaned_at TEXT)""",
        """CREATE INDEX IF NOT EXISTS jj_pending ON jj_reclaim(ticket)
           WHERE cleaned_at IS NULL""",
    ):
        conn.exec_driver_sql(ddl)
    for kind in MEDIA:
        # The source tables supply UTC ISO timestamps with millisecond precision.
        conn.exec_driver_sql(f"""CREATE TRIGGER IF NOT EXISTS jj_add_{kind}
            AFTER INSERT ON {kind} BEGIN
            INSERT INTO jj_deadlines(kind,item_id,expires_at) VALUES
                ('{kind}', NEW.id, strftime('%Y-%m-%dT%H:%M:%fZ', NEW.created_at, '+{RETENTION_DAYS} days'));
            END""")
        conn.exec_driver_sql(f"""CREATE TRIGGER IF NOT EXISTS jj_remove_{kind}
            AFTER DELETE ON {kind} BEGIN
            DELETE FROM jj_deadlines WHERE kind='{kind}' AND item_id=OLD.id;
            END""")


def legacy_deadlines(conn, *, apply=False):
    """Explicit migration only. Preserve existing grants and base dates on creation."""
    counts = {}
    for kind in MEDIA:
        missing = (f" FROM {kind} m WHERE NOT EXISTS (SELECT 1 FROM jj_deadlines d "
                   f"WHERE d.kind='{kind}' AND d.item_id=m.id)")
        counts[kind] = conn.exec_driver_sql("SELECT count(*)" + missing).scalar_one()
        if apply:
            conn.exec_driver_sql(
                "INSERT INTO jj_deadlines(kind,item_id,expires_at) "
                f"SELECT '{kind}', m.id, strftime('%Y-%m-%dT%H:%M:%fZ', m.created_at, "
                f"'+{RETENTION_DAYS} days')" + missing
            )
    return counts


def _deadline_query(resource):
    return (
        select(DEADLINES.c.expires_at)
        .where(DEADLINES.c.kind == resource.name, DEADLINES.c.item_id == resource.c.id)
        .correlate(resource)
    )


def visible(resource, *, now=None):
    """Shared filter for ownership, direct downloads, library lists and job results."""
    return ~exists(_deadline_query(resource).where(DEADLINES.c.expires_at <= utc_string(now)))


def expires_at(resource):
    return _deadline_query(resource).scalar_subquery().label("expires_at")


def restrict(statement, resource, *, now=None):
    """Keep existing ownership constraints. Do not expire users, jobs or file metadata."""
    if resource.name in MEDIA:
        return statement.where(visible(resource, now=now))
    return statement


@contextmanager
def _write(engine):
    # Same lock order as the existing single-instance scheduler.
    with engine.connect() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _referenced(conn, fid):
    return conn.exec_driver_sql(
        """SELECT EXISTS(SELECT 1 FROM photos WHERE file_id=?)
               OR EXISTS(SELECT 1 FROM works WHERE file_id=?)
               OR EXISTS(SELECT 1 FROM templates WHERE asset_file_id=?)""",
        (fid, fid, fid),
    ).scalar_one()


def queue_files(conn, ids, *, now=None, due_by_file=None):
    """Enqueue inside the same transaction as logical deletion. Return ticket numbers."""
    tickets = []
    stamp = utc_string(now)
    for fid in set(ids):
        if _referenced(conn, fid):
            continue
        conn.exec_driver_sql(
            """INSERT INTO jj_reclaim(file_id,queued_at)
               SELECT id, ? FROM files WHERE id=? AND user_id IS NOT NULL
               ON CONFLICT(file_id) DO NOTHING""",
            ((due_by_file or {}).get(fid, stamp), fid),
        )
        ticket = conn.exec_driver_sql(
            "SELECT ticket FROM jj_reclaim WHERE file_id=? AND cleaned_at IS NULL", (fid,)
        ).scalar()
        if ticket is not None:
            tickets.append(ticket)
    return tickets


def _safe_file(root, rel, owner, fid):
    """Allow only exact generated file names, never arbitrary DB paths or reparse points."""
    if str(UUID(owner)) != owner or str(UUID(fid)) != fid:
        raise ValueError("Unrecognized owner or file id")
    suffix = Path(rel).suffix
    if suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise ValueError("Unsupported media extension")
    if rel not in (f"uploads/{owner}/{fid}{suffix}", f"works/{owner}/{fid}{suffix}"):
        raise ValueError("Invalid media location")
    target = Path(root).resolve(strict=True)
    for part in rel.split("/"):
        target = target / part
        try:
            info = target.lstat()
        except FileNotFoundError:
            return None
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("Unexpected link in media location")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular file")
    return target


def _finish_ticket(conn, root, ticket, stamp):
    row = conn.exec_driver_sql(
        """SELECT q.file_id,f.path,f.user_id FROM jj_reclaim q LEFT JOIN files f ON f.id=q.file_id
           WHERE q.ticket=? AND q.cleaned_at IS NULL""",
        (ticket,),
    ).first()
    if row is None:
        return "skipped"
    fid, rel, owner = row
    if _referenced(conn, fid):
        # An intervening save created a new grant. Its final release queues a fresh ticket.
        conn.exec_driver_sql("DELETE FROM jj_reclaim WHERE ticket=?", (ticket,))
        return "skipped"

    # The original scheduler retains input references even after normal completion.
    # Release only terminal attempts of the same owner. A queued/running job pins its input.
    conn.exec_driver_sql(
        """DELETE FROM job_inputs WHERE file_id=? AND job_id IN
           (SELECT id FROM jobs WHERE user_id=? AND status IN ('succeeded','failed','cancelled','unknown'))""",
        (fid, owner),
    )
    if conn.exec_driver_sql("SELECT 1 FROM job_inputs WHERE file_id=? LIMIT 1", (fid,)).first():
        return "held"

    # Serialize this one unlink with the reference check. A crash after the unlink
    # rolls back the transaction. On restart, the missing file is acknowledged.
    error = None
    if rel is not None:
        try:
            target = _safe_file(root, rel, owner, fid)
            if target is not None:
                target.unlink(missing_ok=True)
        except (ValueError, TypeError, AttributeError):
            error = "INVALID_MEDIA_PATH"
        except OSError as exc:
            error = "IO_" + str(exc.errno or 0)
    if not error:
        conn.exec_driver_sql("DELETE FROM files WHERE id=?", (fid,))
    conn.exec_driver_sql(
        """UPDATE jj_reclaim SET attempts=attempts+1, tried_at=?, error_code=?, cleaned_at=?
           WHERE ticket=?""",
        (stamp, error, None if error else stamp, ticket),
    )
    return "failed" if error else "removed"


def drain(engine, root, tickets, *, now=None):
    """Process one bounded set after commit. Errors remain durable for the next pass."""
    totals = {"removed": 0, "failed": 0, "held": 0, "skipped": 0}
    for ticket in tickets:
        with _write(engine) as conn:
            outcome = _finish_ticket(conn, root, ticket, utc_string(now))
        totals[outcome] += 1
    return totals


def sweep(engine, root, *, batch=BATCH_SIZE, now=None):
    """Use fixed cutoffs and high-water marks, advancing even when an unlink fails."""
    if type(batch) is not int or not 1 <= batch <= 500:
        raise ValueError("batch must be an integer from 1 to 500")
    cutoff = utc_string(now)
    totals = {"expired": 0, "removed": 0, "failed": 0, "held": 0, "skipped": 0}
    with engine.connect() as conn:
        end = conn.exec_driver_sql("SELECT coalesce(max(seq),0) FROM jj_deadlines").scalar_one()
    # Delete in expiry order, not insertion order. A shared file may span
    # batches after importing legacy grants. Its last expiry starts the clock.
    while end:
        with _write(engine) as conn:
            rows = conn.exec_driver_sql(
                """SELECT seq,kind,item_id,expires_at FROM jj_deadlines
                   WHERE seq<=? AND expires_at<=? ORDER BY expires_at,seq LIMIT ?""",
                (end, cutoff, batch),
            ).all()
            if not rows:
                break
            deadlines = {}
            for _, kind, key, due in rows:
                if kind not in MEDIA:
                    raise ValueError("Invalid media type")
                fid = conn.exec_driver_sql(
                    f"DELETE FROM {kind} WHERE id=? RETURNING file_id", (key,)
                ).scalar()
                if fid:
                    deadlines[fid] = max(deadlines.get(fid, due), due)
                    totals["expired"] += 1
            queue_files(conn, deadlines, now=now, due_by_file=deadlines)
            # Broken references must not cause an endless sweep.
            conn.exec_driver_sql("DELETE FROM jj_deadlines WHERE seq=?", [(r.seq,) for r in rows])

    with engine.connect() as conn:
        end = conn.exec_driver_sql(
            "SELECT coalesce(max(ticket),0) FROM jj_reclaim WHERE cleaned_at IS NULL"
        ).scalar_one()
    cursor = 0
    while cursor < end:
        with engine.connect() as conn:
            ids = (
                conn.exec_driver_sql(
                    """SELECT ticket FROM jj_reclaim WHERE ticket>? AND ticket<=?
                   AND cleaned_at IS NULL ORDER BY ticket LIMIT ?""",
                    (cursor, end, batch),
                )
                .scalars()
                .all()
            )
        if not ids:
            break
        for result, count in drain(engine, root, ids, now=now).items():
            totals[result] += count
        cursor = ids[-1]
    return totals


async def maintenance(engine, root, stop, *, interval=INTERVAL, runner=None, startup=True):
    """Run off the event loop. Finish any transaction before disposing the engine."""
    source = "startup" if startup else "scheduled"
    if not startup:
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
    while not stop.is_set():
        try:
            if runner is None:
                report = await asyncio.to_thread(sweep, engine, root)
            else:
                report = await asyncio.to_thread(runner.run, source)
            if report and report["failed"]:
                LOG.warning("Media cleanup deferred %d file(s)", report["failed"])
        except Exception as exc:  # noqa: BLE001 - keep maintenance alive after a failed pass
            LOG.error("Media cleanup will retry after %s", type(exc).__name__)
        source = "scheduled"
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
