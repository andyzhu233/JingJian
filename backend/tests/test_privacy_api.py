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
from contextlib import closing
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
        self.assertEqual(
            r.status_code, status, f"{method} {route.split('/')[1]} returned {r.status_code}"
        )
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
        data = (BACKEND / "tests/fixtures/glasses.jpg").read_bytes()
        result = self.request(
            "POST", "/photos", 201, files={"file": ("sample.jpg", data, "image/jpeg")}
        ).json()
        self.assertEqual(
            datetime.fromisoformat(result["expires_at"])
            - datetime.fromisoformat(result["created_at"]),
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
                    "UPDATE jj_deadlines SET expires_at='2000-01-01T00:00:00.000Z' WHERE item_id=?",
                    (key,),
                )
                self.assertEqual(changed.rowcount, 1)

    def test_source_comparison_respects_expiration_and_owner(self):
        self.login("owner", register=True)
        pid = self.upload()
        _, wid = self.finish(pid)
        route = f"/works/{wid}/source"
        self.assertEqual(self.request("GET", route).json()["photo_id"], pid)
        self.login("other", register=True)
        self.request("GET", route, 404)
        self.login("owner")
        self.expire(pid)
        self.assertIsNone(self.request("GET", route).json()["photo_id"])
        self.expire(wid)
        self.request("GET", route, 404)

    def test_cancel_queued_releases_last_reference_and_is_audited(self):
        self.login("owner", register=True)
        pid = self.upload()
        with patch.dict(jobs.LIMITS, {"id_photo": 0}):
            jid = self.submit(pid)["id"]
            self.request("DELETE", f"/photos/{pid}", 204)
            self.request("POST", f"/admin/jobs/{jid}/cancel", 403, json={})
            self.login("admin")
            self.assertEqual(self.request("GET", "/admin/cleanup").json()["pending"], 1)
            self.request("POST", f"/admin/jobs/{jid}/cancel", json={})
            self.request("POST", f"/admin/jobs/{jid}/cancel", 409, json={})
            self.assertEqual(self.request("GET", "/admin/cleanup").json()["pending"], 0)
            event = self.request("GET", "/admin/audit?action=job.cancel").json()["items"][0]
            self.assertEqual(event["target_id"], jid)
        self.assertFalse(list((self.root / "uploads").glob("*/*.*")))

    def test_legacy_disabled_account_survives_switch_to_studio(self):
        member = self.login("member", register=True)
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS jj_disabled_accounts(user_id TEXT PRIMARY KEY, disabled_at TEXT)"
            )
            conn.exec_driver_sql(
                "INSERT INTO jj_disabled_accounts VALUES (?, '2026-12-21')", (member,)
            )
        self.service.close()
        for iteration in (1, 2):
            with TestClient(
                create_app(self.config, transport=httpx.MockTransport(reject_external))
            ) as client:
                self.client = client
                self.login("admin")
                data = self.request("GET", "/admin/users", params={"q": "member"}).json()["items"][
                    0
                ]
                self.assertEqual(data["disabled"], iteration == 1)
                if iteration == 1:
                    self.request("PUT", f"/admin/users/{member}/enabled", json={"enabled": True})
                self.login("member")

    def test_studio_result_and_library_show_the_same_expiry(self):
        self.login("studio", register=True)
        jid, wid = self.finish(self.upload())
        output = self.request("GET", f"/jobs/{jid}").json()["works"][0]
        item = self.request("GET", "/works").json()["items"][0]
        self.assertEqual(output["id"], wid)
        self.assertEqual(output.get("expires_at"), item["expires_at"])
        self.assertEqual(
            datetime.fromisoformat(output["expires_at"])
            - datetime.fromisoformat(item["created_at"]),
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
        self.assertEqual(
            (result["pending"], result["cleaned"], result["expired_waiting"]), (0, 2, 0)
        )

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
        # No manual sweep: finishing the job must wake the pending deletion.
        deadline = time.monotonic() + 3
        while list((self.root / "uploads").glob("*/*.*")) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(list((self.root / "uploads").glob("*/*.*")))
        wid = job["works"][0]["id"]
        self.assertTrue(self.request("GET", f"/works/{wid}/file").content)
        self.assertEqual(retention.sweep(self.engine, self.root)["removed"], 0)

    def test_disk_lock_revokes_access_and_exposes_no_path_to_admin(self):
        self.login("member", register=True)
        pid = self.upload()
        (target,) = (self.root / "uploads").glob("*/*.*")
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

    def test_console_permissions_and_confirmation(self):
        endpoints = ("/admin/overview", "/admin/users", "/admin/cleanup/runs")
        for route in endpoints:
            self.request("GET", route, 401)
        self.login("user", register=True)
        for route in endpoints:
            self.request("GET", route, 403)
        calls = (
            ("PUT", "/admin/tryon-switch", {"enabled": False}),
            ("POST", "/admin/cleanup/run", {"confirm": "expired-only"}),
        )
        for method, route, data in calls:
            self.request(method, route, 403, json=data)
        self.login("admin")
        for method, route, data in calls:
            self.request(method, route, 403, json=data, headers={"X-CSRF-Token": "wrong"})
            self.request(
                method, route, 403, json=data, headers={"Origin": "https://example.invalid"}
            )
        self.request("POST", "/admin/cleanup/run", 422, json={})
        self.request("POST", "/admin/cleanup/run", 422, json={"confirm": "all"})
        for route in endpoints:
            self.assertIn("no-store", self.request("GET", route).headers["cache-control"])

    def test_console_metrics_user_search_and_privacy(self):
        self.login("admin")
        empty = self.request("GET", "/admin/overview").json()
        self.assertEqual((empty["users"], empty["storage_bytes"]), (0, 0))
        self.assertIsNone(empty["production"]["success_rate"])
        self.login("Ann_%", register=True)
        pid = self.upload()
        jid, wid = self.finish(pid)
        self.request("POST", f"/works/{wid}/save-as-photo", 201)
        self.login("another", register=True)
        self.login("admin")
        snapshot = self.request("GET", "/admin/overview").json()
        self.assertEqual((snapshot["users"], snapshot["photos"], snapshot["works"]), (2, 2, 1))
        self.assertEqual((snapshot["production"]["total"], snapshot["production"]["mock"]), (0, 1))
        with self.engine.begin() as conn:
            size = conn.exec_driver_sql(
                "SELECT sum(size_bytes) FROM files WHERE user_id IS NOT NULL"
            ).scalar()
            conn.exec_driver_sql("UPDATE jobs SET mock=0 WHERE id=?", (jid,))
        self.assertEqual(snapshot["storage_bytes"], size)
        real = self.request("GET", "/admin/overview").json()["production"]
        self.assertEqual(real["success_rate"], 100)
        self.assertEqual(len(real["days"]), 7)
        self.assertEqual(sum(day["count"] for day in real["days"]), 1)
        query = self.request("GET", "/admin/users", params={"q": "_%"})
        self.assertEqual(query.json()["total"], 1)
        user = query.json()["items"][0]
        self.assertEqual((user["username"], user["photos"], user["works"]), ("Ann_%", 2, 1))
        self.assertEqual(user["storage_bytes"], size)
        for private in (pid, jid, wid, "password", "token", "sample.jpg", "uploads/", "file_id"):
            self.assertNotIn(private, query.text)
        self.assertEqual(len(self.request("GET", "/admin/users?page_size=1").json()["items"]), 1)

    def test_console_cleanup_only_due_media_and_record_result(self):
        self.login("owner", register=True)
        fresh, due = self.upload(), self.upload()
        self.expire(due)
        self.login("admin")
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                "UPDATE jj_deadlines SET expires_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','+2 hours') "
                "WHERE item_id=?",
                (fresh,),
            )
        report = self.request("GET", "/admin/overview").json()
        self.assertEqual(report["photos"], 1)
        self.assertEqual(report["cleanup"]["expiring_24h"], 1)
        self.assertEqual(report["cleanup"]["expired_waiting"], 1)
        options = {"confirm": "expired-only"}
        result = self.request("POST", "/admin/cleanup/run", json=options).json()
        self.assertEqual((result["expired"], result["removed"], result["failed"]), (1, 1, 0))
        latest = self.request("GET", "/admin/cleanup/runs").json()["items"][0]
        self.assertEqual(
            (latest["source"], latest["removed"], latest["outcome"]), ("manual", 1, "succeeded")
        )
        self.assertTrue(latest["finished_at"])
        self.assertEqual(self.request("GET", "/admin/audit?action=cleanup.run").json()["total"], 1)
        again = self.request("POST", "/admin/cleanup/run", json=options).json()
        self.assertEqual(again["removed"], 0)
        self.login("owner")
        self.request("GET", f"/photos/{fresh}/file")
        self.request("GET", f"/photos/{due}/file", 404)

    def test_console_tryon_switch_enforced_and_persisted(self):
        self.login("admin")
        pid = self.upload()
        self.request("PUT", "/admin/tryon-switch", json={"enabled": False})
        caps = self.request("GET", "/templates").json()["capabilities"]
        self.assertFalse(caps["virtual_tryon"]["available"])
        self.assertTrue(caps["id_photo"]["available"])
        self.assertFalse(self.request("GET", "/admin/health").json()["tryon"]["enabled"])
        log = self.request("GET", "/admin/audit?action=tryon.switch").json()["items"][0]
        self.assertEqual((log["before_value"], log["after_value"]), (True, False))
        self.service.close()
        with TestClient(
            create_app(self.config, transport=httpx.MockTransport(reject_external))
        ) as client:
            self.client = client
            self.login("admin")
            self.assertFalse(self.request("GET", "/admin/health").json()["tryon"]["enabled"])
            body = {
                "type": "virtual_tryon",
                "inputs": [
                    {"role": "person", "photo_id": pid},
                    {"role": "garment", "photo_id": pid},
                ],
            }
            response = self.request(
                "POST", "/jobs", 503, json=body, headers={"Idempotency-Key": str(uuid4())}
            )
            self.assertEqual(response.json()["error"]["code"], "TRYON_DISABLED")
            self.request("PUT", "/admin/tryon-switch", json={"enabled": True})
            self.assertTrue(
                self.request("GET", "/templates").json()["capabilities"]["virtual_tryon"][
                    "available"
                ]
            )

    def test_console_busy_interrupted_and_no_path_in_run_history(self):
        self.login("admin")
        runner = self.app.state.cleanup_runner
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.request("GET", "/admin/overview").json()["cleanup"]["latest"]:
                break
            time.sleep(0.02)
        body = {"confirm": "expired-only"}
        with runner.lock:
            self.request("POST", "/admin/cleanup/run", 409, json=body)
        with (
            patch.object(retention, "sweep", side_effect=OSError("PRIVATE PATH")),
            self.assertRaises(OSError),
        ):
            self.request("POST", "/admin/cleanup/run", 500, json=body)
        result = self.request("GET", "/admin/cleanup/runs")
        self.assertNotIn("PRIVATE", result.text)
        self.assertEqual(result.json()["items"][0]["outcome"], "failed")
        self.assertFalse(runner.lock.locked())
        self.assertEqual(
            self.request("GET", "/admin/audit?action=cleanup.run&outcome=failed").json()["total"], 1
        )

    def test_admin_docs_match_registered_routes(self):
        stored = json.loads((BACKEND.parent / "docs/openapi.json").read_text(encoding="utf-8"))
        runtime = self.app.openapi()["paths"]
        admin_paths = {
            path: value for path, value in runtime.items() if path.startswith(API + "/admin/")
        }
        self.assertEqual(
            {p: v for p, v in stored["paths"].items() if p.startswith(API + "/admin/")}, admin_paths
        )
        self.assertEqual(set(admin_paths[API + "/admin/cleanup/run"]), {"post"})

    def test_downtime_expired_and_locked_catchup(self):
        from app.models import utc
        from datetime import UTC
        import sqlite3
        self.login("restart-demo", register=True)
        expired, locked, fresh = self.upload(), self.upload(), self.upload()
        _, wid = self.finish(expired)
        root = self.root
        with self.engine.connect() as conn:
            path = root / conn.exec_driver_sql(
                "SELECT f.path FROM files f JOIN photos p ON p.file_id=f.id WHERE p.id=?", (locked,)
            ).scalar_one()
        original = Path.unlink

        def deny_locked(item, *args, **kwargs):
            if item == path:
                raise PermissionError(13, "test lock")
            return original(item, *args, **kwargs)

        with patch.object(Path, "unlink", deny_locked):
            self.request("DELETE", f"/photos/{locked}", 204)
            self.request("GET", f"/photos/{locked}/file", 404)
            self.assertTrue(path.exists())
        self.service.close()
        due = utc(datetime.now(UTC) - timedelta(hours=27))
        with closing(sqlite3.connect(root/"jingjian.sqlite3")) as conn, conn:
            conn.execute("UPDATE jj_deadlines SET expires_at=? WHERE item_id IN (?,?)",(due,expired,wid))
            conn.execute("UPDATE jj_reclaim SET queued_at=? WHERE cleaned_at IS NULL",(due,))
        for _ in range(2):
            restored = create_app(self.config, transport=httpx.MockTransport(reject_external))
            with TestClient(restored) as client:
                self.client = client
                # Startup processing must be complete before any request.
                self.assertFalse(path.exists())
                with restored.state.engine.connect() as conn:
                    rows = conn.exec_driver_sql("SELECT queued_at,cleaned_at FROM jj_reclaim").all()
                    self.assertEqual(len(rows),3)
                    self.assertTrue(all(q == due and t is not None for q,t in rows))
                self.login("restart-demo")
                self.request("GET", f"/photos/{expired}/file",404)
                self.request("GET", f"/works/{wid}/file",404)
                self.request("GET", f"/photos/{fresh}/file")
                self.login("admin")
                stats=self.request("GET","/admin/cleanup").json()
                self.assertEqual((stats["pending"],stats["overdue_24h"],stats["late_cleaned_24h"]),(0,0,3))

    def test_standalone_cleanup_without_service(self):
        import importlib.util
        import sqlite3
        spec = importlib.util.spec_from_file_location("maintenance_cli", BACKEND.parent/"scripts/retention_once.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.login("offline-demo",register=True)
        stale, fresh = self.upload(), self.upload()
        self.service.close()
        with closing(sqlite3.connect(self.root/"jingjian.sqlite3")) as conn, conn:
            conn.execute("UPDATE jj_deadlines SET expires_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-2 hours') WHERE item_id=?",(stale,))
        self.assertEqual(module.run(self.root)["counts"]["expired_waiting"],1)
        done=module.run(self.root,execute=True)
        self.assertEqual(done["sweep"]["removed"],1)
        self.assertEqual(done["counts"]["late_cleaned_24h"],0)
        self.assertEqual(module.run(self.root,execute=True)["sweep"]["removed"],0)
        with closing(sqlite3.connect(self.root/"jingjian.sqlite3")) as conn, conn:
            self.assertEqual(conn.execute("SELECT id FROM photos").fetchall(),[(fresh,)])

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
            self.assertEqual(
                [p["id"] for p in self.request("GET", "/photos").json()["items"]], [fresh]
            )
            self.request("GET", f"/photos/{expired}/file", 404)
            self.request("GET", f"/photos/{fresh}/file")
