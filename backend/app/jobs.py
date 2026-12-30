import asyncio
import json
import logging
import shutil
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select

from . import qwen_provider, retention, quality
from .db import write
from .models import api_usage, files, job_inputs, jobs, utc, uuid, works
from .storage import drop_inputs, release_files, unlink_files

logger = logging.getLogger(__name__)
LIMITS = {"id_photo": 1, "virtual_tryon": 1, "portrait": 2}


def attempt_filter(job):
    return (
        jobs.c.id == job["id"],
        jobs.c.user_id == job["user_id"],
        jobs.c.attempt_id == job["attempt_id"],
        jobs.c.status == "running",
    )


def output_record(path, kind):
    with Image.open(path) as image:
        return {
            "kind": kind,
            "path": path,
            "mime_type": Image.MIME[image.format],
            "width": image.width,
            "height": image.height,
        }


def mock_outputs(person, directory):
    target = directory / "mock.png"
    with Image.open(person) as image:
        image.save(target, "PNG")
    return [output_record(target, "mock_preview")]


def local_id_photo(person, directory, params):
    # Importing the CPU inference libraries can itself be slow on Windows.
    from .hivision_adapter import run_id_photo

    return run_id_photo(person, directory, params)


PORTRAIT_SECONDS = 180


class PortraitTimeout(TimeoutError):
    """Deadline measured from dispatch, independent of provider/billing state."""


def portrait_deadline(started_at):
    return datetime.fromisoformat(started_at) + timedelta(seconds=PORTRAIT_SECONDS)


class Scheduler:
    def __init__(self, engine, settings, client):
        self.engine = engine
        self.settings = settings
        self.client = client
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hivision")
        self.active = {}

    def recover(self):
        tickets = []
        with write(self.engine) as conn:
            for job in (
                conn.execute(select(jobs).where(jobs.c.status == "running")).mappings().all()
            ):
                if job["external_task_id"] or job["step"] == "gpu_submitting":
                    continue
                if job["step"] == "submitting":
                    self.failure(conn, job, "unknown", "上次提交结果未知，需核对供应商记录")
                elif job["deleted_at"]:
                    self.failure(conn, job, "cancelled", "任务已删除")
                else:
                    conn.execute(
                        jobs.update()
                        .where(*attempt_filter(job))
                        .values(
                            status="queued",
                            step="queued",
                            attempt_id=None,
                            updated_at=utc(),
                        )
                    )
                if job["deleted_at"]:
                    tickets.extend(release_files(conn, drop_inputs(conn, job["id"])))
        retention.drain(self.engine, self.settings.data, tickets)

    async def loop(self):
        try:
            while True:
                for jid, (kind, task) in list(self.active.items()):
                    if task.done():
                        del self.active[jid]
                        error = task.exception()
                        if error is not None:
                            logger.error(
                                "Job %s failed (%s)\n%s",
                                jid,
                                type(error).__name__,
                                "".join(traceback.format_tb(error.__traceback__)),
                            )
                for kind, limit in LIMITS.items():
                    slots = limit - sum(t == kind for t, _ in self.active.values())
                    if slots == 0:
                        continue
                    with self.engine.connect() as conn:
                        candidates = (
                            conn.execute(
                                select(jobs.c.id)
                                .where(
                                    jobs.c.type == kind,
                                    jobs.c.status.in_(["queued", "running"]),
                                    jobs.c.id.not_in(list(self.active)),
                                )
                                .order_by(jobs.c.created_at, jobs.c.id)
                                .limit(slots)
                            )
                            .scalars()
                            .all()
                        )
                    for jid in candidates:
                        self.active[jid] = (
                            kind,
                            asyncio.create_task(self.execute(jid)),
                        )
                await asyncio.sleep(min(self.settings.poll_seconds, 0.25))
        finally:
            tasks = [task for _, task in self.active.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.pool.shutdown(wait=True, cancel_futures=True)

    def failure(self, conn, job, status, message, *, timed_out=False):
        conn.execute(
            jobs.update()
            .where(*attempt_filter(job))
            .values(
                status=status,
                step="timeout" if timed_out else status,
                error=message,
                updated_at=utc(),
                result_urls=None,
            )
        )
        pending = api_usage.update().where(
            api_usage.c.job_id == job["id"], api_usage.c.state == "reserved"
        )
        if status == "unknown":
            conn.execute(pending.values(state="unknown"))
        else:
            conn.execute(pending.values(state="released", reserved_microyuan=0))

    async def execute(self, jid):
        with write(self.engine) as conn:
            job = dict(conn.execute(select(jobs).where(jobs.c.id == jid)).mappings().one())
            if job["status"] == "queued":
                job.update(
                    status="running",
                    step="preparing",
                    attempt_id=uuid(),
                    updated_at=utc(),
                )
                conn.execute(
                    jobs.update()
                    .where(jobs.c.id == jid, jobs.c.status == "queued")
                    .values(**{k: job[k] for k in ("status", "step", "attempt_id", "updated_at")})
                )
                conn.exec_driver_sql(
                    "INSERT OR IGNORE INTO jj_job_start VALUES (?, ?)", (jid, job["updated_at"])
                )
            elif job["status"] != "running":
                return
            if job["type"] == "portrait":
                started = conn.exec_driver_sql(
                    "SELECT started_at FROM jj_job_start WHERE job_id=?", (jid,)
                ).scalar() or job["updated_at"]
            inputs = conn.execute(
                select(job_inputs.c.role, files.c.path)
                .join(files)
                .where(job_inputs.c.job_id == jid)
                .order_by(job_inputs.c.position)
            ).all()
        root = self.settings.data
        dest = root / "jobs" / jid / job["attempt_id"]
        dest.mkdir(parents=True, exist_ok=True)
        try:
            if job["mock"]:
                outputs = await asyncio.to_thread(mock_outputs, root / dict(inputs)["person"], dest)
            elif job["type"] == "id_photo":
                outputs = await asyncio.get_running_loop().run_in_executor(
                    self.pool,
                    local_id_photo,
                    root / dict(inputs)["person"],
                    dest,
                    job["params"],
                )
            elif job["type"] == "virtual_tryon":
                outputs = await self.tryon(job, dict(inputs), dest)
            else:
                deadline = portrait_deadline(started)
                remaining = (deadline - datetime.now(UTC)).total_seconds()
                if remaining <= 0:
                    raise PortraitTimeout()
                timer = asyncio.timeout(remaining)
                try:
                    async with timer:
                        outputs = await self.portrait(job, inputs, dest, deadline)
                except TimeoutError as exc:
                    if timer.expired():
                        # Windows event-loop timers can fire a clock tick early.
                        # Do not record timeout until past the persisted millisecond deadline.
                        while (left := (deadline - datetime.now(UTC)).total_seconds()) >= -0.001:
                            await asyncio.sleep(max(0.016, left + 0.002))
                        raise PortraitTimeout() from exc
                    raise
                if datetime.now(UTC) > deadline:
                    raise PortraitTimeout()
            self.publish(job, dest, outputs)
        except Exception as exc:
            # This is the job boundary. Persist the failure without logging signed URLs or photo data.
            name = type(exc).__name__
            with write(self.engine) as conn:
                current = (
                    conn.execute(select(jobs).where(*attempt_filter(job))).mappings().one_or_none()
                )
                if current is not None:
                    uncertain = current["type"] == "portrait" and current["step"] in {
                        "submitting",
                        "polling",
                    }
                    rejected = (
                        isinstance(exc, httpx.HTTPStatusError)
                        and exc.response.status_code in {400, 401, 403, 413, 422, 429}
                        and current["step"] == "submitting"
                    )
                    status = "unknown" if uncertain and not rejected else "failed"
                    message = "云端受理或用量待核对" if status == "unknown" else "任务执行失败"
                    if isinstance(exc, ValueError) and current["step"] in {
                        "preparing",
                        "gpu_polling",
                        "provider_failed",
                    }:
                        message = str(exc)
                    elif isinstance(exc, httpx.HTTPStatusError):
                        message += f"，HTTP {exc.response.status_code}"
                    if isinstance(exc, PortraitTimeout):
                        self.failure(conn, current, status, "写真处理超时（执行时限 180 秒）",
                                     timed_out=True)
                    else:
                        self.failure(conn, current, status, f"{message} ({name})")
            self.clean_attempt(jid, dest)
            raise
        self.clean_attempt(jid, dest)

    def clean_attempt(self, jid, dest):
        with write(self.engine) as conn:
            deleted = conn.scalar(select(jobs.c.deleted_at).where(jobs.c.id == jid))
            if deleted:
                tickets = release_files(conn, drop_inputs(conn, jid))
            else:
                # Retry pending revocations as soon as the last active reader finishes.
                tickets = conn.exec_driver_sql(
                    "SELECT DISTINCT q.ticket FROM jj_reclaim q JOIN job_inputs i "
                    "ON q.file_id=i.file_id WHERE q.cleaned_at IS NULL AND i.job_id=?", (jid,)
                ).scalars().all()
        retention.drain(self.engine, self.settings.data, tickets)
        dest.resolve().relative_to((self.settings.data / "jobs").resolve())
        shutil.rmtree(dest)

    def publish(self, job, directory, outputs):
        root = self.settings.data
        moved = []
        try:
            with write(self.engine) as conn:
                matched = conn.execute(
                    jobs.update()
                    .where(*attempt_filter(job), jobs.c.deleted_at.is_(None))
                    .values(
                        status="succeeded",
                        step="done",
                        output_count=len(outputs),
                        updated_at=utc(),
                        result_urls=None,
                    )
                ).rowcount
                if not matched:
                    conn.execute(
                        jobs.update()
                        .where(*attempt_filter(job), jobs.c.deleted_at.is_not(None))
                        .values(
                            status="cancelled",
                            step="deleted",
                            updated_at=utc(),
                            result_urls=None,
                        )
                    )
                    return
                for index, record in enumerate(outputs):
                    source = Path(record["path"]).resolve()
                    source.relative_to(directory.resolve())
                    fid = uuid()
                    target = root / "works" / job["user_id"] / (fid + source.suffix)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    source.replace(target)
                    rel = target.relative_to(root).as_posix()
                    moved.append(rel)
                    conn.execute(
                        files.insert().values(
                            id=fid,
                            user_id=job["user_id"],
                            path=rel,
                            size_bytes=target.stat().st_size,
                            **{k: record[k] for k in ("mime_type", "width", "height")},
                        )
                    )
                    conn.execute(
                        works.insert().values(
                            user_id=job["user_id"],
                            job_id=job["id"],
                            file_id=fid,
                            position=index,
                            kind=record["kind"],
                        )
                    )
        except Exception:
            unlink_files(root, moved)
            raise

    def update(self, job, **changes):
        with write(self.engine) as conn:
            conn.execute(
                jobs.update().where(*attempt_filter(job)).values(updated_at=utc(), **changes)
            )
        job.update(changes)

    async def tryon(self, job, inputs, directory):
        url = self.settings.gpu_url + "/internal/executions"
        headers = {"Authorization": "Bearer " + self.settings.worker_token}
        completion = directory / "done.json"
        if job["step"] == "gpu_submitting" and not completion.is_file():
            raise RuntimeError("GPU submission was interrupted before its execution ID was saved")
        if not job["external_task_id"] and job["step"] != "gpu_submitting":
            self.update(job, step="gpu_submitting")
            body = dict(
                job_id=job["id"],
                attempt_id=job["attempt_id"],
                person_rel_path=inputs["person"],
                garment_rel_path=inputs["garment"],
                output_rel_dir=directory.relative_to(self.settings.data).as_posix(),
                **job["params"],
            )
            response = await self.client.post(url, headers=headers, json=body)
            response.raise_for_status()
            self.update(
                job,
                external_task_id=response.json()["execution_id"],
                step="gpu_polling",
            )
        deadline = datetime.fromisoformat(job["updated_at"]) + timedelta(minutes=15)
        while True:
            if completion.is_file():
                result = json.loads(completion.read_text("utf-8"))
                if result["job_id"] != job["id"] or result["attempt_id"] != job["attempt_id"]:
                    raise ValueError("GPU completion belongs to a different attempt")
            else:
                response = await self.client.get(
                    url + "/" + job["external_task_id"], headers=headers
                )
                response.raise_for_status()
                result = response.json()
            completed = result.get("sample_step")
            if isinstance(completed, int) and (job.get("sample_step") or 0) < completed <= job["params"]["num_timesteps"]:
                self.update(job, sample_step=completed)
            if result["status"] == "succeeded":
                path = (self.settings.data / result["output_rel_path"]).resolve()
                path.relative_to(directory.resolve())
                await asyncio.to_thread(quality.label_portrait, path)
                return [output_record(path, "tryon")]
            if result["status"] == "failed":
                raise ValueError(f"GPU 执行失败：{result['error']}")
            if datetime.now(UTC) >= deadline:
                raise TimeoutError("GPU task exceeded its time limit")
            await asyncio.sleep(self.settings.poll_seconds)

    async def portrait(self, job, inputs, directory, deadline):
        settings = self.settings
        params = job["params"]
        with self.engine.connect() as conn:
            model = conn.scalar(select(api_usage.c.model).where(api_usage.c.job_id == job["id"]))
        if not job["external_task_id"]:
            refs = []
            for i, item in enumerate(inputs):
                _, uri = await asyncio.to_thread(
                    qwen_provider.preprocess_reference_image,
                    settings.data / item.path,
                    directory / f"reference-{i}.jpg",
                )
                refs.append(uri)
            with write(self.engine) as conn:
                if not settings.portrait_enabled():
                    raise ValueError("Portrait submissions closed")
                if datetime.now(UTC) >= deadline:
                    raise PortraitTimeout()
                live = conn.execute(
                    jobs.update()
                    .where(*attempt_filter(job), jobs.c.deleted_at.is_(None))
                    .values(step="submitting", updated_at=utc())
                ).rowcount
                if not live:
                    self.failure(conn, job, "cancelled", "任务已删除")
                    return []
            job["step"] = "submitting"
            result = await qwen_provider.submit_portrait(
                self.client,
                settings.api_host,
                settings.api_key,
                model,
                refs,
                params["prompt"],
                params["negative_prompt"],
                params["size"],
                params["n"],
                params["seed"],
            )
            with write(self.engine) as conn:
                conn.execute(
                    jobs.update()
                    .where(*attempt_filter(job))
                    .values(
                        step="polling",
                        external_task_id=result["task_id"],
                        updated_at=utc(),
                    )
                )
                conn.execute(
                    api_usage.update()
                    .where(api_usage.c.job_id == job["id"])
                    .values(request_id=result["request_id"])
                )
            job.update(external_task_id=result["task_id"], step="polling", updated_at=utc())

        while job["step"] == "polling":
            result = await self.retry_read(
                deadline,
                qwen_provider.poll_portrait,
                self.client,
                settings.api_host,
                settings.api_key,
                job["external_task_id"],
            )
            status = result["status"].upper()
            if status == "SUCCEEDED":
                usage = result["usage"]
                amount = qwen_provider.estimate_portrait_microyuan(
                    usage["input_image_count"], usage["output_image_count"]
                )
                with write(self.engine) as conn:
                    conn.execute(
                        api_usage.update()
                        .where(api_usage.c.job_id == job["id"])
                        .values(
                            state="settled",
                            reserved_microyuan=0,
                            settled_microyuan=amount,
                            usage=usage,
                        )
                    )
                    conn.execute(
                        jobs.update()
                        .where(*attempt_filter(job))
                        .values(
                            step="downloading",
                            result_urls=result["image_urls"],
                            updated_at=utc(),
                        )
                    )
                job.update(step="downloading", result_urls=result["image_urls"])
            elif status in {"FAILED", "CANCELED", "CANCELLED"}:
                self.update(job, step="provider_failed")
                raise RuntimeError("Provider reported terminal failure")
            elif status in {"PENDING", "QUEUED", "RUNNING"}:
                if datetime.now(UTC) >= deadline:
                    raise PortraitTimeout()
                await asyncio.sleep(settings.poll_seconds)
            else:
                raise RuntimeError("Unknown provider status")
        with self.engine.connect() as conn:
            if conn.scalar(select(jobs.c.deleted_at).where(jobs.c.id == job["id"])):
                return []
        outputs = []
        last_error = None
        for i, url in enumerate(job["result_urls"]):
            path = directory / f"portrait-{i}.png"
            try:
                if not path.is_file():
                    await self.retry_read(
                        deadline,
                        qwen_provider.download_portrait_image,
                        self.client,
                        url,
                        path,
                        max_attempts=3,
                    )
                await asyncio.to_thread(quality.label_portrait, path)
                outputs.append(output_record(path, "portrait"))
            except (httpx.HTTPError, UnidentifiedImageError) as exc:
                logger.warning(
                    "Job %s output %d unavailable (%s)",
                    job["id"],
                    i,
                    type(exc).__name__,
                )
                last_error = exc
        if not outputs and last_error is not None:
            raise last_error
        return outputs

    async def retry_read(self, deadline, operation, *args, max_attempts=None):
        attempts = 0
        while True:
            attempts += 1
            try:
                return await operation(*args)
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code < 500
                    and exc.response.status_code != 429
                ):
                    raise
                if datetime.now(UTC) >= deadline or attempts == max_attempts:
                    raise
                logger.warning("Retrying %s after %s", operation.__name__, type(exc).__name__)
                await asyncio.sleep(self.settings.poll_seconds)
# JJ-A04-v1 7bac2a5650bae25d55f08e0db44fa0cffa39a58a 8470de19c6ce0295c5b772cd73578bd3e93c142bbd8bd7a6cce7342f5963d342
