"""阶段 7：界面数据视图的回归测试（不依赖 Qt）。"""

from __future__ import annotations

import json
import unittest

from ..pos_det import ClueLine, ColorGroup, Puzzle, Tile
from ..solver.evidence import build_evidence, constraint_catalog, verify_evidence
from ..solver.model import Action, ActionKind, Observation
from ..solver.offline import topology_from_puzzle
from .model import (
    SCENE_WIDTH,
    BoardLayout,
    HistoryModel,
    board_caption,
    clue_labels,
    counts_view,
    duplicate_actions,
    evidence_view,
    executed_entries,
    highlight_for_action,
    highlight_from_evidence,
    live_step_view,
    subset_highlight,
    tile_views,
    total_row,
)


def _tile(tile_id: str, left: float, edges: tuple[str, ...] = ()) -> Tile:
    return Tile(
        id=tile_id,
        pos=(left, 0.0),
        local_polygon=((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)),
        board_polygon=(
            (left, 0.0),
            (left + 10.0, 0.0),
            (left + 10.0, 10.0),
            (left, 10.0),
        ),
        edges=edges,
    )


def _puzzle() -> Puzzle:
    tiles = (
        _tile("0", 0.0, ("1",)),
        _tile("1", 10.0, ("0", "2")),
        _tile("2", 20.0, ("1",)),
    )
    line = ClueLine(
        ids=("0", "1", "2"),
        text_location=(-8.0, 14.0),
        text_rotation=0.0,
        text_size_factor=1.0,
        bent=False,
        covered_ids=("0", "1", "2"),
    )
    return Puzzle(
        id="XTEST",
        title="测试关卡",
        tiles=tiles,
        color_groups=(),
        clue_lines=(line,),
    )


def _color_puzzle() -> Puzzle:
    base = _puzzle()
    group = ColorGroup(
        ids=("0", "1"),
        color="-16776961",
        is_dark=True,
        covered_ids=("0", "1"),
    )
    return Puzzle(
        id=base.id,
        title=base.title,
        tiles=base.tiles,
        color_groups=(group,),
        clue_lines=(),
    )


def _trajectory() -> dict:
    return {
        "version": 3,
        "puzzle": {"path": "unused.puz", "id": "XTEST"},
        "calibration": {"client_size": [1024, 768], "scale": 1.0, "offset": [0.0, 0.0]},
        "steps": [
            {
                "index": 1,
                "action_id": "act-0001",
                "batch_id": "batch-0001",
                "proof_id": "snap-0001",
                "disposition": "confirmed",
                "observation_before": {
                    "open_clues": {},
                    "clue_counts": {"line:0": 0, "total": 0},
                    "confirmed_mines": [],
                },
                "action": {"kind": "reveal", "tile_id": "1"},
                "observation_after": {
                    "open_clues": {"1": None},
                    "clue_counts": {"line:0": 0, "total": 0},
                    "confirmed_mines": [],
                },
            },
            {
                "index": 2,
                "action_id": "act-0002",
                "batch_id": "batch-0001",
                "proof_id": "snap-0001",
                "disposition": "confirmed",
                "observation_before": {
                    "open_clues": {"1": None},
                    "clue_counts": {"line:0": 0, "total": 0},
                    "confirmed_mines": [],
                },
                "hud_counts": {"total": 0, "line:0": 0},
                "action": {"kind": "flag", "tile_id": "2"},
            },
        ],
        "batches": [
            {
                "batch_id": "batch-0001",
                "proof_id": "snap-0001",
                "size": 2,
                "actions": [{"action_id": "act-0001"}, {"action_id": "act-0002"}],
            }
        ],
    }


class LayoutTests(unittest.TestCase):
    def test_polygons_fit_inside_scene_box_and_keep_order(self) -> None:
        puzzle = _puzzle()
        layout = BoardLayout.from_puzzle(puzzle, width=200.0, height=100.0, margin=10.0)

        for points in layout.polygons.values():
            for x, y in points:
                self.assertGreaterEqual(x, 9.0)
                self.assertLessEqual(x, 191.0)
                self.assertGreaterEqual(y, 9.0)
                self.assertLessEqual(y, 91.0)
        self.assertLess(layout.centers["0"][0], layout.centers["1"][0])
        self.assertLess(layout.centers["1"][0], layout.centers["2"][0])


class TileViewTests(unittest.TestCase):
    def test_states_follow_confirmed_observation(self) -> None:
        puzzle = _puzzle()
        observation = Observation({"1": None}, {}, frozenset({"2"}))

        views = tile_views(puzzle, observation)

        self.assertEqual(views["0"].state, "unknown")
        self.assertEqual(views["1"].state, "blank")
        self.assertEqual(views["1"].label, "?")
        self.assertEqual(tile_views(puzzle, Observation({"1": 0}))["1"].label, "0")
        self.assertEqual(views["2"].state, "flagged")
        self.assertEqual(views["2"].label, "旗")

    def test_number_tiles_show_values(self) -> None:
        views = tile_views(_puzzle(), Observation({"0": 1}, {}, frozenset()))
        self.assertEqual(views["0"].state, "opened")
        self.assertEqual(views["0"].label, "1")


class CountTests(unittest.TestCase):
    def test_absolute_remaining_and_missing_hud_are_separate(self) -> None:
        topology = topology_from_puzzle(_puzzle())
        observation = Observation({}, {"total": 3, "line:0": 1}, frozenset({"1"}))

        rows = counts_view(topology, observation)
        total = total_row(rows)

        assert total is not None
        self.assertEqual(total.absolute, 3)
        self.assertEqual(total.flags, 1)
        self.assertEqual(total.remaining, 2)
        self.assertFalse(total.hud_saved)
        self.assertIsNone(total.hud)
        self.assertIn("无原始读数", total.hud_text)

    def test_hud_reading_is_kept_verbatim(self) -> None:
        topology = topology_from_puzzle(_puzzle())
        observation = Observation({}, {"total": 3}, frozenset({"1"}))

        total = total_row(counts_view(topology, observation, hud={"total": 2}))

        assert total is not None
        self.assertTrue(total.hud_saved)
        self.assertEqual(total.hud, 2)
        self.assertEqual(total.hud_text, "2")
        self.assertEqual(total.absolute, 3)


class EvidenceHudTests(unittest.TestCase):
    def test_clue_visible_is_none_without_hud_reading(self) -> None:
        topology = topology_from_puzzle(_puzzle())
        observation = Observation({}, {"line:0": 1, "total": 2}, frozenset({"2"}))

        by_id = {record.id: record for record in constraint_catalog(topology, observation)}

        self.assertIsNone(by_id["line:0"].visible)
        self.assertIsNone(by_id["total"].visible)
        self.assertEqual(by_id["line:0"].absolute, 1)

    def test_hud_reading_round_trips_and_tamper_is_rejected(self) -> None:
        topology = topology_from_puzzle(_puzzle())
        observation = Observation({}, {"line:0": 1, "total": 2}, frozenset({"2"}))
        action = Action(ActionKind.REVEAL, "0")

        evidence = build_evidence(topology, observation, action, hud={"total": 2, "line:0": 1})
        self.assertEqual(evidence["observation"]["hud_counts"]["total"], 2)
        self.assertTrue(verify_evidence(evidence, topology)["ok"])

        evidence["observation"]["hud_counts"]["line:0"] = 0
        result = verify_evidence(evidence, topology)
        self.assertFalse(result["ok"])
        self.assertTrue(any("visible" in error for error in result["errors"]))


class HighlightTests(unittest.TestCase):
    def _evidence(self) -> dict:
        topology = topology_from_puzzle(_puzzle())
        observation = Observation({}, {"line:0": 0}, frozenset())
        return build_evidence(topology, observation, Action(ActionKind.REVEAL, "0"))

    def test_propagation_highlight_marks_inference_and_target(self) -> None:
        evidence = self._evidence()
        highlight = highlight_from_evidence(evidence)

        self.assertEqual(highlight.target, "0")
        self.assertIn("0", highlight.inference)
        self.assertIn("line:0", highlight.clue_keys)

    def test_subset_highlight_isolates_selected_constraint(self) -> None:
        highlight = highlight_from_evidence(self._evidence())

        subset = subset_highlight(highlight, constraint_ids=("line:0",), tile_ids=())

        self.assertEqual(subset.target, "0")
        self.assertEqual(subset.clue_keys, ("line:0",))

    def test_evidence_view_lists_chain_and_verification(self) -> None:
        evidence = self._evidence()
        evidence["verification"] = {"ok": True, "checks": ["链一致"], "errors": []}

        view = evidence_view(evidence, action_id="act-0001")

        self.assertEqual(view.mode_label, "基础传播")
        self.assertIn("传播推导链", [section.title for section in view.sections])
        self.assertIn("独立复证", [section.title for section in view.sections])
        self.assertIn("链一致", view.sections[-1].rows[0].detail)


class ColorCountTests(unittest.TestCase):
    """颜色组计数：标签位置、折算口径与高亮都要走同一条链路。"""

    def test_color_label_uses_top_right_margin(self) -> None:
        puzzle = _color_puzzle()
        layout = BoardLayout.from_puzzle(puzzle)
        labels = clue_labels(puzzle, layout)

        self.assertIn("color:0", labels)
        label = labels["color:0"]
        self.assertEqual(label.kind, "color")
        self.assertEqual(label.covered, ("0", "1"))
        self.assertGreater(label.point[0], SCENE_WIDTH - 46)
        self.assertEqual(labels["total"].point[0], label.point[0])
        self.assertLess(labels["total"].point[1], label.point[1])

    def test_single_step_keeps_all_round_targets_when_selecting_evidence(self) -> None:
        highlight = highlight_for_action(
            Action(ActionKind.REVEAL, "0"),
            candidates=[{"kind": "reveal", "tile_id": "0"}, {"kind": "flag", "tile_id": "1"}],
        )
        selected = subset_highlight(highlight, tile_ids=["0"])
        self.assertEqual(dict(selected.round_targets), {"0": "safe", "1": "mine"})

    def test_color_count_is_remaining_after_flags(self) -> None:
        topology = topology_from_puzzle(_color_puzzle())
        observation = Observation({}, {"color:0": 1, "total": 2}, frozenset({"1"}))

        rows = counts_view(topology, observation)
        color = next(row for row in rows if row.key == "color:0")

        self.assertEqual(color.absolute, 1)
        self.assertEqual(color.flags, 1)
        self.assertEqual(color.remaining, 0)

    def test_missing_colour_reading_keeps_row_with_reason(self) -> None:
        topology = topology_from_puzzle(_color_puzzle())
        observation = Observation({}, {"total": 2}, frozenset())

        rows = counts_view(
            topology,
            observation,
            hud={"total": 2},
            notes={"color:0": "右侧没有找到颜色为 #EA33EA 的计数行"},
        )
        color = next(row for row in rows if row.key == "color:0")

        self.assertIsNone(color.absolute)
        self.assertEqual(color.hud_text, "—（无原始读数）")
        self.assertIn("#EA33EA", color.note)
        total = total_row(rows)
        self.assertEqual((total.absolute, total.hud_text), (2, "2"))

    def test_raw_and_absolute_readings_are_shown_separately(self) -> None:
        topology = topology_from_puzzle(_color_puzzle())
        observation = Observation({}, {"color:0": 3, "total": 4}, frozenset({"1"}))

        rows = counts_view(topology, observation, hud={"color:0": 2, "total": 3})
        color = next(row for row in rows if row.key == "color:0")

        self.assertEqual(color.hud, 2)
        self.assertEqual(color.absolute, 3)
        self.assertEqual(color.remaining, 2)

    def test_color_clue_is_highlighted_with_evidence(self) -> None:
        puzzle = _color_puzzle()
        topology = topology_from_puzzle(puzzle)
        observation = Observation({}, {"color:0": 0}, frozenset())

        evidence = build_evidence(topology, observation, Action(ActionKind.REVEAL, "0"))
        highlight = highlight_from_evidence(evidence)
        subset = subset_highlight(highlight, constraint_ids=("color:0",))

        self.assertIn("color:0", highlight.clue_keys)
        self.assertEqual(subset.clue_keys, ("color:0",))
        self.assertEqual(subset.target, "0")


class HistoryTests(unittest.TestCase):
    def test_batches_and_phases(self) -> None:
        model = HistoryModel(_trajectory(), _puzzle())

        self.assertEqual([batch.batch_id for batch in model.batches], ["batch-0001"])
        self.assertEqual(model.batches[0].action_ids, ("act-0001", "act-0002"))

        before = model.view("act-0001")
        after = model.view("act-0001", phase="after")

        self.assertEqual(before.tiles["1"].state, "unknown")
        self.assertEqual(before.highlight.target, "1")
        self.assertEqual(after.tiles["1"].state, "blank")
        self.assertIsNone(after.highlight.target)

    def test_missing_hud_readings_stay_empty(self) -> None:
        model = HistoryModel(_trajectory(), _puzzle())

        self.assertIsNone(model.hud_readings(model.step("act-0001")))
        total = total_row(model.view("act-0001").counts)
        assert total is not None
        self.assertFalse(total.hud_saved)

        self.assertEqual(model.hud_readings(model.step("act-0002"))["total"], 0)
        total = total_row(model.view("act-0002").counts)
        assert total is not None
        self.assertTrue(total.hud_saved)
        self.assertEqual(total.hud, 0)

    def test_evidence_for_saved_step_verifies(self) -> None:
        model = HistoryModel(_trajectory(), _puzzle())

        evidence = model.evidence("act-0001")

        self.assertEqual(evidence["mode"], "propagation")
        self.assertTrue(verify_evidence(evidence, model.topology)["ok"])

    def test_json_round_trip_of_trajectory_view(self) -> None:
        data = json.loads(json.dumps(_trajectory(), ensure_ascii=False))
        model = HistoryModel(data, _puzzle())
        self.assertEqual(model.step("act-0001")["action"]["tile_id"], "1")


def _phase_trajectory() -> dict:
    """一个批次两个动作：点击前共用证明快照，点击后共用一张批尾整帧。"""
    before = {
        "open_clues": {},
        "clue_counts": {"line:0": 0, "total": 0},
        "confirmed_mines": [],
        "hud_counts": {"total": 2, "line:0": 0},
    }
    after = {
        "open_clues": {"1": None, "2": None},
        "clue_counts": {"line:0": 0, "total": 0},
        "confirmed_mines": [],
        "hud_counts": {"total": 1},
    }
    steps = []
    for index, tile_id in enumerate(("1", "2"), start=1):
        steps.append(
            {
                "index": index,
                "action_id": f"act-000{index}",
                "batch_id": "batch-0001",
                "proof_id": "snap-0001",
                "disposition": "confirmed",
                "action": {"kind": "reveal", "tile_id": tile_id},
                "observation_before": json.loads(json.dumps(before)),
                "observation_after": json.loads(json.dumps(after)),
            }
        )
    return {
        "version": 3,
        "puzzle": {"path": "unused.puz", "id": "XTEST"},
        "calibration": {"client_size": [1024, 768], "scale": 1.0, "offset": [0.0, 0.0]},
        "steps": steps,
        "batches": [
            {
                "batch_id": "batch-0001",
                "proof_id": "snap-0001",
                "size": 2,
                "actions": [{"action_id": "act-0001"}, {"action_id": "act-0002"}],
            }
        ],
    }


class PhaseFrameTests(unittest.TestCase):
    """阶段 8：回放前后各用自己那一帧的观察与 HUD，共用批尾帧要写明。"""

    def test_before_and_after_use_their_own_hud(self) -> None:
        model = HistoryModel(_phase_trajectory(), _puzzle())

        before = model.view("act-0001", phase="before")
        after = model.view("act-0001", phase="after")
        total_before = total_row(before.counts)
        total_after = total_row(after.counts)

        assert total_before is not None and total_after is not None
        self.assertEqual(total_before.hud, 2)
        self.assertEqual(total_after.hud, 1)
        self.assertIn("证明快照", before.frame_note)
        self.assertIn("批尾整帧", after.frame_note)
        self.assertIn("2 个动作", after.frame_note)

    def test_old_step_without_after_frame_does_not_reuse_before_hud(self) -> None:
        model = HistoryModel(_trajectory(), _puzzle())

        after = model.view("act-0002", phase="after")
        total = total_row(after.counts)

        assert total is not None
        self.assertFalse(total.hud_saved)
        self.assertIn("未保存整帧", after.frame_note)
        self.assertIn("没有点击后的 HUD", after.hud_note)
        # 点击前那一帧的读数仍然保留，只是不搬到点击后。
        self.assertEqual(model.hud_readings(model.step("act-0002"), phase="before")["total"], 0)


class LiveHistoryTests(unittest.TestCase):
    """阶段 8：实机已执行动作的前后视图与重复点击核对。"""

    def test_executed_entries_skip_unsent(self) -> None:
        actions = [
            {"action_id": "act-1", "action": {"kind": "reveal", "tile_id": "0"}, "disposition": "confirmed"},
            {"action_id": "act-2", "action": {"kind": "reveal", "tile_id": "1"}, "disposition": "unsent"},
            {"action_id": "act-3", "action": {"kind": "flag", "tile_id": "2"}, "disposition": "sent-unconfirmed"},
        ]

        entries = executed_entries(actions, batch_size=3)

        self.assertEqual([entry["action_id"] for entry in entries], ["act-1", "act-3"])
        self.assertEqual(entries[0]["batch_size"], 3)
        self.assertEqual(entries[1]["disposition"], "sent-unconfirmed")

    def _entry(self) -> dict:
        return {
            "action_id": "act-1",
            "action": {"kind": "reveal", "tile_id": "1"},
            "disposition": "confirmed",
            "batch_id": "batch-0001",
            "batch_size": 2,
            "observation_after": {
                "open_clues": {"1": None},
                "clue_counts": {"line:0": 0, "total": 0},
                "confirmed_mines": [],
                "hud_counts": {"total": 1},
            },
        }

    def test_live_view_uses_phase_specific_observation_and_hud(self) -> None:
        puzzle = _puzzle()
        topology = topology_from_puzzle(puzzle)
        plan_event = {
            "observation": {
                "open_clues": {},
                "clue_counts": {"line:0": 0, "total": 0},
                "confirmed_mines": [],
                "hud_counts": {"total": 2},
            }
        }
        entry = self._entry()

        before = live_step_view(
            puzzle, topology, action_id="act-1", entry=entry, plan_event=plan_event, phase="before"
        )
        after = live_step_view(
            puzzle, topology, action_id="act-1", entry=entry, plan_event=plan_event, phase="after"
        )

        assert before is not None and after is not None
        total_before = total_row(before.counts)
        total_after = total_row(after.counts)
        assert total_before is not None and total_after is not None
        self.assertEqual(total_before.hud, 2)
        self.assertEqual(total_after.hud, 1)
        self.assertEqual(before.tiles["1"].state, "unknown")
        self.assertEqual(after.tiles["1"].state, "blank")
        self.assertIn("批尾整帧", after.frame_note)
        self.assertIn("证明快照", before.frame_note)

    def test_live_view_refuses_after_without_saved_frame(self) -> None:
        puzzle = _puzzle()
        topology = topology_from_puzzle(puzzle)
        entry = self._entry()
        entry.pop("observation_after")

        view = live_step_view(
            puzzle, topology, action_id="act-1", entry=entry, plan_event=None, phase="after"
        )

        self.assertIsNone(view)

    def test_duplicate_actions_ignore_unsent(self) -> None:
        executed = [
            {"action": {"kind": "reveal", "tile_id": "0"}, "disposition": "confirmed"},
            {"action": {"kind": "reveal", "tile_id": "1"}, "disposition": "unsent"},
        ]
        candidates = [
            {"action_id": "a", "action": {"kind": "reveal", "tile_id": "0"}},
            {"action_id": "b", "action": {"kind": "reveal", "tile_id": "1"}},
        ]

        self.assertEqual(duplicate_actions(candidates, executed), ["a"])


class UnflagViewTests(unittest.TestCase):
    """阶段 10：去旗在历史回放与棋盘说明里的显示。"""

    def _trajectory(self) -> dict:
        observation = Observation({"1": 0, "2": 0}, {"total": 0}, frozenset())
        return {
            "version": 2,
            "level_id": "XTEST",
            "calibration": None,
            "steps": [
                {
                    "index": 1,
                    "action_id": "act-0001",
                    "action": {"kind": "unflag", "tile_id": "0"},
                    "observation_before": {
                        "open_clues": {"1": 0, "2": 0},
                        "clue_counts": {"total": 0},
                        "confirmed_mines": [],
                    },
                    "observation_after": {
                        "open_clues": {"1": 0, "2": 0},
                        "clue_counts": {"total": 0},
                        "confirmed_mines": [],
                    },
                    "state_before": "flagged",
                    "state_after": "unopened",
                    "safety": {"proven_action": {"kind": "reveal", "tile_id": "0"}},
                    "disposition": "sent",
                }
            ],
        }

    def test_history_shows_flag_before_and_clears_after(self) -> None:
        model = HistoryModel(self._trajectory(), _puzzle())
        before = model.view("act-0001", phase="before")
        self.assertEqual(before.tiles["0"].state, "flagged")
        self.assertIn("取消错误旗", before.highlight.action_label)
        self.assertEqual(before.highlight.target, "0")
        after = model.view("act-0001", phase="after")
        self.assertNotEqual(after.tiles["0"].state, "flagged")

    def test_caption_uses_unflag_label(self) -> None:
        caption = board_caption("act-0001", "unflag", "0", phase="before")
        self.assertIn("取消错误旗", caption)

    def test_live_step_view_shows_flag_before(self) -> None:
        puzzle = _puzzle()
        entry = self._trajectory()["steps"][0]
        view = live_step_view(
            puzzle,
            topology_from_puzzle(puzzle),
            action_id="act-0001",
            entry=entry,
            plan_event=None,
            phase="before",
        )
        self.assertIsNotNone(view)
        self.assertEqual(view.tiles["0"].state, "flagged")
        self.assertIn("取消错误旗", view.highlight.action_label)


if __name__ == "__main__":
    unittest.main()
