"""Admin access, data minimisation and transaction boundaries, using local ASGI calls."""

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app import audit, retention
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

ADMIN = "1f417a81-a695-4db5-8204-e9767d825b20"
OTHER = "8674384e-ea3a-4098-8d9e-a2dc3979a6e7"
TEMPLATE = "4ca523c2-1c89-45c0-bbd3-7bcc1a331004"
DATE = datetime(2026, 12, 8, 1, 2, 3, tzinfo=UTC)
URL = "/api/v1/admin/"


class DiskSwitch:
    def __init__(self, root):
        self.path = Path(root) / "switch"
        self.set_portrait_enabled(True)

    def set_portrait_enabled(self, value):
        self.path.write_text(json.dumps(value))

    def portrait_enabled(self):
        return json.loads(self.path.read_text())


def gate(request: Request):
    if request.headers.get("test-user") != ADMIN:
        raise HTTPException(403)
    return ADMIN


class AuditTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.switch = DiskSwitch(directory.name)
        self.engine = create_engine("sqlite:///" + str(Path(directory.name) / "demo.sqlite"))
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            for table in ("photos", "works"):
                conn.exec_driver_sql(f"CREATE TABLE {table}(id TEXT, created_at TEXT)")
            conn.exec_driver_sql("CREATE TABLE templates(id TEXT PRIMARY KEY, available INTEGER)")
            conn.exec_driver_sql("INSERT INTO templates VALUES (?,1)", (TEMPLATE,))
            retention.install(conn)
            audit.install(conn)
        app = FastAPI()
        app.state.engine = self.engine
        router = APIRouter(prefix="/api/v1/admin")
        audit.bind(router, gate)
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def get(self, query=None, url="audit"):
        return self.client.get(URL + url, params=query or {}, headers={"test-user": ADMIN})

    def test_existing_admin_history_is_preserved_when_adding_console_actions(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE jj_audit")
            conn.exec_driver_sql("""CREATE TABLE jj_audit(
                id INTEGER PRIMARY KEY AUTOINCREMENT,actor_id TEXT NOT NULL,target_id TEXT,
                action TEXT CHECK(action IN ('admin.login','template.availability','portrait.switch')),
                outcome TEXT,created_at TEXT,before_value INTEGER,after_value INTEGER)""")
            conn.exec_driver_sql("CREATE INDEX jj_audit_latest ON jj_audit(created_at DESC,id DESC)")
            audit.admin_login(conn, ADMIN, now=DATE)
            audit.install(conn)
            audit.switch_tryon(conn, ADMIN, False)
            audit.install(conn)
            self.assertFalse(audit.tryon_enabled(conn))
        rows = self.get().json()["items"]
        self.assertEqual([(r["id"], r["action"]) for r in rows], [(2, "tryon.switch"), (1, "admin.login")])

    def test_anonymous_and_regular_accounts_cannot_read_reports(self):
        for page in ["audit", "cleanup"]:
            self.assertEqual(self.client.get(URL + page).status_code, 403)
            self.assertEqual(self.client.get(URL + page, headers={"test-user": OTHER}).status_code, 403)
            self.assertEqual(self.get(url=page).status_code, 200)
            self.assertIn("no-store", self.get(url=page).headers["cache-control"])

    def test_real_state_changes_filtered_by_actor_action_target_and_utc_time(self):
        with self.engine.begin() as conn:
            audit.admin_login(conn, ADMIN, now=DATE)
            audit.admin_login(conn, OTHER, now=DATE + timedelta(seconds=1))
            self.assertTrue(
                audit.availability(conn, ADMIN, TEMPLATE, False, now=DATE + timedelta(seconds=2))
            )
            self.assertFalse(audit.availability(conn, ADMIN, "absent", False))
        self.assertEqual(self.get({"actor_id": ADMIN}).json()["total"], 2)
        logs = self.get({"target_id": TEMPLATE, "action": "template.availability"}).json()
        self.assertEqual(logs["total"], 1)
        event = logs["items"][0]
        self.assertIs(event["before_value"], True)
        self.assertIs(event["after_value"], False)
        self.assertEqual(event["outcome"], "succeeded")
        q = self.get({"start": "2026-12-08T09:02:04+08:00", "end": "2026-12-08T09:02:05+08:00"}).json()
        self.assertEqual([e["actor_id"] for e in q["items"]], [OTHER])
        with self.engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT available FROM templates").scalar(), 0)

    def test_pagination_is_stable_with_equal_timestamps_and_invalid_parameters_are_rejected(self):
        with self.engine.begin() as conn:
            for _ in range(3):
                audit.admin_login(conn, ADMIN, now=DATE)
        a = self.get({"page_size": 2}).json()
        b = self.get({"page_size": 2, "page": 2}).json()
        self.assertEqual([e["id"] for e in a["items"] + b["items"]], [3, 2, 1])
        for params in (
            {"page_size": 101},
            {"page": 0},
            {"start": "2026-12-10T00:00:00"},
            {"actor_id": "not-an-id"},
            {"action": "invented"},
            {"start": "2026-12-09T00:00:00Z", "end": "2026-12-08T00:00:00Z"},
        ):
            self.assertEqual(self.get(params).status_code, 422, params)

    def test_a_rolled_back_template_change_does_not_appear_as_a_success(self):
        with self.assertRaises(RuntimeError), self.engine.begin() as conn:
            audit.availability(conn, ADMIN, TEMPLATE, False)
            raise RuntimeError()
        self.assertEqual(self.get().json()["total"], 0)
        with self.engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT available FROM templates").scalar(), 1)

    def test_switch_changes_are_logged_without_secrets(self):
        audit.switch(self.engine, self.switch, ADMIN, False)
        self.assertFalse(self.switch.portrait_enabled())
        (item,) = self.get().json()["items"]
        self.assertEqual(
            (item["action"], item["before_value"], item["after_value"]), ("portrait.switch", True, False)
        )
        self.assertEqual(
            set(item),
            {
                "id",
                "actor_id",
                "target_id",
                "action",
                "outcome",
                "created_at",
                "before_value",
                "after_value",
            },
        )
        with self.engine.begin() as conn, self.assertRaises(ValueError):
            audit.admin_login(conn, "password or an API token")

    def test_failed_or_interrupted_switch_never_reports_success(self):
        def refuse(_):
            raise OSError("PRIVATE filesystem error path")

        self.switch.set_portrait_enabled = refuse
        with self.assertRaises(OSError):
            audit.switch(self.engine, self.switch, ADMIN, False)
        resp = self.get()
        self.assertNotIn("PRIVATE", resp.text)
        self.assertEqual(resp.json()["items"][0]["outcome"], "failed")
        with self.engine.begin() as conn:
            conn.exec_driver_sql("UPDATE jj_audit SET outcome='pending'")
            audit.install(conn)
        self.assertEqual(self.get({"outcome": "unknown"}).json()["total"], 1)

    def test_cleanup_counts_do_not_disclose_file_ids_or_paths(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO jj_reclaim(file_id,queued_at,error_code) VALUES ('PRIVATE','2000-01-01T00:00:00.000Z','IO_13')"
            )
        response = self.get(url="cleanup")
        self.assertNotIn("PRIVATE", response.text)
        result = response.json()
        self.assertEqual((result["pending"], result["failed"], result["overdue_24h"]), (1, 1, 1))


if __name__ == "__main__":
    unittest.main()
