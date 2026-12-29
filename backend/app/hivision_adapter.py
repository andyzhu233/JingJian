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


def _matte_person(ctx):
    """Upsample the model's opacity map continuously, before Hivision crops it."""
    image = ctx.processing_image
    height, width = image.shape[:2]
    tensor, _, _ = human_matting.read_modnet_image(image)
    session = _MATTING_SESSION
    matte = session.run(None, {session.get_inputs()[0].name: tensor})[0].squeeze()
    alpha = np.clip(np.rint(matte * 255), 0, 255).astype(np.uint8)
    method = cv2.INTER_LINEAR if max(height, width) > max(alpha.shape) else cv2.INTER_AREA
    alpha = cv2.resize(alpha, (width, height), interpolation=method)
    ctx.processing_image = human_matting.hollow_out_fix(cv2.merge((*cv2.split(image), alpha)))
    ctx.matting_image = ctx.processing_image.copy()


def _smooth_outline(alpha: np.ndarray) -> np.ndarray:
    """Round small steps in the silhouette without filtering the portrait RGB."""
    h, w = alpha.shape
    scale = min(2.5, max(0.6, min(h, w) / 295))
    # Feather the hairline less than the jaw and shoulders. Keep the transition gradual.
    strength = np.clip((np.arange(h) / h - 0.33) / 0.16, 0, 1)
    soft = cv2.GaussianBlur(alpha, (0, 0), 0.55 * scale, borderType=cv2.BORDER_REPLICATE)
    broad = cv2.GaussianBlur(alpha, (0, 0), 1.65 * scale, borderType=cv2.BORDER_REPLICATE)
    # Restore edge contrast after smoothing. A lookup table bounds memory on large photos.
    curve = np.clip((np.arange(256) - 127.5) * 1.8 + 127.5, 0, 255).round().astype(np.uint8)
    contour = cv2.LUT(broad, curve)
    # Process bounded strips to keep temporary arrays small for custom dimensions.
    for y in range(0, h, 128):
        rows = slice(y, y + 128)
        weight = (strength[rows, None] * 0.87).astype(np.float32)
        soft[rows] = np.rint(soft[rows] * (1 - weight) + contour[rows] * weight)
    return soft


def _print_sheet(standard, dpi):
    width, height = standard.size
    w, h = round(1795 * dpi / 300), round(1205 * dpi / 300)
    positions, rotate = generate_layout_array(height, width, w, h)
    if positions:
        return Image.fromarray(generate_layout_image(
            np.asarray(standard), positions, rotate, width=width, height=height,
            LAYOUT_WIDTH=w, LAYOUT_HEIGHT=h,
        ))

    # The fixed margins can leave zero slots at low DPI or for custom sizes.
    # Fit a single copy with proportional margins, preserving the original file.
    sheet = Image.new("RGB", (w, h), "white")
    photo = standard.transpose(Image.Transpose.ROTATE_90) if height > width else standard.copy()
    photo.thumbnail((w - 2 * round(70 * dpi / 300), h - 2 * round(50 * dpi / 300)),
                    Image.Resampling.LANCZOS)
    sheet.paste(photo, ((w - photo.width) // 2, (h - photo.height) // 2))
    return sheet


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
    studio = params.get("studio")
    if studio:
        from .studio_bridge import compose
        standard = compose(person_path.read_bytes(), params)
    else:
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
                for name in ("pnet", "rnet", "onet"):
                    setattr(MTCNN, f"_MTCNN__{name.upper()}", str(_WEIGHTS / f"{name}.onnx"))
                face_detector.mtcnn = MTCNN()  # mtcnn-runtime 1.0.0 固定使用 CPU。
                # 证件照按半分辨率检测时，排除衣物纹理产生的微小人脸误检框。
                face_detector.mtcnn.detect = partial(face_detector.mtcnn.detect, min_face_size=40)
                _CREATOR = IDCreator()
                _CREATOR.matting_handler = _matte_person
                # 在抠图修补前检查人脸，避免无人脸图片先触发空轮廓错误。
                _CREATOR.before_all = face_detector.detect_face_mtcnn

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
            rgba = cv2.cvtColor(result.standard, cv2.COLOR_BGRA2RGBA)
            rgba[:, :, 3] = _smooth_outline(rgba[:, :, 3])
            transparent = Image.fromarray(rgba)

        standard = Image.new("RGB", (width, height), color)
        standard.paste(transparent, mask=transparent.getchannel("A"))
    images = [("standard", standard, "image/jpeg", "jpg")]
    if not studio and params.get("export_transparent", True):
        images.append(("transparent", transparent, "image/png", "png"))
    if params.get("generate_print_layout", False):
        images.append(("print_layout", _print_sheet(standard, dpi), "image/jpeg", "jpg"))

    encoded = []
    for kind, picture, mime_type, extension in images:
        if mime_type == "image/jpeg":
            for quality in range(95, 0, -1):
                buffer = BytesIO()
                # Avoid chroma bleed along saturated backgrounds on unrestricted exports.
                picture.save(
                    buffer, format="JPEG", quality=quality, optimize=True, dpi=(dpi, dpi),
                    subsampling=0 if max_file_kb is None else 2,
                )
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
