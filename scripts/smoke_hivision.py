"""Run with backend/.venv/Scripts/python.exe -B scripts/smoke_hivision.py."""

import json
import sys
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
WEIGHTS = ROOT / "models/hivision"
sys.path.insert(0, str(WEIGHTS / "source"))
from hivision import IDCreator
from hivision.creator import face_detector, human_matting
from hivision.utils import add_background
from mtcnnruntime import MTCNN

person = ROOT / "data/m0/inputs/person.jpg"
image = cv2.imdecode(np.fromfile(person, dtype=np.uint8), cv2.IMREAD_COLOR)
if image is None:
    raise ValueError("Could not decode person.jpg")
started = perf_counter()
human_matting.WEIGHTS["hivision_modnet"] = str(WEIGHTS / "hivision_modnet.onnx")
human_matting.HIVISION_MODNET_SESS = ort.InferenceSession(
    str(WEIGHTS / "hivision_modnet.onnx"), providers=["CPUExecutionProvider"]
)
providers = human_matting.HIVISION_MODNET_SESS.get_providers()
for name in ("pnet", "rnet", "onet"):
    setattr(MTCNN, f"_MTCNN__{name.upper()}", str(WEIGHTS / f"{name}.onnx"))
face_detector.mtcnn = MTCNN()
creator = IDCreator()
load_seconds = perf_counter() - started
started = perf_counter()
result = creator(image, size=(413, 295))
blue = add_background(result.standard, bgr=(219, 142, 67)).astype(np.uint8)
inference_seconds = perf_counter() - started
output = ROOT / "data/m0/hivision_out/id_blue_1inch.jpg"
output.parent.mkdir(parents=True, exist_ok=True)
Image.fromarray(cv2.cvtColor(blue, cv2.COLOR_BGR2RGB)).save(output, quality=95, dpi=(300, 300))
print(json.dumps({
    "python": sys.version, "providers": providers,
    "versions": {name: version(name) for name in ("numpy", "opencv-python", "onnxruntime", "mtcnn-runtime", "Pillow")},
    "model_load_seconds": load_seconds, "inference_seconds": inference_seconds,
    "output": str(output), "pixels": [blue.shape[1], blue.shape[0]], "bytes": output.stat().st_size,
}, indent=2))
# JJ-A04-v1 6ccf7f8dd970fb623d63a9e5c078caa9772db9a5 4586e716ab75d5b4c7a6b3bc1a80694b5b29aeffbe8f930442870be694cc63f7
