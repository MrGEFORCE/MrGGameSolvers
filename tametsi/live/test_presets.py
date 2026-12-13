import json
import tempfile
import unittest
from pathlib import Path

from ..pos_det import Puzzle
from . import presets


class PresetSourceTests(unittest.TestCase):
    def test_missing_source_reports_how_to_generate_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "nope.json"
            with self.assertRaises(presets.PresetError) as caught:
                presets.load_presets(missing)
        self.assertIn("--build", str(caught.exception))

    def test_find_preset_by_index_and_title(self) -> None:
        items = [
            {"index": 20, "title": "20: Comb", "nodes": [], "hints": [], "columnHints": []},
            {"index": 21, "title": "21: Comb Again", "nodes": [], "hints": [], "columnHints": []},
        ]
        self.assertEqual(presets.find_preset(20, items)["title"], "20: Comb")
        self.assertEqual(presets.find_preset("preset:20", items)["index"], 20)
        self.assertEqual(presets.find_preset("20: Comb", items)["index"], 20)
        with self.assertRaises(presets.PresetError):
            presets.find_preset("Comb", items)  # 两条都匹配，要求更精确


class PresetConversionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.presets = presets.load_presets()
        except presets.PresetError:
            cls.presets = []

    def _comb(self) -> dict:
        if not self.presets:
            self.skipTest("本机没有主线关卡导出文件")
        return presets.find_preset(20, self.presets)

    def test_local_polygon_is_relative_to_tile_center(self) -> None:
        puzzle = presets.puzzle_from_preset(self._comb())
        for tile in puzzle.tiles:
            center = (
                sum(point[0] for point in tile.board_polygon) / len(tile.board_polygon),
                sum(point[1] for point in tile.board_polygon) / len(tile.board_polygon),
            )
            self.assertAlmostEqual(center[0], tile.pos[0], places=3)
            self.assertAlmostEqual(center[1], tile.pos[1], places=3)

    def test_board_spans_a_centered_square(self) -> None:
        puzzle = presets.puzzle_from_preset(self._comb())
        xs = [tile.pos[0] for tile in puzzle.tiles]
        ys = [tile.pos[1] for tile in puzzle.tiles]
        self.assertAlmostEqual(min(xs), 224.32, places=1)
        self.assertAlmostEqual(max(xs), 799.68, places=1)
        self.assertAlmostEqual(min(ys), 96.32, places=1)
        self.assertAlmostEqual(max(ys), 671.68, places=1)

    def test_colors_and_clue_lines(self) -> None:
        puzzle = presets.puzzle_from_preset(self._comb())
        self.assertEqual(len(puzzle.tiles), 195)
        self.assertEqual(len(puzzle.color_groups), 2)
        self.assertEqual(len(puzzle.clue_lines), 8)
        red = puzzle.color_groups[0]
        self.assertEqual(len(red.ids), 12)
        self.assertEqual(red.color, str((255 << 24) | (216 << 16) | (40 << 8) | 37 - (1 << 32)))
        for line in puzzle.clue_lines:
            self.assertEqual(len(line.covered_ids), 15)
            self.assertFalse(line.bent)

    def test_answers_are_dropped_by_default(self) -> None:
        plain = presets.puzzle_from_preset(self._comb())
        answered = presets.puzzle_from_preset(self._comb(), include_answers=True)
        self.assertFalse(any(tile.has_mine for tile in plain.tiles))
        self.assertTrue(any(tile.has_mine for tile in answered.tiles))

    def test_cache_round_trip_keeps_geometry(self) -> None:
        if not self.presets:
            self.skipTest("本机没有主线关卡导出文件")
        with tempfile.TemporaryDirectory() as directory:
            puzzle = presets.load_layout(20, cache_dir=directory)
            cached = Path(directory) / "main_020.json"
            self.assertTrue(cached.exists())
            again = presets.load_layout(20, cache_dir=directory)
        self.assertEqual(len(puzzle.tiles), len(again.tiles))
        self.assertEqual(
            [tile.board_polygon for tile in puzzle.tiles[:5]],
            [tile.board_polygon for tile in again.tiles[:5]],
        )

    def test_puzzle_is_a_pos_det_puzzle(self) -> None:
        puzzle = presets.puzzle_from_preset(self._comb())
        self.assertIsInstance(puzzle, Puzzle)
        self.assertEqual(puzzle.id, "MAIN020")
        self.assertEqual(puzzle.title, "20: Comb")
        self.assertTrue(puzzle.geometry.tiles)


class PresetCliTests(unittest.TestCase):
    def test_list_covers_every_preset(self) -> None:
        if not presets.DEFAULT_SOURCE.exists():
            self.skipTest("本机没有主线关卡导出文件")
        self.assertEqual(presets.main(["--list"]), 0)


if __name__ == "__main__":
    unittest.main()
