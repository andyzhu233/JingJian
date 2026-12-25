from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from id_pose import analyze_pose
from imaging import FaceBox, load_photo, locate_face


class PoseTests(unittest.TestCase):
    def setUp(self):
        self.photo = Image.new("RGB", (300, 300))
        self.points = np.array([[100, 100], [200, 100], [150, 153],
                                [110, 200], [190, 200]], dtype=np.float32)

    def analyze(self, points):
        # A failed local pass must leave the original YuNet landmarks intact.
        with patch("imaging.locate_face", side_effect=ValueError):
            return analyze_pose(self.photo, FaceBox([50, 30, 200, 250], points))

    def test_roll_and_opencv_rotation_sign(self):
        for tilt in (-32, 0, 26):
            with self.subTest(tilt=tilt):
                matrix = cv2.getRotationMatrix2D((150, 100), tilt, 1)
                points = cv2.transform(self.points[None], matrix)[0]
                pose = self.analyze(points)
                self.assertAlmostEqual(pose.angle, -tilt, places=4)
                self.assertAlmostEqual(pose.eye_distance, 100, places=4)
                inverse = cv2.getRotationMatrix2D(pose.eyes, pose.angle, 1)
                centers = np.array([[pose.eyes, pose.nose, pose.mouth]])
                np.testing.assert_allclose(cv2.transform(centers, inverse)[0],
                                           [[150, 100], [150, 153], [150, 200]], atol=1e-4)

    def test_accepts_slight_yaw(self):
        self.points[2, 0] += 14
        self.assertEqual(self.analyze(self.points).nose, (164.0, 153.0))

    def test_rejects_turned_faces_at_either_roll(self):
        for offset, tilt in ((-34, 25), (34, -20)):
            with self.subTest(offset=offset, tilt=tilt):
                points = self.points.copy()
                points[2, 0] += offset
                matrix = cv2.getRotationMatrix2D((150, 100), tilt, 1)
                with self.assertRaisesRegex(ValueError, "侧脸.*重新拍摄"):
                    self.analyze(cv2.transform(points[None], matrix)[0])

    def test_rejects_compressed_or_missing_landmarks(self):
        self.points[1] = self.points[0]
        with self.assertRaisesRegex(ValueError, "重新拍摄"):
            self.analyze(self.points)
        self.points[1] = np.nan
        with self.assertRaisesRegex(ValueError, "重新拍摄"):
            self.analyze(self.points)

    def test_yunet_public_sample_and_legacy_box(self):
        sample = Path(__file__).resolve().parents[1] / "static" / "sample.jpg"
        photo, box = load_photo(sample.read_bytes())
        original = photo.tobytes()
        base = analyze_pose(photo, list(box))
        self.assertEqual(original, photo.tobytes())
        for angle in (-12, 12):
            with self.subTest(angle=angle):
                tilted = photo.rotate(angle, Image.Resampling.BICUBIC, expand=True)
                pose = analyze_pose(tilted, locate_face(tilted))
                self.assertAlmostEqual(pose.angle - base.angle, -angle, delta=5)


if __name__ == "__main__":
    unittest.main()
