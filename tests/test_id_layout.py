"""Image assertions on the repository sample, without reading user data."""
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import imaging
from id_layout import _frame, _source_clipped, _suit_layer, compose
from id_pose import Pose, analyze_pose


class FramingTests(unittest.TestCase):
    # Upright, 100-pixel face height, eyes at (150, 140), chin at y=204.
    pose = Pose(0, (150., 140.), 36., (150., 175.), (150., 161.))
    options = dict(w=295, h=413, zoom=1, x=0, y=0)

    def frame(self, pixels, original=False, **manual):
        return _frame(Image.fromarray(pixels), self.pose, 100,
                      {**self.options, **manual}, original)

    def test_tall_hair_and_isolated_specks(self):
        pixels = np.zeros((400, 300), np.uint8)
        pixels[39:205, 99:201] = 255
        pixels[:8, 124:149] = 255  # Disconnected from the subject.
        probe, extent, (cx, cy) = self.frame(pixels)
        self.assertFalse(_source_clipped(Image.fromarray(pixels), probe, 100))
        self.assertEqual(cx, .5)
        self.assertAlmostEqual(cy - 1.01 / extent, .085, delta=.006)
        self.assertAlmostEqual(1.65 / extent, .53, delta=.01)
        self.assertGreater(1 - cy - .64 / extent, .36)

    def test_broad_hair_and_manual_adjustments(self):
        pixels = np.zeros((400, 300), np.uint8)
        pixels[76:205, 84:216] = 255
        _, extent, (cx, cy) = self.frame(pixels)
        self.assertLessEqual(1.32 / (extent * 295 / 413), .63)
        _, scaled, moved = self.frame(pixels, zoom=1.25, x=-.10, y=.05)
        self.assertAlmostEqual(scaled * 1.25, extent)
        np.testing.assert_allclose(moved, (cx + .10, cy - .05))

    def test_close_crop_cannot_force_an_oversized_head(self):
        pixels = np.zeros((251, 300), np.uint8)
        pixels[50:205, 100:200] = 255
        _, extent, _ = self.frame(pixels, original=True)
        self.assertLess(1.54 / extent, .59)

    def test_crop_ending_at_chin_cannot_supply_original_clothing(self):
        pixels = np.zeros((211, 300), np.uint8)
        pixels[76:, 100:200] = 255
        with self.assertRaisesRegex(ValueError, "双肩.*西装"):
            self.frame(pixels, original=True)
        self.frame(pixels, original=False)

    def test_warning_requires_sustained_contact_at_head_level(self):
        pixels = np.zeros((400, 300), np.uint8)
        pixels[80:205, 105:195] = 255
        pixels[223:, :] = 255  # Shoulders at the bottom and both sides.
        pixels[0, 139:142] = 255
        probe, _, _ = self.frame(pixels)
        self.assertFalse(_source_clipped(Image.fromarray(pixels), probe, 100))
        pixels[:80, 101:199] = 255
        self.assertTrue(_source_clipped(Image.fromarray(pixels), probe, 100))

    def test_wider_jacket_keeps_collar_and_tie_in_place(self):
        x = np.linspace(-1, 1, 201, dtype=np.float32)[None, :]
        y = np.linspace(.4, 1.6, 121, dtype=np.float32)[:, None]
        for style in ("tie", "blazer"):
            standard, wider = (_suit_layer(style, x, y, .50, 1.93, w) for w in (1.7, 2.3))
            np.testing.assert_array_equal(wider[:, 70:131], standard[:, 70:131])
            self.assertGreater(wider[:, :24, 3].sum(), standard[:, :24, 3].sum())

    def test_zoomed_out_sleeve_has_texture_at_both_edges(self):
        x = np.linspace(-.95, .95, 295, dtype=np.float32)[None, :] / .65
        y = np.linspace(.4, 1.5, 210, dtype=np.float32)[:, None]
        for style in ("tie", "blazer"):
            layer = _suit_layer(style, x, y, .50, 1.93 * .8, 1.9)
            for edge in (layer[-50:, :30, :3], layer[-50:, -30:, :3]):
                self.assertGreater(np.unique(edge, axis=1).shape[1], 24)


class IDLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        image = Path(__file__).resolve().parents[1] / "static" / "sample.jpg"
        cls.photo, cls.face = imaging.load_photo(image.read_bytes())
        cls.pose = analyze_pose(cls.photo, cls.face)
        _, cls.mask = imaging.cutout(cls.photo)

    def render(self, **kwargs):
        options = dict(w=295, h=413, color="#438edb", zoom=1, x=0, y=0)
        options.update(kwargs)
        return compose(self.photo, self.mask, self.pose, self.face[3], options)

    def features(self, w=295, h=413):
        # Follow the eyes and mouth when the automatic crop changes. Leave
        # the collar and jawline outside the pixel-for-pixel comparison.
        _, extent, (cx, cy) = _frame(self.mask, self.pose, self.face[3],
                                     dict(w=w, h=h, zoom=1, x=0, y=0), False)
        unit = h / extent
        mouth = np.linalg.norm(np.subtract(self.pose.mouth, self.pose.eyes)) / self.face[3]
        return (round(cx * w - .26 * unit), round(cy * h - .16 * unit),
                round(cx * w + .26 * unit), round(cy * h + (mouth + .08) * unit))

    def test_suits_do_not_change_eyes_nose_or_mouth(self):
        original = np.asarray(self.render())
        tie = np.asarray(self.render(outfit="tie"))
        blazer = np.asarray(self.render(outfit="blazer"))
        x1, y1, x2, y2 = self.features()
        for image in (tie, blazer):
            np.testing.assert_array_equal(image[y1:y2, x1:x2], original[y1:y2, x1:x2])
            self.assertFalse(np.array_equal(image[300:], original[300:]))
            self.assertEqual(tuple(image[0, 0]), (67, 142, 219))
        self.assertFalse(np.array_equal(tie[310:], blazer[310:]))

    def test_original_skips_parts_and_legacy_requests_keep_their_clothes(self):
        with patch("id_layout.parse_parts", side_effect=AssertionError("unexpected parser call")):
            self.assertEqual(self.render().tobytes(), self.render(outfit="original").tobytes())

    def test_weak_hair_and_mouth_classification_keeps_original_face(self):
        def low_confidence(crop):
            h, w = crop.height, crop.width
            parts = {key: np.zeros((h, w), np.float32)
                     for key in ("hair", "face", "skin", "clothes", "other")}
            parts["hair"][260:280, 80:120] = .76
            parts["skin"][260:275, 180:210] = .9
            return parts

        with patch("id_layout.parse_parts", side_effect=low_confidence), np.errstate(invalid="raise"):
            result = self.render(outfit="tie")
        self.assertEqual(result.getpixel((0, 0)), (67, 142, 219))
        left, _, right, bottom = self.features()
        region = (left + 14, bottom - 24, right - 14, bottom)
        self.assertEqual(result.crop(region).tobytes(), self.render().crop(region).tobytes())

    def test_custom_output_and_collar_controls(self):
        opts = dict(outfit="blazer", w=413, h=579, color="#ffffff")
        first = self.render(**opts)
        self.assertEqual(first.size, (413, 579))
        self.assertEqual(first.getpixel((0, 0)), (255, 255, 255))
        for tweak in (dict(collar_y=.12), dict(outfit_scale=.9)):
            adjusted = self.render(**opts, **tweak)
            self.assertNotEqual(first.tobytes(), adjusted.tobytes())
            region = self.features(413, 579)
            self.assertEqual(first.crop(region).tobytes(), adjusted.crop(region).tobytes())

    def test_reject_profile_before_loading_cutout(self):
        with patch("imaging.analyze_pose", side_effect=ValueError("侧脸请重拍")), \
             patch("imaging.cutout") as cutout:
            with self.assertRaisesRegex(ValueError, "侧脸"):
                imaging.id_photo(self.photo, self.face, {"outfit": "tie"})
            cutout.assert_not_called()

    def test_tight_portrait_keeps_shoulders_at_lower_edge(self):
        tight = self.photo.crop((132, 30, 315, 213))
        face = imaging.locate_face(tight)
        pose = analyze_pose(tight, face)
        out = compose(tight, Image.new("L", tight.size, 255), pose, face[3],
                      dict(w=295, h=413, color="#438edb", zoom=1, x=0, y=0))
        self.assertNotEqual(out.getpixel((147, 412)), (67, 142, 219))
        self.assertNotEqual(out.crop((96, 380, 199, 381)).tobytes(),
                            out.crop((96, 410, 199, 411)).tobytes())
        self.assertIn("framing_warning", out.info)
        self.assertNotIn("framing_warning", self.render().info)


if __name__ == "__main__":
    unittest.main()
