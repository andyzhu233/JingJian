"""Unit checks for the published N01 calculations. Does not start a server."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.bench_concurrency import evaluate, metrics


def test_rank_includes_slowest_of_ten():
    assert metrics([30, 20, 1, 2, 3, 4, 5, 6, 7, 8])["p95_ms"] == 30
    assert metrics(list(range(1, 21)))["p95_ms"] == 19


def test_one_late_id_or_http_error_fails_the_verdict():
    rows = [{"route": "templates", "ms": 30, "status": 200} for _ in range(50)]
    jobs = [
        {"submit_ms": 300, "run_ms": 800, "queue_ms": 1500, "finish_ms": 2450, "valid": True}
        for _ in range(10)
    ]
    assert all(evaluate(rows, jobs).values())
    jobs[-1] = {**jobs[-1], "submit_ms": 3100, "finish_ms": 11000}
    assert not evaluate(rows, jobs)["ids_within_3s"]
    assert not evaluate(rows, jobs)["end_to_end_within_10s"]
    rows[0]["status"] = 503
    assert not evaluate(rows, jobs)["all_requests_ok"]
    assert not evaluate(rows, jobs[:-1])["ten_verified"]
