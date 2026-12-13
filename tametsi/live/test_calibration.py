import unittest
from dataclasses import replace
from unittest.mock import patch

import numpy as np

from ..pos_det import Puzzle, Tile
from .calibration import CalibrationError, calibrate_auto, detect_flat_centers, recheck_centers
from .recognize import TileState, classify_fill, recognize
from .theme import DEFAULT_THEME


class FillCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.image = np.full((160, 200, 3), (20, 0, 35), dtype=np.uint8)
        tiles = []
        square = ((0, 0), (32, 0), (32, 32), (0, 32))
        for y in (30, 64, 98):
            for x in (32, 66, 100, 134):
                polygon = tuple((x + dx, y + dy) for dx, dy in square)
                tiles.append(Tile(str(len(tiles)), (x, y), square, polygon, ()))
                self.image[y:y+32, x:x+32] = (51, 51, 51) if x == 134 else (92, 0, 156)
        self.puzzle = Puzzle("synthetic", "Thin gaps", tuple(tiles), (), (), source="test.puz")

    def test_joined_edges_and_dark_open_tiles(self):
        clean = calibrate_auto(self.puzzle, self.image)
        self.assertEqual(clean.validation["fill_threshold"], 18)
        for x in (64, 98, 132):
            self.image[30:62, x:x+2] = (50, 50, 50)
        recovered = calibrate_auto(self.puzzle, self.image)
        self.assertEqual(recovered.validation["fill_threshold"], 50)
        self.assertEqual(recovered.validation["within_1px"], 12)
        self.assertTrue(recovered.validation["ok"])

    def test_weak_borders_rechecked_against_current_frame(self):
        calibration = calibrate_auto(self.puzzle, self.image)
        result = recognize(self.puzzle, self.image, calibration, save_cache=False)
        self.assertGreater(result.stats["misaligned_tiles"], result.stats["border_checked"] * 0.3)
        self.assertEqual(result.stats["center_check"]["within_tolerance"], 12)
        self.assertEqual(result.status, "ok")
        shifted = recognize(self.puzzle, np.roll(self.image, 6, axis=1), calibration, save_cache=False)
        self.assertEqual(shifted.status, "recalibrate")

    def test_flat_center_rounding_requires_good_global_alignment(self):
        calibration = calibrate_auto(self.puzzle, self.image)
        centers = detect_flat_centers(self.image)
        def check(offsets):
            shifted = tuple(replace(item, center=(item.center[0] + dx, item.center[1]))
                            for item, dx in zip(centers, offsets))
            with patch("tametsi.live.calibration.detect_flat_centers", return_value=shifted), \
                    patch("tametsi.live.calibration.detect_tile_centers", return_value=()):
                return recheck_centers(calibration, self.puzzle, self.image)

        report = check([2.2] + [0] * 11)
        self.assertEqual(report["within_2px"], 11)
        self.assertEqual(report["within_tolerance"], 12)
        self.assertIsNone(check([2.6] + [0] * 11))
        self.assertIsNone(check([2.2] * 12))
        self.assertIsNone(check([2.2] + [1.2] * 11))

    def test_missing_tiles_still_rejected(self):
        self.image[30:62] = (20, 0, 35)
        with self.assertRaises(CalibrationError):
            calibrate_auto(self.puzzle, self.image)

    def test_preset_interiors_require_current_frame_alignment(self):
        puzzle = replace(self.puzzle, source="preset:65")
        image = np.full((768, 1024, 3), (20, 0, 35), dtype=np.uint8)
        image[:160, :200] = self.image
        for x in (64, 98, 132):
            image[30:62, x:x+2] = (255, 255, 255)
        result = calibrate_auto(puzzle, image)
        self.assertEqual(result.method, "auto-preset-interiors")
        self.assertEqual(result.validation["within_tolerance"], 12)
        with self.assertRaises(CalibrationError):
            calibrate_auto(puzzle, np.roll(image, 6, axis=1))

    def test_highlighted_open_fill(self):
        for fill, ring, state in (
            ((113, 105, 59), 0.18, TileState.OPENED),
            ((113, 105, 59), 0, TileState.UNOPENED),
            ((238, 230, 184), 0.51, TileState.FLAGGED),
            ((238, 230, 184), 0, TileState.UNOPENED),
            ((234, 224, 0), 0.51, TileState.UNOPENED),
            ((234, 139, 37), 0.18, TileState.UNOPENED),
        ):
            self.assertEqual(classify_fill(fill, ring, 0, DEFAULT_THEME), state)

    def test_extra_interiors_fit_translation_without_preset_coordinates(self):
        # 四列格子的描边连成一块，移动画布后仍应测出新的格心位置。
        for x in (64, 98, 132):
            self.image[30:130, x:x+2] = (255, 255, 255)
        image = np.roll(self.image, 12, axis=1)
        result = calibrate_auto(self.puzzle, image)
        self.assertEqual(result.method, "auto-extra-interiors")
        self.assertEqual(result.validation["within_1px"], 12)
        self.assertAlmostEqual(result.offset[0], 11.5, delta=0.5)
