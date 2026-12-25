"""Lazy, cached CUDA/BF16 FASHN inference without database access."""

import os
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
WEIGHTS = ROOT / "models/fashn-vton"
pipeline = None
load_lock = Lock()


@contextmanager
def sampling_progress(model, report):
    """The pinned FASHN sampler calls forward_for_cfg once per Euler step.
    The worker owns a single inference thread. Restore the model even on failure.
    """
    if not report:
        yield
        return
    import torch

    original = model.forward_for_cfg
    completed = 0

    def counted(*args, **kwargs):
        nonlocal completed
        result = original(*args, **kwargs)
        torch.cuda.synchronize()
        completed += 1
        report(completed)
        return result

    model.forward_for_cfg = counted
    try:
        yield
    finally:
        model.forward_for_cfg = original


def run_tryon(
    person_path: Path,
    garment_path: Path,
    output_path: Path,
    category: str = "tops",
    garment_photo_type: str = "flat-lay",
    num_timesteps: int = 30,
    seed: int = 42,
    progress=None,
) -> dict:
    global pipeline
    with load_lock:
        if pipeline is None:
            os.environ["HF_HOME"] = str(WEIGHTS / "hf-cache")
            os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
            os.environ["MPLCONFIGDIR"] = str(WEIGHTS / "matplotlib")
            import torch
            import onnxruntime as ort
            from fashn_vton import TryOnPipeline

            ort.preload_dlls()
            loaded = TryOnPipeline(weights_dir=str(WEIGHTS), device="cuda")
            if next(loaded.tryon_model.parameters()).dtype != torch.bfloat16:
                raise RuntimeError("FASHN requires a BF16 model on CUDA")
            pose = loaded.pose_model.pose_estimation
            sessions = (pose.session_det, pose.session_pose)
            if any(s.get_providers()[0] != "CUDAExecutionProvider" for s in sessions):
                raise RuntimeError("DWPose requires CUDAExecutionProvider")
            pipeline = loaded

    import torch
    from PIL import Image, ImageOps

    with Image.open(person_path) as image:
        person = ImageOps.exif_transpose(image).convert("RGB")
    with Image.open(garment_path) as image:
        garment = ImageOps.exif_transpose(image).convert("RGB")
    torch.cuda.synchronize()
    started = perf_counter()
    with sampling_progress(pipeline.tryon_model if progress else None, progress):
        result = pipeline(
            person_image=person,
            garment_image=garment,
            category=category,
            garment_photo_type=garment_photo_type,
            num_samples=1,
            num_timesteps=num_timesteps,
            seed=seed,
        )
    torch.cuda.synchronize()
    elapsed = perf_counter() - started
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.stem}.{uuid4().hex}.png")
    result.images[0].save(temporary)
    os.replace(temporary, output_path)
    return {
        "model": "fashn-vton-1.5",
        "device": "cuda",
        "dtype": "torch.bfloat16",
        "category": category,
        "garment_photo_type": garment_photo_type,
        "num_timesteps": num_timesteps,
        "seed": seed,
        "inference_seconds": elapsed,
        "output_path": str(output_path),
    }
