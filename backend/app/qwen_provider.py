"""百炼 qwen-image-3.0 异步写真：预处理、计费、提交、轮询与下载。"""

import base64
import os
import tempfile
from pathlib import Path

import httpx
from PIL import Image, ImageOps


def preprocess_reference_image(src_path: Path, dst_path: Path) -> tuple[Path, str]:
    """纠正方向并生成去除元数据、最大边 2048 的 JPEG 参考图。"""
    with Image.open(src_path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")

    width, height = image.size
    if max(width, height) > 10 * min(width, height):
        raise ValueError("INVALID_ASPECT_RATIO: 图片长短边比超过 10:1")

    image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
    image.info.clear()
    image.save(dst_path, format="JPEG", quality=90, subsampling=2, optimize=True)
    encoded = base64.b64encode(dst_path.read_bytes()).decode("ascii")
    return dst_path, f"data:image/jpeg;base64,{encoded}"


def estimate_portrait_microyuan(input_count: int, output_count: int) -> int:
    """使用整数微元估算本次写真费用。"""
    return 20_000 * input_count + 180_000 * output_count


async def submit_portrait(
    client: httpx.AsyncClient,
    api_host: str,
    api_key: str,
    model: str,
    ref_data_uris: list[str],
    prompt: str,
    negative_prompt: str,
    size: str,
    n: int,
    seed: int | None = None,
) -> dict:
    """提交一次异步任务；异常直接交由调用方处理，不重试提交。"""
    if not 1 <= len(ref_data_uris) <= 3:
        raise ValueError("参考图数量必须为 1~3 张")
    if not 1 <= n <= 6:
        raise ValueError("生成图片数量 n 必须为 1~6")

    parameters = {
        "size": size,
        "n": n,
        "negative_prompt": negative_prompt,
        "prompt_extend": True,
    }
    if seed is not None:
        parameters["seed"] = seed

    response = await client.post(
        f"{api_host.rstrip('/')}/api/v1/services/aigc/image-generation/generation",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-DashScope-Async": "enable",
        },
        json={
            "model": model,
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [{"image": uri} for uri in ref_data_uris]
                        + [{"text": prompt}],
                    }
                ],
            },
            "parameters": parameters,
        },
    )
    response.raise_for_status()
    raw = response.json()
    return {
        "task_id": raw["output"]["task_id"],
        "request_id": raw.get("request_id"),
        "raw": raw,
    }


async def poll_portrait(
    client: httpx.AsyncClient, api_host: str, api_key: str, task_id: str
) -> dict:
    """查询一次任务状态，保留百炼原始响应和用量。"""
    response = await client.get(
        f"{api_host.rstrip('/')}/api/v1/tasks/{task_id}",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    response.raise_for_status()
    raw = response.json()
    output = raw["output"]
    image_urls = [
        content["image"]
        for choice in output.get("choices", [])
        for content in choice["message"]["content"]
        if "image" in content
    ]
    image_urls.extend(
        result["url"] for result in output.get("results", []) if "url" in result
    )
    error = ": ".join(output[key] for key in ("code", "message") if key in output)
    return {
        "status": output["task_status"],
        "image_urls": image_urls,
        "usage": raw.get("usage", {}),
        "error": error or None,
        "raw": raw,
    }


async def download_portrait_image(
    client: httpx.AsyncClient, url: str, dst_path: Path
) -> Path:
    """验证下载图片后原子落盘；失败时清理临时文件并保留原文件。"""
    response = await client.get(url)
    response.raise_for_status()
    descriptor, name = tempfile.mkstemp(
        dir=dst_path.parent, prefix=f".{dst_path.name}.", suffix=".tmp"
    )
    temporary_path = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as temporary:
            temporary.write(response.content)
        with Image.open(temporary_path) as image:
            image.load()
        os.replace(temporary_path, dst_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return dst_path
