"""阶段 2B-1：连续自动运行复用上一批的批尾整帧。

这里用假后端把 **GUI 连续自动的那条调用序列** 走一遍：

    prepare(limit=None, carry=True) → execute(_batch) → 尾帧确认 → prepare(carry=True) → ...

后端每次 ``capture`` 返回"当前画面"（按点击推进的虚拟棋盘），所以抓帧次数就是真实次数，
可以直接对照 3N → 2N+1。求解本身不是这一阶段的关注点（``solve`` 由脚本给定动作集合），
但抓帧、身份核对、预检、逐目标 probe、点击、批尾确认全部走生产代码。

覆盖：
- 单动作与多动作批次都复用；开关两侧动作、处置、终态完全一致；
- 首轮、暂停/停止、RESET、失焦、陈旧帧、身份不成立、胜利帧一律不复用；
- 复用帧仍然做身份核对；复用一轮不重复记上一帧的抓图与识别耗时。
"""

from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from tametsi.live import latency
from tametsi.live.calibration import Calibration
from tametsi.live.perf import PerfLog, summarize
from tametsi.live.recognize import TileReading, TileState
from tametsi.live.report import AnalysisResult
from tametsi.live.run import LiveAdapter, LiveSnapshot, Solution
from tametsi.live.session import StepController
from tametsi.live.step import BatchProbe, Feedback
from tametsi.live.test_run import (
    BATCH_TIMING,
    FRAME_SIZE,
    POLYGON,
    TEST_TIMING,
    _snapshot,
    _victory_frame,
)
from tametsi.live.timing import TimingConfig
from tametsi.live.victory import WIN_BG
from tametsi.pos_det import Puzzle, Tile
from tametsi.solver import Action, ActionKind, Observation, RoundResult, RoundStatus

#: 一轮只派发一个动作：走 ``_apply_single``（含单格反馈轮询）。
SINGLE_TIMING = TEST_TIMING.with_changes(batch_size=1)
#: 一轮派发两个动作：走 ``_apply_batch``（含逐目标 probe）。
PAIR_TIMING = TEST_TIMING.with_changes(batch_size=2)


def _board(count: int = 6) -> Puzzle:
    """一排 ``count`` 个格子；本文件不依赖线索推理，拓扑只用来给动作找落点。"""
    tiles = []
    for index in range(count):
        x = index * 10.0
        tiles.append(
            Tile(
                str(index),
                (x, 0.0),
                POLYGON,
                ((x, 0.0), (x + 10.0, 0.0), (x + 10.0, 10.0), (x, 10.0)),
                (),
            )
        )
    return Puzzle("reuse-board", "Reuse", tuple(tiles), (), (), source="synthetic.puz")


def _calibration(puzzle: Puzzle) -> Calibration:
    return Calibration(
        puzzle_id=puzzle.id,
        client_size=FRAME_SIZE,
        scale=1.0,
        offset=(0.0, 0.0),
        method="test",
    )


class BoardBackend:
    """按点击推进的虚拟棋盘：每次 ``capture`` 返回当前状态的一帧。

    ``actions_per_round`` 决定脚本求解每轮给几个动作：全部是"翻开下一个未翻格"，
    这样每轮都真有动作、直到格子用尽才"解完"。
    """

    def __init__(
        self,
        puzzle: Puzzle,
        calibration: Calibration,
        *,
        actions_per_round: int = 1,
        opened: dict[str, int] | None = None,
    ) -> None:
        self.puzzle = puzzle
        self.calibration = calibration
        self.actions_per_round = actions_per_round
        self.opened: dict[str, int] = dict(opened or {})
        self.flags: set[str] = set()
        #: 真实整帧抓图次数（与适配器的用途统计对照）。
        self.capture_calls = 0
        self.clicks: list[tuple[str, str]] = []
        self.timings = TEST_TIMING
        self.wait_focus_calls = 0
        self.on_pause = None
        self.last_identity_ms = None
        #: 让身份核对失败的帧（测试用）；``None`` 表示全部通过。
        self.identity_fail_next = False
        self.lose_focus_at_capture: int | None = None
        self.reset_at_capture: int | None = None
        self.captured_after: list[LiveSnapshot] = []

    # -- 脚本求解用的棋盘事实 -----------------------------------------

    def next_actions(self, count: int) -> tuple[Action, ...]:
        pending = [
            tile.id
            for tile in self.puzzle.tiles
            if tile.id not in self.opened and tile.id not in self.flags
        ]
        return tuple(Action(ActionKind.REVEAL, tile_id) for tile_id in pending[:count])

    # -- 后端协议 -----------------------------------------------------

    def snapshot(self) -> LiveSnapshot:
        # 帧龄从"像素到手"算起：假后端也要给真实时刻，否则复用判定永远是 unknown-age。
        return replace(
            _snapshot(
                self.puzzle,
                self.calibration,
                opened=dict(self.opened),
                flags=tuple(sorted(self.flags)),
                confirmed=tuple(sorted(self.flags)),
            ),
            captured_at=latency.now(),
        )

    def capture(self, *, focus: bool = False, settle: float | None = 0.0) -> LiveSnapshot:
        self.capture_calls += 1
        if self.lose_focus_at_capture == self.capture_calls:
            from tametsi.live.run import SessionStop

            raise SessionStop("lost-focus", "模拟失焦")
        if self.reset_at_capture == self.capture_calls:
            # 玩家在游戏里点了 RESET：棋盘回到只剩初始已翻格的状态。
            self.opened, self.flags = {}, set()
        snapshot = self.snapshot()
        self.captured_after.append(snapshot)
        return snapshot

    def identity_check(self, snapshot: LiveSnapshot) -> dict | None:
        # 模拟生产后端的身份核对计时：复用批尾帧时这两项仍会真实发生。
        self.last_title_ms = 0.01
        self.last_structure_ms = 0.02
        self.last_title_cache = {"status": "hit", "reason": None}
        if self.identity_fail_next:
            self.identity_fail_next = False
            return {"ok": False, "code": "structure-mismatch", "detail": "模拟身份不符"}
        return None

    def preflight(self, plan, fresh):
        from tametsi.live.step import PreflightCheck

        return [PreflightCheck("stub", True, "模拟预检通过")], None

    def preflight_many(self, plans, fresh):
        from tametsi.live.step import PreflightCheck

        return [
            ([PreflightCheck("stub", True, "模拟预检通过")], None) for _ in plans
        ]

    def probe(self, plan) -> BatchProbe:
        snapshot = self.capture()
        reading = snapshot.analysis.recognition.tiles.get(plan.tile_id)
        return BatchProbe(
            ok=True, tile_id=plan.tile_id, reading=reading, capture_s=0.004, read_s=0.002
        )

    def click(self, plan, *, on_press=None, guard=None) -> tuple[int, int]:
        if guard is not None:
            guard()
        self.clicks.append((plan.kind.value, plan.tile_id))
        if plan.kind is ActionKind.REVEAL:
            self.opened[plan.tile_id] = 0
        elif plan.kind is ActionKind.FLAG:
            self.flags.add(plan.tile_id)
        elif plan.kind is ActionKind.UNFLAG:
            self.flags.discard(plan.tile_id)
        if on_press is not None:
            from .latency import now as press_now

            on_press(press_now())
        return (int(plan.client_point[0]), int(plan.client_point[1]))

    def wait_focus(self, timeout: float) -> bool:
        self.wait_focus_calls += 1
        return True

    def await_feedback(self, plan) -> Feedback:
        snapshot = self.snapshot()
        reading = snapshot.analysis.recognition.tiles.get(plan.tile_id)
        return Feedback(
            "confirmed",
            1,
            snapshot.frame,
            reading,
            "",
            0.02,
            interval=0.0,
            capture_s=0.01,
            read_s=0.005,
        )

    def victory(self, frame):
        from tametsi.live.victory import detect_victory

        return detect_victory(frame)

    def await_victory(self, budget):
        snapshot = self.capture()
        return snapshot, self.victory(snapshot.frame)


class ScriptedPlanAdapter(LiveAdapter):
    """生产适配器 + 脚本求解：动作集合由后端棋盘决定，不看谜题难度。

    除了 ``solve`` 之外，抓帧、身份核对、预检、点击、批尾确认全部是生产实现。
    """

    def __init__(self, puzzle, backend: BoardBackend, *, execute: bool = True, timings=None):
        super().__init__(puzzle, backend, execute=execute, timings=timings)
        self.board = backend

    def solve(self, snapshot: LiveSnapshot) -> Solution:
        actions = self.board.next_actions(self.board.actions_per_round)
        result = (
            RoundResult(RoundStatus.PROGRESS, actions)
            if actions
            else RoundResult(RoundStatus.COMPLETE, (), "棋盘已解完")
        )
        observation = snapshot.analysis.recognition.observation
        return Solution(snapshot, observation, result, 0.0)


def _controller(puzzle, backend, timings, *, perf_root: Path | None = None):
    controller = StepController(puzzle, backend, execute=True, timings=timings)
    # 换成脚本适配器：其余接口（observe/apply/最后一个 outcome）完全继承生产实现。
    adapter = ScriptedPlanAdapter(puzzle, backend, execute=True, timings=timings)
    adapter.cancel = lambda: controller._cancel_requested
    controller.adapter = adapter
    if perf_root is not None:
        controller.perf = PerfLog(root=perf_root, enabled=True)
        controller.begin_run("continuous")
    return controller


def _run_rounds(controller, *, rounds: int, carry: bool) -> list[dict]:
    """走 GUI 连续自动的连接方式：准备 → 有批次就派批次 → 否则派单步。"""
    events = []
    for _ in range(rounds):
        if not carry:
            # GUI 的非 carry 路径（手动预览/首轮）会先 refresh()：这里照做。
            controller.adapter.refresh()
        plan = controller.prepare(limit=None, carry=carry)
        events.append(plan)
        if plan.get("type") != "plan":
            break
        batch = plan.get("batch")
        if batch:
            events.append(controller.execute_batch(batch["batch_id"]))
        else:
            events.append(controller.execute(plan["action_id"]))
        if events[-1].get("type") not in ("batch_confirm", "confirm"):
            break
    return events


class ReuseCountingTests(unittest.TestCase):
    """核心账目：每轮有动作时整帧抓图 3N → 2N+1，probe 单列。"""

    def setUp(self) -> None:
        self.puzzle = _board()
        self.calibration = _calibration(self.puzzle)

    def _run(self, *, rounds: int, per_round: int, carry: bool, timings=None):
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=per_round)
        timings = timings or (SINGLE_TIMING if per_round == 1 else PAIR_TIMING)
        if not carry:
            timings = timings.with_changes(carry_tail=False)
        controller = _controller(self.puzzle, backend, timings)
        events = _run_rounds(controller, rounds=rounds, carry=carry)
        return backend, controller, events

    def test_single_action_rounds_go_from_three_to_two_plus_one(self) -> None:
        rounds = 4
        backend, controller, events = self._run(rounds=rounds, per_round=1, carry=True)
        self.assertEqual(len(events), 2 * rounds)
        self.assertEqual(backend.capture_calls, 2 * rounds + 1)
        self.assertEqual(controller.adapter.timings_totals["captures"], 2 * rounds + 1)
        self.assertEqual(controller.adapter.capture_purposes.get("plan"), 1)
        self.assertEqual(controller.adapter.capture_purposes.get("verify"), rounds)
        self.assertEqual(controller.adapter.capture_purposes.get("tail"), rounds)
        # 单步路径没有批内 probe。
        self.assertNotIn("probe", controller.adapter.capture_purposes)
        self.assertEqual(controller.adapter.reuse_stats["hits"], rounds - 1)

    def test_multi_action_batches_reuse_and_count_probes_separately(self) -> None:
        rounds = 3
        backend, controller, events = self._run(rounds=rounds, per_round=2, carry=True)
        self.assertEqual(len(events), 2 * rounds)
        self.assertTrue(all(event.get("type") == "batch_confirm" for event in events[1::2]))
        # 2N+1 张整帧：首轮 3 张，之后每轮 2 张。
        self.assertEqual(controller.adapter.timings_totals["captures"], 2 * rounds + 1)
        self.assertEqual(controller.adapter.capture_purposes.get("probe"), 2 * rounds)
        # probe 的裸抓帧不进整帧计数，但后端确实抓了这么多张。
        self.assertEqual(backend.capture_calls, 2 * rounds + 1 + 2 * rounds)

    def test_switch_off_returns_to_three_frames_per_round(self) -> None:
        rounds = 3
        backend, controller, events = self._run(rounds=rounds, per_round=2, carry=False)
        self.assertEqual(controller.adapter.timings_totals["captures"], 3 * rounds)
        self.assertEqual(controller.adapter.capture_purposes.get("plan"), rounds)
        self.assertEqual(controller.adapter.reuse_stats["hits"], 0)
        self.assertEqual(controller.adapter.reuse_stats["misses"], 0)

    def test_switch_off_and_on_produce_the_same_actions_and_terminal_state(self) -> None:
        def outcome(carry: bool):
            backend, controller, events = self._run(rounds=3, per_round=2, carry=carry)
            actions = [
                (item.get("kind"), item.get("tile_id"), item.get("disposition"))
                for event in events
                if event.get("type") == "batch_confirm"
                for item in event.get("actions") or ()
            ]
            return backend.clicks, actions, controller.ended

        self.assertEqual(outcome(True), outcome(False))


class ReuseInvalidationTests(unittest.TestCase):
    """该失效的场合一律失效，并且失效时仍然按原流程抓新帧。"""

    def setUp(self) -> None:
        self.puzzle = _board()
        self.calibration = _calibration(self.puzzle)

    def test_first_round_never_reuses(self) -> None:
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        controller = _controller(self.puzzle, backend, SINGLE_TIMING)
        controller.prepare(limit=None, carry=True)
        self.assertEqual(controller.adapter.capture_purposes.get("plan"), 1)
        self.assertEqual(controller.adapter.reuse_stats["misses"], 1)
        self.assertEqual(
            controller.adapter.reuse_stats["reasons"].get("no-tail"), 1
        )

    def test_stop_between_rounds_drops_the_carried_frame(self) -> None:
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        controller = _controller(self.puzzle, backend, SINGLE_TIMING)
        plan = controller.prepare(limit=None, carry=True)
        controller.execute(plan["action_id"])
        self.assertIsNotNone(controller.adapter._tail_carry)
        controller.request_stop()
        self.assertIsNone(controller.adapter._tail_carry)
        self.assertEqual(controller.adapter.reuse_stats["invalidations"].get("stop"), 1)
        controller.clear_stop()
        controller.prepare(limit=None, carry=True)
        # 首轮没有尾帧（1 次）+ 停止后作废再来一次（1 次）。
        self.assertEqual(controller.adapter.reuse_stats["reasons"].get("no-tail"), 2)
        self.assertEqual(controller.adapter.capture_purposes.get("plan"), 2)

    def test_no_actions_on_tail_requires_one_fresh_observation(self) -> None:
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        controller = _controller(self.puzzle, backend, SINGLE_TIMING)
        _run_rounds(controller, rounds=1, carry=True)
        backend.actions_per_round = 0
        controller.prepare(limit=None, carry=True)
        self.assertEqual(controller.adapter.capture_purposes["plan"], 2)
        self.assertEqual(controller.adapter.last_reuse["reason"], "terminal-recheck")

    def test_stale_frame_is_not_reused(self) -> None:
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        timings = SINGLE_TIMING.with_changes(carry_max_age=-1.0)
        controller = _controller(self.puzzle, backend, timings)
        first = controller.prepare(limit=None, carry=True)
        controller.execute(first["action_id"])
        controller.prepare(limit=None, carry=True)
        self.assertEqual(controller.adapter.reuse_stats["reasons"].get("stale"), 1)
        self.assertEqual(controller.adapter.reuse_stats["hits"], 0)
        self.assertEqual(controller.adapter.capture_purposes.get("plan"), 2)

    def test_pause_and_end_invalidate_the_carry(self) -> None:
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        controller = _controller(self.puzzle, backend, SINGLE_TIMING)
        plan = controller.prepare(limit=None, carry=True)
        controller.execute(plan["action_id"])
        controller.pause("lost-focus", "模拟失焦")
        self.assertIsNone(controller.adapter._tail_carry)
        self.assertEqual(
            controller.adapter.reuse_stats["invalidations"].get("pause:lost-focus"), 1
        )

    def test_manual_preview_refresh_clears_the_carry(self) -> None:
        # 手动预览走 refresh()：即便上一批刚刚干净收尾，也不能把尾帧留到下一次自动规划。
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        controller = _controller(self.puzzle, backend, SINGLE_TIMING)
        plan = controller.prepare(limit=None, carry=True)
        controller.execute(plan["action_id"])
        self.assertIsNotNone(controller.adapter._tail_carry)
        controller.adapter.refresh()
        self.assertIsNone(controller.adapter._tail_carry)
        self.assertEqual(controller.adapter.reuse_stats["invalidations"].get("refresh"), 1)

    def test_identity_failure_on_the_carried_frame_falls_back_to_a_fresh_capture(self) -> None:
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        controller = _controller(self.puzzle, backend, SINGLE_TIMING)
        first = controller.prepare(limit=None, carry=True)
        controller.execute(first["action_id"])
        # 复用帧的身份核对必须失败一次（不是新抓帧）。
        backend.identity_fail_next = True
        plan = controller.prepare(limit=None, carry=True)
        self.assertEqual(controller.adapter.reuse_stats["hits"], 0)
        self.assertTrue(
            any(
                key.startswith("identity:")
                for key in controller.adapter.reuse_stats["reasons"]
            ),
            controller.adapter.reuse_stats,
        )
        # 退回新抓帧后照常规划，不因为复核失败而停机。
        self.assertEqual(plan.get("type"), "plan")
        self.assertEqual(controller.adapter.capture_purposes.get("plan"), 2)

    def test_victory_frame_is_never_reused(self) -> None:
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        controller = _controller(self.puzzle, backend, SINGLE_TIMING)
        first = controller.prepare(limit=None, carry=True)
        controller.execute(first["action_id"])
        carry = controller.adapter._tail_carry
        self.assertIsNotNone(carry)
        # 尾帧变成胜利画面：复用判定必须拒绝它，并按胜利收尾。
        victory = _snapshot(self.puzzle, self.calibration, frame=_victory_frame())
        victory = replace(victory, captured_at=carry["snapshot"].captured_at)
        carry["snapshot"] = victory
        controller.adapter.snapshot = victory
        event = controller.prepare(limit=None, carry=True)
        self.assertEqual(event.get("status"), "victory")
        self.assertEqual(controller.adapter.reuse_stats["hits"], 0)


class ReuseSafetyTests(unittest.TestCase):
    """复用不能绕过执行前的现场核对：RESET / 失焦 / 取消都不许误点。"""

    def setUp(self) -> None:
        self.puzzle = _board()
        self.calibration = _calibration(self.puzzle)

    def _prepared_with_carry(self, *, per_round: int):
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=per_round)
        timings = SINGLE_TIMING if per_round == 1 else PAIR_TIMING
        controller = _controller(self.puzzle, backend, timings)
        first = controller.prepare(limit=None, carry=True)
        if per_round == 1:
            controller.execute(first["action_id"])
        else:
            controller.execute_batch(first["batch"]["batch_id"])
        second = controller.prepare(limit=None, carry=True)
        self.assertEqual(second.get("type"), "plan")
        self.assertEqual(controller.adapter.reuse_stats["hits"], 1)
        return backend, controller, second

    def test_reset_between_plan_and_press_sends_no_click(self) -> None:
        backend, controller, plan = self._prepared_with_carry(per_round=1)
        clicks_before = len(backend.clicks)
        # 计划之后、点击之前玩家 RESET：执行前的整帧会发现已翻格消失。
        backend.opened, backend.flags = {}, set()
        event = controller.execute(plan["action_id"])
        self.assertEqual(event.get("type"), "pause")
        self.assertEqual(event.get("code"), "inconsistent")
        self.assertEqual(len(backend.clicks), clicks_before)

    def test_lost_focus_before_press_pauses_then_retries_the_same_batch(self) -> None:
        backend, controller, plan = self._prepared_with_carry(per_round=2)
        clicks_before = len(backend.clicks)
        backend.lose_focus_at_capture = backend.capture_calls + 1
        event = controller.execute_batch(plan["batch"]["batch_id"])
        # 执行前失焦：先暂停，等前台恢复后按原流程重做整批核对，不带着旧核对结果点击。
        self.assertEqual(backend.wait_focus_calls, 1)
        pauses = [item for item in controller.events if item.get("type") == "pause"]
        self.assertTrue(any(item.get("code") == "lost-focus" for item in pauses))
        self.assertEqual(event.get("type"), "batch_confirm")
        # 恢复后重做整批核对，只点这一批的 2 个动作（不多点）。
        self.assertEqual(len(backend.clicks) - clicks_before, 2)

    def test_cancel_before_press_sends_no_click(self) -> None:
        backend, controller, plan = self._prepared_with_carry(per_round=2)
        clicks_before = len(backend.clicks)
        controller.request_stop()
        event = controller.execute_batch(plan["batch"]["batch_id"])
        self.assertIn(event.get("type"), ("pause",))
        self.assertEqual(len(backend.clicks), clicks_before)


class ReuseLoggingTests(unittest.TestCase):
    """日志：复用不重复计时，命中与失效原因分开记，旧格式与开关语义不变。"""

    def setUp(self) -> None:
        self.puzzle = _board()
        self.calibration = _calibration(self.puzzle)
        self.root = TemporaryDirectory(prefix="reuse-perf-")
        self.addCleanup(self.root.cleanup)

    def test_round_event_marks_reuse_and_omits_capture_time(self) -> None:
        backend = BoardBackend(self.puzzle, self.calibration, actions_per_round=1)
        controller = _controller(
            self.puzzle, backend, SINGLE_TIMING, perf_root=Path(self.root.name)
        )
        _run_rounds(controller, rounds=3, carry=True)
        path = controller.perf.path
        controller.end_run("confirmed")
        from tametsi.live.test_perf import _read

        self.assertIsNotNone(path)
        events = _read(path)
        rounds = [item for item in events if item["event"] == "round"]
        self.assertEqual(rounds[0].get("reused"), False)
        self.assertEqual(rounds[1].get("reused"), True)
        self.assertIsNone(rounds[1]["ms"].get("capture"))
        self.assertIsNone(rounds[1]["ms"].get("recognize"))
        self.assertIsNone(rounds[1].get("recognize_ms"))
        # 阶段 4A：复用批尾帧没有截图/整帧识别，但身份核对真实发生，标题探针与结构
        # 核对的计时必须保留，不能连同未发生的抓图一起清空。
        self.assertIsNotNone(rounds[1]["ms"].get("title_probe"))
        self.assertIsNotNone(rounds[1]["ms"].get("structure"))
        self.assertEqual((rounds[1].get("title_cache") or {}).get("status"), "hit")
        self.assertEqual(rounds[1]["reuse"]["source_batch"], None)  # 单步没有 batch_id
        self.assertGreater(rounds[1]["reuse"]["age_ms"], 0.0)
        end = events[-1]
        self.assertEqual(end["event"], "end")
        self.assertEqual(end["captures"]["plan"], 1)
        self.assertEqual(end["captures"]["verify"], 3)
        self.assertEqual(end["reuse"]["hits"], 2)
        summary = summarize(events)
        item = summary["levels"][0]
        self.assertEqual(item["reused_rounds"], 2)
        self.assertEqual(item["reuse"]["hits"], 2)
        self.assertEqual(item["captures"]["plan"], 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
