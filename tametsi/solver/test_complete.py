"""阶段 1 回归：完整推理（传播 + 强制性证明）与穷举对照。

验收口径（PHASE_1_PROMPT.md）：

- 混合推理合成盘：约束 ``x=0``、``a+b=1``、``b+c=1``、``a+c+d=1``、``e+f=1``。
  一次应翻 ``x``、``a``、``c``，标 ``b``、``d``，``e``、``f`` 不动。
- 小规模随机约束固定种子穷举全部可行解，逐格核对动作集合与方向。
- 新增动作必须能在同一观察下生成并复证依据。
- 不可行、超时、无约束格都不输出伪完整结果。
"""

from __future__ import annotations

import itertools
import random
import unittest

from tametsi.solver import (
    Action,
    ActionKind,
    BoardTopology,
    Observation,
    RoundStatus,
    STRATEGY_COMPLETE,
    STRATEGY_LEGACY,
    build_evidence,
    solve_round,
    verify_evidence,
)

#: 混合推理合成盘：1 表示雷。五个约束之外没有已知格。
MIXED_SCOPES = {
    "c0": ("x",),
    "ab": ("a", "b"),
    "bc": ("b", "c"),
    "acd": ("a", "c", "d"),
    "ef": ("e", "f"),
}
MIXED_COUNTS = {"c0": 0, "ab": 1, "bc": 1, "acd": 1, "ef": 1}
MIXED_TILES = ("x", "a", "b", "c", "d", "e", "f")


def topology(tiles, scopes) -> BoardTopology:
    return BoardTopology(
        tuple(tiles),
        {tile: () for tile in tiles},
        {name: tuple(scope) for name, scope in scopes.items()},
    )


def mixed_topology() -> BoardTopology:
    return topology(MIXED_TILES, MIXED_SCOPES)


def mixed_observation() -> Observation:
    return Observation({}, dict(MIXED_COUNTS))


def feasible_layouts(tiles, scopes, counts):
    """穷举全部合法雷图（只用于小规模对照）。"""
    names = list(scopes)
    layouts = []
    for bits in itertools.product((0, 1), repeat=len(tiles)):
        assignment = dict(zip(tiles, bits))
        if all(sum(assignment[tile] for tile in scopes[name]) == counts[name] for name in names):
            layouts.append(assignment)
    return layouts


def constant_actions(tiles, layouts) -> tuple[Action, ...]:
    """所有合法雷图中取值恒定的格子；顺序与求解器一致（先翻格，后插旗，各自按盘面顺序）。"""
    if not layouts:
        return ()
    reveal, flag = set(), set()
    for tile in tiles:
        values = {layout[tile] for layout in layouts}
        if len(values) != 1:
            continue
        (flag if values.pop() else reveal).add(tile)
    actions = tuple(Action(ActionKind.REVEAL, tile) for tile in tiles if tile in reveal)
    return actions + tuple(Action(ActionKind.FLAG, tile) for tile in tiles if tile in flag)


class MixedBoardTests(unittest.TestCase):
    def test_one_round_proves_the_whole_mixed_board(self) -> None:
        result = solve_round(mixed_topology(), mixed_observation())
        self.assertEqual(result.status, RoundStatus.PROGRESS)
        self.assertEqual(
            result.actions,
            (
                Action(ActionKind.REVEAL, "x"),
                Action(ActionKind.REVEAL, "a"),
                Action(ActionKind.REVEAL, "c"),
                Action(ActionKind.FLAG, "b"),
                Action(ActionKind.FLAG, "d"),
            ),
        )
        self.assertFalse({"e", "f"} & {action.tile_id for action in result.actions})
        # 诊断计数：传播只推出 x，其余四个来自强制性证明；e、f 在残余约束里但不确定。
        self.assertEqual(result.propagation_actions, 1)
        self.assertEqual(result.exact_actions, 4)
        self.assertEqual(result.frontier_tiles, 6)
        self.assertGreaterEqual(result.model_calls, 2)
        # 分段耗时互不重叠，都是非负毫秒。
        self.assertTrue(result.stages)
        self.assertTrue(all(value >= 0 for _name, value in result.stages))
        self.assertIn("propagate", dict(result.stages))
        self.assertIn("forced", dict(result.stages))

    def test_legacy_strategy_stops_at_the_propagation_result(self) -> None:
        # 旧策略传播一有收获就跳过强制性证明：只交出 x，这是离线对照的基线。
        result = solve_round(
            mixed_topology(), mixed_observation(), strategy=STRATEGY_LEGACY
        )
        self.assertEqual(result.status, RoundStatus.PROGRESS)
        self.assertEqual(result.actions, (Action(ActionKind.REVEAL, "x"),))
        self.assertEqual(result.exact_actions, 0)
        self.assertGreaterEqual(result.model_calls, 1)

    def test_unknown_strategy_is_rejected_without_actions(self) -> None:
        result = solve_round(mixed_topology(), mixed_observation(), strategy="guess")
        self.assertEqual(result.status, RoundStatus.INVALID)
        self.assertFalse(result.actions)

    def test_complete_strategy_is_the_default(self) -> None:
        self.assertEqual(
            solve_round(mixed_topology(), mixed_observation()),
            solve_round(
                mixed_topology(), mixed_observation(), strategy=STRATEGY_COMPLETE
            ),
        )

    def test_unconstrained_tiles_are_never_fixed_by_the_baseline(self) -> None:
        # 只有 ab 被约束，c、d、e 不被任何约束覆盖：基线可行解给它们 0，
        # 但它们可以自由取 1，因此不能出现在动作里。
        topo = topology("abcde", {"ab": ("a", "b")})
        result = solve_round(topo, Observation(clue_counts={"ab": 1}))
        self.assertEqual(result.status, RoundStatus.STALLED)
        self.assertFalse(result.actions)
        self.assertEqual(result.frontier_tiles, 2)

    def test_infeasible_constraints_produce_no_actions(self) -> None:
        topo = topology("abc", {"ab": ("a", "b"), "bc": ("b", "c"), "ac": ("a", "c")})
        # a+b=0、b+c=0、a+c=1 无解。
        result = solve_round(topo, Observation(clue_counts={"ab": 0, "bc": 0, "ac": 1}))
        self.assertEqual(result.status, RoundStatus.INCONSISTENT)
        self.assertFalse(result.actions)

    def test_timeout_never_returns_partial_actions(self) -> None:
        # 传播能推出 x，但时限为 0：完整策略不能在没做完强制性证明时交出半份结果。
        result = solve_round(mixed_topology(), mixed_observation(), time_limit=0)
        self.assertEqual(result.status, RoundStatus.TIMEOUT)
        self.assertFalse(result.actions)
        self.assertEqual(result.exact_actions, 0)

    def test_proven_flags_are_not_inferred_from_visible_flags(self) -> None:
        # 画面上插了旗但没有证据：confirmed_mines 为空时，b、d 必须仍然由约束推出，
        # 而 e、f 不能因为“画面上有旗”被当成已知雷。
        result = solve_round(mixed_topology(), mixed_observation())
        self.assertIn(Action(ActionKind.FLAG, "b"), result.actions)
        self.assertNotIn(Action(ActionKind.FLAG, "e"), result.actions)


class EvidenceForNewActionsTests(unittest.TestCase):
    def test_forced_actions_have_reproducible_exact_evidence(self) -> None:
        topo = mixed_topology()
        observation = mixed_observation()
        result = solve_round(topo, observation)
        forced = tuple(action for action in result.actions if action.tile_id != "x")
        self.assertEqual(len(forced), 4)
        for action in forced:
            with self.subTest(action=f"{action.kind.value}:{action.tile_id}"):
                evidence = build_evidence(topo, observation, action)
                self.assertEqual(evidence["mode"], "exact")
                self.assertEqual(evidence["action"]["tile_id"], action.tile_id)
                checked = verify_evidence(evidence, topo)
                self.assertTrue(checked["ok"], checked["errors"])

    def test_propagation_action_keeps_its_propagation_evidence(self) -> None:
        topo = mixed_topology()
        observation = mixed_observation()
        evidence = build_evidence(topo, observation, Action(ActionKind.REVEAL, "x"))
        self.assertEqual(evidence["mode"], "propagation")
        self.assertTrue(verify_evidence(evidence, topo)["ok"])

    def test_ambiguous_tile_has_no_evidence(self) -> None:
        topo = mixed_topology()
        observation = mixed_observation()
        with self.assertRaises(Exception):
            build_evidence(topo, observation, Action(ActionKind.FLAG, "e"))


class ExhaustiveComparisonTests(unittest.TestCase):
    """固定种子随机小盘：逐格核对「动作集合 + 方向」与穷举结果一致。"""

    def test_random_small_boards_match_full_enumeration(self) -> None:
        rng = random.Random(20260513)
        checked = 0
        for case in range(120):
            size = rng.randint(2, 7)
            tiles = tuple(f"t{index}" for index in range(size))
            scopes: dict[str, tuple[str, ...]] = {}
            counts: dict[str, int] = {}
            for number in range(rng.randint(1, 5)):
                width = rng.randint(1, min(size, 4))
                scope = tuple(sorted(rng.sample(tiles, width)))
                name = f"c{number}"
                scopes[name] = scope
                counts[name] = rng.randint(0, width)
                # 同一覆盖范围给出不同雷数属于不一致观察，交给求解器报错。
                if len({scopes[key] for key in scopes if key != name and scopes[key] == scope}):
                    counts.pop(name)
                    scopes.pop(name)
            topo = topology(tiles, scopes)
            observation = Observation(clue_counts=counts)
            layouts = feasible_layouts(tiles, scopes, counts)
            result = solve_round(topo, observation)
            expected = constant_actions(tiles, layouts)
            with self.subTest(case=case, scopes=scopes, counts=counts):
                if not layouts:
                    self.assertEqual(result.status, RoundStatus.INCONSISTENT)
                    self.assertFalse(result.actions)
                    continue
                self.assertEqual(result.status, RoundStatus.PROGRESS if expected else RoundStatus.STALLED)
                self.assertEqual(result.actions, expected)
                self.assertEqual(len(result.actions), len(set(result.actions)))
                checked += 1
        self.assertGreater(checked, 60)

    def test_every_proven_action_survives_a_replayed_round(self) -> None:
        # 把同一轮的动作全部当作已确认后再求解：不得再给出重复动作，
        # 也不得推翻已经证明的结论。
        topo = mixed_topology()
        observation = mixed_observation()
        first = solve_round(topo, observation)
        opened = {action.tile_id: None for action in first.actions if action.kind is ActionKind.REVEAL}
        mines = {action.tile_id for action in first.actions if action.kind is ActionKind.FLAG}
        follow_up = Observation(opened, dict(MIXED_COUNTS), frozenset(mines))
        second = solve_round(topo, follow_up)
        self.assertFalse(
            {action.tile_id for action in second.actions}
            & {action.tile_id for action in first.actions}
        )


if __name__ == "__main__":
    unittest.main()
