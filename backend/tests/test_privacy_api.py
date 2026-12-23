"""A04 end-to-end tests against the group's own FastAPI routes and SQLite database.

Use an empty temporary data directory. The existing development mock replaces only
the image inference operation. The client uses normal registration, login and CSRF.
"""

import json
import secrets
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import jobs, retention
from app.config import Settings
from app.main import create_app

BACKEND = Path(__file__).resolve().parents[1]
API = "/api/v1"
ORIGIN = "http://127.0.0.1:8000"


def reject_external(request):
    raise AssertionError("This test must never call a GPU worker or a cloud API")


class PrivacyAPI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="jj-a04-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.password = secrets.token_urlsafe(18)
        self.config = replace(
            Settings.load(),
            data=self.root,
            origins=frozenset([ORIGIN]),
            admin_password=self.password,
            api_key="",
            api_host="",
            worker_token="",
            gpu_url="",
            daily_budget=0,
            job_budget=0,
            secure_cookie=False,
            mock_types=frozenset(["id_photo", "virtual_tryon"]),
            poll_seconds=0.01,
        )
        self.app = create_app(self.config, transport=httpx.MockTransport(reject_external))
        self.service = self.enterContext(ExitStack())
        self.client = self.service.enter_context(TestClient(self.app))
        self.engine = self.app.state.engine

    def request(self, method, route, status=200, **kwargs):
        r = self.client.request(method, API + route, **kwargs)
        self.assertEqual(r.status_code, status, f"{method} {route.split('/')[1]} returned {r.status_code}")
        return r

    def login(self, name, *, register=False):
        token = self.request("GET", "/auth/session").json()["csrf_token"]
        self.client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": token})
        result = self.request(
            "POST",
            "/auth/register" if register else "/auth/login",
            201 if register else 200,
            json={"username": name, "password": self.password},
        ).json()
        self.client.headers["X-CSRF-Token"] = result["csrf_token"]
        return result["user"]["id"]

    def upload(self):
        data = (BACKEND.parent / "assets/materials/style1_business_window.jpg").read_bytes()
        result = self.request(
            "POST", "/photos", 201, files={"file": ("sample.jpg", data, "image/jpeg")}
        ).json()
        self.assertEqual(
            datetime.fromisoformat(result["expires_at"]) - datetime.fromisoformat(result["created_at"]),
            timedelta(days=7),
        )
        return result["id"]

    def submit(self, pid, status=202):
        return self.request(
            "POST",
            "/jobs",
            status,
            headers={"Idempotency-Key": str(uuid4())},
            json={"type": "id_photo", "inputs": [{"role": "person", "photo_id": pid}]},
        ).json()

    def finish(self, pid):
        job = self.submit(pid)
        self.assertTrue(job["mock"])
        end = time.monotonic() + 10
        while time.monotonic() < end:
            current = self.request("GET", "/jobs/" + job["id"]).json()
            if current["status"] == "succeeded":
                self.assertEqual(len(current["works"]), 1)
                return job["id"], current["works"][0]["id"]
            self.assertIn(current["status"], ("queued", "running"))
            time.sleep(0.05)
        self.fail("Test scheduler did not finish the mock job")

    def expire(self, *ids):
        with self.engine.begin() as conn:
            for key in ids:
                changed = conn.exec_driver_sql(
                    "UPDATE jj_deadlines SET expires_at='2000-01-01T00:00:00.000Z' WHERE item_id=?", (key,)
                )
                self.assertEqual(changed.rowcount, 1)

    def test_studio_result_and_library_show_the_same_expiry(self):
        self.login("studio", register=True)
        jid, wid = self.finish(self.upload())
        output = self.request("GET", f"/jobs/{jid}").json()["works"][0]
        item = self.request("GET", "/works").json()["items"][0]
        self.assertEqual(output["id"], wid)
        self.assertEqual(output.get("expires_at"), item["expires_at"])
        self.assertEqual(
            datetime.fromisoformat(output["expires_at"]) - datetime.fromisoformat(item["created_at"]),
            timedelta(days=7),
        )

    def test_owner_boundary_active_job_history_and_last_saved_reference(self):
        self.login("author", register=True)
        pid = self.upload()
        jid, wid = self.finish(pid)
        saved = self.request("POST", f"/works/{wid}/save-as-photo", 201).json()
        sid = saved["id"]
        self.assertTrue(saved["expires_at"])
        self.login("another", register=True)
        for kind, key in (("photos", pid), ("works", wid), ("photos", sid)):
            self.request("GET", f"/{kind}/{key}/file", 404)
            self.request("DELETE", f"/{kind}/{key}", 404)
        self.request("GET", f"/jobs/{jid}", 404)
        self.login("author")
        self.request("DELETE", f"/works/{wid}", 204)
        self.request("GET", f"/works/{wid}/file", 404)
        self.assertTrue(self.request("GET", f"/photos/{sid}/file").content)
        self.request("DELETE", f"/photos/{sid}", 204)
        self.request("DELETE", f"/photos/{pid}", 204)
        self.assertFalse(list((self.root / "works").glob("*/*.*")))
        self.assertFalse(list((self.root / "uploads").glob("*/*.*")))
        self.assertEqual(self.request("GET", f"/jobs/{jid}").json()["works"], [])
        self.request("DELETE", f"/jobs/{jid}", 204)
        self.assertEqual(retention.sweep(self.engine, self.root)["removed"], 0)

    def test_expired_links_cannot_be_reused_even_before_background_cleanup(self):
        self.login("owner", register=True)
        pid = self.upload()
        jid, wid = self.finish(pid)
        self.expire(pid, wid)
        self.assertEqual(self.request("GET", "/photos").json()["total"], 0)
        self.assertEqual(self.request("GET", "/works").json()["total"], 0)
        self.request("GET", f"/photos/{pid}/file", 404)
        self.request("GET", f"/works/{wid}/file", 404)
        self.request("POST", f"/works/{wid}/save-as-photo", 404)
        self.submit(pid, 404)
        self.assertEqual(self.request("GET", f"/jobs/{jid}").json()["works"], [])
        self.assertTrue(list((self.root / "uploads").glob("*/*.*")))
        self.login("admin")
        self.assertEqual(self.request("GET", "/admin/cleanup").json()["expired_waiting"], 2)
        self.assertEqual(retention.sweep(self.engine, self.root, batch=1)["removed"], 2)
        result = self.request("GET", "/admin/cleanup").json()
        self.assertEqual((result["pending"], result["cleaned"], result["expired_waiting"]), (0, 2, 0))

    def test_real_sessions_admin_audit_and_csrf(self):
        for route in ("/admin/audit", "/admin/cleanup"):
            self.request("GET", route, 401)
        self.login("member", register=True)
        for route in ("/admin/audit", "/admin/cleanup"):
            self.request("GET", route, 403)
        actor = self.login("admin")
        item = self.request("GET", "/templates").json()["items"][0]
        tid = item["id"]
        self.request(
            "PATCH",
            f"/admin/templates/{tid}/availability",
            403,
            json={"available": False},
            headers={"X-CSRF-Token": "wrong"},
        )
        self.request("PATCH", f"/admin/templates/{tid}/availability", json={"available": False})
        self.request("PUT", "/admin/portrait-switch", json={"enabled": False})
        audit = self.request("GET", "/admin/audit", params={"actor_id": actor})
        self.assertIn("no-store", audit.headers["cache-control"])
        self.assertEqual(
            [r["action"] for r in audit.json()["items"]],
            ["portrait.switch", "template.availability", "admin.login"],
        )
        self.assertNotIn(self.password, audit.text)
        self.assertNotIn(self.client.headers["X-CSRF-Token"], audit.text)
        targeted = self.request("GET", "/admin/audit", params={"target_id": tid}).json()
        self.assertEqual(targeted["total"], 1)
        self.assertFalse(targeted["items"][0]["after_value"])
        self.assertFalse(self.config.portrait_enabled())

    def test_delete_while_in_use_pins_input_only_until_job_ends(self):
        self.login("owner", register=True)
        pid = self.upload()
        started, finish = Event(), Event()
        render = jobs.mock_outputs

        def blocked(person, destination):
            started.set()
            if not finish.wait(15):
                raise RuntimeError("Timed out waiting for test")
            return render(person, destination)

        with patch.object(jobs, "mock_outputs", blocked):
            try:
                jid = self.submit(pid)["id"]
                self.assertTrue(started.wait(5))
                self.request("DELETE", f"/photos/{pid}", 204)
                self.request("GET", f"/photos/{pid}/file", 404)
                self.submit(pid, 404)
                self.assertEqual(retention.sweep(self.engine, self.root)["held"], 1)
                self.assertEqual(len(list((self.root / "uploads").glob("*/*.*"))), 1)
            finally:
                finish.set()
            end = time.monotonic() + 10
            while time.monotonic() < end:
                job = self.request("GET", f"/jobs/{jid}").json()
                if job["status"] == "succeeded":
                    break
                self.assertIn(job["status"], ("running", "queued"))
                time.sleep(0.05)
            else:
                self.fail("Pending job did not finish")
        self.assertEqual(retention.sweep(self.engine, self.root)["removed"], 1)
        self.assertFalse(list((self.root / "uploads").glob("*/*.*")))
        wid = job["works"][0]["id"]
        self.assertTrue(self.request("GET", f"/works/{wid}/file").content)
        self.assertEqual(retention.sweep(self.engine, self.root)["removed"], 0)

    def test_disk_lock_revokes_access_and_exposes_no_path_to_admin(self):
        self.login("member", register=True)
        pid = self.upload()
        target, = (self.root / "uploads").glob("*/*.*")
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path == target:
                raise PermissionError(13, "test lock", str(path))
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", locked):
            self.request("DELETE", f"/photos/{pid}", 204)
            self.request("GET", f"/photos/{pid}/file", 404)
            self.assertTrue(target.is_file())
            self.login("admin")
            report = self.request("GET", "/admin/cleanup")
            self.assertIn("no-store", report.headers["cache-control"])
            self.assertNotIn(target.name, report.text)
            self.assertNotIn(pid, report.text)
            self.assertEqual((report.json()["pending"], report.json()["failed"]), (1, 1))
        self.assertEqual(retention.sweep(self.engine, self.root)["removed"], 1)
        self.assertFalse(target.exists())
        status = self.request("GET", "/admin/cleanup").json()
        self.assertEqual((status["pending"], status["failed"], status["cleaned"]), (0, 0, 1))

    def test_admin_docs_match_registered_routes(self):
        stored = json.loads((BACKEND.parent / "docs/openapi.json").read_text(encoding="utf-8"))
        runtime = self.app.openapi()["paths"]
        for endpoint in ("/admin/audit", "/admin/cleanup"):
            path = API + endpoint
            self.assertEqual(set(runtime[path]), {"get"})
            self.assertEqual(stored["paths"][path], runtime[path])

    def test_restart_catches_expiration_without_clearing_other_photos(self):
        self.login("owner", register=True)
        expired = self.upload()
        fresh = self.upload()
        self.expire(expired)
        # The existing service stops and releases its process lock before a second start.
        self.service.close()
        revived = create_app(self.config, transport=httpx.MockTransport(reject_external))
        with TestClient(revived) as client:
            self.client = client
            self.login("owner")
            end = time.monotonic() + 5
            while time.monotonic() < end:
                with revived.state.engine.connect() as c:
                    if (
                        c.exec_driver_sql(
                            "SELECT count(*) FROM jj_reclaim WHERE cleaned_at IS NOT NULL"
                        ).scalar()
                        == 1
                    ):
                        break
                time.sleep(0.02)
            else:
                self.fail("Expected the first maintenance pass to complete on startup")
            self.assertEqual([p["id"] for p in self.request("GET", "/photos").json()["items"]], [fresh])
            self.request("GET", f"/photos/{expired}/file", 404)
            self.request("GET", f"/photos/{fresh}/file")
