"""公开边缘线索（``columnHints[].numMines``）与旋转线索试探的回归。

覆盖：

- 预设导出里的 ``numMines`` 保留成 ``ClueLine.public_mines``；``0`` 与缺失分开，
  越界/非整数的值按缺失处理并留下警告；旧布局缓存自动重建。
- 画面识别与公开值同口径比较：高置信画面值与公开值冲突时暂停、扣下该线索，
  并在诊断里同时给出两个值；``列倒计数`` 打开时先把画面值加回覆盖范围内的旗。
- 公开值与缓存值不作为关卡身份证据。
- 布局缺值时围绕角度/字高/锚点小范围试探读出数值，候选与票数写进诊断。
- Menger Sponge 的旋转多位数线索（额外关，没有公开值）读数保持不变。
"""

from __future__ import annotations

import dataclasses
import json
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path

import numpy as np
from PIL import Image

from tametsi.live import presets
from tametsi.live.calibration import Calibration
from tametsi.live.counts import CountCache
from tametsi.live.identity import _observed_values, _reliable_value
from tametsi.live.recognize import (
    TileReading, TileState, _aligned_glyph_groups, _line_absolute, _read_clue, recognize,
)
from tametsi.pos_det import ClueLine

ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / "tametsi" / "live" / ".local-data"
UFO_FRAME = LOCAL / "output" / "ufo_public_clue_review" / "client_frame.png"
UFO_CALIBRATION = LOCAL / "calibration" / "MAIN031_1024x768.json"
MENGER_DIR = LOCAL / "stage12_acceptance" / "menger_run" / "opening"


def _load_preset_puzzle(index: int):
    if not presets.DEFAULT_SOURCE.is_file():
        raise unittest.SkipTest("需要本机主线布局导出文件")
    return presets.puzzle_from_preset(presets.find_preset(index))


class GlyphBoundaryTests(unittest.TestCase):
    def test_only_single_five_gets_lower_threshold(self):
        for value, score, expected in [(5, .83, 5), (5, .81, None), (6, .83, None), (15, .83, None)]:
            tile = TileReading("a", TileState.OPENED, value, str(value), score)
            self.assertEqual(_reliable_value(tile), expected)

    def test_discard_adjacent_label_but_keep_both_digits(self):
        mask = np.zeros((97, 97), dtype=bool)
        for x in (42, 54, 88):
            mask[40:57, x-4:x+5] = True
        groups, info = _aligned_glyph_groups(mask, 0, 30, radius=20)
        self.assertEqual(len(groups), 2)
        self.assertEqual(len(info["rejected"]), 1)


class PublicMinesValidationTests(unittest.TestCase):
    def test_zero_and_missing_stay_distinct(self) -> None:
        self.assertEqual(presets.public_mines(0, ("a", "b"), {"a", "b"}, key="k"), (0, ""))
        self.assertEqual(presets.public_mines(None, ("a", "b"), {"a", "b"}, key="k"), (None, ""))

    def test_out_of_range_and_bad_types_fall_back_to_missing(self) -> None:
        for raw in (3, 99, -1, True, "2", 2.0):
            value, warning = presets.public_mines(raw, ("a", "b"), {"a", "b"}, key="k")
            self.assertIsNone(value, msg=repr(raw))
            self.assertIn("k", warning)
        value, warning = presets.public_mines(2, ("a", "ghost"), {"a"}, key="k")
        self.assertIsNone(value)
        self.assertIn("覆盖格", warning)

    def test_preset_conversion_keeps_ufo_public_values(self) -> None:
        puzzle = _load_preset_puzzle(31)
        self.assertEqual([line.public_mines for line in puzzle.clue_lines],
                         [7, 3, 4, 5, 5, 4, 4, 3, 5, 3])
        self.assertEqual(
            puzzle.clue_lines[0].public_source, "preset:31 columnHints[0]"
        )
        self.assertEqual(puzzle.warnings, ())

    def test_old_layout_cache_is_rebuilt_with_public_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            payload = presets.puzzle_to_json(_load_preset_puzzle(31))
            payload.pop("version")
            for item in payload["clue_lines"]:
                item.pop("public_mines")
                item.pop("public_source")
            (cache / "main_031.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            puzzle = presets.load_layout(31, cache_dir=cache)
            self.assertEqual([line.public_mines for line in puzzle.clue_lines],
                             [7, 3, 4, 5, 5, 4, 4, 3, 5, 3])
            rebuilt = json.loads((cache / "main_031.json").read_text(encoding="utf-8"))
            self.assertEqual(rebuilt["version"], presets.CACHE_VERSION)
            self.assertEqual(rebuilt["clue_lines"][0]["public_mines"], 7)


class CountdownTests(unittest.TestCase):
    def test_line_absolute_adds_flags_only_in_countdown_mode(self) -> None:
        self.assertEqual(_line_absolute(5, 2, False), 5)
        self.assertEqual(_line_absolute(5, 2, True), 7)


class IdentitySourceTests(unittest.TestCase):
    def test_public_and_cached_values_are_not_identity_evidence(self) -> None:
        from tametsi.live.recognize import ClueReading

        recognition = types.SimpleNamespace(
            clues={
                "line:0": ClueReading("line:0", 7, "7", (1.0, 2.0), 0.99, source="file"),
                "line:1": ClueReading(
                    "line:1", 3, "3", (1.0, 2.0), 0.62, source="cache", note="沿用"
                ),
                "line:2": ClueReading("line:2", 4, "4", (1.0, 2.0), 0.97),
            },
            counts={},
            observation=types.SimpleNamespace(
                clue_counts={"line:0": 7, "line:1": 3, "line:2": 4}
            ),
        )
        self.assertEqual(_observed_values(recognition), {"line:2": 4})


@unittest.skipUnless(
    UFO_FRAME.is_file() and UFO_CALIBRATION.is_file(), "缺少 UFO 取证帧/标定"
)
class UfoPublicClueFrameTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = presets.load_layout(31)
        self.calibration = Calibration.from_json(
            json.loads(UFO_CALIBRATION.read_text(encoding="utf-8"))
        )
        self.image = np.asarray(Image.open(UFO_FRAME).convert("RGB"))

    def _cache(self) -> CountCache:
        return CountCache(self.puzzle.id, (1024, 768))

    def test_frame_takes_public_values_with_ocr_candidates(self) -> None:
        recognition = recognize(
            self.puzzle,
            self.image,
            self.calibration,
            count_cache=self._cache(),
            save_cache=False,
        )
        self.assertEqual(recognition.status, "ok")
        self.assertEqual(recognition.stats["clue_public"], 10)
        self.assertEqual(recognition.stats["clue_conflict"], 0)
        values = [
            recognition.clues[f"line:{index}"].value for index in range(10)
        ]
        self.assertEqual(values, [7, 3, 4, 5, 5, 4, 4, 3, 5, 3])
        for index in range(10):
            reading = recognition.clues[f"line:{index}"]
            self.assertEqual(reading.source, "file")
            self.assertEqual(reading.public_value, values[index])
            # 画面 OCR 候选（文本、置信度、候选表）仍保留在诊断里。
            self.assertIsNotNone(reading.text)
            self.assertTrue(reading.candidates)
        line_counts = {
            key: value
            for key, value in recognition.observation.clue_counts.items()
            if key.startswith("line:")
        }
        self.assertEqual(line_counts, {f"line:{i}": v for i, v in enumerate(values)})

    def test_confident_ocr_conflict_pauses_and_keeps_both_values(self) -> None:
        lines = list(self.puzzle.clue_lines)
        lines[0] = dataclasses.replace(lines[0], public_mines=6)
        puzzle = dataclasses.replace(self.puzzle, clue_lines=tuple(lines))
        recognition = recognize(
            puzzle, self.image, self.calibration, count_cache=self._cache(), save_cache=False
        )
        self.assertFalse(recognition.trusted)
        self.assertEqual(recognition.stats["clue_conflict"], 1)
        self.assertNotIn("line:0", recognition.observation.clue_counts)
        reasons = [item.reason for item in recognition.review if item.id == "line:0"]
        self.assertTrue(reasons)
        self.assertIn("公开值 6", reasons[0])
        self.assertIn("画面候选 7", reasons[0])
        self.assertIn("未发送任何输入", reasons[0])
        self.assertTrue(
            any(item.id == "line:0" for item in recognition.excluded)
        )

    def test_slightly_shifted_anchors(self) -> None:
        offset = 2.4 / self.calibration.scale
        lines = tuple(
            dataclasses.replace(
                line,
                text_location=(line.text_location[0] + offset, line.text_location[1]),
                public_mines=None,
                public_source="",
            )
            for line in self.puzzle.clue_lines
        )
        puzzle = dataclasses.replace(self.puzzle, clue_lines=lines)
        recognition = recognize(
            puzzle, self.image, self.calibration, count_cache=self._cache(), save_cache=False
        )
        values = [recognition.clues[f"line:{index}"].value for index in range(10)]
        self.assertEqual(values, [7, 3, 4, 5, 5, 4, 4, 3, 5, 3])

    def test_probe_recovers_missing_first_read(self) -> None:
        # 相邻锚点分区后，轻微偏移已不再稳定触发试探。仅模拟首次读空。
        lines = tuple(dataclasses.replace(line, public_mines=None, public_source="")
                      for line in self.puzzle.clue_lines)
        puzzle = dataclasses.replace(self.puzzle, clue_lines=lines)

        def missing(*args, **kwargs):
            return dataclasses.replace(_read_clue(*args, **kwargs), value=None, text=None)

        with patch("tametsi.live.recognize._read_clue", side_effect=missing):
            recognition = recognize(
                puzzle, self.image, self.calibration, count_cache=self._cache(), save_cache=False
            )
        self.assertGreater(recognition.stats["clue_probed"], 0)
        values = [recognition.clues[f"line:{index}"].value for index in range(10)]
        self.assertEqual(values, [7, 3, 4, 5, 5, 4, 4, 3, 5, 3])
        probed = [
            reading
            for reading in recognition.clues.values()
            if reading.note.startswith("常规读法失败")
        ]
        self.assertTrue(probed)
        self.assertTrue(all(len(reading.candidates) >= 2 for reading in probed))


@unittest.skipUnless((MENGER_DIR / "reading.json").is_file(), "缺少 Menger 取证帧")
class MengerRotationRegressionTests(unittest.TestCase):
    def test_bent_multi_digit_clues_are_unchanged_without_public_values(self) -> None:
        from tametsi.pos_det import load_puzzle

        reading = json.loads((MENGER_DIR / "reading.json").read_text(encoding="utf-8"))
        calibration = Calibration.from_json(reading["calibration"])
        puzzle = load_puzzle(reading["puzzle"]["path"])
        self.assertTrue(all(line.public_mines is None for line in puzzle.clue_lines))
        image = np.asarray(Image.open(MENGER_DIR / "frame.png").convert("RGB"))
        recognition = recognize(
            puzzle,
            image,
            calibration,
            count_cache=CountCache.load(puzzle.id, (1024, 768)),
            save_cache=False,
        )
        values = [
            recognition.clues[f"line:{index}"].value for index in range(12)
        ]
        self.assertEqual(values, [8, 6, 9, 10, 6, 7, 12, 8, 7, 7, 6, 8])
        self.assertTrue(
            all(recognition.clues[f"line:{index}"].source == "hud" for index in range(12))
        )


if __name__ == "__main__":
    unittest.main()
