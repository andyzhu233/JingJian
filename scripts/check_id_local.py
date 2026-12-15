"""Run JingJian's real CPU ID-photo path and A04 policies on a disposable instance."""

import argparse
import hashlib
import io
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
API = "/api/v1"


class CheckError(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise CheckError(message)


def verify_image(data):
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as im:
            require(
                im.format == "JPEG" and im.size == (295, 413) and im.info.get("dpi") == (300, 300),
                "标准照片的格式、尺寸或 DPI 不匹配。",
            )
            im.load()
    except (OSError, ValueError) as exc:
        raise CheckError("无法解码成片。") from exc
    return hashlib.sha256(data).hexdigest()


def verify_assets(root):
    meta = json.loads((root / "models/manifest.json").read_text(encoding="utf-8"))
    source = meta["hivision_source"]
    entries = {
        a["path"]: a["sha256"]
        for m in meta["weights"]
        if m["id"] in ("hivision-modnet", "hivision-mtcnn")
        for a in m["artifacts"]
    }
    expected = {"pnet.onnx", "rnet.onnx", "onet.onnx", "hivision_modnet.onnx"}
    require(set(entries) == expected and source["files"], "证件照资源清单不完整。")
    entries.update({"source/" + k: v for k, v in source["files"].items()})
    local = (root / "models/hivision").resolve()
    for name, digest in entries.items():
        file = (local / name).resolve()
        require(file.is_relative_to(local) and file.is_file(), f"缺少 {name}，请先准备本机资源。")
        with file.open("rb") as stream:
            require(
                hashlib.file_digest(stream, "sha256").hexdigest() == digest,
                f"校验失败 {name}，已停止。",
            )
    return {"weights_verified": len(expected), "source_files_verified": len(source["files"])}


def check_report(report, runs):
    rows = report.get("runs", [])
    require(
        report.get("mock") is False
        and report.get("mode") == "id_photo"
        and report["summary"]["succeeded"] == runs
        and len(rows) == runs
        and all(row["run"] == i and row["status"] == "succeeded" for i, row in enumerate(rows, 1)),
        "没有完成指定次数的真实制证，请查看本轮摘要。",
    )


def local_only(event, args):
    if event in ("socket.getaddrinfo", "socket.connect"):
        host = args[0] if event == "socket.getaddrinfo" else args[1][0]
        if host not in (HOST, "::1", "localhost", b"127.0.0.1"):
            raise PermissionError("实测期间仅允许本机连接。")


@contextmanager
def serve(data, admin_password):
    import uvicorn
    from app.config import Settings
    from app.main import create_app

    with socket.socket() as listener:
        listener.bind((HOST, 0))
        port = listener.getsockname()[1]
        origin = f"http://{HOST}:{port}"
        config = Settings(
            data=data,
            origins=frozenset([origin]),
            api_key="",
            api_host="",
            model="offline",
            gpu_url="",
            worker_token="",
            daily_budget=0,
            job_budget=0,
            admin_password=admin_password,
            secure_cookie=False,
            mock_types=frozenset(),
        )
        app = create_app(config)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=HOST,
                port=port,
                loop="asyncio",
                lifespan="on",
                access_log=False,
                log_level="warning",
                ws="none",
                proxy_headers=False,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            end = time.monotonic() + 45
            while thread.is_alive() and not server.started and time.monotonic() < end:
                time.sleep(0.05)
            require(server.started, "临时后端启动失败。")
            yield origin, port, app.state.engine
        finally:
            server.should_exit = True
            thread.join(60)
            require(not thread.is_alive(), "临时后端未正常退出。")


def request(client, method, route, status=200, **kwargs):
    r = client.request(method, API + route, **kwargs)
    require(
        r.status_code == status,
        f"{method} {route.split('/')[1]} 返回 HTTP {r.status_code}，预期 {status}。",
    )
    return r


def login(client, name, password, *, register=True):
    client.headers["X-CSRF-Token"] = request(client, "GET", "/auth/session").json()["csrf_token"]
    r = request(
        client,
        "POST",
        "/auth/register" if register else "/auth/login",
        201 if register else 200,
        json={"username": name, "password": password},
    )
    client.headers["X-CSRF-Token"] = r.json()["csrf_token"]


def validate_outputs(client, engine, runs):
    listing = request(client, "GET", "/works", params={"page_size": 20}).json()
    require(listing["total"] == runs and len(listing["items"]) == runs, "作品数与请求数不匹配。")
    with engine.connect() as con:
        version = con.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
        require(version == "0001", "数据库迁移版本不匹配。")
        jobs = con.exec_driver_sql(
            "SELECT count(DISTINCT idempotency_key) FROM jobs "
            "WHERE type='id_photo' AND status='succeeded' AND mock=0"
        ).scalar_one()
        require(jobs == runs, "独立非模拟任务数不匹配。")
        require(
            con.exec_driver_sql("SELECT count(*) FROM api_usage").scalar_one() == 0,
            "临时库中发现云端用量记录。",
        )
    outputs = {}
    for row in listing["items"]:
        require(row["kind"] == "standard", "成片类型错误。")
        expires = datetime.fromisoformat(row["expires_at"])
        created = datetime.fromisoformat(row["created_at"])
        require(expires - created == timedelta(days=7), "作品有效期不等于 7 天。")
        r = request(client, "GET", f"/works/{row['id']}/file")
        require("no-store" in r.headers.get("Cache-Control", ""), "成片缺少隐私缓存标记。")
        outputs[row["id"]] = verify_image(r.content)
    require(len(outputs) == runs, "重复作品编号。")
    return outputs, {
        "alembic": version,
        "unique_jobs": jobs,
        "cloud_usage_rows": 0,
        "verified_jpegs": runs,
        "different_hashes": len(set(outputs.values())),
        "pixels": [295, 413],
        "dpi": 300,
        "expiry_days": 7,
    }


def check_lifecycle(owner, visitor, engine, root, photo, outputs, admin_password):
    from app import retention

    wid = next(iter(outputs))
    for path in (f"/works/{wid}/file", f"/photos/{photo}/file"):
        request(visitor, "GET", path, 404)
    for path in ("/admin/audit", "/admin/cleanup"):
        request(owner, "GET", path, 403)
    saved = request(owner, "POST", f"/works/{wid}/save-as-photo", 201).json()["id"]
    request(owner, "DELETE", f"/works/{wid}", 204)
    request(owner, "GET", f"/works/{wid}/file", 404)
    shared = request(owner, "GET", f"/photos/{saved}/file").content
    require(verify_image(shared) == outputs[wid], "另存照片未能保留原文件。")
    request(owner, "DELETE", f"/photos/{saved}", 204)
    # Expire the remaining records only in this run's private temporary database.
    with engine.begin() as con:
        count = con.exec_driver_sql(
            "UPDATE jj_deadlines SET expires_at='2000-01-01T00:00:00.000Z'"
        ).rowcount
    require(count == len(outputs), "临时库中的期限记录数不正确。")
    request(owner, "GET", f"/photos/{photo}/file", 404)
    require(request(owner, "GET", "/works").json()["total"] == 0, "过期作品未隐藏。")
    for key in list(outputs)[1:]:
        request(owner, "GET", f"/works/{key}/file", 404)
    cleared = retention.sweep(engine, root, batch=3)
    require(cleared["removed"] == count and not cleared["failed"], "分批清理未完成。")
    require(not retention.sweep(engine, root, batch=3)["removed"], "重复清理结果不一致。")
    for name in ("uploads", "works", "jobs"):
        require(not any(p.is_file() for p in (root / name).rglob("*")), "临时目录仍有用户文件。")
    login(visitor, "admin", admin_password, register=False)
    audit = request(visitor, "GET", "/admin/audit", params={"action": "admin.login"}).json()
    require(audit["total"] == 1, "管理员登录记录不匹配。")
    stats = request(visitor, "GET", "/admin/cleanup").json()
    require(stats["cleaned"] == len(outputs) + 1 and stats["pending"] == 0, "管理员清理统计错误。")
    with engine.connect() as con:
        require(not con.exec_driver_sql("PRAGMA foreign_key_check").all(), "存在失效外键。")
        require(
            con.exec_driver_sql("PRAGMA integrity_check").scalar_one() == "ok", "数据库完整性错误。"
        )
        require(
            not con.exec_driver_sql(
                "SELECT count(*) FROM files WHERE user_id IS NOT NULL"
            ).scalar_one(),
            "清理完成后仍有用户文件记录。",
        )
    return {
        "owner_isolation": True,
        "admin_only": True,
        "saved_copy_preserved": True,
        "expired_before_cleanup": count,
        "removed_after_expiration": cleared["removed"],
        "total_files_cleaned": stats["cleaned"],
        "pending": stats["pending"],
        "admin_login_events": audit["total"],
        "integrity_check": "ok",
        "remaining_user_files": 0,
        "repeat_sweep_removed": 0,
    }


def measure(person, out, runs):
    import httpx

    from scripts import bench_local as bench

    proof = verify_assets(ROOT)
    user = "localtester"
    password = secrets.token_urlsafe(20)
    admin_password = secrets.token_urlsafe(20)
    with tempfile.TemporaryDirectory(prefix="jj-local-id-") as directory:
        root = Path(directory)
        with serve(root, admin_password) as (origin, port, engine):
            settings = dict(base_url=origin, headers={"Origin": origin}, timeout=30, trust_env=False)
            with httpx.Client(**settings) as owner, httpx.Client(**settings) as visitor:
                login(owner, user, password)
                login(visitor, "otheruser", secrets.token_urlsafe(20))
                with person.open("rb") as stream:
                    upload = request(
                        owner,
                        "POST",
                        "/photos",
                        201,
                        files={"file": ("person.jpg", stream, "image/jpeg")},
                    ).json()
                args = bench.options(
                    [
                        "--mode",
                        "id_photo",
                        "--port",
                        str(port),
                        "--username",
                        user,
                        "--person-id",
                        upload["id"],
                        "--ack-create-jobs",
                        "--cold-start",
                        "--runs",
                        str(runs),
                        "--poll",
                        "0.1",
                    ]
                )
                report = bench.run(
                    args,
                    password,
                    progress=lambda i, s, t: print(f"{i}/{runs}  {s}  {t:.2f} s", flush=True),
                )
                bench.save(report, out)
                check_report(report, runs)
                outputs, quality = validate_outputs(owner, engine, runs)
                proof.update(quality)
                proof["privacy"] = check_lifecycle(
                    owner,
                    visitor,
                    engine,
                    root,
                    upload["id"],
                    outputs,
                    admin_password,
                )
    require(not root.exists(), "临时库未释放。")
    proof["temporary_data_removed"] = True
    with (out / "checks.json").open("x", encoding="utf-8") as fh:
        json.dump(proof, fh, ensure_ascii=False, indent=2)
    print(f"已完成 {runs} 次本机生成和清理检查，结果目录 {out}")


def main():
    p = argparse.ArgumentParser(description="使用临时服务验收本机证件照，不连接已运行的服务。")
    p.add_argument("--person", type=Path, required=True, help="一张获准测试的单人 JPG")
    p.add_argument("--runs", type=int, default=20, help="总次数含第一张，2 到 20")
    p.add_argument("--out", type=Path, required=True, help="尚不存在的结果目录，仅保存统计")
    args = p.parse_args()
    if not 2 <= args.runs <= 20 or args.out.exists() or not args.person.is_file():
        p.error("请检查本地输入文件、次数和新结果目录。")
    if args.person.suffix.lower() not in {".jpg", ".jpeg"}:
        p.error("测试原片须为 JPG 格式。")
    os.environ.update(
        HF_HUB_OFFLINE="1",
        PIP_NO_INDEX="1",
        UV_OFFLINE="1",
        NO_PROXY="*",
        DASHSCOPE_API_KEY="",
        DASHSCOPE_API_HOST="",
        INTERNAL_WORKER_TOKEN="",
        API_DAILY_BUDGET_MICROYUAN="0",
        API_JOB_BUDGET_MICROYUAN="0",
        ORT_DISABLE_TELEMETRY="1",
        MOCK_JOB_TYPES="",
    )
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
    sys.addaudithook(local_only)
    try:
        measure(args.person, args.out, args.runs)
    except (OSError, CheckError, ImportError) as exc:
        print(f"未通过实测。{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
