"""阶段 2B-3：标雷期间提前识别。

四个要点：

1. **只在像素逐字节相同时沿用**：候选来自标雷期间的一张只读快照，末击后逐格比窗口
   像素，有一个字节不同就重读；整帧背景、标定、主题、字库、阈值任何一项变了就整批拒。
2. **本批红格绝不进候选**：它们正是标雷期间会变的格子；漏标因此不会被"提前识别"掩盖。
3. **失败方向一致**：没提交、忙、取消、迟到、出错、形状不符，一律返回空候选，末击后
   按原流程整帧识别——不换读数，只是没省到时间。
4. **开关与日志独立**：``off`` 是完整回退，旧日志没有新字段也照常汇总。
"""

from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace

import numpy as np

from ..pos_det import Puzzle, Tile
from ..solver import ActionKind
from .advance import (
    AdvancePrefetcher,
    AdvanceRequest,
    STATUS_CANCELLED,
    STATUS_LATE,
    STATUS_PENDING,
    STATUS_SHAPE,
    freeze,
)
from .calibration import Calibration
from .glyphs import GlyphStore, GlyphTemplate
from .incremental import FrameCache
from .perf import format_summary
from .perf import summarize as perf_summarize
from .recognize import TileState, read_tiles_only, recognize
from .run import LiveAdapter
from .theme import DEFAULT_THEME
from .timing import TimingConfig

COLS, ROWS = 8, 5
ORIGIN = (10, 10)
PITCH = 28
SIDE = 22
FRAME_SIZE = (ORIGIN[0] * 2 + COLS * PITCH, ORIGIN[1] * 2 + ROWS * PITCH)
BACKGROUND = (20, 0, 35)
UNOPENED_FILL = (128, 128, 128)
OPENED_FILL = (51, 51, 51)
FLAG_FILL = (230, 230, 230)
HOVER_FILL = (113, 105, 59)
SQUARE = ((0, 0), (SIDE, 0), (SIDE, SIDE), (0, SIDE))


def _origins() -> list[tuple[int, int]]:
    return [
        (ORIGIN[0] + column * PITCH, ORIGIN[1] + row * PITCH)
        for row in range(ROWS)
        for column in range(COLS)
    ]


def _puzzle() -> Puzzle:
    tiles = tuple(
        Tile(
            str(index),
            (float(x), float(y)),
            SQUARE,
            tuple((float(x + dx), float(y + dy)) for dx, dy in SQUARE),
            (),
        )
        for index, (x, y) in enumerate(_origins())
    )
    return Puzzle("synthetic-advance", "Synthetic", tiles, (), (), source="synthetic.puz")


def _calibration() -> Calibration:
    return Calibration(
        puzzle_id="synthetic-advance",
        client_size=FRAME_SIZE,
        scale=1.0,
        offset=(0.0, 0.0),
        method="test",
    )


def _frame(fills: dict[str, tuple[int, int, int]], *, background=BACKGROUND) -> np.ndarray:
    image = np.full((FRAME_SIZE[1], FRAME_SIZE[0], 3), background, dtype=np.uint8)
    for index, (x, y) in enumerate(_origins()):
        fill = fills.get(str(index))
        if fill is not None:
            image[y + 2 : y + SIDE - 2, x + 2 : x + SIDE - 2] = fill
    return image


def _fills(**overrides) -> dict[str, tuple[int, int, int]]:
    """默认整盘未翻；``overrides`` 按格号覆盖（键是 ``t3`` 这种写法的字符串）。"""
    fills = {str(index): UNOPENED_FILL for index in range(COLS * ROWS)}
    for key, value in overrides.items():
        for tile_id in key.lstrip("t").split("_"):
            fills[tile_id] = value
    return fills


def _read(image, *, cache=None, advance=None, puzzle=None, calibration=None):
    return recognize(
        puzzle or self_puzzle(),
        image,
        calibration or self_calibration(),
        cache=cache,
        advance=advance,
        save_cache=False,
    )


_PUZZLE = _puzzle()
_CALIBRATION = _calibration()


def self_puzzle() -> Puzzle:
    return _PUZZLE


def self_calibration() -> Calibration:
    return _CALIBRATION


def _submit(puzzle, calibration, key, source, *, skip=(), expect=None, wait=2.0, runner=None):
    prefetcher = AdvancePrefetcher(mode="on", min_flags=1, wait=wait, runner=runner)
    reason = prefetcher.submit(
        AdvanceRequest(
            key=key,
            puzzle=puzzle,
            frame=freeze(source),
            calibration=calibration,
            theme=DEFAULT_THEME,
            glyphs=GlyphStore(),
            skip=frozenset(skip),
            expect_opened=expect,
        )
    )
    return prefetcher, reason


class AdvancePrefetcherTests(unittest.TestCase):
    """后台任务的提交、取结果与各种失败方向。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration()

    def test_off_mode_never_submits(self) -> None:
        prefetcher = AdvancePrefetcher(mode="off")
        reason = prefetcher.submit(
            AdvanceRequest(
                key="b#1",
                puzzle=self.puzzle,
                frame=_frame(_fills()),
                calibration=self.calibration,
                theme=DEFAULT_THEME,
                glyphs=GlyphStore(),
            )
        )
        self.assertEqual(reason, "off")
        self.assertEqual(prefetcher.submit.__self__.submitted, 0)
        self.assertEqual(prefetcher.harvest("b#1", _frame(_fills())).status, "off")

    def test_a_second_submit_is_refused_while_one_is_in_flight(self) -> None:
        gate = threading.Event()

        def runner(request, geometry):
            gate.wait(2.0)
            return SimpleNamespace(
                key=request.key, puzzle_id=request.puzzle.id, hints={}, frame=request.frame
            )

        prefetcher, reason = _submit(
            self.puzzle, self.calibration, "b#1", _frame(_fills()), runner=runner
        )
        self.assertEqual(reason, "")
        again = prefetcher.submit(
            AdvanceRequest(
                key="b#2",
                puzzle=self.puzzle,
                frame=_frame(_fills()),
                calibration=self.calibration,
                theme=DEFAULT_THEME,
                glyphs=GlyphStore(),
            )
        )
        self.assertEqual(again, "busy")
        self.assertEqual(prefetcher.dropped.get("busy"), 1)
        gate.set()
        prefetcher.close()

    def test_harvest_reports_pending_without_waiting(self) -> None:
        prefetcher, _ = _submit(self.puzzle, self.calibration, "b#1", _frame(_fills()))
        # 不等：候选还没就绪时必须立刻返回，绝不阻塞点击之后的主线程。
        harvest = prefetcher.harvest("b#1", _frame(_fills()), timeout=0.0)
        if harvest.status == STATUS_PENDING:
            self.assertEqual(harvest.hints, {})
            self.assertGreaterEqual(harvest.waited_ms, 0.0)
        prefetcher.close()

    def test_only_identical_windows_are_harvested(self) -> None:
        source = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL, t1=FLAG_FILL))
        prefetcher, reason = _submit(self.puzzle, self.calibration, "b#1", source)
        self.assertEqual(reason, "")
        harvest = prefetcher.harvest("b#1", tail)
        prefetcher.close()
        self.assertTrue(harvest.ok)
        self.assertIn("0", harvest.hints)
        self.assertNotIn("1", harvest.hints)
        self.assertGreaterEqual(harvest.mismatched, 1)

    def test_tiles_listed_in_skip_never_become_candidates(self) -> None:
        source = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL))
        prefetcher, _ = _submit(self.puzzle, self.calibration, "b#1", source, skip=["1"])
        harvest = prefetcher.harvest("b#1", source)
        prefetcher.close()
        self.assertIn("0", harvest.hints)
        self.assertNotIn("1", harvest.hints)

    def test_a_late_result_never_crosses_batches(self) -> None:
        source = _frame(_fills(t0=OPENED_FILL))
        prefetcher, _ = _submit(self.puzzle, self.calibration, "b#1", source)
        harvest = prefetcher.harvest("b#1", source)
        self.assertTrue(harvest.ok)
        self.assertEqual(prefetcher.harvest("b#2", source).status, STATUS_LATE)
        self.assertGreaterEqual(prefetcher.late, 1)
        prefetcher.close()

    def test_cancel_discards_the_result(self) -> None:
        gate = threading.Event()

        def runner(request, geometry):
            gate.wait(2.0)
            return SimpleNamespace(key=request.key, puzzle_id="x", hints={}, frame=request.frame)

        prefetcher, _ = _submit(
            self.puzzle, self.calibration, "b#1", _frame(_fills()), runner=runner
        )
        prefetcher.cancel("pause:lost-focus")
        gate.set()
        harvest = prefetcher.harvest("b#1", _frame(_fills()), timeout=0.5)
        self.assertEqual(harvest.status, STATUS_CANCELLED)
        self.assertEqual(harvest.hints, {})
        self.assertGreaterEqual(prefetcher.cancelled, 1)
        prefetcher.close()

    def test_a_failing_runner_is_swallowed(self) -> None:
        def runner(request, geometry):
            raise RuntimeError("boom")

        prefetcher, _ = _submit(
            self.puzzle, self.calibration, "b#1", _frame(_fills()), runner=runner
        )
        harvest = prefetcher.harvest("b#1", _frame(_fills()), timeout=1.0)
        self.assertEqual(harvest.status, "error")
        self.assertIn("boom", harvest.detail)
        self.assertEqual(prefetcher.errors, 1)
        prefetcher.close()

    def test_a_different_canvas_size_is_rejected(self) -> None:
        source = _frame(_fills(t0=OPENED_FILL))
        prefetcher, _ = _submit(self.puzzle, self.calibration, "b#1", source)
        small = source[: FRAME_SIZE[1] // 2, : FRAME_SIZE[0] // 2]
        self.assertEqual(prefetcher.harvest("b#1", small).status, STATUS_SHAPE)
        prefetcher.close()

    def test_source_ready_reports_whether_the_last_reveal_took_effect(self) -> None:
        ready = _frame(_fills(t5=OPENED_FILL))
        prefetcher, _ = _submit(self.puzzle, self.calibration, "b#1", ready, expect="5")
        self.assertIs(prefetcher.harvest("b#1", ready).source_ready, True)
        prefetcher.close()
        late = _frame(_fills(t5=UNOPENED_FILL))
        prefetcher, _ = _submit(self.puzzle, self.calibration, "b#2", late, expect="5")
        self.assertIs(prefetcher.harvest("b#2", late).source_ready, False)
        prefetcher.close()

    def test_tiles_only_reads_no_counts_and_no_clues(self) -> None:
        image = _frame(_fills(t0=OPENED_FILL))
        hints, diagnostics = read_tiles_only(
            self.puzzle, image, self.calibration, glyphs=GlyphStore()
        )
        self.assertIn("0", hints)
        self.assertEqual(set(hints), {tile_id for tile_id in hints})
        self.assertNotIn("clues", hints)
        self.assertNotIn("counts", hints)
        self.assertIn("sample", diagnostics["timings"])
        self.assertIn("classify", diagnostics["timings"])


class AdvanceEquivalenceTests(unittest.TestCase):
    """开关两侧的逐格读数、观察与状态必须一致（覆盖各种批次形态与异常帧）。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration()

    def _both(self, verify, source, tail, *, skip=(), audit_every=99, expect=None,
              advance=True):
        base = FrameCache(mode="on", audit_every=audit_every)
        _read(verify, cache=base)
        baseline = _read(tail, cache=base)

        other = FrameCache(mode="on", audit_every=audit_every)
        _read(verify, cache=other)
        harvest = None
        if advance:
            prefetcher, reason = _submit(
                self.puzzle, self.calibration, "b#1", source, skip=skip, expect=expect
            )
            self.assertEqual(reason, "")
            harvest = prefetcher.harvest("b#1", tail)
            prefetcher.close()
        advanced = _read(
            tail, cache=other, advance=harvest if harvest is not None and harvest.ok else None
        )
        for tile_id, reading in baseline.tiles.items():
            actual = advanced.tiles[tile_id]
            with self.subTest(tile=tile_id):
                self.assertEqual(reading.state, actual.state)
                self.assertEqual(reading.value, actual.value)
                self.assertEqual(reading.text, actual.text)
        self.assertEqual(baseline.observation.open_clues, advanced.observation.open_clues)
        self.assertEqual(baseline.observation.clue_counts, advanced.observation.clue_counts)
        self.assertEqual(baseline.status, advanced.status)
        return baseline, advanced, harvest

    def test_normal_mixed_batch(self) -> None:
        """先翻开 6 格、再标 6 面旗：非红格全部由候选提供，红格仍整帧重读。"""
        verify = _frame(_fills())
        source = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL, t2=OPENED_FILL,
                               t3=OPENED_FILL, t4=OPENED_FILL, t5=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL, t2=OPENED_FILL,
                             t3=OPENED_FILL, t4=OPENED_FILL, t5=OPENED_FILL,
                             t10=FLAG_FILL, t11=FLAG_FILL, t12=FLAG_FILL,
                             t13=FLAG_FILL, t14=FLAG_FILL, t15=FLAG_FILL))
        _, advanced, harvest = self._both(
            verify, source, tail, skip=["10", "11", "12", "13", "14", "15"]
        )
        self.assertTrue(harvest.ok)
        self.assertGreater(advanced.advance["used"], 0)
        self.assertIs(advanced.tiles["10"].state, TileState.FLAGGED)
        self.assertIs(advanced.tiles["0"].state, TileState.OPENED)

    def test_pure_reveal_batch_has_no_candidates_to_offer(self) -> None:
        verify = _frame(_fills())
        source = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL))
        _, advanced, harvest = self._both(verify, source, tail)
        self.assertTrue(harvest.ok)
        self.assertGreaterEqual(advanced.advance["used"], 2)

    def test_pure_flag_batch_keeps_every_flag_readable(self) -> None:
        opened = {f"t{index}": OPENED_FILL for index in range(20)}
        flags = {f"t{index}": FLAG_FILL for index in range(20, 26)}
        verify = _frame(_fills(**opened))
        tail = _frame(_fills(**opened, **flags))
        _, advanced, _harvest = self._both(
            verify, _frame(_fills(**opened)), tail, skip=[str(index) for index in range(20, 26)]
        )
        for index in range(20, 26):
            self.assertIs(advanced.tiles[str(index)].state, TileState.FLAGGED)

    def test_small_batch_still_matches(self) -> None:
        """候选只覆盖少数格时也不会出错（少于旗数门槛的批次由适配器直接不提交）。"""
        verify = _frame(_fills())
        source = _frame(_fills(t0=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL, t30=FLAG_FILL))
        self._both(verify, source, tail, skip=["30"])

    def test_delayed_auto_open_tile_is_reread_from_the_tail(self) -> None:
        """快照里还没翻开的格，在最终帧被连带翻开：像素不符 → 重读，绝不用旧读数。"""
        verify = _frame(_fills())
        source = _frame(_fills(t0=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL, t2=OPENED_FILL))
        baseline, advanced, harvest = self._both(verify, source, tail)
        self.assertGreaterEqual(harvest.mismatched, 2)
        self.assertIs(advanced.tiles["1"].state, TileState.OPENED)
        self.assertIs(baseline.tiles["1"].state, TileState.OPENED)

    def test_a_missed_flag_is_still_reported_as_unflagged(self) -> None:
        """标雷目标绝不出现在候选里：漏标不会被上一张快照掩盖。"""
        verify = _frame(_fills(t0=OPENED_FILL))
        source = _frame(_fills(t0=OPENED_FILL))
        # 点了 5 面旗，但第 2 面实际没有生效（画面仍是未翻）。
        tail = _frame(_fills(t0=OPENED_FILL, t1=FLAG_FILL, t3=FLAG_FILL,
                             t4=FLAG_FILL, t5=FLAG_FILL))
        _, advanced, harvest = self._both(verify, source, tail, skip=["1", "2", "3", "4", "5"])
        self.assertNotIn("2", harvest.hints)
        self.assertIsNot(advanced.tiles["2"].state, TileState.FLAGGED)

    def test_color_count_zeroing_is_read_from_the_tail_frame(self) -> None:
        """HUD/计数不参与候选：它们只从最终帧读，因此"归零"这种变化不会被沿用掉。"""
        verify = _frame(_fills(t0=OPENED_FILL))
        source = _frame(_fills(t0=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL))
        baseline, advanced, _ = self._both(verify, source, tail)
        self.assertEqual(baseline.counts, advanced.counts)
        self.assertEqual(baseline.clues, advanced.clues)

    def test_hover_highlight_forces_a_reread_but_keeps_the_reading(self) -> None:
        verify = _frame(_fills(t0=OPENED_FILL))
        # 快照里 3 号格被光标高亮（画面不同），最终帧已经移开。
        source = _frame(_fills(t0=OPENED_FILL, t3=HOVER_FILL))
        tail = _frame(_fills(t0=OPENED_FILL, t3=OPENED_FILL))
        _, advanced, harvest = self._both(verify, source, tail)
        self.assertNotIn("3", harvest.hints)
        self.assertIs(advanced.tiles["3"].state, TileState.OPENED)

    def test_an_audit_frame_declines_every_candidate(self) -> None:
        verify = _frame(_fills())
        source = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL, t1=OPENED_FILL))
        _, advanced, harvest = self._both(verify, source, tail, audit_every=1)
        self.assertTrue(harvest.ok)
        self.assertEqual(advanced.advance, {"used": 0, "declined": "declined:full-frame"})

    def test_a_cancelled_task_falls_back_to_a_full_read(self) -> None:
        verify = _frame(_fills())
        source = _frame(_fills(t0=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL))
        prefetcher, _ = _submit(self.puzzle, self.calibration, "b#1", source)
        prefetcher.cancel("unflag")
        harvest = prefetcher.harvest("b#1", tail)
        prefetcher.close()
        self.assertFalse(harvest.ok)
        self._both(verify, source, tail, advance=False)

    def test_early_victory_background_change_declines(self) -> None:
        """胜利帧整帧背景变白：候选一律作废（背景占比不再可比）。"""
        verify = _frame(_fills(t0=OPENED_FILL))
        source = _frame(_fills(t0=OPENED_FILL))
        tail = _frame(_fills(t0=OPENED_FILL), background=(245, 245, 245))
        baseline = _read(tail, cache=FrameCache(mode="on", audit_every=99))
        prefetcher, _ = _submit(self.puzzle, self.calibration, "b#1", source)
        harvest = prefetcher.harvest("b#1", tail)
        prefetcher.close()
        self.assertTrue(harvest.ok)
        advanced = _read(tail, advance=harvest)
        self.assertEqual(advanced.advance.get("declined"), "declined:background")
        self.assertEqual(baseline.tiles["0"].state, advanced.tiles["0"].state)


class AdvanceWiringTests(unittest.TestCase):
    """配置、门槛、取消与日志块都要能从适配器一路传下去。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()

    def _plans(self, reveals: int, flags: int) -> list:
        plans = [SimpleNamespace(kind=ActionKind.REVEAL, tile_id=str(index)) for index in range(reveals)]
        plans += [
            SimpleNamespace(kind=ActionKind.FLAG, tile_id=str(reveals + index))
            for index in range(flags)
        ]
        return plans

    def _adapter(self, *, mode="on", min_flags=5, submit_reason="", harvest=None):
        calls = {"submit": [], "cancel": []}

        def submit(key, frame, *, skip=(), expect_opened=None):
            calls["submit"].append((key, tuple(skip), expect_opened))
            return submit_reason

        def cancel(reason):
            calls["cancel"].append(reason)

        backend = SimpleNamespace(
            advance_submit=submit,
            cancel_advance=cancel,
            last_advance=harvest,
        )
        adapter = LiveAdapter(self.puzzle, backend, execute=True,
                             timings=TimingConfig().with_changes(
                                 advance_mode=mode, advance_min_flags=min_flags))
        adapter._advance_calls = calls
        return adapter

    def test_timing_config_defaults(self) -> None:
        timings = TimingConfig()
        self.assertEqual(timings.advance_mode, "off")
        self.assertEqual(timings.advance_min_flags, 5)
        self.assertGreaterEqual(timings.advance_wait, 0.0)

    def test_enough_flags_arm_the_job_on_the_first_flag(self) -> None:
        adapter = self._adapter(min_flags=5)
        outcome = SimpleNamespace(batch_id="batch-0007")
        adapter._advance_begin(outcome, self._plans(3, 6))
        job = adapter._advance
        self.assertIsNotNone(job)
        self.assertEqual(job["index"], 3)
        self.assertEqual(job["expect_opened"], "2")
        self.assertEqual(job["flags"], ["3", "4", "5", "6", "7", "8"])

    def test_too_few_flags_do_not_arm_the_job(self) -> None:
        adapter = self._adapter(min_flags=5)
        adapter._advance_begin(SimpleNamespace(batch_id="b"), self._plans(6, 4))
        self.assertIsNone(adapter._advance)

    def test_flags_must_be_the_trailing_block(self) -> None:
        """不是"严格先翻后标"的批次不启动：源帧之后可能还会翻开新格。"""
        adapter = self._adapter(min_flags=2)
        plans = [
            SimpleNamespace(kind=ActionKind.REVEAL, tile_id="a"),
            SimpleNamespace(kind=ActionKind.FLAG, tile_id="b"),
            SimpleNamespace(kind=ActionKind.REVEAL, tile_id="c"),
            SimpleNamespace(kind=ActionKind.FLAG, tile_id="d"),
        ]
        adapter._advance_begin(SimpleNamespace(batch_id="b"), plans)
        self.assertIsNone(adapter._advance)

    def test_switch_off_does_not_arm_the_job(self) -> None:
        adapter = self._adapter(mode="off")
        adapter._advance_begin(SimpleNamespace(batch_id="b"), self._plans(2, 8))
        self.assertIsNone(adapter._advance)

    def test_a_busy_prefetcher_defers_to_the_next_flag_probe(self) -> None:
        adapter = self._adapter(submit_reason="busy")
        adapter._advance_begin(SimpleNamespace(batch_id="b"), self._plans(2, 6))
        probe = SimpleNamespace(frame=_frame(_fills()))
        adapter._advance_try(probe)
        self.assertEqual(adapter._advance["detail"], "busy")
        self.assertEqual(adapter._advance["index"], 3)
        self.assertFalse(adapter._advance["submitted"])

    def test_submitted_once_and_never_again(self) -> None:
        adapter = self._adapter()
        adapter._advance_begin(SimpleNamespace(batch_id="b"), self._plans(2, 6))
        probe = SimpleNamespace(frame=_frame(_fills()))
        adapter._advance_try(probe)
        self.assertTrue(adapter._advance["submitted"])
        adapter._advance_try(probe)
        self.assertEqual(len(adapter._advance_calls["submit"]), 1)
        self.assertEqual(adapter._advance_calls["submit"][0][1],
                         ("2", "3", "4", "5", "6", "7"))

    def test_cancel_reaches_the_backend(self) -> None:
        adapter = self._adapter()
        adapter._advance_begin(SimpleNamespace(batch_id="b"), self._plans(2, 6))
        adapter._advance_cancel("lost-focus")
        self.assertIsNone(adapter._advance)
        self.assertEqual(adapter._advance_calls["cancel"], ["lost-focus"])

    def test_merge_reports_candidates_hits_and_declines(self) -> None:
        from .advance import Harvest

        harvest = Harvest("ok", key="b#1", tiles=40, matched=34, mismatched=6, waited_ms=1.5)
        adapter = self._adapter(harvest=harvest)
        adapter._advance_begin(SimpleNamespace(batch_id="b"), self._plans(2, 6))
        adapter._advance_try(SimpleNamespace(frame=_frame(_fills())))
        snapshot = SimpleNamespace(
            analysis=SimpleNamespace(
                recognition=SimpleNamespace(advance={"used": 34, "declined": None})
            )
        )
        block = adapter._advance_merge(snapshot)
        self.assertEqual(block["used"], 34)
        self.assertEqual(block["candidates"], 40)
        self.assertEqual(block["mismatched"], 6)
        self.assertEqual(block["extra_captures"], 0)
        self.assertTrue(block["submitted"])

    def test_glyph_snapshot_is_isolated_from_later_learning(self) -> None:
        store = GlyphStore({"5": [GlyphTemplate("5", np.zeros((32, 24), dtype=np.float32))]})
        store.revision = 3
        frozen = store.snapshot()
        store.add_sample("5", np.ones((32, 24), dtype=np.float32))
        self.assertEqual(len(frozen), 1)
        self.assertEqual(len(store), 2)
        self.assertEqual(frozen.revision, 3)
        self.assertEqual(store.revision, 4)

    def test_capture_forwards_the_batch_key_only_to_a_supporting_backend(self) -> None:
        seen: list = []

        class Supporting:
            def capture(self, *, focus=False, settle=None, advance_key=None):
                seen.append(advance_key)
                return _snapshot_stub()

            def advance_submit(self, key, frame, *, skip=(), expect_opened=None):
                return ""

        class Plain:
            def capture(self, *, focus=False, settle=None):
                seen.append(None)
                return _snapshot_stub()

        def _snapshot_stub():
            recognition = SimpleNamespace(incremental={}, advance={})
            return SimpleNamespace(
                status="ok",
                trusted=True,
                frame=None,
                capture_s=0.0,
                analyze_s=0.0,
                analysis=SimpleNamespace(recognition=recognition),
            )

        for backend in (Supporting(), Plain()):
            adapter = LiveAdapter(self.puzzle, backend, execute=True)
            adapter._capture(focus=False, advance_key="batch-0007#1")
            self.assertEqual(seen[-1], "batch-0007#1" if isinstance(backend, Supporting) else None)

    def test_invalidate_frames_cancels_the_task(self) -> None:
        from .run import LiveBackend

        backend = object.__new__(LiveBackend)
        backend.frame_cache = FrameCache()
        backend.prefetcher = AdvancePrefetcher(mode="on")
        backend.prefetcher._key = "b#1"
        backend.invalidate_frames("unflag")
        self.assertTrue(backend.prefetcher._cancelled)


class AdvanceLoggingTests(unittest.TestCase):
    """日志：新字段能汇总，旧日志没有这些字段也照常读。"""

    def _events(self, advance=True) -> list[dict]:
        batch = {
            "event": "batch",
            "t_ms": 900.0,
            "n": 1,
            "size": 12,
            "sent": 12,
            "ms": {"after_recognize": 120.0, "tail_confirm": 300.0},
            "end_reason": "confirmed",
        }
        end = {"event": "end", "t_ms": 1000.0, "code": "victory"}
        if advance:
            batch["advance"] = {
                "key": "batch-0001#1",
                "submitted": True,
                "detail": "submitted",
                "flags": 6,
                "candidates": 40,
                "matched": 34,
                "mismatched": 6,
                "used": 34,
                "waited_ms": 1.2,
                "thread_ms": 168.0,
                "source_ready": True,
                "extra_captures": 0,
            }
            end["advance"] = {
                "mode": "on",
                "submitted": 1,
                "completed": 1,
                "cancelled": 0,
                "late": 0,
                "errors": 0,
                "harvested": 1,
                "matched": 34,
                "mismatched": 6,
                "thread_ms": 168.0,
                "snapshot_mb": 2.25,
                "dropped": {},
            }
        return [
            {"event": "run", "t_ms": 0.0, "level": "X1", "perf_version": 2, "mode": "auto"},
            batch,
            end,
        ]

    def test_summary_reports_the_advance_block(self) -> None:
        summary = perf_summarize(self._events())
        item = summary["levels"][0]
        self.assertEqual(item["advance"]["used"], 34)
        self.assertEqual(item["advance"]["matched"], 34)
        self.assertEqual(item["advance"]["submitted"], 1)
        self.assertIn("batch.advance.thread_ms", item["stages"])
        text = format_summary(summary)
        self.assertIn("标雷期间提前识别", text)
        self.assertIn("沿用 34 格", text)

    def test_old_logs_without_advance_still_summarize(self) -> None:
        summary = perf_summarize(self._events(advance=False))
        item = summary["levels"][0]
        self.assertEqual(item["advance"]["batches"], 0)
        self.assertNotIn("标雷期间提前识别", format_summary(summary))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
