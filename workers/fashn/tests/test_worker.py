import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from workers.fashn import adapter, server

TOKEN = "worker-unit-test-secret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "inputs").mkdir(parents=True)
    for name in ("person", "garment"):
        Image.new("RGB", (8, 8), "white").save(data / "inputs" / f"{name}.png")
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("INTERNAL_WORKER_TOKEN", TOKEN)
    return data, {
        "job_id": "job-unit",
        "attempt_id": "attempt-unit",
        "person_rel_path": "inputs/person.png",
        "garment_rel_path": "inputs/garment.png",
        "output_rel_dir": "jobs/job-unit/attempt-unit",
        "category": "tops",
        "garment_photo_type": "model",
        "num_timesteps": 30,
        "seed": 42,
    }


def mock_tryon(**kwargs):
    Image.new("RGB", (8, 8), "blue").save(kwargs["output_path"])
    return {"mock": True, "seed": kwargs["seed"]}


def terminal(client, execution_id):
    for _ in range(300):
        response = client.get(f"/internal/executions/{execution_id}", headers=AUTH)
        assert response.status_code == 200
        state = response.json()
        if state["status"] in ("succeeded", "failed"):
            return state
        time.sleep(0.01)
    pytest.fail(f"Execution did not finish: {state}")


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", f"Basic {TOKEN}"])
@pytest.mark.parametrize("method,path", [
    ("GET", "/internal/health"),
    ("POST", "/internal/executions"),
    ("GET", "/internal/executions/missing"),
])
def test_authentication(inputs, authorization, method, path):
    _, body = inputs
    headers = {} if authorization is None else {"Authorization": authorization}
    runner = Mock(side_effect=mock_tryon)
    with TestClient(server.create_app(runner)) as client:
        response = client.request(method, path, headers=headers, json=body)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
    runner.assert_not_called()


@pytest.mark.parametrize("field", ["person_rel_path", "garment_rel_path", "output_rel_dir"])
@pytest.mark.parametrize("path", [
    "../outside.png", "nested/../outside.png", r"nested\..\outside.png",
    "/outside.png", r"\outside.png", r"C:\outside.png", r"C:outside.png",
    r"\\host\share\outside.png",
])
def test_unsafe_paths_rejected(inputs, field, path):
    _, body = inputs
    runner = Mock(side_effect=mock_tryon)
    with TestClient(server.create_app(runner)) as client:
        response = client.post("/internal/executions", headers=AUTH, json={**body, field: path})
        assert response.status_code == 422
    runner.assert_not_called()


@pytest.mark.parametrize("field", ["person_rel_path", "garment_rel_path", "output_rel_dir"])
def test_resolved_path_cannot_escape_through_directory_link(inputs, tmp_path, field):
    data, body = inputs
    outside = tmp_path / "outside-data"
    outside.mkdir()
    link = data / "linked"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    runner = Mock(side_effect=mock_tryon)
    with TestClient(server.create_app(runner)) as client:
        response = client.post("/internal/executions", headers=AUTH, json={**body, field: "linked/result.png"})
        assert response.status_code == 422
    runner.assert_not_called()


def test_success_and_atomic_done(inputs, monkeypatch):
    data, body = inputs
    runner = Mock(side_effect=mock_tryon)
    replacements = []
    replace = os.replace

    def publish(source, destination):
        assert source.suffix == ".json"
        marker = json.loads(source.read_text(encoding="utf-8"))
        assert marker["status"] == "succeeded"
        assert (destination.parent / "result.png").exists()
        assert not destination.exists()
        replacements.append((source, destination))
        replace(source, destination)

    monkeypatch.setattr(server.os, "replace", publish)
    with TestClient(server.create_app(runner)) as client:
        assert client.get("/internal/health", headers=AUTH).json() == {
            "status": "ok", "model_loaded": False, "device": "cuda", "busy": False,
        }
        response = client.post("/internal/executions", headers=AUTH, json=body)
        assert response.status_code == 202
        accepted = response.json()
        assert accepted["status"] in ("queued", "running")
        state = terminal(client, accepted["execution_id"])
        assert state == {
            "execution_id": accepted["execution_id"], "status": "succeeded",
            "output_rel_path": body["output_rel_dir"] + "/result.png",
            "error": None, "elapsed_seconds": state["elapsed_seconds"],
        }
        assert state["elapsed_seconds"] >= 0
        assert not client.get("/internal/health", headers=AUTH).json()["busy"]
    output = data / state["output_rel_path"]
    with Image.open(output) as image:
        assert image.format == "PNG"
    done = json.loads((output.parent / "done.json").read_text(encoding="utf-8"))
    assert done == {**state, "job_id": body["job_id"], "attempt_id": body["attempt_id"], "result": {"mock": True, "seed": 42}}
    assert len(replacements) == 1
    assert not replacements[0][0].exists()
    runner.assert_called_once_with(
        person_path=(data / body["person_rel_path"]).resolve(),
        garment_path=(data / body["garment_rel_path"]).resolve(),
        output_path=output, category="tops", garment_photo_type="model", num_timesteps=30, seed=42,
    )


def test_failure_is_visible(inputs):
    data, body = inputs
    runner = Mock(side_effect=RuntimeError("mock CUDA failure"))
    with TestClient(server.create_app(runner)) as client:
        response = client.post("/internal/executions", headers=AUTH, json=body)
        assert response.status_code == 202
        state = terminal(client, response.json()["execution_id"])
        assert state["status"] == "failed"
        assert state["error"] == "mock CUDA failure"
        assert state["output_rel_path"] is None
        assert state["elapsed_seconds"] >= 0
        assert not client.get("/internal/health", headers=AUTH).json()["busy"]
    assert not (data / body["output_rel_dir"] / "done.json").exists()


def test_single_concurrency_and_busy(inputs):
    _, body = inputs
    entered, release = Event(), Event()
    calls = []

    def run(**kwargs):
        calls.append(kwargs["output_path"])
        if len(calls) == 1:
            entered.set()
            assert release.wait(3)
        return mock_tryon(**kwargs)

    with TestClient(server.create_app(run)) as client:
        first = client.post("/internal/executions", headers=AUTH, json=body).json()["execution_id"]
        assert entered.wait(3)
        second_body = {**body, "attempt_id": "attempt-two", "output_rel_dir": "jobs/job-unit/attempt-two"}
        second = client.post("/internal/executions", headers=AUTH, json=second_body).json()["execution_id"]
        assert client.get(f"/internal/executions/{first}", headers=AUTH).json()["status"] == "running"
        queued = client.get(f"/internal/executions/{second}", headers=AUTH).json()
        assert queued["status"] == "queued"
        assert queued["elapsed_seconds"] is None
        assert len(calls) == 1
        assert client.get("/internal/health", headers=AUTH).json()["busy"]
        release.set()
        assert terminal(client, first)["status"] == "succeeded"
        assert terminal(client, second)["status"] == "succeeded"
        assert not client.get("/internal/health", headers=AUTH).json()["busy"]


def test_health_cache_and_missing_execution(inputs, monkeypatch):
    with TestClient(server.create_app(mock_tryon)) as client:
        monkeypatch.setattr(adapter, "pipeline", object())
        assert client.get("/internal/health", headers=AUTH).json()["model_loaded"]
        assert client.get("/internal/executions/missing", headers=AUTH).status_code == 404


def test_relative_data_dir_uses_repository_root(inputs, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", "data/worker-unit")
    monkeypatch.chdir(tmp_path)
    app = server.create_app(mock_tryon)
    with TestClient(app):
        assert app.state.data_dir == (server.ROOT / "data/worker-unit").resolve()


def test_empty_token_prevents_startup(inputs, monkeypatch):
    monkeypatch.setenv("INTERNAL_WORKER_TOKEN", "")
    with pytest.raises(ValueError, match="must not be empty"), TestClient(server.create_app(mock_tryon)):
        pass


def test_import_does_not_load_ml_runtime():
    subprocess.run(
        [sys.executable, "-B", "-c", "import sys; from workers.fashn import server, adapter; assert adapter.pipeline is None; assert 'torch' not in sys.modules; assert 'fashn_vton' not in sys.modules"],
        cwd=server.ROOT, check=True,
    )


@pytest.fixture
def gpu_stub(monkeypatch):
    dtype = object()
    pipe = Mock()
    pipe.tryon_model.parameters.side_effect = lambda: iter([SimpleNamespace(dtype=dtype)])
    pose = pipe.pose_model.pose_estimation
    pose.session_det.get_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    pose.session_pose.get_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    pipe.return_value = SimpleNamespace(images=[Image.new("RGB", (8, 8), "blue")])
    constructor, preload = Mock(return_value=pipe), Mock()
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(bfloat16=dtype, cuda=SimpleNamespace(synchronize=Mock())))
    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(preload_dlls=preload))
    monkeypatch.setitem(sys.modules, "fashn_vton", SimpleNamespace(TryOnPipeline=constructor))
    monkeypatch.setattr(adapter, "pipeline", None)
    for name in ("HF_HOME", "HF_ENDPOINT", "MPLCONFIGDIR"):
        monkeypatch.setenv(name, "unit-test")
    return pipe, constructor, preload


def test_adapter_cached_pipeline_and_atomic_png(inputs, gpu_stub, monkeypatch):
    data, body = inputs
    pipe, constructor, preload = gpu_stub
    replace = Mock(wraps=os.replace)
    monkeypatch.setattr(adapter.os, "replace", replace)
    output = data / "adapter/result.png"
    for photo_type in ("flat-lay", "model"):
        metadata = adapter.run_tryon(data / body["person_rel_path"], data / body["garment_rel_path"], output, garment_photo_type=photo_type)
        assert metadata["garment_photo_type"] == photo_type
        assert metadata["dtype"] == "torch.bfloat16"
        assert metadata["inference_seconds"] >= 0
        assert pipe.call_args.kwargs["num_timesteps"] == 30
        assert pipe.call_args.kwargs["seed"] == 42
        assert pipe.call_args.kwargs["category"] == "tops"
        assert pipe.call_args.kwargs["num_samples"] == 1
    constructor.assert_called_once_with(weights_dir=str(adapter.WEIGHTS), device="cuda")
    preload.assert_called_once_with()
    assert os.environ["HF_HOME"] == str(adapter.WEIGHTS / "hf-cache")
    assert replace.call_count == 2
    assert replace.call_args.args[0].suffix == ".png"
    assert replace.call_args.args[0] != output
    assert replace.call_args.args[1] == output
    assert list(output.parent.iterdir()) == [output]
    with Image.open(output) as image:
        assert image.format == "PNG"


def test_adapter_write_error_preserves_previous_result(inputs, gpu_stub, monkeypatch):
    data, body = inputs
    pipe, _, _ = gpu_stub
    output = data / "result.png"
    output.write_bytes(b"previous completed image")

    def fail_save(temporary):
        temporary.write_bytes(b"partial image")
        raise OSError("mock disk write failure")

    image = Mock()
    image.save.side_effect = fail_save
    pipe.return_value = SimpleNamespace(images=[image])
    replace = Mock(wraps=os.replace)
    monkeypatch.setattr(adapter.os, "replace", replace)
    with pytest.raises(OSError, match="mock disk write failure"):
        adapter.run_tryon(data / body["person_rel_path"], data / body["garment_rel_path"], output)
    replace.assert_not_called()
    assert output.read_bytes() == b"previous completed image"
