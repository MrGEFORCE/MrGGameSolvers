"""阶段 2B-2：逐格增量识别。

三个要点：

1. **只在输入确定未变时跳过**：已翻开/已标雷格只有在「取样窗口像素逐字节相同 + 背景相同 +
   标定/主题/字库/阈值未变」时才沿用上一帧读数；未翻格、问号格、读不出的格一律重读。
2. **失败方向一致**：抽检发现沿用结果与全读不一致时，整帧转待复核（暂停派发），
   并作废缓存——不允许"看起来更快、其实换了读数"。
3. **开关与日志独立**：``off`` / ``on`` / ``compare`` 三种模式与 2B-1 的批尾复用互不影响，
   旧日志没有新字段也能照常读。
"""

from __future__ import annotations

import unittest
from dataclasses import replace
from types import SimpleNamespace

import numpy as np

from ..pos_det import Puzzle, Tile
from .incremental import FrameCache, perf_summary
from .perf import format_summary
from .perf import summarize as perf_summarize
from .recognize import TileState, recognize
from .run import LiveAdapter
from .timing import TimingConfig
from .calibration import Calibration

FRAME_SIZE = (200, 200)
BACKGROUND = (20, 0, 35)
UNOPENED_FILL = (128, 128, 128)
OPENED_FILL = (51, 51, 51)
FLAG_FILL = (230, 230, 230)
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
    return Puzzle("synthetic-incremental", "Synthetic", tiles, (), (), source="synthetic.puz")


def _calibration(puzzle: Puzzle) -> Calibration:
    return Calibration(
        puzzle_id=puzzle.id,
        client_size=FRAME_SIZE,
        scale=1.0,
        offset=(0.0, 0.0),
        method="test",
    )


def _frame(fills: dict[str, tuple[int, int, int]], *, background=BACKGROUND) -> np.ndarray:
    image = np.full((FRAME_SIZE[1], FRAME_SIZE[0], 3), background, dtype=np.uint8)
    for index, (x, y) in enumerate(ORIGINS):
        fill = fills.get(str(index))
        if fill is not None:
            image[y + 2 : y + 18, x + 2 : x + 18] = fill
    return image


def _opened() -> dict[str, tuple[int, int, int]]:
    return {str(index): OPENED_FILL for index in range(len(ORIGINS))}


class IncrementalDecisionTests(unittest.TestCase):
    """哪些格被沿用、哪些重读。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.cache = FrameCache(mode="on", audit_every=99)

    def _read(self, fills, background=BACKGROUND):
        image = _frame(fills, background=background)
        return recognize(self.puzzle, image, self.calibration, cache=self.cache, save_cache=False)

    def test_first_frame_is_a_full_read(self) -> None:
        result = self._read(_opened())
        self.assertEqual(result.incremental["reason"], "cold")
        self.assertTrue(result.incremental["full"])
        self.assertEqual(result.incremental["reused"], 0)
        self.assertEqual(result.incremental["read"], 3)

    def test_identical_frame_reuses_opened_tiles_only(self) -> None:
        self._read(_opened())
        result = self._read(_opened())
        self.assertFalse(result.incremental["full"])
        self.assertEqual(result.incremental["reused"], 3)
        self.assertEqual(result.incremental["read"], 0)

    def test_unopened_tiles_are_never_reused(self) -> None:
        fills = {"0": OPENED_FILL, "1": UNOPENED_FILL, "2": OPENED_FILL}
        self._read(fills)
        result = self._read(fills)
        self.assertIn("state:unopened", result.incremental["read_reasons"])
        self.assertEqual(result.incremental["reused"], 2)

    def test_single_tile_change_rereads_only_that_tile(self) -> None:
        self._read(_opened())
        fills = _opened()
        fills["1"] = FLAG_FILL
        result = self._read(fills)
        self.assertEqual(result.incremental["reused"], 2)
        self.assertEqual(result.incremental["read_reasons"], {"changed": 1})
        self.assertIs(result.tiles["1"].state, TileState.FLAGGED)
        self.assertIs(result.tiles["0"].state, TileState.OPENED)

    def test_background_change_forces_a_full_read(self) -> None:
        self._read(_opened())
        result = self._read(_opened(), background=(0, 0, 0))
        self.assertEqual(result.incremental["reused"], 0)
        self.assertIn("background", result.incremental["read_reasons"])

    def test_forced_tiles_are_reread_once(self) -> None:
        self._read(_opened())
        self.cache.force_tiles(["0", "1"])
        result = self._read(_opened())
        self.assertEqual(result.incremental["read_reasons"], {"forced": 2})
        self.assertEqual(result.incremental["reused"], 1)
        # 一次性：下一帧不再强制。
        again = self._read(_opened())
        self.assertEqual(again.incremental["reused"], 3)

    def test_invalidate_forces_a_cold_frame_and_counts_the_reason(self) -> None:
        self._read(_opened())
        self.cache.invalidate("pause:lost-focus")
        result = self._read(_opened())
        self.assertEqual(result.incremental["reason"], "cold")
        self.assertEqual(self.cache.invalidations["pause:lost-focus"], 1)

    def test_switch_off_reads_everything_and_keeps_no_cache(self) -> None:
        self.cache.mode = "off"
        self._read(_opened())
        result = self._read(_opened())
        self.assertEqual(result.incremental["mode"], "off")
        self.assertTrue(result.incremental["full"])
        self.assertEqual(result.incremental["reused"], 0)
        self.assertEqual(self.cache.entries, 0)

    def test_compare_mode_full_reads_but_reports_would_skip(self) -> None:
        self.cache.mode = "compare"
        self._read(_opened())
        result = self._read(_opened())
        self.assertTrue(result.incremental["full"])
        self.assertEqual(result.incremental["reused"], 0)
        self.assertEqual(result.incremental["would_skip"], 3)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.incremental["audit"]["diff_tiles"], 0)

    def test_readings_and_observation_match_a_plain_full_read(self) -> None:
        self._read(_opened())
        fills = _opened()
        fills["2"] = FLAG_FILL
        incremental = self._read(fills)
        plain = recognize(
            self.puzzle, _frame(fills), self.calibration, save_cache=False
        )
        for tile_id, reading in plain.tiles.items():
            with self.subTest(tile=tile_id):
                self.assertEqual(reading.state, incremental.tiles[tile_id].state)
                self.assertEqual(reading.value, incremental.tiles[tile_id].value)
                self.assertEqual(reading.text, incremental.tiles[tile_id].text)
        self.assertEqual(plain.observation.open_clues, incremental.observation.open_clues)
        self.assertEqual(plain.observation.clue_counts, incremental.observation.clue_counts)

    def test_geometry_cache_is_built_once(self) -> None:
        self._read(_opened())
        geometry = self.cache.geometry
        self.assertEqual(len(geometry), 3)
        keep = dict(geometry)
        self._read(_opened())
        for tile_id, item in keep.items():
            self.assertIs(self.cache.geometry[tile_id], item)

    def test_change_stage_is_timed(self) -> None:
        result = self._read(_opened())
        self.assertIn("change", result.timings)
        self.assertGreaterEqual(result.timings["total"], result.timings["background"])


class IncrementalAuditTests(unittest.TestCase):
    """抽检：沿用结果必须与全读一致，否则整帧待复核。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.cache = FrameCache(mode="on", audit_every=1)

    def _read(self, fills):
        image = _frame(fills)
        return recognize(self.puzzle, image, self.calibration, cache=self.cache, save_cache=False)

    def test_audit_frames_are_full_reads(self) -> None:
        self._read(_opened())
        result = self._read(_opened())
        self.assertTrue(result.incremental["full"])
        self.assertEqual(result.incremental["audit"]["audited"], 3)
        self.assertEqual(result.incremental["audit"]["diff_tiles"], 0)
        self.assertEqual(result.status, "ok")

    def test_drift_between_cached_and_full_read_pauses_the_frame(self) -> None:
        self._read(_opened())
        # 人为破坏一份缓存读数：模拟"缓存与现场不一致"（现实里不会出现，这里只验处置）。
        entry = self.cache._entries["0"]
        self.cache._entries["0"] = replace(
            entry, reading=replace(entry.reading, value=7, text="7")
        )
        result = self._read(_opened())
        self.assertEqual(result.status, "needs-review")
        self.assertEqual(result.incremental["audit"]["diff_tiles"], 1)
        self.assertIn("0", result.incremental["audit"]["diff_samples"])
        reasons = [item.reason for item in result.review if item.id == "incremental-audit"]
        self.assertTrue(reasons and "抽检" in reasons[0])
        # 缓存被作废：下一帧必须重新累积。
        self.assertEqual(self.cache.invalidations.get("needs-review"), 1)

    def test_compare_mode_does_not_turn_drift_into_a_pause(self) -> None:
        self.cache.mode = "compare"
        self._read(_opened())
        entry = self.cache._entries["0"]
        self.cache._entries["0"] = replace(
            entry, reading=replace(entry.reading, value=7, text="7")
        )
        result = self._read(_opened())
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.incremental["audit"]["diff_tiles"], 1)


class IncrementalWiringTests(unittest.TestCase):
    """开关与作废原因要能从配置与适配器一路传到后端。"""

    def test_timing_config_defaults_and_overrides(self) -> None:
        timings = TimingConfig()
        self.assertEqual(timings.incremental_mode, "on")
        self.assertEqual(timings.audit_every, 5)
        off = timings.with_changes(incremental_mode="off")
        self.assertEqual(off.incremental_mode, "off")
        self.assertTrue(timings.incremental_mode == "on")

    def test_adapter_forwards_invalidation_to_the_backend(self) -> None:
        cache = FrameCache()
        puzzle = _puzzle()
        recognize(
            puzzle, _frame(_opened()), _calibration(puzzle), cache=cache, save_cache=False
        )
        backend = SimpleNamespace(frame_cache=cache, forced=[], three=[])
        backend.invalidate_frames = lambda reason: cache.invalidate(reason)
        backend.force_frames = lambda ids: backend.forced.extend(ids)
        adapter = SimpleNamespace(backend=backend)
        LiveAdapter.invalidate_frames(adapter, "unflag")
        LiveAdapter.force_frames(adapter, ["5"])
        self.assertEqual(cache.invalidations["unflag"], 1)
        self.assertEqual(backend.forced, ["5"])

    def test_missing_backend_hooks_are_ignored(self) -> None:
        adapter = SimpleNamespace(backend=SimpleNamespace())
        LiveAdapter.invalidate_frames(adapter, "pause:x")
        LiveAdapter.force_frames(adapter, ["1"])

    def test_backend_owns_the_cache_and_clears_it_on_demand(self) -> None:
        from .run import LiveBackend

        backend = object.__new__(LiveBackend)  # 只测这两个钩子，不建窗口
        backend.frame_cache = FrameCache()
        puzzle = _puzzle()
        calibration = _calibration(puzzle)
        recognize(puzzle, _frame(_opened()), calibration, cache=backend.frame_cache,
                  save_cache=False)
        self.assertGreater(backend.frame_cache.entries, 0)
        backend.force_frames(["2"])
        self.assertEqual(backend.frame_cache._forced, {"2"})
        backend.invalidate_frames("conflict")
        self.assertEqual(backend.frame_cache.entries, 0)
        self.assertEqual(backend.frame_cache.invalidations["conflict"], 1)

    def test_perf_summary_reports_reuse_and_memory(self) -> None:
        cache = FrameCache()
        puzzle = _puzzle()
        calibration = _calibration(puzzle)
        recognize(puzzle, _frame(_opened()), calibration, cache=cache, save_cache=False)
        recognize(puzzle, _frame(_opened()), calibration, cache=cache, save_cache=False)
        summary = perf_summary(cache)
        self.assertEqual(summary["mode"], "on")
        self.assertEqual(summary["frames"], 2)
        self.assertEqual(summary["tiles_reused"], 3)
        self.assertGreater(summary["memory_mb"], 0)
        self.assertEqual(perf_summary(None), {})


class IncrementalLoggingTests(unittest.TestCase):
    """日志：新字段能汇总，旧日志没有这些字段也照常读。"""

    def _events(self, incremental=True) -> list[dict]:
        round_event = {
            "event": "round",
            "t_ms": 100.0,
            "n": 1,
            "status": "progress",
            "ms": {"capture": 30.0, "recognize": 300.0},
            "reused": False,
        }
        if incremental:
            round_event["incremental"] = {
                "mode": "on",
                "full": False,
                "reused": 120,
                "read": 20,
                "read_reasons": {"changed": 12, "state:unopened": 90},
            }
        end = {
            "event": "end",
            "t_ms": 1000.0,
            "code": "victory",
            "captures": {"plan": 1, "verify": 1, "tail": 1},
            "reuse": {"hits": 0, "misses": 0},
        }
        if incremental:
            end["incremental"] = {
                "mode": "on",
                "frames": 2,
                "full_frames": 1,
                "audit_frames": 1,
                "audit_diffs": 0,
                "tiles": 282,
                "tiles_reused": 120,
                "read_reasons": {"changed": 12, "state:unopened": 90, "audited": 0},
                "invalidations": {"pause:lost-focus": 1},
                "skip_reasons": {"reused": 120},
            }
        return [
            {"event": "run", "t_ms": 0.0, "level": "X1", "perf_version": 2, "mode": "auto"},
            round_event,
            end,
        ]

    def test_summary_counts_reuse_and_invalidations(self) -> None:
        summary = perf_summarize(self._events())
        item = summary["levels"][0]
        self.assertEqual(item["incremental"]["tiles_reused"], 120)
        self.assertEqual(item["incremental"]["tiles"], 282)
        self.assertEqual(item["incremental"]["invalidations"], {"pause:lost-focus": 1})
        self.assertEqual(item["incremental"]["modes"], {"on": 1})
        text = format_summary(summary)
        self.assertIn("逐格增量识别", text)
        self.assertIn("沿用 120 / 282 格", text)
        self.assertIn("缓存作废", text)

    def test_old_logs_without_incremental_still_summarize(self) -> None:
        summary = perf_summarize(self._events(incremental=False))
        item = summary["levels"][0]
        self.assertEqual(item["incremental"]["tiles"], 0)
        self.assertNotIn("逐格增量识别", format_summary(summary))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
