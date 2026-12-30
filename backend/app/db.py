import base64
import json
import secrets
import shutil
from contextlib import contextmanager

from alembic import command
from alembic.config import Config
from argon2 import PasswordHasher
from sqlalchemy import URL, create_engine, event, func, select

from . import accounts, audit, catalog, management, retention
from .config import ROOT
from .models import files, templates, users

passwords = PasswordHasher()


def open_engine(data):
    data.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        URL.create("sqlite", database=str(data / "jingjian.sqlite3")),
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def configure(connection, _):
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")

    return engine


@contextmanager
def write(engine):
    with engine.connect() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn
        conn.commit()


def initialize(engine, settings):
    config = Config(str(ROOT / "backend/alembic.ini"))
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")
    data = settings.data
    manifest = json.loads((ROOT / "assets/manifest.json").read_text("utf-8"))
    with write(engine) as conn:
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS jj_job_start (job_id TEXT PRIMARY KEY "
            "REFERENCES jobs(id) ON DELETE CASCADE, started_at TEXT NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS jj_trial_usage ("
            "root_job_id TEXT PRIMARY KEY REFERENCES jobs(id), "
            "user_id TEXT NOT NULL REFERENCES users(id), day TEXT NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS jj_trial_day ON jj_trial_usage(user_id,day)"
        )
        retention.install(conn)
        audit.install(conn)
        accounts.install(conn)
        management.install(conn)
        if not settings.data.joinpath("portrait-switch.json").exists():
            settings.set_portrait_enabled(True)
        if not conn.scalar(select(users.c.id).where(users.c.is_admin.is_(True)).limit(1)):
            password = settings.admin_password or secrets.token_urlsafe(24)
            conn.execute(
                users.insert().values(
                    username="admin",
                    password_hash=passwords.hash(password),
                    is_admin=True,
                )
            )
            if not settings.admin_password:
                secret = data / "secrets/admin-init.txt"
                secret.parent.mkdir(parents=True, exist_ok=True)
                secret.write_text(f"admin\n{password}\n", encoding="utf-8")
        for asset in manifest["assets"]:
            if conn.scalar(select(files.c.id).where(files.c.id == asset["id"])):
                continue
            path = data / asset["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            if "source_file" in asset:
                shutil.copyfile(ROOT / asset["source_file"], path)
            else:
                path.write_bytes(base64.b64decode(asset["png_base64"]))
            conn.execute(
                files.insert().values(
                    id=asset["id"],
                    path=asset["path"],
                    mime_type=asset.get("mime_type", "image/png"),
                    width=asset["width"],
                    height=asset["height"],
                    size_bytes=path.stat().st_size,
                )
            )
        for item in manifest["templates"]:
            if not conn.scalar(select(templates.c.id).where(templates.c.id == item["id"])):
                conn.execute(templates.insert().values(**item))
        catalog.install(conn)


def paginate(conn, query, page, page_size):
    total = conn.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    return {
        "items": [
            dict(row)
            for row in conn.execute(
                query.limit(page_size).offset((page - 1) * page_size)
            ).mappings()
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }
