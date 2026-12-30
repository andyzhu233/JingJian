"""Preview legacy grants by default. Applying can expire old photos immediately."""
import argparse
import sqlite3
import sys
from pathlib import Path

from sqlalchemy import create_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.retention import legacy_deadlines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--apply-expiration", action="store_true",
                        help="Apply 7 days from original creation. Expired files may be deleted.")
    args = parser.parse_args()
    uri = args.database.resolve(strict=True).as_uri()
    mode = "rw" if args.apply_expiration else "ro"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri+"?mode="+mode, uri=True))
    with engine.begin() as conn:
        if args.apply_expiration:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        print("Applied" if args.apply_expiration else "Preview",
              legacy_deadlines(conn, apply=args.apply_expiration))


if __name__ == "__main__":
    main()
