"""Standalone expiry maintenance for an existing V2 data directory. Dry run by default."""
import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3
import sys

from sqlalchemy import create_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.audit import cleanup_counts
from app.main import single_instance
from app.management import CleanupRunner


def run(root, *, execute=False):
    root = Path(root).resolve(strict=True)
    db = root / "jingjian.sqlite3"
    if not db.is_file() or db.resolve() != db:
        raise ValueError("Expected an existing V2 database in the given data directory")

    def connect():
        mode = "rw" if execute else "ro"
        conn = sqlite3.connect(db.as_uri()+"?mode="+mode, uri=True)
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    engine = create_engine("sqlite://", creator=connect)
    try:
        report = None
        if execute:
            # The live server owns this lock and performs its own scheduled sweeps.
            with single_instance(root):
                report = CleanupRunner(engine, root).run("scheduled")
        with engine.connect() as conn:
            return {"sweep": report, "counts": cleanup_counts(conn, datetime.now(UTC))}
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--execute", action="store_true", help="Reclaim due files only, while web service is stopped")
    args = parser.parse_args()
    result = run(args.data_dir, execute=args.execute)
    print(json.dumps(result))
    if args.execute and (result["sweep"]["outcome"] != "succeeded" or result["counts"]["overdue_24h"]):
        sys.exit(2)
