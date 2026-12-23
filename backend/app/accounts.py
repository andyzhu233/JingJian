"""Member access and rolling login limits. All changes use the site's SQLite write lock."""

import hashlib
import json
import math
from time import time as clock

from fastapi import HTTPException
from sqlalchemy import column, delete, exists, select, table

from . import audit
from .api import not_found, problem
from .models import sessions, users, utc

WINDOW_SECONDS = 15 * 60
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
BLOCKS = table("jj_disabled_accounts", column("user_id"))


def install(conn):
    conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS jj_disabled_accounts(
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        disabled_at TEXT NOT NULL)""")
    conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS jj_login_limits(
        account_key TEXT PRIMARY KEY, failures TEXT NOT NULL,
        locked_until REAL NOT NULL, expires_at REAL NOT NULL)""")
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS jj_limits_expiry ON jj_login_limits(expires_at)"
    )
    conn.exec_driver_sql("DELETE FROM jj_login_limits WHERE expires_at<=?", (clock(),))


def enabled(user_id):
    return ~exists(select(BLOCKS.c.user_id).where(BLOCKS.c.user_id == user_id))


def key(name):
    # No passwords, raw attempted account names, cookies or IP addresses in these records.
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


def check_limit(conn, name):
    now = clock()
    until = conn.exec_driver_sql(
        "SELECT locked_until FROM jj_login_limits WHERE account_key=?", (key(name),)
    ).scalar()
    if until and until > now:
        raise limited(math.ceil(until - now))


def limited(seconds):
    return HTTPException(
        status_code=429,
        headers={"Retry-After": str(seconds)},
        detail={
            "code": "LOGIN_LIMITED",
            "message": "连续登录失败次数过多，请稍后重试",
            "retry_after": seconds,
        },
    )


def failed_login(conn, name):
    now = clock()
    conn.exec_driver_sql("DELETE FROM jj_login_limits WHERE expires_at<=?", (now,))
    identifier = key(name)
    previous = conn.exec_driver_sql(
        "SELECT failures FROM jj_login_limits WHERE account_key=?", (identifier,)
    ).scalar()
    times = [value for value in json.loads(previous or "[]") if value > now - WINDOW_SECONDS]
    times.append(now)
    delay = LOCK_SECONDS if len(times) >= MAX_FAILURES else 0
    conn.exec_driver_sql(
        """INSERT INTO jj_login_limits VALUES(?,?,?,?)
        ON CONFLICT(account_key) DO UPDATE SET failures=excluded.failures,
        locked_until=excluded.locked_until,expires_at=excluded.expires_at""",
        (
            identifier,
            json.dumps(times),
            now + delay if delay else 0,
            now + (delay or WINDOW_SECONDS),
        ),
    )
    return delay


def clear_limit(conn, name):
    conn.exec_driver_sql("DELETE FROM jj_login_limits WHERE account_key=?", (key(name),))


def set_status(conn, actor, uid, allow, reason):
    row = (
        conn.execute(
            select(users.c.username, users.c.is_admin, enabled(users.c.id).label("enabled")).where(
                users.c.id == uid
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise not_found()
    if row["is_admin"] or uid == actor:
        raise problem(403, "ADMIN_PROTECTED", "无法更改管理员账号状态")
    old = bool(row["enabled"])
    if old == allow:
        return {"id": uid, "enabled": allow, "revoked_sessions": 0, "changed": False}
    if allow:
        conn.exec_driver_sql("DELETE FROM jj_disabled_accounts WHERE user_id=?", (uid,))
    else:
        conn.exec_driver_sql("INSERT INTO jj_disabled_accounts VALUES(?,?)", (uid, utc()))
    # Revoked session IDs must remain invalid after re-enabling.
    revoked = conn.execute(delete(sessions).where(sessions.c.user_id == uid)).rowcount
    clear_limit(conn, row["username"])
    audit.account_status(conn, actor, uid, row["username"], old, allow, reason)
    return {"id": uid, "enabled": allow, "revoked_sessions": revoked, "changed": True}
