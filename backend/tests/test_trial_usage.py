from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from .test_core import (API, account, body, cloud, complete, config, create_app,
                        portrait, post_job, upload)
from app import quality, qwen_provider
from app.config import CONSENT_VERSION
from app.models import api_usage


def offline(request):
    raise AssertionError("No live services in quota tests")


def sandbox(config, monkeypatch):
    # Only generated solid-colour fixtures in this module.
    monkeypatch.setattr(quality, "check_person", lambda data: None)
    return TestClient(create_app(config, transport=httpx.MockTransport(offline)))


def balance(c):
    return c.get(API+"/jobs/budget").json()["trials"]


def test_portrait_failed_then_successful_retry_concurrent_after_restart(config, cloud, monkeypatch):
    cfg = replace(config, daily_trials=1, daily_budget=200000)
    counts, flags = cloud
    poll = qwen_provider.poll_portrait

    async def fail_first(*args):
        return {"status": "FAILED"}

    monkeypatch.setattr(qwen_provider, "poll_portrait", fail_first)
    with sandbox(cfg, monkeypatch) as c:
        account(c, "retry-ledger")
        pid = upload(c)["id"]
        payload = portrait(pid)
        assert balance(c) == {"used": 0, "remaining": 1, "limit": 1}
        jid = post_job(c, payload, "root").json()["id"]
        assert complete(c, jid, "failed")["retryable"]
        assert post_job(c, payload, "root").json()["id"] == jid
        assert post_job(c, payload, "other").json()["error"]["code"] == "TRIAL_EXHAUSTED"
        assert balance(c) == {"used": 1, "remaining": 0, "limit": 1}
        assert c.get(API+"/jobs/budget").json()["remaining"] == 200000
    monkeypatch.setattr(qwen_provider, "poll_portrait", poll)
    flags["ready"] = True
    with sandbox(cfg, monkeypatch) as c:
        account(c, "retry-ledger", login=True)
        url = API+"/jobs/"+jid+"/retry"
        consent = {"consent_version": CONSENT_VERSION}
        assert c.post(url, json={}).status_code == 422
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda _: c.post(url, json=consent), range(4)))
        assert sorted(r.status_code for r in replies) == [200,200,200,202]
        ids = {r.json()["id"] for r in replies}
        assert len(ids) == 1
        retry = ids.pop()
        assert complete(c, retry)["works"]
        assert c.post(url,json=consent).json()["id"] == retry
        assert counts["post"] == 2
        assert balance(c)["used"] == 1
        with c.app.state.engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT root_job_id FROM jj_trial_usage").scalars().all() == [jid]
            states = {r.job_id:(r.state,r.reserved_microyuan,r.settled_microyuan)
                      for r in conn.execute(select(api_usage))}
            assert states == {jid:("released",0,0),retry:("settled",0,200000)}
        assert c.delete(API+"/jobs/"+jid).status_code == 204
        assert balance(c)["used"] == 1
        account(c, "trial-other")
        assert balance(c)["used"] == 0
        assert c.post(url,json=consent).status_code == 404


def test_rejected_charge_rolls_back_and_retry_can_cross_midnight(config, cloud, monkeypatch):
    cfg = replace(config, daily_trials=1)
    async def fail(*args):
        return {"status":"FAILED"}
    monkeypatch.setattr(qwen_provider, "poll_portrait", fail)
    with sandbox(cfg, monkeypatch) as c:
        account(c, "quota-rollback")
        payload = portrait(upload(c)["id"])
        c.app.state.settings = replace(cfg, daily_budget=1)
        assert post_job(c,payload,"test").json()["error"]["code"] == "BUDGET_EXCEEDED"
        assert balance(c)["used"] == 0 and c.get(API+"/jobs").json()["total"] == 0
        c.app.state.settings = cfg
        jid = post_job(c,payload,"test").json()["id"]
        complete(c,jid,"failed")
        with c.app.state.engine.begin() as conn:
            conn.exec_driver_sql("UPDATE jj_trial_usage SET day='2000-01-01'")
        assert balance(c)["used"] == 0
        retry = c.post(API+"/jobs/"+jid+"/retry",json={"consent_version":CONSENT_VERSION})
        assert retry.status_code == 202
        failed = complete(c,retry.json()["id"],"failed")
        assert not failed["retryable"] and balance(c)["used"] == 0
        assert c.post(API+"/jobs/"+failed["id"]+"/retry",json={}).status_code == 409
        assert balance(c)["remaining"] == 1


def test_local_failure_retry_and_mock(config, monkeypatch):
    def fail(*args):
        raise ValueError("test")
    monkeypatch.setattr("app.jobs.local_id_photo", fail)
    monkeypatch.setattr("app.api.jobs.id_photo_ready", lambda: True)
    with sandbox(replace(config,daily_trials=1), monkeypatch) as c:
        account(c, "trial-local")
        payload = body(upload(c)["id"])
        jid = post_job(c,payload,"initial").json()["id"]
        complete(c,jid,"failed")
        retry = c.post(API+"/jobs/"+jid+"/retry",json={})
        complete(c,retry.json()["id"],"failed")
        assert balance(c)["used"] == 1
        assert post_job(c,payload,"new").status_code == 429
        assert post_job(c,payload,"retry:fake").status_code == 422
        assert c.get(API+"/jobs/budget").json()["spent"] == 0
    with sandbox(replace(config, mock_types=frozenset({"id_photo"})),monkeypatch) as c:
        account(c, "trial-mock")
        complete(c,post_job(c,body(upload(c)["id"]),"mock").json()["id"])
        assert balance(c)["used"] == 0
