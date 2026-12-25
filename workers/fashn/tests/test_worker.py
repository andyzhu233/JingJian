import json
import os
import sys
from threading import Event
from unittest.mock import ANY, AsyncMock, Mock, patch

import anyio
import pytest
from PIL import Image

from workers.fashn import adapter, server

pytestmark = pytest.mark.anyio
TOKEN = "worker-unit-test-secret"
HEALTH, JOBS = "/internal/health", "/internal/executions"
OPTIONS = {"category": "tops", "garment_photo_type": "model", "num_timesteps": 30, "seed": 42}
BODY = dict(job_id="job", attempt_id="one", output_rel_dir="jobs/job/one",
            person_rel_path="person.png", garment_rel_path="garment.png", **OPTIONS)


class TestWorker:
    @pytest.fixture(autouse=True)
    async def start(self, tmp_path, monkeypatch):
        monkeypatch.setattr(server, "ROOT", tmp_path)
        monkeypatch.setenv("DATA_DIR", "worker-data")
        monkeypatch.setenv("INTERNAL_WORKER_TOKEN", TOKEN)
        self.runner = Mock(side_effect=self.tryon)
        self.app = server.create_app(self.runner)
        async with self.app.router.lifespan_context(self.app):
            self.data = self.app.state.data_dir
            assert self.data == tmp_path / "worker-data"  # 相对路径基于服务根目录
            yield
            assert not (await self.api(HEALTH))["busy"]

    def tryon(self, output_path, seed, **kwargs):
        Image.new("RGB", (8, 8), "blue").save(output_path)
        return {"mock": True, "seed": seed}

    async def api(self, path, body=None, *, auth=f"Bearer {TOKEN}", status=200):
        """直接发送 ASGI 请求，Worker 环境无需安装 HTTP 客户端。"""
        headers = [(b"content-type", b"application/json")]
        if auth is not None:
            headers.append((b"authorization", auth.encode()))
        scope = {"type": "http", "path": path, "headers": headers, "query_string": b"",
                 "method": "GET" if body is None else "POST"}
        payload = b"" if body is None else json.dumps(body).encode()
        receive = AsyncMock(return_value={"type": "http.request", "body": payload})
        messages = []
        await self.app(scope, receive, AsyncMock(side_effect=messages.append))
        start, response = messages
        assert start["status"] == status, response["body"]
        if status == 401:
            assert dict(start["headers"])[b"www-authenticate"] == b"Bearer"
        return json.loads(response["body"])

    async def submit(self, **changes):
        state = await self.api(JOBS, {**BODY, **changes}, status=202)
        assert state["status"] == "queued"
        return f"{JOBS}/{state['execution_id']}"

    async def terminal(self, path):
        with anyio.fail_after(3):
            while (state := await self.api(path))["status"] in ("queued", "running"):
                await anyio.sleep(0.01)
        assert path == f"{JOBS}/{state['execution_id']}"
        assert state["elapsed_seconds"] >= 0
        return state

    @pytest.mark.parametrize("path,body,auth", [
        (HEALTH, None, None), (JOBS, BODY, "Bearer wrong"), (JOBS + "/missing", None, f"Basic {TOKEN}"),
    ])
    async def test_authentication(self, path, body, auth):
        await self.api(path, body, auth=auth, status=401)
        self.runner.assert_not_called()

    @pytest.mark.parametrize("field,path", [
        ("person_rel_path", "../outside.png"), ("garment_rel_path", r"nested\..\outside.png"),
        ("output_rel_dir", "/outside"), ("garment_rel_path", r"C:\outside.png"),
        ("output_rel_dir", "C:outside"), ("person_rel_path", r"\\host\share\outside.png"),
        ("person_rel_path", "linked/person.png"), ("garment_rel_path", "linked/garment.png"),
        ("output_rel_dir", "linked/results"),
    ])
    async def test_unsafe_paths_rejected(self, tmp_path_factory, field, path):
        if path.startswith("linked/"):
            self.data.mkdir()
            link, outside = self.data / "linked", tmp_path_factory.mktemp("outside")
            if os.name == "nt":
                await anyio.run_process(["cmd", "/c", "mklink", "/J", link, outside], stdout=None, stderr=None)
            else:
                link.symlink_to(outside, target_is_directory=True)
        await self.api(JOBS, {**BODY, field: path}, status=422)
        self.runner.assert_not_called()

    async def test_success_and_atomic_done(self):
        output = self.data / BODY["output_rel_dir"] / "result.png"
        done, replace = output.with_name("done.json"), os.replace

        def publish(src, dst):
            assert dst == done and not dst.exists() and output.exists()
            assert src.parent == dst.parent and src.suffix == ".json"
            replace(src, dst)

        with patch("os.replace", side_effect=publish) as spy:
            state = await self.terminal(await self.submit())
        spy.assert_called_once()
        assert not spy.call_args.args[0].exists()
        assert state == {"execution_id": ANY, "status": "succeeded", "elapsed_seconds": ANY,
                         "error": None, "output_rel_path": BODY["output_rel_dir"] + "/result.png"}
        expected = dict(state, job_id="job", attempt_id="one", result={"mock": True, "seed": 42})
        assert json.loads(done.read_text("utf-8")) == expected
        with Image.open(output) as image:
            assert image.format == "PNG"
        self.runner.assert_called_once_with(
            person_path=self.data / "person.png", garment_path=self.data / "garment.png",
            output_path=output, progress=ANY, **OPTIONS)

    async def test_failure_is_visible(self):
        self.runner.side_effect = RuntimeError("mock CUDA failure")
        state = await self.terminal(await self.submit())
        assert state["status"] == "failed" and state["error"] == "mock CUDA failure"
        assert state["output_rel_path"] is None
        assert not (self.data / BODY["output_rel_dir"] / "done.json").exists()

    async def test_single_concurrency_and_busy(self):
        entered, release = Event(), Event()

        def block(**kwargs):
            kwargs["progress"](7)
            entered.set()
            assert release.wait(3)
            return self.tryon(**kwargs)

        self.runner.side_effect = block
        first = await self.submit()
        assert await anyio.to_thread.run_sync(entered.wait, 3)
        second = await self.submit(attempt_id="two", output_rel_dir="jobs/job/two")
        assert (await self.api(first))["status"] == "running"
        assert (await self.api(first))["sample_step"] == 7
        queued = await self.api(second)
        assert queued["status"] == "queued" and queued["elapsed_seconds"] is None
        self.runner.assert_called_once()
        assert (await self.api(HEALTH))["busy"]
        release.set()
        for path in (first, second):
            state = await self.terminal(path)
            assert state["status"] == "succeeded" and state["sample_step"] == 7

    async def test_health_cache_and_missing_execution(self, monkeypatch):
        health = {"status": "ok", "model_loaded": False, "device": "cuda", "busy": False}
        assert await self.api(HEALTH) == health
        monkeypatch.setattr(adapter, "pipeline", object())
        assert (await self.api(HEALTH))["model_loaded"]
        await self.api(JOBS + "/missing", status=404)


async def test_empty_token_prevents_startup(monkeypatch):
    monkeypatch.setenv("INTERNAL_WORKER_TOKEN", "")
    app = server.create_app()
    with pytest.raises(ValueError, match="must not be empty"):
        async with app.router.lifespan_context(app):
            pass


async def test_import_does_not_load_ml_runtime():
    code = ("import sys; from workers.fashn import server, adapter; assert adapter.pipeline is None; "
            "assert 'torch' not in sys.modules and 'fashn_vton' not in sys.modules")
    await anyio.run_process([sys.executable, "-B", "-c", code], cwd=server.ROOT, stdout=None, stderr=None)


class TestAdapter:
    @pytest.fixture(autouse=True)
    def gpu_stub(self, tmp_path, monkeypatch):
        self.source, self.output = tmp_path / "input.png", tmp_path / "adapter/result.png"
        Image.new("RGB", (8, 8)).save(self.source)
        torch, self.ort, self.fashn = Mock(), Mock(), Mock()
        for name, module in (("torch", torch), ("onnxruntime", self.ort), ("fashn_vton", self.fashn)):
            monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.setattr(adapter, "pipeline", None)
        monkeypatch.setattr(os, "environ", os.environ.copy())
        self.pipe = self.fashn.TryOnPipeline.return_value
        self.pipe.tryon_model.parameters.return_value = iter([Mock(dtype=torch.bfloat16)])
        pose = self.pipe.pose_model.pose_estimation
        for session in (pose.session_det, pose.session_pose):
            session.get_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
        self.pipe.return_value.images = [Image.new("RGB", (8, 8), "blue")]

    def test_cached_pipeline_and_atomic_png(self):
        with patch("os.replace", wraps=os.replace) as replace:
            for photo_type in ("flat-lay", "model"):
                meta = adapter.run_tryon(self.source, self.source, self.output, garment_photo_type=photo_type)
                assert meta["garment_photo_type"] == photo_type
                assert meta["dtype"] == "torch.bfloat16" and meta["inference_seconds"] >= 0
                self.pipe.assert_called_with(person_image=ANY, garment_image=ANY, num_samples=1,
                                             **{**OPTIONS, "garment_photo_type": photo_type})
        self.fashn.TryOnPipeline.assert_called_once_with(weights_dir=str(adapter.WEIGHTS), device="cuda")
        self.ort.preload_dlls.assert_called_once_with()
        assert os.environ["HF_HOME"] == str(adapter.WEIGHTS / "hf-cache")
        assert replace.call_count == 2
        for (src, dst), _ in replace.call_args_list:
            assert src != dst == self.output and src.suffix == ".png" and src.parent == dst.parent
        assert list(self.output.parent.iterdir()) == [self.output]
        with Image.open(self.output) as image:
            assert image.format == "PNG"

    def test_write_error_preserves_previous_result(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")
        save = self.pipe.return_value.images[0].save = Mock(side_effect=OSError("disk write failure"))
        with patch("os.replace") as replace, pytest.raises(OSError, match="disk write failure"):
            adapter.run_tryon(self.source, self.source, self.output)
        assert save.call_args.args[0] != self.output
        replace.assert_not_called()
        assert self.output.read_bytes() == b"previous"
