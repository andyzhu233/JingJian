import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import audit
from ..config import COOKIE
from ..db import passwords, write
from ..models import sessions, users, utc, uuid
from . import problem

router = APIRouter(prefix="/auth")


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=80, pattern=r"^\S(?:.*\S)?$")
    password: str = Field(min_length=1, max_length=256)


def browser_session(request: Request):
    cookie = request.cookies.get(COOKIE, "")
    token_hash = hashlib.sha256(cookie.encode()).hexdigest()
    with request.app.state.engine.connect() as conn:
        current = (
            conn.execute(
                select(sessions).where(sessions.c.token_hash == token_hash, sessions.c.expires_at > utc())
            )
            .mappings()
            .one_or_none()
        )
    request.state.session = current
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        if request.headers.get("origin") not in request.app.state.settings.origins:
            raise problem(403, "INVALID_ORIGIN", "请求来源不在允许列表")
        supplied = request.headers.get("x-csrf-token", "").encode()
        if current is None or not secrets.compare_digest(supplied, current["csrf_token"].encode()):
            raise problem(403, "INVALID_CSRF", "请刷新会话后重试")


def user_id(request: Request):
    current = request.state.session
    if current is None or current["user_id"] is None:
        raise problem(401, "UNAUTHENTICATED", "请先登录")
    return current["user_id"]


def admin_id(request: Request):
    uid = user_id(request)
    with request.app.state.engine.connect() as conn:
        if not conn.scalar(select(users.c.is_admin).where(users.c.id == uid)):
            raise problem(403, "FORBIDDEN", "需要管理员权限")
    return uid


def public_user(conn, uid):
    if uid is None:
        return None
    return dict(
        conn.execute(select(users.c.id, users.c.username, users.c.is_admin).where(users.c.id == uid))
        .mappings()
        .one()
    )


def rotate(conn, request, response, uid):
    conn.execute(sessions.delete().where(sessions.c.expires_at <= utc()))
    current = request.state.session
    if current is not None:
        conn.execute(sessions.delete().where(sessions.c.id == current["id"]))
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    conn.execute(
        sessions.insert().values(
            user_id=uid,
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            csrf_token=csrf,
            expires_at=utc(datetime.now(UTC) + timedelta(days=7)),
        )
    )
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,
        secure=request.app.state.settings.secure_cookie,
        samesite="lax",
        max_age=604800,
        path="/",
    )
    return {"user": public_user(conn, uid), "csrf_token": csrf}


@router.get("/session")
def session(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if request.state.session is None:
        with write(request.app.state.engine) as conn:
            return rotate(conn, request, response, None)
    current = request.state.session
    with request.app.state.engine.connect() as conn:
        return {"user": public_user(conn, current["user_id"]), "csrf_token": current["csrf_token"]}


@router.post("/register", status_code=201)
def register(body: Credentials, request: Request, response: Response):
    if len(body.password) < 8:
        raise problem(422, "INVALID_PASSWORD", "密码至少八个字符", "password")
    hashed = passwords.hash(body.password)
    with write(request.app.state.engine) as conn:
        if conn.scalar(select(users.c.id).where(users.c.username == body.username)):
            raise problem(409, "USERNAME_TAKEN", "用户名已存在")
        uid = uuid()
        conn.execute(users.insert().values(id=uid, username=body.username, password_hash=hashed))
        return rotate(conn, request, response, uid)


@router.post("/login")
def login(body: Credentials, request: Request, response: Response):
    with request.app.state.engine.connect() as conn:
        account = (
            conn.execute(select(users).where(users.c.username == body.username)).mappings().one_or_none()
        )
    if account is None:
        raise problem(401, "INVALID_CREDENTIALS", "用户名或密码有误")
    try:
        passwords.verify(account["password_hash"], body.password)
    except VerifyMismatchError:
        raise problem(401, "INVALID_CREDENTIALS", "用户名或密码有误") from None
    with write(request.app.state.engine) as conn:
        if account["is_admin"]:
            audit.admin_login(conn, account["id"])
        return rotate(conn, request, response, account["id"])


@router.post("/logout")
def logout(request: Request, response: Response):
    with write(request.app.state.engine) as conn:
        return rotate(conn, request, response, None)
# JJ-A04-v1 ee0b4a38ca2543f6a49661f8ab95f0d8174974e6 335a65f57fbd2d3e22314446f7396248cf4267ad8724df703df51c17af53d510
