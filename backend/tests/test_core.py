import io
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from types import ModuleType

from app import qwen_provider
from app.config import CONSENT_VERSION, COOKIE, Settings
from app.main import create_app
from app.models import api_usage, files, job_inputs, works

API = "/api/v1"
ORIGIN = "http://localhost:5173"


@pytest.fixture(autouse=True)
def synthetic_photos(monkeypatch):
    # These API contract tests use tiny solid-color fixtures instead of portraits.
    monkeypatch.setattr("app.quality.check_person", lambda data: None)


@pytest.fixture
def config(tmp_path):
    return replace(
        Settings.load(),
        data=tmp_path / "data",
        origins=frozenset([ORIGIN]),
        admin_password="admin-secret",
        worker_token="internal-secret",
        gpu_url="http://gpu",
        api_host="https://cloud.invalid",
        api_key="test",
        job_budget=800000,
        daily_budget=1800000,
        poll_seconds=0.015,
        mock_types=frozenset(),
        secure_cookie=False,
    )


def image_bytes(color="blue", fmt="PNG"):
    stream = io.BytesIO()
    Image.new("RGB", (24, 32), color).save(stream, fmt)
    return stream.getvalue()


def account(client, name, *, login=False):
    csrf = client.get(API + "/auth/session").json()["csrf_token"]
    client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
    password = "admin-secret" if name == "admin" else "user-password"
    res = client.post(
        API + ("/auth/login" if login else "/auth/register"),
        json={"username": name, "password": password},
    )
    assert res.status_code == (200 if login else 201), res.text
    client.headers["X-CSRF-Token"] = res.json()["csrf_token"]
    return res.json()["user"]["id"]


def upload(client, color="blue"):
    res = client.post(
        API + "/photos", files={"file": ("face.png", image_bytes(color), "image/png")}
    )
    assert res.status_code == 201, res.text
    return res.json()


def body(pid, kind="id_photo", **params):
    return {
        "type": kind,
        "inputs": [{"role": "person", "photo_id": pid}],
        "params": params,
    }


def post_job(client, payload, key):
    return client.post(API + "/jobs", json=payload, headers={"Idempotency-Key": key})


def until(read, condition=bool):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        value = read()
        if condition(value):
            return value
        time.sleep(0.02)
    pytest.fail(f"Timeout waiting for condition: {value!r}")


def complete(client, jid, status="succeeded"):
    return until(
        lambda: client.get(API + "/jobs/" + jid).json(),
        lambda j: j.get("status") == status,
    )


def run_id(person_path, output_dir, params):
    assert set(params) == {
        "width",
        "height",
        "background",
        "dpi",
        "max_file_kb",
        "export_transparent",
        "generate_print_layout",
    }
    with Image.open(person_path) as image:
        path = output_dir / "id.png"
        image.save(path)
        return [
            {
                "kind": "standard",
                "path": path,
                "mime_type": "image/png",
                "width": image.width,
                "height": image.height,
            }
        ]


@pytest.fixture
def hivision_adapter(monkeypatch):
    module = ModuleType("app.hivision_adapter")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr("app.api.jobs.id_photo_ready", lambda: True)
    return module


def test_auth_origin_csrf_session_and_ownership(config):
    with TestClient(create_app(config)) as client:
        anon = client.get(API + "/auth/session")
        assert "HttpOnly" in anon.headers["set-cookie"]
        token = anon.json()["csrf_token"]
        creds = {"username": "alice", "password": "user-password"}
        assert (
            client.post(
                API + "/auth/register",
                json=creds,
                headers={"X-CSRF-Token": token, "Origin": "http://other"},
            ).status_code
            == 403
        )
        assert (
            client.post(API + "/auth/register", json=creds, headers={"Origin": ORIGIN}).status_code
            == 403
        )
        uid = account(client, "alice")
        session_cookie = client.cookies[COOKIE]
        pic = upload(client)
        assert (
            client.get(API + "/photos/" + pic["id"] + "/file").headers["content-type"]
            == "image/png"
        )
        assert client.get(API + "/photos?page=1&page_size=1").json()["items"][0]["user_id"] == uid
        assert client.get(API + "/photos?page=0").json()["error"]["code"] == "VALIDATION_ERROR"
        assert client.post(API + "/auth/logout").status_code == 200
        assert client.get(API + "/photos").status_code == 401
        client.cookies.set(COOKIE, session_cookie, domain="testserver.local", path="/")
        assert client.get(API + "/auth/session").json()["user"] is None
        account(client, "alice", login=True)
        account(client, "bob")
        for method, tail in [("get", "/file"), ("delete", "")]:
            assert getattr(client, method)(API + "/photos/" + pic["id"] + tail).status_code == 404
        assert post_job(client, body(pic["id"]), "foreign").status_code == 404
        assert client.get(API + "/photos").json()["total"] == 0


def test_upload_checks_and_exif(config):
    with TestClient(create_app(config)) as client:
        account(client, "alice")
        assert (
            client.post(API + "/photos", files={"file": ("fake.jpg", b"fake")}).status_code == 422
        )
        assert (
            client.post(
                API + "/photos", files={"file": ("big.jpg", b"z" * (20 * 1024**2 + 1))}
            ).status_code
            == 413
        )
        large = io.BytesIO()
        Image.new("1", (6400, 6400)).save(large, "PNG")
        assert (
            client.post(API + "/photos", files={"file": ("big.png", large.getvalue())}).status_code
            == 413
        )
        rotated = io.BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        exif[34853] = {1: "N"}
        Image.new("RGB", (16, 24)).save(rotated, "JPEG", exif=exif)
        new = client.post(
            API + "/photos", files={"file": ("orientation.jpg", rotated.getvalue())}
        ).json()
        assert (new["width"], new["height"]) == (24, 16)
        decoded = Image.open(io.BytesIO(client.get(API + "/photos/" + new["id"] + "/file").content))
        assert not decoded.getexif()


def test_idempotency_files_and_saved_work(config, monkeypatch, hivision_adapter):
    monkeypatch.setattr(hivision_adapter, "run_id_photo", run_id, raising=False)
    app = create_app(config)
    with TestClient(app) as c:
        account(c, "alice")
        pic = upload(c)
        payload = body(pic["id"])
        r = post_job(c, payload, "make-one")
        assert r.status_code == 202
        jid = r.json()["id"]
        replay = post_job(c, payload, "make-one")
        assert replay.status_code == 200 and replay.json()["id"] == jid
        changed = post_job(c, body(pic["id"], width=301), "make-one")
        assert (
            changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        )
        work = complete(c, jid)["works"][0]["id"]
        saved = c.post(f"{API}/works/{work}/save-as-photo").json()
        with app.state.engine.connect() as conn:
            path = config.data / conn.scalar(
                select(files.c.path).where(files.c.id == saved["file_id"])
            )
        account(c, "bob")
        assert c.get(f"{API}/works/{work}/file").status_code == 404
        assert c.delete(f"{API}/works/{work}").status_code == 404
        assert c.post(f"{API}/works/{work}/save-as-photo").status_code == 404
        assert c.get(f"{API}/jobs/{jid}").status_code == 404
        account(c, "alice", login=True)
        assert c.delete(f"{API}/works/{work}").status_code == 204
        assert path.is_file() and c.get(f"{API}/photos/{saved['id']}/file").status_code == 200
        assert c.delete(f"{API}/photos/{saved['id']}").status_code == 204
        assert not path.exists()
        assert c.delete(f"{API}/photos/{pic['id']}").status_code == 204
        assert c.delete(f"{API}/jobs/{jid}").status_code == 204
        assert post_job(c, payload, "make-one").status_code == 410


def test_deleted_running_attempt_cannot_publish_to_other_account(
    config, monkeypatch, hivision_adapter
):
    started, release = threading.Event(), threading.Event()

    def delayed(person, directory, params):
        if not started.is_set():
            started.set()
            assert release.wait(6)
        return run_id(person, directory, params)

    monkeypatch.setattr(hivision_adapter, "run_id_photo", delayed, raising=False)
    app = create_app(config)
    with TestClient(app) as c:
        a = account(c, "alice")
        old = post_job(c, body(upload(c, "red")["id"]), "one").json()["id"]
        try:
            assert started.wait(4)
            assert c.delete(f"{API}/jobs/{old}").status_code == 204
            b = account(c, "bob")
            new = post_job(c, body(upload(c)["id"]), "one").json()["id"]
            assert new != old
        finally:
            release.set()
        done = complete(c, new)
        idx = done["works"][0]["id"]
        assert Image.open(io.BytesIO(c.get(f"{API}/works/{idx}/file").content)).getpixel(
            (0, 0)
        ) == (
            0,
            0,
            255,
        )
        with app.state.engine.connect() as conn:
            assert conn.execute(select(works.c.user_id, works.c.job_id)).all() == [(b, new)]
        assert not list((config.data / "works" / a).glob("*"))


def test_template_visibility_and_preview(config):
    app = create_app(replace(config, worker_token=""))
    with TestClient(app) as c:
        assert c.get(f"{API}/templates/missing/file").status_code == 401
        account(c, "alice")
        catalog = API + "/templates?type=portrait_style"
        all_styles = catalog + "&include_unavailable=true"
        denied = c.get(all_styles)
        assert denied.status_code == 403 and denied.json()["error"]["code"] == "FORBIDDEN"

        styles = c.get(catalog).json()["items"]
        assert c.get(catalog + "&include_unavailable=false").json()["items"] == styles
        plain = next(t for t in styles if not t["asset_file_id"])
        assert plain["preview_url"] is None
        assert c.get(f"{API}/templates/{plain['id']}/file").status_code == 404
        assert c.get(f"{API}/templates/missing/file").status_code == 404

        style = next(t for t in styles if t["asset_file_id"])
        url = style["preview_url"]
        assert url == f"{API}/templates/{style['id']}/file"
        with app.state.engine.connect() as conn:
            path, mime = conn.execute(
                select(files.c.path, files.c.mime_type).where(files.c.id == style["asset_file_id"])
            ).one()
        preview = c.get(url)
        assert preview.status_code == 200 and preview.headers["content-type"] == mime
        assert preview.content == (config.data / path).read_bytes()
        assert preview.headers["cache-control"] == "private, no-store"
        with Image.open(io.BytesIO(preview.content)) as image:
            image.load()
            assert image.format == "JPEG"

        garments = c.get(API + "/templates?type=garment").json()["items"]
        assert len({t["asset_file_id"] for t in garments}) >= 7
        for item in garments:
            assert item["params"]["garment_photo_type"] == "flat-lay"
            with Image.open(io.BytesIO(c.get(item["preview_url"]).content)) as preview_image:
                preview_image.verify()
        garment = garments[0]
        png_preview = c.get(garment["preview_url"])
        assert png_preview.status_code == 200
        assert png_preview.headers["content-type"] == "image/png"
        with Image.open(io.BytesIO(png_preview.content)) as image:
            image.load()
            assert image.format == "PNG"

        account(c, "admin", login=True)
        availability = f"{API}/admin/templates/{style['id']}/availability"
        assert c.patch(availability, json={"available": False}).status_code == 200
        visible = [t for t in styles if t != style]
        assert c.get(catalog).json()["items"] == visible
        account(c, "alice", login=True)
        assert c.get(catalog).json()["items"] == visible
        assert c.get(url).status_code == 404
        denied = c.get(all_styles)
        assert denied.status_code == 403 and denied.json()["error"]["code"] == "FORBIDDEN"

        account(c, "admin", login=True)
        refreshed = c.get(all_styles).json()
        assert refreshed["total"] == len(styles)
        hidden = next(t for t in refreshed["items"] if not t["available"])
        assert hidden == dict(style, available=False)
        page = c.get(all_styles + "&page_size=1").json()
        assert page["total"] == len(styles) and len(page["items"]) == 1
        hidden_preview = c.get(hidden["preview_url"])
        assert hidden_preview.status_code == 200 and hidden_preview.content == preview.content
        assert c.get(f"{API}/templates/{plain['id']}/file").status_code == 404
        assert c.get(f"{API}/templates/missing/file").status_code == 404
        restore = f"{API}/admin/templates/{hidden['id']}/availability"
        assert c.patch(restore, json={"available": True}).status_code == 200

        account(c, "alice", login=True)
        assert c.get(catalog).json()["items"] == styles
        assert c.get(url).content == preview.content


def test_gpu_contract_templates_and_admin(config):
    posted = []

    def worker(req):
        assert req.headers["authorization"] == "Bearer internal-secret"
        if req.url.path == "/internal/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "model_loaded": False,
                    "device": "cuda",
                    "busy": False,
                },
            )
        if req.method == "POST":
            import json

            data = json.loads(req.content)
            assert set(data) == {
                "job_id",
                "attempt_id",
                "person_rel_path",
                "garment_rel_path",
                "output_rel_dir",
                "category",
                "garment_photo_type",
                "num_timesteps",
                "seed",
            }
            assert data["category"] == "tops" and data["num_timesteps"] == 30
            assert (config.data / data["person_rel_path"]).exists()
            assert (config.data / data["garment_rel_path"]).exists()
            posted.append(data)
            return httpx.Response(202, json={"execution_id": "exec1", "status": "queued"})
        assert req.url.path == "/internal/executions/exec1"
        out = Path(posted[-1]["output_rel_dir"]) / "result.png"
        (config.data / out).write_bytes(image_bytes())
        return httpx.Response(
            200,
            json={
                "execution_id": "exec1",
                "status": "succeeded",
                "output_rel_path": out.as_posix(),
                "elapsed_seconds": 1.0,
                "error": None,
            },
        )

    transport = httpx.MockTransport(worker)
    with TestClient(create_app(config, transport=transport)) as c:
        account(c, "alice")
        catalog = c.get(API + "/templates?type=garment").json()
        template_id = catalog["items"][0]["id"]
        assert catalog["capabilities"]["virtual_tryon"]["available"]
        payload = dict(body(upload(c)["id"], "virtual_tryon"), template_id=template_id)
        jid = post_job(c, payload, "tryon").json()["id"]
        assert complete(c, jid)["works"][0]["kind"] == "tryon"
        admin_calls = [
            ("patch", f"/templates/{template_id}/availability", {"available": False}),
            ("get", "/jobs/failed", None),
            ("get", "/usage", None),
            ("put", "/portrait-switch", {"enabled": False}),
            ("get", "/health", None),
        ]
        for method, path, data in admin_calls:
            assert c.request(method, API + "/admin" + path, json=data).status_code == 403
        account(c, "admin", login=True)
        for method, path, data in admin_calls:
            result = c.request(method, API + "/admin" + path, json=data)
            assert result.status_code == 200, result.text
        health = result.json()
        assert health["sqlite"]["status"] == "ok" and health["backend"]["scheduler_running"]
        assert not health["portrait"]["enabled"] and not health["gpu_worker"]["model_loaded"]
        visible = c.get(API + "/templates?type=garment").json()["items"]
        assert {t["id"] for t in visible} == {t["id"] for t in catalog["items"]} - {template_id}
    with TestClient(create_app(config, transport=transport)) as c:
        account(c, "admin", login=True)
        assert not c.get(API + "/admin/health").json()["portrait"]["enabled"]
        visible = c.get(API + "/templates?type=garment").json()["items"]
        assert {t["id"] for t in visible} == {t["id"] for t in catalog["items"]} - {template_id}


@pytest.fixture
def cloud(monkeypatch):
    counts = {"post": 0, "poll": 0, "download": 0}
    flags = {"ready": False, "unknown": False, "retry_download": False}

    def preprocess(src, dst):
        assert src.is_file()
        dst.write_bytes(image_bytes(fmt="JPEG"))
        return dst, "data:image/jpeg;base64,/9j/"

    async def submit(client, host, key, model, refs, prompt, negative_prompt, size, n, seed=None):
        counts["post"] += 1
        assert host == "https://cloud.invalid" and model == "qwen-image-3.0"
        assert refs and all(ref.startswith("data:image/jpeg;base64,") for ref in refs)
        if flags["unknown"]:
            raise httpx.ReadTimeout("Accepted without a response")
        return {
            "task_id": "remote-" + str(counts["post"]),
            "request_id": "request",
            "raw": {},
        }

    async def poll(client, host, key, tid):
        assert tid.startswith("remote-")
        counts["poll"] += 1
        if not flags["ready"]:
            return {
                "status": "RUNNING",
                "image_urls": [],
                "usage": {},
                "error": None,
                "raw": {},
            }
        return {
            "status": "SUCCEEDED",
            "image_urls": ["https://img.invalid/image"],
            "usage": {"input_image_count": 1, "output_image_count": 1},
            "error": None,
            "raw": {},
        }

    async def download(client, url, dst):
        counts["download"] += 1
        if flags["retry_download"] and counts["download"] == 1:
            raise httpx.ReadTimeout("Lost response")
        dst.write_bytes(image_bytes())
        return dst

    for name, fn in [
        ("submit_portrait", submit),
        ("poll_portrait", poll),
        ("download_portrait_image", download),
        ("preprocess_reference_image", preprocess),
        (
            "estimate_portrait_microyuan",
            lambda inputs, outputs: inputs * 20000 + outputs * 180000,
        ),
    ]:
        monkeypatch.setattr(qwen_provider, name, fn, raising=False)
    return counts, flags


def portrait(pid, n=1):
    return dict(
        body(pid, "portrait", prompt="soft lighting", n=n),
        consent_version=CONSENT_VERSION,
    )


def test_portrait_template_input_roles_and_count(config):
    config = replace(config, worker_token="", mock_types=frozenset({"portrait"}))
    with TestClient(create_app(config)) as c:
        account(c, "alice")
        styles = c.get(API + "/templates?type=portrait_style").json()["items"]
        dual = next(t["id"] for t in styles if t["asset_file_id"])
        plain = next(t["id"] for t in styles if not t["asset_file_id"])
        payload = portrait(upload(c)["id"])
        person = payload["inputs"][0]
        style = {"role": "style", "photo_id": upload(c, "red")["id"]}
        for inputs in (
            [],
            [style],
            [person, person],
            [person, style],
            [style, person],
            [person, person, style],
            [person, style, style],
            [person] * 3,
            [person] * 4,
        ):
            invalid = dict(payload, template_id=dual, inputs=inputs)
            response = post_job(c, invalid, "invalid")
            assert (
                response.status_code == 422
                and response.json()["error"]["code"] == "INVALID_INPUTS"
            )

        assert c.get(API + "/jobs").json()["total"] == 0
        assert post_job(c, dict(payload, template_id=dual), "dual").status_code == 202
        for template_id in (None, plain):
            for count in (1, 2, 3):
                inputs = [person] + [style] * (count - 1)
                job = dict(payload, template_id=template_id, inputs=inputs)
                assert post_job(c, job, f"{template_id}-{count}").status_code == 202
                people = dict(payload, template_id=template_id, inputs=[person] * count)
                assert post_job(c, people, f"{template_id}-people-{count}").status_code == 202
            for count in (0, 4):
                invalid = dict(payload, template_id=template_id, inputs=[person] * count)
                response = post_job(c, invalid, f"{template_id}-invalid-{count}")
                assert response.status_code == 422
                assert response.json()["error"]["code"] == "INVALID_INPUTS"


def test_portrait_resume_partial_download_and_budget(config, cloud):
    counts, flags = cloud
    config = replace(config, job_budget=380000, daily_budget=380000)
    with TestClient(create_app(config)) as c:
        account(c, "alice")
        pic = upload(c)
        payload = portrait(pic["id"], 2)
        assert post_job(c, dict(payload, consent_version="old"), "old").status_code == 422
        assert post_job(c, portrait(pic["id"], 3), "over-limit").status_code == 429
        r = post_job(c, payload, "first")
        assert r.status_code == 202
        jid = r.json()["id"]
        until(lambda: counts["poll"])
        assert post_job(c, payload, "second").status_code == 429
        assert post_job(c, payload, "first").status_code == 200
        account(c, "admin", login=True)
        assert c.get(API + "/admin/usage").json()["reserved_microyuan"] == 380000
    flags.update(ready=True, retry_download=True)
    with TestClient(create_app(config)) as c:
        account(c, "alice", login=True)
        done = complete(c, jid)
        assert done["requested_count"] == 2 and done["output_count"] == 1 and done["warnings"]
        assert counts["post"] == 1 and counts["download"] == 2
        account(c, "admin", login=True)
        usage = c.get(API + "/admin/usage").json()
        assert (
            usage["total"],
            usage["reserved_microyuan"],
            usage["settled_microyuan"],
        ) == (1, 0, 200000)
        assert usage["items"][0]["model"] == "qwen-image-3.0"


def test_unknown_submission_no_resend_and_admin_failed_view(config, cloud):
    counts, flags = cloud
    flags["unknown"] = True
    with TestClient(create_app(config)) as c:
        account(c, "alice")
        payload = portrait(upload(c)["id"])
        jid = post_job(c, payload, "ambiguous").json()["id"]
        complete(c, jid, "unknown")
        assert post_job(c, payload, "ambiguous").status_code == 200
    with TestClient(create_app(config)) as c:
        account(c, "admin", login=True)
        assert c.get(API + "/admin/jobs/failed").json()["items"][0]["id"] == jid
        ledger = c.get(API + "/admin/usage").json()
        assert ledger["reserved_microyuan"] == 200000 and ledger["items"][0]["state"] == "unknown"
        assert counts == {"post": 1, "poll": 0, "download": 0}


def test_atomic_budget_and_deleted_paid_job(config, cloud):
    counts, flags = cloud
    app = create_app(replace(config, daily_budget=200000))
    with TestClient(app) as c:
        account(c, "alice")
        payload = portrait(upload(c)["id"])
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda key: post_job(c, payload, key), ["one", "two"]))
        assert sorted(r.status_code for r in results) == [202, 429]
        jid = next(r.json()["id"] for r in results if r.status_code == 202)
        until(lambda: counts["poll"])
        assert c.delete(f"{API}/jobs/{jid}").status_code == 204
        flags["ready"] = True

        def settled():
            with app.state.engine.connect() as conn:
                return conn.scalar(select(api_usage.c.settled_microyuan))

        until(settled)
        from datetime import datetime, timedelta

        from app.billing import day_window
        from app.models import utc
        _, start, _ = day_window()
        assert c.get(API + "/jobs/budget").json()["personal"] == settled()
        with app.state.engine.begin() as conn:
            conn.execute(api_usage.update().values(
                created_at=utc(datetime.fromisoformat(start) - timedelta(milliseconds=1))))
        assert c.get(API + "/jobs/budget").json()["remaining"] == 200000
        ledger = c.get(API + "/billing/personal").json()
        assert ledger["days"][-2]["amount"] == settled() and ledger["days"][-1]["amount"] == 0
        assert ledger["items"][0]["job_id"] == jid
        with app.state.engine.begin() as conn:
            conn.execute(api_usage.update().values(created_at=start))
        assert c.get(API + "/jobs/budget").json()["personal"] == settled()
        assert post_job(c, payload, "after-reset").status_code == 429
        account(c, "other")
        assert not c.get(API + "/billing/personal").json()["items"]
        account(c, "alice", login=True)
        assert counts["post"] == 1 and c.get(API + "/works").json()["total"] == 0
        assert counts["download"] == 0


def test_known_crash_window_queued_recovery_and_development_mock(config, cloud):
    counts, _ = cloud
    app = create_app(replace(config, mock_types=frozenset(["virtual_tryon"])))
    with TestClient(app) as c:
        account(c, "alice")
        pic = upload(c)
        garment = upload(c)
        payload = body(pic["id"], "virtual_tryon")
        payload["inputs"].append({"role": "garment", "photo_id": garment["id"]})
        jid = post_job(c, payload, "mock").json()["id"]
        result = complete(c, jid)
        assert result["mock"] and result["works"][0]["kind"] == "mock_preview"
        paid = post_job(c, portrait(pic["id"]), "crash-window").json()["id"]
        until(lambda: counts["poll"])
    # Reconstruct the durable states left by a stop between POST and persisting its ID,
    # and by a stop before dispatch. Recovery must never submit the paid row again.
    with sqlite3.connect(config.data / "jingjian.sqlite3") as conn:
        conn.execute(
            "UPDATE jobs SET step='submitting',external_task_id=NULL WHERE id=?",
            (paid,),
        )
        conn.execute("DELETE FROM works WHERE job_id=?", (jid,))
        conn.execute(
            "UPDATE jobs SET status='queued',step='queued',attempt_id=NULL WHERE id=?",
            (jid,),
        )
    with TestClient(create_app(config)) as c:
        account(c, "alice", login=True)
        complete(c, paid, "unknown")
        complete(c, jid)
        assert counts["post"] == 1


def test_alembic_empty_database_and_generated_admin(config, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(config.data))
    subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "-c",
            str(BACKEND / "alembic.ini"),
            "upgrade",
            "head",
        ],
        cwd=BACKEND.parent,
        check=True,
    )
    with sqlite3.connect(config.data / "jingjian.sqlite3") as conn:
        assert {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        } == {
            "users",
            "sessions",
            "files",
            "photos",
            "templates",
            "jobs",
            "job_inputs",
            "works",
            "api_usage",
            "alembic_version",
        }
    app = create_app(replace(config, admin_password=""))
    with TestClient(app) as c:
        with app.state.engine.connect() as conn:
            for key, value in [
                ("journal_mode", "wal"),
                ("foreign_keys", 1),
                ("busy_timeout", 5000),
            ]:
                assert conn.exec_driver_sql("PRAGMA " + key).scalar() == value
        name, password = (config.data / "secrets/admin-init.txt").read_text().splitlines()
        token = c.get(API + "/auth/session").json()["csrf_token"]
        assert c.post(
            API + "/auth/login",
            json={"username": name, "password": password},
            headers={"Origin": ORIGIN, "X-CSRF-Token": token},
        ).json()["user"]["is_admin"]


def test_real_qwen_provider_with_offline_http_and_partial_file_failure(config):
    import json

    calls = []

    def cloud_http(req):
        calls.append((req.method, req.url.path))
        if req.url.host == "cloud.invalid":
            assert req.headers["authorization"] == "Bearer test"
        if req.method == "POST":
            data = json.loads(req.content)
            content = data["input"]["messages"][0]["content"]
            assert len([part for part in content if "image" in part]) == 3
            assert all(
                part["image"].startswith("data:image/jpeg;base64,")
                for part in content
                if "image" in part
            )
            assert req.headers["x-dashscope-async"] == "enable" and data["parameters"]["n"] == 2
            return httpx.Response(
                200, json={"output": {"task_id": "paid1"}, "request_id": "receipt"}
            )
        if req.url.path == "/api/v1/tasks/paid1":
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_status": "SUCCEEDED",
                        "choices": [
                            {
                                "message": {
                                    "content": [
                                        {"image": "https://img.invalid/gone"},
                                        {"image": "https://img.invalid/good"},
                                    ]
                                }
                            }
                        ],
                    },
                    "usage": {"input_image_count": 3, "output_image_count": 2},
                },
            )
        assert "authorization" not in req.headers
        if req.url.path == "/gone":
            return httpx.Response(404)
        assert req.url.path == "/good"
        return httpx.Response(200, content=image_bytes())

    app = create_app(config, transport=httpx.MockTransport(cloud_http))
    with TestClient(app) as c:
        account(c, "alice")
        payload = portrait(upload(c)["id"], 2)
        for color in ("red", "green"):
            payload["inputs"].append({"role": "style", "photo_id": upload(c, color)["id"]})
        jid = post_job(c, payload, "offline-end-to-end").json()["id"]
        finished = complete(c, jid)
        assert finished["output_count"] == 1 and finished["warnings"]
        assert (
            Image.open(
                io.BytesIO(c.get(API + "/works/" + finished["works"][0]["id"] + "/file").content)
            ).format
            == "PNG"
        )
        account(c, "admin", login=True)
        assert c.get(API + "/admin/usage").json()["settled_microyuan"] == 420000
    assert calls.count(("POST", "/api/v1/services/aigc/image-generation/generation")) == 1


@pytest.mark.parametrize(
    "template_id",
    [
        "4ca523c2-1c89-45c0-bbd3-7bcc1a331010",
        "4ca523c2-1c89-45c0-bbd3-7bcc1a331011",
        "4ca523c2-1c89-45c0-bbd3-7bcc1a331012",
        "4ca523c2-1c89-45c0-bbd3-7bcc1a331013",
    ],
)
def test_source_file_style_initialization_and_automatic_input(config, template_id):
    import base64
    import json

    root = BACKEND.parent
    manifest = json.loads((root / "assets/manifest.json").read_text("utf-8"))
    template = next(item for item in manifest["templates"] if item["id"] == template_id)
    style_asset = next(
        item for item in manifest["assets"] if item["id"] == template["asset_file_id"]
    )
    submissions = []

    def cloud_http(request):
        if request.method == "POST":
            payload = json.loads(request.content)
            submissions.append(payload)
            content = payload["input"]["messages"][0]["content"]
            person, style = [part["image"] for part in content if "image" in part]
            for uri, size in (
                (person, (24, 32)),
                (style, (style_asset["width"], style_asset["height"])),
            ):
                with Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as image:
                    image.load()
                    assert image.format == "JPEG" and image.size == size
                    assert not image.getexif()
            assert content[-1]["text"] == template["params"]["prompt"]
            assert content[-1]["text"].startswith("【严格多图角色分配】图1为唯一目标人物")
            assert payload["parameters"]["size"] == "768*1024"
            assert payload["parameters"]["n"] == 1
            assert payload["parameters"]["negative_prompt"] == template["params"]["negative_prompt"]
            return httpx.Response(
                200, json={"output": {"task_id": "dual-input"}, "request_id": "offline"}
            )
        if request.url.path == "/api/v1/tasks/dual-input":
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_status": "SUCCEEDED",
                        "results": [{"url": "https://img.invalid/style.png"}],
                    },
                    "usage": {"input_image_count": 2, "output_image_count": 1},
                },
            )
        assert str(request.url) == "https://img.invalid/style.png"
        return httpx.Response(200, content=image_bytes())

    app = create_app(config, transport=httpx.MockTransport(cloud_http))
    with TestClient(app) as client:
        with app.state.engine.connect() as conn:
            for asset in manifest["assets"]:
                row = conn.execute(select(files).where(files.c.id == asset["id"])).mappings().one()
                copied = config.data / row["path"]
                assert row["mime_type"] == asset.get("mime_type", "image/png")
                assert (row["width"], row["height"]) == (
                    asset["width"],
                    asset["height"],
                )
                assert row["size_bytes"] == copied.stat().st_size
                if "source_file" in asset:
                    assert copied.read_bytes() == (root / asset["source_file"]).read_bytes()
                    with Image.open(copied) as image:
                        assert image.size == (asset["width"], asset["height"])
                        if row["mime_type"] == "image/png":
                            assert image.format == "PNG" and min(image.size) >= 1024
                        else:
                            assert image.format == "JPEG" and max(image.size) == 1024
                        assert not image.getexif()
                else:
                    assert copied.read_bytes() == base64.b64decode(asset["png_base64"])

        account(client, "alice")
        photo = upload(client)
        response = post_job(
            client,
            {
                "type": "portrait",
                "inputs": [{"role": "person", "photo_id": photo["id"]}],
                "template_id": template_id,
                "consent_version": CONSENT_VERSION,
            },
            "builtin-style",
        )
        assert response.status_code == 202
        jid = response.json()["id"]
        assert complete(client, jid)["output_count"] == 1
        with app.state.engine.connect() as conn:
            inputs = conn.execute(
                select(job_inputs.c.role, job_inputs.c.file_id, job_inputs.c.position)
                .where(job_inputs.c.job_id == jid)
                .order_by(job_inputs.c.position)
            ).all()
        assert inputs == [
            ("person", photo["file_id"], 0),
            ("style", style_asset["id"], 1),
        ]
        account(client, "admin", login=True)
        usage = client.get(API + "/admin/usage").json()
        assert usage["reserved_microyuan"] == 0 and usage["settled_microyuan"] == 220_000
    assert len(submissions) == 1


def test_closed_portrait_and_concurrent_idempotency(config, cloud):
    app = create_app(config)
    with TestClient(app) as c:
        account(c, "admin", login=True)
        payload = portrait(upload(c)["id"])
        assert c.put(API + "/admin/portrait-switch", json={"enabled": False}).status_code == 200
        assert post_job(c, payload, "closed").json()["error"]["code"] == "PORTRAIT_DISABLED"
        assert c.get(API + "/admin/usage").json()["total"] == 0
        c.put(API + "/admin/portrait-switch", json={"enabled": True})
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda _: post_job(c, payload, "same"), range(2)))
        assert sorted(r.status_code for r in responses) == [200, 202]
        assert responses[0].json()["id"] == responses[1].json()["id"]
        assert c.get(API + "/admin/usage").json()["total"] == 1


def test_gpu_restart_uses_completion_from_same_attempt(config):
    import json

    captured = {}
    polled = threading.Event()

    def worker(request):
        if request.method == "POST":
            captured.update(json.loads(request.content))
            return httpx.Response(202, json={"execution_id": "local-exec", "status": "queued"})
        polled.set()
        return httpx.Response(200, json={"execution_id": "local-exec", "status": "running"})

    with TestClient(create_app(config, transport=httpx.MockTransport(worker))) as c:
        account(c, "alice")
        payload = body(upload(c)["id"], "virtual_tryon")
        payload["inputs"].append({"role": "garment", "photo_id": upload(c)["id"]})
        jid = post_job(c, payload, "gpu-restart").json()["id"]
        assert polled.wait(4)

    # The independently running worker completes while the web process is stopped.
    directory = config.data / captured["output_rel_dir"]
    (directory / "result.png").write_bytes(image_bytes())
    marker = {
        "job_id": jid,
        "attempt_id": captured["attempt_id"],
        "execution_id": "local-exec",
        "status": "succeeded",
        "output_rel_path": captured["output_rel_dir"] + "/result.png",
    }
    (directory / "done.json").write_text(json.dumps(marker), encoding="utf-8")

    def no_submission(request):
        pytest.fail(f"Persisted completion should not require another request: {request.method}")

    with TestClient(create_app(config, transport=httpx.MockTransport(no_submission))) as c:
        account(c, "alice", login=True)
        assert complete(c, jid)["works"][0]["kind"] == "tryon"


def test_origin_preflight_and_admin_routes(config):
    app = create_app(config)
    routes = {path.removeprefix(API) for path in app.openapi()["paths"] if "/admin/" in path}
    assert routes == {
        "/admin/users/{uid}/enabled",
        "/admin/jobs",
        "/admin/jobs/{jid}/cancel",
        "/admin/performance",
        "/admin/templates",
        "/admin/templates/{tid}",
        "/admin/templates/{tid}/versions",
        "/admin/templates/{tid}/versions/{version}/file",
        "/admin/templates/{tid}/versions/{version}/restore",
        "/admin/templates/{template_id}/availability",
        "/admin/jobs/failed",
        "/admin/usage",
        "/admin/portrait-switch",
        "/admin/tryon-switch",
        "/admin/overview",
        "/admin/users",
        "/admin/cleanup/run",
        "/admin/cleanup/runs",
        "/admin/audit",
        "/admin/cleanup",
        "/admin/health",
    }
    with TestClient(app) as c:
        headers = {
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Idempotency-Key,X-CSRF-Token",
        }
        preflight = c.options(API + "/jobs", headers=headers)
        assert preflight.headers["access-control-allow-origin"] == ORIGIN
        assert preflight.headers["access-control-allow-credentials"] == "true"
        headers["Origin"] = "https://unlisted.invalid"
        assert (
            "access-control-allow-origin" not in c.options(API + "/jobs", headers=headers).headers
        )


def test_studio_accounts_budget_and_admin(config):
    with TestClient(create_app(config)) as c:
        uid = account(c, "profile-test")
        assert c.get(API + "/jobs/budget").json()["remaining"] == config.daily_budget
        assert c.get(API + "/admin/users").status_code == 403
        assert c.get(API + "/admin/jobs").status_code == 403
        assert c.patch(API + "/auth/profile", json={"nickname": "小朱"}).json()["nickname"] == "小朱"
        avatar = c.post(API + "/auth/avatar", files={"file": ("icon.png", image_bytes())})
        assert avatar.json()["avatar"].startswith("data:image/jpeg;base64,")
        assert c.post(API + "/auth/password", json={"current": "bad", "replacement": "new-password"}).status_code == 403
        changed = c.post(API + "/auth/password", json={"current": "user-password", "replacement": "new-password"})
        assert changed.status_code == 200
        assert changed.json()["csrf_token"] != c.headers["X-CSRF-Token"]
        account(c, "admin", login=True)
        assert c.get(API + "/admin/users").json()["total"] == 2
        assert c.put(API + f"/admin/users/{uid}/enabled", json={"enabled": False}).status_code == 200
        creds = {"username": "profile-test", "password": "new-password"}
        assert c.post(API + "/auth/login", json=creds).status_code == 403
        assert c.put(API + f"/admin/users/{uid}/enabled", json={"enabled": True}).status_code == 200
        assert c.post(API + "/auth/login", json=creds).status_code == 200


def test_billing_day_and_official_pagination(config):
    from unittest.mock import Mock

    from alibabacloud_bssopenapi20171214 import models as sdk
    from app.billing import day_window

    assert day_window("2026-12-31T15:59:59.999Z")[0] == "2026-12-31"
    assert day_window("2026-12-31T16:00:00.000Z") == (
        "2027-01-01", "2026-12-31T16:00:00.000Z", "2027-01-01T16:00:00.000Z")
    app = create_app(replace(config, billing_id="fake", billing_secret="fake", billing_product=""))
    with TestClient(app) as c:
        account(c, "viewer")
        assert c.get(API + "/billing/official").status_code == 403
        assert len(c.get(API + "/billing/personal").json()["days"]) == 7
        account(c, "admin", login=True)
        bills = app.state.bills
        bills.client = bills.connect()
        def respond(req):
            assert req.billing_cycle == req.billing_date[:7] and req.granularity == "DAILY"
            return sdk.DescribeInstanceBillResponse().from_map({"body": {
                "Success": True, "Data": {"NextToken": None if req.next_token else "page2",
                "Items": [{"ProductName": "大模型服务平台百炼", "Currency": "CNY",
                           "BillingDate": req.billing_date, "PretaxAmount": 0.121234},
                          {"ProductName": "ECS", "PretaxAmount": 100}]}}})
        call = bills.client.describe_instance_bill = Mock(side_effect=respond)
        report = c.get(API + "/billing/official?history=true").json()
        assert report["status"] == "ok" and report["total"] == 14
        assert all(day["amount"] == 242468 for day in report["days"])
        assert len(c.get(API + "/billing/official?history=true&page=2").json()["items"]) == 4
        assert call.call_count == 14
        bills.cache.clear()
        call.side_effect = ValueError("secret-error")
        failed = c.get(API + "/billing/official")
        assert "secret-error" not in failed.text and failed.json()["status"] == "error"
        assert failed.json()["days"][-1]["amount"] is None


def test_studio_preview_auth_and_limits(config, monkeypatch):
    from app import studio_bridge
    monkeypatch.setattr(studio_bridge, "preview", lambda data, params: (b"preview", ""))
    with TestClient(create_app(config)) as c:
        account(c, "studio-a")
        pid = upload(c)["id"]
        url = API + "/jobs/id-preview?photo_id=" + pid
        args = {"studio": {"outfit": "tie"}, "export_transparent": False}
        response = c.post(url, json=args)
        assert response.content == b"preview"
        assert "no-store" in response.headers["cache-control"]
        assert c.post(url, json={**args, "width": 2000}).status_code == 422
        assert c.post(url, json={**args, "export_transparent": True}).status_code == 422
        assert c.post(url, json={**args, "studio": {"lighting_strength": 201}}).status_code == 422
        assert c.get(API + "/jobs").json()["total"] == 0
        account(c, "studio-b")
        assert c.post(url, json=args).status_code == 404


def test_studio_missing_models(config, monkeypatch, tmp_path):
    from app import config as settings
    with TestClient(create_app(config)) as c:
        account(c, "missing-studio")
        pid = upload(c)["id"]
        url = API + "/jobs/id-preview?photo_id=" + pid
        args = {"studio": {"outfit": "tie"}, "export_transparent": False}
        root = tmp_path / "assets"
        monkeypatch.setattr(settings, "ROOT", root)
        assert not settings.studio_status()["original"]
        assert c.post(url, json=args).status_code == 503
        (root / "models").mkdir(parents=True)
        for name in ("yunet.onnx", "rvm_mobilenetv3_fp32.onnx"):
            (root / "models" / name).write_bytes(b"test")
        assert settings.studio_status() == {"original": True, "tie": False, "blazer": False}
        assert c.post(url, json=args).status_code == 503
        assert post_job(c, body(pid, **args), "missing-outfit").status_code == 503
        assert c.get(API + "/jobs").json()["total"] == 0


def test_portrait_deadline_after_restart(config, cloud):
    from app.jobs import portrait_deadline
    from datetime import datetime, UTC, timedelta
    from app.models import utc
    counts, flags = cloud
    with TestClient(create_app(config)) as c:
        account(c, "past-due")
        jid = post_job(c, portrait(upload(c)["id"]), "timeout").json()["id"]
        until(lambda: counts["poll"])
    start = datetime.now(UTC) - timedelta(seconds=181)
    assert portrait_deadline(utc(start)) == datetime.fromisoformat(utc(start)) + timedelta(seconds=180)
    with sqlite3.connect(config.data / "jingjian.sqlite3") as db:
        db.execute("UPDATE jj_job_start SET started_at=? WHERE job_id=?", (utc(start), jid))
    flags["ready"] = True
    with TestClient(create_app(config)) as c:
        account(c, "past-due", login=True)
        result = complete(c, jid, "unknown")
        assert result["step"] == "timeout" and "180" in result["error"]
        assert not result["retryable"] and not result["works"]
        assert counts["post"] == 1 and counts["download"] == 0
        account(c, "admin", login=True)
        assert c.get(API + "/admin/usage").json()["reserved_microyuan"] == 200000


@pytest.mark.parametrize("stage", ["poll_portrait", "download_portrait_image"])
def test_bounded_portrait_wait_and_no_paid_retry(config, cloud, monkeypatch, stage):
    import asyncio
    counts, flags = cloud
    flags["ready"] = True
    async def stall(*args):
        await asyncio.sleep(220)
    monkeypatch.setattr(qwen_provider, stage, stall)
    import os
    from datetime import datetime
    # Allow an opt-in real-clock run of the polling case without any external API.
    seconds = 180 if stage == "poll_portrait" and os.environ.get("JJ_REAL_TIMEOUT_TEST") == "1" else 0.6
    monkeypatch.setattr("app.jobs.PORTRAIT_SECONDS", seconds)
    with TestClient(create_app(config)) as c:
        account(c, "bounded")
        jid = post_job(c, portrait(upload(c)["id"]), "bounded").json()["id"]
        expected = "unknown" if stage == "poll_portrait" else "failed"
        if seconds == 180:
            end = time.monotonic() + 190
            while time.monotonic() < end:
                result = c.get(API+"/jobs/"+jid).json()
                if result["status"] == expected:
                    break
                time.sleep(0.25)
            assert result["status"] == expected
        else:
            result = complete(c, jid, expected)
        elapsed = datetime.fromisoformat(result["updated_at"]) - datetime.fromisoformat(result["started_at"])
        assert seconds < elapsed.total_seconds() < seconds + 5
        assert result["step"] == "timeout" and not result["retryable"]
        assert c.post(API+"/jobs/"+jid+"/retry", json={"consent_version": CONSENT_VERSION}).status_code == 409
        assert counts["post"] == 1
        account(c, "admin", login=True)
        ledger = c.get(API + "/admin/usage").json()
        assert ledger["items"][0]["state"] == ("unknown" if expected == "unknown" else "settled")
