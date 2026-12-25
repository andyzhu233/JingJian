"""Level and frame an ID portrait using one coordinate system for head and outfit.

Coordinates are in face heights, with the midpoint between the eyes at (0, 0).
Only the clothing overlay and exposed neck need semantic segmentation. The face
comes from the supplied RGB image, with optional fill light already applied.
"""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageColor

from id_parts import parse_parts

_SUITS = Path(__file__).resolve().parent / "static" / "suits"
# The upper collar tips in each transparent 1254px template, relative to its width.
_COLLARS = {"tie": (0.301, 0.144), "blazer": (0.213, 0.141)}
_UNIT = 160
_CENTER = (192, 160)
_SIZE = (384, 432)


def _align(pose, scale, target):
    matrix = cv2.getRotationMatrix2D(pose.eyes, pose.angle, scale)
    matrix[:, 2] += np.subtract(target, pose.eyes)
    return matrix


# Frame the complete head (including hair), not just the detector's face box.
# These are visual defaults for a head-and-shoulders portrait, not ID regulations.
_HEAD_FRACTION = .53
_HEADROOM = .085


def _head_component(matte, eyes, scale):
    """Anchor the foreground on the bridge of the nose, ignoring stray blobs."""
    _, labels = cv2.connectedComponents((matte > 100).astype(np.uint8))
    x, y = (round(n) for n in eyes)
    dx, dy = max(1, round(.115 * scale)), max(1, round(.085 * scale))
    core = labels[max(0, y - dy):y + dy, max(0, x - dx):x + dx]
    if not core.any():
        return np.zeros_like(matte, dtype=bool)
    return labels == np.bincount(core.ravel())[1:].argmax() + 1


def _head_bounds(mask, pose, height):
    """Measure the connected silhouette above the cheeks in level coordinates."""
    eye_x, eye_y = 144, 192
    scale = 128
    upright = _align(pose, scale / height, (eye_x, eye_y))
    matte = cv2.warpAffine(np.asarray(mask), upright, (2 * eye_x, eye_y + 24))
    head = _head_component(matte, (eye_x, eye_y), scale)
    rows = head.sum(axis=1)
    substantial = np.flatnonzero(rows >= 6)
    if not substantial.size:
        return .64, .82
    crown = (eye_y - substantial[0]) / scale
    # A percentile avoids a stray strand deciding the size of the whole portrait.
    spans = 2 * eye_x - head.argmax(axis=1) - head[:, ::-1].argmax(axis=1)
    width = np.percentile(spans[substantial], 95) / scale
    return float(np.clip(crown, .40, 1.40)), float(np.clip(width, .55, 1.48))


def _source_clipped(mask, probe, height):
    """Detect a sustained edge through the head, not a shoulder touching a side."""
    matte = np.asarray(mask)
    h, w = matte.shape
    head = None
    minimum = max(5, .10 * height)
    for data, start, step in ((matte[0], (0, 0), (1, 0)),
                              (matte[-1], (0, h - 1), (1, 0)),
                              (matte[:, 0], (0, 0), (0, 1)),
                              (matte[:, -1], (w - 1, 0), (0, 1))):
        indices = np.flatnonzero(data > 120)
        if not indices.size:
            continue
        pixels = start + indices[:, None] * np.array(step)
        level = (pixels @ probe[:, :2].T + probe[:, 2] - _CENTER) / _UNIT
        nearby = (np.abs(level[:, 0]) < .78) & (level[:, 1] >= -1.4) & (level[:, 1] < .24)
        if nearby.sum() < minimum:
            continue
        if head is None:
            eyes = cv2.invertAffineTransform(probe) @ [*_CENTER, 1]
            head = _head_component(matte, eyes, height)
        indices = indices[nearby & head[pixels[:, 1], pixels[:, 0]]]
        runs = np.split(indices, np.flatnonzero(np.diff(indices) > 2) + 1)
        if any(len(run) >= minimum for run in runs):
            return True
    return False


def _frame(mask, pose, height, opt, original):
    probe = _align(pose, _UNIT / height, _CENTER)
    crown, width = _head_bounds(mask, pose, height)
    mouth_depth = np.linalg.norm(np.subtract(pose.mouth, pose.eyes)) / height
    chin = float(np.clip(mouth_depth + .29, .55, .73))
    ratio = opt["w"] / opt["h"]
    # Allow room for broad hair, a wide face, and the jacket below the chin.
    breadth = max(width / .62, pose.eye_distance / height / .205)
    extent = max(2.34, (crown + chin) / _HEAD_FRACTION, breadth / max(ratio, .55))

    if original:
        # A very close crop can lack shoulder pixels. Take in at most 8% of
        # the frame, rather than enlarging the face until both corners fit.
        inverse = cv2.invertAffineTransform(probe)
        chest = inverse @ [_CENTER[0], _CENTER[1] + .80 * _UNIT, 1]
        if np.any(chest < 0) or np.any(chest >= mask.size):
            raise ValueError("下巴下方的画面不足以保留原衣，请换用拍到双肩的照片，或选择西装。")
        origin = inverse @ [*_CENTER, 1] - inverse[:, 1] * crown * _UNIT
        minimum = extent * .92
        for side in (-.5, .5):
            direction = inverse[:, :2] @ [side * ratio * _UNIT, (1 - _HEADROOM) * _UNIT]
            for start, delta, limit in zip(origin, direction, mask.size):
                if abs(delta) > 1e-6:
                    bound = (limit - 1 - start) / delta if delta > 0 else -start / delta
                    extent = min(extent, max(minimum, bound))

    # Explicit zoom and translation remain relative to the automatic frame.
    eye_y = _HEADROOM + crown / extent
    return probe, extent / opt["zoom"], (.5 - opt["x"], eye_y - opt["y"])


def _ramp(v, lo, hi):
    return np.clip((v - lo) / (hi - lo), 0, 1)


def _blend(base, top, alpha):
    return np.uint8(np.clip(base + (top.astype(np.float32) - base) * alpha[..., None], 0, 255))


@lru_cache(maxsize=2)
def _garment(style):
    if style not in _COLLARS:
        raise ValueError("请选择可用的西装。")
    with Image.open(_SUITS / (style + ".png")) as im:
        rgba = np.array(im.convert("RGBA"))
    # Discard nearly invisible alpha noise high above the actual collar.
    rgba[:int(_COLLARS[style][0] * len(rgba)) - 4, :, 3] = 0
    return rgba


def _neck(upright, parts, chin):
    """Extend visible neck texture under the collar, excluding the old shirt.

    Normalized filtering propagates nearby skin only into missing areas. Working
    at several scales avoids a visible seam at the edge of a high neckline.
    """
    y, x = np.indices(upright.shape[:2], dtype=np.float32)
    x = np.abs(x - _CENTER[0]) / _UNIT
    y = (y - _CENTER[1]) / _UNIT
    skin = (parts["skin"] > .65) & (x < .32) & (y > chin - .11) & (y < chin + .46)
    samples = cv2.erode(skin.astype(np.uint8), np.ones((5, 5), np.uint8))
    if samples.sum() < 60:
        # With no usable strip of neck, take colour only from the lower cheeks.
        samples = ((parts["face"] > .65) & (x > .13) & (x < .24) &
                   (y > .12) & (y < .33)).astype(np.uint8)
    if not samples.any():
        raise ValueError("无法定位领口，请上传露出颈部的正面照，或选择保留原衣。")
    rgb = upright.astype(np.float32)
    samples = samples.astype(np.float32)
    texture = np.full_like(rgb, np.median(rgb[samples > 0], axis=0))
    for width in (145, 53, 17):
        mass = cv2.boxFilter(samples, -1, (width, width))
        color = cv2.boxFilter(rgb * samples[..., None], -1, (width, width))
        local = color / np.maximum(mass[..., None], .0001)
        texture += (local - texture) * _ramp(mass, .005, .25)[..., None]
    # Blend through the boundary of usable pixels, keeping real texture inside.
    interior = cv2.distanceTransform(samples.astype(np.uint8), cv2.DIST_L2, 3)
    texture += (rgb - texture) * _ramp(interior, 0, 6)[..., None]
    shade = 1 - .09 * (np.minimum(x / .30, 1) ** 2) - .10 * np.exp(-((y - chin) / .08)**2)
    return np.uint8(np.clip(texture * shade[..., None], 0, 255))


def _suit_layer(style, x, y, collar, span, frame_width):
    """Fit the shoulders independently, keeping the shirt opening aligned."""
    garment = _garment(style)
    collar_top, _ = _COLLARS[style]
    # The central 32% includes the collar and tie. Only spread the jacket
    # outside this band. Use the automatic frame so manual zoom still works.
    half_span = .5 * span * np.clip(frame_width * 1.13 / 1.93, 1.10, 1.40)
    # When zoomed out, scale the outer sleeve to the edge instead of
    # repeating the last column. Leave the lapels and shirt untouched.
    lapel = .16 * span
    sleeve = lapel + .60 * (half_span - lapel)
    edge = max(half_span, np.max(np.abs(x)))
    offset = np.interp(np.abs(x), (0, lapel, sleeve, edge), (0, .16, .364, .5))
    u = .5 + np.sign(x) * offset
    v = collar_top + (y - collar) / span
    # Fit the remaining fabric if the wider framing would run out of texture.
    if v[-1, 0] > 1:
        v = np.minimum(v, .62) + np.maximum(v - .62, 0) * (.38 / (v[-1, 0] - .62))
    map_x, map_y = np.broadcast_arrays(u * (garment.shape[1] - 1), v * (garment.shape[0] - 1))
    return cv2.remap(garment, map_x.astype(np.float32), map_y.astype(np.float32),
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _lock_color(upright, parts):
    """Look for long hair that blends into a similarly coloured shirt."""
    jaw = _CENTER[1] + int(.40 * _UNIT)
    hair = parts["hair"] > .78
    if np.count_nonzero(hair[jaw:]) <= .005 * _UNIT**2:
        return None
    color = np.median(upright[hair], axis=0).astype(np.float32)
    shirt = upright[parts["clothes"] > .60]
    if shirt.size and np.mean(np.max(np.abs(shirt - color), axis=1) < 45) > .20:
        return color
    return None


def _dress(photo, probe, face_rgb, alpha, background, unit, center, opt, parts_source):
    style = opt["outfit"]
    upright = cv2.warpAffine(np.asarray(photo), probe, _SIZE)
    # Metering must not move the chin, collar, or hair segmentation.
    source = upright if parts_source is None or parts_source is photo else cv2.warpAffine(
        np.asarray(parts_source), probe, _SIZE)
    parts = parse_parts(Image.fromarray(source))
    # Locate the base of the chin below the mouth, using the central face region.
    chin_rows = np.flatnonzero(parts["face"][:, 184:200].mean(axis=1) > .48)
    chin = np.clip((chin_rows[-1] - _CENTER[1]) / _UNIT, .53, .72) if chin_rows.size else .62
    h, w = alpha.shape
    cx, cy = center
    x = (np.arange(w, dtype=np.float32)[None, :] - cx) / unit
    y = (np.arange(h, dtype=np.float32)[:, None] - cy) / unit
    scale = unit / _UNIT
    mapping = np.array([[scale, 0, cx - _CENTER[0] * scale],
                        [0, scale, cy - _CENTER[1] * scale]])
    def field(name):
        return cv2.warpAffine(parts[name], mapping, (w, h))

    _, half_opening = _COLLARS[style]
    collar = chin - (.13 if style == "tie" else .15) + opt.get("collar_y", 0)
    span = 1.93 * opt.get("outfit_scale", 1)
    # Keep a narrow bridge of real skin between the chin and the shirt opening.
    width = span * half_opening * (.80 + .20 * _ramp(y, chin - .22, np.clip(collar, chin - .20, chin - .09)))
    neck_alpha = _ramp(width + .01 - np.abs(x), 0, .018) * _ramp(y, chin - .22, chin - .16)
    neck_alpha *= 1 - _ramp(y, collar + .28 * span, collar + .30 * span)
    neck = cv2.warpAffine(_neck(upright, parts, chin), mapping, (w, h))
    canvas = _blend(background, neck, neck_alpha)

    # Restore strands missed by both segmenters between a dark lock and a
    # similar-coloured shoulder. Keep this layer behind the collar and chin.
    hair_color = _lock_color(source, parts)
    if hair_color is not None:
        # Base the gap mask on the same unlit samples as the reference hair.
        # Only its final colour should depend on the lighting option.
        unlit = face_rgb
        if source is not upright:
            transform = mapping @ np.vstack((probe, [0, 0, 1]))
            unlit = cv2.warpAffine(np.asarray(parts_source), transform, (w, h),
                                   flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        delta = np.max(np.abs(unlit.astype(np.float32) - hair_color), axis=2)
        match = 1 - _ramp(delta, 21, 45)
        gap = cv2.morphologyEx(alpha, cv2.MORPH_CLOSE, np.ones((max(1, int(.42 * unit)), 1), np.uint8))
        lock = match * gap * _ramp(np.abs(x), .22, .30) * (1 - _ramp(np.abs(x), .45, .51))
        lock *= _ramp(y, .14, .22) * (1 - _ramp(y, .64, .71))
        lock = cv2.GaussianBlur(lock, (0, 0), max(.7, .005 * unit))
        canvas = _blend(canvas, face_rgb, lock)

    layer = _suit_layer(style, x, y, collar, span, w * opt["zoom"] / unit)
    canvas = _blend(canvas, layer[:, :, :3], layer[:, :, 3].astype(np.float32) / 255)

    # Preserve hair over the shoulders, ears and accessories. Suppress the old
    # shirt even when a raised collar reaches the jaw on one side.
    hair = field("hair")
    head = np.maximum(field("face"), hair)
    head = np.maximum(head, field("other") * (1 - _ramp(y, .30, .44)))
    keep = np.maximum(1 - _ramp(y, .24, .32), _ramp(head, .20, .65))
    # Keep the central features even when, for example, a moustache is classified
    # as clothing. This soft ellipse stops above the actual shirt opening.
    features = (x / .30) ** 2 + ((y - .15) / .44) ** 2
    keep = np.maximum(keep, 1 - _ramp(features, .82, 1.08))
    # RVM sometimes drops an entire dark lock between the ear and shoulder.
    hair_core = _ramp(hair, .62, .89) * _ramp(y, .10, .28)
    return _blend(canvas, face_rgb, np.maximum(keep * alpha, hair_core))


def _fit_clothes(photo, mask, matrix, center, unit, rgb, alpha):
    """Fit the available shirt below the jaw if the level crop runs off-frame."""
    h, w = alpha.shape
    row = max(0, round(center[1] + .70 * unit))
    if row >= h - 1:
        return
    inverse = cv2.invertAffineTransform(matrix)
    corners = inverse @ [[0, w - 1, 0, w - 1], [row, row, h - 1, h - 1], [1] * 4]
    if np.all((corners >= 0) & (corners < np.array(photo.size)[:, None] - 1)):
        return

    # Map the lower edge to the last available row instead of streaking a
    # single scanline down the picture. Never stretch the head or neck.
    x = np.arange(w, dtype=np.float32)[None, :]
    y = np.arange(row, h, dtype=np.float32)[:, None]
    (a, b, c), (d, e, f) = inverse
    if e < 1e-6:
        return
    bottom = (photo.height - 1 - d * x - f) / e
    sy = row + (y - row) * np.clip((bottom - row) / (h - 1 - row), 0, 1)
    map_y = d * x + e * sy + f
    map_x = a * x + b * sy + c
    # Ease the outer shoulders inward where rotation has exposed a side.
    left = np.maximum(0, -(b * sy + c))
    right = np.maximum(0, a * (w - 1) + b * sy + c - (photo.width - 1))
    fade = _ramp(y, row, row + .18 * unit)
    map_x += fade * (left * _ramp(center[0] - x, 0, max(1, center[0])) -
                     right * _ramp(x - center[0], 0, max(1, w - 1 - center[0])))
    rgb[row:] = cv2.remap(np.asarray(photo), map_x, map_y, cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_REPLICATE)
    alpha[row:] = cv2.remap(np.asarray(mask), map_x, map_y, cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_REPLICATE).astype(np.float32) / 255


def compose(photo, mask, pose, face_height, opt, *, parts_source=None):
    """Render at twice the requested resolution for small ID prints."""
    original = opt.get("outfit", "original") == "original"
    probe, extent, eyes = _frame(mask, pose, face_height, opt, original)
    w, h = opt["w"], opt["h"]
    sampling = 2 if max(w, h) <= 800 else 1
    size = (w * sampling, h * sampling)
    center = (eyes[0] * size[0], eyes[1] * size[1])
    unit = size[1] / extent
    matrix = _align(pose, unit / face_height, center)
    rgb = cv2.warpAffine(np.asarray(photo), matrix, size, flags=cv2.INTER_CUBIC,
                         borderMode=cv2.BORDER_REPLICATE)
    alpha = cv2.warpAffine(np.asarray(mask), matrix, size).astype(np.float32) / 255
    background = np.full_like(rgb, ImageColor.getrgb(opt["color"]))
    if original:
        _fit_clothes(photo, mask, matrix, center, unit, rgb, alpha)
        output = _blend(background, rgb, alpha)
    else:
        output = _dress(photo, probe, rgb, alpha, background, unit, center, opt, parts_source)
    result = Image.fromarray(output).resize((w, h), Image.Resampling.LANCZOS)
    if _source_clipped(mask, probe, face_height):
        result.info["framing_warning"] = "原图头部靠近画面边缘，扶正后发丝可能截断。建议换用头顶和两侧留白更多的原图。"
    return result
