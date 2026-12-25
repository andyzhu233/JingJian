"""Run fashn and hivision stages with their respective virtual environments."""
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/m0/formal_id_out"
OUT.mkdir(parents=True, exist_ok=True)
stage = sys.argv[1]
report = dict(stage=stage, python=sys.version, executable=sys.executable)
if stage == "fashn":
    os.environ["HF_HOME"] = str(ROOT / "models/fashn-vton/hf-cache")
    os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
    os.environ["MPLCONFIGDIR"] = str(OUT / "matplotlib")
    import torch
    import onnxruntime as ort
    from PIL import Image, ImageOps
    from fashn_vton import TryOnPipeline
    ort.preload_dlls()
    started = time.perf_counter()
    pipe = TryOnPipeline(weights_dir=str(ROOT / "models/fashn-vton"), device="cuda")
    torch.cuda.synchronize()
    report.update(model_load_seconds=time.perf_counter() - started, dtype=str(next(pipe.tryon_model.parameters()).dtype))
    assert report["dtype"] == "torch.bfloat16"
    pose = pipe.pose_model.pose_estimation
    report["providers"] = [pose.session_det.get_providers(), pose.session_pose.get_providers()]
    person = ImageOps.exif_transpose(Image.open(ROOT / "data/m0/inputs/formal_person.jpg")).convert("RGB")
    suit = Image.open(ROOT / "data/m0/inputs/formal_suit.jpg").convert("RGB")
    torch.cuda.reset_peak_memory_stats()
    report["inference_started_epoch"] = time.time()
    started = time.perf_counter()
    result = pipe(person_image=person, garment_image=suit, category="tops", garment_photo_type="model", num_samples=1, num_timesteps=30, seed=42)
    torch.cuda.synchronize()
    report.update(inference_seconds=time.perf_counter() - started, torch_peak_bytes=torch.cuda.max_memory_allocated(), inference_finished_epoch=time.time())
    output = OUT / "step1_fashn.png"
    result.images[0].save(output)
    report["output"] = dict(path=str(output), pixels=result.images[0].size, bytes=output.stat().st_size)
else:
    import cv2
    import numpy as np
    import onnxruntime as ort
    from PIL import Image
    from mtcnnruntime import MTCNN
    weights = ROOT / "models/hivision"
    sys.path.insert(0, str(weights / "source"))
    from hivision import IDCreator
    from hivision.creator import face_detector, human_matting
    from hivision.utils import add_background
    started = time.perf_counter()
    human_matting.WEIGHTS["hivision_modnet"] = str(weights / "hivision_modnet.onnx")
    human_matting.HIVISION_MODNET_SESS = ort.InferenceSession(str(weights / "hivision_modnet.onnx"), providers=["CPUExecutionProvider"])
    for name in ("pnet", "rnet", "onet"):
        setattr(MTCNN, f"_MTCNN__{name.upper()}", str(weights / f"{name}.onnx"))
    face_detector.mtcnn = MTCNN()
    creator = IDCreator()
    report.update(model_load_seconds=time.perf_counter() - started, providers=human_matting.HIVISION_MODNET_SESS.get_providers())
    stage_one = OUT / "step1_fashn.png"
    image = cv2.imdecode(np.fromfile(stage_one, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Could not decode the first-stage PNG")
    started = time.perf_counter()
    result = creator(image, size=(413, 295))
    report["inference_seconds"] = time.perf_counter() - started
    report["outputs"] = []
    for color, bgr in (("blue", (219, 142, 67)), ("white", (255, 255, 255))):
        rgb = cv2.cvtColor(add_background(result.standard, bgr=bgr).astype(np.uint8), cv2.COLOR_BGR2RGB)
        output = OUT / f"step2_id_{color}_1inch.jpg"
        Image.fromarray(rgb).save(output, quality=95, dpi=(300, 300))
        report["outputs"].append(dict(path=str(output), pixels=[rgb.shape[1], rgb.shape[0]], bytes=output.stat().st_size))
    report["processing_and_export_seconds"] = time.perf_counter() - started
(OUT / f"{stage}_metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report, indent=2), flush=True)
# JJ-A04-v1 8f40fd463131e14b710e252113385c93e735b5ab a794cfd0b0d22c5a8d340835375faf6de9014afeb33dd3811f6d322db4a05ebd
