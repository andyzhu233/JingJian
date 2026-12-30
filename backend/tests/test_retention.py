"""Contract tests run on a disposable copy of just the tables A04 uses."""

import asyncio
import tempfile
import threading
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app import retention as policy
from sqlalchemy import MetaData, Table, create_engine, event, select
from sqlalchemy.exc import IntegrityError

OWNER = "40000000-0000-4000-8000-000000000001"
OTHER = "40000000-0000-4000-8000-000000000002"
START = datetime(2026, 12, 1, 15, 59, 59, 123000, tzinfo=UTC)
DUE = START + timedelta(days=7)
BASE = (
    "CREATE TABLE files(id TEXT PRIMARY KEY, user_id TEXT, path TEXT UNIQUE NOT NULL)",
    "CREATE TABLE photos(id TEXT PRIMARY KEY, user_id TEXT, file_id TEXT REFERENCES files, created_at TEXT NOT NULL)",
    "CREATE TABLE works(id TEXT PRIMARY KEY, user_id TEXT, file_id TEXT REFERENCES files, created_at TEXT NOT NULL)",
    "CREATE TABLE jobs(id TEXT PRIMARY KEY, user_id TEXT, status TEXT NOT NULL)",
    "CREATE TABLE job_inputs(job_id TEXT REFERENCES jobs, file_id TEXT REFERENCES files)",
    "CREATE TABLE templates(id TEXT PRIMARY KEY, asset_file_id TEXT REFERENCES files)",
)


def stamp(t):
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = create_engine("sqlite:///" + str(self.root / "tmp.db"))
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, "connect")
        def configure(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")

        with self.engine.begin() as conn:
            for ddl in BASE:
                conn.exec_driver_sql(ddl)
        self.legacy = self.add_file()
        with self.engine.begin() as conn:
            policy.install(conn)
            policy.install(conn)
        self.tables = {t: Table(t, MetaData(), autoload_with=self.engine) for t in ("photos", "works")}

    def sql(self, query, *args):
        with self.engine.begin() as conn:
            r = conn.exec_driver_sql(query, args)
            return r.fetchall() if r.returns_rows else []

    def add_file(self, kind="photos", when=START, owner=OWNER, *, fid=None, key=None):
        key = key or str(uuid4())
        if fid is None:
            fid = str(uuid4())
            folder = "uploads" if kind == "photos" else "works"
            path = self.root / folder / owner / (fid + ".jpg")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"temporary test bytes")
            self.sql("INSERT INTO files VALUES (?,?,?)", fid, owner, path.relative_to(self.root).as_posix())
        else:
            path = self.root / self.sql("SELECT path FROM files WHERE id=?", fid)[0][0]
        self.sql(f"INSERT INTO {kind} VALUES (?,?,?,?)", key, owner, fid, stamp(when))
        return key, fid, path

    def visible(self, kind, when):
        table = self.tables[kind]
        with self.engine.connect() as conn:
            query = select(table.c.id).where(policy.visible(table, now=when))
            return set(conn.scalars(query))

    def run_once(self, when=DUE, batch=2):
        return policy.sweep(self.engine, self.root, now=when, batch=batch)

    def revoke(self, kind, key):
        with self.engine.begin() as conn:
            fid = conn.exec_driver_sql(
                f"DELETE FROM {kind} WHERE id=? RETURNING file_id", (key,)
            ).scalar_one()
            return policy.queue_files(conn, [fid, fid])


class LifecycleTests(Sandbox):
    def test_history_45_due_2_future_2_existing_with_rollback(self):
        # Fictional ids and test bytes only. Simulate a pre-policy database.
        import sqlite3
        import shutil
        self.sql("DELETE FROM photos WHERE id=?",self.legacy[0])
        self.sql("DELETE FROM files WHERE id=?",self.legacy[1])
        self.legacy[2].unlink()
        expired = [self.add_file("photos") for _ in range(15)]
        expired += [self.add_file("works") for _ in range(30)]
        future = [self.add_file("works",START+timedelta(days=3)) for _ in range(2)]
        self.sql("DELETE FROM jj_deadlines")
        existing = [self.add_file("works",START+timedelta(days=4)) for _ in range(2)]
        backup = self.root/"synthetic-backup"
        backup.mkdir()
        with closing(sqlite3.connect(self.root/"tmp.db")) as src, closing(sqlite3.connect(backup/"snapshot.db")) as dst:
            src.backup(dst)
        for kind in ("uploads","works"):
            shutil.copytree(self.root/kind,backup/kind)
        with self.engine.begin() as conn:
            self.assertEqual(policy.legacy_deadlines(conn),{"photos":15,"works":32})
            self.assertEqual(policy.legacy_deadlines(conn,apply=True),{"photos":15,"works":32})
            self.assertEqual(policy.legacy_deadlines(conn,apply=True),{"photos":0,"works":0})
        self.assertEqual(self.run_once(DUE,batch=3)["removed"],45)
        self.assertFalse(any(p.exists() for _,_,p in expired))
        self.assertTrue(all(p.exists() for _,_,p in future+existing))
        restore=self.root/"synthetic-restore"
        shutil.copytree(backup,restore)
        with closing(sqlite3.connect(restore/"snapshot.db")) as conn, conn:
            self.assertEqual(conn.execute("PRAGMA quick_check").fetchone(),("ok",))
            self.assertEqual(conn.execute("SELECT count(*) FROM jj_deadlines").fetchone(),(2,))
            rows=conn.execute("SELECT path FROM files").fetchall()
            self.assertEqual(len(rows),49)
            self.assertTrue(all((restore/row[0]).read_bytes()==b"temporary test bytes" for row in rows))

    def test_out_of_order_grants_across_batches_use_last_expiration(self):
        last, fid, path = self.add_file("works",START+timedelta(days=1))
        self.add_file("photos",START,fid=fid)
        self.assertEqual(self.run_once(DUE+timedelta(days=2),batch=1)["removed"],1)
        self.assertEqual(self.sql("SELECT queued_at FROM jj_reclaim WHERE file_id=?",fid),
                         [(stamp(DUE+timedelta(days=1)),)])
        self.assertFalse(path.exists())

    def test_legacy_preview_and_explicit_migration(self):
        existing = self.add_file("works", START + timedelta(days=1))
        old = self.add_file("works", START)
        self.sql("DELETE FROM jj_deadlines WHERE item_id=?", old[0])
        with self.engine.begin() as conn:
            assert policy.legacy_deadlines(conn) == {"photos": 1, "works": 1}
            assert policy.legacy_deadlines(conn, apply=True) == {"photos": 1, "works": 1}
            assert policy.legacy_deadlines(conn, apply=True) == {"photos": 0, "works": 0}
        self.assertEqual(self.visible("photos", DUE-timedelta(milliseconds=1)), {self.legacy[0]})
        self.assertFalse(self.visible("photos", DUE))
        self.assertEqual(self.visible("works", DUE), {existing[0]})
        self.assertEqual(self.run_once(DUE)["removed"], 2)
        self.assertTrue(existing[2].is_file())

    def test_locked_file_retry_before_24h(self):
        from app.audit import cleanup_counts
        from unittest.mock import patch
        _, _, path = self.add_file()
        with patch.object(Path, "unlink", side_effect=PermissionError(13, "locked")):
            self.assertEqual(self.run_once(DUE)["failed"], 1)
            self.assertTrue(path.exists())
            with self.engine.connect() as conn:
                assert cleanup_counts(conn, DUE+timedelta(hours=23, minutes=59))["overdue_24h"] == 0
        self.assertEqual(self.run_once(DUE+timedelta(hours=23, minutes=59))["removed"], 1)
        self.assertFalse(path.exists())
        self.assertEqual(self.sql("SELECT queued_at,cleaned_at FROM jj_reclaim"),
                         [(stamp(DUE),stamp(DUE+timedelta(hours=23, minutes=59)))])

    def test_continuous_lock_triggers_overdue_and_preserves_actual_cleanup_time(self):
        from app.audit import cleanup_counts
        from unittest.mock import patch
        _, _, path = self.add_file("works")
        limit = DUE + timedelta(hours=24)
        with patch.object(Path, "unlink", side_effect=PermissionError(13, "locked")):
            self.assertEqual(self.run_once(DUE)["failed"], 1)
            self.assertEqual(self.run_once(limit)["failed"], 1)
            self.assertTrue(path.exists())
            self.assertFalse(self.visible("works", limit))
            with self.engine.connect() as conn:
                self.assertEqual(cleanup_counts(conn, limit)["overdue_24h"], 1)
        recovered = limit + timedelta(minutes=15)
        self.assertEqual(self.run_once(recovered)["removed"], 1)
        self.assertFalse(path.exists())
        self.assertEqual(self.sql("SELECT queued_at,cleaned_at FROM jj_reclaim"),
                         [(stamp(DUE), stamp(recovered))])

    def test_suspended_computer_does_not_reset_the_24_hour_deadline(self):
        _, fid, path = self.add_file()
        self.sql("INSERT INTO jobs VALUES ('j', ?, 'running')", OWNER)
        self.sql("INSERT INTO job_inputs VALUES ('j', ?)", fid)
        report = self.run_once(DUE + timedelta(hours=30))
        self.assertTrue(path.is_file())
        self.assertEqual(report["held"], 1)
        self.assertEqual(self.sql("SELECT queued_at FROM jj_reclaim WHERE file_id=?", fid), [(stamp(DUE),)])

    def test_reissued_file_starts_a_new_wait_period_after_final_revocation(self):
        key, fid, path = self.add_file()
        first = self.revoke("photos", key)
        self.add_file(when=START + timedelta(days=3), fid=fid)
        policy.drain(self.engine, self.root, first)
        self.assertTrue(path.is_file())
        self.assertEqual(self.sql("SELECT count(*) FROM jj_reclaim WHERE cleaned_at IS NULL"), [(0,)])
        self.assertEqual(self.run_once(DUE + timedelta(days=3))["removed"], 1)

    def test_delayed_cleanup_does_not_remove_a_file_kept_by_another_owner(self):
        _, fid, path = self.add_file()
        self.sql("INSERT INTO jobs VALUES ('other', ?, 'succeeded')", OTHER)
        self.sql("INSERT INTO job_inputs VALUES ('other', ?)", fid)
        self.assertEqual(self.run_once()["held"], 1)
        self.assertTrue(path.is_file())
        self.assertEqual(self.sql("SELECT * FROM job_inputs"), [("other", fid)])

    def test_existing_owner_check_filters_only_expirable_objects(self):
        key, _, _ = self.add_file()
        self.sql("INSERT INTO jobs VALUES ('job-1', ?, 'succeeded')", OWNER)
        jobs = Table("jobs", MetaData(), autoload_with=self.engine)
        photos = self.tables["photos"]
        with self.engine.connect() as conn:
            fetch = select(photos.c.id, policy.expires_at(photos)).where(photos.c.user_id == OWNER)
            self.assertEqual(
                dict(conn.execute(policy.restrict(fetch, photos, now=START)).all()),
                {self.legacy[0]: None, key: stamp(DUE)},
            )
            self.assertEqual(
                conn.execute(policy.restrict(fetch, photos, now=DUE)).all(), [(self.legacy[0], None)]
            )
            self.assertEqual(conn.scalar(policy.restrict(select(jobs.c.id), jobs, now=DUE)), "job-1")

    def test_two_workers_can_drain_the_same_ticket_at_most_once(self):
        key, _, path = self.add_file()
        tickets = self.revoke("photos", key)
        start = threading.Barrier(2)

        def process():
            start.wait(timeout=5)
            return policy.drain(self.engine, self.root, tickets)

        with ThreadPoolExecutor(2) as pool:
            tasks = [pool.submit(process) for _ in range(2)]
            reports = [t.result(timeout=12) for t in tasks]
        self.assertFalse(path.exists())
        self.assertEqual(sum(r["removed"] for r in reports), 1)
        self.assertEqual(sum(r["skipped"] for r in reports), 1)
        self.assertEqual(self.sql("SELECT attempts FROM jj_reclaim"), [(1,)])

    def test_unlink_followed_by_rollback_is_recoverable(self):
        key, fid, path = self.add_file()
        tickets = self.revoke("photos", key)
        self.sql("""CREATE TRIGGER simulate_abort BEFORE UPDATE ON jj_reclaim BEGIN
                 SELECT raise(ABORT, 'power loss'); END""")
        with self.assertRaises(IntegrityError):
            policy.drain(self.engine, self.root, tickets)
        self.assertFalse(path.exists())
        self.assertEqual(self.sql("SELECT id FROM files WHERE id=?", fid), [(fid,)])
        self.sql("DROP TRIGGER simulate_abort")
        self.engine.dispose()
        self.assertEqual(self.run_once()["removed"], 1)
        self.assertEqual(self.sql("SELECT id FROM files WHERE id=?", fid), [])

    def test_maintenance_processes_existing_tickets_and_stops_promptly(self):
        key, _, path = self.add_file(when=datetime.now(UTC))
        self.revoke("photos", key)

        async def cycle():
            stop = asyncio.Event()
            runner = asyncio.create_task(policy.maintenance(self.engine, self.root, stop))
            try:
                for _ in range(200):
                    if not path.exists():
                        break
                    await asyncio.sleep(0.01)
            finally:
                stop.set()
                await asyncio.wait_for(runner, timeout=5)

        asyncio.run(cycle())
        self.assertFalse(path.exists())

    def test_boundary_hides_before_first_cleanup_and_leaves_existing_library_alone(self):
        p, _, path = self.add_file()
        w, _, result = self.add_file("works")
        later, _, fresh = self.add_file(when=START + timedelta(milliseconds=1))
        self.assertIn(p, self.visible("photos", DUE - timedelta(milliseconds=1)))
        self.assertEqual(self.visible("photos", DUE), {self.legacy[0], later})
        self.assertNotIn(w, self.visible("works", DUE))
        self.assertTrue(path.exists() and result.exists())
        self.run_once()
        self.assertTrue(self.legacy[2].is_file() and fresh.is_file())
        self.assertFalse(path.exists() or result.exists())

    def test_positive_batches_process_all_same_time_random_uuids(self):
        for n in [0, -1, True, 1.5]:
            with self.assertRaises(ValueError):
                self.run_once(batch=n)
        rows = [self.add_file(key="item-" + str(i)) for i in (99, 5, 60, 1, 4, 9, 2)]
        self.assertEqual(self.run_once()["expired"], 7)
        self.assertFalse(any(p.exists() for _, _, p in rows))
        self.assertEqual(self.run_once()["expired"], 0)

    def test_saved_photo_outlives_work_but_is_not_a_permanent_pin(self):
        _, fid, path = self.add_file("works")
        key, _, _ = self.add_file(when=START + timedelta(days=1), fid=fid)
        self.run_once()
        self.assertTrue(path.is_file())
        self.assertIn(key, self.visible("photos", DUE))
        self.run_once(DUE + timedelta(days=1))
        self.assertFalse(path.exists())

    def test_file_stays_for_live_job_then_is_released_without_erasing_job_history(self):
        _, fid, path = self.add_file()
        self.sql("INSERT INTO jobs VALUES ('j', ?, 'running')", OWNER)
        self.sql("INSERT INTO job_inputs VALUES ('j', ?)", fid)
        self.run_once()
        self.assertTrue(path.is_file())
        self.assertEqual(self.sql("SELECT count(*) FROM job_inputs")[0][0], 1)
        self.sql("UPDATE jobs SET status='succeeded' WHERE id='j'")
        self.run_once()
        self.assertFalse(path.exists())
        self.assertEqual(self.sql("SELECT status FROM jobs"), [("succeeded",)])
        self.assertEqual(self.sql("SELECT * FROM job_inputs"), [])

    def test_template_and_queued_job_prevent_cleanup(self):
        _, a, p = self.add_file()
        _, b, q = self.add_file("works")
        self.sql("INSERT INTO templates VALUES ('t',?)", a)
        self.sql("INSERT INTO jobs VALUES ('k',?,'queued')", OWNER)
        self.sql("INSERT INTO job_inputs VALUES ('k',?)", b)
        self.run_once()
        self.assertTrue(p.exists() and q.exists())

    def test_a_manual_delete_is_revoked_before_disk_cleanup_and_survives_restart(self):
        key, fid, path = self.add_file()
        tickets = self.revoke("photos", key)
        self.assertEqual(len(tickets), 1)
        self.assertNotIn(key, self.visible("photos", START))
        self.assertTrue(path.exists())
        self.engine.dispose()
        self.run_once(START)
        self.assertFalse(path.exists())
        self.assertFalse(self.sql("SELECT id FROM files WHERE id=?", fid))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM jj_reclaim WHERE cleaned_at IS NOT NULL")[0][0], 1)

    def test_failed_ticket_does_not_block_next_batch_and_retries_after_restart(self):
        a, b, c = (self.add_file() for _ in range(3))
        # A directory in place of a file must never be recursively removed.
        b[2].unlink()
        b[2].mkdir()
        secret = b[2] / "unrelated"
        secret.write_bytes(b"untouched")
        counts = self.run_once(batch=1)
        self.assertEqual((counts["removed"], counts["failed"]), (2, 1))
        self.assertFalse(a[2].exists() or c[2].exists())
        self.assertEqual(secret.read_bytes(), b"untouched")
        self.assertEqual(
            self.sql("SELECT attempts, cleaned_at FROM jj_reclaim WHERE file_id=?", b[1]), [(1, None)]
        )
        self.engine.dispose()
        secret.unlink()
        b[2].rmdir()
        b[2].write_bytes(b"ok now")
        self.run_once(DUE + timedelta(minutes=15))
        self.assertFalse(b[2].exists())
        self.assertEqual(self.sql("SELECT attempts FROM jj_reclaim WHERE file_id=?", b[1]), [(2,)])

    def test_already_missing_file_can_be_acknowledged(self):
        key, fid, path = self.add_file()
        tickets = self.revoke("photos", key)
        path.unlink()
        policy.drain(self.engine, self.root, tickets)
        self.assertFalse(self.sql("SELECT * FROM files WHERE id=?", fid))
        self.assertIsNotNone(self.sql("SELECT cleaned_at FROM jj_reclaim WHERE file_id=?", fid)[0][0])

    def test_new_reference_after_queuing_is_respected(self):
        key, fid, path = self.add_file()
        tickets = self.revoke("photos", key)
        self.add_file(when=DUE, fid=fid)
        policy.drain(self.engine, self.root, tickets)
        self.assertTrue(path.exists())
        self.run_once(DUE + timedelta(days=7))
        self.assertFalse(path.exists())

    def test_invalid_paths_fail_closed_even_with_malformed_database_entries(self):
        another = self.add_file(when=DUE, owner=OTHER)
        victim = self.root / "admin-secret.txt"
        victim.write_bytes(b"private")
        for rel in (
            "admin-secret.txt",
            "../escape.jpg",
            "uploads/../admin-secret.txt",
            str(victim),
            "uploads/" + OTHER + "/" + str(uuid4()) + ".jpg",
            "templates/t.jpg",
            "works/" + OWNER + "/not-the-file-id.png",
            "C:\\Windows\\temp\\x",
        ):
            _, fid, _ = self.add_file()
            self.sql("UPDATE files SET path=? WHERE id=?", rel, fid)
        self.assertEqual(self.run_once()["failed"], 8)
        self.assertTrue(another[2].is_file())
        self.assertEqual(victim.read_bytes(), b"private")

    def test_roll_back_does_not_schedule_or_remove_any_file(self):
        key, fid, path = self.add_file()
        with self.assertRaises(RuntimeError), self.engine.begin() as conn:
            conn.exec_driver_sql("DELETE FROM photos WHERE id=?", (key,))
            policy.queue_files(conn, [fid])
            raise RuntimeError("simulated abort")
        self.run_once(START)
        self.assertIn(key, self.visible("photos", START))
        self.assertTrue(path.is_file())
        self.assertEqual(self.sql("SELECT count(*) FROM jj_reclaim"), [(0,)])


if __name__ == "__main__":
    unittest.main()
