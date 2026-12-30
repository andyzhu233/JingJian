"""Aggregate studio activity, and coordinate manual and scheduled cleanup."""

from datetime import UTC, datetime, timedelta, timezone
from threading import Lock

from sqlalchemy import func, select, true

from . import audit, retention
from .models import files, jobs, photos, users, works

LOCAL_TIME = timezone(timedelta(hours=8))
RUN_FIELDS = "id,source,started_at,finished_at,outcome,expired,removed,held,failed,skipped"


def install(conn):
    conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS jj_cleanup_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL CHECK(source IN ('startup','scheduled','manual')),
        started_at TEXT NOT NULL, finished_at TEXT,
        outcome TEXT NOT NULL CHECK(outcome IN ('running','succeeded','partial','failed','interrupted')),
        expired INTEGER, removed INTEGER, held INTEGER, failed INTEGER, skipped INTEGER
    )""")
    # Startup holds the process lock. Never report a crashed run as completed.
    conn.exec_driver_sql("UPDATE jj_cleanup_runs SET outcome='interrupted' WHERE outcome='running'")


class CleanupRunner:
    """One sweep at a time per locked data directory. File-level checks stay in retention."""

    def __init__(self, engine, root):
        self.engine = engine
        self.root = root
        self.lock = Lock()

    def run(self, source, actor=None):
        if (source == "manual") != (actor is not None):
            raise ValueError("A manual sweep requires an administrator")
        if not self.lock.acquire(blocking=False):
            return None
        try:
            with retention._write(self.engine) as conn:
                run_id = conn.exec_driver_sql(
                    "INSERT INTO jj_cleanup_runs(source,started_at,outcome) VALUES (?,?,'running')",
                    (source, retention.utc_string()),
                ).lastrowid
                event = audit.cleanup_started(conn, actor) if actor else None
            stats = {}
            outcome = "failed"
            try:
                stats = retention.sweep(self.engine, self.root)
                outcome = "partial" if stats["failed"] or stats["held"] else "succeeded"
            finally:
                values = tuple(
                    stats.get(k) for k in ("expired", "removed", "held", "failed", "skipped")
                )
                with retention._write(self.engine) as conn:
                    conn.exec_driver_sql(
                        """UPDATE jj_cleanup_runs SET finished_at=?, outcome=?, expired=?, removed=?,
                            held=?, failed=?, skipped=? WHERE id=?""",
                        (retention.utc_string(), outcome, *values, run_id),
                    )
                    if event is not None:
                        audit.cleanup_finished(conn, event, outcome == "succeeded")
            return {"id": run_id, "outcome": outcome, **stats}
        finally:
            self.lock.release()


def runs(conn, page, page_size):
    total = conn.exec_driver_sql("SELECT count(*) FROM jj_cleanup_runs").scalar_one()
    entries = conn.exec_driver_sql(
        f"SELECT {RUN_FIELDS} FROM jj_cleanup_runs ORDER BY id DESC LIMIT ? OFFSET ?",
        (page_size, (page - 1) * page_size),
    ).mappings()
    return {
        "items": [dict(r) for r in entries],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def production(conn, now):
    # One job may produce several files. Count the job once, even if later archived.
    stats = dict(
        conn.exec_driver_sql(
            """SELECT count(*) FILTER (WHERE mock=0) AS total,
             count(*) FILTER (WHERE mock=1) AS mock,
             count(*) FILTER (WHERE mock=0 AND status='succeeded') AS succeeded,
             count(*) FILTER (WHERE mock=0 AND status='failed') AS failed,
             count(*) FILTER (WHERE mock=0 AND status IN ('queued','running')) AS processing,
             count(*) FILTER (WHERE mock=0 AND status='unknown') AS uncertain
        FROM jobs"""
        )
        .mappings()
        .one()
    )
    completed = stats["failed"] + stats["succeeded"]
    stats["success_rate"] = round(100 * stats["succeeded"] / completed, 1) if completed else None
    today = now.astimezone(LOCAL_TIME).date()
    first = today - timedelta(days=6)
    start = retention.utc_string(datetime.combine(first, datetime.min.time(), LOCAL_TIME))
    counts = dict(
        conn.exec_driver_sql(
            """SELECT date(created_at,'+8 hours') day, count(*) FROM jobs
        WHERE mock=0 AND created_at>=? AND created_at<=? GROUP BY day""",
            (start, retention.utc_string(now)),
        ).all()
    )
    stats["days"] = [
        {"date": day, "count": counts.get(day, 0)}
        for day in ((first + timedelta(days=i)).isoformat() for i in range(7))
    ]
    return stats


def overview(conn, *, auto_running):
    now = datetime.now(UTC)
    cleanup = audit.cleanup_counts(conn, now)
    latest = (
        conn.exec_driver_sql(
            f"SELECT {RUN_FIELDS} FROM jj_cleanup_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1"
        )
        .mappings()
        .first()
    )
    cleanup.update(
        latest=dict(latest) if latest is not None else None,
        running=bool(
            conn.exec_driver_sql(
                "SELECT EXISTS(SELECT 1 FROM jj_cleanup_runs WHERE outcome='running')"
            ).scalar_one()
        ),
        auto_running=auto_running,
        retention_days=retention.RETENTION_DAYS,
        interval_seconds=retention.INTERVAL,
        batch_size=retention.BATCH_SIZE,
        expiring_24h=conn.exec_driver_sql(
            "SELECT count(*) FROM jj_deadlines WHERE expires_at>? AND expires_at<=?",
            (
                retention.utc_string(now),
                retention.utc_string(now + timedelta(hours=24)),
            ),
        ).scalar_one(),
    )
    snapshot = {
        "as_of": retention.utc_string(now),
        "users": conn.scalar(
            select(func.count()).select_from(users).where(users.c.is_admin.is_(False))
        ),
        # Count unique stored files, not references or template material.
        "storage_bytes": conn.scalar(
            select(func.coalesce(func.sum(files.c.size_bytes), 0)).where(
                files.c.user_id.is_not(None)
            )
        ),
        "production": production(conn, now),
        "cleanup": cleanup,
    }
    for resource in (photos, works):
        snapshot[resource.name] = conn.scalar(
            select(func.count()).select_from(resource).where(retention.visible(resource, now=now))
        )
    return snapshot


def directory(conn, q, page, page_size):
    now = datetime.now(UTC)
    # Page first; per-user counts use indexed keys. No private file or account details.
    matches = true()
    if q.strip():
        matches &= users.c.username.icontains(
            q.strip(), autoescape=True
        ) | users.c.nickname.icontains(q.strip(), autoescape=True)
    total = conn.scalar(select(func.count()).select_from(users).where(matches))

    def count(resource, condition):
        return (
            select(func.count())
            .select_from(resource)
            .where(resource.c.user_id == users.c.id, condition)
            .correlate(users)
            .scalar_subquery()
            .label(resource.name)
        )

    query = (
        select(
            users.c.id,
            users.c.nickname,
            users.c.is_admin,
            users.c.disabled,
            users.c.username,
            users.c.created_at,
            count(photos, retention.visible(photos, now=now)),
            count(works, retention.visible(works, now=now)),
            count(jobs, jobs.c.mock.is_(False)),
            select(func.coalesce(func.sum(files.c.size_bytes), 0))
            .where(files.c.user_id == users.c.id)
            .correlate(users)
            .scalar_subquery()
            .label("storage_bytes"),
        )
        .where(matches)
        .order_by(users.c.created_at.desc(), users.c.id.desc())
    )
    entries = conn.execute(query.limit(page_size).offset((page - 1) * page_size)).mappings()
    return {
        "items": [dict(r) for r in entries],
        "total": total,
        "page": page,
        "page_size": page_size,
    }
