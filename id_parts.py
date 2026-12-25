"""Local MediaPipe Selfie Multiclass inference for ID portraits."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image


_MODEL = Path(__file__).resolve().parent / "models" / "selfie_multiclass_256x256.onnx"
_CHANNELS = {"hair": 1, "face": 3, "skin": 2, "clothes": 4, "other": 5}


@lru_cache(maxsize=1)
def _session():
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    return ort.InferenceSession(str(_MODEL), options, providers=["CPUExecutionProvider"])


def parse_parts(photo: Image.Image) -> dict[str, np.ndarray]:
    """Return float32 probability maps aligned to an upright RGB portrait."""
    # The source MediaPipe model specifies mean and standard deviation of 127.5.
    image = photo.resize((256, 256), Image.Resampling.BILINEAR)
    rgb = np.asarray(image, dtype=np.float32) / 127.5 - 1.0
    logits = _session().run(["Identity"], {"input_29": rgb[None]})[0][0]

    # Include background in the softmax before selecting the foreground classes.
    probabilities = np.exp(logits - logits.max(axis=-1, keepdims=True))
    probabilities /= probabilities.sum(axis=-1, keepdims=True)
    return {
        name: cv2.resize(probabilities[:, :, channel], photo.size, interpolation=cv2.INTER_LINEAR)
        for name, channel in _CHANNELS.items()
    }
