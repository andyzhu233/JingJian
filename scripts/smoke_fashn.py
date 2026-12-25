"""One real CUDA/BF16 tops inference; run from any working directory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from importlib.metadata import version

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/m0/fashn_out"
OUT.mkdir(parents=True, exist_ok=True)
os.environ["HF_HOME"] = str(ROOT / "models/fashn-vton/hf-cache")
os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
os.environ["MPLCONFIGDIR"] = str(OUT / "matplotlib")

import torch
import onnxruntime as ort
from PIL import Image, ImageOps
from fashn_vton import TryOnPipeline

ort.preload_dlls()
smi = ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"]
report = dict(python=sys.version, executable=sys.executable, torch=torch.__version__,
              cuda=torch.version.cuda, ort=ort.__version__, fashn=version("fashn-vton"))
report["before"] = dict(at_epoch=time.time(), torch_bytes=torch.cuda.memory_allocated(), nvidia_smi_mib=subprocess.check_output(smi, text=True).strip())
print(json.dumps(report, ensure_ascii=False), flush=True)
t = time.perf_counter()
pipe = TryOnPipeline(weights_dir=str(ROOT / "models/fashn-vton"), device="cuda")
torch.cuda.synchronize()
report["load_seconds"] = time.perf_counter() - t
pose = pipe.pose_model.pose_estimation
report["providers"] = dict(detector=pose.session_det.get_providers(), pose=pose.session_pose.get_providers())
report["dtype"] = str(next(pipe.tryon_model.parameters()).dtype)
assert report["dtype"] == "torch.bfloat16"
assert all(p[0] == "CUDAExecutionProvider" for p in report["providers"].values())
report["loaded"] = dict(at_epoch=time.time(), torch_bytes=torch.cuda.memory_allocated(), nvidia_smi_mib=subprocess.check_output(smi, text=True).strip())
print(json.dumps(report, ensure_ascii=False), flush=True)
person = ImageOps.exif_transpose(Image.open(ROOT / "data/m0/inputs/person.jpg")).convert("RGB")
garment = Image.open(ROOT / "data/m0/inputs/garment.jpg").convert("RGB")
torch.cuda.reset_peak_memory_stats()
report["inference_started_epoch"] = time.time()
t = time.perf_counter()
result = pipe(person_image=person, garment_image=garment, category="tops", garment_photo_type="model", num_samples=1, num_timesteps=30, seed=42)
torch.cuda.synchronize()
report["inference_seconds"] = time.perf_counter() - t
report["inference_finished_epoch"] = time.time()
report["inference"] = dict(torch_peak_bytes=torch.cuda.max_memory_allocated(), torch_bytes=torch.cuda.memory_allocated(), nvidia_smi_mib=subprocess.check_output(smi, text=True).strip())
result.images[0].save(OUT / "tops.png")
report["output"] = dict(path=str(OUT / "tops.png"), size=result.images[0].size)
(OUT / "metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
