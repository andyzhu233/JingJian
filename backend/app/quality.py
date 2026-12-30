"""Local portrait checks. Never cache image bytes or facial features."""
import hashlib
import sys
from collections import OrderedDict
from io import BytesIO
from threading import Lock

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

from .api import problem
from .config import ROOT

MAX_BYTES = 10 * 1024**2
MIN_FOCUS = 35
_lock = Lock()
_scores = OrderedDict()


def check_person(data):
    if len(data) > MAX_BYTES:
        raise problem(413, "FILE_TOO_LARGE", "人物照片不能超过 10 MB")
    digest = hashlib.sha256(data).digest()
    with _lock:
        if digest in _scores:
            return _scores[digest]
        if str(ROOT) not in sys.path:
            sys.path.append(str(ROOT))
        from imaging import locate_face
        with Image.open(BytesIO(data)) as image:
            if min(image.size) < 600:
                raise problem(422, "LOW_RESOLUTION", "人物照宽高均需至少 600 像素，请上传原图")
            rgb = image.convert("RGB")
        try:
            face = locate_face(rgb)
        except ValueError as exc:
            raise problem(422, "FACE_COUNT", str(exc)) from exc
        except (OSError, cv2.error) as exc:
            raise problem(503, "FACE_MODEL", "人脸检测暂不可用，请检查 YuNet 模型") from exc
        x, y, w, h = face
        gray = np.asarray(rgb.crop((x, y, x+w, y+h)).convert("L"))
        patch = cv2.resize(gray, (192, 192), interpolation=cv2.INTER_AREA)
        score = float(cv2.Laplacian(patch, cv2.CV_64F).var())
        if score < MIN_FOCUS:
            raise problem(422, "BLURRY_FACE", "人脸区域较模糊，请重新对焦或上传清晰原图")
        result = dict(faces=1, focus=round(score, 1), width=rgb.width, height=rgb.height)
        _scores[digest] = result
        if len(_scores) > 128:
            _scores.popitem(last=False)
        return result


def label_portrait(path):
    """Add a visible disclosure to the output only, once even after a restart."""
    with Image.open(path) as src:
        if src.info.get("JingJian-AI") == "1":
            return
        image = src.convert("RGB")
        info = PngImagePlugin.PngInfo()
        for key, value in getattr(src, "text", {}).items():
            if key != "JingJian-AI":
                info.add_itxt(key, value)
    size = max(10, min(image.size) // 36)
    try:
        font = ImageFont.truetype("msyh.ttc", size)
        label = "AI 生成"
    except OSError:
        font = ImageFont.load_default(size=size)
        label = "AI generated"
    draw = ImageDraw.Draw(image, "RGBA")
    x, y = image.width - size, image.height - size
    box = draw.textbbox((x, y), label, font=font, anchor="rb")
    pad = size // 3
    draw.rounded_rectangle((box[0]-pad, box[1]-pad, box[2]+pad, box[3]+pad),
                           radius=pad, fill=(0, 0, 0, 150))
    draw.text((x, y), label, font=font, fill="white", anchor="rb")
    info.add_text("JingJian-AI", "1")
    temp = path.with_suffix(".label.tmp")
    image.save(temp, format="PNG", pnginfo=info)
    temp.replace(path)
