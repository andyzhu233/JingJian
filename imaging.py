from pathlib import Path
from functools import lru_cache
from io import BytesIO
from threading import Lock
import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps, ImageDraw
from id_layout import compose
from id_light import correct_lighting
from id_pose import analyze_pose

MODELS = Path(__file__).resolve().parent / "models"
cv2.setNumThreads(2)
DETECTION_LOCK = Lock()

class FaceBox(list):
    """Keep the four box coordinates usable by studio mode alongside YuNet landmarks."""
    def __init__(self, bounds, landmarks):
        super().__init__(bounds)
        self.landmarks = landmarks

class FaceNotFound(ValueError):
    """Distinguish no detection from multiple people or an invalid photo."""

@lru_cache(1)
def face_detector():
    model = np.frombuffer((MODELS/"yunet.onnx").read_bytes(),dtype=np.uint8)
    return cv2.FaceDetectorYN.create("onnx",model,np.array([],dtype=np.uint8),(320,320),.86,.3,20)

def load_photo(data, *, retry_dark=False):
    with Image.open(BytesIO(data)) as raw:
        if raw.format not in ("JPEG","PNG","WEBP") or max(raw.size)>8000 or raw.width*raw.height>24000000:
            raise ValueError("请选择 2400 万像素以内的 JPG、PNG 或 WebP。")
        photo = ImageOps.exif_transpose(raw).convert("RGB")
    photo.thumbnail((1280,1280), Image.Resampling.LANCZOS)
    try:
        return photo,locate_face(photo)
    except FaceNotFound:
        if not retry_dark:
            raise
        # Try the detector once on a lighter copy of a very dim frame. Keep
        # the original for all subsequent steps, including exposure metering.
        thumbnail = photo.resize((64, 64), Image.Resampling.BILINEAR).convert("L")
        if np.percentile(np.asarray(thumbnail), 90) > 80:
            raise
        curve = np.rint(255 * np.sqrt(np.arange(256) / 255)).astype(np.uint8)
        lifted = cv2.LUT(np.asarray(photo), curve)
        try:
            return photo,locate_face(Image.fromarray(lifted))
        except FaceNotFound:
            raise ValueError("画面过暗，无法定位人脸。请面向光源，确保双眼清晰后重拍。") from None

def locate_face(photo):
    scale=min(1,960/max(photo.size))
    reduced=photo.resize(tuple(round(n*scale) for n in photo.size)) if scale<1 else photo
    pixels=cv2.cvtColor(np.asarray(reduced),cv2.COLOR_RGB2BGR)
    with DETECTION_LOCK:
        net=face_detector()
        net.setInputSize(reduced.size)
        _,regions=net.detect(pixels)
    faces=[] if regions is None else [box for box in regions if min(box[2],box[3])>=34]
    if not faces:
        raise FaceNotFound("未能定位人脸，请正对镜头重拍，或裁出清晰的头肩区域后再试。")
    if len(faces)>1:
        raise ValueError("检测到多张人脸，请先裁出要制作的那个人。")
    x,y,w,h=(float(n)/scale for n in faces[0][:4])
    x0,y0=max(0,round(x)),max(0,round(y))
    bounds=[x0,y0,min(photo.width,round(x+w))-x0,min(photo.height,round(y+h))-y0]
    landmarks=faces[0][4:14].reshape(5,2).astype(np.float32)/scale
    return FaceBox(bounds,landmarks)

@lru_cache(1)
def matting():
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = 2
    settings.inter_op_num_threads = 1
    settings.log_severity_level = 3
    model_path = MODELS / "rvm_mobilenetv3_fp32.onnx"
    return ort.InferenceSession(str(model_path), settings, providers=["CPUExecutionProvider"])

def cutout(photo):
    pixels = np.asarray(photo, dtype=np.float32) / 255
    # Start each still image with empty recurrent state, independent of other jobs.
    initial_state = np.zeros((1, 1, 1, 1), dtype=np.float32)
    inputs = {
        "src": np.ascontiguousarray(pixels.transpose(2, 0, 1)[None]),
        "r1i": initial_state,
        "r2i": initial_state,
        "r3i": initial_state,
        "r4i": initial_state,
        "downsample_ratio": np.array([min(512 / max(photo.size), 1)], dtype=np.float32),
    }
    foreground, alpha = matting().run(["fgr", "pha"], inputs)
    alpha = alpha[0, 0]
    if alpha.max() < 0.5:
        raise ValueError("抠图失败，请试一张背景简单的正面照片。")
    foreground = np.rint(np.clip(foreground[0].transpose(1, 2, 0), 0, 1) * 255).astype(np.uint8)
    mask = np.rint(np.clip(alpha, 0, 1) * 255).astype(np.uint8)
    return Image.fromarray(foreground), Image.fromarray(mask)

def id_photo(photo,face,opt):
    pose = analyze_pose(photo,face)
    _,mask = cutout(photo)
    corrected, warning = photo, None
    strength = opt.get("lighting_strength", 100)
    if opt.get("lighting", "auto") == "auto" and strength:
        corrected, warning = correct_lighting(photo, mask, pose, face[3], strength)
    result = compose(corrected, mask, pose, face[3], opt, parts_source=photo)
    if warning:
        result.info["framing_warning"] = result.info.get("framing_warning", "") + warning
    return result

def lighting_preview(data):
    """Return three matched face crops for interactive fill-light preview."""
    photo, face = load_photo(data, retry_dark=True)
    pose = analyze_pose(photo, face)
    _, mask = cutout(photo)
    size = 320
    matrix = cv2.getRotationMatrix2D(pose.eyes, pose.angle, size / (face[3] * 1.42))
    matrix[:, 2] += np.subtract((size * .5, size * .42), pose.eyes)
    crops = []
    for strength in (0, 100, 200):
        corrected, _ = correct_lighting(photo, mask, pose, face[3], strength)
        crops.append(cv2.warpAffine(np.asarray(corrected), matrix, (size, size),
                                    flags=cv2.INTER_LINEAR, borderValue=(237, 242, 243)))
    stream = BytesIO()
    Image.fromarray(np.hstack(crops)).save(stream, format="PNG", compress_level=2)
    return stream.getvalue()

@lru_cache(3)
def style_model(key):
    opts=ort.SessionOptions()
    opts.log_severity_level=3
    opts.intra_op_num_threads=3
    return ort.InferenceSession((MODELS/(key+".onnx")).read_bytes(),opts,providers=["CPUExecutionProvider"])

def portrait(photo,key):
    model=style_model(key)
    inp=model.get_inputs()[0]
    h,w=inp.shape[-2:]
    h=h if isinstance(h,int) else 512
    w=w if isinstance(w,int) else 512
    boxed=ImageOps.pad(photo,(w,h),method=Image.Resampling.LANCZOS)
    tensor=np.asarray(boxed,dtype=np.float32).transpose(2,0,1)[None]
    pred=model.run(None,{inp.name:tensor})[0][0].transpose(1,2,0)
    out=Image.fromarray(np.clip(pred,0,255).astype("uint8"))
    ratio=min(w/photo.width,h/photo.height)
    rw,rh=round(photo.width*ratio),round(photo.height*ratio)
    x,y=(w-rw)//2,(h-rh)//2
    out=out.crop((x,y,x+rw,y+rh)).resize(photo.size,Image.Resampling.LANCZOS)
    out=Image.blend(photo,out,.68)
    draw=ImageDraw.Draw(out)
    draw.rectangle((6,out.height-24,120,out.height-5),fill="#20302f")
    draw.text((11,out.height-22),"AI / "+key.upper(),fill="white")
    return out

def jpg(photo,limit=0):
    for q in (94,88,80,70,55,40,25,12):
        stream=BytesIO()
        photo.save(stream,"JPEG",quality=q,optimize=True)
        data=stream.getvalue()
        if not limit or len(data)<=limit*1024:return data
    raise ValueError("当前尺寸无法满足文件大小限制，请调高上限或缩小尺寸。")
