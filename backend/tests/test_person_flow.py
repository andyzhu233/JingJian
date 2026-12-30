"""Real YuNet and quality checks, separate from the synthetic API fixtures."""
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageFilter
from fastapi.testclient import TestClient
from .test_core import API, account, body, complete, config, create_app, post_job, portrait, cloud
from app import quality

FACE = Path(__file__).parent / "fixtures/glasses.jpg"


def png(image):
    stream = BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


def test_quality_roles(config):
    im = Image.open(FACE)
    pair = Image.new("RGB", (im.width*2, im.height))
    pair.paste(im)
    pair.paste(im, (im.width, 0))
    with TestClient(create_app(config)) as c:
        account(c, "quality")
        def upload(data, role="person"):
            return c.post(API + "/photos?role=" + role, files={"file": ("x.png", data)})
        assert upload(b"x" * (10*1024**2 + 1)).status_code == 413
        for image, code in [(pair, "FACE_COUNT"), (Image.new("RGB",(400,400)), "FACE_COUNT"),
                            (im.filter(ImageFilter.GaussianBlur(4)), "BLURRY_FACE")]:
            res = upload(png(image))
            assert res.status_code == 422 and res.json()["error"]["code"] == code, res.text
        assert c.get(API+"/photos").json()["total"] == 0
        for size in [(400, 400), (599, 600), (600, 600)]:
            res = upload(png(im.resize(size)))
            assert res.status_code == 201, res.text
            data = res.json()
            assert (data["width"], data["height"]) == size
            assert data["quality"]["faces"] == 1
            assert c.get(API+"/photos/"+data["id"]+"/quality").status_code == 200
        garment = upload(png(Image.new("RGB",(800,800))), "garment").json()
        assert post_job(c, body(garment["id"]), "invalid").status_code == 422


def test_retry_once(config, monkeypatch):
    monkeypatch.setattr("app.api.jobs.id_photo_ready", lambda: True)
    def fail(*args):
        raise ValueError("intentional failure")
    monkeypatch.setattr("app.jobs.local_id_photo", fail)
    with TestClient(create_app(config)) as c:
        account(c, "retry-person")
        photo = c.post(API+"/photos",files={"file":("face.jpg", FACE.read_bytes())}).json()
        jid = post_job(c, body(photo["id"]), "initial").json()["id"]
        old = complete(c, jid, "failed")
        assert old["started_at"] >= old["created_at"] and old["retryable"]
        url = API+"/jobs/"+jid+"/retry"
        new = c.post(url,json={})
        assert new.status_code == 202, new.text
        second = new.json()["id"]
        assert c.post(url,json={}).json()["id"] == second
        assert not complete(c,second,"failed")["retryable"]
        assert c.post(API+"/jobs/"+second+"/retry",json={}).status_code == 409
        assert c.get(API+"/jobs").json()["total"] == 2
        account(c, "retry-other")
        assert c.post(url,json={}).status_code == 404


def test_portrait_disclosure(tmp_path):
    p = tmp_path/"result.png"
    Image.new("RGB",(1024,1024),"white").save(p)
    quality.label_portrait(p)
    data = p.read_bytes()
    quality.label_portrait(p)
    assert p.read_bytes() == data
    with Image.open(p) as image:
        assert image.info["JingJian-AI"] == "1"
        assert image.convert("L").getextrema()[0] < 180


def test_paid_retry_requires_fresh_consent_and_budget(config, cloud, monkeypatch):
    from app import qwen_provider
    from app.config import CONSENT_VERSION
    from dataclasses import replace
    counts, flags = cloud
    async def rejected(*args):
        return {"status": "FAILED"}
    monkeypatch.setattr(qwen_provider, "poll_portrait", rejected)
    with TestClient(create_app(config)) as c:
        account(c, "cloud-retry")
        photo = c.post(API+"/photos",files={"file":("face.jpg", FACE.read_bytes())}).json()
        jid = post_job(c, portrait(photo["id"]), "cloud").json()["id"]
        failed = complete(c, jid, "failed")
        assert failed["retry_cost"] == 200000
        url = API+"/jobs/"+jid+"/retry"
        assert c.post(url,json={}).status_code == 422
        original = c.app.state.settings
        c.app.state.settings = replace(original, daily_budget=1)
        accepted = {"consent_version": CONSENT_VERSION}
        assert c.post(url,json=accepted).status_code == 429
        assert counts["post"] == 1
        c.app.state.settings = original
        retry_id = c.post(url,json=accepted).json()["id"]
        assert c.post(url,json=accepted).json()["id"] == retry_id
        complete(c,retry_id,"failed")
        assert counts["post"] == 2
        flags["unknown"] = True
        unknown = post_job(c,portrait(photo["id"]), "uncertain").json()["id"]
        assert not complete(c,unknown,"unknown")["retryable"]
        assert c.post(API+"/jobs/"+unknown+"/retry",json=accepted).status_code == 409
        assert counts["post"] == 3
