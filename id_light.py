"""Bounded local fill light for ID portraits. No face synthesis or skin smoothing."""

import cv2
import numpy as np
from PIL import Image


# Estimate illumination on a small level crop. Only the smooth gain field is
# resampled. Apply it to original RGB before the outfit and background exist.
_UNIT = 100
_CENTER = (64, 60)
_SIZE = (129, 169)
_Y, _X = np.indices(_SIZE[::-1], dtype=np.float32)
_X = (_X - _CENTER[0]) / _UNIT
_Y = (_Y - _CENTER[1]) / _UNIT
_OVAL = (_X / .31)**2 + ((_Y - .12) / .40)**2 < 1
# Forehead and cheeks, including the area beside the nose. Exclude pupils and lips.
_ZONES = ((.045, .175, -.24, -.115), (.115, .245, .105, .22),
          (.175, .285, .20, .32), (.125, .24, .285, .405), (.045, .22, .165, .33))


def _fade(v, lo, hi):
    t = np.clip((v - lo) / (hi - lo), 0, 1)
    return t * t * (3 - 2 * t)


def _side_light(luma, valid):
    """Signed exposure gap. A lone dark patch (hair, frames) is insufficient."""
    ratios = []
    for x0, x1, y0, y1 in _ZONES:
        pair = (_X >= x0) & (_X <= x1) & (_Y >= y0) & (_Y <= y1)
        supported = pair & valid & valid[:, ::-1]
        if supported.sum() < .7 * pair.sum():
            continue
        right, left = np.quantile([luma[supported], luma[:, ::-1][supported]], .55, axis=1)
        ratios.append(np.log((right + 6) / (left + 6)))
    if len(ratios) < 3:
        return 0.
    ratio = float(np.median(ratios))
    return ratio * _fade(abs(ratio), .15, .33)


def _exposure(middle, high, peak):
    """Use the upper tail as well as the midtones to avoid lifting every dark face."""
    if high < 145 and peak < 175:
        lift = min(.56, np.log(180 / max(1, peak)))
        return lift * _fade(175 - peak, 0, 32) * _fade(145 - high, 0, 30)
    if middle > 199 and high > 230:
        return -min(.18, np.log(middle / 192)) * _fade(high, 230, 248)
    return 0.


def _gain_map(luma, valid, exposure, side, high):
    # Reserve most of the available lift for the shadowed side when a low
    # exposure and a strong directional light occur together.
    ambient = exposure
    if ambient > 0:
        ambient *= 1 - .55 * _fade(abs(side), .12, .54)
    lighting = np.full(_X.shape, ambient, np.float32)
    ceiling = np.full_like(luma, high)
    if side:
        # Compare broad patches across the eye midpoint. No opposite-side
        # texture is copied, even when a lens reflects the light.
        weight = valid.astype(np.float32)
        smooth = cv2.GaussianBlur(luma * weight, (0, 0), 7)
        smooth /= np.maximum(cv2.GaussianBlur(weight, (0, 0), 7), .001)
        diff = np.log((smooth[:, ::-1] + 8) / (smooth + 8))
        dark = 1 - _fade(np.sign(side) * _X, -.255, .095)
        local = np.clip(diff, 0, 1.75 * abs(side))
        lighting += .50 * abs(side) * dark + .72 * local
        # In moderate side light, a bright forehead should not set the target
        # for the lower face. Allow more headroom in deep shadows.
        paired = np.maximum(smooth, smooth[:, ::-1])
        confidence = _fade(abs(side), .12, .32) * (1 - _fade(abs(side), .45, .90))
        ceiling -= np.maximum(0, high - paired * 1.035) * confidence
    # Feather the adjustment across the temples and neck.
    radius = (_X / .36)**2 + ((_Y - .16) / .56)**2
    feather = 1 - _fade(radius, .72, 1.90)
    gain = np.expm1(np.clip(lighting, -.18, .80)) * feather
    return cv2.merge((gain, ceiling * np.float32(np.exp(max(0, exposure))), feather))


def _factor(change, reference, maximum, brightness):
    """Limit the gain for bright skin, saturated channels and deep blacks."""
    positive = np.maximum(0, change)
    room = np.maximum(0, reference - brightness) * .80
    lift = positive * room / np.maximum(np.hypot(room, positive * brightness), 1)
    headroom = 255 - maximum
    lift *= headroom / np.maximum(np.hypot(headroom, lift * maximum), 1)
    return 1 + np.minimum(change, 0) + lift * _fade(maximum, 6, 40)


def correct_lighting(photo, mask, pose, face_height, strength=100):
    """Use the original, automatic and stronger settings as interpolation anchors."""
    if not 0 <= strength <= 200:
        raise ValueError("补光强度须在 0% 到 200% 之间。")
    if strength == 0:
        return photo, None
    matrix = cv2.getRotationMatrix2D(pose.eyes, pose.angle, _UNIT / face_height)
    matrix[:, 2] += np.subtract(_CENTER, pose.eyes)
    rgb = cv2.warpAffine(np.asarray(photo), matrix, _SIZE)
    matte = np.asarray(mask)
    valid = cv2.warpAffine(matte, matrix, _SIZE) > 160
    inside = valid & _OVAL
    if inside.sum() < _OVAL.sum() * .70:
        return photo, None
    luma = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    values = luma[inside]
    middle, high, peak = np.percentile(values, [50, 90, 98])
    exposure = _exposure(middle, high, peak)
    side = _side_light(luma, valid)
    if exposure < 0:
        # A blown or brightly lit half can push the median into the high
        # range. Never let it suppress correction of a genuinely dark side.
        side_weight = _fade(abs(side), .12, .40)
        exposure *= 1 - side_weight
        side *= side_weight
    warning = None
    if np.mean(values >= 248) > .08:
        warning = "脸部有过曝区域，细节可能已丢失。建议避开直射光，换用柔和的正面光源重拍。"
    elif np.mean(values < 14) > .14 or high < 72 or abs(side) > 1.10:
        warning = "脸部阴影较重，暗处细节可能不足。建议面向柔和光源，避免逆光和强侧光。"
    if abs(exposure) < .005 and abs(side) < .005:
        if strength <= 100:
            return photo, warning
        exposure = side = 0.

    gain = _gain_map(luma, valid, exposure, side, high)
    field = cv2.warpAffine(gain, matrix, photo.size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    active = (field[:, :, 2] > 0) & (matte > 0)
    out = np.array(photo)
    pixels = out[active].astype(np.float32)
    change, reference, feather = field[active].T
    opacity = matte[active].astype(np.float32) / 255
    change *= opacity
    maximum = pixels.max(axis=1)
    brightness = pixels @ np.array([.299, .587, .114], np.float32)
    factor = _factor(change, reference, maximum, brightness)
    if strength < 100:
        factor = 1 + (factor - 1) * (strength / 100)
    elif strength > 100:
        # Never extrapolate already clipped RGB values. Reapply the highlight
        # guard at the stronger setting, then mix exactly as the preview does.
        extra = np.where(change < 0, change * 1.5, change * 2)
        if exposure >= 0:
            # Allow gentle manual fill even when the automatic setting is neutral.
            fill = .18 * (1 - _fade(abs(side), .005, .20))
            extra = np.maximum(extra, opacity * feather * fill)
        limit = reference + .12 * np.maximum(0, 255 - reference)
        strong = _factor(extra, limit, maximum, brightness)
        factor += (strong - factor) * ((strength - 100) / 100)
    out[active] = np.rint(np.clip(pixels * factor[:, None], 0, 255)).astype(np.uint8)
    return Image.fromarray(out), warning
