"""阶段 1 回归：可见旗重证的收敛界（不再硬编码 20 轮）。

``live/step.py`` 在求解前会把「求解器已证明是雷、画面上已经插旗」的格子并入
``confirmed_mines`` 再重解，否则下一轮会把同一格再判一次插旗。旧实现把这个循环写死
为 20 轮：棋盘上可见旗多于 20 面时可能在仍含「已插旗」动作的结果上悄悄返回。现在的
界是 ``len(可见旗) + 1``，并在用尽界仍未收敛时报 ``ERROR``（不输出伪完整结果）。

这些用例不需要游戏窗口，也不发送输入。
"""

from __future__ import annotations

import unittest
from unittest import mock

from tametsi.live import step as step_module
from tametsi.live.step import _absorbed_observation, solve_snapshot
from tametsi.live.test_run import _calibration, _puzzle, _snapshot
from tametsi.solver import Action, ActionKind, Observation, RoundResult, RoundStatus
from tametsi.solver.offline import topology_from_puzzle

#: 25 面可见旗：旧实现在第 20 轮就会停下。
FLAGS = tuple(f"f{index:02d}" for index in range(1, 26))


class VisibleFlagAbsorptionTests(unittest.TestCase):
    """可见旗并入与收敛界。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.topology = topology_from_puzzle(self.puzzle)

    def test_trace_records_the_limit_from_the_visible_flags(self) -> None:
        """真实求解器：没有可并入的证明时，界仍是「可见旗数 + 1」。"""
        snapshot = _snapshot(
            self.puzzle,
            _calibration(self.puzzle),
            flags=("a", "b"),
            confirmed=(),
            counts={"total": 1},
        )
        trace: dict = {}
        observation, result = solve_snapshot(
            self.puzzle, snapshot.analysis, time_limit=5.0, trace=trace
        )
        self.assertEqual(trace["visible_flags"], 2)
        self.assertEqual(trace["absorb_limit"], 3)
        self.assertEqual(trace["absorb_passes"], 0)
        self.assertEqual(trace["confirmed_mines"], 0)
        self.assertEqual(observation.confirmed_mines, frozenset())
        # 只有一个总数线索、两格未知：没有可证动作，不能凭空输出。
        self.assertNotEqual(result.status, RoundStatus.PROGRESS)

    def test_absorption_reaches_every_visible_flag(self) -> None:
        """25 面旗必须能全部并入：证明旧硬编码 20 轮不够。"""

        def fake_solve(topology, observation, time_limit=0.0):
            pending = [tile for tile in FLAGS if tile not in observation.confirmed_mines]
            if pending:
                return RoundResult(RoundStatus.PROGRESS, (Action(ActionKind.FLAG, pending[0]),))
            return RoundResult(RoundStatus.COMPLETE)

        trace: dict = {}
        with mock.patch.object(step_module, "solve_round", side_effect=fake_solve):
            observation, result = _absorbed_observation(
                self.topology, Observation(), FLAGS, 5.0, trace=trace
            )

        self.assertEqual(trace["absorb_limit"], len(FLAGS) + 1)
        self.assertEqual(trace["absorb_passes"], len(FLAGS))
        self.assertEqual(trace["confirmed_mines"], len(FLAGS))
        self.assertEqual(result.status, RoundStatus.COMPLETE)
        self.assertEqual(observation.confirmed_mines, frozenset(FLAGS))

    def test_already_confirmed_flags_shorten_the_loop(self) -> None:
        """跨轮累计的 ``confirmed_mines`` 先并入，循环只为剩余旗运行。"""

        def fake_solve(topology, observation, time_limit=0.0):
            pending = [tile for tile in FLAGS if tile not in observation.confirmed_mines]
            if pending:
                return RoundResult(RoundStatus.PROGRESS, (Action(ActionKind.FLAG, pending[0]),))
            return RoundResult(RoundStatus.COMPLETE)

        trace: dict = {}
        carried = frozenset(FLAGS[:5])
        with mock.patch.object(step_module, "solve_round", side_effect=fake_solve):
            observation, _result = _absorbed_observation(
                self.topology, Observation(), FLAGS, 5.0, confirmed_mines=carried, trace=trace
            )

        self.assertEqual(trace["absorb_passes"], len(FLAGS) - len(carried))
        self.assertEqual(observation.confirmed_mines, frozenset(FLAGS))

    def test_no_visible_flag_only_solves_once(self) -> None:
        """没有可见旗时不重复求解，也不产生多余的重证轮数。"""
        calls: list[Observation] = []

        def fake_solve(topology, observation, time_limit=0.0):
            calls.append(observation)
            return RoundResult(RoundStatus.PROGRESS, (Action(ActionKind.REVEAL, "a"),))

        trace: dict = {}
        with mock.patch.object(step_module, "solve_round", side_effect=fake_solve):
            observation, result = _absorbed_observation(self.topology, Observation(), (), 5.0, trace=trace)

        self.assertEqual(len(calls), 1)
        self.assertEqual(trace["absorb_limit"], 1)
        self.assertEqual(trace["absorb_passes"], 0)
        self.assertEqual(trace["visible_flags"], 0)
        self.assertEqual(result.actions, (Action(ActionKind.REVEAL, "a"),))
        self.assertEqual(observation.confirmed_mines, frozenset())

    def test_non_progress_status_is_not_absorbed(self) -> None:
        """``STALLED`` / 超时等状态不进入重证循环，原样返回给调用方。"""
        for status in (RoundStatus.STALLED, RoundStatus.TIMEOUT, RoundStatus.INCONSISTENT):
            with self.subTest(status=status):
                trace: dict = {}
                with mock.patch.object(
                    step_module,
                    "solve_round",
                    return_value=RoundResult(status, (), "模拟无进展"),
                ):
                    observation, result = _absorbed_observation(
                        self.topology, Observation(), ("a", "b"), 5.0, trace=trace
                    )
                self.assertEqual(result.status, status)
                self.assertEqual(result.actions, ())
                self.assertEqual(trace["absorb_limit"], 3)
                self.assertEqual(trace["absorb_passes"], 0)

    def test_unproven_visible_flag_stays_out_of_confirmed(self) -> None:
        """画面上有旗但求解器没有证明它是雷时，不得并入已确认雷。"""
        with mock.patch.object(
            step_module,
            "solve_round",
            return_value=RoundResult(RoundStatus.PROGRESS, (Action(ActionKind.REVEAL, "a"),)),
        ):
            observation, result = _absorbed_observation(
                self.topology, Observation(), ("b",), 5.0
            )
        self.assertEqual(observation.confirmed_mines, frozenset())
        self.assertEqual(result.actions, (Action(ActionKind.REVEAL, "a"),))

    def test_absorbed_observation_is_used_for_the_next_round(self) -> None:
        """并入后的观察必须作为下一轮输入（同一帧内不得再用旧旗重复插旗）。"""

        def fake_solve(topology, observation, time_limit=0.0):
            if "a" not in observation.confirmed_mines:
                return RoundResult(
                    RoundStatus.PROGRESS,
                    (Action(ActionKind.FLAG, "a"), Action(ActionKind.REVEAL, "b")),
                )
            return RoundResult(RoundStatus.PROGRESS, (Action(ActionKind.REVEAL, "b"),))

        with mock.patch.object(step_module, "solve_round", side_effect=fake_solve):
            observation, result = _absorbed_observation(self.topology, Observation(), ("a",), 5.0)

        self.assertIn("a", observation.confirmed_mines)
        self.assertEqual(result.actions, (Action(ActionKind.REVEAL, "b"),))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
