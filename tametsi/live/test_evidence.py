"""阶段 6 回归：轨迹/暂停计划的逐动作依据、点位与独立复证。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tametsi.live.calibration import Calibration, CountAnchor
from tametsi.live.evidence import (
    EvidenceLookupError,
    build_locations,
    calibration_for,
    calibration_from_json,
    clue_colors,
    evidence_for_plan,
    evidence_for_step,
    select_plan_actions,
    select_steps,
    verify_with_puzzle,
    write_evidence,
)
from tametsi.pos_det import ClueLine, ColorGroup, Puzzle, Tile
from tametsi.solver.evidence import EvidenceError

POLYGON = ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0))


def _tile(tile_id: str, x: float, edges: tuple[str, ...]) -> Tile:
    polygon = tuple((px + x, py) for px, py in POLYGON)
    return Tile(tile_id, (x, 0.0), POLYGON, polygon, edges)


def _puzzle() -> Puzzle:
    tiles = (
        _tile("a", 0.0, ("b",)),
        _tile("b", 10.0, ("a", "c")),
        _tile("c", 20.0, ("b",)),
    )
    lines = (
        ClueLine(("a", "b"), (5.0, -3.0), 0.0, 1.0, False, ("a", "b")),
        ClueLine(("a", "b", "c"), (15.0, 12.0), 0.0, 1.0, False, ("a", "b", "c")),
    )
    colors = (ColorGroup(("a", "b"), "#ff0000", False, ("a", "b")),)
    return Puzzle("synthetic6", "Synthetic 6", tiles, colors, lines, source="synthetic6.puz")


def _calibration(puzzle: Puzzle) -> Calibration:
    return Calibration(
        puzzle_id=puzzle.id,
        client_size=(240, 120),
        scale=2.0,
        offset=(10.0, 5.0),
        method="test",
        count_anchors=(CountAnchor("total", (180.0, 90.0, 20.0, 12.0)),),
    )


def _trajectory() -> dict:
    observation = {
        "open_clues": {},
        "clue_counts": {"line:0": 0},
        "confirmed_mines": [],
    }
    return {
        "version": 3,
        "calibration": {
            "client_size": [240, 120],
            "scale": 2.0,
            "offset": [10.0, 5.0],
            "method": "test",
        },
        "steps": [
            {
                "index": 1,
                "action_id": "act-0001",
                "batch_id": "batch-0001",
                "proof_id": "snap-0001",
                "observation_before": observation,
                "action": {"kind": "reveal", "tile_id": "a"},
                "disposition": "confirmed",
            },
            {
                "index": 2,
                "action_id": "act-0002",
                "batch_id": "batch-0001",
                "proof_id": "snap-0001",
                "observation_before": observation,
                "action": {"kind": "reveal", "tile_id": "b"},
                "disposition": "confirmed",
            },
        ],
    }


class LocationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def test_tiles_lines_and_counts_get_client_points(self) -> None:
        locations = build_locations(self.puzzle, self.calibration)
        tile_a = self.calibration.tile_center(self.puzzle.tile("a"))
        self.assertEqual(locations["tiles"]["a"], [round(tile_a[0], 2), round(tile_a[1], 2)])
        line = self.puzzle.clue_lines[0]
        expected = self.calibration.to_pixel(*line.text_location)
        self.assertEqual(
            locations["clues"]["line:0"], [round(expected[0], 2), round(expected[1], 2)]
        )
        self.assertEqual(locations["clues"]["total"], [180.0, 90.0])
        self.assertEqual(locations["client_size"], [240, 120])

    def test_missing_calibration_leaves_points_empty(self) -> None:
        locations = build_locations(self.puzzle)
        self.assertEqual(locations["tiles"], {})
        self.assertEqual(locations["clues"], {})
        self.assertIsNone(locations["client_size"])

    def test_colors_follow_the_puz_order(self) -> None:
        self.assertEqual(clue_colors(self.puzzle), {"color:0": "#ff0000"})

    def test_trajectory_calibration_is_rebuilt_and_preferred(self) -> None:
        document = _trajectory()
        rebuilt = calibration_from_json(document["calibration"], self.puzzle)
        assert rebuilt is not None
        self.assertEqual(rebuilt.client_size, (240, 120))
        self.assertEqual(rebuilt.puzzle_id, "synthetic6")
        self.assertIsNone(calibration_from_json({}, self.puzzle))
        # 没有落盘的默认标定时，使用产物里保存的 scale/offset。
        chosen = calibration_for(self.puzzle, document["calibration"])
        assert chosen is not None
        self.assertEqual(chosen.scale, rebuilt.scale)
        self.assertEqual(chosen.offset, rebuilt.offset)


class TrajectoryEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.trajectory = _trajectory()

    def test_propagation_action_exposes_chain_and_highlights(self) -> None:
        steps = select_steps(self.trajectory, action_id="act-0001")
        evidence = evidence_for_step(steps[0], self.puzzle, calibration=self.calibration)
        self.assertEqual(evidence["mode"], "propagation")
        self.assertEqual(evidence["target_state"], "safe")
        self.assertEqual(evidence["action_id"], "act-0001")
        self.assertEqual(evidence["batch_id"], "batch-0001")
        self.assertEqual(evidence["proof_id"], "snap-0001")
        self.assertEqual([item["id"] for item in evidence["constraints"]], ["line:0"])
        chain = evidence["propagation"]["chain"]
        self.assertEqual(chain[0]["constraint_ids"], ["line:0"])
        self.assertEqual(
            sorted(item["tile_id"] for item in chain[0]["assigned"]), ["a", "b"]
        )
        highlight = evidence["highlight"]
        self.assertEqual(highlight["target"]["tile_id"], "a")
        self.assertIn("point", highlight["target"])
        self.assertEqual(highlight["clues"][0]["constraint_id"], "line:0")
        self.assertIn("point", highlight["clues"][0])
        self.assertEqual(highlight["inference"], ["a", "b"])
        tile_b = self.calibration.tile_center(self.puzzle.tile("b"))
        self.assertEqual(evidence["locations"]["tiles"]["b"], [round(tile_b[0], 2), round(tile_b[1], 2)])
        self.assertTrue(verify_with_puzzle(evidence, self.puzzle)["ok"])

    def test_exact_action_lists_minimal_sufficient_constraints(self) -> None:
        trajectory = {
            "steps": [
                {
                    "index": 1,
                    "action_id": "act-0001",
                    "observation_before": {
                        "open_clues": {},
                        "clue_counts": {"line:0": 1, "line:1": 1},
                        "confirmed_mines": [],
                    },
                    "action": {"kind": "reveal", "tile_id": "c"},
                }
            ]
        }
        evidence = evidence_for_step(trajectory["steps"][0], self.puzzle)
        self.assertEqual(evidence["mode"], "exact")
        self.assertEqual(evidence["exact"]["assumption"]["state"], "mine")
        self.assertTrue(evidence["exact"]["feasible_without_assumption"])
        self.assertTrue(evidence["exact"]["infeasible_with_assumption"])
        ids = [item["id"] for item in evidence["constraints"]]
        self.assertIn("line:0", ids)
        self.assertIn("line:1", ids)
        self.assertTrue(verify_with_puzzle(evidence, self.puzzle)["ok"])

    def test_selection_by_index_action_and_batch(self) -> None:
        self.assertEqual(len(select_steps(self.trajectory, batch_id="batch-0001")), 2)
        self.assertEqual(select_steps(self.trajectory, index=2)[0]["action_id"], "act-0002")
        with self.assertRaises(EvidenceLookupError):
            select_steps(self.trajectory, action_id="act-9999")
        with self.assertRaises(EvidenceLookupError):
            select_steps(self.trajectory, index=1, action_id="act-0002")

    def test_tampered_evidence_is_rejected(self) -> None:
        evidence = evidence_for_step(self.trajectory["steps"][0], self.puzzle)
        evidence["constraints"][0]["absolute"] = 1
        result = verify_with_puzzle(evidence, self.puzzle)
        self.assertFalse(result["ok"])
        self.assertTrue(any("absolute" in error for error in result["errors"]))

    def test_legacy_step_without_frame_readings_cannot_be_fabricated(self) -> None:
        step = {
            "index": 7,
            "observation_before": {"open_clues": {}, "clue_counts": {}, "confirmed_mines": []},
            "action": {"kind": "reveal", "tile_id": "c"},
        }
        with self.assertRaises(EvidenceError):
            evidence_for_step(step, self.puzzle)

    def test_write_evidence_round_trips(self) -> None:
        evidence = evidence_for_step(self.trajectory["steps"][1], self.puzzle)
        with tempfile.TemporaryDirectory() as directory:
            path = write_evidence(evidence, directory)
            self.assertEqual(path.name, "evidence_act-0002.json")
            stored = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertTrue(verify_with_puzzle(stored, self.puzzle)["ok"])


class SessionPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        observation = {
            "open_clues": {},
            "clue_counts": {"line:1": 0},
            "confirmed_mines": [],
        }
        self.session = {
            "version": 2,
            "calibration": {
                "client_size": [240, 120],
                "scale": 2.0,
                "offset": [10.0, 5.0],
                "method": "test",
            },
            "events": [
                {
                    "type": "plan",
                    "sequence": 1,
                    "snapshot_id": "snap-0001",
                    "action_id": "act-0002",
                    "action": {"kind": "reveal", "tile_id": "b"},
                    "observation": observation,
                    "batch": {
                        "batch_id": "batch-0001",
                        "proof_id": "snap-0001",
                        "size": 2,
                        "action_ids": ["act-0001", "act-0002"],
                        "actions": [
                            {
                                "action_id": "act-0001",
                                "action": {"kind": "reveal", "tile_id": "c"},
                            },
                            {
                                "action_id": "act-0002",
                                "action": {"kind": "reveal", "tile_id": "b"},
                            },
                        ],
                    },
                }
            ],
        }

    def test_plan_actions_are_selectable_before_execution(self) -> None:
        entries = select_plan_actions(self.session, batch_id="batch-0001")
        self.assertEqual([item["action_id"] for item in entries], ["act-0001", "act-0002"])
        evidence = evidence_for_plan(
            entries[0],
            self.puzzle,
            calibration=calibration_for(self.puzzle, self.session["calibration"]),
        )
        self.assertEqual(evidence["source"], "session")
        self.assertEqual(evidence["disposition"], "planned")
        self.assertEqual(evidence["action_id"], "act-0001")
        self.assertEqual(evidence["mode"], "propagation")
        self.assertTrue(verify_with_puzzle(evidence, self.puzzle)["ok"])
        with self.assertRaises(EvidenceLookupError):
            select_plan_actions(self.session, action_id="act-9999")


if __name__ == "__main__":
    unittest.main()
