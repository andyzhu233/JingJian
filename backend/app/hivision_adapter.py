"""Hivision-MODNet + MTCNN CPU 证件照；缓存模型并串行使用共享 IDCreator。"""

import sys
from functools import partial
from io import BytesIO
from pathlib import Path
from threading import Lock

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageColor, ImageOps

_WEIGHTS = Path(__file__).resolve().parents[2] / "models/hivision"
sys.path.insert(0, str(_WEIGHTS / "source"))

from hivision import IDCreator
from hivision.creator import face_detector, human_matting
from hivision.creator.layout_calculator import (
    generate_layout_array,
    generate_layout_image,
)
from hivision.error import FaceError
from mtcnnruntime import MTCNN

_CREATOR: IDCreator | None = None
_MATTING_SESSION: ort.InferenceSession | None = None
_INFERENCE_LOCK = Lock()
_BACKGROUNDS = {"blue": "#438EDB", "white": "#FFFFFF", "red": "#FF0000"}


def run_id_photo(person_path: Path, output_dir: Path, params: dict) -> list[dict]:
    """生成标准 JPEG、可选透明 PNG 和六寸 JPEG；字节上限作用于每份 JPEG。

    六寸画布使用 Hivision 的 1795×1205（300 DPI）规格，随 DPI 等比调整。
    仅翻译已知人脸异常，其余加载、推理和文件异常直接传播。
    """
    global _CREATOR, _MATTING_SESSION

    width = params.get("width", 295)
    height = params.get("height", 413)
    dpi = params.get("dpi", 300)
    background = params.get("background", "#438EDB")
    color = ImageColor.getrgb(_BACKGROUNDS.get(background, background))
    max_file_kb = params.get("max_file_kb")
    with Image.open(person_path) as source:
        image = cv2.cvtColor(
            np.asarray(ImageOps.exif_transpose(source).convert("RGB")), cv2.COLOR_RGB2BGR
        )

    with _INFERENCE_LOCK:
        if _CREATOR is None:
            _MATTING_SESSION = ort.InferenceSession(
                str(_WEIGHTS / "hivision_modnet.onnx"),
                providers=["CPUExecutionProvider"],
            )
            human_matting.WEIGHTS["hivision_modnet"] = str(_WEIGHTS / "hivision_modnet.onnx")
            for name in ("pnet", "rnet", "onet"):
                setattr(MTCNN, f"_MTCNN__{name.upper()}", str(_WEIGHTS / f"{name}.onnx"))
            face_detector.mtcnn = MTCNN()  # mtcnn-runtime 1.0.0 固定使用 CPU。
            # 证件照按半分辨率检测时，排除衣物纹理产生的微小人脸误检框。
            face_detector.mtcnn.detect = partial(face_detector.mtcnn.detect, min_face_size=40)
            _CREATOR = IDCreator()
            # 在抠图修补前检查人脸，避免无人脸图片先触发空轮廓错误。
            _CREATOR.before_all = face_detector.detect_face_mtcnn

        # 上游会清空会话全局变量；保留强引用并重新挂回，不重新加载模型。
        human_matting.HIVISION_MODNET_SESS = _MATTING_SESSION
        try:
            result = _CREATOR(image, size=(height, width))
        except FaceError as exc:
            code = "FACE_NOT_FOUND" if exc.face_num == 0 else "MULTIPLE_FACES"
            raise ValueError(f"{code}: 需要恰好一张人脸，检测到 {exc.face_num} 张") from exc
        except ValueError as exc:
            # mtcnn-runtime 1.0.0 的零候选框会在 np.vstack([]) 处抛出此异常。
            if str(exc) == "need at least one array to concatenate":
                raise ValueError("FACE_NOT_FOUND: 未检测到人脸") from exc
            raise
        transparent = Image.fromarray(cv2.cvtColor(result.standard, cv2.COLOR_BGRA2RGBA))

    standard = Image.new("RGB", (width, height), color)
    standard.paste(transparent, mask=transparent.getchannel("A"))
    images = [("standard", standard, "image/jpeg", "jpg")]
    if params.get("export_transparent", True):
        images.append(("transparent", transparent, "image/png", "png"))
    if params.get("generate_print_layout", False):
        layout_width, layout_height = round(1795 * dpi / 300), round(1205 * dpi / 300)
        positions, rotate = generate_layout_array(height, width, layout_width, layout_height)
        layout = generate_layout_image(
            np.asarray(standard), positions, rotate, width=width, height=height,
            LAYOUT_WIDTH=layout_width, LAYOUT_HEIGHT=layout_height,
        )
        images.append(("print_layout", Image.fromarray(layout), "image/jpeg", "jpg"))

    encoded = []
    for kind, picture, mime_type, extension in images:
        if mime_type == "image/jpeg":
            for quality in range(95, 0, -1):
                buffer = BytesIO()
                picture.save(buffer, format="JPEG", quality=quality, optimize=True, dpi=(dpi, dpi))
                payload = buffer.getvalue()
                if max_file_kb is None or len(payload) <= max_file_kb * 1024:
                    break
            else:
                raise ValueError(
                    "MAX_FILE_KB_UNSATISFIABLE: 无法在指定文件大小限制内导出该规格证件照"
                )
        else:
            buffer = BytesIO()
            picture.save(buffer, format="PNG", dpi=(dpi, dpi))
            payload = buffer.getvalue()
        encoded.append(({
            "kind": kind, "path": output_dir / f"{kind}.{extension}",
            "mime_type": mime_type, "width": picture.width, "height": picture.height,
        }, payload))

    output_dir.mkdir(parents=True, exist_ok=True)
    for item, payload in encoded:
        item["path"].write_bytes(payload)
    return [item for item, _ in encoded]
