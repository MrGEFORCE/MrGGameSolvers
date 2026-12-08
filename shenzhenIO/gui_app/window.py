"""PySide6 control panel for the SHENZHEN solitaire assistant."""

import argparse
from contextlib import closing
import ctypes as ct
from ctypes import wintypes
from pathlib import Path
import sys
from threading import Event

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QListWidget,
    QMainWindow, QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QSpinBox, QSplitter,
    QStyle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from cv.autoplay import EMPTY, NUMBERS, USED, ReplayTiming, StopRequested, add_replay_timing_arguments
from .play_session import REASON_LABELS, preview_deal, run_session
from storage.run_log import RunLog
from cppSolver.solver_dll import DEFAULT_DLL, ExhaustedPhase, WatchedSolver
from storage.timing_history import BUCKET_LABELS, EDGES_MS, HISTORY_PATH, History, Summary, WindowTimings


HOTKEY_ID = 0x5348
VK_F9 = 0x78
WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
FIRST_SOLUTION_LABEL = "第一解时间"
DEFAULT_FRAME_SIZE = (1430, 890)
CARDS = {"bai": "白", "fa": "发", "zh": "中", "hua": "花", USED: "已收"}
COLORS = {"r": "#aa3d38", "g": "#21735b", "b": "#28352f"}

STYLE = """
QMainWindow, QWidget#page { background: #eef3ef; color: #1c3229; }
QWidget { font-family: "Microsoft YaHei UI"; font-size: 13px; color: #1c3229; }
QWidget#panel, QLabel#status { background: #ffffff; border: 1px solid #dce7df; border-radius: 10px; }
QLabel#title { font-size: 28px; font-weight: 700; color: #18372b; }
QLabel#heading { font-size: 15px; font-weight: 700; }
QLabel#muted { color: #49665b; }
QLabel#metric { font-family: "Consolas"; font-size: 16px; font-weight: 700; color: #163e30; }
QLabel#status { padding: 8px 12px; color: #205b43; font-weight: 700; }
QPushButton { padding: 7px 16px; min-height: 22px; border: 1px solid #c3d4c9;
              border-radius: 7px; background: #ffffff; color: #214537; font-weight: 600; }
QPushButton:hover { background: #edf7f0; }
QPushButton#start { background: #21684f; border-color: #21684f; color: white; }
QPushButton#start:hover { background: #287b5d; }
QPushButton:disabled, QPushButton#start:disabled {
    background: #e7efea; border-color: #e0e8e2; color: #677e73;
}
QSpinBox { border: 1px solid #d1ded5; border-radius: 5px; padding: 3px 8px; background: white; }
QPlainTextEdit, QListWidget, QTreeWidget#solutions {
    font-family: "Consolas"; font-size: 13px; background: #f8faf8;
    color: #253e33; border: 1px solid #e3ece6; border-radius: 6px; padding: 4px;
}
QListWidget::item { height: 20px; padding: 2px 6px; }
QListWidget::item:selected { background: #cce9d9; color: #123c2a; }
QTreeWidget#solutions { alternate-background-color: #edf4ef; }
QTreeWidget#solutions::item:selected { background: #cce9d9; color: #123c2a; }
QTreeWidget#solutions QHeaderView { background: #e7f0e9; }
QTreeWidget#solutions QHeaderView::section {
    background: #e7f0e9; color: #23483b; padding: 3px 6px;
    border: 0; border-right: 1px solid #d8e5dc; border-bottom: 1px solid #d8e5dc;
}
QSplitter::handle { background: transparent; }
"""


def label(text, name=None):
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    return widget


def panel():
    widget = QWidget()
    widget.setObjectName("panel")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    return widget, layout


def display_ms(ms):
    if ms is None:
        return "—"
    return f"{ms / 1000:.2f} s" if ms >= 1000 else f"{ms:.2f} ms"


def display_memory(size):
    if not size:
        return "—"
    return f"{size / 2**30:.2f} GiB" if size >= 2**30 else f"{size / 2**20:.1f} MiB"


def display_count(count, unit=""):
    return "—" if count is None else f"{count:,}{unit}"


def metric_fields(layout, titles, columns=None):
    values = {}
    columns = columns or len(titles)
    layout.setHorizontalSpacing(13)
    layout.setVerticalSpacing(3)
    for index, title in enumerate(titles):
        row, column = divmod(index, columns)
        layout.addWidget(label(title, "muted"), row * 2, column)
        value = label("—", "metric")
        layout.addWidget(value, row * 2 + 1, column)
        layout.setColumnStretch(column, 1)
        values[title] = value
    return values


class Histogram(QWidget):
    def __init__(self):
        super().__init__()
        self.summary = Summary()
        self.setMinimumWidth(280)
        self.setFixedHeight(104)

    def show_summary(self, summary):
        self.summary = summary
        buckets = "\n".join(f"{label} ms {count} 局" for label, count in zip(BUCKET_LABELS, summary.buckets))
        self.setToolTip("首解耗时，仅统计已获胜且有首解时间的牌局。\n" + buckets)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#49665b"))
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        painter.drawText(QPointF(0, 13), "首解耗时分布 · ms")
        maximum = max(self.summary.buckets, default=0)
        painter.setFont(QFont("Consolas", 8))
        metrics = painter.fontMetrics()
        left, top, bottom = max(27.0, metrics.horizontalAdvance(str(maximum)) + 8), 22.0, 72.0
        width = self.width() - left - 14
        height = bottom - top
        painter.drawText(QRectF(0, top - 5, left - 5, 12), Qt.AlignmentFlag.AlignRight, str(maximum))
        painter.drawText(QRectF(0, bottom - 6, left - 5, 12), Qt.AlignmentFlag.AlignRight, "0")
        painter.setPen(QColor("#dce7df"))
        for y in (top, bottom):
            painter.drawLine(QPointF(left, y), QPointF(left + width, y))
        if not maximum:
            painter.setPen(QColor("#49665b"))
            painter.drawText(QRectF(left, top, width, height), Qt.AlignmentFlag.AlignCenter, "暂无样本")
        stride = width / len(self.summary.buckets)
        for i, count in enumerate(self.summary.buckets):
            if count:
                bar_height = max(1.5, height * count / maximum)
                painter.fillRect(QRectF(left + stride * i + 2, bottom - bar_height,
                                        stride - 4, bar_height), QColor("#397c63"))
        painter.setPen(QColor("#49665b"))
        ticks = [f"{bound:g}" for bound in EDGES_MS]
        stagger = max(map(metrics.horizontalAdvance, ticks)) + 3 > stride
        for i, tick_label in enumerate(ticks, 1):
            tick = left + stride * i
            y = bottom + 4 + (i - 1) % 2 * 12 if stagger else bottom + 4
            painter.drawText(QRectF(tick - 20, y, 40, 14), Qt.AlignmentFlag.AlignHCenter, tick_label)


class DealStatistics:
    def __init__(self):
        self.widget, layout = panel()
        layout.addWidget(label("本局", "heading"))
        row = QHBoxLayout()
        opening = QGridLayout()
        self.values = metric_fields(opening, (FIRST_SOLUTION_LABEL, "哈希条目", "首轮峰值内存", "首轮探索深度"))
        row.addLayout(opening, 4)
        refinement = QGridLayout()
        self.refinement = metric_fields(refinement, ("加时时间", "加时解数", "加时后哈希条目", "加时后峰值内存", "节省步数"))
        row.addLayout(refinement, 5)
        layout.addLayout(row)

    def reset(self):
        self.values[FIRST_SOLUTION_LABEL].setText("—")
        self.show_metrics({})

    def show_metrics(self, metrics):
        measured = metrics.get("workers", 0) > 0
        peak = display_memory(metrics.get("first_peak_memory_bytes") or metrics.get("peak_memory_bytes"))
        self.values["哈希条目"].setText(display_count(metrics.get("hash_entries") if measured else None))
        self.values["首轮峰值内存"].setText(peak)
        self.values["首轮探索深度"].setText(display_count(metrics.get("max_depth") if measured else None, " 步"))
        extra = metrics if metrics.get("refinement_ms") is not None else {}
        self.refinement["加时时间"].setText(display_ms(extra.get("refinement_ms")))
        self.refinement["加时解数"].setText(display_count(extra.get("refinement_solutions")))
        self.refinement["加时后哈希条目"].setText(display_count(extra.get("refinement_hash_entries")))
        self.refinement["加时后峰值内存"].setText(display_memory(extra.get("refinement_peak_memory_bytes")))
        self.refinement["节省步数"].setText(display_count(extra.get("saved_moves"), " 步"))
        budget = display_memory(metrics.get("memory_budget_bytes"))
        workers = metrics.get("workers", 0) or "—"
        self.widget.setToolTip(
            f"内存预算 {budget}，首轮搜索线程 {workers}。各阶段显示结束时的进程峰值提交内存。"
            "加时解数统计刷新最短路线的完整解。加时哈希条目统计共享表里的牌面。"
        )


class StatisticsRow:
    def __init__(self, title):
        self.widget, layout = panel()
        header = QHBoxLayout()
        header.addWidget(label(title, "heading"))
        header.addStretch()
        self.sample_label = label("0 个样本", "muted")
        header.addWidget(self.sample_label)
        row = QHBoxLayout()
        stats = QVBoxLayout()
        stats.addLayout(header)
        fields = QGridLayout()
        self.values = metric_fields(fields, ("Mean", "Median", "Min", "Max"), columns=2)
        stats.addLayout(fields)
        row.addLayout(stats, 1)
        self.histogram = Histogram()
        row.addWidget(self.histogram, 1)
        layout.addLayout(row)

    def show_summary(self, summary):
        self.sample_label.setText(f"{summary.count:,} 个样本")
        for key, value in zip(("Mean", "Median", "Min", "Max"),
                              (summary.mean, summary.median, summary.minimum, summary.maximum)):
            self.values[key].setText(display_ms(value))
        self.histogram.show_summary(summary)


class SolutionList(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("solutions")
        self.setHeaderLabels(("阶段 / 步数", "累计哈希条目", "峰值内存", "累计耗时", "阶段耗时"))
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(True)
        self.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.setToolTip("第 1 行显示可解性判别结果，第 2 行显示预算内求得的最优解（或超时兜底解）。"
                        "哈希累计两阶段，内存为截至该阶段的进程峰值，耗时从本次求解开始计算。")

    def add_result(self, solutions, exhausted_phase):
        if self.topLevelItemCount() and (solutions or exhausted_phase):
            self.add_note("重新求解剩余牌面")
        if not solutions:
            if exhausted_phase == ExhaustedPhase.FIRST:
                self.add_note("判别器：无解（搜索空间已穷尽）", color="#9e3a2b", bold=True)
            return

        judge = solutions[0]
        judge_row = QTreeWidgetItem((
            "判别器：有解",
            display_count(judge.hash_entries),
            display_memory(judge.peak_memory_bytes),
            display_ms(judge.elapsed_ms),
            "—",
        ))
        self._style_row(
            judge_row,
            fg="#36594c",
            tooltip=f"可解性判定通过（顺手保留兜底上界 {display_count(judge.steps)} 步）",
        )
        self.addTopLevelItem(judge_row)

        best = solutions[-1]
        if exhausted_phase == ExhaustedPhase.REFINEMENT:
            delta = (
                "已达下界"
                if len(solutions) == 1
                else f"+{best.elapsed_ms - judge.elapsed_ms:.2f} ms"
            )
            opt_row = QTreeWidgetItem((
                f"{display_count(best.steps)} 步 ★ 最优",
                display_count(best.hash_entries),
                display_memory(best.peak_memory_bytes),
                display_ms(best.elapsed_ms),
                delta,
            ))
            self._style_row(
                opt_row,
                bg="#d4f2e2",
                fg="#0f5132",
                bold=True,
                tooltip="已在预算内穷尽证明为全局最优解",
            )
            self.addTopLevelItem(opt_row)
        else:
            delta = (
                "预算内未证最优"
                if len(solutions) == 1
                else f"+{best.elapsed_ms - judge.elapsed_ms:.2f} ms"
            )
            fallback_row = QTreeWidgetItem((
                f"{display_count(best.steps)} 步（兜底解）",
                display_count(best.hash_entries),
                display_memory(best.peak_memory_bytes),
                display_ms(best.elapsed_ms),
                delta,
            ))
            self._style_row(
                fallback_row,
                bg="#fdf3e3",
                fg="#8a4b16",
                bold=True,
                tooltip="预算内尚未完成最优性证明，暂使用当前最短合法路线执行",
            )
            self.addTopLevelItem(fallback_row)

    def _style_row(self, row, *, bg=None, fg=None, bold=False, tooltip=None):
        bg_brush = QBrush(QColor(bg)) if bg else None
        fg_brush = QBrush(QColor(fg)) if fg else None
        font = QFont(self.font())
        if bold:
            font.setBold(True)
        for col in range(self.columnCount()):
            if bg_brush is not None:
                row.setBackground(col, bg_brush)
            if fg_brush is not None:
                row.setForeground(col, fg_brush)
            if bold:
                row.setFont(col, font)
            if tooltip:
                row.setToolTip(col, tooltip)

    def add_note(self, text, *, color=None, bold=False):
        item = QTreeWidgetItem((text,))
        if color:
            item.setForeground(0, QBrush(QColor(color)))
        if bold:
            font = QFont(self.font())
            font.setBold(True)
            item.setFont(0, font)
        self.addTopLevelItem(item)
        item.setFirstColumnSpanned(True)


class BoardView(QWidget):
    CARD_MAX_HEIGHT = 70
    MIN_ROW_SPACING = 22

    def __init__(self):
        super().__init__()
        self.board = None
        self.setMinimumSize(310, 240)

    def show_board(self, board):
        self.board = board
        rows = max(map(len, board.columns), default=0) if board is not None else 0
        height = 56 + 2 * self.CARD_MAX_HEIGHT + max(0, rows - 1) * self.MIN_ROW_SPACING
        self.setMinimumHeight(max(240, height))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e5eee8"))
        painter.drawRoundedRect(area, 9, 9)
        if self.board is None:
            painter.setPen(QColor("#47645a"))
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, "开始后显示识别到的牌面")
            return

        span = (area.width() - 24) / 8
        card_width = min(span - 5, 62)
        card_height = min(card_width * 1.25, self.CARD_MAX_HEIGHT)
        column_top = 42 + card_height
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        painter.setPen(QColor("#426355"))
        painter.drawText(QPointF(13, 17), "暂存格")
        painter.drawText(QPointF(13 + span * 5, 17), "完成区")

        def draw_card(column, top, card):
            box = QRectF(13 + column * span, top, card_width, card_height)
            locked = card == USED
            border = QPen(QColor("#b6cbbf" if card == EMPTY else "#bfcec4"))
            if card == EMPTY:
                border.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(border)
            painter.setBrush(QColor("#e5eee8" if card == EMPTY else "#cde3d6" if locked else "#fffefa"))
            painter.drawRoundedRect(box, 6, 6)
            if card != EMPTY:
                text = CARDS.get(card, card)
                color = COLORS.get(card[0], {"中": "#aa3d38", "发": "#21735b"}.get(text, "#314e41"))
                painter.setPen(QColor(color))
                painter.setFont(QFont("Consolas" if card in NUMBERS else "Microsoft YaHei UI", 11))
                painter.drawText(box.adjusted(7, 3, -2, 0),
                                 Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft, text)

        for i, card in enumerate(self.board.free):
            draw_card(i, 24, card)
        remaining = set(self.board.cards())
        for i, suit in enumerate("rgb", 5):
            rank = next((n - 1 for n in range(1, 10) if f"{suit}{n}" in remaining), 9)
            draw_card(i, 24, f"{suit}{rank}" if rank else EMPTY)

        tallest = max(map(len, self.board.columns))
        offset = min(25.0, max(self.MIN_ROW_SPACING,
                              (area.height() - column_top - card_height - 12) / max(1, tallest - 1)))
        for i, column in enumerate(self.board.columns):
            for j, card in enumerate(column or (EMPTY,)):
                draw_card(i, column_top + j * offset, card)


class Worker(QThread):
    notice = Signal(str, object)

    def __init__(self, dll, count, parent, history_path, resume, preview=False, *, replay_timing=ReplayTiming()):
        super().__init__(parent)
        self.dll, self.count = dll, count
        self.history_path = history_path
        self.resume = resume
        self.preview = preview
        self.replay_timing = replay_timing
        self.stop = Event()

    def run(self):
        journal = None
        history = None
        try:
            journal = RunLog(on_relocate=lambda path: self.notice.emit("log", str(path)))
            if not self.preview:
                try:
                    history = History(self.history_path)
                except Exception as exc:
                    self.notice.emit("history_error", str(exc))

            def publish(kind, value):
                nonlocal history
                if kind == "record" and history is not None:
                    try:
                        history.record(value)
                        self.notice.emit("history", history.summary())
                    except Exception as exc:
                        self.notice.emit("history_error", str(exc))
                        journal.event("history_error", message=str(exc))
                        history.close()
                        history = None
                elif kind != "record":
                    self.notice.emit(kind, value)

            solver = WatchedSolver(self.dll)
            if self.preview:
                preview_deal(solver, self.stop, publish, journal)
            else:
                run_session(solver, self.count, self.stop, publish, journal, self.resume,
                            replay_timing=self.replay_timing)
        except StopRequested:
            self.notice.emit("end", "已停止")
        except Exception as exc:
            if journal is not None:
                try:
                    journal.event("session_error", message=str(exc))
                except OSError:
                    pass
            self.notice.emit("end" if self.stop.is_set() else "error",
                             "已停止" if self.stop.is_set() else str(exc))
        else:
            if not self.preview:
                self.notice.emit("end", "本次运行结束")
        finally:
            if history is not None:
                history.close()


class HistoryLoader(QThread):
    notice = Signal(str, object)

    def __init__(self, path, parent):
        super().__init__(parent)
        self.path = path

    def run(self):
        try:
            with closing(History(self.path)) as history:
                history.import_logs(self.path.parent / "logs")
                self.notice.emit("history", history.summary())
        except Exception as exc:
            self.notice.emit("history_error", str(exc))


class Window(QMainWindow):
    def __init__(self, dll, history_path=HISTORY_PATH, *, replay_timing=ReplayTiming()):
        super().__init__()
        self.dll = dll
        self.history_path = history_path
        self.replay_timing = replay_timing
        self.worker = None
        self.resume = None
        self.log_path = None
        self.hotkey_registered = False
        self.close_pending = False
        self.timings = WindowTimings()
        self.wins = self.skips = self.interruptions = self.unsolved = 0
        self.setWindowTitle("深圳纸牌助手")
        self.setMinimumSize(1260, 640)
        available = self.screen().availableGeometry()
        self.resize(min(DEFAULT_FRAME_SIZE[0], available.width()), min(DEFAULT_FRAME_SIZE[1], available.height()))
        self.setStyleSheet(STYLE)

        page = QWidget()
        page.setObjectName("page")
        self.setCentralWidget(page)
        root = QVBoxLayout(page)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(11)

        header = QHBoxLayout()
        header.addWidget(label("深圳纸牌助手", "title"))
        header.addStretch()
        self.status = label("待机", "status")
        header.addWidget(self.status)
        root.addLayout(header)

        controls, controls_layout = panel()
        row = QHBoxLayout()
        row.setSpacing(13)
        self.fixed = QRadioButton("固定局数")
        self.count = QSpinBox()
        self.count.setRange(1, 99999)
        self.count.setValue(1)
        self.count.setFixedWidth(85)
        self.endless = QRadioButton("无尽模式")
        self.endless.setChecked(True)
        self.fixed.toggled.connect(self.update_count)
        self.update_count()
        self.start = QPushButton("开始")
        self.start.setObjectName("start")
        self.start.clicked.connect(self.start_session)
        self.preview = QPushButton("仅判有解")
        self.preview.clicked.connect(lambda: self.start_session(preview=True))
        self.stop_button = QPushButton("停止")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_session)
        for widget in (self.fixed, self.count, self.endless):
            row.addWidget(widget)
        row.addStretch()
        row.addWidget(self.preview)
        row.addWidget(self.start)
        row.addWidget(self.stop_button)
        controls_layout.addLayout(row)
        root.addWidget(controls)

        self.deal_stats = DealStatistics()
        root.addWidget(self.deal_stats.widget)
        self.session_stats = StatisticsRow("本次打开")
        self.history_stats = StatisticsRow("历史")
        summaries = QHBoxLayout()
        summaries.setSpacing(11)
        for statistics in (self.session_stats, self.history_stats):
            statistics.sample_label.setToolTip("使用每局首次求解耗时。样本包括获胜和穷尽搜索的牌局。")
            summaries.addWidget(statistics.widget, 1)
        self.history_stats.sample_label.setText("正在读取历史…")
        root.addLayout(summaries)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        model, model_layout = panel()
        model_layout.addWidget(label("当前牌面", "heading"))
        self.board_view = BoardView()
        self.board_scroll = QScrollArea()
        self.board_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.board_scroll.viewport().setStyleSheet("background: #ffffff;")
        self.board_scroll.setWidgetResizable(True)
        self.board_scroll.setMinimumHeight(200)
        self.board_scroll.setWidget(self.board_view)
        model_layout.addWidget(self.board_scroll, 1)
        split.addWidget(model)

        recognize_panel, recognize_layout = panel()
        recognize_panel.setMinimumWidth(240)
        recognize_layout.addWidget(label("识别结果", "heading"))
        self.recognition = QPlainTextEdit()
        self.recognition.setReadOnly(True)
        self.recognition.setMinimumHeight(54)
        self.recognition.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.recognition.setPlaceholderText("开始后显示本局的 input.txt 文本")
        recognize_layout.addWidget(self.recognition, 1)
        recognize_layout.addWidget(label("求解结果", "heading"))
        self.solutions = SolutionList()
        self.solutions.setMinimumHeight(100)
        recognize_layout.addWidget(self.solutions, 2)
        split.addWidget(recognize_panel)

        plan_panel, plan_layout = panel()
        plan_layout.addWidget(label("操作顺序", "heading"))
        self.actions = QListWidget()
        self.actions.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.actions.setMinimumHeight(90)
        self.actions.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        plan_layout.addWidget(self.actions, 1)
        split.addWidget(plan_panel)
        root.addWidget(split, 1)
        self.actions.ensurePolished()
        actions_font = QFontMetrics(self.actions.font())
        scrollbar_width = self.actions.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        actions_width = actions_font.horizontalAdvance("move col0 -> col0 x40") + scrollbar_width + 56
        plan_panel.setFixedWidth(actions_width)
        split.setSizes([620, 520, actions_width])

        footer = QHBoxLayout()
        self.round_status = label("已结束 0 局", "muted")
        self.note = label("开始后切回游戏。每局求解上限 20 秒，首解统计仅计入胜局。", "muted")
        self.note.setWordWrap(True)
        self.note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.logs = QPushButton("打开日志")
        self.logs.setEnabled(False)
        self.logs.clicked.connect(self.open_logs)
        footer.addWidget(self.round_status)
        footer.addWidget(self.note, 1)
        footer.addWidget(self.logs)
        root.addLayout(footer)
        self.history_loader = HistoryLoader(self.history_path, self)
        self.history_loader.notice.connect(self.on_notice)
        self.history_loader.finished.connect(self.on_history_loaded)
        self.start.setEnabled(False)
        self.preview.setEnabled(False)
        self.hotkey_registered = bool(ct.windll.user32.RegisterHotKey(
            wintypes.HWND(int(self.winId())), HOTKEY_ID, MOD_NOREPEAT, VK_F9
        ))
        if self.hotkey_registered:
            self.start.setText("开始 · F9")
            self.stop_button.setText("停止 · F9")
        else:
            self.note.setText("无法注册 F9，可以使用开始和停止按钮。")
        self.history_loader.start()

    def update_count(self):
        self.count.setEnabled(self.fixed.isChecked() and self.worker is None)

    def fit_default_frame(self):
        available = self.screen().availableGeometry().size()
        frame = self.frameGeometry().size() - self.size()
        self.resize(min(DEFAULT_FRAME_SIZE[0], available.width()) - frame.width(),
                    min(DEFAULT_FRAME_SIZE[1], available.height()) - frame.height())

    def start_session(self, preview=False):
        if self.close_pending or self.worker is not None or self.history_loader is not None:
            return
        if not self.dll.is_file():
            self.on_notice("error", f"找不到 {self.dll.name}，请先编译 CMake 项目。")
            return
        note = "切回游戏读取当前牌面。" if preview else "游戏需保持前台。"
        if self.hotkey_registered:
            note += "按 F9 停止。"
        self.note.setText(note)
        self.deal_stats.reset()
        self.recognition.clear()
        self.actions.clear()
        self.solutions.clear()
        self.board_view.show_board(None)
        self.status.setText("正在连接游戏")
        count = self.count.value() if self.fixed.isChecked() else None
        self.worker = Worker(self.dll, count, self, self.history_path, self.resume, preview,
                             replay_timing=self.replay_timing)
        if not preview:
            self.resume = None
        self.worker.notice.connect(self.on_notice)
        self.worker.finished.connect(self.on_finished)
        self.start.setEnabled(False)
        self.preview.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.logs.setEnabled(False)
        self.fixed.setEnabled(False)
        self.endless.setEnabled(False)
        self.update_count()
        self.worker.start()

    def stop_session(self):
        if self.worker is not None and not self.worker.stop.is_set():
            self.worker.stop.set()
            self.status.setText("正在停止")
            self.stop_button.setEnabled(False)

    def open_logs(self):
        if self.log_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.log_path))

    def on_notice(self, kind, payload):
        if kind in ("phase", "end"):
            self.status.setText(payload)
            if kind == "end":
                self.note.setText("已结束本次运行。")
        elif kind == "error":
            self.status.setText("已中止")
            self.note.setText(payload)
        elif kind == "history":
            self.history_stats.show_summary(payload)
        elif kind == "resume":
            self.resume = payload
        elif kind == "history_error":
            self.history_stats.sample_label.setText("历史数据库暂不可用")
            self.history_stats.sample_label.setToolTip(payload)
        elif kind == "log":
            self.log_path = payload
            self.logs.setToolTip(payload)
        elif kind == "recovery":
            self.status.setText("正在恢复")
            self.note.setText(payload)
        elif kind == "retry":
            number, attempt, limit = payload
            self.status.setText("正在重读牌面")
            self.note.setText(f"第 {number} 局重试 {attempt}/{limit}，已保存失败现场。")
        elif kind == "failure":
            number, reason, _ = payload
            self.note.setText(f"第 {number} 局已留证。{reason}")
        elif kind in ("deal", "preview_board"):
            if kind == "deal":
                number, board = payload
                self.round_status.setText(f"第 {number} 局 · 胜 {self.wins} · 无解 {self.unsolved}")
            else:
                board = payload
            self.recognition.setPlainText(board.solver_input())
            self.board_view.show_board(board)
            self.actions.clear()
            self.solutions.clear()
            self.deal_stats.reset()
        elif kind == "plan":
            self.actions.clear()
            self.actions.addItems(payload)
        elif kind == "time":
            self.deal_stats.values[FIRST_SOLUTION_LABEL].setText(display_ms(payload))
        elif kind == "metrics":
            self.deal_stats.show_metrics(payload)
        elif kind == "solutions":
            self.solutions.add_result(*payload)
        elif kind == "preview_outcome":
            status, message = payload
            self.status.setText(status)
            self.note.setText(message)
        elif kind == "step":
            self.status.setText(f"正在执行第 {payload} 步")
            action = self.actions.item(payload)
            if action is not None:
                self.actions.setCurrentItem(action)
                self.actions.scrollToItem(action, QAbstractItemView.ScrollHint.PositionAtCenter)
        elif kind == "board":
            self.board_view.show_board(payload)
        elif kind == "outcome":
            outcome, elapsed, reason = payload
            self.wins += outcome == "won"
            self.interruptions += outcome == "interrupted"
            self.unsolved += outcome == "no_solution"
            self.skips += outcome == "error"
            self.round_status.setText(
                f"胜 {self.wins} · 无解 {self.unsolved} · 异常 {self.skips} · 中断 {self.interruptions}"
            )
            value = {"error": "异常", "interrupted": "中断", "no_solution": "无解"}.get(outcome, display_ms(elapsed))
            self.deal_stats.values[FIRST_SOLUTION_LABEL].setText(value)
            if elapsed is not None and outcome == "won":
                self.timings.add(elapsed)
                self.session_stats.show_summary(self.timings.summary())
            if outcome == "won":
                self.note.setText("本局已获胜。")
            elif outcome == "no_solution":
                self.note.setText(f"本局记为无解。{REASON_LABELS.get(reason, '')}。")

    def on_finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.start.setEnabled(self.history_loader is None)
        self.preview.setEnabled(self.history_loader is None)
        self.stop_button.setEnabled(False)
        self.logs.setEnabled(self.log_path is not None)
        self.fixed.setEnabled(True)
        self.endless.setEnabled(True)
        self.update_count()
        if self.close_pending and self.history_loader is None:
            self.close()

    def on_history_loaded(self):
        loader, self.history_loader = self.history_loader, None
        loader.deleteLater()
        self.start.setEnabled(self.worker is None and not self.close_pending)
        self.preview.setEnabled(self.worker is None and not self.close_pending)
        if self.close_pending and self.worker is None:
            self.close()

    def nativeEvent(self, event_type, message):
        if self.hotkey_registered and bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                if self.worker is None:
                    self.start_session()
                else:
                    self.stop_session()
                return True, 0
        return super().nativeEvent(event_type, message)

    def closeEvent(self, event):
        if self.worker is None and self.history_loader is None:
            if self.hotkey_registered:
                ct.windll.user32.UnregisterHotKey(wintypes.HWND(int(self.winId())), HOTKEY_ID)
                self.hotkey_registered = False
            event.accept()
        else:
            self.close_pending = True
            self.stop_session()
            event.ignore()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dll", type=Path, default=DEFAULT_DLL)
    add_replay_timing_arguments(parser)
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    window = Window(args.dll.resolve(), replay_timing=ReplayTiming(
        min_release_gap_ms=args.min_release_gap_ms, confirm_stable_ms=args.confirm_stable_ms,
    ))
    window.show()
    window.fit_default_frame()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
