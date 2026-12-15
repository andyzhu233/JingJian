"""Exercise A04 using a fresh SQLite database and fixed-size, anonymous marker files."""

import argparse
import json
import sqlite3
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, event

sys.path.append(str(Path(__file__).resolve().parents[1] / "backend"))
from app import retention

SCHEMA = (
    "CREATE TABLE files(id TEXT PRIMARY KEY, user_id TEXT, path TEXT UNIQUE NOT NULL)",
    "CREATE TABLE photos(id TEXT PRIMARY KEY, user_id TEXT, file_id TEXT REFERENCES files, created_at TEXT)",
    "CREATE TABLE works(id TEXT PRIMARY KEY, user_id TEXT, file_id TEXT REFERENCES files, created_at TEXT)",
    "CREATE TABLE jobs(id TEXT PRIMARY KEY, user_id TEXT, status TEXT)",
    "CREATE TABLE job_inputs(job_id TEXT REFERENCES jobs, file_id TEXT REFERENCES files)",
    "CREATE TABLE templates(id TEXT PRIMARY KEY, asset_file_id TEXT REFERENCES files)",
    "CREATE INDEX ix_photo_file ON photos(file_id)",
    "CREATE INDEX ix_work_file ON works(file_id)",
    "CREATE INDEX ix_input_file ON job_inputs(file_id)",
    "CREATE INDEX ix_template_asset ON templates(asset_file_id)",
)
MARKER = b"\x00" * 1024


def prepare(conn, root, n, now):
    for ddl in SCHEMA:
        conn.exec_driver_sql(ddl)
    retention.install(conn)
    uid = str(uuid4())
    folder = root / "uploads" / uid
    folder.mkdir(parents=True)
    fresh = retention.utc_string(now)
    old = retention.utc_string(now - timedelta(days=7))
    blocked = []
    keep = set()
    for i in range(n):
        fid = str(uuid4())
        path = folder / (fid + ".jpg")
        if i % 100 == 3:
            path.mkdir()
            blocked.append(path)
        elif i % 100 != 4:
            path.write_bytes(MARKER)
        conn.exec_driver_sql(
            "INSERT INTO files VALUES (?,?,?)", (fid, uid, path.relative_to(root).as_posix())
        )
        conn.exec_driver_sql(
            "INSERT INTO photos VALUES (?,?,?,?)", (str(uuid4()), uid, fid, fresh if i % 10 == 0 else old)
        )
        if i % 10 in (0, 1):
            keep.add(path)
        if i % 10 == 1:
            conn.exec_driver_sql("INSERT INTO works VALUES (?,?,?,?)", (str(uuid4()), uid, fid, fresh))
        if i % 10 == 2:
            jid = str(uuid4())
            conn.exec_driver_sql("INSERT INTO jobs VALUES (?,?,'running')", (jid, uid))
            conn.exec_driver_sql("INSERT INTO job_inputs VALUES (?,?)", (jid, fid))
    return blocked, keep


def measure(n, batch, *, temp_parent=None):
    if n not in range(100, 5001, 100) or not 1 <= batch <= 500:
        raise ValueError("Size must be a multiple of 100 from 100 to 5000, batch from 1 to 500")
    now = datetime.now(UTC)
    output = {
        "scenario": "synthetic_storage_only",
        "created_utc": retention.utc_string(now),
        "sqlite": sqlite3.sqlite_version,
        "files": n,
        "batch": batch,
        "marker_bytes": len(MARKER),
        "initially_missing": n // 100,
        "passes": [],
    }
    # No CLI options accept a service database or storage path.
    with tempfile.TemporaryDirectory(prefix="jj-probe-", dir=temp_parent) as folder:
        root = Path(folder)
        engine = create_engine("sqlite:///" + str(root / "temporary.db"))

        @event.listens_for(engine, "connect")
        def configure(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")

        try:
            with engine.begin() as conn:
                blocked, keep = prepare(conn, root, n, now)
            for index, name in enumerate(("initial", "retry", "repeat")):
                if index == 1:
                    # Release only our own empty test directories, simulating permission recovery.
                    for path in blocked:
                        path.rmdir()
                        path.write_bytes(MARKER)
                    with engine.begin() as conn:
                        conn.exec_driver_sql("UPDATE jobs SET status='succeeded'")
                    engine.dispose()
                begin = time.perf_counter()
                result = retention.sweep(engine, root, batch=batch, now=now + timedelta(minutes=15 * index))
                elapsed = (time.perf_counter() - begin) * 1000
                output["passes"].append({"phase": name, **result, "elapsed_ms": round(elapsed, 3)})
                if any(not path.is_file() or path.read_bytes() != MARKER for path in keep):
                    raise RuntimeError("A protected marker was removed or modified")
            with engine.connect() as conn:
                output["foreign_key_violations"] = len(
                    conn.exec_driver_sql("PRAGMA foreign_key_check").all()
                )
                output["pending"] = conn.exec_driver_sql(
                    "SELECT count(*) FROM jj_reclaim WHERE cleaned_at IS NULL"
                ).scalar_one()
                output["metadata_remaining"] = conn.exec_driver_sql(
                    "SELECT count(*) FROM files"
                ).scalar_one()
            remaining = set((root / "uploads").glob("*/*.jpg"))
            if (
                remaining != keep
                or output["metadata_remaining"] != len(keep)
                or output["pending"]
                or output["foreign_key_violations"]
            ):
                raise RuntimeError("Invalid cleanup result")
            output["protected_remaining"] = len(remaining)
            expected = ((90, 69, 10, 1), (0, 11, 0, 0), (0, 0, 0, 0))
            for row, check in zip(output["passes"], expected, strict=True):
                if tuple(row[k] for k in ("expired", "removed", "held", "failed")) != tuple(
                    v * n // 100 for v in check
                ):
                    raise RuntimeError("Unexpected count in " + row["phase"])
        finally:
            engine.dispose()
    return output


def main():
    p = argparse.ArgumentParser(description="隔离临时库清理测试，无需模型或网络。")
    p.add_argument("--size", type=int, default=1000)
    p.add_argument("--batch", type=int, default=64)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    report = measure(args.size, args.batch)
    result = json.dumps(report, indent=2)
    print(result)
    if args.out:
        with args.out.open("x", encoding="utf-8") as dest:
            dest.write(result + "\n")


if __name__ == "__main__":
    main()
