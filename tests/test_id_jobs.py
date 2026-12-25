"""Integration checks for the local portrait endpoint, with an isolated database."""
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image


class PortraitJobTests(unittest.TestCase):
    preview_url = "/api/id-light-preview"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict(os.environ, PHOTO_DATA=tmp.name):
            import app
        data = patch.object(app, "DATA", Path(tmp.name))
        data.start()
        self.addCleanup(data.stop)
        self.server = app
        app.init()
        self.client = app.app.test_client()
        with self.client.session_transaction() as session:
            session["id"] = 1

    def submit(self, **opts):
        fields = dict(kind="id", w="295", h="413", color="#438edb", kb="0", zoom="1",
                      x="0", y="0", consent="yes", photo=(BytesIO(b"test"), "test.jpg"))
        fields.update(opts)
        return self.client.post("/api/jobs", headers={"X-Studio": "1"}, data=fields)

    def preview(self, photo=b"test", consent="yes"):
        fields = {"consent": consent}
        if photo is not None:
            fields["photo"] = (BytesIO(photo), "test.jpg")
        return self.client.post(self.preview_url, headers={"X-Studio": "1"}, data=fields)

    def test_lighting_preview_returns_uncached_png_without_creating_jobs(self):
        app = self.server
        png = b"\x89PNG\r\n\x1a\npreview"
        with patch.object(app, "lighting_preview", return_value=png) as preview, \
             patch.object(app.pool, "submit") as enqueue:
            response = self.preview()
            preview.assert_called_once_with(b"test")
            enqueue.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertEqual(response.data, png)
        self.assertTrue(response.cache_control.no_store)
        with app.db() as db:
            self.assertEqual(db.execute("select count(*) from jobs").fetchone()[0], 0)
            self.assertEqual(db.execute("select count(*) from works").fetchone()[0], 0)

    def test_lighting_preview_requires_access_consent_valid_upload_and_active_template(self):
        app = self.server
        with patch.object(app, "lighting_preview") as preview:
            guest = app.app.test_client()
            self.assertEqual(guest.post(self.preview_url, headers={"X-Studio": "1"}).status_code, 401)
            self.assertEqual(self.client.post(self.preview_url).status_code, 403)
            self.assertEqual(self.preview(consent="no").status_code, 400)
            self.assertEqual(self.preview(photo=None).status_code, 400)
            self.assertEqual(self.preview(photo=b"").status_code, 400)
            self.assertEqual(self.preview(photo=b"x" * (10 * 1024 * 1024 + 1)).status_code, 400)
            with app.db() as db:
                db.execute("update templates set active=0 where id='id'")
            self.assertEqual(self.preview().status_code, 409)
            preview.assert_not_called()
        self.assertEqual(self.client.get("/api/jobs").json, [])

    def test_lighting_preview_rejects_overlap_and_releases_lock_after_errors(self):
        app = self.server
        errors = [ValueError("请上传清晰的正面照"), RuntimeError("internal detail"), b"preview"]
        with patch.object(app, "lighting_preview", side_effect=errors) as preview, \
             patch.object(app.logging, "exception"):
            with app.preview_lock:
                self.assertEqual(self.preview().status_code, 429)
                preview.assert_not_called()
            invalid = self.preview()
            self.assertEqual(invalid.status_code, 400)
            self.assertIn("清晰的正面照", invalid.json["error"])
            failed = self.preview()
            self.assertEqual(failed.status_code, 500)
            self.assertNotIn("internal detail", failed.json["error"])
            self.assertEqual(self.preview().status_code, 200)
        self.assertEqual(self.client.get("/api/jobs").json, [])

    def test_invalid_outfit_options_do_not_start_jobs(self):
        for opts in (dict(outfit="invalid"), dict(outfit="tie", collar_y="nan"),
                     dict(outfit="blazer", outfit_scale="1.21")):
            self.assertEqual(self.submit(**opts).status_code, 400)
        self.assertEqual(self.client.get("/api/jobs").json, [])

    def test_invalid_lighting_does_not_start_jobs(self):
        with patch.object(self.server.pool, "submit") as enqueue:
            for value in ("", "invalid"):
                self.assertEqual(self.submit(lighting=value).status_code, 400)
            for strength in ("", "-1", "201", "1.5", "1e2", "1_0", "nan", "100%"):
                with self.subTest(strength=strength):
                    response = self.submit(lighting_strength=strength)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("补光强度", response.json["error"])
            enqueue.assert_not_called()
        self.assertEqual(self.client.get("/api/jobs").json, [])

    def test_id_lighting_reaches_renderer_for_every_outfit(self):
        app = self.server
        cases = (
            ({}, 100),
            (dict(lighting="auto"), 100),
            (dict(lighting="auto", lighting_strength="0"), 0),
            (dict(lighting_strength="1"), 1),
            (dict(lighting="auto", lighting_strength="145"), 145),
            (dict(lighting="auto", lighting_strength="200"), 200),
            (dict(lighting="off", lighting_strength="invalid"), None),
        )
        with patch.object(app.pool, "submit"), patch.object(app, "load_photo", return_value=(None, None)) as load, \
             patch.object(app, "id_photo", return_value=Image.new("RGB", (295, 413))) as render:
            for outfit in ("original", "tie", "blazer"):
                for opts, strength in cases:
                    with self.subTest(outfit=outfit, opts=opts):
                        response = self.submit(outfit=outfit, **opts)
                        self.assertEqual(response.status_code, 202)
                        load.reset_mock()
                        render.reset_mock()
                        app.run_job(response.json["id"])
                        load.assert_called_once_with(b"test", retry_dark=True)
                        render.assert_called_once()
                        actual = render.call_args.args[2]
                        self.assertEqual(actual["outfit"], outfit)
                        self.assertEqual(actual["lighting"], opts.get("lighting", "auto"))
                        if strength is None:
                            self.assertNotIn("lighting_strength", actual)
                        else:
                            self.assertIs(type(actual["lighting_strength"]), int)
                            self.assertEqual(actual["lighting_strength"], strength)

    def test_legacy_job_without_lighting_fields_retries_dark_detection(self):
        app = self.server
        with patch.object(app.pool, "submit"), patch.object(app, "load_photo", return_value=(None, None)) as load, \
             patch.object(app, "id_photo", return_value=Image.new("RGB", (295, 413))):
            jid = self.submit().json["id"]
            with app.db() as db:
                row = db.execute("select opts from jobs where id=?", (jid,)).fetchone()
                opts = json.loads(row["opts"])
                del opts["lighting"], opts["lighting_strength"]
                db.execute("update jobs set opts=? where id=?", (json.dumps(opts), jid))
            app.run_job(jid)
            load.assert_called_once_with(b"test", retry_dark=True)
            self.assertEqual(self.client.get("/api/jobs").json[0]["state"], "完成")

    def test_other_modes_ignore_id_lighting(self):
        app = self.server
        with patch.object(app.pool, "submit"), patch.object(app.studio_pool, "submit"), \
             patch.object(app, "model_ready", return_value=True):
            for kind in ("pair", "cloud"):
                response = self.submit(kind=kind, lighting="invalid", lighting_strength="invalid")
                self.assertEqual(response.status_code, 202)
                with app.db() as db:
                    row = db.execute("select opts from jobs where id=?", (response.json["id"],)).fetchone()
                opts = json.loads(row["opts"])
                self.assertNotIn("lighting", opts)
                self.assertNotIn("lighting_strength", opts)

    def test_framing_warning_only_comes_from_completed_render_and_allows_download(self):
        app = self.server
        for warning in (None, "原片头顶已被裁切，建议更换原片。"):
            with self.subTest(warning=warning):
                rendered = Image.new("RGB", (295, 413))
                if warning:
                    rendered.info["framing_warning"] = warning
                with patch.object(app.pool, "submit"), patch.object(app, "load_photo", return_value=(None, None)), \
                     patch.object(app, "id_photo", return_value=rendered):
                    jid = self.submit(outfit="tie", framing_warning="客户端伪造提示").json["id"]
                    app.run_job(jid)
                job = self.client.get("/api/jobs").json[0]
                self.assertEqual(job["state"], "完成")
                self.assertIsNone(job["error"])
                self.assertNotIn("opts", job)
                if warning:
                    self.assertEqual(job["framing_warning"], warning)
                else:
                    self.assertNotIn("framing_warning", job)
                work, = job["works"]
                self.assertTrue(work["saved"])
                download = self.client.get(work["url"] + "?download=1")
                self.assertEqual(download.status_code, 200)
                self.assertEqual(download.mimetype, "image/jpeg")
                self.assertIn("attachment", download.headers["Content-Disposition"])

    def test_side_view_error_is_visible_without_publishing_a_photo(self):
        app = self.server
        with patch.object(app.pool, "submit"), patch.object(app, "load_photo", return_value=(None, None)), \
             patch.object(app, "id_photo", side_effect=ValueError("侧脸，请正对镜头重拍。")), \
             patch.object(app.logging, "exception"):
            app.run_job(self.submit(outfit="tie").json["id"])
        job = self.client.get("/api/jobs").json[0]
        self.assertEqual(job["state"], "失败")
        self.assertIn("重拍", job["error"])
        self.assertFalse(job["works"])

    def test_deleted_portrait_cannot_publish_to_reused_job_id(self):
        app = self.server

        def replace_job(*args):
            with app.db() as db:
                db.execute("delete from jobs where id=1")
                db.execute("insert into jobs(id,owner,kind,state,created) values(1,1,'id','处理中',1)")
            rendered = Image.new("RGB", (295, 413))
            rendered.info["framing_warning"] = "已删除任务的提示"
            return rendered

        with patch.object(app.pool, "submit"), patch.object(app, "load_photo", return_value=(None, None)), \
             patch.object(app, "id_photo", side_effect=replace_job):
            app.run_job(self.submit(outfit="blazer").json["id"])
        with app.db() as db:
            self.assertEqual(tuple(db.execute("select state, opts from jobs").fetchone()), ("处理中", None))
            self.assertEqual(db.execute("select count(*) from works").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
