"""ID light correction and fallback detection, using only local fixtures."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import id_layout
import imaging
from id_light import correct_lighting
from id_pose import Pose


class LightingTests(unittest.TestCase):
    pose = Pose(0., (100., 80.), 36., (100., 116.), (100., 101.))
    mask = Image.new("L", (200, 200), 255)

    def test_balanced_light_and_isolated_shadow_are_untouched(self):
        image = Image.new("RGB", self.mask.size, (203, 155, 121))
        image.paste((28, 24, 21), (75, 75, 92, 89))  # Eyeglasses or a brow.
        result, warning = correct_lighting(image, self.mask, self.pose, 100)
        self.assertIsNone(warning)
        self.assertEqual(result.tobytes(), image.tobytes())
        stronger, _ = correct_lighting(image, self.mask, self.pose, 100, 200)
        self.assertGreater(stronger.getpixel((103, 95))[1], image.getpixel((103, 95))[1])

    def test_strength_interpolates_without_changing_bright_cheek(self):
        image = Image.new("RGB", self.mask.size, (208, 180, 156))
        image.paste((95, 75, 60), (0, 0, 100, 200))
        results = [correct_lighting(image, self.mask, self.pose, 100, level)[0]
                   for level in (0, 50, 100, 150, 200)]
        self.assertEqual(results[0].tobytes(), image.tobytes())
        self.assertEqual(results[2].tobytes(), correct_lighting(image, self.mask, self.pose, 100)[0].tobytes())
        shadow = [pic.getpixel((82, 95))[1] for pic in results]
        self.assertTrue(np.all(np.diff(shadow) > 0), shadow)
        for pic in results:
            self.assertEqual(pic.getpixel((118, 95)), (208, 180, 156))
        for lo, mid, hi in (results[:3], results[2:]):
            np.testing.assert_allclose(np.asarray(mid), np.asarray(Image.blend(lo, hi, .5)), atol=1)

    def test_preview_contains_aligned_faces_at_three_strengths(self):
        image = Image.new("RGB", self.mask.size, (188, 165, 139))
        image.paste((89, 73, 59), (0, 0, 100, 200))
        with patch("imaging.load_photo", return_value=(image, [60, 44, 80, 100])), \
             patch("imaging.analyze_pose", return_value=self.pose), \
             patch("imaging.cutout", return_value=(image, self.mask)) as cutout:
            strip = Image.open(BytesIO(imaging.lighting_preview(b"input")))
            cutout.assert_called_once()
        self.assertEqual(strip.format, "PNG")
        self.assertEqual(strip.size, (960, 320))
        for index, level in enumerate((0, 100, 200)):
            expected, _ = correct_lighting(image, self.mask, self.pose, 100, level)
            np.testing.assert_allclose(strip.getpixel((119 + index * 320, 168)), expected.getpixel((82, 95)), atol=1)

    def test_rolled_side_light_protects_highlights_and_background(self):
        for angle in (-16, 16):
            for sign in (-1, 1):
                with self.subTest(angle=angle, sign=sign):
                    pose = replace(self.pose, angle=angle)
                    radians = np.deg2rad(angle)
                    y, x = np.indices((200, 200))
                    u = ((x - 100) * np.cos(radians) + (y - 80) * np.sin(radians)) * sign
                    rgb = np.full((200, 200, 3), [221, 183, 160], np.uint8)
                    rgb[u < 0] = (97, 80, 70)
                    rgb[79:82, 79:122] = 254
                    provided = Image.fromarray(rgb)
                    mask = self.mask.copy()
                    mask.paste(0, (65, 87, 135, 90))
                    corrected, _ = correct_lighting(provided, mask, pose, 100)
                    result = np.asarray(corrected)
                    self.assertEqual(provided.tobytes(), rgb.tobytes())
                    np.testing.assert_array_equal(result[87:90, 65:135], rgb[87:90, 65:135])
                    np.testing.assert_array_equal(result[79:82, 79:122], rgb[79:82, 79:122])
                    cheek = (y > 91) & (y < 105) & (np.abs(u) > 15) & (np.abs(u) < 22)
                    shadow = result[cheek & (u < 0)].mean(axis=0)
                    bright = result[cheek & (u > 0)].mean(axis=0)
                    self.assertGreater(shadow[1], 115)
                    self.assertLess(bright[1] - shadow[1], 70)
                    self.assertAlmostEqual(shadow[0] / shadow[1], 97 / 80, delta=.02)
                    np.testing.assert_allclose(bright, (221, 183, 160), atol=2)

    def test_bright_majority_does_not_darken_the_other_cheek(self):
        for boundary in (99, 100, 101):
            image = Image.new("RGB", self.mask.size, (244,) * 3)
            image.paste((64,) * 3, (0, 0, boundary, 200))
            result, warning = correct_lighting(image, self.mask, self.pose, 100)
            self.assertGreater(result.getpixel((83, 100))[0], 100)
            self.assertLessEqual(result.getpixel((117, 100))[0], 244)
            self.assertIn("阴影", warning)

    def test_dark_bright_and_clipped_images(self):
        for level, direction, warn in ((85, 1, False), (236, -1, False), (253, -1, True), (20, 1, True)):
            with self.subTest(level=level):
                image = Image.new("RGB", self.mask.size, (level,) * 3)
                out, warning = correct_lighting(image, self.mask, self.pose, 100)
                self.assertGreater(direction * (out.getpixel((100, 100))[0] - level), 0)
                self.assertEqual(bool(warning), warn)
                self.assertEqual(out.getpixel((0, 0)), (level,) * 3)

    def test_unreliable_matte_skips_metering(self):
        photo = Image.new("RGB", self.mask.size, (60, 60, 60))
        result, _ = correct_lighting(photo, Image.new("L", photo.size), self.pose, 100)
        self.assertEqual(photo.tobytes(), result.tobytes())

    def test_retry_only_on_dim_single_detection_failure(self):
        data = BytesIO()
        Image.new("RGB", self.mask.size, (12, 10, 8)).save(data, format="PNG")
        missing = imaging.FaceNotFound("无人脸")
        with patch("imaging.locate_face", side_effect=[missing, [1, 2, 3, 4]]) as detector:
            image, face = imaging.load_photo(data.getvalue(), retry_dark=True)
            self.assertEqual(image.getpixel((0, 0)), (12, 10, 8))
            self.assertGreater(detector.call_args.args[0].getpixel((0, 0))[0], 12)
            self.assertEqual(face, [1, 2, 3, 4])
        for error, retry in ((ValueError("多人"), True), (missing, False)):
            with patch("imaging.locate_face", side_effect=error) as detector:
                with self.assertRaisesRegex(ValueError, str(error)):
                    imaging.load_photo(data.getvalue(), retry_dark=retry)
                detector.assert_called_once()
        with patch("imaging.locate_face", side_effect=missing):
            with self.assertRaisesRegex(ValueError, "画面过暗"):
                imaging.load_photo(data.getvalue(), retry_dark=True)

    def test_off_preserves_legacy_image_and_auto_combines_notices(self):
        dim = Image.new("RGB", self.mask.size, (32, 24, 16))
        face = [60, 44, 80, 100]
        opt = dict(w=295, h=413, color="#438edb", x=0, y=0, zoom=1, outfit="original")
        with patch("imaging.analyze_pose", return_value=self.pose), \
             patch("imaging.cutout", return_value=(dim, self.mask)):
            expected = imaging.compose(dim, self.mask, self.pose, face[3], opt)
            with patch("imaging.correct_lighting", side_effect=AssertionError("unexpected correction")):
                off = imaging.id_photo(dim, face, dict(opt, lighting="off"))
                zero = imaging.id_photo(dim, face, dict(opt, lighting="auto", lighting_strength=0))
            auto = imaging.id_photo(dim, face, opt)
        self.assertEqual(off.tobytes(), zero.tobytes())
        self.assertEqual(off.info, zero.info)
        self.assertEqual(off.tobytes(), expected.tobytes())
        self.assertNotEqual(off.tobytes(), auto.tobytes())
        self.assertIn("边缘", auto.info["framing_warning"])
        self.assertIn("阴影", auto.info["framing_warning"])

    def test_real_glasses_fixture_keeps_outfit_and_background(self):
        path = Path(__file__).resolve().parents[1] / "backend/tests/fixtures/glasses.jpg"
        photo, face = imaging.load_photo(path.read_bytes())
        pose = imaging.analyze_pose(photo, face)
        x = np.arange(photo.width)
        gain = .72 + .28 * np.tanh((x - pose.eyes[0]) * 3 / pose.eye_distance)
        shade = Image.fromarray(np.uint8(np.asarray(photo) * gain[None, :, None]))
        face = imaging.locate_face(shade)
        opt = dict(w=295, h=413, color="#438edb", x=0, y=0, zoom=1, outfit="tie")
        before = np.asarray(imaging.id_photo(shade, face, dict(opt, lighting="off")))
        after = np.asarray(imaging.id_photo(shade, face, opt))
        np.testing.assert_array_equal(before[-70:], after[-70:])
        np.testing.assert_array_equal(before[:, :8], after[:, :8])
        self.assertGreater(after[135:185, 105:135].mean(), before[135:185, 105:135].mean() + 8)

    def test_light_does_not_open_a_gap_in_dark_hair_over_a_dark_shirt(self):
        photo = Image.new("RGB", self.mask.size, (180,) * 3)
        photo.paste((78,) * 3, (0, 0, 100, 200))
        photo.paste((39,) * 3, (62, 60, 74, 145))
        photo.paste((24,) * 3, (0, 145, 200, 200))
        lit, _ = correct_lighting(photo, self.mask, self.pose, 100)
        self.assertNotEqual(photo.getpixel((68, 118)), lit.getpixel((68, 118)))

        # Simulate a missed strip below the ear in the segmentation map.
        y, x = np.indices(id_layout._SIZE[::-1])
        x = (x - id_layout._CENTER[0]) / id_layout._UNIT
        y = (y - id_layout._CENTER[1]) / id_layout._UNIT
        hair = (x > -.38) & (x < -.26) & (y > -.2) & (y < .65) & ((y < .30) | (y > .505))
        masks = dict(hair=hair, clothes=y > .65, face=(abs(x) < .25) & (y < .63),
                     skin=(abs(x) < .19) & (y > .63), other=np.zeros_like(x))
        parts = {k: v.astype(np.float32) for k, v in masks.items()}
        probe = id_layout._align(self.pose, id_layout._UNIT / 100, id_layout._CENTER)
        with patch("id_layout.parse_parts", return_value=parts):
            for image in (photo, lit):
                rgb = np.asarray(image)
                result = id_layout._dress(image, probe, rgb, np.ones((200, 200), np.float32),
                                          np.full_like(rgb, 255), 100, self.pose.eyes,
                                          dict(outfit="tie", zoom=1), photo)
                np.testing.assert_array_equal(result[118, 68], rgb[118, 68])


if __name__ == "__main__":
    unittest.main()
