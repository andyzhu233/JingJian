"""Real HTTP E2E; start both services with the isolated .env before running."""
import json
from datetime import datetime, timezone
from pathlib import Path
import secrets
from time import perf_counter, sleep
from uuid import uuid4

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:8000/api/v1"
ORIGIN = "http://127.0.0.1:8000"
INPUTS = ROOT / "data/e2e_test/inputs"
OUT = ROOT / "data/e2e_test/outputs"
OUT.mkdir(parents=True, exist_ok=True)
STARTED = perf_counter()
RUN = uuid4().hex[:12]
doctor = (OUT / "doctor.log").read_text(encoding="utf-8-sig")
assert "诊断通过" in doctor
summary = {
    "run_id": RUN, "started_at_utc": datetime.now(timezone.utc).isoformat(),
    "status": "running", "api": API, "paid_cloud_submissions": 0,
    "doctor": {"passed": True, "log": str(OUT / "doctor.log"), "output": doctor.splitlines()},
    "http": [], "accounts": {}, "photos": {}, "jobs": {}, "outputs": {}, "checks": {},
}
SUMMARY = OUT / "e2e_summary.json"


def request(client, method, path, expected=200, **kwargs):
    started = perf_counter()
    response = client.request(method, path, **kwargs)
    summary["http"].append({
        "method": method, "path": response.url.path, "status_code": response.status_code,
        "expected": expected, "elapsed_seconds": perf_counter() - started,
    })
    SUMMARY.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    assert response.status_code == expected, f"{method} {path}: {response.status_code} {response.text}"
    return response


def authenticate(client, username, password, action):
    session = request(client, "GET", "/auth/session").json()
    client.headers["X-CSRF-Token"] = session["csrf_token"]
    result = request(client, "POST", f"/auth/{action}", 201 if action == "register" else 200,
                     json={"username": username, "password": password}).json()
    session = request(client, "GET", "/auth/session").json()
    assert session["user"]["id"] == result["user"]["id"]
    client.headers["X-CSRF-Token"] = session["csrf_token"]
    return session["user"]


def upload(client, filename):
    with (INPUTS / filename).open("rb") as image:
        role = "garment" if "garment" in filename else "person"
        photo = request(client, "POST", "/photos?role=" + role, 201,
                        files={"file": (filename, image, "image/jpeg")}).json()
    summary["photos"][filename] = photo
    return photo["id"]


def job(client, label, kind, inputs, params):
    started = perf_counter()
    body = {"type": kind, "inputs": [{"role": role, "photo_id": pid} for role, pid in inputs], "params": params}
    accepted = request(client, "POST", "/jobs", 202, json=body,
                       headers={"Idempotency-Key": f"e2e-{RUN}-{label}"}).json()
    states = []
    deadline = perf_counter() + 600
    while True:
        current = request(client, "GET", "/jobs/" + accepted["id"]).json()
        if not states or states[-1] != current["status"]:
            states.append(current["status"])
        assert not current["mock"], current
        assert current["status"] in ("queued", "running", "succeeded"), current
        if current["status"] == "succeeded":
            break
        assert perf_counter() < deadline, f"Timed out: {current}"
        sleep(2)
    summary["jobs"][label] = {**current, "elapsed_seconds": perf_counter() - started, "observed_states": states}
    print(f"{label}: succeeded in {summary['jobs'][label]['elapsed_seconds']:.2f}s", flush=True)
    return current


def download(client, work, filename):
    response = request(client, "GET", f"/works/{work['id']}/file")
    path = OUT / filename
    path.write_bytes(response.content)
    with Image.open(path) as image:
        image.load()
        record = {"path": str(path), "work_id": work["id"], "kind": work["kind"],
                  "pixels": list(image.size), "bytes": path.stat().st_size,
                  "mode": image.mode, "format": image.format}
        if "dpi" in image.info:
            record["dpi"] = list(image.info["dpi"])
    summary["outputs"][filename] = record
    return record


with httpx.Client(base_url=API, headers={"Origin": ORIGIN}, timeout=90, trust_env=False) as a, \
     httpx.Client(base_url=API, headers={"Origin": ORIGIN}, timeout=90, trust_env=False) as b, \
     httpx.Client(base_url=API, headers={"Origin": ORIGIN}, timeout=90, trust_env=False) as admin:
    print("Scenario 1: authentication, Origin and CSRF", flush=True)
    request(a, "GET", "/photos", 401)
    summary["accounts"]["A"] = authenticate(a, f"e2e_A_{RUN}", secrets.token_urlsafe(24), "register")
    summary["accounts"]["B"] = authenticate(b, f"e2e_B_{RUN}", secrets.token_urlsafe(24), "register")
    request(a, "POST", "/auth/logout", 403, headers={"Origin": "http://untrusted.invalid"})
    request(a, "POST", "/auth/logout", 403, headers={"X-CSRF-Token": ""})
    summary["checks"]["auth_origin_csrf"] = True
    templates = request(a, "GET", "/templates").json()
    assert templates["capabilities"]["id_photo"]["available"]
    assert templates["capabilities"]["virtual_tryon"]["available"]
    assert not templates["capabilities"]["portrait"]["available"]

    print("Scenario 2: real Hivision blue ID, transparent PNG and six-inch layout", flush=True)
    id1 = upload(a, "id_person_1.jpg")
    id1_job = job(a, "id1", "id_photo", [("person", id1)], {
        "width": 295, "height": 413, "dpi": 300, "background": "#438EDB",
        "export_transparent": True, "generate_print_layout": True,
    })
    assert {w["kind"] for w in id1_job["works"]} == {"standard", "transparent", "print_layout"}
    for work in id1_job["works"]:
        kind = work["kind"]
        extension = "png" if kind == "transparent" else "jpg"
        info = download(a, work, f"id1_{kind}.{extension}")
        assert info["pixels"] == ([1795, 1205] if kind == "print_layout" else [295, 413])
        assert all(round(dpi) == 300 for dpi in info["dpi"])
    with Image.open(OUT / "id1_transparent.png") as image:
        assert image.mode == "RGBA"
        assert image.getchannel("A").getextrema() == (0, 255)
    summary["checks"]["id1_transparent_alpha"] = True

    print("Scenario 3: real Hivision two-inch white ID, maximum 50 KB", flush=True)
    id2 = upload(a, "id_person_2.jpg")
    id2_job = job(a, "id2", "id_photo", [("person", id2)], {
        "width": 413, "height": 579, "dpi": 300, "background": "#FFFFFF",
        "max_file_kb": 50, "export_transparent": False, "generate_print_layout": False,
    })
    assert len(id2_job["works"]) == 1
    info = download(a, id2_job["works"][0], "id2_standard.jpg")
    assert info["pixels"] == [413, 579] and info["bytes"] <= 50 * 1024
    assert info["dpi"] == [300, 300]

    print("Scenario 4: real GPU flat-lay try-on through backend -> worker", flush=True)
    person1, garment1 = upload(a, "tryon_person_1.jpg"), upload(a, "tryon_garment_1.jpg")
    tryon1 = job(a, "tryon1", "virtual_tryon", [("person", person1), ("garment", garment1)], {
        "category": "tops", "garment_photo_type": "flat-lay", "num_timesteps": 30, "seed": 42,
    })
    assert len(tryon1["works"]) == 1
    assert download(a, tryon1["works"][0], "tryon1_result.png")["format"] == "PNG"

    print("Scenario 5: model suit try-on -> save-as-photo -> real Hivision", flush=True)
    person2, garment2 = upload(a, "tryon_person_2.jpg"), upload(a, "tryon_garment_2.jpg")
    tryon2 = job(a, "tryon2", "virtual_tryon", [("person", person2), ("garment", garment2)], {
        "category": "tops", "garment_photo_type": "model", "num_timesteps": 30, "seed": 42,
    })
    assert len(tryon2["works"]) == 1
    suit_work = tryon2["works"][0]
    download(a, suit_work, "tryon2_result.png")
    saved = request(a, "POST", f"/works/{suit_work['id']}/save-as-photo", 201).json()
    summary["saved_photo"] = saved
    formal = job(a, "formal_id", "id_photo", [("person", saved["id"])], {
        "width": 295, "height": 413, "dpi": 300, "background": "#438EDB",
        "export_transparent": False, "generate_print_layout": False,
    })
    assert len(formal["works"]) == 1
    info = download(a, formal["works"][0], "tryon2_formal_id.jpg")
    assert info["pixels"] == [295, 413] and info["dpi"] == [300, 300]

    print("Scenario 6: ownership isolation, all five admin endpoints, OpenAPI", flush=True)
    for photo in [*summary["photos"].values(), saved]:
        request(b, "GET", f"/photos/{photo['id']}/file", 404)
    for result in summary["jobs"].values():
        request(b, "GET", f"/jobs/{result['id']}", 404)
        for work in result["works"]:
            request(b, "GET", f"/works/{work['id']}/file", 404)
            request(b, "POST", f"/works/{work['id']}/save-as-photo", 404)
    request(b, "POST", "/jobs", 404, headers={"Idempotency-Key": f"e2e-{RUN}-foreign"}, json={
        "type": "id_photo", "inputs": [{"role": "person", "photo_id": id1}], "params": {},
    })
    assert request(b, "GET", "/photos").json()["total"] == 0
    assert request(b, "GET", "/jobs").json()["total"] == 0
    assert request(b, "GET", "/works").json()["total"] == 0
    summary["checks"]["cross_account_404"] = True

    admin_name, admin_password = (ROOT / "data/e2e_run/secrets/admin-init.txt").read_text(encoding="utf-8").splitlines()
    administrator = authenticate(admin, admin_name, admin_password, "login")
    assert administrator["is_admin"]
    template_id = next(t["id"] for t in templates["items"] if t["type"] == "id_photo")
    endpoints = [
        ("PATCH", f"/admin/templates/{template_id}/availability", {"available": False}),
        ("GET", "/admin/jobs/failed", None), ("GET", "/admin/usage", None),
        ("PUT", "/admin/portrait-switch", {"enabled": False}), ("GET", "/admin/health", None),
    ]
    for method, path, body in endpoints:
        request(b, method, path, 403, json=body)
    summary["admin"] = {}
    for method, path, body in endpoints:
        result = request(admin, method, path, json=body).json()
        summary["admin"][method + " " + path] = result
    assert template_id not in {t["id"] for t in request(a, "GET", "/templates").json()["items"]}
    request(admin, "PATCH", f"/admin/templates/{template_id}/availability", json={"available": True})
    assert template_id in {t["id"] for t in request(a, "GET", "/templates").json()["items"]}
    health = summary["admin"]["GET /admin/health"]
    assert health["backend"]["scheduler_running"] and health["sqlite"]["status"] == "ok"
    assert health["gpu_worker"]["model_loaded"] and not health["gpu_worker"]["busy"]
    assert not health["portrait"]["enabled"] and not health["portrait"]["configured"]
    usage = summary["admin"]["GET /admin/usage"]
    assert usage["total"] == usage["reserved_microyuan"] == usage["settled_microyuan"] == 0
    failed = summary["admin"]["GET /admin/jobs/failed"]
    assert all(item["status"] in ("failed", "unknown") for item in failed["items"])
    summary["checks"]["all_five_admin_endpoints"] = True
    summary["checks"]["no_paid_api_usage"] = True
    schema = request(admin, "GET", ORIGIN + "/openapi.json").json()
    (ROOT / "docs/openapi.json").write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary["openapi"] = {"path": str(ROOT / "docs/openapi.json"), "paths": len(schema["paths"])}

summary.update(status="passed", elapsed_seconds=perf_counter() - STARTED,
               completed_at_utc=datetime.now(timezone.utc).isoformat())
SUMMARY.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"PASS: five real jobs, seven outputs, {len(summary['http'])} HTTP checks, {summary['elapsed_seconds']:.2f}s", flush=True)
