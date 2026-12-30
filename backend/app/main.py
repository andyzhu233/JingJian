import asyncio
import os
import secrets
from contextlib import asynccontextmanager, contextmanager, suppress

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from .api import admin, auth, jobs, photos, templates, works
from .billing import Bills
from .billing import router as billing_router
from .config import ROOT, Settings
from .db import initialize, open_engine, passwords
from .jobs import Scheduler
from .management import CleanupRunner
from .retention import maintenance


@contextmanager
def single_instance(data):
    data.mkdir(parents=True, exist_ok=True)
    with (data / "scheduler.lock").open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def create_app(settings=None, *, transport=None):
    config = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(app):
        with single_instance(config.data):
            engine = open_engine(config.data)
            try:
                initialize(engine, config)
                app.state.dummy_password_hash = passwords.hash(secrets.token_urlsafe(24))
                async with httpx.AsyncClient(transport=transport, timeout=30) as client:
                    app.state.settings = config
                    app.state.bills = Bills(config, reload_env=settings is None)
                    app.state.engine = engine
                    app.state.client = client
                    scheduler = Scheduler(engine, config, client)
                    scheduler.recover()
                    stop_cleanup = asyncio.Event()
                    runner = app.state.cleanup_runner = CleanupRunner(engine, config.data)
                    # Catch up before reporting ready. Held files and per-file failures
                    # remain queued; they must not reset the original revocation time.
                    await asyncio.to_thread(runner.run, "startup")
                    dispatch = asyncio.create_task(scheduler.loop())
                    app.state.dispatch = dispatch
                    cleanup = app.state.cleanup_task = asyncio.create_task(
                        maintenance(engine, config.data, stop_cleanup, runner=runner, startup=False)
                    )
                    try:
                        yield
                    finally:
                        stop_cleanup.set()
                        try:
                            dispatch.cancel()
                            with suppress(asyncio.CancelledError):
                                await dispatch
                        finally:
                            await cleanup
            finally:
                engine.dispose()

    app = FastAPI(title="JingJian V2 Backend", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(config.origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token", "Idempotency-Key"],
    )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        error = (
            exc.detail
            if isinstance(exc.detail, dict)
            else {"code": f"HTTP_{exc.status_code}", "message": str(exc.detail)}
        )
        headers = {"Cache-Control": "private, no-store", **(exc.headers or {})}
        return JSONResponse({"error": error}, status_code=exc.status_code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        issue = exc.errors()[0]
        return JSONResponse(
            {
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": issue["msg"],
                    "field": ".".join(map(str, issue["loc"])),
                }
            },
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception):
        return JSONResponse(
            {"error": {"code": "INTERNAL_ERROR", "message": "服务内部错误"}}, status_code=500
        )

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    api = APIRouter(prefix="/api/v1", dependencies=[Depends(auth.browser_session)])
    for module in (auth, photos, templates, jobs, works, admin):
        api.include_router(module.router)
    api.include_router(billing_router)
    app.include_router(api)

    frontend = ROOT / "frontend"
    if (frontend / "index.html").is_file():
        app.mount("/studio", StaticFiles(directory=frontend), name="studio")

        @app.get("/", include_in_schema=False)
        def home():
            return FileResponse(frontend / "index.html")

    return app


app = create_app()
