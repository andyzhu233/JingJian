"""Loopback-only FASHN worker. Run: python -m workers.fashn.server."""

from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from pathlib import Path, PureWindowsPath
from secrets import compare_digest
from threading import Lock
from time import perf_counter
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from workers.fashn import adapter

ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


class ExecutionRequest(BaseModel):
    job_id: str
    attempt_id: str
    person_rel_path: str
    garment_rel_path: str
    output_rel_dir: str
    category: Literal["tops"] = "tops"
    garment_photo_type: Literal["flat-lay", "model"] = "flat-lay"
    num_timesteps: int = 30
    seed: int = 42


def create_app(run_tryon=adapter.run_tryon) -> FastAPI:
    executions = {}
    state_lock = Lock()

    @asynccontextmanager
    async def lifespan(app):
        app.state.data_dir = (ROOT / os.environ.get("DATA_DIR", "data")).resolve()
        app.state.token = os.environ["INTERNAL_WORKER_TOKEN"]
        if not app.state.token:
            raise ValueError("INTERNAL_WORKER_TOKEN must not be empty")
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="fashn") as executor:
            app.state.executor = executor
            yield

    app = FastAPI(lifespan=lifespan)

    async def authorize(authorization: str = Header(default="")):
        if not compare_digest(
            authorization.encode(), f"Bearer {app.state.token}".encode()
        ):
            raise HTTPException(401, "Invalid worker token", headers={"WWW-Authenticate": "Bearer"})

    router = APIRouter(prefix="/internal", dependencies=[Depends(authorize)])

    def resolve_path(value):
        relative = PureWindowsPath(value)
        if relative.drive or relative.root or ".." in relative.parts:
            raise HTTPException(422, "Paths must be relative to DATA_DIR without '..'")
        resolved = (app.state.data_dir / value).resolve()
        if not resolved.is_relative_to(app.state.data_dir):
            raise HTTPException(422, "Path resolves outside DATA_DIR")
        return resolved

    def execute(execution_id, body, person, garment, output_dir):
        started = perf_counter()
        with state_lock:
            executions[execution_id]["status"] = "running"
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            output = output_dir / "result.png"
            def report(count):
                with state_lock:
                    executions[execution_id]["sample_step"] = count

            metadata = run_tryon(
                progress=report,
                person_path=person,
                garment_path=garment,
                output_path=output,
                category=body.category,
                garment_photo_type=body.garment_photo_type,
                num_timesteps=body.num_timesteps,
                seed=body.seed,
            )
            completed = {
                "execution_id": execution_id,
                "status": "succeeded",
                "output_rel_path": output.relative_to(app.state.data_dir).as_posix(),
                "error": None,
                "elapsed_seconds": perf_counter() - started,
            }
            with state_lock:
                if "sample_step" in executions[execution_id]:
                    completed["sample_step"] = executions[execution_id]["sample_step"]
            done = {
                **completed,
                "job_id": body.job_id,
                "attempt_id": body.attempt_id,
                "result": metadata,
            }
            temporary = output_dir / f".done.{execution_id}.json"
            temporary.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, output_dir / "done.json")
            with state_lock:
                executions[execution_id] = completed
        except Exception as error:
            # The task boundary records failure for polling, then preserves the exception.
            with state_lock:
                executions[execution_id].update(
                    status="failed", error=str(error), elapsed_seconds=perf_counter() - started
                )
            logger.exception("FASHN execution %s failed", execution_id)
            raise

    @router.get("/health")
    async def health():
        with state_lock:
            busy = any(e["status"] in ("queued", "running") for e in executions.values())
        return {"status": "ok", "model_loaded": adapter.pipeline is not None, "device": "cuda", "busy": busy}

    @router.post("/executions", status_code=202)
    async def submit(body: ExecutionRequest):
        person = resolve_path(body.person_rel_path)
        garment = resolve_path(body.garment_rel_path)
        output_dir = resolve_path(body.output_rel_dir)
        execution_id = uuid4().hex
        with state_lock:
            executions[execution_id] = {
                "execution_id": execution_id,
                "status": "queued",
                "output_rel_path": None,
                "error": None,
                "elapsed_seconds": None,
            }
        app.state.executor.submit(execute, execution_id, body, person, garment, output_dir)
        return {"execution_id": execution_id, "status": "queued"}

    @router.get("/executions/{execution_id}")
    async def status(execution_id: str):
        with state_lock:
            if execution_id not in executions:
                raise HTTPException(404, "Execution not found")
            return dict(executions[execution_id])

    app.include_router(router)
    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8002)
