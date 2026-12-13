"""阶段 2C：单步来源记录（求解时采集、界面浏览时不重算）。

覆盖：

- ``solve_round(explain=True)`` 记录原始约束、传播规则、整数模型行与强制变量，
  且动作与 ``explain=False`` 完全一致；
- 多轮传播、已满足（计数 0）仍有未知格的约束、颜色与总数；
- ``recorded_view`` 只做转换：同一份记录可给同轮不同动作复用，不调用求解/复证；
- ``StepController`` 只在单步请求（``prepare(explain=True)``）里带记录，自动运行不带；
  浏览记录不会触发 ``evidence_for_plan`` 或 ``verify_with_puzzle``。
"""

from __future__ import annotations

import unittest
from unittest import mock

from tametsi.live.explain import recorded_view
from tametsi.live.run import LiveAdapter
from tametsi.live.session import StepController
from tametsi.live.test_run import TEST_TIMING, ScriptedBackend, _calibration, _puzzle, _snapshot
from tametsi.solver import Action, ActionKind, BoardTopology, Observation, RoundStatus, solve_round


def _topology() -> BoardTopology:
    return BoardTopology(
        ("a", "b", "c", "d"),
        {tile: () for tile in "abcd"},
        {
            "line:0": ("a", "b"),
            "line:1": ("b", "c"),
            "line:2": ("c", "d"),
            "color:0": ("a", "b", "c"),
            "total": ("a", "b", "c", "d"),
        },
    )


class ExplanationRecordingTests(unittest.TestCase):
    def test_explain_is_optional_and_does_not_change_actions(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:0": 0, "line:1": 0, "line:2": 1})
        plain = solve_round(topology, observation)
        detailed = solve_round(topology, observation, explain=True)
        self.assertIsNone(plain.explain)
        self.assertIsNotNone(detailed.explain)
        self.assertEqual(plain.status, detailed.status)
        self.assertEqual(plain.actions, detailed.actions)
        self.assertEqual(
            tuple(name for name, _value in plain.stages),
            tuple(name for name, _value in detailed.stages),
        )

    def test_multi_round_propagation_records_rule_and_known_cells(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:0": 0, "line:1": 0, "line:2": 1})
        result = solve_round(topology, observation, explain=True)
        self.assertEqual(result.status, RoundStatus.PROGRESS)
        self.assertIn(Action(ActionKind.FLAG, "d"), result.actions)
        explanation = result.explain or {}
        rounds = explanation["propagation"]["rounds"]
        self.assertGreaterEqual(len({entry["round"] for entry in rounds}), 2)
        flag_round = next(
            entry for entry in rounds if any(item["tile_id"] == "d" for item in entry["assigned"])
        )
        self.assertEqual(flag_round["rule"], "full")
        self.assertIn("line:2", flag_round["constraint_ids"])
        # 原始覆盖 c,d 里，c 在第 2 轮前已经被上一轮确定为安全格。
        self.assertEqual(set(flag_round["known_removed"]), {"c"})
        self.assertEqual(explanation["propagation"]["derivation"]["d"], rounds.index(flag_round))

    def test_zero_constraint_with_unknowns_is_kept(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:0": 0, "line:1": 0, "line:2": 1})
        explanation = solve_round(topology, observation, explain=True).explain or {}
        record = next(item for item in explanation["constraints"] if item["id"] == "line:0")
        self.assertEqual(record["original"], 0)
        self.assertEqual(record["remaining"], 0)
        self.assertEqual(set(record["known_safe"]), {"a", "b"})
        self.assertEqual(record["unknown"], [])
        # 触发时覆盖格还是未知，规则记录里保留原始范围。
        zero_round = next(
            entry for entry in explanation["propagation"]["rounds"] if "line:0" in entry["constraint_ids"]
        )
        self.assertEqual(set(zero_round["scope"]), {"a", "b"})
        self.assertEqual(zero_round["rule"], "zero")

    def test_exact_inference_records_model_variables_and_rows(self) -> None:
        topology = BoardTopology(
            ("a", "b", "c"),
            {tile: () for tile in "abc"},
            {"line:0": ("a", "b"), "line:1": ("a", "b", "c")},
        )
        observation = Observation({}, {"line:0": 1, "line:1": 2})
        result = solve_round(topology, observation, explain=True)
        self.assertEqual(result.status, RoundStatus.PROGRESS)
        self.assertIn(Action(ActionKind.FLAG, "c"), result.actions)
        explanation = result.explain or {}
        self.assertEqual(set(explanation["model"]["variables"]), {"a", "b", "c"})
        self.assertEqual(len(explanation["model"]["rows"]), 2)
        self.assertEqual(
            {(item["tile_id"], item["state"]) for item in explanation["exact"]},
            {("c", "mine")},
        )
        view = recorded_view(
            None,
            observation,
            Action(ActionKind.FLAG, "c"),
            explanation,
        )
        self.assertIn("整数模型", view["source_label"])
        self.assertEqual(view["highlight"]["inference"], ["a", "b", "c"])

    def test_propagation_view_highlight_separates_known_and_unknown(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:0": 0, "line:1": 0, "line:2": 1})
        result = solve_round(topology, observation, explain=True)
        view = recorded_view(
            None, observation, Action(ActionKind.FLAG, "d"), result.explain or {}
        )
        roles = {item["tile_id"]: item["role"] for item in view["highlight"]["covered"]}
        self.assertEqual(roles["d"], "target")
        self.assertNotIn("a", roles)
        self.assertEqual(roles["c"], "known-safe")
        self.assertEqual(
            {item["constraint_id"] for item in view["highlight"]["clues"]},
            {"line:1", "line:2"},
        )
        self.assertTrue(view["highlight"]["premises"])
        last = view["constraints"][-1]
        self.assertEqual(last["remaining"], 1)
        self.assertEqual(last["unknown"], ["d"])
        self.assertEqual(last["inferred_safe"], ["c"])
        self.assertEqual(last["opened"], [])

    def test_hud_reading_is_kept_separate_from_the_original_value(self) -> None:
        topology = _topology()
        observation = Observation({}, {"color:0": 2, "total": 3})
        explanation = solve_round(topology, observation, explain=True).explain or {}
        view = recorded_view(
            None,
            observation,
            Action(ActionKind.FLAG, "d"),
            explanation,
            hud={"color:0": 0, "total": 3},
        )
        by_id = {item["id"]: item for item in view["constraints"]}
        self.assertEqual(by_id["color:0"]["original"], 2)
        self.assertEqual(by_id["color:0"]["visible"], 0)
        self.assertEqual(by_id["total"]["visible"], 3)
        self.assertEqual(by_id["color:0"]["kind"], "color")
        self.assertEqual(by_id["total"]["kind"], "total")

    def test_same_round_record_can_serve_another_action_without_solving(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:0": 0, "line:1": 0, "line:2": 1})
        result = solve_round(topology, observation, explain=True)
        with mock.patch("tametsi.solver.deduction.solve_round", side_effect=AssertionError):
            first = recorded_view(None, observation, Action(ActionKind.REVEAL, "a"), result.explain)
            second = recorded_view(None, observation, Action(ActionKind.FLAG, "d"), result.explain)
        self.assertIs(first["recorded"], second["recorded"])
        self.assertEqual(first["action"]["tile_id"], "a")
        self.assertEqual(second["action"]["tile_id"], "d")


class StepExplanationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def test_single_step_prepare_records_and_browse_does_not_resolve(self) -> None:
        backend = ScriptedBackend([_snapshot(self.puzzle, self.calibration)])
        controller = StepController(self.puzzle, backend, execute=False, timings=TEST_TIMING)
        event = controller.prepare(limit=1, explain=True)
        self.assertIsNotNone(event.get("recorded"))
        with mock.patch(
            "tametsi.live.evidence.evidence_for_plan", side_effect=AssertionError("不应重算")
        ), mock.patch(
            "tametsi.live.evidence.verify_with_puzzle", side_effect=AssertionError("不应复证")
        ):
            view = controller.evidence(event["action_id"])
            again = controller.evidence(event["action_id"])
        self.assertEqual(view["mode"], "recorded")
        self.assertEqual(again["mode"], "recorded")
        self.assertEqual(view["action"]["tile_id"], event["action"]["tile_id"])
        self.assertEqual(controller.explain_calls, 2)

    def test_auto_prepare_does_not_build_explanation(self) -> None:
        backend = ScriptedBackend([_snapshot(self.puzzle, self.calibration)])
        controller = StepController(self.puzzle, backend, execute=False, timings=TEST_TIMING)
        event = controller.prepare(limit=None)
        self.assertIsNone(event.get("recorded"))

    def test_explanation_only_covers_the_single_step_solve(self) -> None:
        # 自动链路里 solve 根本不带 explain；这里直接验证适配器只在要求时记录。
        backend = ScriptedBackend([_snapshot(self.puzzle, self.calibration)])
        adapter = LiveAdapter(self.puzzle, backend, execute=False, timings=TEST_TIMING)
        adapter.observe()
        self.assertIsNone(adapter.solution.result.explain)
        adapter.solution = None
        adapter.explain_next = True
        adapter.observe()
        self.assertIsNotNone(adapter.solution.result.explain)


if __name__ == "__main__":
    unittest.main()
