"""用 ``pos_det`` 的真实多边形与线索位置绘制的棋盘场景。

只读取已经确认的视图模型（:mod:`tametsi.gui.model`）：格子状态、目标格、依据高亮都由
外部传入，场景本身不做推理，也不接触屏幕像素。

图层（由低到高）：格子底色 → 邻域参考（默认隐藏）→ 推理范围 → 数字/旗标 → 线索标签 →
高亮描边 → 目标格框。选择某条依据时只突出「提供数字的格子、边缘线索 / 颜色计数、真正
参与推理的格子」；仅供浏览的邻域默认收起。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
)

from ..live.hud import group_color
from .model import (
    SCENE_HEIGHT,
    SCENE_WIDTH,
    TILE_BLANK,
    TILE_FLAGGED,
    TILE_OPENED,
    TILE_UNKNOWN,
    BoardLayout,
    ClueLabel,
    Highlight,
    TileView,
)

BACKGROUND = QColor("#0f1218")
TILE_UNKNOWN_FILL = QColor("#262b36")
TILE_UNKNOWN_LINE = QColor("#454e61")
TILE_OPENED_FILL = QColor("#dfe3ec")
TILE_OPENED_LINE = QColor("#aab2c2")
TILE_BLANK_FILL = QColor("#eef1f6")
TILE_FLAGGED_FILL = QColor("#452229")
TILE_FLAGGED_LINE = QColor("#e05263")
TEXT_DARK = QColor("#1b2030")
TEXT_LIGHT = QColor("#e7ecf5")
TEXT_DIM = QColor("#93a0b8")

TARGET_LINE = QColor("#ffb300")
SAFE_LINE = QColor("#36df88")
MINE_LINE = QColor("#ff505c")
NUMBER_LINE = QColor("#22d3ee")
PREMISE_LINE = QColor("#facc15")
INFERENCE_FILL = QColor(86, 156, 255, 70)
INFERENCE_LINE = QColor("#639fff")
REFERENCE_LINE = QColor("#8b98ad")
EDGE_CLUE_LINE = QColor("#f472b6")
EDGE_CLUE_FILL = QColor(244, 114, 182, 44)
LINE_NUMBER = QColor("#ffe64d")


def _font(size: float, *, bold: bool = False) -> QFont:
    font = QFont("Microsoft YaHei UI")
    font.setPointSizeF(float(size))
    font.setBold(bold)
    return font


def _polygon(points) -> QPolygonF:
    return QPolygonF([QPointF(x, y) for x, y in points])


@dataclass
class _TileVisual:
    item: QGraphicsPolygonItem
    number: QGraphicsSimpleTextItem | None
    mark: QGraphicsSimpleTextItem | None
    label_id: QGraphicsSimpleTextItem | None


class BoardScene(QGraphicsScene):
    """静态棋盘 + 可变高亮；示意图层的所有元素都按格子 / 线索 ID 索引。"""

    tileClicked = Signal(str)

    def __init__(self, layout: BoardLayout, labels: dict[str, ClueLabel], parent=None) -> None:
        super().__init__(parent)
        self.layout = layout
        self.labels = labels
        self.setSceneRect(QRectF(0, 0, SCENE_WIDTH, SCENE_HEIGHT))
        self.setBackgroundBrush(QBrush(BACKGROUND))
        self._tiles: dict[str, _TileVisual] = {}
        self._overlays: list[QGraphicsItem] = []
        self._reference: list[QGraphicsItem] = []
        self._clue_items: dict[str, QGraphicsSimpleTextItem] = {}
        self.hud_colors: dict[str, tuple[int, int, int]] = {}
        self.hud_counts: dict[str, int] = {}
        self._build_tiles()

    # -- 构建 ---------------------------------------------------------

    def _build_tiles(self) -> None:
        for tile_id, polygon in self.layout.polygons.items():
            item = QGraphicsPolygonItem(_polygon(polygon))
            item.setPen(QPen(TILE_UNKNOWN_LINE, 0.8))
            item.setBrush(QBrush(TILE_UNKNOWN_FILL))
            item.setData(0, tile_id)
            self.addItem(item)
            center = self.layout.centers[tile_id]
            number = QGraphicsSimpleTextItem("")
            number.setFont(_font(13, bold=True))
            number.setBrush(QBrush(TEXT_DARK))
            number.setPos(center[0], center[1])
            number.setVisible(False)
            self.addItem(number)
            mark = QGraphicsSimpleTextItem("")
            mark.setFont(_font(11, bold=True))
            mark.setBrush(QBrush(QColor("#ff8a9a")))
            mark.setVisible(False)
            self.addItem(mark)
            label_id = QGraphicsSimpleTextItem(tile_id)
            label_id.setFont(_font(8))
            label_id.setBrush(QBrush(TEXT_DIM))
            label_id.setVisible(False)
            self.addItem(label_id)
            self._tiles[tile_id] = _TileVisual(item, number, mark, label_id)
        for key, clue in self.labels.items():
            item = QGraphicsSimpleTextItem("")
            item.setFont(_font(11 if clue.kind == "line" else 16, bold=True))
            item.setBrush(QBrush(TEXT_LIGHT))
            item.setPos(clue.point[0], clue.point[1])
            self.addItem(item)
            self._clue_items[key] = item

    # -- 刷新 ---------------------------------------------------------

    def _clear_overlays(self) -> None:
        for item in self._overlays:
            self.removeItem(item)
        self._overlays.clear()
        for item in self._reference:
            self.removeItem(item)
        self._reference.clear()

    def show_tile_ids(self, visible: bool) -> None:
        for visual in self._tiles.values():
            if visual.label_id is not None:
                visual.label_id.setVisible(visible)

    def apply(
        self,
        tiles: dict[str, TileView],
        *,
        highlight: Highlight | None = None,
        clue_counts: dict[str, int] | None = None,
        show_reference: bool = False,
    ) -> None:
        """把一份观察与一组高亮画到棋盘上。"""
        self._clear_overlays()
        highlight = highlight or Highlight()
        self._apply_tiles(tiles)
        self._apply_clues(clue_counts or {}, highlight, tiles)
        self._draw_reference(highlight, show_reference)
        self._draw_inference(highlight)
        self._draw_premises(highlight)
        self._draw_numbers(highlight)
        self._draw_edge_clues(highlight)
        self._draw_targets(highlight)

    def _apply_tiles(self, tiles: dict[str, TileView]) -> None:
        for tile_id, visual in self._tiles.items():
            view = tiles.get(tile_id)
            state = TILE_UNKNOWN if view is None else view.state
            if state == TILE_OPENED:
                visual.item.setBrush(QBrush(TILE_OPENED_FILL))
                visual.item.setPen(QPen(TILE_OPENED_LINE, 0.8))
            elif state == TILE_BLANK:
                visual.item.setBrush(QBrush(TILE_BLANK_FILL))
                visual.item.setPen(QPen(TILE_OPENED_LINE, 0.8))
            elif state == TILE_FLAGGED:
                visual.item.setBrush(QBrush(TILE_FLAGGED_FILL))
                visual.item.setPen(QPen(TILE_FLAGGED_LINE, 1.6))
            else:
                visual.item.setBrush(QBrush(TILE_UNKNOWN_FILL))
                visual.item.setPen(QPen(TILE_UNKNOWN_LINE, 0.8))
            center = self.layout.centers[tile_id]
            text = "" if view is None else view.label
            if visual.number is not None:
                visual.number.setText("" if state == TILE_FLAGGED else text)
                visual.number.setBrush(
                    QBrush(TEXT_LIGHT if state == TILE_FLAGGED else TEXT_DARK)
                )
                self._center_text(visual.number, center)
                visual.number.setVisible(bool(text) and state != TILE_FLAGGED)
            if visual.mark is not None:
                visual.mark.setText("旗" if state == TILE_FLAGGED else "")
                self._center_text(visual.mark, center)
                visual.mark.setVisible(state == TILE_FLAGGED)
            if visual.label_id is not None:
                visual.label_id.setPos(center[0] - 10, center[1] + 12)

    @staticmethod
    def _center_text(item: QGraphicsSimpleTextItem, center) -> None:
        rect = item.boundingRect()
        item.setPos(center[0] - rect.width() / 2.0, center[1] - rect.height() / 2.0)

    def _apply_clues(self, counts: dict[str, int], highlight: Highlight, tiles) -> None:
        for key, item in self._clue_items.items():
            clue = self.labels[key]
            used = key in highlight.clue_keys
            value = counts.get(key)
            if clue.kind == "line":
                item.setText("" if value is None else str(value))
                item.setVisible(value is not None)
                item.setBrush(QBrush(QColor("#ffffff") if used else LINE_NUMBER))
                item.setTransformOriginPoint(item.boundingRect().center())
                item.setRotation(clue.rotation_deg)
                self._center_text(item, clue.point)
                continue
            scope = tiles if clue.kind == "total" else clue.covered
            flags = sum(t in tiles and tiles[t].state == TILE_FLAGGED for t in scope)
            rgb = self.hud_colors.get(key) or group_color(clue.color or "")
            if clue.kind == "total":
                rgb = (255, 255, 255)
            item.setBrush(QBrush(QColor(*rgb) if rgb else TEXT_LIGHT))
            remaining = self.hud_counts.get(key, None if value is None else value - flags)
            item.setText("?" if remaining is None else str(remaining))
            self._center_text(item, clue.point)

    def _outline(self, tile_id: str, color: QColor, width: float) -> QGraphicsPolygonItem | None:
        polygon = self.layout.polygons.get(tile_id)
        if polygon is None:
            return None
        item = QGraphicsPolygonItem(_polygon(polygon))
        pen = QPen(color, width)
        pen.setCosmetic(False)
        item.setPen(pen)
        item.setBrush(QBrush(Qt.BrushStyle.NoBrush))
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.addItem(item)
        self._overlays.append(item)
        return item

    def _fill(self, tile_id: str, color: QColor) -> None:
        polygon = self.layout.polygons.get(tile_id)
        if polygon is None:
            return
        item = QGraphicsPolygonItem(_polygon(polygon))
        item.setPen(QPen(Qt.PenStyle.NoPen))
        item.setBrush(QBrush(color))
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.addItem(item)
        self._overlays.append(item)

    def _draw_reference(self, highlight: Highlight, visible: bool) -> None:
        if not visible:
            return
        for tile_id in sorted(highlight.reference):
            polygon = self.layout.polygons.get(tile_id)
            if polygon is None:
                continue
            item = QGraphicsPolygonItem(_polygon(polygon))
            pen = QPen(REFERENCE_LINE, 2.2, Qt.PenStyle.DashLine)
            item.setPen(pen)
            item.setBrush(QBrush(QColor(148, 163, 184, 26)))
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self.addItem(item)
            self._reference.append(item)

    def _draw_inference(self, highlight: Highlight) -> None:
        for tile_id in sorted(highlight.inference):
            self._fill(tile_id, INFERENCE_FILL)
            self._outline(tile_id, INFERENCE_LINE, 3.0)

    def _draw_premises(self, highlight: Highlight) -> None:
        for tile_id in sorted(highlight.premises):
            self._outline(tile_id, PREMISE_LINE, 3.8)

    def _draw_numbers(self, highlight: Highlight) -> None:
        for tile_id, _value in highlight.number_tiles:
            if tile_id is None:
                continue
            self._outline(tile_id, NUMBER_LINE, 4.2)

    def _draw_edge_clues(self, highlight: Highlight) -> None:
        for key in highlight.clue_keys:
            clue = self.labels.get(key)
            if clue is None:
                continue
            item = self._clue_items[key]
            if item.isVisible():
                bounds = item.sceneBoundingRect()
                rect = QGraphicsRectItem(bounds.adjusted(-4, -3, 4, 3))
                rect.setPen(QPen(EDGE_CLUE_LINE, 3.0))
                rect.setBrush(QBrush(EDGE_CLUE_FILL))
                rect.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                self.addItem(rect)
                self._overlays.append(rect)
            if clue.covered:
                for tile in clue.covered:
                    self._outline(tile, EDGE_CLUE_LINE, 3.0)

    def _draw_targets(self, highlight: Highlight) -> None:
        targets = dict(highlight.round_targets)
        if highlight.target:
            targets.setdefault(highlight.target, highlight.target_state)
        for tile_id, state in targets.items():
            color = {"safe": SAFE_LINE, "mine": MINE_LINE}.get(state, TARGET_LINE)
            outline = self._outline(tile_id, color, 4.0 if tile_id == highlight.target else 2.5)
            if outline is not None:
                tint = QColor(color)
                tint.setAlpha(58)
                outline.setBrush(QBrush(tint))


class BoardView(QGraphicsView):
    """带缩放的棋盘视图；点击格子发出 ``tileClicked``。"""

    tileClicked = Signal(str)

    def __init__(self, scene: BoardScene, parent=None) -> None:
        super().__init__(scene, parent)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QBrush(BACKGROUND))
        self.setFrameShape(QFrame.Shape.NoFrame)
        scene.tileClicked.connect(self.tileClicked)
        self._fit_pending = True

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._fit_pending = False

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if self._fit_pending:
            self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
            self._fit_pending = False

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        scene_point = self.mapToScene(event.position().toPoint())
        for item in self.scene().items(scene_point):
            tile_id = item.data(0)
            if tile_id:
                self.tileClicked.emit(str(tile_id))
                break
        super().mousePressEvent(event)


__all__ = ["BoardScene", "BoardView"]
