"""Read head pose in the input photo's pixel coordinates for ID portraits."""

from dataclasses import dataclass
from math import atan2, degrees

import cv2
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Pose:
    angle: float
    eyes: tuple[float, float]
    eye_distance: float
    mouth: tuple[float, float]
    nose: tuple[float, float]


_RETAKE = "侧脸角度过大，请正对镜头、露出双眼和嘴角后重新拍摄。"
_UNCLEAR = "无法准确定位五官，请保持双眼和嘴角清晰可见，正对镜头重新拍摄。"


def _roll(points):
    dx, dy = points[1] - points[0]
    return degrees(atan2(dy, dx))


def _refine(photo, face, points):
    """YuNet can underestimate roll on small or tilted faces. Recheck a level crop."""
    from imaging import locate_face

    x, y, w, h = face
    center = x + w / 2, y + h / 2
    size = 480
    matrix = cv2.getRotationMatrix2D(center, _roll(points), size / (1.8 * max(w, h)))
    matrix[:, 2] += size / 2 - np.array(center)
    crop = cv2.warpAffine(np.asarray(photo), matrix, (size, size))
    try:
        local = locate_face(Image.fromarray(crop)).landmarks
    except ValueError:
        return points

    # Map only the landmarks back. No resampled face pixels enter the final image.
    refined = cv2.transform(local[None], cv2.invertAffineTransform(matrix))[0]
    if np.max(np.linalg.norm(refined - points, axis=1)) > 0.2 * max(w, h):
        return points
    return refined


def analyze_pose(photo, face):
    """Return the angle for cv2.getRotationMatrix2D, or ask to retake a profile."""
    if getattr(face, "landmarks", None) is None:
        from imaging import locate_face
        face = locate_face(photo)

    points = np.asarray(face.landmarks, dtype=np.float32)
    if points.shape != (5, 2) or not np.isfinite(points).all() or min(face[2:]) <= 0:
        raise ValueError(_UNCLEAR)
    refined = _refine(photo, face, points)
    # One more pass helps when the first crop was still appreciably tilted.
    if abs(_roll(refined) - _roll(points)) > 8:
        refined = _refine(photo, face, refined)
    else:
        refined = .5 * (points + refined)
    points = refined
    right_eye, left_eye, nose, right_lip, left_lip = points
    eyes = (right_eye + left_eye) / 2
    mouth = (right_lip + left_lip) / 2
    baseline = left_eye - right_eye
    distance = float(np.linalg.norm(baseline))
    if distance < 0.25 * face[2]:
        raise ValueError(_RETAKE)

    # Express offsets in eye spacings along and perpendicular to the eye line.
    # This keeps both head tilt and source resolution out of the profile test.
    horizontal = baseline / distance
    down = np.array([-horizontal[1], horizontal[0]])
    mouth_height = float((mouth - eyes) @ down)
    if mouth_height < 0.4 * distance:
        raise ValueError(_UNCLEAR)
    nose_fraction = float((nose - eyes) @ down) / mouth_height
    if not 0 < nose_fraction < 1:
        raise ValueError(_UNCLEAR)
    midline = eyes + (mouth - eyes) * nose_fraction
    nose_shift = abs(float((nose - midline) @ horizontal)) / distance
    eye_offset = abs(float((nose - eyes) @ horizontal)) / distance
    if nose_shift > 0.23 or eye_offset > 0.32 or mouth_height > 1.55 * distance:
        raise ValueError(_RETAKE)

    return Pose(
        angle=_roll(points),
        eyes=(float(eyes[0]), float(eyes[1])),
        eye_distance=distance,
        mouth=(float(mouth[0]), float(mouth[1])),
        nose=(float(nose[0]), float(nose[1])),
    )
