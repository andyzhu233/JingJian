"""写真 Provider 的离线测试；所有 HTTP 请求均由 MockTransport 接管。"""

import asyncio
import base64
import json
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image, UnidentifiedImageError

from backend.app import qwen_provider


def test_preprocess_corrects_orientation_and_strips_gps_exif(tmp_path):
    source_path = tmp_path / "source.jpg"
    destination = tmp_path / "reference.jpg"
    source = Image.new("RGB", (120, 60), "red")
    source.paste("blue", (60, 0, 120, 60))
    exif = Image.Exif()
    exif[274] = 6
    exif[271] = "Private camera"
    exif[34853] = {
        1: "N",
        2: (31.0, 12.0, 0.0),
        3: "E",
        4: (121.0, 30.0, 0.0),
    }
    source.save(source_path, exif=exif)

    with Image.open(source_path) as original:
        assert original.getexif()[274] == 6
        assert original.getexif().get_ifd(34853)[1] == "N"

    result, data_uri = qwen_provider.preprocess_reference_image(
        source_path, destination
    )

    assert result == destination
    assert data_uri.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(data_uri.split(",", 1)[1]) == destination.read_bytes()
    with Image.open(destination) as processed:
        assert processed.format == "JPEG"
        assert processed.mode == "RGB"
        assert processed.size == (60, 120)
        assert not processed.getexif()
        assert "exif" not in processed.info
        assert processed.getpixel((30, 20))[0] > 240
        assert processed.getpixel((30, 100))[2] > 240
    with Image.open(source_path) as original:
        assert original.getexif()[274] == 6
        assert original.getexif().get_ifd(34853)[1] == "N"


@pytest.mark.parametrize("mode", ["RGBA", "L", "P"])
def test_preprocess_converts_to_rgb(tmp_path, mode):
    source_path = tmp_path / "source.png"
    destination = tmp_path / "reference.jpg"
    Image.new(mode, (100, 60)).save(source_path)

    qwen_provider.preprocess_reference_image(source_path, destination)

    with Image.open(destination) as processed:
        assert processed.mode == "RGB"
        assert processed.size == (100, 60)


@pytest.mark.parametrize("size", [(9000, 900), (900, 9000), (2400, 2400)])
def test_preprocess_limits_dimensions_and_file_size(tmp_path, size):
    source_path = tmp_path / "large.png"
    destination = tmp_path / "reference.jpg"
    Image.effect_noise(size, 100).save(source_path)

    qwen_provider.preprocess_reference_image(source_path, destination)

    with Image.open(destination) as processed:
        assert max(processed.size) == 2048
        assert processed.width <= 8000
        assert processed.height <= 8000
        assert processed.width / processed.height == pytest.approx(
            size[0] / size[1], rel=0.01
        )
    assert destination.stat().st_size <= 10 * 1024 * 1024


@pytest.mark.parametrize("size", [(101, 10), (10, 101)])
def test_preprocess_rejects_aspect_ratio_above_ten(tmp_path, size):
    source_path = tmp_path / "wide.png"
    destination = tmp_path / "reference.jpg"
    Image.new("RGB", size).save(source_path)

    with pytest.raises(ValueError) as error:
        qwen_provider.preprocess_reference_image(source_path, destination)

    assert str(error.value) == "INVALID_ASPECT_RATIO: 图片长短边比超过 10:1"
    assert not destination.exists()


@pytest.mark.parametrize(
    ("input_count", "output_count", "expected"),
    [(1, 1, 200_000), (3, 6, 1_140_000), (0, 0, 0), (2, 3, 580_000)],
)
def test_estimate_portrait_microyuan(input_count, output_count, expected):
    result = qwen_provider.estimate_portrait_microyuan(input_count, output_count)

    assert result == expected
    assert type(result) is int


@pytest.mark.parametrize("reference_count", [1, 2, 3])
@pytest.mark.parametrize("seed", [None, 0, 42])
@pytest.mark.parametrize("n", [1, 6])
def test_submit_headers_body_and_response(reference_count, seed, n):
    references = [
        f"data:image/jpeg;base64,reference-{index}" for index in range(reference_count)
    ]
    raw = {"output": {"task_id": "task-123"}, "request_id": "request-456"}
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "POST"
        assert str(request.url) == (
            "https://bailian.test/api/v1/services/aigc/image-generation/generation"
        )
        assert request.headers["Authorization"] == "Bearer test-key"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["X-DashScope-Async"] == "enable"
        parameters = {
            "size": "1024*1536",
            "n": n,
            "negative_prompt": "模糊，低质量",
            "prompt_extend": True,
        }
        if seed is not None:
            parameters["seed"] = seed
        body = json.loads(request.content)
        assert body == {
            "model": "qwen-image-3.0",
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [{"image": uri} for uri in references]
                        + [{"text": "自然光人像写真"}],
                    }
                ]
            },
            "parameters": parameters,
        }
        assert "b64_json" not in request.content.decode()
        return httpx.Response(200, json=raw)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await qwen_provider.submit_portrait(
                client,
                "https://bailian.test///",
                "test-key",
                "qwen-image-3.0",
                references,
                "自然光人像写真",
                "模糊，低质量",
                "1024*1536",
                n,
                seed,
            )

    assert asyncio.run(scenario()) == {
        "task_id": "task-123",
        "request_id": "request-456",
        "raw": raw,
    }
    assert len(requests) == 1


def test_submit_allows_missing_request_id():
    raw = {"output": {"task_id": "task-123"}}

    async def scenario():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=raw))
        async with httpx.AsyncClient(transport=transport) as client:
            return await qwen_provider.submit_portrait(
                client,
                "https://bailian.test",
                "key",
                "qwen-image-3.0",
                ["data:image/jpeg;base64,ref"],
                "写真",
                "模糊",
                "1024*1536",
                1,
            )

    assert asyncio.run(scenario()) == {
        "task_id": "task-123",
        "request_id": None,
        "raw": raw,
    }


@pytest.mark.parametrize("reference_count", [0, 4])
def test_submit_rejects_reference_count_before_http(reference_count):
    def handler(request):
        pytest.fail("Invalid reference count must not issue an HTTP request")

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await qwen_provider.submit_portrait(
                client,
                "https://bailian.test",
                "key",
                "qwen-image-3.0",
                ["data:image/jpeg;base64,ref"] * reference_count,
                "写真",
                "模糊",
                "1024*1536",
                1,
            )

    with pytest.raises(ValueError, match="参考图数量"):
        asyncio.run(scenario())


@pytest.mark.parametrize("n", [0, 7])
def test_submit_rejects_output_count_before_http(n):
    def handler(request):
        pytest.fail("Invalid output count must not issue an HTTP request")

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await qwen_provider.submit_portrait(
                client,
                "https://bailian.test",
                "key",
                "qwen-image-3.0",
                ["data:image/jpeg;base64,ref"],
                "写真",
                "模糊",
                "1024*1536",
                n,
            )

    with pytest.raises(ValueError, match="生成图片数量"):
        asyncio.run(scenario())


@pytest.mark.parametrize("result_format", ["choices", "results", "both"])
def test_poll_pending_then_succeeded_with_urls_and_usage(result_format):
    output = {"task_status": "SUCCEEDED"}
    expected_urls = []
    if result_format in ("choices", "both"):
        output["choices"] = [
            {
                "message": {
                    "role": "assistant",
                    "content": [
                        {"text": "Generated portraits"},
                        {"image": "https://images.test/one.png"},
                        {"image": "https://images.test/two.png"},
                    ],
                }
            },
            {"message": {"content": [{"image": "https://images.test/three.png"}]}},
        ]
        expected_urls.extend(
            f"https://images.test/{name}.png" for name in ("one", "two", "three")
        )
    if result_format in ("results", "both"):
        output["results"] = [
            {"url": "https://images.test/four.png"},
            {"url": "https://images.test/five.png"},
            {"code": "ImageFailed", "message": "An individual image failed"},
        ]
        expected_urls.extend(
            f"https://images.test/{name}.png" for name in ("four", "five")
        )
    pending = {"output": {"task_status": "PENDING"}}
    succeeded = {
        "output": output,
        "usage": {"input_image_count": 3, "output_image_count": 6},
    }
    responses = iter([pending, succeeded])
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET"
        assert str(request.url) == "https://bailian.test/api/v1/tasks/task-123"
        assert request.headers["Authorization"] == "Bearer test-key"
        return httpx.Response(200, json=next(responses))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return [
                await qwen_provider.poll_portrait(
                    client, "https://bailian.test/", "test-key", "task-123"
                )
                for _ in range(2)
            ]

    assert asyncio.run(scenario()) == [
        {
            "status": "PENDING",
            "image_urls": [],
            "usage": {},
            "error": None,
            "raw": pending,
        },
        {
            "status": "SUCCEEDED",
            "image_urls": expected_urls,
            "usage": succeeded["usage"],
            "error": None,
            "raw": succeeded,
        },
    ]
    assert len(requests) == 2


@pytest.mark.parametrize("status", ["RUNNING", "CANCELED", "UNKNOWN"])
def test_poll_preserves_other_task_statuses(status):
    raw = {"output": {"task_status": status}}

    async def scenario():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=raw))
        async with httpx.AsyncClient(transport=transport) as client:
            return await qwen_provider.poll_portrait(
                client, "https://bailian.test", "key", "task-123"
            )

    assert asyncio.run(scenario()) == {
        "status": status,
        "image_urls": [],
        "usage": {},
        "error": None,
        "raw": raw,
    }


@pytest.mark.parametrize(
    ("details", "expected_error"),
    [
        (
            {"code": "DataInspectionFailed", "message": "图片审核失败"},
            "DataInspectionFailed: 图片审核失败",
        ),
        ({"message": "Generation failed"}, "Generation failed"),
        ({"code": "InternalError"}, "InternalError"),
    ],
)
def test_poll_failed_extracts_error(details, expected_error):
    raw = {"output": {"task_status": "FAILED", **details}}

    async def scenario():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=raw))
        async with httpx.AsyncClient(transport=transport) as client:
            return await qwen_provider.poll_portrait(
                client, "https://bailian.test", "key", "task-123"
            )

    assert asyncio.run(scenario()) == {
        "status": "FAILED",
        "image_urls": [],
        "usage": {},
        "error": expected_error,
        "raw": raw,
    }


@pytest.mark.parametrize("operation", ["submit", "poll", "download"])
@pytest.mark.parametrize("failure", ["http", "transport"])
def test_network_failures_propagate_without_retry(tmp_path, operation, failure):
    requests = []
    destination = tmp_path / "portrait.png"
    destination.write_bytes(b"original image")

    def handler(request):
        requests.append(request)
        if failure == "transport":
            raise httpx.ConnectError("Mock connection failure", request=request)
        return httpx.Response(503, json={"message": "Mock unavailable"})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            if operation == "submit":
                await qwen_provider.submit_portrait(
                    client,
                    "https://bailian.test",
                    "key",
                    "qwen-image-3.0",
                    ["data:image/jpeg;base64,ref"],
                    "写真",
                    "模糊",
                    "1024*1536",
                    1,
                )
            elif operation == "poll":
                await qwen_provider.poll_portrait(
                    client, "https://bailian.test", "key", "task-123"
                )
            else:
                await qwen_provider.download_portrait_image(
                    client, "https://images.test/portrait.png", destination
                )

    error_type = httpx.ConnectError if failure == "transport" else httpx.HTTPStatusError
    with pytest.raises(error_type):
        asyncio.run(scenario())

    assert len(requests) == 1
    assert destination.read_bytes() == b"original image"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("failure", ["create", "write"])
def test_download_temporary_file_failures_propagate(tmp_path, monkeypatch, failure):
    destination = tmp_path / "portrait.png"
    destination.write_bytes(b"original image")

    def fail_create(**kwargs):
        raise PermissionError("Mock temporary creation failure")

    def fail_write(content):
        raise OSError("Mock temporary write failure")

    fdopen = qwen_provider.os.fdopen

    def open_with_failed_write(descriptor, mode):
        stream = fdopen(descriptor, mode)
        monkeypatch.setattr(stream, "write", fail_write)
        return stream

    if failure == "create":
        monkeypatch.setattr(qwen_provider.tempfile, "mkstemp", fail_create)
        expected_error = PermissionError
    else:
        monkeypatch.setattr(qwen_provider.os, "fdopen", open_with_failed_write)
        expected_error = OSError

    async def scenario():
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"mock downloaded bytes")
        )
        async with httpx.AsyncClient(transport=transport) as client:
            await qwen_provider.download_portrait_image(
                client, "https://images.test/portrait.png", destination
            )

    with pytest.raises(expected_error, match="Mock temporary"):
        asyncio.run(scenario())

    assert destination.read_bytes() == b"original image"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("destination_exists", [False, True])
def test_download_validates_image_and_replaces_atomically(
    tmp_path, monkeypatch, destination_exists
):
    encoded = BytesIO()
    Image.new("RGB", (20, 30), "green").save(encoded, format="PNG")
    image_bytes = encoded.getvalue()
    destination = tmp_path / "portrait.png"
    if destination_exists:
        destination.write_bytes(b"old image")
    replace = qwen_provider.os.replace
    replacements = []

    def inspect_replace(source, target):
        source = Path(source)
        replacements.append(source)
        assert source.parent == destination.parent
        assert source != destination
        assert target == destination
        assert source.read_bytes() == image_bytes
        if destination_exists:
            assert destination.read_bytes() == b"old image"
        else:
            assert not destination.exists()
        with Image.open(source) as image:
            image.load()
            assert image.size == (20, 30)
        replace(source, target)

    monkeypatch.setattr(qwen_provider.os, "replace", inspect_replace)

    def handler(request):
        assert request.method == "GET"
        assert str(request.url) == "https://images.test/portrait.png"
        return httpx.Response(200, content=image_bytes)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await qwen_provider.download_portrait_image(
                client, "https://images.test/portrait.png", destination
            )

    assert asyncio.run(scenario()) == destination
    assert destination.read_bytes() == image_bytes
    assert len(replacements) == 1
    assert not replacements[0].exists()
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("failure", ["invalid_image", "truncated_image", "replace"])
def test_download_failure_cleans_temporary_file_and_preserves_destination(
    tmp_path, monkeypatch, failure
):
    destination = tmp_path / "portrait.png"
    destination.write_bytes(b"original image")
    encoded = BytesIO()
    Image.new("RGB", (100, 100), "green").save(encoded, format="PNG")
    image_bytes = encoded.getvalue()
    if failure == "invalid_image":
        image_bytes = b"not an image"
        expected_error = UnidentifiedImageError
    elif failure == "truncated_image":
        image_bytes = image_bytes[:60]
        expected_error = OSError
    else:
        expected_error = PermissionError

    def replace(source, target):
        assert failure == "replace", "Corrupt image must fail before replacement"
        assert Path(source).parent == destination.parent
        raise PermissionError("Mock replacement failure")

    monkeypatch.setattr(qwen_provider.os, "replace", replace)

    async def scenario():
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, content=image_bytes)
        )
        async with httpx.AsyncClient(transport=transport) as client:
            await qwen_provider.download_portrait_image(
                client, "https://images.test/portrait.png", destination
            )

    with pytest.raises(expected_error):
        asyncio.run(scenario())

    assert destination.read_bytes() == b"original image"
    assert list(tmp_path.iterdir()) == [destination]
