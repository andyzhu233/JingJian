"""百炼写真离线测试，所有 HTTP 请求均由 MockTransport 接管。"""

import base64
import json
from io import BytesIO
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image

from backend.app import qwen_provider as qwen

pytestmark = pytest.mark.anyio
HOST = "https://bailian.test"
IMAGE_URL = "https://images.test/portrait.png"


def test_preprocess_corrects_orientation_and_strips_gps_exif(tmp_path):
    src, dst = tmp_path / "source.jpg", tmp_path / "reference.jpg"
    image = Image.new("RGB", (120, 60), "red")
    image.paste("blue", (60, 0, 120, 60))
    exif = Image.Exif()
    exif[274] = 6
    exif[34853] = {1: "N", 2: (31.0, 12.0, 0.0), 3: "E", 4: (121.0, 30.0, 0.0)}
    image.save(src, exif=exif)
    original = src.read_bytes()
    with Image.open(src) as source:
        assert source.getexif().get_ifd(34853)[1] == "N"

    path, uri = qwen.preprocess_reference_image(src, dst)

    assert src.read_bytes() == original
    assert path == dst
    assert uri == "data:image/jpeg;base64," + base64.b64encode(dst.read_bytes()).decode()
    with Image.open(dst) as result:
        assert result.size == (60, 120)
        assert not result.getexif() and "exif" not in result.info
        assert result.getpixel((30, 20))[0] > 240
        assert result.getpixel((30, 100))[2] > 240


def test_preprocess_scales_and_compresses_rgba_at_ratio_limit(tmp_path):
    src, dst = tmp_path / "large.png", tmp_path / "reference.jpg"
    Image.effect_noise((9000, 900), 100).convert("RGBA").save(src, compress_level=1)
    qwen.preprocess_reference_image(src, dst)
    with Image.open(dst) as image:
        assert (image.format, image.mode) == ("JPEG", "RGB")
        assert image.width == 2048
        assert image.width / image.height == pytest.approx(10, rel=0.01)
    assert dst.stat().st_size <= 10 * 1024 * 1024


def test_preprocess_rejects_ratio_above_ten(tmp_path):
    src, dst = tmp_path / "tall.png", tmp_path / "reference.jpg"
    Image.new("RGB", (10, 101)).save(src)
    with pytest.raises(ValueError, match="INVALID_ASPECT_RATIO: 图片长短边比超过 10:1"):
        qwen.preprocess_reference_image(src, dst)
    assert not dst.exists()


def test_estimate_portrait_microyuan():
    assert qwen.estimate_portrait_microyuan(1, 0) == 20_000
    total = qwen.estimate_portrait_microyuan(3, 6)
    assert type(total) is int and total == 1_140_000


@pytest.fixture
def handler():
    return Mock()


@pytest.fixture
async def client(handler):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        yield client


async def submit(client, references, n=1, seed=None):
    return await qwen.submit_portrait(
        client, HOST + "///", "key", "qwen-image-3.0", references,
        "自然光写真", "模糊", "1024*1536", n, seed,
    )


@pytest.mark.parametrize("count,n,seed,request_id", [(1, 1, None, None), (3, 6, 0, "req")])
async def test_submit_headers_body_and_response(client, handler, count, n, seed, request_id):
    refs = [f"data:image/jpeg;base64,ref-{i}" for i in range(count)]
    raw = {"output": {"task_id": "task"}}
    params = {"size": "1024*1536", "n": n, "negative_prompt": "模糊", "prompt_extend": True}
    if seed is not None:
        params["seed"] = seed
    if request_id:
        raw["request_id"] = request_id
    handler.return_value = httpx.Response(200, json=raw)

    result = await submit(client, refs, n, seed)

    assert result == {"task_id": "task", "request_id": request_id, "raw": raw}
    handler.assert_called_once()
    request = handler.call_args.args[0]
    assert request.method == "POST"
    assert request.url == HOST + "/api/v1/services/aigc/image-generation/generation"
    assert request.headers["Authorization"] == "Bearer key"
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["X-DashScope-Async"] == "enable"
    content = [{"image": ref} for ref in refs] + [{"text": "自然光写真"}]
    assert json.loads(request.content) == {
        "model": "qwen-image-3.0",
        "input": {"messages": [{"role": "user", "content": content}]},
        "parameters": params,
    }
    assert b"b64_json" not in request.content


@pytest.mark.parametrize("count,n,message", [
    (0, 1, "参考图数量"), (4, 1, "参考图数量"),
    (1, 0, "生成图片数量"), (1, 7, "生成图片数量"),
])
async def test_submit_rejects_invalid_counts_before_http(client, handler, count, n, message):
    with pytest.raises(ValueError, match=message):
        await submit(client, ["ref"] * count, n)
    handler.assert_not_called()


async def test_poll_pending_then_succeeded_with_urls_and_usage(client, handler):
    urls = [f"https://images.test/{i}.png" for i in range(4)]
    pending = {"output": {"task_status": "PENDING"}}
    usage = {"input_image_count": 3, "output_image_count": 4}
    output = {
        "task_status": "SUCCEEDED",
        "choices": [
            {"message": {"content": [{"text": "ok"}, {"image": urls[0]}, {"image": urls[1]}]}},
            {"message": {"content": [{"image": urls[2]}]}},
        ],
        "results": [{"url": urls[3]}, {"code": "ImageFailed"}],
    }
    success = {"output": output, "usage": usage}
    handler.side_effect = [httpx.Response(200, json=raw) for raw in (pending, success)]
    assert await qwen.poll_portrait(client, HOST + "/", "key", "task") == {
        "status": "PENDING", "image_urls": [], "usage": {}, "error": None, "raw": pending,
    }
    assert await qwen.poll_portrait(client, HOST + "/", "key", "task") == {
        "status": "SUCCEEDED", "image_urls": urls, "usage": usage, "error": None, "raw": success,
    }
    for (request,), _ in handler.call_args_list:
        assert request.method == "GET" and request.url == HOST + "/api/v1/tasks/task"
        assert request.headers["Authorization"] == "Bearer key"


async def test_poll_failed_reports_code_and_message(client, handler):
    output = {"task_status": "FAILED", "code": "DataInspectionFailed", "message": "审核失败"}
    handler.return_value = httpx.Response(200, json={"output": output})
    assert await qwen.poll_portrait(client, HOST, "key", "task") == {
        "status": "FAILED", "image_urls": [], "usage": {},
        "error": "DataInspectionFailed: 审核失败", "raw": {"output": output},
    }


async def test_submit_timeout_is_not_retried(client, handler):
    handler.side_effect = httpx.ReadTimeout("response lost")
    with pytest.raises(httpx.ReadTimeout):
        await submit(client, ["ref"])
    handler.assert_called_once()


async def test_poll_http_error_is_not_retried(client, handler):
    handler.return_value = httpx.Response(503)
    with pytest.raises(httpx.HTTPStatusError):
        await qwen.poll_portrait(client, HOST, "key", "task")
    handler.assert_called_once()


@pytest.fixture
def destination(tmp_path):
    path = tmp_path / "portrait.png"
    path.write_bytes(b"original")
    return path


@pytest.fixture
def png():
    stream = BytesIO()
    Image.new("RGB", (100, 100), "green").save(stream, "PNG")
    return stream.getvalue()


def assert_preserved(path):
    assert path.read_bytes() == b"original"
    assert list(path.parent.iterdir()) == [path]


async def test_download_connection_error_is_not_retried(client, handler, destination):
    handler.side_effect = httpx.ConnectError("offline")
    with pytest.raises(httpx.ConnectError):
        await qwen.download_portrait_image(client, IMAGE_URL, destination)
    handler.assert_called_once()
    assert_preserved(destination)


async def test_download_replaces_atomically(client, handler, destination, png, monkeypatch):
    handler.return_value = httpx.Response(200, content=png)
    replace = qwen.os.replace

    def publish(source, target):
        assert target == destination and target.read_bytes() == b"original"
        assert source != target and source.parent == target.parent
        assert source.read_bytes() == png
        replace(source, target)

    spy = Mock(side_effect=publish)
    monkeypatch.setattr(qwen.os, "replace", spy)
    assert await qwen.download_portrait_image(client, IMAGE_URL, destination) == destination
    spy.assert_called_once()
    request = handler.call_args.args[0]
    assert request.method == "GET" and request.url == IMAGE_URL
    assert destination.read_bytes() == png
    assert list(destination.parent.iterdir()) == [destination]


async def test_download_rejects_truncated_png(client, handler, destination, png, monkeypatch):
    handler.return_value = httpx.Response(200, content=png[:60])
    replace = Mock()
    monkeypatch.setattr(qwen.os, "replace", replace)
    with pytest.raises(OSError):
        await qwen.download_portrait_image(client, IMAGE_URL, destination)
    replace.assert_not_called()
    assert_preserved(destination)


@pytest.mark.parametrize("stage", ["create", "write", "replace"])
async def test_download_disk_failure_cleans_up(client, handler, destination, png, monkeypatch, stage):
    handler.return_value = httpx.Response(200, content=png)
    fail = Mock(side_effect=OSError("disk error"))
    if stage == "write":
        fdopen = qwen.os.fdopen

        def broken_writer(fd, mode):
            stream = fdopen(fd, mode)
            stream.write = fail
            return stream

        monkeypatch.setattr(qwen.os, "fdopen", broken_writer)
    elif stage == "create":
        monkeypatch.setattr(qwen.tempfile, "mkstemp", fail)
    else:
        monkeypatch.setattr(qwen.os, "replace", fail)
    with pytest.raises(OSError, match="disk error"):
        await qwen.download_portrait_image(client, IMAGE_URL, destination)
    assert_preserved(destination)
