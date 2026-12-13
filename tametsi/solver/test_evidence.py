"""阶段 6：推理依据的生成与独立复证。"""

from __future__ import annotations

import json
import unittest

from .evidence import (
    EvidenceError,
    build_evidence,
    constraint_catalog,
    verify_evidence,
)
from .model import Action, ActionKind, BoardTopology, Observation


def _topology() -> BoardTopology:
    return BoardTopology(
        tile_ids=("a", "b", "c", "d"),
        adjacency={"a": ("b", "c"), "b": ("a",), "c": ("a",), "d": ("c",)},
        clue_scopes={
            "line:1": ("a", "b", "c"),
            "line:2": ("c", "d"),
            "total": ("a", "b", "c", "d"),
        },
    )


class CatalogTests(unittest.TestCase):
    def test_number_and_clue_records_keep_known_and_remaining(self) -> None:
        topology = _topology()
        observation = Observation({"a": 1}, {"line:1": 0, "total": 2}, frozenset({"b"}))

        catalog = constraint_catalog(
            topology,
            observation,
            locations={"tiles": {"a": (10, 20)}, "clues": {"line:1": (5, 6)}},
            colors={"line:1": "#112233"},
        )
        by_id = {record.id: record for record in catalog}

        number = by_id["adj:a"]
        self.assertEqual(number.kind, "number")
        self.assertEqual(number.label, "adj:a=1")
        self.assertEqual(number.scope, ("b", "c"))
        self.assertEqual(number.known_mines, ("b",))
        self.assertEqual(number.known_safe, ())
        self.assertEqual(number.unknown, ("c",))
        self.assertEqual(number.remaining, 0)
        self.assertEqual(number.source, {"type": "tile", "tile_id": "a", "point": [10, 20]})

        line = by_id["line:1"]
        self.assertEqual(line.kind, "line")
        self.assertEqual(line.known_mines, ("b",))
        self.assertEqual(line.unknown, ("c",))
        self.assertEqual(line.remaining, -1)
        self.assertEqual(line.source["point"], [5, 6])

        total = by_id["total"]
        self.assertEqual(total.kind, "total")
        self.assertEqual(total.scope, ("a", "b", "c", "d"))
        self.assertEqual(total.remaining, 1)

    def test_question_mark_number_is_not_a_constraint(self) -> None:
        catalog = constraint_catalog(
            _topology(), Observation({"a": None}, {"total": 0}, frozenset())
        )
        self.assertNotIn("adj:a", {record.id for record in catalog})


class PropagationTests(unittest.TestCase):
    def test_zero_line_explains_reveals_and_chain_dependencies(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:1": 0, "line:2": 0}, frozenset())

        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "d"))

        self.assertEqual(evidence["mode"], "propagation")
        self.assertEqual([item["id"] for item in evidence["constraints"]], ["line:1", "line:2"])
        chain = evidence["propagation"]["chain"]
        self.assertEqual([step["step_id"] for step in chain], ["d000", "d001"])
        self.assertEqual(chain[0]["constraint_ids"], ["line:1"])
        self.assertEqual(chain[0]["rule"], "constraint-empty")
        self.assertEqual(
            [item["tile_id"] for item in chain[0]["assigned"]], ["a", "b", "c"]
        )
        self.assertEqual(chain[1]["constraint_ids"], ["line:2"])
        self.assertEqual(chain[1]["depends_on"], ["d000"])
        self.assertEqual(evidence["highlight"]["target"], {"tile_id": "d"})
        self.assertEqual(evidence["propagation"]["target_step_id"], "d001")

        result = verify_evidence(evidence, topology)
        self.assertTrue(result["ok"], result["errors"])

    def test_tampered_chain_is_rejected(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:1": 0, "line:2": 0}, frozenset())
        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "d"))
        evidence["propagation"]["chain"][1]["assigned"] = [{"tile_id": "c", "state": "mine"}]

        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertTrue(any("d001" in error for error in result["errors"]))

    def test_reveal_changed_to_flag_is_rejected(self) -> None:
        """同一份传播证据把目标动作从翻开改成插旗，结论与方向不符，必须拒绝。"""
        topology = _topology()
        observation = Observation({}, {"line:1": 0, "line:2": 0}, frozenset())
        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "d"))
        evidence["action"] = {"kind": "flag", "tile_id": "d"}

        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("动作方向" in error for error in result["errors"]), result["errors"]
        )

    def test_deleted_constraints_are_rejected(self) -> None:
        """删掉整份 constraints[] 后，证据不再包含被引用的约束。"""
        topology = _topology()
        observation = Observation({}, {"line:1": 0, "line:2": 0}, frozenset())
        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "d"))
        evidence["constraints"] = []

        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("constraints" in error for error in result["errors"]), result["errors"]
        )

    def test_missing_dependency_is_rejected(self) -> None:
        """去掉一步的 depends_on 会同时破坏链结构与引用完整性。"""
        topology = _topology()
        observation = Observation({}, {"line:1": 0, "line:2": 0}, frozenset())
        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "d"))
        evidence["propagation"]["chain"][1]["depends_on"] = []

        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertTrue(any("depends_on" in error for error in result["errors"]))

    def test_dropped_step_is_rejected(self) -> None:
        """链上少一步时重建出的链与保存的链不一致。"""
        topology = _topology()
        observation = Observation({}, {"line:1": 0, "line:2": 0}, frozenset())
        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "d"))
        del evidence["propagation"]["chain"][0]

        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertTrue(any("推导链" in error for error in result["errors"]))


class ExactTests(unittest.TestCase):
    def _observation(self) -> Observation:
        return Observation({}, {"line:1": 1, "line:2": 1}, frozenset())

    def test_exact_evidence_proves_subtraction_case(self) -> None:
        topology = BoardTopology(
            tile_ids=("a", "b", "c"),
            adjacency={"a": (), "b": (), "c": ()},
            clue_scopes={"line:1": ("a", "b"), "line:2": ("a", "b", "c")},
        )
        observation = self._observation()

        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "c"))

        self.assertEqual(evidence["mode"], "exact")
        self.assertEqual(evidence["target_state"], "safe")
        exact = evidence["exact"]
        self.assertEqual(exact["assumption"]["state"], "mine")
        self.assertEqual(
            sorted(item["id"] for item in exact["sufficient"]), ["line:1", "line:2"]
        )
        self.assertTrue(exact["minimized"])
        self.assertFalse(exact["timeout"])
        result = verify_evidence(evidence, topology)
        self.assertTrue(result["ok"], result["errors"])

    def test_insufficient_or_tampered_set_is_rejected(self) -> None:
        topology = BoardTopology(
            tile_ids=("a", "b", "c"),
            adjacency={"a": (), "b": (), "c": ()},
            clue_scopes={"line:1": ("a", "b"), "line:2": ("a", "b", "c")},
        )
        observation = self._observation()
        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "c"))

        evidence["exact"]["sufficient"] = [
            item for item in evidence["exact"]["sufficient"] if item["id"] != "line:1"
        ]
        evidence["constraints"] = [
            item for item in evidence["constraints"] if item["id"] != "line:1"
        ]
        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertIn("未能复证该动作", " ".join(result["errors"]))

    def test_tampered_constraint_value_is_rejected(self) -> None:
        topology = BoardTopology(
            tile_ids=("a", "b", "c"),
            adjacency={"a": (), "b": (), "c": ()},
            clue_scopes={"line:1": ("a", "b"), "line:2": ("a", "b", "c")},
        )
        observation = self._observation()
        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "c"))
        evidence["constraints"][0]["absolute"] = 2
        evidence["constraints"][0]["label"] = "line:1=2"

        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertTrue(any("absolute" in error for error in result["errors"]))

    def test_deleted_constraints_are_rejected(self) -> None:
        topology = BoardTopology(
            tile_ids=("a", "b", "c"),
            adjacency={"a": (), "b": (), "c": ()},
            clue_scopes={"line:1": ("a", "b"), "line:2": ("a", "b", "c")},
        )
        evidence = build_evidence(
            topology, self._observation(), Action(ActionKind.REVEAL, "c")
        )
        evidence["constraints"] = []

        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("constraints" in error for error in result["errors"]), result["errors"]
        )

    def test_flag_uses_safe_assumption(self) -> None:
        topology = BoardTopology(
            tile_ids=("a", "b", "c"),
            adjacency={"a": (), "b": (), "c": ()},
            clue_scopes={"line:1": ("a", "b"), "line:2": ("a", "b", "c")},
        )
        # a+b=1 且 a+b+c=2 → c 必为雷
        observation = Observation({}, {"line:1": 1, "line:2": 2}, frozenset())
        evidence = build_evidence(topology, observation, Action(ActionKind.FLAG, "c"))

        self.assertEqual(evidence["mode"], "exact")
        self.assertEqual(evidence["target_state"], "mine")
        self.assertEqual(evidence["exact"]["assumption"]["state"], "safe")
        self.assertTrue(verify_evidence(evidence, topology)["ok"])

    def test_unknown_target_is_reported(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:1": 1, "line:2": 1}, frozenset())
        with self.assertRaises(EvidenceError):
            build_evidence(topology, observation, Action(ActionKind.REVEAL, "zzz"))

    def test_json_round_trip(self) -> None:
        topology = _topology()
        observation = Observation({}, {"line:1": 0, "line:2": 0}, frozenset())
        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "d"))
        decoded = json.loads(json.dumps(evidence, ensure_ascii=False))
        self.assertTrue(verify_evidence(decoded, topology)["ok"])


if __name__ == "__main__":
    unittest.main()
