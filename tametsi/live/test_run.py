"""阶段 3/4 回归：点击前整帧复核、点击后待复核、失焦暂停、逐步事件与胜利识别。

这些用例完全模拟点击器与截图序列，不需要打开游戏窗口。
"""

from __future__ import annotations

import json
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

from tametsi.live.calibration import Calibration
from tametsi.live.evidence import EvidenceLookupError
from tametsi.live.input import send_click
from tametsi.live.recognize import (
    ClueReading,
    Recognition,
    ReviewItem,
    TileReading,
    TileState,
)
from tametsi.live.report import AnalysisResult
from tametsi.live import run as run_module
from tametsi.live.run import (
    LiveAdapter,
    LiveBackend,
    LiveSnapshot,
    SessionStop,
    audit_trajectory,
    run_continuous,
)
from tametsi.live.session import StepController
from tametsi.live.step import BatchProbe, Feedback, PreflightCheck
from tametsi.live.theme import DEFAULT_THEME
from tametsi.live.timing import TimingConfig
from tametsi.live.victory import WIN_BG, detect_victory
from tametsi.live.window import (
    PressTargetError,
    WindowInfo,
    require_press_target,
)
from tametsi.pos_det import ClueLine, Puzzle, Tile
from tametsi.solver import Action, ActionKind, Observation

FRAME_SIZE = (200, 200)
POLYGON = ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0))
# 模拟回归里把等待压到 0，脚本后端本来就不需要真实等待。
TEST_TIMING = TimingConfig(
    initial_settle=0.0,
    locate_settle=0.0,
    hold=0.0,
    after_settle=0.0,
    after_retry_settle=0.0,
    after_retry_delay=0.0,
    feedback_interval=0.0,
    feedback_budget=0.0,
    victory_settle=0.0,
    victory_interval=0.0,
    batch_size=1,
)
# 阶段 5：同一份证明快照里连续派发两个动作。
BATCH_TIMING = TEST_TIMING.with_changes(batch_size=2)


def _puzzle() -> Puzzle:
    tiles = (
        Tile(
            "a",
            (0.0, 0.0),
            POLYGON,
            ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)),
            ("b",),
        ),
        Tile(
            "b",
            (10.0, 0.0),
            POLYGON,
            ((10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)),
            ("a",),
        ),
    )
    line = ClueLine(("a", "b"), (5.0, -3.0), 0.0, 1.0, False, ("a", "b"))
    return Puzzle("synthetic", "Synthetic", tiles, (), (line,), source="synthetic.puz")


def _calibration(puzzle: Puzzle) -> Calibration:
    return Calibration(
        puzzle_id=puzzle.id,
        client_size=FRAME_SIZE,
        scale=5.0,
        offset=(10.0, 10.0),
        method="test",
    )


def _recognition(
    puzzle: Puzzle,
    calibration: Calibration,
    *,
    status: str = "ok",
    opened: dict[str, int] | None = None,
    flags: tuple[str, ...] = (),
    questions: tuple[str, ...] = (),
    confirmed: tuple[str, ...] | None = None,
    counts: dict[str, int] | None = None,
    review: tuple[ReviewItem, ...] = (),
    excluded: tuple[ReviewItem, ...] = (),
    clues: dict[str, ClueReading] | None = None,
    stats: dict | None = None,
) -> Recognition:
    opened = opened or {}
    tiles = {}
    for tile in puzzle.tiles:
        if tile.id in opened:
            value = opened[tile.id]
            tiles[tile.id] = TileReading(
                tile.id, TileState.OPENED, value, "" if value == 0 else str(value), 0.99
            )
        elif tile.id in flags:
            tiles[tile.id] = TileReading(tile.id, TileState.FLAGGED)
        elif tile.id in questions:
            tiles[tile.id] = TileReading(tile.id, TileState.QUESTION)
        else:
            tiles[tile.id] = TileReading(tile.id, TileState.UNOPENED)
    mines = frozenset(flags if confirmed is None else confirmed)
    observation = Observation(opened, {"total": 0} if counts is None else counts, mines)
    return Recognition(
        puzzle_id=puzzle.id,
        client_size=calibration.client_size,
        theme=DEFAULT_THEME,
        calibration=calibration,
        tiles=tiles,
        clues=clues or {},
        counts={},
        review=review,
        observation=observation,
        stats=stats or {},
        status=status,
        excluded=excluded,
    )


def _snapshot(
    puzzle: Puzzle,
    calibration: Calibration,
    *,
    status: str = "ok",
    opened: dict[str, int] | None = None,
    flags: tuple[str, ...] = (),
    questions: tuple[str, ...] = (),
    confirmed: tuple[str, ...] | None = None,
    counts: dict[str, int] | None = None,
    clues: dict[str, ClueReading] | None = None,
    stats: dict | None = None,
    review: tuple[ReviewItem, ...] | None = None,
    excluded: tuple[ReviewItem, ...] | None = None,
    frame: np.ndarray | None = None,
) -> LiveSnapshot:
    if review is None:
        review = (ReviewItem("frame", "board", "模拟待复核"),) if status != "ok" else ()
    if excluded is None:
        excluded = (ReviewItem("tile", "a", "模拟扣下读数"),) if status != "ok" else ()
    if frame is None:
        frame = np.zeros((FRAME_SIZE[1], FRAME_SIZE[0], 3), dtype=np.uint8)
    recognition = _recognition(
        puzzle,
        calibration,
        status=status,
        opened=opened,
        flags=flags,
        questions=questions,
        confirmed=confirmed,
        counts=counts,
        review=review,
        excluded=excluded,
        clues=clues,
        stats=stats,
    )
    return LiveSnapshot(
        frame=frame,
        analysis=AnalysisResult(
            puzzle=puzzle,
            frame=frame,
            calibration=calibration,
            recognition=recognition,
            frame_source="scripted",
        ),
        window=None,
        capture_s=0.01,
        analyze_s=0.01,
    )


class ScriptedBackend:
    """按脚本返回截图，并统计真实“点击”次数。"""

    def __init__(
        self,
        snapshots: list[LiveSnapshot],
        *,
        raise_on_capture: int | None = None,
    ) -> None:
        self.snapshots = list(snapshots)
        self.last: LiveSnapshot | None = None
        self.clicks = 0
        self.capture_calls = 0
        self.raise_on_capture = raise_on_capture
        self.on_pause = None
        self.timings = TEST_TIMING
        self.wait_focus_calls = 0

    def capture(self, *, focus: bool = False, settle: float | None = 0.0) -> LiveSnapshot:
        self.capture_calls += 1
        if self.capture_calls == self.raise_on_capture:
            raise SessionStop("lost-focus", "模拟失焦")
        if self.snapshots:
            self.last = self.snapshots.pop(0)
        elif self.last is None:
            raise AssertionError("脚本没有提供任何截图")
        return self.last

    def preflight(self, plan, fresh):
        return [PreflightCheck("stub", True, "模拟预检通过")], None

    def click(self, plan, *, on_press=None, guard=None) -> tuple[int, int]:
        if guard is not None:
            guard()
        self.clicks += 1
        if on_press is not None:
            # 与生产路径同一时钟（``input.send_click`` 已改用 latency.now()）。
            from .latency import now as press_now

            on_press(press_now())
        return (int(plan.client_point[0]), int(plan.client_point[1]))

    def probe(self, plan) -> BatchProbe:
        snapshot = self.capture()
        reading = snapshot.analysis.recognition.tiles.get(plan.tile_id)
        return BatchProbe(
            ok=True,
            tile_id=plan.tile_id,
            reading=reading,
            capture_s=0.004,
            read_s=0.002,
        )

    def wait_focus(self, timeout: float) -> bool:
        self.wait_focus_calls += 1
        return True

    def await_feedback(self, plan) -> Feedback:
        frame = self.last.frame if self.last is not None else None
        if plan.kind is ActionKind.REVEAL:
            reading = TileReading(plan.tile_id, TileState.OPENED, 0, "", 0.99)
        elif plan.kind is ActionKind.UNFLAG:
            reading = TileReading(plan.tile_id, TileState.QUESTION, None, None, 1.0)
        else:
            reading = TileReading(plan.tile_id, TileState.FLAGGED, None, None, 1.0)
        return Feedback(
            "confirmed", 1, frame, reading, "", 0.02, interval=0.01, capture_s=0.01, read_s=0.005
        )

    def victory(self, frame):
        return run_module.background_victory(frame, _puzzle(), _calibration(_puzzle())) or detect_victory(frame)

    def await_victory(self, budget):
        snapshot = self.capture()
        return snapshot, self.victory(snapshot.frame)


class TimeoutBackend(ScriptedBackend):
    """点击后始终收不到反馈，用于验证超时后不追加点击。"""

    def await_feedback(self, plan) -> Feedback:
        frame = self.last.frame if self.last is not None else None
        return Feedback("timeout", 3, frame, None, "模拟反馈超时", 1.0)


class PressGuardBackend(ScriptedBackend):
    """模拟“轻量核对之后、实际按下之前”失焦，并记录落点核对结果。"""

    def __init__(
        self,
        snapshots: list[LiveSnapshot],
        *,
        lose_at_press: int | None = None,
        receiver: int = 11,
        foreground: int = 11,
    ) -> None:
        super().__init__(snapshots)
        self.lose_at_press = lose_at_press
        self.receiver = receiver
        self.foreground = foreground
        self.last_press_target: dict | None = None
        self.press_checks: list[dict] = []

    def press_guard(self, plan):
        def guard() -> None:
            lose = self.lose_at_press is not None and len(self.press_checks) + 1 == self.lose_at_press
            info = {
                "ok": not lose,
                "point": [int(round(plan.client_point[0])), int(round(plan.client_point[1]))],
                "client_point": [round(plan.client_point[0], 2), round(plan.client_point[1], 2)],
                "foreground": self.foreground,
                "receiver": self.receiver,
                "root": self.receiver,
                "baseline": 11,
                "is_child": self.receiver == 11,
                "inside_client": True,
                "code": "lost-focus" if lose else None,
                "detail": "模拟按下前失焦" if lose else "落点由目标窗口接收",
            }
            self.last_press_target = info
            self.press_checks.append(info)
            if lose:
                raise SessionStop("lost-focus", "模拟按下前失焦")

        return guard

    def click(self, plan, *, on_press=None, guard=None) -> tuple[int, int]:
        if guard is not None:
            guard()
        return super().click(plan, on_press=on_press)


def _victory_frame(*, button: bool = True, occlude: bool = False) -> np.ndarray:
    """合成一帧“胜利”画面：WIN_BG 背景 + 浅色棋盘 + 右侧三角按钮。"""
    height, width = 768, 1024
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[:, :] = WIN_BG
    frame[100:660, 220:800] = (48, 32, 60)
    if button:
        x0, x1 = int(width * 0.92), int(width * 0.97)
        y0, y1 = int(height * 0.46), int(height * 0.54)
        for y in range(y0, y1):
            progress = (y - y0) / max(1, y1 - y0 - 1)
            width_px = int((x1 - x0) * (1 - abs(progress - 0.5) * 2))
            frame[y, x0 : x0 + width_px] = (100, 100, 200)
    if occlude:
        frame[int(height * 0.40) : int(height * 0.60), int(width * 0.88) : width] = (30, 30, 30)
    return frame


class ContinuousRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def test_incremental_mismatch_cannot_be_hidden_by_hover_retry(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        verify = _snapshot(self.puzzle, self.calibration, status="needs-review")
        verify.analysis.recognition.incremental.update(
            mode="on", audit={"diff_tiles": 1, "diff_samples": ["7"]}
        )
        backend = ScriptedBackend([opening, verify, opening])
        report = run_continuous(self.puzzle, backend, execute=True, save_artifacts=False)
        self.assertEqual(backend.clicks, 0)
        self.assertEqual(backend.capture_calls, 2)
        self.assertEqual(report.stop, "incremental-audit")

    def test_missing_clue_area_before_click_produces_zero_clicks(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        # 点击前最新帧缺少提示区：整帧待复核，目标格本身仍未翻开。
        verify = _snapshot(self.puzzle, self.calibration, status="needs-review")
        backend = ScriptedBackend([opening, verify])

        report = run_continuous(
            self.puzzle, backend, execute=True, save_artifacts=False
        )

        self.assertEqual(backend.clicks, 0)
        self.assertEqual(report.stop, "needs-review")
        self.assertEqual(report.totals["actions"], 0)
        self.assertTrue(report.steps)
        self.assertIsNone(report.steps[0].click)
        self.assertEqual(report.steps[0].action["tile_id"], "a")

    def test_clue_conflict_before_click_produces_zero_clicks(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        # 画面高置信读数 2 与布局公开绝对值 1 矛盾：该线索被扣下，整帧待复核。
        conflict = ClueReading(
            key="line:0",
            value=1,
            text="2",
            pixel=(5.0, -3.0),
            confidence=0.94,
            note=(
                "画面读数 2（绝对 2，置信度 0.94）与布局公开值 1 矛盾；"
                "已暂停，未发送任何输入"
            ),
            source="file",
            public_value=1,
            conflict=True,
        )
        review = (ReviewItem("clue", "line:0", conflict.note),)
        excluded = (ReviewItem("clue", "line:0", "线索冲突，读数未进入观察"),)
        verify = _snapshot(
            self.puzzle,
            self.calibration,
            status="needs-review",
            clues={"line:0": conflict},
            stats={"clue_conflict": 1},
            review=review,
            excluded=excluded,
        )
        backend = ScriptedBackend([opening, verify])

        report = run_continuous(
            self.puzzle, backend, execute=True, save_artifacts=False
        )

        self.assertEqual(backend.clicks, 0)
        self.assertEqual(report.stop, "needs-review")
        self.assertEqual(report.totals["actions"], 0)
        self.assertTrue(report.steps)
        self.assertIsNone(report.steps[0].click)
        self.assertEqual(report.steps[0].action["tile_id"], "a")
        # 冲突线索保留公开值与画面候选，但不进入观察。
        reading = verify.analysis.recognition.clues["line:0"]
        self.assertTrue(reading.conflict)
        self.assertEqual(reading.value, 1)
        self.assertEqual(reading.public_value, 1)
        self.assertEqual(reading.source, "file")
        self.assertNotIn("line:0", verify.analysis.recognition.observation.open_clues)
        self.assertEqual(verify.analysis.recognition.stats.get("clue_conflict"), 1)

    def test_review_after_click_keeps_the_single_executed_click(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        verify = _snapshot(self.puzzle, self.calibration)
        # 目标格已经翻开（点击生效），但整帧因为提示区缺失而待复核。
        after = _snapshot(
            self.puzzle,
            self.calibration,
            status="needs-review",
            opened={"a": 0},
        )
        backend = ScriptedBackend([opening, verify, after])

        report = run_continuous(
            self.puzzle, backend, execute=True, save_artifacts=False
        )

        self.assertEqual(backend.clicks, 1)
        self.assertEqual(report.stop, "after-review")
        self.assertEqual(report.totals["actions"], 1)
        self.assertEqual(report.steps[0].confirmed["state"], TileState.OPENED.value)
        self.assertEqual(report.steps[0].confirmed["tile_id"], "a")
        self.assertIsNotNone(report.steps[0].click)

    def test_feedback_timeout_recovers_from_trusted_full_frame(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        after = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        backend = TimeoutBackend([opening, opening, after])
        adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=TEST_TIMING)
        adapter.observe()
        adapter.apply((Action(ActionKind.REVEAL, "a"),))
        self.assertEqual(backend.clicks, 1)
        self.assertIsNone(adapter.last_apply.stop)
        self.assertTrue(adapter.last_apply.verification["confirmed_by_full_frame"])
        self.assertEqual(adapter.last_apply.confirmed["tile_id"], "a")

    def test_feedback_timeout_stops_without_extra_clicks(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        verify = _snapshot(self.puzzle, self.calibration)
        backend = TimeoutBackend([opening, verify])

        report = run_continuous(
            self.puzzle, backend, execute=True, save_artifacts=False
        )

        self.assertEqual(backend.clicks, 1)
        self.assertEqual(report.stop, "timeout")
        self.assertEqual(report.totals["actions"], 1)
        self.assertEqual(len(report.steps), 1)

    def test_continuous_run_reports_its_perf_log_file(self) -> None:
        """一局结束后 ``report.totals["perf"]`` 给出可直接交回的 JSONL 路径。"""
        opening = _snapshot(self.puzzle, self.calibration)
        verify = _snapshot(self.puzzle, self.calibration)
        backend = TimeoutBackend([opening, verify])

        report = run_continuous(self.puzzle, backend, execute=True, save_artifacts=False)

        perf = report.totals["perf"]
        self.assertTrue(perf["path"], "连续运行必须给出性能日志路径")
        path = Path(perf["path"])
        self.addCleanup(path.unlink)
        self.assertTrue(path.is_file())
        self.assertGreater(perf["events"], 0)
        self.assertEqual(perf["failures"], 0)
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertIn('"event": "run"', lines[0])
        self.assertIn('"event": "end"', lines[-1])
        self.assertIn('"code": "timeout"', lines[-1])

    def test_victory_detection_needs_background_and_button(self) -> None:
        normal = np.zeros((768, 1024, 3), dtype=np.uint8)
        normal[:, :] = (20, 0, 35)
        normal[100:660, 220:800] = (48, 32, 60)
        self.assertFalse(detect_victory(normal).confirmed)

        pure = np.zeros((768, 1024, 3), dtype=np.uint8)
        pure[:, :] = WIN_BG
        # 纯 WIN_BG 帧背景完全达标，但没有右侧三角按钮，必须拒绝。
        self.assertFalse(detect_victory(pure).confirmed)

        self.assertTrue(detect_victory(_victory_frame()).confirmed)
        self.assertFalse(detect_victory(_victory_frame(occlude=True)).confirmed)

    def test_audit_replays_each_action_from_the_saved_observation(self) -> None:
        trajectory = {
            "steps": [
                {
                    "index": 1,
                    "observation_before": {
                        "open_clues": {},
                        "clue_counts": {"total": 0},
                        "confirmed_mines": [],
                    },
                    "action": {"kind": "reveal", "tile_id": "a"},
                }
            ]
        }
        audit = audit_trajectory(trajectory, self.puzzle)
        self.assertTrue(audit["all_proven"])
        # 合成布局没有雷位：离线对照必须明确标为不可用，不能把无雷布局当成答案。
        self.assertFalse(audit["offline"]["available"])
        self.assertEqual(audit["offline"]["status"], "unavailable")
        self.assertIsNone(audit["offline"]["rounds"])

        forged = {
            "steps": [
                {
                    "index": 1,
                    "observation_before": {
                        "open_clues": {},
                        "clue_counts": {"total": 0},
                        "confirmed_mines": [],
                    },
                    "action": {"kind": "flag", "tile_id": "b"},
                }
            ]
        }
        self.assertFalse(audit_trajectory(forged, self.puzzle)["all_proven"])

    def test_offline_compare_needs_trusted_answers_and_opening_state(self) -> None:
        base = _puzzle()
        answered = Puzzle(
            "answered",
            "Answered",
            tuple(replace(tile, has_mine=(tile.id == "b")) for tile in base.tiles),
            (),
            base.clue_lines,
            source="fixture.puz",
        )
        trajectory = {
            "steps": [
                {
                    "index": 1,
                    "observation_before": {
                        "open_clues": {},
                        "clue_counts": {"total": 0},
                        "confirmed_mines": [],
                    },
                    "action": {"kind": "reveal", "tile_id": "a"},
                }
            ]
        }
        audit = audit_trajectory(trajectory, answered)
        self.assertTrue(audit["offline"]["available"])
        self.assertIsNotNone(audit["offline"]["rounds"])
        # 主线导出不记录 REVEALED/SECRET：即便显式保留了雷位，也不能当离线基线。
        preset = Puzzle(
            "MAIN020", "20: Comb", answered.tiles, (), answered.clue_lines, source="preset:20"
        )
        preset_audit = audit_trajectory(trajectory, preset)
        self.assertFalse(preset_audit["offline"]["available"])
        self.assertEqual(preset_audit["offline"]["status"], "unavailable")


class BatchExecutionTests(unittest.TestCase):
    """阶段 5：同一份证明快照的批量派发、批尾确认与批中失焦。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def test_persistent_tile_review_rechecks_without_reclicking(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        bad = _snapshot(
            self.puzzle, self.calibration, status="needs-review", opened={"a": 0},
            review=(ReviewItem("tile", "b", "字符模板匹配失败"),), excluded=(),
        )
        good = _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0})
        for final in (good, bad):
            with self.subTest(status=final.status):
                backend = ScriptedBackend([opening] * 4 + [bad] * BATCH_TIMING.after_attempts + [final])
                adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
                adapter.observe()
                adapter.apply(
                    (Action(ActionKind.REVEAL, "a"), Action(ActionKind.REVEAL, "b")),
                    action_ids=["act-0001", "act-0002"], batch_id="batch-0001", proof_id="snap-0001",
                )
                self.assertEqual(backend.clicks, 2)
                self.assertIs(adapter.review_retry[0], bad)
                self.assertIs(adapter.last_apply.after_snapshot, final)
                self.assertEqual(adapter.last_apply.stop, None if final.trusted else "after-review")

    def test_complete_board_with_missing_hud_wins_without_next_button(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration, counts={"total": 0, "line:0": 0})
        final = _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0},
                          counts={"line:0": 0}, frame=_victory_frame(button=False))
        backend = ScriptedBackend([opening] * 4 + [final])
        backend.clear_batch_hover = mock.Mock()
        controller = StepController(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
        plan = controller.prepare(limit=None)
        event = controller.execute_batch(plan["batch"]["batch_id"])
        self.assertEqual(event["type"], "batch_confirm")
        self.assertTrue(event["victory"]["confirmed"])
        self.assertGreater(event["victory"]["samples"]["background_fraction"], 0.55)
        self.assertEqual(event["observation_after"]["clue_counts"]["total"], 0)
        self.assertEqual(backend.clicks, 2)
        backend.clear_batch_hover.assert_not_called()

    def test_buttonless_victory_occludes_part_of_final_batch(self) -> None:
        prior = Observation({}, {"total": 0, "line:0": 0})
        actions = tuple(Action(ActionKind.REVEAL, key) for key in ("a", "b"))
        snap = _snapshot(self.puzzle, self.calibration, opened={"a": 0},
                         counts={"line:0": 0}, frame=_victory_frame(button=False))
        self.assertTrue(run_module.background_victory(snap.frame, self.puzzle, self.calibration))
        final = run_module.victory_observation(snap, prior, actions)
        self.assertEqual(final["open_clues"], {"a": 0, "b": 0})
        self.assertIsNone(run_module.victory_observation(snap, prior, actions[:1]))

    def test_bound_background_ignores_tiles_hud_and_arrow(self) -> None:
        cal = Calibration(puzzle_id=self.puzzle.id, client_size=FRAME_SIZE,
                          scale=48.0, offset=(32.0, 144.0), method="test")
        for color, expected in ((WIN_BG, True), ((20, 0, 35), False), ((255, 255, 255), False)):
            frame = np.full((768, 1024, 3), color, dtype=np.uint8)
            frame[144:624, 32:992] = (20, 0, 35) if expected else WIN_BG
            detection = run_module.background_victory(frame, self.puzzle, cal)
            self.assertEqual(bool(detection), expected)

    def test_inconsistent_tail_moves_once_and_never_reclicks(self) -> None:
        counts = {"total": 2, "line:0": 2}
        opening = _snapshot(self.puzzle, self.calibration, counts=counts)
        flags = ("a", "b")
        bad = _snapshot(self.puzzle, self.calibration, flags=flags, counts={"total": 2})
        good = _snapshot(self.puzzle, self.calibration, flags=flags, counts=counts)
        for final, stop in ((good, None), (bad, "inconsistent")):
            with self.subTest(stop=stop):
                backend = ScriptedBackend([opening] * 4 + [bad, final])
                backend.clear_batch_hover = mock.Mock(return_value=True)
                adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
                adapter.observe()
                adapter.apply(
                    tuple(Action(ActionKind.FLAG, key) for key in flags),
                    action_ids=["act-0001", "act-0002"], batch_id="batch-0001", proof_id="snap-0001",
                )
                outcome = adapter.last_apply
                backend.clear_batch_hover.assert_called_once_with(
                    bad, tuple(outcome.entries[-1]["click"]["screen_point"])
                )
                self.assertEqual(backend.clicks, 2)
                self.assertEqual(backend.capture_calls, 6)
                self.assertIs(outcome.after_snapshot, final)
                self.assertEqual(outcome.stop, stop)

    def test_batch_run_confirms_from_one_proof_snapshot(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),  # 开局观察
                _snapshot(self.puzzle, self.calibration),  # 批次开始前的完整验证
                _snapshot(self.puzzle, self.calibration),  # 第 1 个动作的轻量核对
                _snapshot(self.puzzle, self.calibration),  # 第 2 个动作的轻量核对
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),  # 批尾整帧
            ]
        )

        report = run_continuous(
            self.puzzle,
            backend,
            execute=True,
            timings=BATCH_TIMING,
            save_artifacts=False,
        )

        self.assertEqual(backend.clicks, 2)
        self.assertEqual(len(report.steps), 2)
        self.assertEqual({step.batch_id for step in report.steps}, {"batch-0001"})
        self.assertEqual({step.proof_id for step in report.steps}, {"snap-0001"})
        self.assertEqual([step.disposition for step in report.steps], ["confirmed", "confirmed"])
        self.assertEqual(report.steps[0].observation_before, report.steps[1].observation_before)
        self.assertIsNone(report.steps[0].press_interval_s)
        self.assertIsNotNone(report.steps[1].press_interval_s)
        self.assertIsNotNone(report.batches[0]["tail_confirm_s"])
        self.assertEqual(report.batches[0]["sent"], 2)
        self.assertEqual(report.batches[0]["skipped"], 0)
        # 9 -> 3：整帧识别与求解次数与动作数无关。
        self.assertEqual(report.totals["full_frame_recognitions"], 4)
        self.assertEqual(report.totals["solve_calls"], 3)
        self.assertEqual(report.totals["probes"], 2)
        audit = audit_trajectory(report.to_json(), self.puzzle)
        self.assertTrue(audit["all_proven"])
        self.assertEqual(audit["batches"][0]["actions"], 2)
        self.assertEqual(audit["batches"][0]["proven"], 2)

    def test_auto_opened_target_is_skipped_without_click(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                # 第 1 次翻格已经把 b 带开：第 2 次核对读到已翻开。
                _snapshot(self.puzzle, self.calibration, opened={"b": 1}),
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 1}),
            ]
        )
        adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
        adapter.observe()

        adapter.apply(
            (Action(ActionKind.REVEAL, "a"), Action(ActionKind.REVEAL, "b")),
            action_ids=["act-0001", "act-0002"],
            batch_id="batch-0001",
            proof_id="snap-0001",
        )

        outcome = adapter.last_apply
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(outcome.sent, 1)
        self.assertEqual(outcome.skipped, 1)
        self.assertEqual(
            [entry["disposition"] for entry in outcome.entries],
            ["confirmed", "auto-opened"],
        )
        self.assertEqual(outcome.entries[1]["confirmed"]["tile_id"], "b")
        self.assertEqual(outcome.stop, None)

    def test_existing_flag_is_not_toggled_by_right_click(self) -> None:
        counts = {"total": 2}
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration, counts=counts),
                _snapshot(self.puzzle, self.calibration, counts=counts),
                # a 已经插旗：右键再点会变成问号，必须跳过。
                _snapshot(self.puzzle, self.calibration, flags=("a",), counts=counts),
                _snapshot(self.puzzle, self.calibration, counts=counts),
                _snapshot(
                    self.puzzle, self.calibration, flags=("a", "b"), counts=counts
                ),
            ]
        )
        adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
        adapter.observe()

        adapter.apply(
            (Action(ActionKind.FLAG, "a"), Action(ActionKind.FLAG, "b")),
            action_ids=["act-0001", "act-0002"],
            batch_id="batch-0001",
            proof_id="snap-0001",
        )

        outcome = adapter.last_apply
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(outcome.skipped, 1)
        self.assertEqual(
            [entry["disposition"] for entry in outcome.entries],
            ["already-flagged", "confirmed"],
        )
        self.assertEqual(sorted(outcome.observation_after["confirmed_mines"]), ["a", "b"])

    def test_lost_focus_before_first_click_pauses_then_redispatch(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),  # 1 开局观察
                _snapshot(self.puzzle, self.calibration),  # 2 第 1 次批次验证
                _snapshot(self.puzzle, self.calibration),  # 3 核对时失焦（不消耗截图）
                _snapshot(self.puzzle, self.calibration),  # 4 恢复后重新验证
                _snapshot(self.puzzle, self.calibration),  # 5 第 1 个动作核对
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),  # 6 批尾
            ],
            raise_on_capture=3,
        )
        controller = StepController(
            self.puzzle, backend, execute=True, timings=BATCH_TIMING
        )

        plan = controller.prepare()
        self.assertEqual(plan["batch"]["size"], 2)
        self.assertEqual(plan["batch"]["actions"][1]["action_id"], "act-0002")
        result = controller.execute_batch(plan["batch"]["batch_id"])

        self.assertEqual(result["type"], "batch_confirm")
        self.assertEqual(backend.clicks, 2)
        self.assertEqual(backend.wait_focus_calls, 1)
        self.assertEqual(
            [event["type"] for event in controller.events], ["plan", "pause", "batch_confirm"]
        )
        self.assertEqual(controller.events[1]["code"], "lost-focus")

    def test_lost_focus_mid_batch_records_partial_dispatch(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
            ],
            raise_on_capture=4,  # 第 1 次点击后、第 2 个动作核对前失焦
        )
        controller = StepController(
            self.puzzle, backend, execute=True, timings=BATCH_TIMING
        )

        plan = controller.prepare()
        result = controller.execute_batch(plan["batch"]["batch_id"])

        self.assertEqual(result["type"], "pause")
        self.assertEqual(result["code"], "lost-focus")
        self.assertTrue(result.get("recoverable"))
        self.assertEqual(result["batch"]["sent"], 1)
        self.assertEqual(backend.clicks, 1)
        outcome = controller.last_outcome
        self.assertTrue(outcome.partial)
        self.assertEqual(outcome.sent, 1)
        self.assertEqual(outcome.unsent, 1)
        self.assertEqual(
            [entry["disposition"] for entry in outcome.entries], ["sent", "unsent"]
        )

    def test_batch_stops_when_target_state_is_unexpected(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration, flags=("a",)),
            ]
        )
        adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
        adapter.observe()

        adapter.apply(
            (Action(ActionKind.REVEAL, "a"), Action(ActionKind.REVEAL, "b")),
            action_ids=["act-0001", "act-0002"],
            batch_id="batch-0001",
            proof_id="snap-0001",
        )

        outcome = adapter.last_apply
        self.assertEqual(backend.clicks, 0)
        self.assertEqual(outcome.stop, "unexpected-target")
        self.assertEqual(outcome.unsent, 2)

    def test_press_target_is_checked_and_recorded_for_each_click(self) -> None:
        backend = PressGuardBackend(
            [
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),
            ]
        )
        adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
        adapter.observe()

        adapter.apply(
            (Action(ActionKind.REVEAL, "a"), Action(ActionKind.REVEAL, "b")),
            action_ids=["act-0001", "act-0002"],
            batch_id="batch-0001",
            proof_id="snap-0001",
        )

        outcome = adapter.last_apply
        self.assertEqual(backend.clicks, 2)
        self.assertEqual(len(backend.press_checks), 2)
        for entry in outcome.entries:
            target = entry["press_target"]
            self.assertTrue(target["ok"])
            self.assertEqual(target["receiver"], 11)
            self.assertEqual(target["point"], entry["click"]["screen_point"])
            self.assertEqual(
                target["client_point"], [round(value, 2) for value in entry["click"]["client_point"]]
            )

    def test_focus_loss_between_probe_and_press_blocks_the_click(self) -> None:
        backend = PressGuardBackend(
            [
                _snapshot(self.puzzle, self.calibration),  # 开局观察
                _snapshot(self.puzzle, self.calibration),  # 批次验证
                _snapshot(self.puzzle, self.calibration),  # 第 1 个动作的轻量核对
            ],
            lose_at_press=1,
            receiver=22,
            foreground=22,
        )
        adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
        adapter.observe()

        adapter.apply(
            (Action(ActionKind.REVEAL, "a"), Action(ActionKind.REVEAL, "b")),
            action_ids=["act-0001", "act-0002"],
            batch_id="batch-0001",
            proof_id="snap-0001",
        )

        outcome = adapter.last_apply
        # 轻量核对已通过，但按下前的落点核对发现该位置由别的窗口接收：一次都不按。
        self.assertEqual(backend.clicks, 0)
        self.assertEqual(len(backend.press_checks), 1)
        self.assertEqual(outcome.stop, "lost-focus")
        self.assertIn("按下前", outcome.stop_detail)
        self.assertEqual(outcome.sent, 0)
        self.assertEqual(outcome.unsent, 2)
        # 整批动作先登记成「未发送」：第一个动作按下前被拦截，两个动作都留在批事件里。
        self.assertEqual(
            [entry["disposition"] for entry in outcome.entries], ["unsent", "unsent"]
        )
        target = outcome.entries[0]["press_target"]
        self.assertFalse(target["ok"])
        self.assertEqual(target["receiver"], 22)
        self.assertEqual(target["baseline"], 11)
        self.assertEqual(target["code"], "lost-focus")

    def test_guard_failure_at_the_second_action_only_sends_the_first(self) -> None:
        """中途动作的按下前拦截：只发送第 1 个，第 2 个保持未发送。"""
        backend = PressGuardBackend(
            [
                _snapshot(self.puzzle, self.calibration),  # 开局观察
                _snapshot(self.puzzle, self.calibration),  # 批次验证
                _snapshot(self.puzzle, self.calibration),  # 第 1 个动作的轻量核对
                _snapshot(self.puzzle, self.calibration),  # 第 2 个动作的轻量核对
            ],
            lose_at_press=2,
            receiver=22,
            foreground=22,
        )
        adapter = LiveAdapter(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
        adapter.observe()

        adapter.apply(
            (Action(ActionKind.REVEAL, "a"), Action(ActionKind.REVEAL, "b")),
            action_ids=["act-0001", "act-0002"],
            batch_id="batch-0001",
            proof_id="snap-0001",
        )

        outcome = adapter.last_apply
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(outcome.sent, 1)
        self.assertEqual(outcome.unsent, 1)
        self.assertEqual(outcome.stop, "lost-focus")
        self.assertEqual(
            [entry["disposition"] for entry in outcome.entries], ["sent", "unsent"]
        )
        self.assertTrue(outcome.entries[0]["press_target"]["ok"])
        self.assertFalse(outcome.entries[1]["press_target"]["ok"])


class LiveBackendPressGuardTests(unittest.TestCase):
    """阶段 14：真实后端把计划的画布目标交给按下前核对，并转成可停止的会话事件。"""

    def _backend(self) -> LiveBackend:
        backend = LiveBackend.__new__(LiveBackend)
        backend.baseline = WindowInfo(
            hwnd=657664,
            pid=36500,
            title="Tametsi",
            class_name="SunAwtFrame",
            window_rect=(1361, 445, 2391, 1242),
            client_size=(1024, 768),
            client_origin=(1364, 471),
        )
        backend.canvas_size = (1024, 768)
        backend.canvas_offset = (0, 0)
        backend.last_press_target = None
        return backend

    def _plan(self):
        plan = mock.Mock()
        plan.screen_point = (1742, 721)
        plan.client_point = (378.0, 250.0)
        return plan

    def test_guard_compares_the_prepared_canvas_target(self) -> None:
        with mock.patch.object(
            run_module,
            "require_press_target",
            return_value={"ok": True, "drift": [0.0, 0.0]},
        ) as fn:
            self._backend().press_guard(self._plan())()
        self.assertEqual(fn.call_args.kwargs["expect_canvas"], (378.0, 250.0))
        self.assertEqual(fn.call_args.kwargs["canvas_size"], (1024, 768))
        self.assertEqual(fn.call_args.args[1:3], (1742, 721))

    def test_moved_window_becomes_a_session_stop_without_pressing(self) -> None:
        backend = self._backend()
        with mock.patch.object(
            run_module,
            "require_press_target",
            side_effect=PressTargetError(
                "window-changed",
                "落点已偏离计划目标",
                {"ok": False, "client_point": [448.0, 300.0]},
            ),
        ):
            with self.assertRaises(SessionStop) as caught:
                backend.press_guard(self._plan())()
        self.assertEqual(caught.exception.code, "window-changed")
        self.assertIn("偏离计划目标", caught.exception.detail)
        self.assertEqual(backend.last_press_target["client_point"], [448.0, 300.0])


class SnapshotFromFrameTests(unittest.TestCase):
    """阶段 4A：候选试绑在冻结帧上识别，不抓新图、不写计数缓存。"""

    def test_analyze_uses_the_frozen_frame_without_saving_caches(self) -> None:
        backend = LiveBackend.__new__(LiveBackend)
        backend.puzzle = mock.Mock()
        backend.baseline = mock.Mock()
        backend.calibration = mock.Mock()
        backend.theme = None
        backend.glyphs = None
        backend.count_cache = mock.Mock()
        backend.column_countdown = False
        backend.frame_cache = None
        backend.last_background = None
        backend.geometry = ("old",)
        backend.timings = mock.Mock(background_fast=True, background_probe=False)
        recognition = mock.Mock(background=(7, 8, 9))
        image = np.zeros((2, 2, 3), dtype=np.uint8)
        # 经过真实 analyze，防止冻结帧参数与识别接口再次脱节。
        with mock.patch("tametsi.live.report.recognize", autospec=True, return_value=recognition) as recognize:
            snapshot = backend.snapshot_from_frame(
                image, captured_at=5.0, geometry="frozen"
            )
        self.assertIs(snapshot.analysis.recognition, recognition)
        self.assertEqual(snapshot.geometry, "frozen")
        self.assertEqual(snapshot.captured_at, 5.0)
        self.assertEqual(snapshot.source, "frozen")
        self.assertEqual(backend.last_background, (7, 8, 9))
        self.assertIs(recognize.call_args.args[1], image)
        self.assertFalse(recognize.call_args.kwargs["save_cache"])
        self.assertIsNone(recognize.call_args.kwargs["advance"])


class CancelBackend(ScriptedBackend):
    """第 N 次点击之后立刻请求暂停，模拟用户在批次派发中途按下暂停。"""

    def __init__(self, snapshots, *, cancel_after: int) -> None:
        super().__init__(snapshots)
        self.cancel_after = cancel_after
        self.controller = None

    def click(self, plan, *, on_press=None, guard=None) -> tuple[int, int]:
        result = super().click(plan, on_press=on_press, guard=guard)
        if self.clicks >= self.cancel_after and self.controller is not None:
            self.controller.request_stop()
        return result


class CancelMidBatchTests(unittest.TestCase):
    """阶段 8：暂停打断的批次要把已发送/未发送逐条留在事件里。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def test_cancel_mid_batch_keeps_every_action_in_the_event(self) -> None:
        backend = CancelBackend(
            [
                _snapshot(self.puzzle, self.calibration),  # 开局观察
                _snapshot(self.puzzle, self.calibration),  # 批次验证
                _snapshot(self.puzzle, self.calibration),  # 第 1 个动作核对
                _snapshot(self.puzzle, self.calibration, opened={"a": 0}),  # 批尾
            ],
            cancel_after=1,
        )
        controller = StepController(
            self.puzzle, backend, execute=True, timings=BATCH_TIMING
        )
        backend.controller = controller

        plan = controller.prepare()
        event = controller.execute_batch(plan["batch"]["batch_id"])

        self.assertEqual(event["type"], "pause")
        self.assertEqual(event["code"], "cancelled")
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(event["batch"]["sent"], 1)
        self.assertEqual(event["batch"]["unsent"], 1)
        self.assertEqual(
            [item["disposition"] for item in event["batch"]["actions"]],
            ["confirmed", "unsent"],
        )
        self.assertEqual(
            [item["action_id"] for item in event["batch"]["actions"]],
            ["act-0001", "act-0002"],
        )
        self.assertEqual(
            event["batch"]["actions"][1]["action"], {"kind": "reveal", "tile_id": "b"}
        )
        self.assertIsNotNone(event["observation_after"])

    def test_same_prepared_batch_cannot_be_executed_twice(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),
            ]
        )
        controller = StepController(
            self.puzzle, backend, execute=True, timings=BATCH_TIMING
        )

        plan = controller.prepare()
        batch_id = plan["batch"]["batch_id"]
        first = controller.execute_batch(batch_id)
        second = controller.execute_batch(batch_id)

        self.assertEqual(first["type"], "batch_confirm")
        self.assertEqual(second["type"], "pause")
        self.assertEqual(second["code"], "no-plan")
        self.assertEqual(backend.clicks, 2)


class SharedProofAuditTests(unittest.TestCase):
    """阶段 6：同批 proof_id 与冻结观察必须真正核对，而不是直接写 True。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()

    def _trajectory(self) -> dict:
        observation = {
            "open_clues": {},
            "clue_counts": {"total": 0},
            "confirmed_mines": [],
        }
        return {
            "steps": [
                {
                    "index": 1,
                    "action_id": "act-0001",
                    "batch_id": "batch-0001",
                    "proof_id": "snap-0001",
                    "observation_before": json.loads(json.dumps(observation)),
                    "action": {"kind": "reveal", "tile_id": "a"},
                },
                {
                    "index": 2,
                    "action_id": "act-0002",
                    "batch_id": "batch-0001",
                    "proof_id": "snap-0001",
                    "observation_before": json.loads(json.dumps(observation)),
                    "action": {"kind": "reveal", "tile_id": "b"},
                },
            ]
        }

    def test_consistent_batch_passes_shared_check(self) -> None:
        audit = audit_trajectory(self._trajectory(), self.puzzle)
        self.assertTrue(audit["all_proven"])
        self.assertTrue(audit["shared_consistent"])
        self.assertTrue(audit["ok"])
        group = audit["batches"][0]
        self.assertEqual(group["proof_ids"], ["snap-0001"])
        self.assertEqual(len(group["observation_ids"]), 1)
        self.assertTrue(group["shared_proof_id"])
        self.assertTrue(group["shared_observation"])

    def test_replaced_proof_id_is_reported(self) -> None:
        trajectory = self._trajectory()
        trajectory["steps"][1]["proof_id"] = "snap-9999"
        audit = audit_trajectory(trajectory, self.puzzle)
        group = audit["batches"][0]
        self.assertFalse(group["shared_proof_id"])
        self.assertFalse(group["shared_consistent"])
        self.assertTrue(group["shared_observation"])
        self.assertEqual(group["proof_ids"], ["snap-0001", "snap-9999"])
        self.assertTrue(audit["all_proven"])
        self.assertFalse(audit["ok"])

    def test_replaced_observation_is_reported(self) -> None:
        trajectory = self._trajectory()
        trajectory["steps"][1]["observation_before"]["clue_counts"]["line:0"] = 0
        audit = audit_trajectory(trajectory, self.puzzle)
        group = audit["batches"][0]
        self.assertTrue(group["shared_proof_id"])
        self.assertFalse(group["shared_observation"])
        self.assertFalse(group["shared_consistent"])
        self.assertEqual(len(group["observation_ids"]), 2)
        self.assertTrue(audit["all_proven"])
        self.assertFalse(audit["ok"])

    def test_legacy_trajectory_without_proof_id_still_audits_each_action(self) -> None:
        trajectory = self._trajectory()
        for step in trajectory["steps"]:
            step.pop("proof_id")
        audit = audit_trajectory(trajectory, self.puzzle)
        group = audit["batches"][0]
        self.assertEqual(group["proof_ids"], [])
        self.assertTrue(group["shared_proof_id"])
        self.assertTrue(group["shared_observation"])
        self.assertTrue(audit["all_proven"])
        self.assertTrue(audit["ok"])


class PressTargetTests(unittest.TestCase):
    """按下前的落点核对：前台、客户区几何与落点处接收输入的窗口。"""

    def setUp(self) -> None:
        self.baseline = WindowInfo(
            hwnd=11,
            pid=7,
            title="Tametsi",
            class_name="SunAwtFrame",
            window_rect=(0, 0, 200, 200),
            client_size=(100, 100),
            client_origin=(50, 50),
        )
        self.current = self.baseline
        self.foreground = 11
        self.receiver = 11
        self.root = 11
        self.is_child = False

    def _fake_user32(self):
        state = self

        class FakeUser32:
            def GetForegroundWindow(self):
                return state.foreground

            def GetAncestor(self, hwnd, flag):
                return state.root

            def IsChild(self, parent, child):
                return state.is_child

        return FakeUser32()

    def _check(self, x: float = 60.0, y: float = 70.0) -> dict:
        with mock.patch("tametsi.live.window._user32", self._fake_user32), mock.patch(
            "tametsi.live.window.window_from_point", lambda px, py: self.receiver
        ), mock.patch(
            "tametsi.live.window._info_from_hwnd", lambda user32, hwnd: self.current
        ):
            return require_press_target(self.baseline, x, y)

    def test_target_window_receives_the_press(self) -> None:
        info = self._check()
        self.assertTrue(info["ok"])
        self.assertEqual(info["receiver"], 11)
        self.assertEqual(info["client_point"], [10, 20])
        self.assertTrue(info["inside_client"])

    def test_child_window_at_point_is_accepted(self) -> None:
        self.receiver = 21
        self.root = 11
        self.is_child = True
        info = self._check()
        self.assertTrue(info["ok"])
        self.assertEqual(info["receiver"], 21)

    def test_foreground_change_is_lost_focus(self) -> None:
        self.foreground = 22
        with self.assertRaises(PressTargetError) as raised:
            self._check()
        self.assertEqual(raised.exception.code, "lost-focus")
        self.assertEqual(raised.exception.info["receiver"], 11)
        self.assertEqual(raised.exception.info["foreground"], 22)

    def test_other_window_at_point_is_window_changed(self) -> None:
        self.receiver = 22
        self.root = 22
        with self.assertRaises(PressTargetError) as raised:
            self._check()
        self.assertEqual(raised.exception.code, "window-changed")
        self.assertEqual(raised.exception.info["receiver"], 22)
        self.assertFalse(raised.exception.info["is_child"])

    def test_moved_window_is_window_changed(self) -> None:
        self.current = replace(self.baseline, client_origin=(40, 50))
        with self.assertRaises(PressTargetError) as raised:
            self._check()
        self.assertEqual(raised.exception.code, "window-changed")

    def test_point_outside_client_area_is_rejected(self) -> None:
        with self.assertRaises(PressTargetError) as raised:
            self._check(10.0, 10.0)
        self.assertEqual(raised.exception.code, "window-changed")
        self.assertFalse(raised.exception.info["inside_client"])


class InputGuardTests(unittest.TestCase):
    """``send_click`` 的 guard 在按下前执行：抛异常时一个鼠标事件都不发。"""

    def _send(self, guard):
        events: list[int] = []
        presses: list[float] = []

        class FakeUser32:
            def SetCursorPos(self, x, y):
                return 1

            def mouse_event(self, *args):
                events.append(args[0])

        with mock.patch("tametsi.live.input._user32", lambda: FakeUser32()), mock.patch(
            "tametsi.live.input.cursor_position", lambda: (100, 200)
        ):
            error = None
            try:
                send_click(
                    100,
                    200,
                    hold=0.0,
                    settle=0.0,
                    on_press=presses.append,
                    guard=guard,
                )
            except Exception as exc:  # noqa: BLE001 - 测试要检查被拦截的异常类型
                error = exc
        return events, presses, error

    def test_guard_exception_blocks_the_press(self) -> None:
        def guard() -> None:
            raise SessionStop("lost-focus", "模拟按下前失焦")

        events, presses, error = self._send(guard)
        self.assertEqual(events, [])
        self.assertEqual(presses, [])
        self.assertIsInstance(error, SessionStop)
        self.assertEqual(error.code, "lost-focus")

    def test_guard_passes_through_when_target_still_matches(self) -> None:
        events, presses, error = self._send(lambda: None)
        self.assertIsNone(error)
        self.assertEqual(events, [0x0002, 0x0004])
        self.assertEqual(len(presses), 1)


class StepControllerTests(unittest.TestCase):
    """阶段 4：计划 → 暂停 → 执行一次 → 确认，以及失焦暂停。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def test_victory_before_dispatch_ends_without_press(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        won = replace(opening, frame=_victory_frame())
        backend = ScriptedBackend([opening, won])
        controller = StepController(self.puzzle, backend, execute=True)
        plan = controller.prepare(limit=1)
        event = controller.execute(plan["action_id"])
        self.assertEqual(event["status"], "victory")
        self.assertEqual(controller.prepare()["status"], "victory")
        self.assertEqual(backend.clicks, 0)

    def test_winning_batch_includes_final_board(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        won = _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0})
        won.frame = _victory_frame()
        backend = ScriptedBackend([opening] * 4 + [won])
        controller = StepController(self.puzzle, backend, execute=True, timings=BATCH_TIMING)
        plan = controller.prepare()
        event = controller.execute_batch(plan["batch"]["batch_id"])
        self.assertTrue(event["victory"]["confirmed"])
        self.assertEqual(event["observation_after"]["open_clues"], {"a": 0, "b": 0})

    def test_plan_event_pauses_and_one_execution_confirms(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        verify = _snapshot(self.puzzle, self.calibration)
        after = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        backend = ScriptedBackend([opening, verify, after])
        controller = StepController(self.puzzle, backend, execute=True)

        plan = controller.prepare()
        self.assertEqual(plan["type"], "plan")
        self.assertEqual(backend.clicks, 0)
        self.assertEqual(plan["level_id"], self.puzzle.id)
        self.assertEqual(plan["action_id"], "act-0001")
        self.assertEqual(plan["action"], {"kind": "reveal", "tile_id": "a"})
        self.assertIn("a", plan["tiles"]["candidates"])
        # 阶段 6：自动/交互路径只保留复算所需数据，详细依据按需生成。
        self.assertIsNone(plan["evidence"])

        confirm = controller.execute(plan["action_id"])
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(confirm["type"], "confirm")
        self.assertIsNone(confirm["evidence"])
        self.assertEqual(confirm["action_id"], plan["action_id"])
        self.assertGreater(confirm["sequence"], plan["sequence"])
        self.assertEqual(confirm["confirmed"]["tile_id"], "a")
        self.assertEqual(confirm["observation_after"]["open_clues"], {"a": 0})

        document = json.loads(json.dumps(controller.to_json()))
        self.assertEqual([event["type"] for event in document["events"]], ["plan", "confirm"])

    def test_paused_plan_exposes_evidence_without_clicking(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        backend = ScriptedBackend([opening])
        controller = StepController(self.puzzle, backend, execute=True)

        plan = controller.prepare()
        evidence = controller.evidence(plan["action_id"])

        self.assertEqual(backend.clicks, 0)
        self.assertEqual(evidence["source"], "session")
        self.assertEqual(evidence["action_id"], "act-0001")
        self.assertEqual(evidence["disposition"], "planned")
        self.assertEqual(evidence["mode"], "propagation")
        self.assertTrue(evidence["verification"]["ok"])
        with self.assertRaises(EvidenceLookupError):
            controller.evidence("act-9999")

    def test_wrong_action_id_never_clicks(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        backend = ScriptedBackend([opening])
        controller = StepController(self.puzzle, backend, execute=True)

        plan = controller.prepare()
        stale = controller.execute("act-9999")
        self.assertEqual(stale["type"], "pause")
        self.assertEqual(stale["code"], "stale-plan")
        self.assertEqual(backend.clicks, 0)

        # 原计划仍可执行一次。
        verify = _snapshot(self.puzzle, self.calibration)
        after = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        backend.snapshots.extend([verify, after])
        confirm = controller.execute(plan["action_id"])
        self.assertEqual(confirm["type"], "confirm")
        self.assertEqual(backend.clicks, 1)

    def test_preview_controller_never_sends_input(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        backend = ScriptedBackend([opening])
        controller = StepController(self.puzzle, backend, execute=False)

        plan = controller.prepare()
        self.assertEqual(plan["type"], "plan")
        paused = controller.execute(plan["action_id"])
        self.assertEqual(paused["type"], "pause")
        self.assertEqual(paused["code"], "preview")
        self.assertEqual(backend.clicks, 0)

    def test_lost_focus_pauses_then_resumes_with_one_click(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        verify = _snapshot(self.puzzle, self.calibration)
        after = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        # 第 1 次抓帧是开局观察；第 2 次是点击前复核，这里模拟失焦。
        backend = ScriptedBackend([opening, verify, after], raise_on_capture=2)
        controller = StepController(self.puzzle, backend, execute=True)

        plan = controller.prepare()
        confirm = controller.execute(plan["action_id"])

        self.assertEqual(confirm["type"], "confirm")
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(backend.wait_focus_calls, 1)
        self.assertEqual(
            [event["type"] for event in controller.events], ["plan", "pause", "confirm"]
        )
        pause = controller.events[1]
        self.assertEqual(pause["code"], "lost-focus")


    def test_lost_focus_without_resume_ends_without_click(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        backend = ScriptedBackend([opening], raise_on_capture=2)
        backend.wait_focus = lambda timeout: False
        controller = StepController(self.puzzle, backend, execute=True)

        plan = controller.prepare()
        result = controller.execute(plan["action_id"])

        self.assertEqual(result["type"], "end")
        self.assertEqual(result["status"], "lost-focus")
        self.assertEqual(backend.clicks, 0)
        self.assertEqual(
            [event["type"] for event in controller.events], ["plan", "pause", "end"]
        )
        self.assertEqual(json.loads(json.dumps(controller.to_json()))["ended"]["status"], "lost-focus")


class UnflagTests(unittest.TestCase):
    """阶段 10：旧旗挡住已证明安全格时的去旗、重建观察与重新证明。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def _flagged_safe_snapshot(self, **kwargs) -> LiveSnapshot:
        """两格在画面上都有旗，但 ``total=0`` 证明它们都安全；旗不算已证实雷。"""
        return _snapshot(
            self.puzzle,
            self.calibration,
            flags=("a", "b"),
            confirmed=(),
            **kwargs,
        )

    def test_flagged_safe_tile_is_planned_as_unflag_then_reveal(self) -> None:
        opening = self._flagged_safe_snapshot()
        backend = ScriptedBackend([opening, opening])
        controller = StepController(self.puzzle, backend, execute=True)

        plan = controller.prepare(limit=1)
        self.assertEqual(plan["type"], "plan")
        self.assertEqual(plan["action"], {"kind": "unflag", "tile_id": "a"})
        self.assertEqual(plan["state_before"], "flagged")
        self.assertEqual(plan["safety"]["proven_action"], {"kind": "reveal", "tile_id": "a"})
        self.assertEqual(backend.clicks, 0)

        # 去旗确认后（a 变成问号），重新抓帧、重新证明，再计划翻格。
        after = _snapshot(
            self.puzzle,
            self.calibration,
            flags=("b",),
            questions=("a",),
            confirmed=(),
        )
        backend.snapshots.append(after)
        confirm = controller.execute(plan["action_id"])
        self.assertEqual(confirm["type"], "confirm")
        self.assertEqual(confirm["action"], {"kind": "unflag", "tile_id": "a"})
        self.assertEqual(confirm["state_before"], "flagged")
        self.assertEqual(confirm["state_after"], "question")
        self.assertEqual(backend.clicks, 1)

        next_plan = controller.prepare(limit=1)
        self.assertEqual(next_plan["type"], "plan")
        # b 也是挡住安全格的旧旗：继续去旗（每次一个物理点击），清完才回到翻格。
        self.assertEqual(next_plan["action"], {"kind": "unflag", "tile_id": "b"})

    def test_already_cleared_target_is_not_clicked_again(self) -> None:
        opening = self._flagged_safe_snapshot()
        backend = ScriptedBackend([opening, opening])
        controller = StepController(self.puzzle, backend, execute=True)
        plan = controller.prepare(limit=1)
        self.assertEqual(plan["action"]["kind"], "unflag")

        # 点击前的新帧里旗已经消失（例如人工右键过）：不能再点一次。
        cleared = _snapshot(self.puzzle, self.calibration, questions=("a",), confirmed=())
        backend.snapshots.clear()
        backend.snapshots.append(cleared)
        result = controller.execute(plan["action_id"])
        self.assertEqual(result["type"], "pause")
        self.assertEqual(result["code"], "action-unproven")
        self.assertEqual(backend.clicks, 0)

    def test_unflag_evidence_and_audit_restore_the_safety_proof(self) -> None:
        identity = self._flagged_safe_snapshot()
        backend = ScriptedBackend([identity, identity])
        controller = StepController(self.puzzle, backend, execute=True)
        plan = controller.prepare(limit=1)
        evidence = controller.evidence(plan["action_id"])
        self.assertEqual(evidence["action"], {"kind": "unflag", "tile_id": "a"})
        self.assertEqual(evidence["target_state"], "safe")
        self.assertTrue(evidence["verification"]["ok"])

        after = _snapshot(
            self.puzzle, self.calibration, flags=("b",), questions=("a",), confirmed=()
        )
        backend.snapshots.append(after)
        controller.execute(plan["action_id"])
        trajectory = {
            "steps": [
                {
                    "index": 1,
                    "action_id": plan["action_id"],
                    "observation_before": plan["observation"],
                    "action": {"kind": "unflag", "tile_id": "a"},
                    "round": plan["round"],
                    "state_before": "flagged",
                    "state_after": "question",
                    "safety": {
                        "proven_by": "solver",
                        "proven_action": {"kind": "reveal", "tile_id": "a"},
                    },
                    "click": {
                        "kind": "unflag",
                        "tile_id": "a",
                        "button": "right",
                        "client_point": [5.0, 5.0],
                    },
                    "confirmed": {"tile_id": "a", "state": "question", "value": None},
                }
            ]
        }
        audit = audit_trajectory(trajectory, self.puzzle)
        self.assertTrue(audit["all_proven"])
        self.assertTrue(audit["execution_ok"])
        self.assertTrue(audit["steps"][0]["unflag"])
        self.assertTrue(audit["steps"][0]["execution"]["confirmed"])

        # 记录的前后状态被篡改（例如写成已翻开）时必须拒绝。
        forged = json.loads(json.dumps(trajectory))
        forged["steps"][0]["state_after"] = "opened"
        forged_audit = audit_trajectory(forged, self.puzzle)
        self.assertFalse(forged_audit["ok"])
        self.assertFalse(forged_audit["execution_ok"])
        self.assertTrue(forged_audit["all_proven"])
        self.assertIn(
            "state_after", "；".join(forged_audit["steps"][0]["execution"]["problems"])
        )

        # 删掉任一前后状态：安全证明仍成立，但物理执行结果必须标为未确认。
        for field in ("state_before", "state_after"):
            missing = json.loads(json.dumps(trajectory))
            del missing["steps"][0][field]
            missing_audit = audit_trajectory(missing, self.puzzle)
            self.assertTrue(missing_audit["all_proven"])
            self.assertFalse(missing_audit["execution_ok"])
            self.assertFalse(missing_audit["steps"][0]["execution"]["confirmed"])
            self.assertIn(field, "；".join(missing_audit["execution_rejected"][0]["problems"]))

        # 缺少安全证明：安全结论本身无法复证。
        unsafe = json.loads(json.dumps(trajectory))
        del unsafe["steps"][0]["safety"]
        self.assertFalse(audit_trajectory(unsafe, self.puzzle)["all_proven"])

        # 篡改安全证明的目标：不能再用同一格的 reveal 背书。
        tampered = json.loads(json.dumps(trajectory))
        tampered["steps"][0]["safety"]["proven_action"]["tile_id"] = "b"
        tampered_audit = audit_trajectory(tampered, self.puzzle)
        self.assertFalse(tampered_audit["all_proven"])
        self.assertIn(
            "篡改", "；".join(tampered_audit["steps"][0]["safety_proof"]["problems"])
        )

    def test_unflag_without_safety_proof_is_not_planned(self) -> None:
        # a 有旗、但没有任何线索能证明它安全：仍按“旗是画面状态”处理，
        # 不给出去旗动作（保留旧旗，不自动当成已证实雷）。
        opening = _snapshot(
            self.puzzle, self.calibration, flags=("a",), confirmed=(), counts={"total": 1}
        )
        backend = ScriptedBackend([opening])
        controller = StepController(self.puzzle, backend, execute=True)
        result = controller.prepare(limit=1)
        # 证明不出来就停下：不会把“有旗”自动当成已证实雷，也不会擅自去旗。
        self.assertEqual(result["type"], "pause")
        self.assertEqual(backend.clicks, 0)

    def test_strict_audit_covers_missing_click_unsent_and_blocked_steps(self) -> None:
        """阶段 12：严格口径下三种执行记录都必须能核对。"""
        identity = self._flagged_safe_snapshot()
        backend = ScriptedBackend([identity, identity])
        controller = StepController(self.puzzle, backend, execute=True)
        plan = controller.prepare(limit=1)
        after = _snapshot(
            self.puzzle, self.calibration, flags=("b",), questions=("a",), confirmed=()
        )
        backend.snapshots.append(after)
        controller.execute(plan["action_id"])
        step = {
            "index": 1,
            "action_id": plan["action_id"],
            "observation_before": plan["observation"],
            "action": {"kind": "unflag", "tile_id": "a"},
            "round": plan["round"],
            "state_before": "flagged",
            "state_after": "question",
            "safety": {
                "proven_by": "solver",
                "proven_action": {"kind": "reveal", "tile_id": "a"},
            },
            "click": {
                "kind": "unflag",
                "tile_id": "a",
                "button": "right",
                "client_point": [5.0, 5.0],
            },
            "confirmed": {"tile_id": "a", "state": "question", "value": None},
        }
        trajectory = {"version": 4, "steps": [step]}

        baseline = audit_trajectory(json.loads(json.dumps(trajectory)), self.puzzle)
        self.assertTrue(baseline["execution_strict"])
        self.assertTrue(baseline["execution_ok"])

        # 1) 删掉点击与确认：严格口径下不能只凭前后状态就当已执行。
        stripped = json.loads(json.dumps(trajectory))
        del stripped["steps"][0]["click"]
        del stripped["steps"][0]["confirmed"]
        stripped_audit = audit_trajectory(stripped, self.puzzle)
        self.assertFalse(stripped_audit["execution_ok"])
        self.assertTrue(stripped_audit["all_proven"])
        problems = "；".join(stripped_audit["execution_rejected"][0]["problems"])
        self.assertIn("点击记录", problems)
        self.assertIn("确认读数", problems)

        # 2) 点了却标成未发送：处置与物理动作矛盾，必须单独拒绝。
        mismarked = json.loads(json.dumps(trajectory))
        mismarked["steps"][0]["disposition"] = "unsent"
        mismarked_audit = audit_trajectory(mismarked, self.puzzle)
        self.assertFalse(mismarked_audit["execution_ok"])
        self.assertFalse(mismarked_audit["ok"])
        self.assertEqual(len(mismarked_audit["execution_contradicted"]), 1)
        self.assertIn(
            "未发送",
            "；".join(mismarked_audit["execution_contradicted"][0]["problems"]),
        )
        self.assertTrue(mismarked_audit["steps"][0]["execution"]["applicable"])

        # 3) 切关拦截：确实没点，没有点击/确认也不算问题。
        blocked = json.loads(json.dumps(trajectory))
        del blocked["steps"][0]["click"]
        del blocked["steps"][0]["confirmed"]
        blocked["steps"][0]["disposition"] = "unsent"
        blocked_audit = audit_trajectory(blocked, self.puzzle)
        self.assertTrue(blocked_audit["execution_ok"])
        self.assertFalse(blocked_audit["steps"][0]["execution"]["applicable"])
        self.assertEqual(blocked_audit["execution_contradicted"], [])
        self.assertEqual(blocked_audit["execution_checked"], 0)

    def test_strict_audit_rejects_unsent_label_missing_button_and_missing_state(self) -> None:
        """阶段 13：缺右键字段、缺确认状态、标成未派发处置的记录都必须拒绝。"""
        identity = self._flagged_safe_snapshot()
        backend = ScriptedBackend([identity, identity])
        controller = StepController(self.puzzle, backend, execute=True)
        plan = controller.prepare(limit=1)
        after = _snapshot(
            self.puzzle, self.calibration, flags=("b",), questions=("a",), confirmed=()
        )
        backend.snapshots.append(after)
        controller.execute(plan["action_id"])
        step = {
            "index": 1,
            "action_id": plan["action_id"],
            "observation_before": plan["observation"],
            "action": {"kind": "unflag", "tile_id": "a"},
            "round": plan["round"],
            "state_before": "flagged",
            "state_after": "question",
            "safety": {
                "proven_by": "solver",
                "proven_action": {"kind": "reveal", "tile_id": "a"},
            },
            "click": {"kind": "unflag", "tile_id": "a", "button": "right"},
            "confirmed": {"tile_id": "a", "state": "question", "value": None},
        }
        baseline = audit_trajectory({"version": 4, "steps": [step]}, self.puzzle)
        self.assertTrue(baseline["execution_ok"])

        # 1) 点击记录缺 button：严格口径要求明确的右键。
        no_button = json.loads(json.dumps({"version": 4, "steps": [step]}))
        del no_button["steps"][0]["click"]["button"]
        audit = audit_trajectory(no_button, self.puzzle)
        self.assertFalse(audit["execution_ok"])
        self.assertIn(
            "右键", "；".join(audit["execution_rejected"][0]["problems"])
        )

        # 2) 确认读数缺 state：没有目标状态就无法核对去旗结果。
        no_state = json.loads(json.dumps({"version": 4, "steps": [step]}))
        del no_state["steps"][0]["confirmed"]["state"]
        audit = audit_trajectory(no_state, self.puzzle)
        self.assertFalse(audit["execution_ok"])
        self.assertIn(
            "目标状态", "；".join(audit["execution_rejected"][0]["problems"])
        )

        # 3) 保留点击却标成 auto-opened：与“未派发”矛盾，必须拒绝。
        auto = json.loads(json.dumps({"version": 4, "steps": [step]}))
        auto["steps"][0]["disposition"] = "auto-opened"
        audit = audit_trajectory(auto, self.puzzle)
        self.assertFalse(audit["execution_ok"])
        self.assertEqual(len(audit["execution_contradicted"]), 1)
        self.assertIn("未派发", "；".join(audit["execution_contradicted"][0]["problems"]))

        # 4) 旧轨迹（格式 < 4）保持宽松：没有点击/确认字段也能凭前后状态回放。
        legacy = json.loads(json.dumps({"steps": [step]}))
        del legacy["steps"][0]["click"]
        del legacy["steps"][0]["confirmed"]
        audit = audit_trajectory(legacy, self.puzzle)
        self.assertFalse(audit["execution_strict"])
        self.assertTrue(audit["execution_ok"])

    def test_legacy_trajectory_keeps_lenient_execution_check(self) -> None:
        """旧轨迹（格式 < 4）没有单独的点击/确认字段，仍按前后状态回放。"""
        identity = self._flagged_safe_snapshot()
        backend = ScriptedBackend([identity, identity])
        controller = StepController(self.puzzle, backend, execute=True)
        plan = controller.prepare(limit=1)
        legacy = {
            "steps": [
                {
                    "index": 1,
                    "action_id": plan["action_id"],
                    "observation_before": plan["observation"],
                    "action": {"kind": "unflag", "tile_id": "a"},
                    "round": plan["round"],
                    "state_before": "flagged",
                    "state_after": "question",
                    "safety": {
                        "proven_by": "solver",
                        "proven_action": {"kind": "reveal", "tile_id": "a"},
                    },
                }
            ]
        }
        audit = audit_trajectory(legacy, self.puzzle)
        self.assertFalse(audit["execution_strict"])
        self.assertTrue(audit["execution_ok"])
        self.assertTrue(audit["steps"][0]["execution"]["confirmed"])


if __name__ == "__main__":
    unittest.main()
