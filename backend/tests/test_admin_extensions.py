"""Local-only acceptance tests for F01, F06 and F07. All databases are disposable."""

import io
import json
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Settings
from app.main import create_app

A = "/api/v1"
ADMIN = A + "/admin"
ORIGIN = "http://127.0.0.1:8000"
PASSWORD = "Test-only-Pass"


def image(color="teal"):
    f = io.BytesIO()
    Image.new("RGB", (32, 48), color).save(f, "PNG")
    return f.getvalue()


def start(config):
    def offline(_):
        raise AssertionError("Service should not make outgoing requests")

    return TestClient(create_app(config, transport=httpx.MockTransport(offline)))


@pytest.fixture(autouse=True)
def synthetic_photos(monkeypatch):
    # These API contract tests use tiny solid-color fixtures instead of portraits.
    monkeypatch.setattr("app.quality.check_person", lambda data: None)


@pytest.fixture
def config(tmp_path):
    return replace(
        Settings.load(),
        data=tmp_path / "testing",
        admin_password=PASSWORD,
        origins=frozenset([ORIGIN]),
        mock_types=frozenset(["id_photo", "virtual_tryon", "portrait"]),
        worker_token="",
        api_key="",
        api_host="",
        secure_cookie=False,
        poll_seconds=0.02,
    )


@pytest.fixture
def client(config):
    with start(config) as c:
        yield c


def session(c, cookie=None):
    c.cookies.clear()
    if cookie is not None:
        c.cookies.update(cookie)
    data = c.get(A + "/auth/session").json()
    c.headers.update({"Origin": ORIGIN, "X-CSRF-Token": data["csrf_token"]})
    return data["user"]


def sign(c, name, register=False, password=PASSWORD, expected=200):
    session(c)
    path = "/auth/register" if register else "/auth/login"
    response = c.post(A + path, json={"username": name, "password": password})
    assert response.status_code == (201 if register and expected == 200 else expected), (
        response.text
    )
    if response.is_success:
        c.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response


def photo(c):
    r = c.post(A + "/photos", files={"file": ("portrait.png", image(), "image/png")})
    assert r.status_code == 201
    return r.json()["id"]


def access(c, user_id, enabled, reason="课堂核对", **kwargs):
    return c.put(
        ADMIN + f"/users/{user_id}/enabled", json={"enabled": enabled, "reason": reason}, **kwargs
    )


def change(c, spec, tid=None, picture=None, **kwargs):
    upload = {"image": ("图片.png", picture, "image/png")} if picture is not None else None
    url = ADMIN + "/templates" + ("/" + tid if tid else "")
    return c.request(
        "PUT" if tid else "POST", url, data={"spec": json.dumps(spec)}, files=upload, **kwargs
    )


def task(c, pid, template, kind, key=None):
    return c.post(
        A + "/jobs",
        json={
            "type": kind,
            "template_id": template["id"],
            "template_version": template["version"],
            "inputs": [{"role": "person", "photo_id": pid}],
        },
        headers={"Idempotency-Key": key or str(uuid4())},
    )


def test_disable_every_session_then_relogin_and_audit(client):
    c = client
    member = sign(c, "member", True).json()["user"]
    pid = photo(c)
    first = httpx.Cookies(c.cookies)
    sign(c, "member")
    second = httpx.Cookies(c.cookies)
    assert access(c, member["id"], False).status_code == 403
    admin = sign(c, "admin").json()["user"]
    assert access(c, admin["id"], False).status_code == 403
    assert access(c, member["id"], False, "  ").status_code == 422
    assert access(c, member["id"], False, headers={"X-CSRF-Token": "invalid"}).status_code == 403
    assert access(c, member["id"], False).status_code == 200
    data = c.get(ADMIN + "/users", params={"q":"member"}).json()["items"][0]
    assert data["id"] == member["id"] and data["disabled"] is True
    assert sign(c, "member", expected=403).json()["error"]["code"] == "LOGIN_DISABLED"
    for cookie in [first, second]:
        assert session(c, cookie) is None
        assert c.get(A + f"/photos/{pid}/file").status_code == 401
    sign(c, "admin")
    assert access(c, member["id"], True, "已确认").status_code == 200
    logs = c.get(ADMIN + "/audit?action=account.status").json()["items"]
    assert [(row["after_value"], row["reason"]) for row in logs] == [
        (True, "已确认"),
        (False, "课堂核对"),
    ]
    assert all(row["target_id"] == member["id"] and row["target_name"] == "member" for row in logs)
    assert session(c, first) is None
    sign(c, "member")
    assert c.get(A + f"/photos/{pid}/file").status_code == 200


def test_disabled_status_survives_restart(config):
    with start(config) as c:
        uid = sign(c, "a", True).json()["user"]["id"]
        sign(c, "admin")
        assert access(c, uid, False).status_code == 200
    with start(config) as c:
        sign(c, "a", expected=403)
        sign(c, "admin")
        assert access(c, uid, True).is_success
        sign(c, "a")


def test_limit_survives_restart_expires_and_resets(config, monkeypatch):
    from app import accounts

    now = [1700000000.0]
    monkeypatch.setattr(accounts, "clock", lambda: now[0])
    with start(config) as c:
        sign(c, "learner", True)
        for _ in range(4):
            sign(c, "learner", password="bad", expected=401)
        sign(c, "learner")
        for _ in range(4):
            sign(c, "learner", password="bad", expected=401)
        now[0] += 901
        for _ in range(4):
            sign(c, "learner", password="bad", expected=401)
        r = sign(c, "learner", password="bad", expected=429)
        assert int(r.headers["retry-after"]) == 900
        assert r.json()["error"]["retry_after"] == 900
        sign(c, "admin")
    with start(config) as c:
        now[0] += 899
        r = sign(c, "learner", expected=429)
        assert int(r.headers["retry-after"]) == 1
        now[0] += 1
        sign(c, "learner")
        sign(c, "learner", password="bad", expected=401)


def test_template_permissions_validation_and_upload(client):
    c = client
    spec = {"name": "样式", "type": "portrait_style", "params": {"prompt": "侧光"}}
    sign(c, "regular", True)
    assert change(c, spec).status_code == 403
    assert c.get(ADMIN + "/templates/missing/versions").status_code == 403
    sign(c, "admin")
    assert change(c, spec, headers={"X-CSRF-Token": "bad"}).status_code == 403
    assert change(c, {**spec, "asset_file_id": str(uuid4())}).status_code == 422
    assert change(c, {**spec, "params": {"prompt": "  "}}).status_code == 422
    assert change(c, {**spec, "name": "  "}).status_code == 422
    assert change(c, {"name": "上衣", "type": "garment", "params": {}}).status_code == 422
    assert (
        change(
            c, {"name": "超限", "type": "id_photo", "params": {"width": 8000, "height": 8000}}
        ).status_code
        == 422
    )
    assert change(c, spec, picture=b"broken").status_code == 422
    assert change(c, spec, picture=image()).status_code == 201
    assert change(c, spec).status_code == 409


def test_performance_report_is_admin_only_and_static(client):
    c = client
    path = ADMIN + "/performance"
    assert c.get(path).status_code == 401
    sign(c, "member", True)
    assert c.get(path).status_code == 403
    sign(c, "admin")
    r = c.get(path)
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "no-store" in r.headers["cache-control"]
    assert "50 人在线" in r.text and "10 人同时制证" in r.text
    assert "<script" not in r.text and PASSWORD not in r.text and "file:" not in r.text
    assert c.get(ADMIN + "/overview").json()["production"]["total"] == 0


def test_upgrade_restart_preserves_drafts_references_and_version_notes(config):
    with start(config) as c:
        sign(c, "admin")
        current = c.get(A + "/templates?type=portrait_style").json()["items"][0]
        change_spec = {
            "type": "portrait_style",
            "name": "重启后保留",
            "params": {"prompt": "自然光"},
            "expected_version": current["version"],
        }
        r = change(c, change_spec, current["id"], image())
        assert r.status_code == 200, r.text
        link = r.json()["preview_url"]
        data = c.get(link).content
        draft = change(
            c, {"name": "草稿", "type": "garment", "params": {}}, picture=image("blue")
        ).json()
    with start(config) as c:
        sign(c, "admin")
        versions = c.get(ADMIN + "/templates/" + current["id"] + "/versions").json()["items"]
        assert [v["version"] for v in versions] == [2, 1]
        assert versions[0]["name"] == "重启后保留"
        assert c.get(link).content == data
        all_items = c.get(A + "/templates?include_unavailable=true").json()["items"]
        assert not next(t for t in all_items if t["id"] == draft["id"])["available"]
        assert c.get(ADMIN + "/audit?action=template.update").json()["total"] == 1


@pytest.mark.parametrize(
    "kind,mode,settings,edit",
    [
        ("id_photo", "id_photo", {"width": 350, "height": 490}, {"width": 400, "height": 560}),
        (
            "garment",
            "virtual_tryon",
            {"garment_photo_type": "flat-lay"},
            {"garment_photo_type": "model"},
        ),
        ("portrait_style", "portrait", {"prompt": "棚拍"}, {"prompt": "室外"}),
    ],
)
def test_versions_immutable_and_restorable(client, kind, mode, settings, edit):
    c = client
    sign(c, "admin")
    spec = {"name": "第一版", "type": kind, "params": settings}
    r = change(c, spec, picture=image())
    assert r.status_code == 201, r.text
    v1 = r.json()
    tid = v1["id"]
    assert v1["version"] == 1 and not v1["available"]
    admin_url = ADMIN + f"/templates/{tid}"
    path = A + f"/templates/{tid}/file"
    old_image = c.get(path).content
    sign(c, "student", True)
    pid = photo(c)
    assert c.get(path).status_code == 404
    assert not any(t["id"] == tid for t in c.get(A + "/templates").json()["items"])
    assert task(c, pid, v1, mode).status_code == 404
    sign(c, "admin")
    assert c.patch(admin_url + "/availability", json={"available": True}).is_success
    sign(c, "student")
    key = str(uuid4())
    j = task(c, pid, v1, mode, key)
    assert j.status_code == 202, j.text
    assert j.json()["template_version"] == 1
    sign(c, "admin")
    update = {**spec, "name": "第二版", "params": edit, "expected_version": 1}
    v2 = change(c, update, tid, image("red"))
    assert v2.status_code == 200, v2.text
    assert v2.json()["version"] == 2 and v2.json()["available"]
    assert c.get(path).content != old_image
    assert change(c, update, tid).status_code == 409
    history = c.get(admin_url + "/versions").json()["items"]
    assert [r["version"] for r in history] == [2, 1]
    assert c.get(history[-1]["preview_url"]).content == old_image
    sign(c, "student")
    assert c.get(history[-1]["preview_url"]).status_code == 403
    assert task(c, pid, v1, mode).status_code == 409
    assert task(c, pid, v1, mode, key).json()["id"] == j.json()["id"]
    current = c.get(A + "/jobs/" + j.json()["id"]).json()
    assert current["template_version"] == 1 and current["params"] == j.json()["params"]
    assert task(c, pid, v2.json(), mode).status_code == 202
    sign(c, "admin")
    restored = c.post(admin_url + "/versions/1/restore", json={"expected_version": 2})
    assert restored.status_code == 200, restored.text
    assert restored.json()["version"] == 3 and restored.json()["name"] == v1["name"]
    assert c.get(path).content == old_image
    assert c.patch(admin_url + "/availability", json={"available": False}).is_success
    assert task(c, photo(c), restored.json(), mode).status_code == 404
    audit = c.get(ADMIN + "/audit", params={"target_id": tid}).json()
    assert {r["action"] for r in audit["items"]} == {
        "template.create",
        "template.update",
        "template.restore",
        "template.availability",
    }
