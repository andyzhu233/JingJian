"""Member access and rolling login limits. All changes use the site's SQLite write lock."""

import hashlib
import json
import math
from time import time as clock

from fastapi import HTTPException
from sqlalchemy import exists, select

from .models import users

WINDOW_SECONDS = 15 * 60
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60


def install(conn):
    """Adopt the Studio 0002_studio schema. Only users.disabled controls account access."""
    if conn.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jj_disabled_accounts'"
    ).first():
        conn.exec_driver_sql("""UPDATE users SET disabled=1 WHERE is_admin=0
          AND id IN (SELECT user_id FROM jj_disabled_accounts)""")
        conn.exec_driver_sql(
            "DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE disabled=1)"
        )
        if conn.exec_driver_sql("""SELECT 1 FROM jj_disabled_accounts d LEFT JOIN users u ON u.id=d.user_id
             WHERE u.id IS NULL OR u.disabled=0 LIMIT 1""").first():
            raise RuntimeError("Cannot safely migrate previous disabled accounts")
        conn.exec_driver_sql("DROP TABLE jj_disabled_accounts")
    conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS jj_login_limits(
        account_key TEXT PRIMARY KEY, failures TEXT NOT NULL,
        locked_until REAL NOT NULL, expires_at REAL NOT NULL)""")
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS jj_limits_expiry ON jj_login_limits(expires_at)"
    )
    conn.exec_driver_sql("DELETE FROM jj_login_limits WHERE expires_at<=?", (clock(),))


def enabled(user_id):
    return ~exists(select(users.c.id).where(users.c.id == user_id, users.c.disabled.is_(True)))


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
