"""Regression tests for visible evidence, exact proofs and confirmed replay rounds."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tametsi.pos_det import ClueLine, Puzzle, Tile
from tametsi.solver import Action, ActionKind, BoardTopology, Observation, RoundStatus, run_replay, solve_round
from tametsi.solver.offline import OfflineBoard


def _topology(ids: str, **scopes: str) -> BoardTopology:
    return BoardTopology(tuple(ids), {tile: () for tile in ids}, {name: tuple(scope) for name, scope in scopes.items()})


class SolverTests(unittest.TestCase):
    def test_zero_and_question_mark_are_different_observations(self) -> None:
        topology = BoardTopology(("open", "next"), {"open": ("next",), "next": ("open",)})
        zero = solve_round(topology, Observation({"open": 0}))
        self.assertEqual(zero.actions, (Action(ActionKind.REVEAL, "next"),))
        question = solve_round(topology, Observation({"open": None}))
        self.assertEqual(question.status, RoundStatus.STALLED)
        self.assertFalse(question.actions)

    def test_alternative_witness_keeps_ambiguous_tiles_untouched(self) -> None:
        topology = _topology("abcde", first="ab", second="bc", third="acd", last="de")
        result = solve_round(topology, Observation(clue_counts={"first": 1, "second": 1, "third": 0, "last": 0}))
        self.assertEqual(result.status, RoundStatus.PROGRESS)
        self.assertEqual(
            result.actions,
            tuple(Action(ActionKind.REVEAL, tile) for tile in "acde") + (Action(ActionKind.FLAG, "b"),),
        )
        topology = _topology("abcdef", first="ab", second="bc", third="acd", last="ef")
        result = solve_round(topology, Observation(clue_counts={"first": 1, "second": 1, "third": 1, "last": 1}))
        self.assertEqual(result.status, RoundStatus.PROGRESS)
        self.assertEqual(
            result.actions,
            (Action(ActionKind.REVEAL, "a"), Action(ActionKind.REVEAL, "c"), Action(ActionKind.FLAG, "b"), Action(ActionKind.FLAG, "d")),
        )

    def test_different_hidden_layouts_have_identical_opening_actions(self) -> None:
        polygon = ((-1.0, -1.0), (1.0, -1.0), (0.0, 1.0))
        lines = tuple(ClueLine((tile,), (0.0, 0.0), 0.0, 1.0, False, (tile,)) for tile in "ab")

        def board(mines: str) -> OfflineBoard:
            tiles = tuple(Tile(tile, (0.0, 0.0), polygon, polygon, (), has_mine=tile in mines) for tile in "abcd")
            return OfflineBoard(Puzzle("example", "example", tiles, (), lines))

        left, right = board("ac"), board("ad")
        self.assertEqual(left.observe(), right.observe())
        first = solve_round(left.topology, left.observe())
        self.assertEqual(first, solve_round(right.topology, right.observe()))
        self.assertEqual(first.actions, (Action(ActionKind.REVEAL, "b"), Action(ActionKind.FLAG, "a")))
        replay = run_replay(left)
        self.assertEqual(replay.status, RoundStatus.STALLED)
        self.assertEqual(len(replay.rounds), 1)
        public_trace = json.loads(json.dumps(replay.to_dict()))
        self.assertEqual(public_trace["rounds"][0]["new_observation"]["confirmed_mines"], ["a"])

    def test_color_count_zero_reveals_rest_once_group_flags_are_proven(self) -> None:
        # color:0 覆盖 abcd，界面剩余数为 0 → 绝对读数 2；a、b 已被证明是雷，
        # 组内剩余为 0，c、d 可以安全翻开。
        topology = _topology("abcd", **{"color:0": "abcd"})
        observation = Observation({}, {"color:0": 2}, frozenset({"a", "b"}))
        result = solve_round(topology, observation)
        self.assertEqual(result.status, RoundStatus.PROGRESS)
        self.assertEqual(
            result.actions, (Action(ActionKind.REVEAL, "c"), Action(ActionKind.REVEAL, "d"))
        )

    def test_color_count_zero_with_unproven_flags_keeps_using_public_constraints(self) -> None:
        # 同样的 color:0 读数，但画面上的旗没有被证明：不能把组内剩余格当安全，
        # 只能继续用其他公开约束推导（这里 line:0 是全雷范围）。
        topology = _topology("abcdef", **{"color:0": "abcd", "direct": "ef"})
        observation = Observation({}, {"color:0": 2, "direct": 2})
        result = solve_round(topology, observation)
        self.assertEqual(result.status, RoundStatus.PROGRESS)
        self.assertEqual(
            result.actions, (Action(ActionKind.FLAG, "e"), Action(ActionKind.FLAG, "f"))
        )
        revealed = {action.tile_id for action in result.actions if action.kind is ActionKind.REVEAL}
        self.assertFalse(revealed & {"a", "b", "c", "d"})

    def test_witness_score_supports_more_than_127_mines(self) -> None:
        # All 260 cells are ambiguous even though every baseline has 130 mines.
        ids = tuple(str(n) for n in range(260))
        pairs = {f"pair:{n}": ids[n:n + 2] for n in range(0, len(ids), 2)}
        topology = BoardTopology(ids, dict.fromkeys(ids, ()), pairs)
        result = solve_round(topology, Observation(clue_counts=dict.fromkeys(pairs, 1)))
        self.assertEqual(result.status, RoundStatus.STALLED)
        self.assertFalse(result.actions)

    def test_incompatible_constraints_withhold_even_obvious_actions(self) -> None:
        topology = _topology("abcd", direct="d", first="ab", second="bc", third="ac")
        result = solve_round(topology, Observation(clue_counts={"direct": 0, "first": 1, "second": 1, "third": 1}))
        self.assertEqual(result.status, RoundStatus.INCONSISTENT)
        self.assertFalse(result.actions)

    def test_timeout_withholds_actions(self) -> None:
        topology = _topology("abc", direct="c", ambiguous="ab")
        observation = Observation(clue_counts={"direct": 0, "ambiguous": 1})
        result = solve_round(topology, observation, time_limit=0)
        self.assertEqual(result.status, RoundStatus.TIMEOUT)
        self.assertFalse(result.actions)
        with patch("tametsi.solver.deduction.milp", return_value=SimpleNamespace(status=1, x=[1.0, 0.0])):
            result = solve_round(topology, observation)
        self.assertEqual(result.status, RoundStatus.TIMEOUT)
        self.assertFalse(result.actions)

    def test_invalid_integer_witness_withholds_actions(self) -> None:
        topology = _topology("ab", total="ab")
        observation = Observation(clue_counts={"total": 1})
        with patch("tametsi.solver.deduction.milp", return_value=SimpleNamespace(status=0, x=[0.0, 0.0])):
            result = solve_round(topology, observation)
        self.assertEqual(result.status, RoundStatus.ERROR)
        self.assertFalse(result.actions)

    def test_replay_waits_for_action_confirmation(self) -> None:
        class UnconfirmedBoard:
            topology = _topology("a", total="a")

            def observe(self):
                return Observation(clue_counts={"total": 0})

            def apply(self, actions):
                pass

            def completed(self):
                return False

        result = run_replay(UnconfirmedBoard())
        self.assertEqual(result.status, RoundStatus.ERROR)
        self.assertFalse(result.rounds)


if __name__ == "__main__":
    unittest.main()
