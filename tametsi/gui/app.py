"""主窗口：历史回放、实机单步与自动模式共用一块棋盘场景和侧栏。

界面线程只做绘制与交互；截图、识别、求解、取证全部经 :mod:`tametsi.gui.worker`
放到后台，返回时按 generation 与动作 ID 丢弃过期结果。计划与确认事件来自
``StepController``，暂停/停止直接送到批次派发边界，未发出的点击不会补发。
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import replace
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..live.binding import make_title_probe
from ..live.catalog import LayoutCatalog, LayoutEntry, LayoutLookupError
from ..live.evidence import observation_from_json, verify_with_puzzle
from ..live.explain import recorded_view
from ..solver import Action, ActionKind
from ..live.install import game_font
from ..live.identity import IDENTITY_CODES
from ..live.presets import ensure_presets
from ..live.titlematch import scan_title
from ..live.window import capture_client, close_region_grabber
from ..solver.offline import topology_from_puzzle
from . import APP_NAME
from .advance import (
    COLS,
    Advance,
    AdvanceState,
    ExtraAdvance,
    extra_cell,
    level_kind,
)
from .board import BoardScene, BoardView
from .live import LiveError, LiveOptions, LiveSession
from .model import (
    HistoryModel,
    Highlight,
    action_label,
    board_caption,
    counts_view,
    duplicate_actions,
    evidence_view,
    executed_entries,
    highlight_for_action,
    live_step_view,
    total_row,
    subset_highlight,
    tile_views,
)
from .worker import JobRunner

STYLE = """
QMainWindow, QWidget { background: #11151d; color: #dbe3ef; }
QGroupBox { border: 1px solid #2a3242; border-radius: 6px; margin-top: 14px; padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #9fb0ca; }
QTreeWidget, QPlainTextEdit { background: #161b25; border: 1px solid #2a3242; }
QTreeWidget::item:selected { background: #2b3a52; }
QToolBar { background: #1a2030; border-bottom: 1px solid #2a3242; spacing: 4px; }
QToolButton { padding: 5px 9px; border-radius: 4px; }
QToolButton:hover { background: #2b3a52; }
QToolButton:disabled { color: #5c6880; }
QLabel#value { color: #ffd480; font-weight: bold; }
QLabel#hint { color: #8695ad; }
QLabel#caption { background: #1a2030; color: #ffd480; font-weight: bold; }
"""


class _EventBridge(QObject):
    """把 ``StepController`` 在后台线程发的事件搬到界面线程。"""

    event = Signal(object)
    progress = Signal(str)


class MainWindow(QMainWindow):
    def __init__(self, *, puzzle_path: str | None = None, live_layout: str | None = None) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1500, 940)
        self.setStyleSheet(STYLE)

        self.runner = JobRunner(self, max_threads=2)
        self.runner.finished.connect(self._on_job_done)
        self.runner.failed.connect(self._on_job_failed)

        self.generation = 0
        self.history: HistoryModel | None = None
        self.live: LiveSession | None = None
        self.topology = None
        self.current_action: str | None = None
        self.current_evidence: dict | None = None
        self.evidence_cache: dict = {}
        self._evidence_keys: dict = {}
        self.phase = "before"
        self.show_reference = False
        self.live_plan: dict | None = None
        self.live_puzzle_path = live_layout
        self.history_puzzle_path = puzzle_path
        self.live_options: LiveOptions | None = None
        self.live_history: list[dict] = []
        self.live_by_action: dict[str, dict] = {}
        self._live_busy = False
        self._live_kind: str | None = None
        self.auto_running = False
        self.victory_confirmed = False
        self._resume_check = False
        self._bridge = _EventBridge(self)
        self._bridge.event.connect(self._on_controller_event)
        self._bridge.progress.connect(self._on_advance_progress)
        self._board_state = None
        self._continuous = False
        self._advance: Advance | ExtraAdvance | None = None
        self._advance_state = AdvanceState()
        self._hotkey_hwnd = None
        self._full_highlight = Highlight()
        self.raise_errors = False
        self.catalog: LayoutCatalog | None = None
        self.title_probe_fn = None
        self.game_dir: str | None = None
        self.title_scan: dict | None = None
        self.binding_report: dict | None = None
        self._frame_page: QWidget | None = None
        self._frame_label: QLabel | None = None
        self._frame_caption: QLabel | None = None
        self.last_error: str | None = None

        self._build_ui()
        self._update_actions()

    # -- 界面构建 -----------------------------------------------------

    def _build_ui(self) -> None:
        self._build_toolbar()
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.stack = QStackedWidget()
        placeholder = QLabel(
            "点「连接窗口」即可看到当前 Tametsi 画面，再按名称或编号选择关卡。\n"
            "历史轨迹用「打开轨迹」单独打开。"
        )
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(placeholder)
        self.stack.setCurrentIndex(0)
        splitter.addWidget(self.stack)
        splitter.addWidget(self._build_sidebar())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([980, 500])
        self.setCentralWidget(splitter)
        self.statusBar().showMessage("就绪")
        self._screen_tab: QLabel | None = None
        self._tabs: QTabWidget | None = None

    def _build_toolbar(self) -> None:
        bar = QToolBar("主工具栏", self)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        bar.setMovable(False)
        self.addToolBar(bar)

        self.act_open = QAction("打开轨迹…", self)
        self.act_open.setShortcut("Ctrl+O")
        self.act_open.triggered.connect(self.open_trajectory_dialog)
        self.act_puzzle = QAction("高级：指定 .puz…", self)
        self.act_puzzle.triggered.connect(self.open_puzzle_dialog)
        self.act_connect = QAction("连接窗口", self)
        self.act_connect.triggered.connect(self.connect_live)
        self.act_choose = QAction("选择窗口…", self)
        self.act_choose.triggered.connect(lambda: self.connect_live(choose=True))
        self.act_prepare = QAction("预览计划", self)
        self.act_prepare.triggered.connect(self.prepare_live)
        self.act_step = QAction("执行一步", self)
        self.act_step.triggered.connect(self.execute_live)
        self.act_step.setToolTip("仅执行预览中选定的第一个动作，其他红绿标记为同轮候选。")
        self.act_continuous = QAction("自动 F9", self)
        self.act_continuous.triggered.connect(self.toggle_continuous)
        self.act_continuous.setToolTip(
            "F9 启停。主线 1–99 胜利后进入下一关；主线 100 胜利后返回选关并进入 Extra 首格；"
            "Extra 按 10 行 × 6 列连续推进，最后一格胜利后停止。"
        )
        self.act_prev = QAction("上一动作", self)
        self.act_prev.triggered.connect(lambda: self.step_action(-1))
        self.act_next = QAction("下一动作", self)
        self.act_next.triggered.connect(lambda: self.step_action(1))
        self.act_shot = QAction("保存截图…", self)
        self.act_shot.triggered.connect(self.save_screenshot_dialog)

        for action in (
            self.act_connect,
            self.act_choose,
            self.act_open,
            self.act_puzzle,
            self.act_prepare,
            self.act_step,
            self.act_continuous,
            self.act_prev,
            self.act_next,
            self.act_shot,
        ):
            bar.addAction(action)

        self.act_reference = QCheckBox("显示仅供浏览的邻域")
        self.act_reference.toggled.connect(self._toggle_reference)
        bar.addWidget(self.act_reference)
        self.act_ids = QCheckBox("显示格子 ID")
        self.act_ids.toggled.connect(self._toggle_ids)
        bar.addWidget(self.act_ids)
        self.act_after = QCheckBox("查看点击后")
        self.act_after.toggled.connect(self._toggle_phase)
        bar.addWidget(self.act_after)

    def _build_sidebar(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)

        self.level_label = QLabel("未连接")
        self.level_label.setObjectName("hint")
        self.level_label.setWordWrap(True)
        layout.addWidget(self.level_label)

        level_box = QGroupBox("关卡")
        level_layout = QVBoxLayout(level_box)
        self.layout_combo = QComboBox()
        self.layout_combo.setEditable(True)
        self.layout_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.layout_combo.setMinimumContentsLength(22)
        self.layout_combo.lineEdit().setPlaceholderText("输入名称或编号，例如 20: Comb / Girih I")
        self.layout_combo.lineEdit().returnPressed.connect(self.bind_selected_layout)
        level_layout.addWidget(self.layout_combo)
        self.bind_button = QPushButton("绑定关卡")
        self.bind_button.clicked.connect(self.bind_selected_layout)
        level_layout.addWidget(self.bind_button)
        self.title_status = QLabel("输入名称或编号后按回车绑定")
        self.title_status.setObjectName("hint")
        self.title_status.setWordWrap(True)
        level_layout.addWidget(self.title_status)
        self.catalog_status = QLabel("尚未建立关卡目录")
        self.catalog_status.setObjectName("hint")
        self.catalog_status.setWordWrap(True)
        level_layout.addWidget(self.catalog_status)
        self.rebuild_button = QPushButton("从游戏重建主线布局")
        self.rebuild_button.clicked.connect(self.rebuild_mainline)
        level_layout.addWidget(self.rebuild_button)
        layout.addWidget(level_box)

        counts = QGroupBox("雷数口径")
        form = QFormLayout(counts)
        self.absolute_value = QLabel("—")
        self.absolute_value.setObjectName("value")
        self.remaining_value = QLabel("—")
        self.remaining_value.setObjectName("value")
        self.hud_value = QLabel("—")
        self.hud_value.setObjectName("value")
        form.addRow("绝对雷数（求解输入）", self.absolute_value)
        form.addRow("按已证实雷折算的剩余", self.remaining_value)
        form.addRow("截图 HUD 原始读数", self.hud_value)
        self.counts_detail = QLabel("—")
        self.counts_detail.setObjectName("hint")
        self.counts_detail.setWordWrap(True)
        form.addRow(self.counts_detail)
        layout.addWidget(counts)

        evidence_box = QGroupBox("推理依据")
        evidence_layout = QVBoxLayout(evidence_box)
        self.evidence_title = QLabel("尚未生成依据")
        self.evidence_title.setWordWrap(True)
        evidence_layout.addWidget(self.evidence_title)
        self.evidence_tree = QTreeWidget()
        self.evidence_tree.setHeaderLabels(["依据", "说明"])
        self.evidence_tree.setColumnWidth(0, 210)
        self.evidence_tree.setWordWrap(True)
        self.evidence_tree.itemSelectionChanged.connect(self._on_evidence_selected)
        evidence_layout.addWidget(self.evidence_tree, 1)
        self.evidence_detail = QPlainTextEdit()
        self.evidence_detail.setReadOnly(True)
        self.evidence_detail.setFixedHeight(76)
        self.evidence_detail.hide()
        evidence_layout.addWidget(self.evidence_detail)
        self.verify_label = QLabel("—")
        self.verify_label.setObjectName("hint")
        self.verify_label.setWordWrap(True)
        evidence_layout.addWidget(self.verify_label)
        details = QSplitter(Qt.Orientation.Vertical)
        details.setChildrenCollapsible(False)
        details.addWidget(evidence_box)

        self.bottom_tabs = QTabWidget()
        self.history_tree = QTreeWidget()
        self.history_tree.setHeaderLabels(["批次 / 动作", "状态"])
        self.history_tree.setColumnWidth(0, 250)
        self.history_tree.itemSelectionChanged.connect(self._on_history_selected)
        self.bottom_tabs.addTab(self.history_tree, "历史")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(4000)
        self.bottom_tabs.addTab(self.log_view, "日志")
        details.addWidget(self.bottom_tabs)
        details.setSizes([350, 140])
        layout.addWidget(details, 1)
        return panel

    # -- 载入与渲染 ---------------------------------------------------

    def _teardown_live(self, reason: str) -> None:
        """切换轨迹/关卡或重连之前：先停旧会话与待派发输入，再换界面。

        顺序是「停自动模式 → 把停止请求送到批次派发边界 → 等后台任务结束 →
        generation +1 让晚到的结果全部过期」。已经按下的点击不会被撤回，仍会写进
        旧会话的历史；尚未派发的点击在批次边界取消。
        """
        self._cancel_advance()
        self._advance = None
        self._advance_state.reset()
        self.auto_running = False
        self._resume_check = False
        session = self.live
        if session is not None:
            session.request_stop(reason)
            self._log(f"停止旧实机会话（{reason}）：未派发的点击在批次边界取消")
        if self.runner.busy():
            self.statusBar().showMessage("等待后台截图/求解任务结束…")
            QApplication.processEvents()
            self.runner.shutdown(2000)
            if self.runner.busy():
                self._log("后台任务在 2 秒内没有结束；其结果会按 generation 丢弃")
        if session is not None:
            session.close()
        self.live = None
        self.live_plan = None
        self.live_history = []
        self.live_by_action = {}
        self._live_busy = False
        self._live_kind = None
        self.victory_confirmed = False
        self.title_scan = None
        self.binding_report = None
        self.generation += 1
        self.evidence_cache.clear()

    def _teardown_controller(self, reason: str) -> bool:
        """换关或重新绑定：保留窗口连接，取消旧计划与未派发输入。"""
        self._cancel_advance()
        self._advance = None
        self._advance_state.reset()
        self.auto_running = False
        self._resume_check = False
        session = self.live
        if session is None:
            return True
        session.request_stop(reason)
        self._log(f"停止旧布局（{reason}）：未派发的点击在批次边界取消")
        if self.runner.busy():
            self.statusBar().showMessage("等待后台截图/求解任务结束…")
            QApplication.processEvents()
            self.runner.shutdown(2000)
            if self.runner.busy():
                self._log("后台任务仍在运行；本次换关已取消，避免旧点击落到新布局")
                return False
        session.unbind()
        self.topology = None
        self.history = None
        self.live_plan = None
        self.live_history = []
        self.live_by_action = {}
        self.current_action = None
        self.current_evidence = None
        self.binding_report = None
        self.generation += 1
        self.evidence_cache.clear()
        self.history_tree.clear()
        return True

    def _ensure_board(self, history: HistoryModel) -> None:
        self._install_board(history.layout, history.labels)

    def _install_board(self, layout, labels) -> None:
        scene = BoardScene(layout, labels)
        scene.show_tile_ids(self.act_ids.isChecked())
        view = BoardView(scene)
        view.tileClicked.connect(self._on_tile_clicked)
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        self.caption_label = QLabel("")
        self.caption_label.setObjectName("caption")
        self.caption_label.setContentsMargins(10, 6, 10, 4)
        page_layout.addWidget(self.caption_label)
        page_layout.addWidget(view, 1)
        tabs = QTabWidget()
        tabs.addTab(page, "推理棋盘")
        self._screen_tab = QLabel()
        self._screen_tab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tabs.addTab(self._screen_tab, "窗口截图")
        while self.stack.count():
            widget = self.stack.widget(0)
            self.stack.removeWidget(widget)
            widget.deleteLater()
        self.stack.addWidget(tabs)
        self.stack.setCurrentIndex(0)
        self._tabs = tabs
        self.scene = scene
        self.board_view = view
        self._frame_page = None
        self._frame_label = None
        self._frame_caption = None

    def _install_frame_page(self) -> None:
        """只显示窗口截图（尚未绑定布局时）：截图可用，单步/自动保持关闭。"""
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        self._frame_caption = QLabel("已连接窗口 · 尚未绑定关卡")
        self._frame_caption.setObjectName("caption")
        self._frame_caption.setContentsMargins(10, 6, 10, 4)
        page_layout.addWidget(self._frame_caption)
        self._frame_label = QLabel("正在抓取客户区…")
        self._frame_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        page_layout.addWidget(self._frame_label, 1)
        while self.stack.count():
            widget = self.stack.widget(0)
            self.stack.removeWidget(widget)
            widget.deleteLater()
        self.stack.addWidget(page)
        self.stack.setCurrentIndex(0)
        self._tabs = None
        self._frame_page = page
        self.scene = None
        self.board_view = None

    def _show_frame(self, caption: str | None = None) -> None:
        if self._frame_page is None:
            self._install_frame_page()
        if caption and self._frame_caption is not None:
            self._frame_caption.setText(caption)
        self._update_screenshot()

    def _paint(
        self,
        tiles,
        highlight: Highlight,
        clue_counts: dict,
        caption: str,
        hud_counts: dict | None = None,
    ) -> None:
        self._board_state = (tiles, clue_counts, caption)
        self._full_highlight = highlight
        if getattr(self, "caption_label", None) is not None:
            self.caption_label.setText(caption)
        if self.scene is not None:
            self.scene.hud_counts = hud_counts or {}
            if self.live is not None and self.history is None:
                self._update_hud_colors(self.live.hud_layout())
            self.scene.apply(
                tiles,
                highlight=highlight,
                clue_counts=clue_counts,
                show_reference=self.show_reference,
            )

    def _update_hud_colors(self, layout: dict) -> None:
        for row in layout.get("rows", ()):
            key = row.get("key")
            if key in self.scene.labels and row.get("color"):
                self.scene.hud_colors[key] = tuple(row["color"])

    def _repaint(self, highlight: Highlight | None = None) -> None:
        if self.scene is None or self._board_state is None:
            return
        tiles, counts, _caption = self._board_state
        self.scene.apply(
            tiles,
            highlight=highlight if highlight is not None else self._full_highlight,
            clue_counts=counts,
            show_reference=self.show_reference,
        )

    def _fill_counts(self, rows) -> None:
        total = total_row(rows)
        if total is None or total.absolute is None:
            self.absolute_value.setText("—")
            self.remaining_value.setText("—")
            self.hud_value.setText("—" if total is None else total.hud_text)
            reason = "" if total is None else (total.note or "这一帧没有读到总数行")
            self.counts_detail.setText(reason or "当前观察没有全局计数")
            if total is None:
                return
        else:
            self.absolute_value.setText(f"{total.absolute}")
            self.remaining_value.setText(f"{total.remaining}（已证实雷 {total.flags}）")
            self.hud_value.setText(total.hud_text)
        parts = []
        for row in rows:
            if row.kind == "total":
                continue
            if row.absolute is None:
                parts.append(f"{row.key} 缺读数：{row.note or '这一帧没有读到该行'}")
            else:
                parts.append(
                    f"{row.key} 原始 {row.hud_text} / 绝对 {row.absolute}"
                    f" / 剩余 {row.remaining}（已证实雷 {row.flags}）"
                )
        self.counts_detail.setText("\n".join(parts) if parts else "无颜色组计数")

    # -- 历史回放 -----------------------------------------------------

    def open_trajectory_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 trajectory.json", "", "JSON (*.json)")
        if path:
            try:
                self.load_trajectory(path)
            except Exception as exc:  # noqa: BLE001 - 直接报告给用户
                QMessageBox.critical(self, "载入轨迹失败", str(exc))

    def load_trajectory(self, path: str | Path, *, puzzle_path: str | None = None) -> None:
        self._teardown_live("open-trajectory")
        history = HistoryModel.load(path, puzzle_path=puzzle_path)
        self.history = history
        self.generation += 1
        self.evidence_cache.clear()
        self.current_action = None
        self.current_evidence = None
        self.victory_confirmed = False
        self.topology = history.topology
        self._ensure_board(history)
        puzzle = history.puzzle
        self.level_label.setText(
            f"轨迹回放：{puzzle.title} [{puzzle.id}] · {len(history.steps)} 个动作 · "
            f"{len(history.batches)} 个批次"
            + ("" if history.calibration is not None else " · 无标定（点位留空）")
        )
        self._fill_history_tree(history)
        first = history.steps[0]["action_id"] if history.steps else None
        if first:
            self.select_action(first)
        self._log(f"载入轨迹 {path}")
        self._update_actions()

    def _fill_history_tree(self, history: HistoryModel) -> None:
        self.history_tree.clear()
        batch_items: dict[str, QTreeWidgetItem] = {}
        for batch in history.batches:
            first = history.step(batch.action_ids[0]) if batch.action_ids else None
            label = f"{batch.batch_id} · {batch.size} 个动作"
            if batch.proof_id:
                label += f" · 证明快照 {batch.proof_id}"
            item = QTreeWidgetItem([label, ""])
            item.setData(0, Qt.ItemDataRole.UserRole, None)
            self.history_tree.addTopLevelItem(item)
            batch_items[batch.batch_id] = item
        for step in history.steps:
            action_id = step.get("action_id")
            if not action_id:
                continue
            action = step.get("action") or {}
            text = (
                f"{action_id} · {'翻开' if action.get('kind') == 'reveal' else '插旗'} "
                f"{action.get('tile_id')}"
            )
            child = QTreeWidgetItem([text, step.get("disposition") or ""])
            child.setData(0, Qt.ItemDataRole.UserRole, action_id)
            batch_id = step.get("batch_id")
            parent = batch_items.get(batch_id)
            if parent is not None:
                parent.addChild(child)
            else:
                self.history_tree.addTopLevelItem(child)
        for item in batch_items.values():
            item.setExpanded(True)
        if self.history_tree.topLevelItemCount():
            self.history_tree.topLevelItem(0).setExpanded(True)

    def _on_history_selected(self) -> None:
        items = self.history_tree.selectedItems()
        if not items:
            return
        data = items[0].data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        text = str(data)
        if text.startswith("live:"):
            self.select_live_action(text.split(":", 1)[1])
        elif text.startswith("batch:"):
            return
        else:
            self.select_action(text)

    def select_live_action(self, action_id: str, *, phase: str | None = None) -> None:
        """查看实机已执行动作的前后状态；依据按保存的冻结观察重算。

        点击前用计划事件冻结的那份观察与 HUD 读数，点击后用批尾（或本动作）整帧的
        观察与 HUD 读数；两者不互相顶替，也不回退到「当前最新一帧」。
        """
        entry = self.live_by_action.get(action_id)
        if entry is None or self.live is None or self.live.puzzle is None:
            return
        if self.topology is None:
            return
        if phase is not None:
            self.phase = phase
        self.current_action = action_id
        plan_event = self.live.plans.get(action_id)
        view = live_step_view(
            self.live.puzzle,
            self.topology,
            action_id=action_id,
            entry=entry,
            plan_event=plan_event,
            phase=self.phase,
        )
        if view is None:
            self.statusBar().showMessage(
                f"动作 {action_id} 没有保存点击后整帧，无法显示点击后状态"
            )
            return
        extra = "；".join(item for item in (f"实机 {view.disposition}", view.frame_note) if item)
        caption = board_caption(
            action_id,
            view.action.kind.value,
            view.action.tile_id,
            phase=self.phase,
            extra=extra,
        )
        self._paint(view.tiles, view.highlight, view.observation.clue_counts, caption, view.hud)
        self._fill_counts(view.counts)
        key = ("live", self.generation, action_id)
        cached = self.evidence_cache.get(key)
        if cached is not None:
            self._render_evidence(cached)
        else:
            self._render_evidence(None)
            self._request_live_evidence(action_id)
        self.statusBar().showMessage(
            f"实机动作 {action_id}（{self.phase}）"
            + (f" · {view.frame_note}" if view.frame_note else "")
        )

    def select_action(self, action_id: str, *, phase: str | None = None) -> None:
        history = self.history
        if history is None:
            return
        if phase is not None:
            self.phase = phase
        self.current_action = action_id
        view = history.view(action_id, phase=self.phase)
        extra = "；".join(item for item in (view.disposition, view.frame_note) if item)
        caption = board_caption(
            action_id,
            view.action.kind.value,
            view.action.tile_id,
            phase=self.phase,
            extra=extra,
        )
        self._paint(view.tiles, view.highlight, view.observation.clue_counts, caption, view.hud)
        self._fill_counts(view.counts)
        key = ("history", id(history), action_id)
        cached = self.evidence_cache.get(key)
        if cached is not None:
            self._render_evidence(cached)
        else:
            self._render_evidence(None)
            self._request_history_evidence(action_id)
        self.statusBar().showMessage(
            f"{action_id} {view.action.kind.value} {view.action.tile_id}（{self.phase}）"
            + (f" · {view.detail}" if view.detail else "")
        )

    def step_action(self, delta: int) -> None:
        history = self.history
        if history is None or not history.steps:
            return
        ids = [step["action_id"] for step in history.steps if step.get("action_id")]
        if self.current_action not in ids:
            self.select_action(ids[0])
            return
        index = ids.index(self.current_action) + delta
        index = max(0, min(len(ids) - 1, index))
        self.select_action(ids[index])

    def _request_history_evidence(self, action_id: str) -> None:
        history = self.history
        if history is None:
            return
        token = ("evidence", self.generation, action_id)

        def job() -> dict:
            data = history.evidence(action_id)
            data["verification"] = verify_with_puzzle(data, history.puzzle)
            return data

        self._evidence_keys[token] = ("history", id(history), action_id)
        self.runner.submit(token, job)

    def wait_evidence(self, action_id: str) -> dict | None:
        """同步生成并渲染依据（``--shot`` 验收用，不进入事件循环）。"""
        history = self.history
        if history is None:
            return None
        data = history.evidence(action_id)
        data["verification"] = verify_with_puzzle(data, history.puzzle)
        self.evidence_cache[("history", id(history), action_id)] = data
        if action_id == self.current_action:
            self._render_evidence(data)
        return data

    def _toggle_reference(self, checked: bool) -> None:
        self.show_reference = checked
        self._repaint()

    def _toggle_ids(self, checked: bool) -> None:
        if self.scene is not None:
            self.scene.show_tile_ids(checked)

    def _toggle_phase(self, checked: bool) -> None:
        self.phase = "after" if checked else "before"
        if self.current_action is None:
            return
        if self.current_action in self.live_by_action:
            self.select_live_action(self.current_action)
        elif self.history is not None:
            self.select_action(self.current_action)

    def _on_tile_clicked(self, tile_id: str) -> None:
        plan = self.live_plan
        if (not self.auto_running and self.live is not None and plan
                and plan.get("recorded") and self.current_action == plan.get("action_id")):
            for candidate in plan.get("candidates") or ():
                if candidate.get("tile_id") == tile_id:
                    self._show_plan_evidence(plan, candidate)
                    return
        self.statusBar().showMessage(f"格子 {tile_id}", 4000)

    def _show_plan_evidence(self, plan: dict, candidate: dict) -> None:
        """只切换浏览目标。执行始终使用原计划的 action_id。"""
        summary = plan["observation"]
        pending = plan["action"]
        original = candidate == pending
        self._render_evidence(recorded_view(
            self.live.puzzle, observation_from_json(summary),
            Action(ActionKind(candidate["kind"]), candidate["tile_id"]),
            plan["recorded"], action_id=plan["action_id"] if original else None,
            proof_id=plan.get("snapshot_id"), hud=summary.get("hud_counts"),
        ))
        target = f"{action_label(pending['kind'])} {pending['tile_id']}"
        if not original:
            self.evidence_title.setText(f"{self.evidence_title.text()} · 待执行 {target}")
        self.statusBar().showMessage(f"点击红绿格可查看依据 · 执行一步将{target}")

    # -- 依据侧栏 -----------------------------------------------------

    def _render_evidence(self, evidence: dict | None) -> None:
        self.current_evidence = evidence
        self.evidence_detail.hide()
        self.evidence_tree.clear()
        view = evidence_view(evidence, action_id=self.current_action)
        if evidence is None:
            self.evidence_title.setText("尚未生成依据（选中动作后在后台生成）")
            self.verify_label.setText("—")
            return
        self.evidence_title.setText(f"{view.mode_label} · {view.action_label}")
        for section in view.sections:
            top = QTreeWidgetItem([section.title, ""])
            top.setFirstColumnSpanned(True)
            self.evidence_tree.addTopLevelItem(top)
            for row in section.rows:
                item = QTreeWidgetItem([row.label, row.detail])
                item.setToolTip(1, row.detail)
                item.setData(
                    0,
                    Qt.ItemDataRole.UserRole,
                    {"constraint_ids": list(row.constraint_ids), "tile_ids": list(row.tile_ids)},
                )
                top.addChild(item)
            top.setExpanded(True)
        verification = view.verification
        if verification is None:
            self.verify_label.setText(
                "求解记录（未额外复证）" if view.mode == "recorded" else "未做独立复证"
            )
        elif verification.get("ok"):
            checks = "；".join(verification.get("checks") or ()) or "通过"
            self.verify_label.setText(f"独立复证通过：{checks}")
        else:
            self.verify_label.setText(
                "独立复证未通过：" + "；".join(verification.get("errors") or ())
            )
        # 依据加载完只填充列表；棋盘默认保留本轮动作。
        self._repaint()

    def _on_evidence_selected(self) -> None:
        items = self.evidence_tree.selectedItems()
        self.evidence_detail.hide()
        if not items:
            self._repaint()
            return
        data = items[0].data(0, Qt.ItemDataRole.UserRole)
        if not data or not (data.get("constraint_ids") or data.get("tile_ids")):
            self._repaint(self._full_highlight)
            return
        ids = set(data.get("constraint_ids") or ())
        scope = set(data.get("tile_ids") or ())
        if items[0].text(1):
            self.evidence_detail.setPlainText(items[0].text(1))
            self.evidence_detail.show()
            # 详情展开后列表变矮，原本位于末行的选中项仍应可见。
            self.evidence_tree.scrollToItem(items[0])
        known = set()
        for record in (self.current_evidence or {}).get("constraints", ()):
            if record["id"] in ids:
                scope.update(record.get("scope") or ())
                known.update(record.get("known_safe") or ())
                known.update(record.get("known_mines") or ())
        highlight = subset_highlight(
            evidence_view(self.current_evidence).highlight,
            constraint_ids=ids,
            tile_ids=scope,
        )
        if (self.current_evidence or {}).get("mode") == "recorded":
            highlight = replace(highlight, inference=frozenset(scope - known),
                                premises=frozenset(known))
        # 选择条件时隐藏操作色，只看这一条依据。取消选择恢复整轮目标。
        self._repaint(replace(highlight, target=None, target_state=None, round_targets=(),
                              number_tiles=highlight.number_tiles if ids else (),
                              clue_keys=highlight.clue_keys if ids else ()))

    def evidence_rows(self) -> list[QTreeWidgetItem]:
        """依据树里所有可点选的条目（按显示顺序）。"""
        rows: list[QTreeWidgetItem] = []

        def walk(item: QTreeWidgetItem) -> None:
            for index in range(item.childCount()):
                walk(item.child(index))
            if item.childCount() == 0 and item.data(0, Qt.ItemDataRole.UserRole):
                rows.append(item)

        for index in range(self.evidence_tree.topLevelItemCount()):
            walk(self.evidence_tree.topLevelItem(index))
        return rows

    def select_evidence_row(self, index: int) -> bool:
        rows = self.evidence_rows()
        if not rows or index < 0 or index >= len(rows):
            return False
        rows[index].setSelected(True)
        self.evidence_tree.scrollToItem(rows[index])
        return True

    # -- 实机 ---------------------------------------------------------

    def open_puzzle_dialog(self) -> None:
        """高级入口：显式指定与画面一致的 ``.puz``；日常连接不需要它。"""
        path, _ = QFileDialog.getOpenFileName(self, "选择与画面一致的 .puz", "", "Tametsi (*.puz)")
        if not path:
            return
        self.live_puzzle_path = path
        if self.live is not None and self.live.connected:
            self.bind_layout(path)
        else:
            self.statusBar().showMessage(f"已记录布局 {path}；下次连接窗口时绑定")

    def connect_live(self, *, choose: bool = False) -> None:
        """连接 Tametsi 窗口：先抓到客户区画面，再让用户选择关卡。

        唯一候选直接连接；多个候选才弹出选择。未绑定布局时仍显示截图，但单步与自动
        保持关闭。
        """
        if self._live_busy:
            return
        candidates = LiveSession.discover_windows()
        if not candidates:
            self._report_live_error(
                LiveError("没有找到运行中的 Tametsi 窗口；请先启动游戏并进入关卡", code="no-window")
            )
            return
        window = candidates[0]
        if choose or len(candidates) > 1:
            labels = [
                f"{info.hwnd} · {info.title} · {info.client_size[0]}x{info.client_size[1]}"
                for info in candidates
            ]
            index = 0
            if len(candidates) > 1:
                choice, accepted = QInputDialog.getItem(
                    self, "选择 Tametsi 窗口", "可见的 Tametsi 窗口：", labels, 0, False
                )
                if not accepted:
                    return
                index = labels.index(choice)
            window = candidates[index]

        self._teardown_live("reconnect")
        self.last_error = None
        options = self.live_options or LiveOptions()
        options.hwnd = window.hwnd
        self.live_options = options
        self.statusBar().showMessage("正在抓取 Tametsi 客户区…")
        QApplication.processEvents()
        session = LiveSession(options)
        try:
            event = session.connect(window=window)
        except LiveError as exc:
            session.close()
            self._report_live_error(exc)
            return
        except Exception as exc:  # noqa: BLE001 - 连接失败直接反馈
            session.close()
            self._report_live_error(LiveError(f"连接窗口失败：{exc}"))
            return
        self.live = session
        self.history = None
        self.generation += 1
        self.evidence_cache.clear()
        self.live_plan = None
        self.live_history = []
        self.live_by_action = {}
        self.victory_confirmed = False
        self.history_tree.clear()
        self.game_dir = event.get("game_dir")
        self._refresh_catalog()
        # 阶段 10：绑定后在每个执行边界用同一套标题识别核对当前画面身份。
        session.title_probe = self._title_probe
        self._show_frame(
            f"已连接窗口 {event['window']['hwnd']} · 客户区 "
            f"{event['client_size'][0]}x{event['client_size'][1]} · 尚未绑定关卡"
        )
        self.level_label.setText(
            f"已连接窗口（{event['client_size'][0]}x{event['client_size'][1]}）· 未绑定关卡"
        )
        self._log(
            f"连接窗口 {event['window']['title']}（{event['client_size']}）；"
            f"游戏目录 {self.game_dir or '未找到'}"
        )
        self.statusBar().showMessage("已连接窗口；请选择关卡并点「绑定关卡」")
        self._update_actions()
        self.title_status.setText("输入名称或编号后按回车绑定")
        if session.bound and session.binding is not None:
            self._apply_binding(session.binding)
        elif self.live_puzzle_path:
            self.bind_layout(self.live_puzzle_path)

    def _report_live_error(self, exc: LiveError) -> None:
        self.statusBar().showMessage(str(exc))
        self._log(f"连接/绑定失败：{exc}")
        if self.raise_errors:
            raise exc
        QMessageBox.critical(self, "连接失败", str(exc))

    def _title_probe(self, frame) -> dict:
        """给实机会话的标题探针：与 CLI 共用 `make_title_probe`（阶段 11）。"""
        probe = getattr(self, "title_probe_fn", None)
        if probe is None:
            probe = make_title_probe(catalog=self.catalog)
            self.title_probe_fn = probe
        if probe is None:
            return {"reliable": False, "candidates": [], "reason": "关卡目录或字体不可用"}
        return probe(frame)

    def _refresh_catalog(self) -> None:
        self.catalog = LayoutCatalog(game_dir=self.game_dir)
        # 目录变化后重建标题探针，保持与 CLI 同一条识别链路。
        self.title_probe_fn = make_title_probe(catalog=self.catalog)
        if self.catalog.game_dir is not None:
            self.game_dir = str(self.catalog.game_dir)
        self.layout_combo.clear()
        for entry in self.catalog.entries:
            self.layout_combo.addItem(entry.label, entry.spec)
        labels = [entry.label for entry in self.catalog.entries]
        completer = QCompleter(labels, self)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.layout_combo.setCompleter(completer)
        self.layout_combo.setCurrentIndex(-1)
        if self.layout_combo.lineEdit() is not None:
            self.layout_combo.lineEdit().clear()
        if self.live is not None and self.live.bound and self.live.puzzle is not None:
            matches = [entry for entry in self.catalog.entries if entry.id == self.live.puzzle.id]
            if matches:
                self._select_layout_entry(matches[0])
        parts = [f"目录 {len(self.catalog.entries)} 条"]
        parts.append("主线可用" if self.catalog.mainline_ok else "主线缓存缺失")
        parts.append("额外关可用" if self.catalog.extra_ok else "额外关不可用")
        if self.catalog.game_dir is not None:
            parts.append(str(self.catalog.game_dir))
        self.catalog_status.setText(" · ".join(parts))
        for note in self.catalog.notes:
            self._log(f"关卡目录：{note}")

    def _selected_layout_spec(self) -> str | None:
        index = self.layout_combo.currentIndex()
        if index >= 0 and self.layout_combo.currentText() == self.layout_combo.itemText(index):
            return self.layout_combo.itemData(index) or self.layout_combo.currentText().strip()
        text = self.layout_combo.currentText().strip()
        return text or None

    def bind_selected_layout(self) -> None:
        spec = self._selected_layout_spec()
        if spec:
            self.bind_layout(spec)

    def bind_layout(self, spec: str, *, force: bool = False) -> None:
        """解析并绑定布局；标题候选冲突时先停下来复核。"""
        if self.live is None or not self.live.connected:
            if self.raise_errors:
                raise RuntimeError("请先点「连接窗口」")
            QMessageBox.information(self, "未连接", "请先点「连接窗口」看到画面，再选择关卡。")
            return
        if self.catalog is None:
            self._refresh_catalog()
        assert self.catalog is not None
        try:
            entry = self.catalog.resolve(spec)
        except (LayoutLookupError, LookupError, ValueError) as exc:
            self._log(f"无法解析关卡 {spec!r}：{exc}")
            if self.raise_errors:
                raise
            QMessageBox.warning(self, "找不到关卡", str(exc))
            return
        if not force:
            # 每次绑定前重抓一帧并重新识别标题，避免用连接时的旧候选判断切关。
            self._rescan_title()
            if not self._title_agrees(entry):
                return
        if self.live.bound and not self._teardown_controller("switch-layout"):
            return
        self.live_puzzle_path = entry.spec
        self.last_error = None
        token = ("live-bind", self.generation, entry.spec)
        self._start_live_job(token, lambda: self.live.bind_layout(entry.spec))
        self.statusBar().showMessage(f"正在抓帧、标定并核对「{entry.label}」…")
        self._log(f"绑定布局：{entry.label}（{entry.spec}）")

    def _select_layout_entry(self, entry: LayoutEntry) -> None:
        for index in range(self.layout_combo.count()):
            if self.layout_combo.itemData(index) == entry.spec:
                self.layout_combo.setCurrentIndex(index)
                return
        self.layout_combo.setCurrentText(f"{entry.title} [{entry.id}]")

    def _title_agrees(self, entry: LayoutEntry) -> bool:
        """画面标题可靠且与所选关卡不一致时，保留截图与候选，等待复核。"""
        scan = self.title_scan or {}
        candidates = scan.get("candidates") or ()
        if not scan.get("reliable") or not candidates:
            return True
        top = candidates[0]
        if top.get("id") == entry.id:
            return True
        text = (
            f"画面标题更像「{top.get('label')}」（{top.get('score', 0):.2f}），"
            f"与所选「{entry.label}」不一致。\n\n仍要绑定所选的关卡吗？"
        )
        self._log(f"标题与布局冲突：画面候选 {top.get('label')}，所选 {entry.label}")
        # 换关尝试一开始就作废旧计划，避免旧目标格在新画面里被继续执行。
        self.live_plan = None
        self._update_actions()
        if self.raise_errors:
            raise RuntimeError(text.splitlines()[0])
        answer = QMessageBox.question(
            self,
            "标题与布局不一致",
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.statusBar().showMessage("已取消绑定，请核对关卡")
            return False
        return True

    def _rescan_title(self) -> None:
        """绑定前以当前画面为准重抓并识别标题，避免沿用连接时的旧候选。"""
        self.title_scan = None
        session = self.live
        if session is None or session.window is None or self.catalog is None:
            return
        try:
            image = capture_client(session.window, settle=0.15)
        except Exception as exc:
            self._log(f"绑定前重抓画面失败：{exc}")
            return
        session.frame_image = image
        font = game_font(session.game_dir)
        report = scan_title(
            image,
            self.catalog.entries,
            font_path=None if font is None else str(font),
        )
        self.title_scan = report
        self._update_screenshot()

    def rebuild_mainline(self) -> None:
        if self.game_dir is None:
            QMessageBox.information(
                self,
                "没有游戏目录",
                "先连接一次 Tametsi 窗口，或设置 TAMETSI_HOME 指向安装目录。",
            )
            return
        if self._live_busy:
            return
        token = ("preset-build", self.generation)
        self._live_busy = True
        self._live_kind = "preset-build"
        self._update_actions()
        self.statusBar().showMessage("正在用游戏自带 JDK 重建主线布局（只读）…")
        self.runner.submit(token, lambda: ensure_presets(self.game_dir, force=True))

    def prepare_live(self) -> None:
        if not self._require_live_session():
            return
        self.victory_confirmed = False
        self.live_plan = None
        self.live.resume()
        session = self.live
        self._start_live_job(("live-prepare", self.generation), lambda: session.prepare_auto(limit=1, explain=True))
        self.statusBar().showMessage("正在抓帧、识别、求解并绘图…（未发送输入）")

    def execute_live(self) -> None:
        if not self._require_live_session():
            return
        plan = self.live_plan
        if not plan:
            QMessageBox.information(self, "还没有计划", "请先点「预览计划」，核对后再执行。")
            return
        session = self.live
        action_id = plan["action_id"]
        self.live_plan = None
        self._start_live_job(
            ("live-execute", self.generation, action_id),
            lambda: session.execute_manual(action_id),
        )
        self.statusBar().showMessage(f"正在切换到游戏并核对单步 {action_id}…")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if sys.platform == "win32" and self._hotkey_hwnd is None:
            hwnd = wintypes.HWND(int(self.winId()))
            # MOD_NOREPEAT 防止按住 F9 连续启停。
            if ctypes.windll.user32.RegisterHotKey(hwnd, 0x544D, 0x4000, 0x78):
                self._hotkey_hwnd = hwnd
            else:
                self._log("全局 F9 注册失败，可能已被占用。仍可使用工具栏「自动」。")

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32" and bytes(event_type) == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam == 0x544D:
                self.toggle_continuous()
                return True, 0
        return super().nativeEvent(event_type, message)

    def toggle_continuous(self) -> None:
        if self.auto_running:
            self.stop_live()
            return
        if self._live_busy or self.live is None or not self.live.bound:
            self.statusBar().showMessage("请先连接并绑定关卡，待当前任务结束后按 F9")
            return
        if not self.live.options.execute:
            self.statusBar().showMessage("当前为只读预览模式")
            return
        if self._advance is not None and self._advance.started:
            self._continuous = True
            self._begin_advance()
            return
        session = self.live
        assert session is not None and session.puzzle is not None
        state = self._advance_state
        kind = level_kind(session.puzzle.id)
        if kind == "extra" and not (state.matches(session) and state.current_idx is not None):
            index = self._ask_extra_index()
            if index is None:
                self.statusBar().showMessage("已取消：未记录 Extra 当前位置，未启动")
                self._log("F9 取消：没有提供 Extra 行列，未发送任何输入")
                return
            state.attach(session, index=index)
            row, col = extra_cell(index)
            self._log(f"Extra 当前位置：第 {row + 1} 行第 {col + 1} 列（idx {index}）")
        elif kind == "main":
            state.attach(session)
        self._continuous = True
        # 额外关也连续推进：胜利后返回选关并进入下一格；最后一格胜利即停。
        self.start_auto(continuous=True)

    def _ask_extra_index(self) -> int | None:
        """F9 首次进入 Extra 时，一次问清当前正在玩的行列（从左上开始）。"""
        dialog = QDialog(self)
        dialog.setWindowTitle("Extra 当前位置")
        form = QFormLayout(dialog)
        hint = QLabel(
            "请填写当前**正在玩**的格子（10 行 × 6 列，从左上开始）。\n"
            "确认后先玩完当前关，胜利后再进入下一格；取消则不启动。"
        )
        hint.setWordWrap(True)
        form.addRow(hint)
        row_box, col_box = QSpinBox(dialog), QSpinBox(dialog)
        row_box.setRange(1, 10)
        col_box.setRange(1, COLS)
        form.addRow("行（1–10，从上到下）", row_box)
        form.addRow("列（1–6，从左到右）", col_box)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return (row_box.value() - 1) * COLS + (col_box.value() - 1)

    def _begin_advance(self) -> None:
        session = self.live
        if session is None or session.puzzle is None:
            self._stop_advance("当前没有可推进的绑定")
            return
        state = self._advance_state
        route = state.plan(session)
        if route is None:
            self._stop_advance(
                "已到最后一关，连续推进结束"
                if level_kind(session.puzzle.id) == "extra"
                else "无法确定下一关，连续推进结束"
            )
            return
        state.begin(route)
        if self._advance is not None and self._advance.started:
            task = self._advance
        else:
            if route[0] == "main":
                task = Advance(route[1])
            else:
                task = ExtraAdvance(route[1], source_id=session.puzzle.id,
                                    board_confirmed=self.victory_confirmed)
            self._advance = task
        self.auto_running = True
        task.cancelled.clear()
        target = (
            f"第 {route[1]} 关"
            if route[0] == "main"
            else self._extra_target_label(route[1])
        )
        message = f"正在核对并进入 {target}，F9 停止"
        self._log(message)
        self.statusBar().showMessage(message)
        self._start_live_job(
            ("live-advance", self.generation),
            lambda: (
                task.run(session, catalog=self.catalog, notify=self._notify_advance)
                if isinstance(task, ExtraAdvance)
                else task.run(session, notify=self._notify_advance)
            ),
        )

    def _notify_advance(self, text: str) -> None:
        """后台推进阶段 → 界面线程（只更新状态栏与日志，不碰棋盘状态）。"""
        self._bridge.progress.emit(str(text))

    def _on_advance_progress(self, text: str) -> None:
        self.statusBar().showMessage(text)
        self._log("推进：" + text)

    @staticmethod
    def _extra_target_label(index: int) -> str:
        row, col = extra_cell(index)
        return f"Extra 第 {row + 1} 行第 {col + 1} 列（idx {index}）"

    def _stop_advance(self, message: str) -> None:
        self.auto_running = False
        self._continuous = False
        self._advance_state.stop()
        if self.live is not None:
            self.live.end_perf("stopped")
        self._log(message)
        self.statusBar().showMessage(message)
        self._update_actions()

    def _cancel_advance(self) -> None:
        self._continuous = False
        self._advance_state.pause()
        if self._advance is not None:
            self._advance.cancelled.set()

    def start_auto(self, *, continuous: bool = False) -> None:
        if not self._require_live_session():
            return
        self._continuous = continuous
        self.live_plan = None
        self.live.resume()
        self.auto_running = True
        self.victory_confirmed = False
        # 如果是暂停/停止后恢复，下一次计划要核对不会重复点击已经执行过的目标。
        self._resume_check = bool(self.live_by_action)
        # 阶段 1：每局一份性能日志（F9 启动即开，停止/胜负/换关各自收尾）。
        self.live.begin_perf("continuous" if continuous else "auto")
        self._log(("连续推进开始，F9 停止" if continuous else "自动运行开始")
                  + ("（核对恢复后不会重复点击）" if self._resume_check else ""))
        self.statusBar().showMessage("正在切换到 Tametsi，等待 1 秒后开始识别…")
        self._start_live_job(("live-prepare", self.generation), self.live.prepare_auto)

    def pause_live(self) -> None:
        self._cancel_advance()
        self.auto_running = False
        if self.live is not None:
            self.live.request_stop("paused")
            # 暂停即分段：这一段的日志先收尾（在途批次结束后真正落盘），
            # 恢复后重新开一份，两段可以各自汇总。
            self.live.end_perf("paused")
        self._log("暂停：不再派发尚未发出的点击")
        self.statusBar().showMessage("已请求暂停；已发出的动作会照常确认")
        self._update_actions()

    def stop_live(self) -> None:
        self._cancel_advance()
        self.auto_running = False
        self.live_plan = None
        if self.live is not None:
            self.live.request_stop("stopped")
            self.live.end_perf("stopped")
        self._log("停止：取消未发送的点击")
        self.statusBar().showMessage("已停止")
        self._update_actions()

    def _auto_tick(self) -> None:
        if not self.auto_running or self.live is None or self._live_busy:
            return
        # 阶段 2B-1：连续自动的轮次之间允许复用上一批的批尾整帧（一次性、有帧龄上限）。
        # 首轮走 ``prepare_auto``，手动预览走 ``act_prepare``，都不带 carry。
        self._start_live_job(
            ("live-prepare", self.generation),
            lambda: self.live.prepare(limit=None, carry=True),
        )

    def _start_live_job(self, token, fn) -> None:
        if self._live_busy:
            return
        self._live_busy = True
        self._live_kind = token[0]
        self._update_actions()
        self.runner.submit(token, fn)

    def _require_live_session(self) -> bool:
        if self.live is None or not self.live.connected:
            QMessageBox.information(
                self,
                "未连接",
                "请先点「连接窗口」看到当前 Tametsi 画面；日常连接不需要选择 .puz。",
            )
            return False
        if not self.live.bound:
            QMessageBox.information(
                self,
                "尚未绑定关卡",
                "已连接到窗口。请在左侧「关卡」里输入名称或编号（例如 20: Comb / Girih I），"
                "或点标题候选，再点「绑定关卡」。",
            )
            return False
        return True

    def _update_screenshot(self) -> None:
        if self.live is None:
            return
        frame = self.live.frame()
        if frame is None:
            return
        pixmap = _pixmap_from_frame(frame, 1000)
        if self._screen_tab is not None:
            self._screen_tab.setPixmap(pixmap)
            self._screen_tab.setScaledContents(False)
        if self._frame_label is not None:
            self._frame_label.setPixmap(pixmap)
            self._frame_label.setScaledContents(False)

    # -- 后台结果 -----------------------------------------------------

    def _on_job_done(self, token, result) -> None:
        kind = token[0]
        if kind == "live-advance":
            task = self._advance
            if isinstance(task, ExtraAdvance):
                for note in task.notes:
                    self._log("推进：" + note)
                task.notes.clear()
            if token[1] != self.generation:
                self._log("丢弃过期推进结果")
                return
            self._live_busy = False
            self._live_kind = None
            if not self.auto_running or not self._continuous or result is None:
                self.auto_running = False
                self._continuous = False
                self._update_actions()
                return
            self.live.close()
            self.live = result
            # 目标绑定通过且被当前 generation 接受后才提交索引：重试不会让 idx 多加一次。
            self._advance_state.commit(result)
            self._advance = None
            self.generation += 1
            self.live_history.clear()
            self.live_by_action.clear()
            self.evidence_cache.clear()
            self.history_tree.clear()
            self.title_scan = None
            self.live_puzzle_path = result.puzzle.source
            self.victory_confirmed = False
            self._apply_binding(result.binding, trusted_advance=True)
            if self.live.bound:
                self._auto_tick()
            else:
                self.stop_live()
            return
        if kind in ("live-prepare", "live-execute"):
            self._live_busy = False
            self._live_kind = None
            self._update_actions()
        if kind == "preset-build":
            self._live_busy = False
            self._live_kind = None
            self._refresh_catalog()
            count = result.get("count")
            self.statusBar().showMessage(f"主线布局已重建：{count} 关")
            self._log(f"主线布局已重建：{result.get('source')}（{count} 关）")
            self._update_actions()
            return
        if kind == "live-bind":
            self._live_busy = False
            self._live_kind = None
            self._update_actions()
            if token[1] != self.generation:
                self._log("丢弃过期绑定结果")
                return
            self._apply_binding(result)
            return
        if kind == "evidence":
            _kind, generation, action_id = token
            cache_key = self._evidence_keys.pop(token, None)
            if generation != self.generation:
                self._log(f"丢弃过期依据（{action_id}）")
                return
            if cache_key is not None:
                self.evidence_cache[cache_key] = result
            if self._accept_evidence(token):
                self._render_evidence(result)
                self.statusBar().showMessage(
                    f"{action_id} 依据已生成：{result.get('mode')}"
                )
            return
        if kind in ("live-prepare", "live-execute"):
            if token[1] != self.generation:
                self._log("丢弃过期实机结果")
                return
            if result.get("review_note"):
                self._log("自动复核 · " + result["review_note"])
            if kind == "live-prepare":
                if result.get("type") == "plan" and self.live.controller.stop_requested:
                    self.live_plan = None
                    self._update_actions()
                    return
                # 阶段 2A：GUI 线程真正收到计划事件的时刻（首击链路的第二段起点）。
                self.live.mark("gui")
                self._handle_plan(result)
            else:
                self._handle_execution(result)
            if "review_tile" in result:
                self._full_highlight = Highlight(target=result["review_tile"])
                self._repaint()
                self._update_screenshot()

    def _apply_binding(self, event: dict, *, trusted_advance: bool = False) -> None:
        session = self.live
        if session is None or session.puzzle is None or session.controller is None:
            self._log("绑定结果缺少会话或控制器")
            return
        self.binding_report = event
        session.controller.subscribe(lambda item: self._bridge.event.emit(item))
        puzzle = session.puzzle
        verification = event.get("verification") or {}
        stats = verification.get("stats") or {}
        tiles = int(stats.get("tiles") or event.get("tiles") or 0)
        scan = self.title_scan or {}
        # 未进棋盘时自动标定可能把选关菜单的方格当成棋盘：标题读不到、且大量“已翻格”
        # 没有数字时不做绑定，保留截图等用户复核。连续推进的候选试绑已在后台用标题
        # 与结构核对过，不再用这条“看起来不像”的启发式重复拒绝。
        if (
            not trusted_advance
            and not scan.get("reliable")
            and tiles
            and int(stats.get("unreadable") or 0) > tiles * 0.25
            and int(stats.get("opened") or 0) > tiles * 0.1
        ):
            session.unbind()
            self.topology = None
            self._show_frame("已连接窗口 · 画面不像所选关卡，等待复核")
            self._log(
                f"拒绝绑定 {puzzle.title}：标题未识别，且 "
                f"{stats.get('unreadable')}/{tiles} 个已翻格读不出数字"
            )
            self.title_status.setText("画面不像所选关卡：标题未识别且大量格子读不出数字")
            if self.raise_errors:
                raise RuntimeError("画面不像所选关卡")
            QMessageBox.warning(
                self,
                "画面不像所选关卡",
                "标题未识别，且大量已翻格读不出数字。请进入棋盘后再绑定，"
                "或检查所选关卡是否与画面一致。",
            )
            self._update_actions()
            return

        if not verification.get("ok"):
            # 阶段 10：结构核对未通过时不建立可执行会话（阶段 9 验收的遗留项）。
            checks_text = "；".join(verification.get("checks") or ()) or "无可核对项"
            session.unbind()
            self.topology = None
            self._show_frame("已连接窗口 · 结构核对未通过，等待复核")
            self.level_label.setText(
                f"已连接窗口 · 「{puzzle.title}」结构核对未通过 · 未建立可执行会话"
            )
            self.title_status.setText("结构核对未通过：" + checks_text)
            self._log(f"拒绝绑定 {puzzle.title}：{checks_text}")
            if self.raise_errors:
                raise RuntimeError(f"结构核对未通过：{checks_text}")
            QMessageBox.warning(
                self,
                "结构核对未通过",
                f"「{puzzle.title}」的结构核对没有通过：\n{checks_text}\n\n"
                "请核对画面与所选关卡，修正后重新绑定。",
            )
            self._update_actions()
            return

        self.topology = topology_from_puzzle(puzzle)
        from .model import BoardLayout, clue_labels
        layout = BoardLayout.from_puzzle(puzzle)
        labels = clue_labels(puzzle, layout)
        self._install_board(layout, labels)
        window = event.get("window") or {}
        index_note = ""
        state = self._advance_state
        if state.mode == "extra" and state.matches(session) and state.current_idx is not None:
            row, col = extra_cell(state.current_idx)
            index_note = f" · Extra 第 {row + 1} 行第 {col + 1} 列（idx {state.current_idx}）"
        self.level_label.setText(
            f"实机：{puzzle.title} [{puzzle.id}]{index_note} · 窗口 {window.get('hwnd')} · "
            f"{event.get('calibration')}"
        )
        self.layout_combo.setCurrentText(
            next(
                (
                    entry.label
                    for entry in (self.catalog.entries if self.catalog else ())
                    if entry.id == puzzle.id
                ),
                f"{puzzle.title} [{puzzle.id}]",
            )
        )
        if self.catalog is not None:
            matches = [entry for entry in self.catalog.entries if entry.id == puzzle.id]
            if matches:
                self._select_layout_entry(matches[0])
        verification = event.get("verification") or {}
        checks = "；".join(verification.get("checks") or ())
        self.title_status.setText(
            ("结构核对通过：" if verification.get("ok") else "结构核对未通过：")
            + (checks or "无可核对项")
        )
        for warning in verification.get("warnings") or ():
            self._log(f"绑定提示：{warning}")
        self.live_plan = None
        self.current_action = None
        self._render_evidence(None)
        observation = observation_from_json(event.get("observation") or {})
        self._paint(
            tile_views(puzzle, observation), Highlight(), observation.clue_counts,
            f"{puzzle.title} · 已绑定布局 · 点击「预览计划」先核对再执行",
            event.get("hud_counts"),
        )
        self._fill_counts(self._live_counts(observation, event))
        self._update_hud_colors((verification.get("stats") or {}).get("count_layout") or {})
        self._repaint()
        self._update_screenshot()
        self._log(
            f"已绑定 {puzzle.title} [{puzzle.id}]（{event.get('tiles')} 格，"
            f"{event.get('clue_lines')} 条线索线，{event.get('color_groups')} 个颜色组）"
        )
        if checks:
            self._log(f"结构核对：{checks}")
        if not verification.get("ok"):
            self._log("结构核对未通过：请先核对画面与所选关卡；预览与单步仍可手动尝试")
        self._update_actions()

    def _accept_evidence(self, token) -> bool:
        _, generation, action_id = token
        return (generation == self.generation and action_id == self.current_action
                and not self.auto_running
                and not (self.live_plan and self.live_plan.get("recorded")
                         and self.live_plan.get("action_id") == action_id))

    def _on_job_failed(self, token, detail: str) -> None:
        kind = token[0]
        if kind == "live-advance":
            task = self._advance
            if isinstance(task, ExtraAdvance):
                for note in task.notes:
                    self._log("推进：" + note)
                task.notes.clear()
        if kind == "evidence":
            self._evidence_keys.pop(token, None)
            if not self._accept_evidence(token):
                return
        if kind == "live-advance" and token[1] != self.generation:
            return
        self.last_error = detail
        if kind in ("live-prepare", "live-execute", "live-bind", "preset-build", "live-advance"):
            self._live_busy = False
            self._live_kind = None
            self.auto_running = False
            if self.live is not None:
                self.live.end_perf(
                    "error", error=detail.splitlines()[0], stage=kind
                )
            self._update_actions()
        if kind == "evidence":
            self.evidence_title.setText(f"依据生成失败：{detail.splitlines()[0]}")
        self._log(f"后台任务失败（{kind}）：{detail.splitlines()[0]}")
        self.statusBar().showMessage(f"{kind} 失败：{detail.splitlines()[0]}")
        self._log(detail)
        if kind == "live-bind" and self.raise_errors:
            raise RuntimeError(detail)

    def _handle_plan(self, event: dict) -> None:
        kind = event.get("type")
        if (kind == "end" and event.get("status") == "board-complete"
                and self._continuous and self.auto_running):
            self.live_plan = None
            self._begin_advance()
            return
        if kind == "end" and event.get("status") == "victory":
            self._finish_victory(event.get("observation_after"))
            return
        if kind == "plan":
            if self.victory_confirmed:
                self._log("胜利已确认，忽略之后的计划更新")
                return
            self.live_plan = event
            observation = observation_from_json(event.get("observation"))
            action = event.get("action") or {}
            action_obj = Action(ActionKind(action["kind"]), action["tile_id"])
            batch = event.get("batch")
            candidates = event.get("candidates") or ()
            if self.auto_running:
                candidates = [entry["action"] for entry in batch["actions"]] if batch else [action]
            highlight = highlight_for_action(action_obj, candidates=candidates)
            suffix = f" · 批次 {batch['batch_id']}（{batch['size']} 个动作）" if batch else ""
            caption = board_caption(
                event.get("action_id"),
                action["kind"],
                action["tile_id"],
                phase="plan",
                extra="计划已就绪，未发送输入" + suffix,
            )
            self._paint(
                tile_views(self.live.puzzle, observation),
                highlight,
                observation.clue_counts,
                caption,
                hud_counts=(event.get("observation") or {}).get("hud_counts"),
            )
            self._fill_counts(self._live_counts(observation, event.get("observation")))
            self._update_screenshot()
            # 阶段 2A：画板绘制请求已提交（``update()`` 返回）。这不等于已经上屏：
            # Qt 的合成与显示在本进程之外，日志不声称测得物理呈现时间。
            if self.live is not None:
                self.live.mark("paint")
            self.current_action = event.get("action_id")
            self._render_evidence(None)
            clue_hint = self._clue_hint(event)
            self.statusBar().showMessage(
                f"计划 {event.get('action_id')}：{action['kind']} {action['tile_id']}{clue_hint}"
            )
            self._log(f"计划 {event.get('action_id')} {action['kind']} {action['tile_id']}{suffix}")
            self._check_resume_repeats(event)
            if self.auto_running:
                # 自动模式不生成详细依据，保留冻结观察供事后按需重算。
                self._run_auto_step(event)
            else:
                self._update_actions()
                if event.get("recorded"):
                    self._show_plan_evidence(event, action)
                else:
                    self._request_live_evidence(event.get("action_id"))
            return
        if kind == "geometry":
            # 阶段 13：窗口移动/缩放/DPI 变化。旧计划已作废，截图与已发历史保留；
            # 恢复成功时直接显示新预览，不能核对时停在暂停状态并说明原因。
            self.live_plan = None
            self.current_action = None
            self.auto_running = False
            detail = event.get("detail") or ""
            self._log(f"窗口几何变化：{detail}")
            self._update_screenshot()
            if event.get("status") == "recovered":
                self.statusBar().showMessage(f"窗口变化后已恢复：{detail}")
                preview = event.get("preview")
                if preview:
                    self._handle_plan(preview)
                self._update_actions()
                return
            self.statusBar().showMessage(f"窗口变化后暂停：{detail}")
            self._render_evidence(None)
            self._update_actions()
            return
        if kind in ("pause", "end"):
            self.live_plan = None
            if self.auto_running:
                self.auto_running = False
            if kind == "pause" and event.get("code") in IDENTITY_CODES:
                self._on_identity_failure(event)
                return
            # RESET 后即使没有可执行动作，也要覆盖上局的旗标和高亮。
            observation = self.live.current_observation() if self.live else None
            if observation is not None:
                self._paint(
                    tile_views(self.live.puzzle, observation), Highlight(),
                    observation.clue_counts, event.get("detail") or "当前棋盘",
                )
                self._fill_counts(self._live_counts(observation))
                self._update_screenshot()
            self._log(f"{kind}: {event.get('code') or event.get('status')} — {event.get('detail')}")
            self.statusBar().showMessage(
                f"{'暂停' if kind == 'pause' else '终局'}：{event.get('detail')}"
            )
            self._render_evidence(None)
            self._update_actions()

    def _on_identity_failure(self, event: dict) -> None:
        """阶段 10：关卡身份核对不通过 —— 作废旧计划，保留截图与已发送历史。"""
        code = event.get("code")
        detail = event.get("detail") or ""
        self.live_plan = None
        self.auto_running = False
        self.title_status.setText(f"关卡身份核对未通过（{code}）：{detail}")
        self.statusBar().showMessage(f"关卡身份核对未通过（{code}）· {detail}")
        self._log(f"身份核对未通过（{code}）：{detail}")
        frame = None if self.live is None else self.live.identity_failure_frame()
        if frame is not None:
            # 保留身份冲突的那张画面：截图页显示它，棋盘与已发送历史都不清空。
            self.live.frame_image = frame
            self._update_screenshot()
        self._render_evidence(None)
        self._update_actions()

    def _run_auto_step(self, plan_event: dict) -> None:
        batch = plan_event.get("batch")
        action_id = plan_event.get("action_id")
        # 阶段 2A：派发线程提交的时刻（之后只剩线程池排队与适配器自身的核对）。
        if self.live is not None:
            self.live.mark("dispatch")
        if batch:
            batch_id = batch.get("batch_id")
            self._start_live_job(
                ("live-execute", self.generation, action_id),
                lambda: self.live.execute_batch(batch_id),
            )
        else:
            self._start_live_job(
                ("live-execute", self.generation, action_id),
                lambda: self.live.execute(action_id),
            )

    def _finish_victory(self, data=None) -> None:
        advance = self._continuous and self.auto_running
        self.auto_running = False
        self.live_plan = None
        self.victory_confirmed = True
        self.current_action = None
        if self.live is not None:
            self.live.end_perf("victory")
        self._render_evidence(None)
        self._full_highlight = Highlight()
        message = "已确认胜利，准备进入下一关" if advance else "已确认胜利，自动运行已停止"
        # 胜利画面可能遮住 HUD。仅归零显示，保留求解和历史所用的原始计数。
        final_hud = {
            key: 0 for key, clue in self.scene.labels.items()
            if clue.kind in ("total", "color")
        } if self.scene is not None else {}
        if data and self.live is not None:
            observation = observation_from_json(data)
            self._paint(tile_views(self.live.puzzle, observation), Highlight(),
                        observation.clue_counts, message, final_hud)
            self._fill_counts(self._live_counts(observation, data))
        else:
            if self.scene is not None:
                self.scene.hud_counts = final_hud
            self._repaint()
        self._update_screenshot()
        self._log(message)
        self.statusBar().showMessage(message)
        if getattr(self, "caption_label", None) is not None:
            self.caption_label.setText(message)
        self._update_actions()
        if advance:
            self._begin_advance()

    def _handle_execution(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "end" and event.get("status") == "victory":
            self._finish_victory(event.get("observation_after"))
            return
        if kind == "geometry":
            # 阶段 14：执行入口也可能返回“窗口已变化”。交回计划分支处理：作废旧计划、
            # 显示恢复结果与新预览（或暂停原因），并清掉“正在执行”状态。
            self._handle_plan(event)
            return
        self.live_plan = None
        if kind in ("confirm", "batch_confirm"):
            observation_data = event.get("observation_after") or {}
            # 胜利整帧若未能恢复棋盘，保留上一帧。
            has_board = bool(observation_data.get("clue_counts") or observation_data.get("open_clues"))
            if has_board and self.live is not None and self.live.puzzle is not None:
                observation = observation_from_json(observation_data)
                self._paint(
                    tile_views(self.live.puzzle, observation),
                    Highlight(),
                    observation.clue_counts,
                    board_caption(
                        event.get("action_id"),
                        (event.get("action") or {}).get("kind", "reveal"),
                        (event.get("action") or {}).get("tile_id", ""),
                        phase="after",
                        extra=f"{kind} · {event.get('snapshot_id')} · "
                        f"{_frame_note(event, kind)}",
                    ),
                    hud_counts=observation_data.get("hud_counts"),
                )
                self._fill_counts(self._live_counts(observation, observation_data))
            self._record_live_actions(event)
            self._update_screenshot()
            self._log(
                f"确认 {event.get('action_id')} · 快照 {event.get('snapshot_id')} · "
                f"新线索 {len((event.get('new_clues') or {}).get('open_clues') or {})}"
            )
            victory = event.get("victory") or {}
            if victory.get("confirmed"):
                self._finish_victory()
            elif self.auto_running:
                QTimer.singleShot(10, self._auto_tick)
            else:
                self.statusBar().showMessage(
                    f"{event.get('action_id')} 已确认；保持暂停，可查看前后对照"
                )
            return
        if kind in ("pause", "end"):
            self.auto_running = False
            if kind == "pause" and event.get("code") in IDENTITY_CODES:
                self._record_live_actions(event)
                self._on_identity_failure(event)
                return
            batch = event.get("batch") or {}
            if batch:
                self._log(
                    f"批次 {batch.get('batch_id')} 停止：已发送 {batch.get('sent')}，"
                    f"跳过 {batch.get('skipped')}，未发送 {batch.get('unsent')}"
                )
            self._log(f"{kind}: {event.get('code') or event.get('status')} — {event.get('detail')}")
            self.statusBar().showMessage(f"{kind}：{event.get('detail')}")
            # 暂停打断的批次也要留档：已经发送/已确认的动作全部进历史，未发送的不进。
            if batch.get("actions"):
                self._record_live_actions(event)
            observation_data = event.get("observation_after")
            if observation_data and self.live is not None and self.live.puzzle is not None:
                observation = observation_from_json(observation_data)
                extra = f"{batch.get('sent', 0)} 已发送 / {batch.get('unsent', 0)} 未发送"
                if batch:
                    extra += f" · {_frame_note(event, 'batch_confirm')}"
                self._paint(
                    tile_views(self.live.puzzle, observation),
                    Highlight(),
                    observation.clue_counts,
                    f"{'暂停' if kind == 'pause' else '终局'} · {extra} · "
                    f"{event.get('detail') or ''}",
                    hud_counts=observation_data.get("hud_counts"),
                )
                self._fill_counts(self._live_counts(observation, observation_data))
            self._update_screenshot()
            self._update_actions()

    def _on_controller_event(self, event: dict) -> None:
        if event.get("type") in ("pause", "end"):
            self._log(
                f"事件 {event.get('type')}：{event.get('code') or event.get('status')} — "
                f"{event.get('detail')}"
            )

    def _live_counts(self, observation, data=None):
        """三口径雷数：HUD 读数只取这一帧事件里保存的值，不回退到别的帧。"""
        if self.topology is None:
            return []
        hud = data.get("hud_counts") if isinstance(data, dict) else None
        notes = None if self.live is None else self.live.count_notes()
        return counts_view(self.topology, observation, hud=hud, notes=notes)

    def _request_live_evidence(self, action_id: str | None) -> None:
        if not action_id or self.live is None:
            return
        if self.auto_running:
            # 阶段 2A：自动派发与确认期间不做解释/复证任务——它会在同一台机器上与
            # 抓帧、识别抢 CPU，直接拉长下一次首击，且结果不会被自动流程使用。
            return
        token = ("evidence", self.generation, action_id)
        self._evidence_keys[token] = ("live", self.generation, action_id)
        self.runner.submit(token, lambda: self.live.evidence_for_action(action_id))

    def _record_live_actions(self, event: dict) -> None:
        """把已执行的动作记进历史，事后可逐条查看与重算依据。

        暂停打断的批次同样逐条留档：已发送与已确认的动作都在，未发送的不进历史；
        同一个动作重复到达只记一次，避免确认与暂停两条事件把历史翻倍。
        """
        batch = event.get("batch") or {}
        actions = event.get("actions") or batch.get("actions")
        if not actions:
            actions = [
                {
                    "action_id": event.get("action_id"),
                    "action": event.get("action"),
                    "disposition": event.get("disposition") or "confirmed",
                }
            ]
        batch_id = event.get("batch_id") or batch.get("batch_id")
        observation_after = event.get("observation_after")
        entries = executed_entries(actions, batch_size=len(actions))
        added: list[dict] = []
        duplicates = 0
        for item in entries:
            action_id = item["action_id"]
            if action_id in self.live_by_action:
                duplicates += 1
                continue
            entry = dict(item)
            entry.update({"batch_id": batch_id, "observation_after": observation_after})
            self.live_by_action[action_id] = entry
            self.live_history.append(entry)
            added.append(entry)
        unsent = sum(
            1 for item in actions if (item.get("disposition") or "confirmed") == "unsent"
        )
        label = batch_id or "单步"
        if unsent:
            self._log(f"{label}：{unsent} 个动作未发送，未进入历史")
        if duplicates:
            self._log(f"{label}：{duplicates} 个动作已在历史里，跳过重复记录")
        if not added:
            return
        self._log(f"{label}：{len(added)} 个动作进入历史（已发送/已确认）")
        parent = None
        if batch_id:
            for index in range(self.history_tree.topLevelItemCount()):
                item = self.history_tree.topLevelItem(index)
                if item.data(0, Qt.ItemDataRole.UserRole) == f"batch:{batch_id}":
                    parent = item
                    break
            if parent is None:
                parent = QTreeWidgetItem([f"{batch_id} · 实机批次", ""])
                parent.setData(0, Qt.ItemDataRole.UserRole, f"batch:{batch_id}")
                parent.setExpanded(True)
                self.history_tree.addTopLevelItem(parent)
        for entry in added:
            action = entry["action"]
            text = (
                f"{entry['action_id']} · "
                f"{action_label(action.get('kind'))} {action.get('tile_id')}"
            )
            child = QTreeWidgetItem([text, entry.get("disposition") or ""])
            child.setData(0, Qt.ItemDataRole.UserRole, f"live:{entry['action_id']}")
            if parent is not None:
                parent.addChild(child)
            else:
                self.history_tree.addTopLevelItem(child)

    def _check_resume_repeats(self, event: dict) -> None:
        """恢复自动运行后核对：新计划不会指向已经点过的同一目标。"""
        if not self._resume_check:
            return
        self._resume_check = False
        batch = event.get("batch") or {}
        candidates = batch.get("actions") or [
            {"action_id": event.get("action_id"), "action": event.get("action") or {}}
        ]
        executed = list(self.live_by_action.values())
        repeats = duplicate_actions(candidates, executed)
        if repeats:
            self._log(
                f"恢复核对：新计划有 {len(repeats)} 个动作与已执行目标重复（{', '.join(repeats)}）；"
                "这些目标会重新点击，请先核对画面"
            )
            self.statusBar().showMessage(
                f"恢复核对发现 {len(repeats)} 个重复目标；已记录，未自动跳过"
            )
        else:
            self._log(
                f"恢复核对：新计划 {len(candidates)} 个动作与已记录 {len(executed)} 个已执行动作无重叠，"
                "不会重复点击"
            )

    def _clue_hint(self, event: dict) -> str:
        counts = (event.get("observation") or {}).get("clue_counts") or {}
        total = counts.get("total")
        return "" if total is None else f" · 绝对总雷数 {total}"

    # -- 其他 ---------------------------------------------------------

    def _log(self, text: str) -> None:
        self.log_view.appendPlainText(text)

    def _update_actions(self) -> None:
        live_ready = self.live is not None and self.live.connected
        bound = self.live is not None and self.live.bound
        busy = self._live_busy
        self.act_connect.setEnabled(not busy)
        self.act_choose.setEnabled(not busy)
        self.act_puzzle.setEnabled(not busy)
        self.bind_button.setEnabled(live_ready and not busy)
        self.rebuild_button.setEnabled(self.game_dir is not None and not busy)
        self.act_prepare.setEnabled(bound and not busy and not self.auto_running)
        self.act_step.setEnabled(bound and self.live.options.execute and not busy and not self.auto_running
                                 and self.live_plan is not None and not self.live_plan.get("batch"))
        self.act_continuous.setEnabled(bound and self.live.options.execute and (not busy or self.auto_running))
        self.act_continuous.setText("停止 F9" if self.auto_running else "自动 F9")
        for control in (self.act_prev, self.act_next, self.act_after):
            control.setVisible(self.history is not None)

    def save_screenshot_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "保存界面截图", "gui.png", "PNG (*.png)")
        if path:
            self.save_screenshot(path)

    def save_screenshot(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        pixmap = self.grab()
        pixmap.save(str(target), "PNG")
        self._log(f"已保存界面截图 {target}")
        return target

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.auto_running = False
        self._cancel_advance()
        if self._hotkey_hwnd is not None:
            ctypes.windll.user32.UnregisterHotKey(self._hotkey_hwnd, 0x544D)
            self._hotkey_hwnd = None
        if self.live is not None:
            self.live.request_stop("window-closed")
            self.live.close()
        self.runner.shutdown(1500)
        close_region_grabber()
        super().closeEvent(event)


def _frame_note(event: dict, kind: str) -> str:
    """点击后画面的来源：整批共用一张批尾帧时明确写出来。"""
    batch = event.get("batch") or {}
    size = len(batch.get("actions") or ()) or batch.get("size") or 0
    batch_id = batch.get("batch_id") or event.get("batch_id")
    if size > 1:
        return f"批尾整帧确认（{batch_id or '—'}，{size} 个动作）"
    if kind == "batch_confirm":
        return "点击后本批唯一动作的整帧"
    return "点击后本动作自己的整帧"


def _pixmap_from_frame(frame: np.ndarray, max_width: int) -> QPixmap:
    array = np.ascontiguousarray(frame)
    height, width = array.shape[:2]
    image = QImage(array.data, width, height, 3 * width, QImage.Format.Format_RGB888)
    pixmap = QPixmap.fromImage(image.copy())
    if width > max_width:
        pixmap = pixmap.scaledToWidth(max_width, Qt.TransformationMode.SmoothTransformation)
    return pixmap


__all__ = ["MainWindow"]
