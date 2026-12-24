import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from io import BytesIO

from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, Request, Response, UploadFile
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import accounts, audit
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
                select(sessions).where(
                    sessions.c.token_hash == token_hash,
                    sessions.c.expires_at > utc(),
                    accounts.enabled(sessions.c.user_id),
                )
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
        conn.execute(
            select(
                users.c.id, users.c.username, users.c.is_admin, users.c.nickname, users.c.avatar
            ).where(users.c.id == uid)
        )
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
        accounts.clear_limit(conn, body.username)
        return rotate(conn, request, response, uid)


@router.post("/login")
def login(body: Credentials, request: Request, response: Response):
    with request.app.state.engine.connect() as conn:
        accounts.check_limit(conn, body.username)
        account = (
            conn.execute(select(users).where(users.c.username == body.username))
            .mappings()
            .one_or_none()
        )
    try:
        password_hash = (
            account["password_hash"] if account else request.app.state.dummy_password_hash
        )
        valid = passwords.verify(password_hash, body.password) and account is not None
    except VerifyMismatchError:
        valid = False
    # Do not hold the writer lock while Argon2 runs. Re-check locks and restrictions
    # before rotating the cookie so a concurrent disable takes precedence.
    with write(request.app.state.engine) as conn:
        accounts.check_limit(conn, body.username)
        if valid:
            active = conn.scalar(
                select(users.c.id).where(
                    users.c.id == account["id"],
                    users.c.disabled.is_(False),
                    users.c.password_hash == account["password_hash"],
                )
            )
            if not active:
                raise problem(403, "LOGIN_DISABLED", "账号已停用或密码已修改")
            accounts.clear_limit(conn, body.username)
            if account["is_admin"]:
                audit.admin_login(conn, account["id"])
            return rotate(conn, request, response, account["id"])
        delay = accounts.failed_login(conn, body.username)
    # Raising before commit would roll back the failure counter.
    if delay:
        raise accounts.limited(delay)
    raise problem(401, "INVALID_CREDENTIALS", "用户名或密码有误")


@router.post("/logout")
def logout(request: Request, response: Response):
    with write(request.app.state.engine) as conn:
        return rotate(conn, request, response, None)


class Profile(BaseModel):
    nickname: str = Field(max_length=32)
    clear_avatar: bool = False


@router.patch("/profile")
def profile(body: Profile, request: Request, uid: str = Depends(user_id)):
    fields = {"nickname": body.nickname.strip() or None}
    if body.clear_avatar:
        fields["avatar"] = None
    with write(request.app.state.engine) as conn:
        conn.execute(users.update().where(users.c.id == uid).values(**fields))
        return public_user(conn, uid)


@router.post("/avatar")
def avatar(file: UploadFile, request: Request, uid: str = Depends(user_id)):
    raw = file.file.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        raise problem(413, "AVATAR_SIZE", "头像不能超过 5 MB")
    try:
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as im:
            if im.width * im.height > 16_000_000:
                raise ValueError
            icon = ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"), (160, 160))
            icon.info.clear()
            output = BytesIO()
            icon.save(output, format="JPEG", quality=88)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise problem(
            422, "AVATAR_INVALID", "请使用 1600 万像素以内的 JPG、PNG 或 WebP 图片"
        ) from exc
    image = "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")
    with write(request.app.state.engine) as conn:
        conn.execute(users.update().where(users.c.id == uid).values(avatar=image))
        return public_user(conn, uid)


class PasswordChange(BaseModel):
    current: str = Field(min_length=1, max_length=256)
    replacement: str = Field(min_length=8, max_length=256)


@router.post("/password")
def change_password(
    body: PasswordChange, request: Request, response: Response, uid: str = Depends(user_id)
):
    with request.app.state.engine.connect() as conn:
        previous = conn.scalar(select(users.c.password_hash).where(users.c.id == uid))
    try:
        passwords.verify(previous, body.current)
    except VerifyMismatchError as exc:
        raise problem(403, "WRONG_PASSWORD", "当前密码不正确") from exc
    hashed = passwords.hash(body.replacement)
    with write(request.app.state.engine) as conn:
        changed = conn.execute(
            users.update()
            .where(
                users.c.id == uid, users.c.password_hash == previous, users.c.disabled.is_(False)
            )
            .values(password_hash=hashed)
        )
        if not changed.rowcount:
            raise problem(409, "ACCOUNT_CHANGED", "账号已变更，请重新登录")
        conn.execute(sessions.delete().where(sessions.c.user_id == uid))
        return rotate(conn, request, response, uid)
