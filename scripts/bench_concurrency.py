"""Run the N01 exercise on a NEW loopback service, with 50 sessions and 10 real CPU jobs.

Only isolated, non-billable ID photos are supported. No target URL or live database
is accepted. The output directory holds aggregates and anonymous measurements only.
"""

import argparse
import asyncio
import csv
import json
import math
import os
import platform
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import AsyncExitStack, closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = 50
TASKS = 10


def system_label():
    # Python 3.11 can report Windows 11 as "10". Record the actual OS build instead.
    if sys.platform == "win32":
        return f"Windows (build {sys.getwindowsversion().build})"
    return f"{platform.system()} {platform.release()}"


def metrics(values):
    data = sorted(values)

    def q(f):
        return data[math.ceil(len(data) * f) - 1] if data else None

    return {"count": len(data), "p50_ms": q(0.5), "p95_ms": q(0.95), "max_ms": q(1)}


def evaluate(rows, jobs):
    reads = [r["ms"] for r in rows if r["route"] not in ("submit", "download", "poll")]
    return {
        "all_requests_ok": bool(rows) and all(200 <= r["status"] < 300 for r in rows),
        "non_inference_p95_within_2s": bool(reads) and metrics(reads)["p95_ms"] <= 2000,
        "ids_within_3s": len(jobs) == TASKS and all(j["submit_ms"] <= 3000 for j in jobs),
        "ten_verified": len(jobs) == TASKS and all(j["valid"] for j in jobs),
        "processing_within_10s": len(jobs) == TASKS
        and all(j["run_ms"] <= 10000 and j["valid"] for j in jobs),
        "end_to_end_within_10s": len(jobs) == TASKS
        and all(j["finish_ms"] <= 10000 and j["valid"] for j in jobs),
    }


@contextmanager
def service(data):
    sys.path.insert(0, str(ROOT / "backend"))
    from app.config import Settings, id_photo_ready
    from app.main import create_app

    if not id_photo_ready():
        raise RuntimeError("本地 Hivision 资源不完整，请先核验已有模型。")

    def refuse(request):
        raise RuntimeError("基准测试不允许外部服务")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        config = replace(
            Settings.load(),
            data=data,
            origins=frozenset([url]),
            api_key="",
            api_host="",
            billing_id="",
            billing_secret="",
            billing_token="",
            gpu_url="",
            worker_token="",
            daily_budget=0,
            job_budget=0,
            admin_password=secrets.token_urlsafe(32),
            secure_cookie=False,
            mock_types=frozenset(),
        )
        app = create_app(config, transport=httpx.MockTransport(refuse))
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=0,
                access_log=False,
                log_level="warning",
                timeout_keep_alive=120,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 45
            while not server.started and thread.is_alive() and time.monotonic() < until:
                time.sleep(0.04)
            if not server.started:
                raise RuntimeError("隔离服务未就绪")
            yield url
        finally:
            server.should_exit = True
            thread.join(60)
            if thread.is_alive():
                raise RuntimeError("隔离服务未能正常退出")


def elapsed(begin):
    return round((time.perf_counter() - begin) * 1000, 3)


def intervals(db, key):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        stamps = conn.execute(
            """SELECT j.created_at,s.started,j.updated_at FROM jobs j
           JOIN bench_starts s ON s.job_id=j.id WHERE j.id=?""",
            (key,),
        ).fetchone()
    if not stamps:
        return None, None
    a, b, c = [datetime.fromisoformat(t) for t in stamps]
    return round((b - a).total_seconds() * 1000), round((c - b).total_seconds() * 1000)


async def exercise(url, data, photo):
    db = data / "jingjian.sqlite3"
    # SQLite's context manager commits but does not close the handle on Windows.
    with closing(sqlite3.connect(db)) as conn:
        # Capture the scheduler's own timestamp in the temporary DB only.
        conn.executescript("""CREATE TABLE bench_starts(job_id TEXT PRIMARY KEY,started TEXT);
          CREATE TRIGGER bench_stamp AFTER UPDATE OF status ON jobs
          WHEN OLD.status='queued' AND NEW.status='running'
          BEGIN INSERT INTO bench_starts VALUES(NEW.id,NEW.updated_at); END;""")
    api = "/api/v1/"
    readings = []
    clients = []
    pics = []
    identities = set()
    async with AsyncExitStack() as stack:
        for index in range(CLIENTS):
            c = await stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=url,
                    trust_env=False,
                    timeout=30,
                    headers={"Origin": url},
                    limits=httpx.Limits(keepalive_expiry=120),
                )
            )
            csrf = (await c.get(api + "auth/session")).raise_for_status().json()["csrf_token"]
            c.headers.update({"X-CSRF-Token": csrf})
            user = (
                (
                    await c.post(
                        api + "auth/register",
                        json={
                            "username": "demo-" + str(index),
                            "password": secrets.token_urlsafe(24),
                        },
                    )
                )
                .raise_for_status()
                .json()
            )
            c.headers.update({"X-CSRF-Token": user["csrf_token"]})
            identities.add(user["user"]["id"])
            clients.append(c)
            if index < TASKS:
                pics.append(
                    (
                        await c.post(
                            api + "photos", files={"file": ("test.jpg", photo, "image/jpeg")}
                        )
                    )
                    .raise_for_status()
                    .json()["id"]
                )
        if len(identities) != CLIENTS:
            raise RuntimeError("独立登录会话数不正确")
        print("50 个账号已登录，10 份测试原片已就绪。", flush=True)

        async def fetch(c, i, route, path, phase, **kwargs):
            begin = time.perf_counter()
            try:
                response = await c.request(
                    "POST" if route == "submit" else "GET", api + path, **kwargs
                )
                status = response.status_code
            except httpx.HTTPError:
                response = None
                status = 0
            ms = elapsed(begin)
            if phase != "warmup":
                readings.append(
                    {"phase": phase, "client": i + 1, "route": route, "status": status, "ms": ms}
                )
            return response, ms, begin

        async def submit(i, phase):
            payload = {
                "type": "id_photo",
                "inputs": [{"role": "person", "photo_id": pics[i]}],
                "params": {"width": 295, "height": 413, "dpi": 300, "export_transparent": False},
            }
            r, ms, begin = await fetch(
                clients[i],
                i,
                "submit",
                "jobs",
                phase,
                json=payload,
                headers={"Idempotency-Key": str(uuid4())},
            )
            key = (
                r.json().get("id")
                if r and r.status_code == 202 and r.json().get("mock") is False
                else None
            )
            return (key, ms, begin)

        async def wait_for_id(i, sent, phase):
            key, ms, begin = sent
            row = {
                "client": i + 1,
                "submit_ms": ms,
                "queue_ms": 0,
                "run_ms": 0,
                "finish_ms": 0,
                "valid": False,
                "status": "not_accepted",
            }
            if not key:
                return row
            row["status"] = "timeout"
            while elapsed(begin) < 120000:
                response, _, _ = await fetch(clients[i], i, "poll", "jobs/" + key, phase)
                if not response or response.status_code != 200:
                    row["status"] = "poll_error"
                    break
                info = response.json()
                if info["status"] in ("running", "queued"):
                    await asyncio.sleep(0.2)
                    continue
                row["finish_ms"] = elapsed(begin)
                row["status"] = info["status"]
                queue, run = intervals(db, key)
                row.update(queue_ms=queue or 0, run_ms=run or 0)
                if (
                    info["status"] == "succeeded"
                    and not info["mock"]
                    and run is not None
                    and len(info["works"]) == 1
                    and info["works"][0]["kind"] == "standard"
                ):
                    blob, _, _ = await fetch(
                        clients[i],
                        i,
                        "download",
                        "works/" + info["works"][0]["id"] + "/file",
                        phase,
                    )
                    if blob and blob.status_code == 200:
                        try:
                            with Image.open(BytesIO(blob.content)) as img:
                                img.load()
                                row["valid"] = (
                                    img.format == "JPEG"
                                    and img.size == (295, 413)
                                    and img.info.get("dpi") == (300, 300)
                                )
                        except (ValueError, OSError):
                            row["status"] = "invalid_output"
                break
            return row

        warm = await wait_for_id(0, await submit(0, "warmup"), "warmup")
        if not warm["valid"]:
            raise RuntimeError("真实制证预热失败，请检查人像或本地资源")
        print("预热成功，开始同步提交。", flush=True)
        routes = ["auth/session", "templates", "photos", "works", "jobs"]

        async def wave(name, with_jobs=False, offset=0):
            # Barrier releases all 50 coroutines together. No task waits for a previous submission.
            gate = asyncio.Barrier(CLIENTS)

            async def issue(i):
                await gate.wait()
                if with_jobs and i < TASKS:
                    return await submit(i, name)
                path = routes[(i + offset) % len(routes)]
                response, _, _ = await fetch(clients[i], i, path, path, name)
                if path == "auth/session" and (
                    not response or response.status_code != 200 or not response.json().get("user")
                ):
                    raise RuntimeError("用户会话失效")

            return await asyncio.gather(*(issue(i) for i in range(CLIENTS)))

        t0 = time.perf_counter()
        mixed = await wave("burst", True)
        sent = mixed[:TASKS]
        span = round((max(t[2] for t in sent) - min(t[2] for t in sent)) * 1000, 3)
        distinct = len({t[0] for t in sent if t[0]})
        processing = asyncio.gather(
            *(wait_for_id(i, item, "results") for i, item in enumerate(sent))
        )
        for turn in range(5):
            await wave("read-" + str(turn + 1), offset=turn)
        jobs = await processing
        took = round(time.perf_counter() - t0, 3)
    report = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "system": system_label(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "logical_cpu": os.cpu_count(),
        "clients": len(identities),
        "concurrent_submissions": TASKS,
        "distinct_ids": distinct,
        "dispatch_span_ms": span,
        "engine": "Hivision / ONNX Runtime CPU",
        "mock": False,
        "warmup": warm,
        "elapsed_s": took,
        "http_requests": len(readings),
        "http_errors": sum(not 200 <= r["status"] < 300 for r in readings),
        "requests_per_second": round(len(readings) / took, 2),
        "verified_images": sum(j["valid"] for j in jobs),
        "by_route": {
            route: metrics([r["ms"] for r in readings if r["route"] == route])
            for route in sorted({r["route"] for r in readings})
        },
        "non_inference": metrics([r["ms"] for r in readings if r["route"] in routes]),
        "all_http": metrics([r["ms"] for r in readings]),
        "job_ms": {
            k: metrics([j[k] for j in jobs if j["valid"]])
            for k in ("queue_ms", "run_ms", "finish_ms")
        },
        "checks": evaluate(readings, jobs),
    }
    report["checks"]["unique_ids"] = distinct == TASKS
    report["pass"] = all(report["checks"].values())
    return report, readings, jobs


def save(directory, summary, requests, jobs):
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    for name, records in (("jobs", jobs), ("requests", requests)):
        with (directory / (name + ".csv")).open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)
    import bench_report

    (directory / "report.html").write_text(bench_report.html(summary, jobs), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--person", type=Path, required=True, help="已获授权的单人正面 JPG")
    parser.add_argument("--out", type=Path, required=True, help="新建报告目录（必须不存在）")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("报告目录已存在，请使用新目录")
    if not args.person.is_file() or not 0 < args.person.stat().st_size <= 10 * 1024 * 1024:
        parser.error("请选择不超过 10 MB 且宽高均至少 600 像素的清晰单人 JPG")
    picture = args.person.read_bytes()
    if not picture.startswith(b"\xff\xd8"):
        parser.error("请选择 JPEG 图片")
    with tempfile.TemporaryDirectory(prefix="jingjian-n01-") as tmp:
        folder = Path(tmp).resolve()
        with service(folder) as url:
            report, readings, jobs = asyncio.run(exercise(url, folder, picture))
    save(args.out, report, readings, jobs)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
