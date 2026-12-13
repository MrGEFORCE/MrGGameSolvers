"""阶段 2C：单步依据侧栏的离屏渲染、选中高亮与截图。"""

from __future__ import annotations

import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ..live.explain import recorded_view
from ..live.test_run import _puzzle
from ..solver import Action, ActionKind, BoardTopology, Observation, solve_round
from ..solver.offline import topology_from_puzzle
from .app import MainWindow
from .model import (
    BoardLayout,
    clue_labels,
    evidence_view,
    highlight_for_action,
    subset_highlight,
    tile_views,
)

OUT = (
    __import__("pathlib").Path(__file__).resolve().parents[1]
    / "live"
    / ".local-data"
    / "2c_explain"
)


def _evidence() -> dict:
    puzzle = _puzzle()
    topology = topology_from_puzzle(puzzle)
    observation = Observation({}, {"line:0": 2})
    result = solve_round(topology, observation, explain=True)
    action = next(item for item in result.actions if item.kind is ActionKind.FLAG)
    return recorded_view(puzzle, observation, action, result.explain or {})


def _long_evidence() -> dict:
    # 真实的 30 轮传播。首格为雷，相邻两格恰有一雷。
    ids = tuple(f"t{i}" for i in range(30))
    scopes = {f"line:{i}": ids[max(i - 1, 0):i + 1] for i in range(30)}
    topology = BoardTopology(ids, {tile: () for tile in ids}, scopes)
    observation = Observation({}, {key: 1 for key in scopes})
    result = solve_round(topology, observation, explain=True)
    return recorded_view(None, observation, Action(ActionKind.REVEAL, "t29"), result.explain)


class RecordedEvidenceViewTests(unittest.TestCase):
    def test_recorded_sections_are_rendered_without_verification(self) -> None:
        view = evidence_view(_evidence())
        self.assertEqual(view.mode_label, "求解记录")
        self.assertIsNone(view.verification)
        titles = [section.title for section in view.sections]
        self.assertIn("本轮动作", titles)
        self.assertIn("传播推导（本轮实际触发）", titles)
        self.assertIn("约束明细（原始值与折算）", titles)
        self.assertIn("直接使用求解记录", view.summary)
        self.assertEqual(view.highlight.target, "a")

    def test_selection_highlight_is_a_subset_and_clear_restores(self) -> None:
        evidence = _evidence()
        view = evidence_view(evidence)
        row = next(
            row
            for section in view.sections
            if section.title == "约束明细（原始值与折算）"
            for row in section.rows
        )
        narrowed = subset_highlight(
            view.highlight,
            constraint_ids=set(row.constraint_ids),
            tile_ids=set(row.tile_ids),
        )
        self.assertLessEqual(
            set(narrowed.inference)
            | set(narrowed.premises)
            | ({narrowed.target} if narrowed.target else set()),
            set(view.highlight.inference)
            | set(view.highlight.premises)
            | ({view.highlight.target} if view.highlight.target else set()),
        )
        restored = subset_highlight(view.highlight, constraint_ids=set(), tile_ids=set())
        self.assertEqual(restored, view.highlight)


class StaleEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = w = MainWindow()
        self.addCleanup(w.deleteLater)
        w.live = None
        puzzle = _puzzle()
        layout = BoardLayout.from_puzzle(puzzle)
        w._install_board(layout, clue_labels(puzzle, layout))
        w.current_action = "act-1"
        w._render_evidence(_evidence())
        self.first = w.current_evidence

    def test_old_generation_and_other_action_results_are_dropped(self) -> None:
        w = self.window
        w.generation = 5
        w._on_job_done(("evidence", 4, "act-0"), _long_evidence())
        self.assertIs(w.current_evidence, self.first)
        w._on_job_done(("evidence", 5, "act-0"), _long_evidence())
        self.assertIs(w.current_evidence, self.first)
        title = w.evidence_title.text()
        w._on_job_failed(("evidence", 4, "act-1"), "过期")
        self.assertEqual(w.evidence_title.text(), title)

    def test_selecting_constraint_row_does_not_change_pending_action(self) -> None:
        w = self.window
        w._render_evidence(_evidence())
        index = next(
            position
            for position in range(w.evidence_tree.topLevelItemCount())
            if w.evidence_tree.topLevelItem(position).text(0) == "约束明细（原始值与折算）"
        )
        row = w.evidence_tree.topLevelItem(index).child(0)
        row.setSelected(True)
        w._on_evidence_selected()
        self.assertEqual(w.current_action, "act-1")

    def test_auto_running_does_not_request_explanation(self) -> None:
        w = self.window
        w.auto_running = True
        w.runner = Mock()
        w._request_live_evidence("act-1")
        w.runner.submit.assert_not_called()


class OffscreenEvidenceScreenshots(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 离屏平台默认字体不含中文，截图会显示成方框；显式加载系统 CJK 字体。
        from PySide6.QtGui import QFont, QFontDatabase

        families: list[str] = []
        for path in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
            identifier = QFontDatabase.addApplicationFont(path)
            if identifier >= 0:
                families = QFontDatabase.applicationFontFamilies(identifier)
                if families:
                    break
        font = QFont(families[0] if families else "Microsoft YaHei")
        font.setPointSize(9)
        cls.app.setFont(font)
        OUT.mkdir(parents=True, exist_ok=True)

    def setUp(self):
        self.window = w = MainWindow()
        self.addCleanup(w.deleteLater)
        w.live = None
        puzzle = _puzzle()
        layout = BoardLayout.from_puzzle(puzzle)
        w._install_board(layout, clue_labels(puzzle, layout))
        self.puzzle = puzzle

    def _paint_default(self) -> None:
        observation = Observation({"a": 0}, {"line:0": 1})
        self.window._paint(
            tile_views(self.puzzle, observation),
            highlight_for_action(Action(ActionKind.REVEAL, "b")),
            observation.clue_counts,
            "测试棋盘 · 本轮仅显示绿/红动作",
            {},
        )

    def test_default_board_selected_constraint_and_long_list(self) -> None:
        w = self.window
        w.resize(1280, 820)
        self._paint_default()
        w.show()
        w.grab().save(str(OUT / "01_board_default.png"))

        captured: list = []
        with patch.object(w, "_repaint", wraps=w._repaint) as repaint:
            w._render_evidence(_evidence())
            w.resize(1280, 900)
            w.repaint()
            index = next(
                position
                for position in range(w.evidence_tree.topLevelItemCount())
                if w.evidence_tree.topLevelItem(position).text(0) == "约束明细（原始值与折算）"
            )
            top = w.evidence_tree.topLevelItem(index)
            child = top.child(0)
            w.evidence_tree.clearSelection()
            child.setSelected(True)
            w._on_evidence_selected()
            w.repaint()
            w.grab().save(str(OUT / "02_constraint_selected.png"))
            captured = repaint.call_args_list
        self.assertTrue(captured)
        self.assertTrue(w.verify_label.text().startswith("求解记录"))

        w._render_evidence(_long_evidence())
        w.resize(1100, 620)
        w.show()
        w.repaint()
        index = next(
            position
            for position in range(w.evidence_tree.topLevelItemCount())
            if w.evidence_tree.topLevelItem(position).text(0) == "约束明细（原始值与折算）"
        )
        section = w.evidence_tree.topLevelItem(index)
        section.setExpanded(True)
        w.evidence_tree.scrollToItem(section.child(6))
        w.repaint()
        w.grab().save(str(OUT / "03_long_list.png"))
        self.assertGreater(w.evidence_tree.verticalScrollBar().maximum(), 0)

    def test_stale_render_replaces_previous_rows(self) -> None:
        w = self.window
        w._render_evidence(_evidence())
        w._render_evidence(_long_evidence())
        titles = [
            w.evidence_tree.topLevelItem(index).text(0)
            for index in range(w.evidence_tree.topLevelItemCount())
        ]
        self.assertIn("约束明细（原始值与折算）", titles)
        section = w.evidence_tree.topLevelItem(titles.index("约束明细（原始值与折算）"))
        self.assertEqual(section.childCount(), 30)
        # 切换目标后旧截图/回调不会把旧内容写回来：按 action_id 判断的更新已由
        # `_on_job_done` 的 current_action 检查保证，这里确认状态以最后一次为准。
        self.assertEqual(w.current_evidence.get("mode"), "recorded")


if __name__ == "__main__":
    unittest.main()
