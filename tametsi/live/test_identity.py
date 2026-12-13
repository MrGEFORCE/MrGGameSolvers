"""阶段 10 回归：执行期的关卡身份核对（标题 + 结构）。

用例全部用合成快照，不打开游戏窗口；重点覆盖：

- 标题可靠但指向其他关卡 → ``title-conflict``（即使 HWND、坐标、棋盘都不变）；
- 退回菜单 / 棋盘内容消失 → ``left-board``；
- 绑定时的线索或已翻格被改写 → ``structure-mismatch``；
- 标题读不到且结构无法区分 → ``identity-unverifiable``；
- 身份不通过时控制器暂停、清空计划、不发送任何点击；同关则照常计划。
"""

from __future__ import annotations

import unittest

import numpy as np

from tametsi.live.calibration import Calibration
from tametsi.live.identity import LevelIdentity
from tametsi.live.recognize import ClueReading, CountReading, Recognition, TileReading, TileState
from tametsi.live.report import AnalysisResult
from tametsi.live.run import LiveSnapshot
from tametsi.live.session import StepController
from tametsi.live.step import BatchProbe, Feedback, PreflightCheck
from tametsi.live.theme import DEFAULT_THEME
from tametsi.live.timing import TimingConfig
from tametsi.live.victory import detect_victory
from tametsi.pos_det import ClueLine, Puzzle, Tile
from tametsi.solver import Observation

FRAME_SIZE = (200, 200)
POLYGON = ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0))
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


def _snapshot(
    puzzle: Puzzle,
    calibration: Calibration,
    *,
    opened: dict[str, int] | None = None,
    counts: dict[str, int] | None = None,
    empty: bool = False,
    confidence: dict[str, float] | None = None,
    clue_confidence: float | None = None,
) -> LiveSnapshot:
    """合成一张整帧；``empty=True`` 模拟退出棋盘后什么都读不到的画面。"""
    opened = {} if empty else (opened or {})
    counts = {} if empty else (counts if counts is not None else {"total": 0})
    confidence = confidence or {}
    tiles = {}
    for tile in puzzle.tiles:
        if tile.id in opened:
            value = opened[tile.id]
            tiles[tile.id] = TileReading(
                tile.id,
                TileState.OPENED,
                value,
                "" if value == 0 else str(value),
                confidence.get(tile.id, 0.99),
            )
        elif empty:
            # 菜单/非棋盘画面：整帧识别读不出任何格子状态。
            tiles[tile.id] = TileReading(tile.id, TileState.UNREADABLE, None, None, 0.0)
        else:
            tiles[tile.id] = TileReading(tile.id, TileState.UNOPENED)
    observation = Observation(opened, counts, frozenset())
    clue_readings = {}
    if clue_confidence is not None:
        clue_readings = {
            key: ClueReading(key, value, str(value), (0.0, 0.0), clue_confidence)
            for key, value in counts.items()
        }
    recognition = Recognition(
        puzzle_id=puzzle.id,
        client_size=calibration.client_size,
        theme=DEFAULT_THEME,
        calibration=calibration,
        tiles=tiles,
        clues=clue_readings,
        counts={},
        review=(),
        observation=observation,
        stats={
            "opened": sum(1 for item in tiles.values() if item.state is TileState.OPENED),
            "flagged": sum(1 for item in tiles.values() if item.state is TileState.FLAGGED),
            "question": sum(1 for item in tiles.values() if item.state is TileState.QUESTION),
            "unreadable": sum(
                1 for item in tiles.values() if item.state is TileState.UNREADABLE
            ),
        },
        status="ok",
    )
    frame = np.zeros((FRAME_SIZE[1], FRAME_SIZE[0], 3), dtype=np.uint8)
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


def _title(puzzle_id: str, label: str = "Other") -> dict:
    return {
        "reliable": True,
        "candidates": [
            {"id": puzzle_id, "label": label, "score": 0.9, "spec": f"{puzzle_id}.puz"}
        ],
        "reason": "",
    }


class IdentityCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.snapshot = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        self.identity = LevelIdentity.from_snapshot(self.puzzle, self.snapshot)

    def test_same_title_passes_even_when_frame_is_unchanged(self) -> None:
        result = self.identity.check(
            self.snapshot, title_probe=_title("synthetic", "Synthetic")
        )
        self.assertTrue(result["ok"])
        self.assertIsNone(result["code"])
        self.assertTrue(result["title"]["match"])

    def test_other_title_is_a_conflict_without_any_coordinate_change(self) -> None:
        # 同一张整帧、同一个关卡几何，只把标题换成另一关：必须判冲突。
        result = self.identity.check(
            self.snapshot, title_probe=_title("MAIN020", "20: Comb")
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "title-conflict")
        self.assertIn("20: Comb", result["detail"])

    def test_menu_frame_reports_left_board(self) -> None:
        menu = _snapshot(self.puzzle, self.calibration, empty=True)
        result = self.identity.check(menu, title_probe=None)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "left-board")

    def test_total_after_two_flags_still_identifies_unopened_level(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration, counts={"total": 12})
        identity = LevelIdentity.from_snapshot(self.puzzle, opening)
        current = _snapshot(self.puzzle, self.calibration, counts={"total": 12})
        for hud, trusted, expected in [(10, True, True), (11, True, False), (10, False, False)]:
            current.analysis.recognition.counts["total"] = CountReading(
                "total", hud, 12, str(hud), (0, 0, 20, 30), 0.99,
                flags_in_scope=2, source="hud+flags", trusted=trusted,
            )
            self.assertEqual(identity.check(current)["ok"], expected)

    def test_rewritten_clue_reports_structure_mismatch(self) -> None:
        changed = _snapshot(self.puzzle, self.calibration, opened={"a": 0}, counts={"total": 1})
        result = self.identity.check(changed, title_probe=None)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "structure-mismatch")
        self.assertEqual(result["structure"]["changed_clues"][0]["key"], "total")

    def test_lost_opened_tile_reports_structure_mismatch(self) -> None:
        reset = _snapshot(self.puzzle, self.calibration)
        result = self.identity.check(reset, title_probe=None)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "structure-mismatch")
        self.assertEqual(result["structure"]["lost_opened"], ["a"])

    def test_title_unreadable_and_structure_flat_is_unverifiable(self) -> None:
        # 绑定时什么线索/已翻格都没读出来（身份信息为空）；此后虽能读到线索，
        # 但没有任何可与绑定对上，标题也读不到：无法区分身份。
        plain = _snapshot(self.puzzle, self.calibration, counts={})
        identity = LevelIdentity.from_snapshot(self.puzzle, plain)
        self.assertFalse(identity.clue_values)
        readable = _snapshot(self.puzzle, self.calibration)
        result = identity.check(readable, title_probe={"reliable": False, "candidates": []})
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "identity-unverifiable")

    def test_title_unreadable_but_structure_matches_passes(self) -> None:
        result = self.identity.check(
            self.snapshot, title_probe={"reliable": False, "candidates": []}
        )
        self.assertTrue(result["ok"])
        self.assertIn("结构核对", result["detail"])

    def test_changed_digit_on_same_tile_id_is_a_conflict(self) -> None:
        # 标题不可用、线索与已翻格 ID 都不变，只把同一格已确认的数字 2 改成 1。
        bound = _snapshot(self.puzzle, self.calibration, opened={"a": 2})
        identity = LevelIdentity.from_snapshot(self.puzzle, bound)
        self.assertEqual(identity.opened_values, {"a": 2})
        changed = _snapshot(self.puzzle, self.calibration, opened={"a": 1})
        result = identity.check(
            changed, title_probe={"reliable": False, "candidates": []}
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "tile-conflict")
        self.assertEqual(result["structure"]["changed_tiles"][0]["tile_id"], "a")
        self.assertIn("2 → 现在 1", result["detail"])

    def test_low_confidence_digit_is_transient_not_a_conflict(self) -> None:
        # 绑定帧读出 2；新帧同一格读成 1 但置信度低于阈值：只按瞬态留档。
        bound = _snapshot(self.puzzle, self.calibration, opened={"a": 2})
        identity = LevelIdentity.from_snapshot(self.puzzle, bound)
        shaky = _snapshot(
            self.puzzle,
            self.calibration,
            opened={"a": 1},
            confidence={"a": 0.40},
        )
        result = identity.check(
            shaky, title_probe={"reliable": False, "candidates": []}
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["structure"]["changed_tiles"], [])
        self.assertIn("a", result["structure"]["transient_tiles"])

    def test_identity_check_accepts_analysis_result(self) -> None:
        # CLI step 直接拿 AnalysisResult 核对，不需要先包成 LiveSnapshot。
        result = self.identity.check(
            self.snapshot.analysis, title_probe=_title("synthetic", "Synthetic")
        )
        self.assertTrue(result["ok"])

    def test_cached_clue_values_are_not_board_identity(self) -> None:
        # 退回菜单后观察层会沿用本关缓存的线索值（confidence=0.0），
        # 那不是“这一帧仍在本关”的证据，必须判为无法核对身份。
        counts = {"total": 1, "line:0": 1}
        bound = _snapshot(
            self.puzzle, self.calibration, counts=counts, clue_confidence=0.99
        )
        identity = LevelIdentity.from_snapshot(self.puzzle, bound)
        self.assertEqual(identity.clue_values, counts)
        menu = _snapshot(
            self.puzzle, self.calibration, counts=counts, clue_confidence=0.0
        )
        result = identity.check(
            menu, title_probe={"reliable": False, "candidates": []}
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "identity-unverifiable")
        self.assertEqual(result["structure"]["matched_clues"], [])


class IdentityBackend:
    """按脚本返回截图，并由测试直接控制身份核对结论。"""

    def __init__(self, snapshots: list[LiveSnapshot]) -> None:
        self.snapshots = list(snapshots)
        self.last: LiveSnapshot | None = None
        self.clicks = 0
        self.identity_probe = None
        self.on_pause = None
        self.timings = TEST_TIMING
        self.baseline = None
        self.identity = None
        self.title_probe = None
        self._seed: LiveSnapshot | None = None

    def seed(self, snapshot: LiveSnapshot) -> None:
        self._seed = snapshot

    def take_seed(self) -> LiveSnapshot | None:
        snapshot, self._seed = self._seed, None
        return snapshot

    def capture(self, *, focus: bool = False, settle: float | None = 0.0) -> LiveSnapshot:
        if self.snapshots:
            self.last = self.snapshots.pop(0)
        elif self.last is None:
            raise AssertionError("脚本没有提供任何截图")
        return self.last

    def identity_check(self, snapshot: LiveSnapshot):
        return None if self.identity_probe is None else self.identity_probe(snapshot)

    def preflight(self, plan, fresh):
        return [PreflightCheck("stub", True, "模拟预检通过")], None

    def click(self, plan, *, on_press=None, guard=None) -> tuple[int, int]:
        self.clicks += 1
        return (int(plan.client_point[0]), int(plan.client_point[1]))

    def probe(self, plan) -> BatchProbe:
        snapshot = self.capture()
        return BatchProbe(ok=True, tile_id=plan.tile_id, reading=None)

    def wait_focus(self, timeout: float) -> bool:
        return True

    def await_feedback(self, plan) -> Feedback:
        return Feedback("confirmed", 1, self.last.frame if self.last else None, None, "")

    def victory(self, frame):
        return detect_victory(frame)

    def await_victory(self, budget):
        snapshot = self.capture()
        return snapshot, self.victory(snapshot.frame)


class IdentityControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.identity = LevelIdentity.from_snapshot(
            self.puzzle, _snapshot(self.puzzle, self.calibration)
        )

    def _backend(self, snapshots: list[LiveSnapshot]) -> IdentityBackend:
        backend = IdentityBackend(snapshots)
        backend.identity_probe = self.identity.check
        return backend

    def test_conflicting_title_before_click_cancels_the_old_plan(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        # 点击前这一帧：几何与坐标完全没变，只有标题换成了另一关。
        changed = _snapshot(self.puzzle, self.calibration)
        backend = self._backend([opening, changed])
        controller = StepController(self.puzzle, backend, execute=True)
        backend.identity_probe = self.identity.check
        plan = controller.prepare(limit=1)
        self.assertEqual(plan["type"], "plan")
        action_id = plan["action_id"]

        # 只在这张“点击前新帧”上让标题读出其他关卡。
        backend.identity_probe = lambda snapshot: self.identity.check(
            snapshot, title_probe=_title("OTHER1", "Other")
        )
        result = controller.execute(action_id)

        self.assertEqual(result["type"], "pause")
        self.assertEqual(result["code"], "title-conflict")
        self.assertEqual(backend.clicks, 0)
        self.assertIsNone(controller.pending)
        # 旧计划已作废：再执行同一个动作只会得到 no-plan。
        stale = controller.execute(action_id)
        self.assertEqual(stale["type"], "pause")
        self.assertEqual(stale["code"], "no-plan")

    def test_preview_after_switching_level_pauses_without_clicking(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        backend = self._backend([opening])
        controller = StepController(self.puzzle, backend, execute=True)
        first = controller.prepare(limit=1)
        self.assertEqual(first["type"], "plan")
        self.assertEqual(backend.clicks, 0)

        # 预览前刷新时画面已切到另一关：不能再给出计划。
        backend.snapshots.append(_snapshot(self.puzzle, self.calibration))
        backend.identity_probe = lambda snapshot: self.identity.check(
            snapshot, title_probe=_title("OTHER1", "Other")
        )
        # GUI 的预览入口每次都先丢掉缓存快照再 prepare，这里同样刷新。
        controller.adapter.refresh()
        second = controller.prepare(limit=1)
        self.assertEqual(second["type"], "pause")
        self.assertEqual(second["code"], "title-conflict")
        self.assertEqual(backend.clicks, 0)
        self.assertEqual(
            [event["type"] for event in controller.events], ["plan", "pause"]
        )

    def test_same_level_keeps_planning(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        backend = self._backend([opening, opening])
        controller = StepController(self.puzzle, backend, execute=True)
        plan = controller.prepare(limit=1)
        self.assertEqual(plan["type"], "plan")
        self.assertEqual(backend.clicks, 0)

    def test_digit_conflict_before_click_cancels_the_old_plan(self) -> None:
        # 同一关几何、同一批线索与已翻格 ID，只有格 a 的已确认数字被改写。
        bound = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        self.identity = LevelIdentity.from_snapshot(self.puzzle, bound)
        changed = _snapshot(self.puzzle, self.calibration, opened={"a": 1})
        backend = self._backend([bound, changed])
        controller = StepController(self.puzzle, backend, execute=True)
        plan = controller.prepare(limit=1)
        self.assertEqual(plan["type"], "plan")
        backend.identity_probe = lambda snapshot: self.identity.check(
            snapshot, title_probe={"reliable": False, "candidates": []}
        )
        result = controller.execute(plan["action_id"])
        self.assertEqual(result["type"], "pause")
        self.assertEqual(result["code"], "tile-conflict")
        self.assertEqual(backend.clicks, 0)
        self.assertIsNone(controller.pending)


if __name__ == "__main__":
    unittest.main()
