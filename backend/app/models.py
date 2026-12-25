from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
)

metadata = MetaData()


def uuid():
    return str(uuid4())


def utc(dt=None):
    return (dt or datetime.now(UTC)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def pk():
    return Column("id", String(36), primary_key=True, default=uuid)


def fk(name, table, nullable=False):
    return Column(name, String(36), ForeignKey(f"{table}.id"), nullable=nullable, index=True)


def created():
    return Column("created_at", String, nullable=False, default=utc)


users = Table(
    "users",
    metadata,
    pk(),
    Column("username", String, nullable=False, unique=True),
    Column("nickname", String(32)),
    Column("avatar", String),
    Column("disabled", Boolean, nullable=False, server_default="0"),
    Column("password_hash", String, nullable=False),
    Column("is_admin", Boolean, nullable=False, default=False),
    created(),
)
sessions = Table(
    "sessions",
    metadata,
    pk(),
    fk("user_id", "users", True),
    Column("token_hash", String, nullable=False, unique=True),
    Column("csrf_token", String, nullable=False),
    Column("expires_at", String, nullable=False),
)
files = Table(
    "files",
    metadata,
    pk(),
    fk("user_id", "users", True),
    Column("path", String, nullable=False, unique=True),
    Column("mime_type", String, nullable=False),
    Column("width", Integer, nullable=False),
    Column("height", Integer, nullable=False),
    Column("size_bytes", Integer, nullable=False),
    created(),
)
photos = Table(
    "photos",
    metadata,
    pk(),
    fk("user_id", "users"),
    fk("file_id", "files"),
    Column("name", String, nullable=False),
    created(),
)
templates = Table(
    "templates",
    metadata,
    pk(),
    Column("type", String, nullable=False),
    Column("name", String, nullable=False),
    Column("params", JSON, nullable=False),
    fk("asset_file_id", "files", True),
    Column("available", Boolean, nullable=False),
    created(),
)
jobs = Table(
    "jobs",
    metadata,
    pk(),
    fk("user_id", "users"),
    Column("type", String, nullable=False),
    Column("status", String, nullable=False),
    Column("sample_step", Integer),
    Column("step", String, nullable=False),
    Column("attempt_id", String(36)),
    Column("idempotency_key", String, nullable=False),
    Column("digest", String, nullable=False),
    Column("params", JSON, nullable=False),
    fk("template_id", "templates", True),
    Column("consent_version", String),
    Column("mock", Boolean, nullable=False, default=False),
    Column("external_task_id", String),
    Column("output_count", Integer, nullable=False, default=0),
    Column("result_urls", JSON),
    Column("error", String),
    Column("deleted_at", String),
    Column("updated_at", String, nullable=False, default=utc),
    created(),
    UniqueConstraint("user_id", "idempotency_key"),
)
Index("ix_jobs_dispatch", jobs.c.status, jobs.c.type, jobs.c.created_at)
job_inputs = Table(
    "job_inputs",
    metadata,
    pk(),
    fk("job_id", "jobs"),
    fk("file_id", "files"),
    Column("role", String, nullable=False),
    Column("position", Integer, nullable=False),
    UniqueConstraint("job_id", "position"),
)
works = Table(
    "works",
    metadata,
    pk(),
    fk("user_id", "users"),
    fk("job_id", "jobs"),
    fk("file_id", "files"),
    Column("kind", String, nullable=False),
    Column("position", Integer, nullable=False),
    created(),
    UniqueConstraint("job_id", "position"),
)
api_usage = Table(
    "api_usage",
    metadata,
    pk(),
    fk("user_id", "users"),
    fk("job_id", "jobs"),
    Column("provider", String, nullable=False),
    Column("model", String, nullable=False),
    Column("reserved_microyuan", Integer, nullable=False),
    Column("settled_microyuan", Integer, nullable=False, default=0),
    Column("state", String, nullable=False),
    Column("usage", JSON),
    Column("request_id", String),
    created(),
    UniqueConstraint("job_id"),
)
