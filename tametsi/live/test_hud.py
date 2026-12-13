"""HUD 自动定位与颜色计数的回归（无手工读取框）。

用合成画面覆盖这些行为：

- 没有 ``count_anchors`` 时按画面找到右侧的总数行与各颜色行，并把界面剩余数换算成
  绝对雷数（``hud + 该组可见旗数``）；
- 颜色行顺序改变、紫色画得比布局更亮，仍然按颜色对上 ``color:i``；
- 两位数的非零读数照常读出；
- 低置信字形、被遮挡（明显偏矮）、颜色对不上的行都扣下并给出原因；
- 有手工读取框时完全走手工框，不自动定位。
"""

from __future__ import annotations

import unittest

import numpy as np
from PIL import Image

from tametsi.live.calibration import Calibration, CountAnchor
from tametsi.live.catalog import resolve_layout
from tametsi.live.presets import DEFAULT_SOURCE
from tametsi.live.glyphs import GlyphStore, normalize_glyph
from tametsi.live.hud import color_distance, group_color, locate_hud
from tametsi.live.recognize import _read_counts
from tametsi.live.theme import DEFAULT_THEME, luma

BACKGROUND = (20, 0, 35)
WHITE = (255, 255, 255)
PINK = (234, 51, 234)
GREEN = (112, 214, 55)
PURPLE = (144, 0, 234)  # 布局登记的是 (92,0,156)，游戏画得更亮
YELLOW = (255, 230, 77)

_FONT = {
    "0": ("11111", "10001", "10001", "10001", "10001", "10001", "11111"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("11111", "00001", "00001", "11111", "10000", "10000", "11111"),
    "3": ("11111", "00001", "00001", "01111", "00001", "00001", "11111"),
    "5": ("11111", "10000", "10000", "11111", "00001", "00001", "11111"),
    "7": ("11111", "00001", "00010", "00010", "00100", "00100", "00100"),
    "9": ("11111", "10001", "10001", "11111", "00001", "00001", "11111"),
}
_BLOCK = tuple("1111" for _ in range(7))
SCALE = 3
GLYPH_HEIGHT = 7 * SCALE


def mask_from_rows(rows) -> np.ndarray:
    mask = np.zeros((len(rows) * SCALE, len(rows[0]) * SCALE), dtype=bool)
    for row_index, row in enumerate(rows):
        for column_index, cell in enumerate(row):
            if cell == "1":
                mask[
                    row_index * SCALE : (row_index + 1) * SCALE,
                    column_index * SCALE : (column_index + 1) * SCALE,
                ] = True
    return mask


def digit_mask(label: str) -> np.ndarray:
    return mask_from_rows(_BLOCK if label == "block" else _FONT[label])


def glyph_store() -> GlyphStore:
    store = GlyphStore()
    for label in list(_FONT):
        canvas = normalize_glyph(digit_mask(label))
        if canvas is not None:
            store.add_sample(label, canvas)
    return store


def blank_frame() -> np.ndarray:
    return np.tile(np.array(BACKGROUND, dtype=np.uint8), (768, 1024, 1))


def draw_row(image: np.ndarray, text: str, color, y_center: int, x_left: int = 970) -> None:
    """把一串数字画到画面里，字符之间留 2 像素空隙；``block`` 画一个实心方块。"""
    tokens = ["block"] if text == "block" else list(text)
    x = x_left
    top = y_center - GLYPH_HEIGHT // 2
    for token in tokens:
        mask = digit_mask(token)
        image[top : top + mask.shape[0], x : x + mask.shape[1]][mask] = color
        x += mask.shape[1] + 2


def calibration_without_anchors() -> Calibration:
    from tametsi.live.presets import DEFAULT_CACHE  # noqa: F401 - 只为确认预设缓存存在

    import json
    from pathlib import Path

    path = Path(__file__).resolve().parent / ".local-data" / "calibration" / "MAIN029_1024x768.json"
    if path.is_file():
        calibration = Calibration.from_json(json.loads(path.read_text(encoding="utf-8")))
        return calibration.with_count_anchors(())
    # 没有本机标定时用一份等价的手工构造（Doughnut 的棋盘右侧条带从 x≈885 开始）。
    return Calibration(
        puzzle_id="MAIN029",
        client_size=(1024, 768),
        scale=1.0,
        offset=(-0.5, -0.5),
        count_anchors=(),
    )


@unittest.skipUnless(DEFAULT_SOURCE.is_file(), "需要本机导出的主线 14 和 29 布局")
class HudLocateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = resolve_layout("29")
        self.calibration = calibration_without_anchors()
        self.background_luma = luma(BACKGROUND)

    def _frame(self, layout) -> np.ndarray:
        image = blank_frame()
        for text, color, y in layout:
            draw_row(image, text, color, y)
        return image

    def test_turtle_matches_dark_green_tiles_with_light_green_zero(self) -> None:
        puzzle = resolve_layout("14")
        calibration = Calibration(puzzle.id, (1024, 768), 1.0, (-0.5, -0.5))
        image = self._frame([("3", WHITE, 64), ("0", GREEN, 104), ("0", (218, 210, 0), 144)])
        layout = locate_hud(image, puzzle, calibration, background_luma=self.background_luma)
        self.assertEqual(layout.withheld, {})
        self.assertEqual([row.key for row in layout.rows], ["total", "color:0", "color:1"])

    def test_finds_total_and_colour_rows_without_manual_anchors(self) -> None:
        image = self._frame([("3", WHITE, 64), ("0", PINK, 104), ("0", GREEN, 144), ("0", PURPLE, 184)])
        layout = locate_hud(
            image, self.puzzle, self.calibration, background_luma=self.background_luma
        )
        self.assertEqual(layout.withheld, {})
        self.assertEqual(
            {anchor.key: anchor.box[1] for anchor in layout.anchors},
            {"total": 64, "color:0": 104, "color:1": 144, "color:2": 184},
        )

    def test_row_order_and_brightness_do_not_change_mapping(self) -> None:
        # 绿色行放在粉色行上面，紫色比布局里登记的颜色更亮。
        image = self._frame([("2", WHITE, 64), ("0", GREEN, 104), ("0", PINK, 144), ("0", PURPLE, 184)])
        layout = locate_hud(
            image, self.puzzle, self.calibration, background_luma=self.background_luma
        )
        self.assertEqual(
            {anchor.key: anchor.box[1] for anchor in layout.anchors},
            {"total": 64, "color:0": 144, "color:1": 104, "color:2": 184},
        )
        self.assertLess(color_distance(PURPLE, (92, 0, 156)), 0.1)
        self.assertGreater(color_distance(PURPLE, (234, 51, 234)), 0.2)

    def test_colour_match_excludes_bottom_decoration(self) -> None:
        # 偏色的绿色行距离约 0.27，右下角再放一个同色的干扰图案。
        shifted = (141, 214, 112)
        image = self._frame([("3", WHITE, 64), ("0", PINK, 104), ("3", shifted, 144),
                             ("0", PURPLE, 184), ("1", GREEN, 739)])
        layout = locate_hud(image, self.puzzle, self.calibration)
        self.assertEqual(layout.withheld, {})
        self.assertEqual({a.key: a.box[1] for a in layout.anchors}["color:1"], 144)

    def test_ignore_same_colour_above_total_and_beside_board(self) -> None:
        image = self._frame([("3", GREEN, 55), ("3", WHITE, 104), ("0", GREEN, 144),
                             ("0", PINK, 184), ("1", PURPLE, 224)])
        draw_row(image, "2", GREEN, 260, x_left=920)
        layout = locate_hud(image, self.puzzle, self.calibration)
        self.assertEqual(layout.withheld, {})
        self.assertEqual({a.key: a.box[1] for a in layout.anchors}["color:1"], 144)

    def test_non_zero_multi_digit_readings_are_normalised_with_visible_flags(self) -> None:
        image = self._frame([("12", WHITE, 64), ("5", PINK, 104), ("1", GREEN, 144), ("0", PURPLE, 184)])
        pink, green, purple = (list(group.covered_ids) for group in self.puzzle.color_groups)
        flagged = set(pink[:7]) | set(green[:11]) | set(purple[:7])
        counts, layout = _read_counts(
            image,
            self.puzzle,
            self.calibration,
            self.background_luma,
            DEFAULT_THEME,
            glyph_store(),
            0.55,
            flagged=flagged,
            scopes=self._scopes(),
        )
        self.assertIsNotNone(layout)
        self.assertEqual({key: reading.hud_value for key, reading in counts.items()},
                         {"total": 12, "color:0": 5, "color:1": 1, "color:2": 0})
        self.assertEqual(counts["color:0"].value, 5 + 7)
        self.assertEqual(counts["color:1"].value, 1 + 11)
        self.assertEqual(counts["color:2"].value, 0 + 7)
        self.assertEqual(counts["total"].value, 12 + 25)
        self.assertEqual(counts["color:0"].source, "hud+flags")
        self.assertTrue(counts["color:0"].trusted)

    def _scopes(self) -> dict:
        scopes = {f"color:{index}": group.ids for index, group in enumerate(self.puzzle.color_groups)}
        scopes["total"] = self.puzzle.tile_ids
        return scopes

    def test_low_confidence_glyph_is_withheld_with_reason(self) -> None:
        # 粉色行画 5，但顶上多了一小撮像素：仍能读成 5，置信度却掉到复核阈值以下。
        image = self._frame([("3", WHITE, 64), ("5", PINK, 104), ("0", GREEN, 144), ("0", PURPLE, 184)])
        top = 104 - GLYPH_HEIGHT // 2
        image[top - 2 : top, 972:975] = PINK
        counts, _layout = _read_counts(
            image,
            self.puzzle,
            self.calibration,
            self.background_luma,
            DEFAULT_THEME,
            glyph_store(),
            0.55,
            flagged=frozenset(),
            scopes=self._scopes(),
        )
        pink = counts["color:0"]
        self.assertIsNone(pink.value)
        self.assertEqual(pink.source, "unlocated")
        self.assertEqual(pink.text, "5")
        self.assertLess(pink.confidence, 0.90)
        self.assertIn("置信度偏低", pink.note)
        self.assertIn("扣下", pink.note)
        self.assertEqual(counts["color:1"].value, 0)

    def test_occluded_row_is_withheld_with_reason(self) -> None:
        image = self._frame([("3", WHITE, 64), ("0", PINK, 104), ("0", GREEN, 144), ("0", PURPLE, 184)])
        # 紫色行被背景遮住下半截：行高只有其他行的一半。
        image[186:200, 960:1000] = BACKGROUND
        counts, _layout = _read_counts(
            image,
            self.puzzle,
            self.calibration,
            self.background_luma,
            DEFAULT_THEME,
            glyph_store(),
            0.55,
            flagged=frozenset(),
            scopes=self._scopes(),
        )
        self.assertIsNone(counts["color:2"].value)
        self.assertIn("矮", counts["color:2"].note)
        self.assertIsNone(counts["total"].note or None)

    def test_missing_colour_row_reports_which_line_is_missing(self) -> None:
        image = self._frame([("3", WHITE, 64), ("0", GREEN, 104), ("0", PURPLE, 144), ("7", YELLOW, 184)])
        counts, _layout = _read_counts(
            image,
            self.puzzle,
            self.calibration,
            self.background_luma,
            DEFAULT_THEME,
            glyph_store(),
            0.55,
            flagged=frozenset(),
            scopes=self._scopes(),
        )
        pink = counts["color:0"]
        self.assertIsNone(pink.value)
        self.assertIn("#EA33EA", pink.note)
        self.assertIn("没有对上", pink.note)
        self.assertEqual(counts["color:1"].value, 0)

    def test_manual_anchors_take_priority(self) -> None:
        image = self._frame([("9", WHITE, 64), ("0", PINK, 104), ("0", GREEN, 144), ("0", PURPLE, 184)])
        manual = self.calibration.with_count_anchors([CountAnchor("total", (976.0, 64.0, 35.0, 37.0))])
        counts, layout = _read_counts(
            image,
            self.puzzle,
            manual,
            self.background_luma,
            DEFAULT_THEME,
            glyph_store(),
            0.55,
            flagged=frozenset(),
            scopes=self._scopes(),
        )
        self.assertIsNone(layout)
        self.assertEqual(set(counts), {"total"})
        self.assertEqual(counts["total"].hud_value, 9)


class GroupColorTests(unittest.TestCase):
    def test_layout_colours_and_names_are_both_supported(self) -> None:
        self.assertEqual(group_color("-1428502"), (234, 51, 234))
        self.assertEqual(group_color("-10747748"), (92, 0, 156))
        self.assertEqual(group_color("VIOLET"), (144, 0, 234))
        self.assertEqual(group_color("BLUE"), (82, 179, 255))
        self.assertIsNone(group_color("NOT-A-COLOUR"))


if __name__ == "__main__":
    unittest.main()
