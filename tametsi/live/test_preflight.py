"""阶段 2A：同一帧上的预检复用（背景色、目标读数、窗口级核对）。

三个要点：

1. **读数不变**：传不传 ``background``、复不复用识别读数，读出来的格子状态必须一样。
2. **同帧才复用**：识别结果来自同一张帧、同一标定、同一主题时才复用；换帧、换主题、
   换标定一律退回逐目标重读（并重新计算背景色）。
3. **窗口级核对只做一次**：一批计划的 ``preflight_many`` 与逐个 ``preflight`` 检查项
   完全一致，但 ``find_window`` / ``find_window`` 之外的窗口查询只发生一次。
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

import numpy as np

from ..pos_det import Puzzle, Tile
from ..solver import ActionKind
from .bench_read import benchmark_tiles, pick_tiles
from .calibration import (
    DEFAULT_BACKGROUND_PROBE,
    Calibration,
    background_probe_enabled,
    frame_background,
)
from .report import AnalysisResult, analyze
from .recognize import TileState, read_tile, recognize, same_frame_reading
from .step import StepPlan, preflight, preflight_many
from .theme import DEFAULT_THEME, Theme
from .window import WindowError, WindowInfo

FRAME_SIZE = (200, 200)
BACKGROUND = (20, 0, 35)
UNOPENED_FILL = (128, 128, 128)
SQUARE = ((0, 0), (20, 0), (20, 20), (0, 20))
ORIGINS = ((10, 10), (40, 10), (70, 10))


def _puzzle() -> Puzzle:
    tiles = tuple(
        Tile(
            str(index),
            (float(x), float(y)),
            SQUARE,
            tuple((float(x + dx), float(y + dy)) for dx, dy in SQUARE),
            (),
        )
        for index, (x, y) in enumerate(ORIGINS)
    )
    return Puzzle("synthetic-preflight", "Synthetic", tiles, (), (), source="synthetic.puz")


def _calibration(puzzle: Puzzle, *, scale: float = 1.0) -> Calibration:
    return Calibration(
        puzzle_id=puzzle.id,
        client_size=FRAME_SIZE,
        scale=scale,
        offset=(0.0, 0.0),
        method="test",
    )


def _frame(puzzle: Puzzle, *, fill: tuple[int, int, int] = UNOPENED_FILL) -> np.ndarray:
    image = np.full((FRAME_SIZE[1], FRAME_SIZE[0], 3), BACKGROUND, dtype=np.uint8)
    for index, (x, y) in enumerate(ORIGINS):
        image[y + 2 : y + 18, x + 2 : x + 18] = fill
    return image


def _plans(puzzle: Puzzle) -> tuple[StepPlan, ...]:
    return tuple(
        StepPlan(
            kind=ActionKind.REVEAL,
            tile_id=tile.id,
            client_point=(tile.center[0] + 10.0, tile.center[1] + 10.0),
            source_point=(tile.center[0], tile.center[1]),
            polygon=SQUARE,
            screen_point=None,
            candidates=(),
            round_status="progress",
            round_detail="",
            observation={},
        )
        for tile in puzzle.tiles
    )


class BackgroundFastPathTests(unittest.TestCase):
    """阶段 2B-4：上一帧背景色做候选，严格过半才采信，结果必须与整帧统计一致。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.frame = _frame(self.puzzle)

    def test_majority_hint_hits_the_fast_path_and_returns_the_same_color(self) -> None:
        timings: dict = {}
        fast = frame_background(self.frame, BACKGROUND, timings=timings)
        self.assertEqual(fast, (20, 0, 35))
        self.assertEqual(fast, frame_background(self.frame))
        self.assertEqual(timings["background_fast"], 1)

    def test_minority_hint_falls_back_to_the_full_scan(self) -> None:
        timings: dict = {}
        result = frame_background(self.frame, UNOPENED_FILL, timings=timings)
        self.assertEqual(result, BACKGROUND)
        self.assertEqual(result, frame_background(self.frame))
        self.assertEqual(timings["background_fast"], 0)

    def test_tie_still_uses_the_smallest_packed_color(self) -> None:
        # 2×2 里两种颜色各占一半：任何候选都不可能“严格过半”，必须回落原算法；
        # 原算法按打包值升序取第一个最大值，所以选 (1,1,1)。
        image = np.zeros((2, 4, 3), dtype=np.uint8)
        image[:, :2] = (1, 1, 1)
        image[:, 2:] = (2, 2, 2)
        self.assertEqual(frame_background(image), (1, 1, 1))
        for hint in ((1, 1, 1), (2, 2, 2)):
            with self.subTest(hint=hint):
                timings: dict = {}
                self.assertEqual(frame_background(image, hint, timings=timings), (1, 1, 1))
                self.assertEqual(timings["background_fast"], 0)

    def test_read_tile_with_hint_matches_the_plain_read(self) -> None:
        base = frame_background(self.frame)
        for tile in self.puzzle.tiles:
            with self.subTest(tile=tile.id):
                plain = read_tile(
                    self.puzzle,
                    self.frame,
                    self.calibration,
                    tile.id,
                    background=base,
                )
                timings: dict = {}
                hinted = read_tile(
                    self.puzzle,
                    self.frame,
                    self.calibration,
                    tile.id,
                    background_hint=base,
                    timings=timings,
                )
                self.assertEqual(hinted.state, plain.state)
                self.assertEqual(hinted.value, plain.value)
                self.assertEqual(hinted.text, plain.text)
                self.assertEqual(hinted.fill, plain.fill)
                self.assertEqual(timings["background_fast"], 1)

    def test_recognize_with_hint_is_identical(self) -> None:
        plain = recognize(self.puzzle, self.frame, self.calibration, save_cache=False)
        hinted = recognize(
            self.puzzle,
            self.frame,
            self.calibration,
            background_hint=plain.background,
            save_cache=False,
        )
        self.assertEqual(hinted.background, plain.background)
        for tile in self.puzzle.tiles:
            self.assertEqual(
                hinted.tiles[tile.id].state, plain.tiles[tile.id].state
            )
            self.assertEqual(hinted.tiles[tile.id].value, plain.tiles[tile.id].value)


def _bands(rows, shape: tuple[int, int] = (120, 160)) -> np.ndarray:
    """按行比例铺色，用于构造“没有颜色严格过半”的背景。"""
    height, width = shape
    image = np.zeros((height, width, 3), dtype=np.uint8)
    y = 0
    for color, fraction in rows:
        stop = min(height, y + int(round(height * fraction)))
        image[y:stop] = color
        y = stop
    if y < height:
        image[y:] = rows[-1][0]
    return image


class BackgroundProbeTests(unittest.TestCase):
    """阶段 3A-B：少量候选精确计数，只在能证明众数时采用，否则回落原算法。"""

    def assert_same_as_plain(self, image: np.ndarray, candidate) -> dict:
        plain = frame_background(image, probe=False)
        timings: dict = {}
        got = frame_background(image, candidate, timings=timings, probe=True)
        self.assertEqual(got, plain)
        return timings

    def test_probe_proves_the_mode_without_changing_the_result(self) -> None:
        image = _bands([((20, 0, 35), 0.40), ((30, 0, 45), 0.35), ((40, 0, 55), 0.25)])
        timings = self.assert_same_as_plain(image, (20, 0, 35))
        self.assertEqual(frame_background(image, probe=False), (20, 0, 35))
        self.assertEqual(timings["background_mode"], "probe")
        self.assertEqual(timings["background_probe"], 1)
        self.assertEqual(timings["background_fast"], 0)
        for key in ("background_sample", "background_pack", "background_count"):
            self.assertIn(key, timings)
            self.assertGreaterEqual(timings[key], 0.0)

    def test_equal_candidates_fall_back_and_keep_the_smallest_packed_color(self) -> None:
        image = _bands([((20, 0, 35), 0.40), ((30, 0, 45), 0.40), ((40, 0, 55), 0.20)])
        timings = self.assert_same_as_plain(image, (20, 0, 35))
        self.assertEqual(frame_background(image, probe=False), (20, 0, 35))
        self.assertEqual(timings["background_mode"], "probe-fallback")
        self.assertEqual(timings["background_probe"], 0)

    def test_exact_half_falls_back(self) -> None:
        image = _bands([((20, 0, 35), 0.5), ((30, 0, 45), 0.5)])
        for hint in ((20, 0, 35), (30, 0, 45)):
            with self.subTest(hint=hint):
                timings = self.assert_same_as_plain(image, hint)
                self.assertEqual(timings["background_mode"], "probe-fallback")
        self.assertEqual(frame_background(image, probe=False), (20, 0, 35))

    def test_stale_or_missing_candidate_is_not_trusted(self) -> None:
        image = _bands([((5, 5, 5), 0.60), ((30, 0, 45), 0.25), ((40, 0, 55), 0.15)])
        for hint in ((255, 255, 255), (30, 0, 45)):
            with self.subTest(hint=hint):
                timings = self.assert_same_as_plain(image, hint)
                self.assertEqual(frame_background(image, probe=False), (5, 5, 5))
                self.assertEqual(timings["background_mode"], "probe")
                self.assertEqual(timings["background_probe"], 1)

    def test_random_frames_match_the_original_statistic(self) -> None:
        rng = np.random.default_rng(20261213)
        palette = np.array(
            [
                (20, 0, 35),
                (51, 51, 51),
                (128, 128, 128),
                (200, 40, 40),
                (40, 200, 40),
                (40, 40, 200),
                (250, 250, 250),
            ],
            dtype=np.uint8,
        )
        for seed in range(6):
            weights = rng.dirichlet(np.full(len(palette), 2.0))
            picks = rng.choice(len(palette), size=60 * 80, p=weights)
            image = palette[picks].reshape(60, 80, 3)
            plain = frame_background(image, probe=False)
            self.assertEqual(
                frame_background(image, plain, probe=True), plain, f"seed={seed}"
            )
            self.assertEqual(
                frame_background(np.asfortranarray(image), plain, probe=True),
                plain,
                f"seed={seed}（非连续）",
            )

    def test_dense_gray_tiles_without_a_majority(self) -> None:
        image = _bands(
            [((20, 0, 35), 0.46), ((80, 80, 80), 0.30), ((120, 120, 120), 0.24)]
        )
        timings = self.assert_same_as_plain(image, (20, 0, 35))
        self.assertEqual(frame_background(image, probe=False), (20, 0, 35))
        self.assertEqual(timings["background_mode"], "probe")

    def test_hover_victory_and_reset_frames(self) -> None:
        hover = _bands([((20, 0, 35), 0.42), ((128, 128, 128), 0.34), ((240, 240, 240), 0.24)])
        victory = _bands([((255, 255, 255), 0.62), ((51, 51, 51), 0.38)])
        reset = _bands([((20, 0, 35), 0.44), ((200, 200, 200), 0.34), ((255, 255, 255), 0.22)])
        for name, image, hint in (
            ("hover", hover, (128, 128, 128)),
            ("victory", victory, (255, 255, 255)),
            ("reset", reset, (255, 255, 255)),
        ):
            with self.subTest(frame=name):
                self.assert_same_as_plain(image, hint)

    def test_read_tile_with_probe_matches_the_plain_read(self) -> None:
        puzzle = _puzzle()
        calibration = _calibration(puzzle)
        frame = _frame(puzzle)
        base = frame_background(frame, probe=False)
        for tile in puzzle.tiles:
            with self.subTest(tile=tile.id):
                plain = read_tile(
                    puzzle, frame, calibration, tile.id, background=base
                )
                timings: dict = {}
                probed = read_tile(
                    puzzle,
                    frame,
                    calibration,
                    tile.id,
                    background_hint=UNOPENED_FILL,
                    background_probe=True,
                    timings=timings,
                )
                self.assertEqual(probed.state, plain.state)
                self.assertEqual(probed.value, plain.value)
                self.assertEqual(probed.fill, plain.fill)
                self.assertEqual(timings["background_probe"], 1)
                self.assertEqual(timings["background_mode"], "probe")

    def test_probe_default_is_explicit_and_can_be_switched(self) -> None:
        self.assertFalse(DEFAULT_BACKGROUND_PROBE)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TAMETSI_BG_PROBE", None)
            self.assertFalse(background_probe_enabled())
        with mock.patch.dict(os.environ, {"TAMETSI_BG_PROBE": "1"}):
            self.assertTrue(background_probe_enabled())
        with mock.patch.dict(os.environ, {"TAMETSI_BG_PROBE": "0"}):
            self.assertFalse(background_probe_enabled())

    def test_recognize_with_probe_is_identical(self) -> None:
        puzzle = _puzzle()
        calibration = _calibration(puzzle)
        frame = _frame(puzzle)
        plain = recognize(puzzle, frame, calibration, save_cache=False)
        probed = recognize(
            puzzle,
            frame,
            calibration,
            background_hint=UNOPENED_FILL,
            background_probe=True,
            save_cache=False,
        )
        self.assertEqual(probed.background, plain.background)
        for tile in puzzle.tiles:
            self.assertEqual(probed.tiles[tile.id].state, plain.tiles[tile.id].state)
            self.assertEqual(probed.tiles[tile.id].value, plain.tiles[tile.id].value)

    def test_analyze_forwards_background_probe(self) -> None:
        # GUI/实机链路走 report.analyze；它的签名必须接受并透传阶段 3A-B 的开关。
        puzzle = _puzzle()
        calibration = _calibration(puzzle)
        frame = _frame(puzzle)
        result = analyze(
            puzzle,
            frame,
            calibration=calibration,
            frame_source="test",
            background_hint=UNOPENED_FILL,
            background_probe=True,
        )
        self.assertEqual(
            result.recognition.background, frame_background(frame, probe=False)
        )


class BackgroundReuseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.frame = _frame(self.puzzle)
        self.recognition = recognize(
            self.puzzle, self.frame, self.calibration, save_cache=False
        )

    def test_recognize_records_the_frame_background(self) -> None:
        self.assertEqual(self.recognition.background, BACKGROUND)

    def test_background_timing_is_not_zero(self) -> None:
        # 计时器必须在 frame_background 之前启动，否则这一段恒为 0（旧日志里的现象）。
        parts = self.recognition.timings
        self.assertIn("background", parts)
        self.assertIn("sample", parts)
        self.assertIn("total", parts)
        self.assertGreaterEqual(parts["total"], parts["background"] + parts["sample"])

    def test_reading_is_the_same_with_or_without_background(self) -> None:
        for tile in self.puzzle.tiles:
            with self.subTest(tile=tile.id):
                plain = read_tile(self.puzzle, self.frame, self.calibration, tile.id)
                cached = read_tile(
                    self.puzzle,
                    self.frame,
                    self.calibration,
                    tile.id,
                    background=self.recognition.background,
                )
                self.assertEqual(plain.state, cached.state)
                self.assertEqual(plain.value, cached.value)
                self.assertEqual(plain.fill, cached.fill)
        self.assertIs(
            self.recognition.tiles["1"].state, TileState.UNOPENED
        )

    def test_same_frame_reading_requires_the_same_frame_context(self) -> None:
        calibration = self.calibration
        self.assertIsNotNone(
            same_frame_reading(self.recognition, calibration, DEFAULT_THEME, "1")
        )
        other_theme = Theme(name="other")
        self.assertIsNone(
            same_frame_reading(self.recognition, calibration, other_theme, "1")
        )
        other_calibration = _calibration(self.puzzle, scale=1.0000001)
        self.assertIsNone(
            same_frame_reading(self.recognition, other_calibration, DEFAULT_THEME, "1")
        )

    def test_preflight_reuses_background_and_readings_of_the_same_frame(self) -> None:
        result = AnalysisResult(
            puzzle=self.puzzle,
            frame=self.frame,
            calibration=self.calibration,
            recognition=self.recognition,
        )
        info = WindowInfo(1, 2, "Tametsi", "SunAwtFrame", (0, 0, 200, 200), FRAME_SIZE, (0, 0))
        plans = _plans(self.puzzle)
        with mock.patch(
            "tametsi.live.recognize.frame_background",
            side_effect=AssertionError("同一帧的预检不应重算全图背景色"),
        ):
            groups = preflight_many(
                self.puzzle, result, info, plans, self.frame, recognition=self.recognition
            )
        self.assertEqual(len(groups), len(plans))
        for checks, reading in groups:
            self.assertIsNotNone(reading)
            names = [check.name for check in checks]
            self.assertIn("target_state", names)
        self.assertTrue(
            all(
                check.ok
                for checks, _reading in groups
                for check in checks
                if check.name == "target_state"
            )
        )

    def test_many_and_single_preflight_report_the_same_checks(self) -> None:
        result = AnalysisResult(
            puzzle=self.puzzle,
            frame=self.frame,
            calibration=self.calibration,
            recognition=self.recognition,
        )
        info = WindowInfo(1, 2, "Tametsi", "SunAwtFrame", (0, 0, 200, 200), FRAME_SIZE, (0, 0))
        plans = _plans(self.puzzle)
        with mock.patch(
            "tametsi.live.step.find_window", side_effect=WindowError("模拟找不到窗口")
        ) as finder:
            many = preflight_many(
                self.puzzle, result, info, plans, self.frame, recognition=self.recognition
            )
            self.assertEqual(finder.call_count, 1)
            finder.reset_mock()
            singles = []
            for plan in plans:
                single_checks, _current, single_reading = preflight(
                    self.puzzle, result, info, plan, self.frame, recognition=self.recognition
                )
                singles.append((single_checks, single_reading))
            self.assertEqual(finder.call_count, len(plans))
        for (many_checks, many_reading), (single_checks, single_reading) in zip(many, singles):
            self.assertEqual(
                [check.to_json() for check in many_checks],
                [check.to_json() for check in single_checks],
            )
            self.assertEqual(
                None if many_reading is None else many_reading.state,
                None if single_reading is None else single_reading.state,
            )
        # 找不到窗口时：window 失败 + target_state + click_point + screen_point。
        self.assertEqual(
            [check.name for check in many[0][0]],
            ["window", "target_state", "click_point", "screen_point"],
        )

    def test_a_different_frame_never_reuses_the_old_readings(self) -> None:
        result = AnalysisResult(
            puzzle=self.puzzle,
            frame=self.frame,
            calibration=self.calibration,
            recognition=self.recognition,
        )
        info = WindowInfo(1, 2, "Tametsi", "SunAwtFrame", (0, 0, 200, 200), FRAME_SIZE, (0, 0))
        plan = _plans(self.puzzle)[0]
        # 新帧：第 0 格被翻开（深灰），其它格不变。识别结果仍来自旧帧。
        fresh = _frame(self.puzzle)
        fresh[ORIGINS[0][1] + 2 : ORIGINS[0][1] + 18, ORIGINS[0][0] + 2 : ORIGINS[0][0] + 18] = (
            51,
            51,
            51,
        )
        with mock.patch(
            "tametsi.live.recognize.frame_background", wraps=recognize.__globals__["frame_background"]
        ) as counter:
            checks, _current, reading = preflight(
                self.puzzle,
                result,
                info,
                plan,
                fresh,
                recognition=self.recognition,
            )
        # 帧不同：必须重新计算背景色，并重新读这一格。
        self.assertEqual(counter.call_count, 1)
        self.assertIsNotNone(reading)
        self.assertIs(reading.state, TileState.OPENED)
        target = next(check for check in checks if check.name == "target_state")
        self.assertFalse(target.ok, "新帧里这一格已经翻开，动作 reveal 应判不通过")

    def test_reset_after_plan_is_not_masked_by_reused_readings(self) -> None:
        # 计划时第 0 格是已翻开的；随后玩家在游戏里 RESET，整盘回到未翻开。
        # 旧帧的识别结果仍说这一格 OPENED，预检必须按**新帧**重读，不能被旧读数带偏。
        old = _frame(self.puzzle)
        old[ORIGINS[0][1] + 2 : ORIGINS[0][1] + 18, ORIGINS[0][0] + 2 : ORIGINS[0][0] + 18] = (
            51,
            51,
            51,
        )
        before = recognize(self.puzzle, old, self.calibration, save_cache=False)
        self.assertIs(before.tiles["0"].state, TileState.OPENED)
        result = AnalysisResult(
            puzzle=self.puzzle,
            frame=old,
            calibration=self.calibration,
            recognition=before,
        )
        info = WindowInfo(1, 2, "Tametsi", "SunAwtFrame", (0, 0, 200, 200), FRAME_SIZE, (0, 0))
        fresh = _frame(self.puzzle)
        checks, _current, reading = preflight(
            self.puzzle,
            result,
            info,
            _plans(self.puzzle)[0],
            fresh,
            recognition=before,
        )
        self.assertIsNotNone(reading)
        self.assertIs(reading.state, TileState.UNOPENED, "RESET 后必须按新帧重读，不能复用旧读数")
        # 窗口与屏幕坐标在这套合成夹具里本来就不成立，只核对目标状态这一项。
        target = next(check for check in checks if check.name == "target_state")
        self.assertTrue(target.ok, target.detail)

    def test_missing_recognition_still_reads_every_target(self) -> None:
        result = AnalysisResult(
            puzzle=self.puzzle,
            frame=self.frame,
            calibration=self.calibration,
            recognition=self.recognition,
        )
        info = WindowInfo(1, 2, "Tametsi", "SunAwtFrame", (0, 0, 200, 200), FRAME_SIZE, (0, 0))
        plans = _plans(self.puzzle)
        with mock.patch(
            "tametsi.live.recognize.frame_background", wraps=recognize.__globals__["frame_background"]
        ) as counter:
            preflight_many(self.puzzle, result, info, plans, self.frame)
        self.assertEqual(counter.call_count, len(plans))


class BenchReadTests(unittest.TestCase):
    """离线微基准本身要能把「逐格重算」与「复用同帧」分清楚。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.frame = _frame(self.puzzle)
        self.recognition = recognize(
            self.puzzle, self.frame, self.calibration, save_cache=False
        )

    def test_pick_tiles_keeps_declaration_order(self) -> None:
        self.assertEqual(pick_tiles(self.puzzle, 2), ["0", "1"])
        self.assertEqual(pick_tiles(self.puzzle, 0), ["0", "1", "2"])
        self.assertEqual(len(pick_tiles(self.puzzle, 99)), len(self.puzzle.tiles))

    def test_reused_background_reads_identically_and_recomputes_once(self) -> None:
        tile_ids = pick_tiles(self.puzzle, 0)
        with mock.patch(
            "tametsi.live.recognize.frame_background", wraps=recognize.__globals__["frame_background"]
        ) as counter:
            measured = benchmark_tiles(
                self.puzzle, self.frame, self.calibration, tile_ids,
                repeats=1, warmup=0,
            )
        # 预热 0 次、重复 1 次：逐格重算 = 每格一次；复用 = 一次都不算（背景色单独算过）。
        self.assertEqual(counter.call_count, len(tile_ids))
        self.assertTrue(measured["readings_identical"])
        self.assertEqual(measured["diff"], [])
        self.assertEqual(measured["tile_count"], len(tile_ids))
        self.assertEqual(measured["background"], list(BACKGROUND))
        self.assertEqual(measured["results"]["recomputed"]["tiles"], len(tile_ids))
        # 没有识别结果时不测第三种读法。
        self.assertNotIn("recognition", measured["results"])

    def test_recognition_mode_agrees_with_rereading(self) -> None:
        tile_ids = pick_tiles(self.puzzle, 0)
        measured = benchmark_tiles(
            self.puzzle, self.frame, self.calibration, tile_ids,
            repeats=1, warmup=0, recognition=self.recognition,
        )
        self.assertIn("recognition", measured["results"])
        self.assertTrue(measured["readings_identical"])
        # 同帧复用读数必须等于逐格重读的结果，否则省时就是偷工。
        self.assertEqual(
            measured["results"]["recognition"]["tiles"], len(tile_ids)
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
