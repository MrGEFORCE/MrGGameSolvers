"""棋盘几何：真实多边形 + 点命中查询。

不依赖雷位、线索或任何游戏状态，只使用格子的 ``board_polygon``。
"""

from __future__ import annotations

import math
from typing import Iterable, Protocol, Sequence

Point = tuple[float, float]
Bounds = tuple[float, float, float, float]  # min_x, min_y, max_x, max_y


class PolygonTile(Protocol):
    id: str
    board_polygon: tuple[Point, ...]


def polygon_bounds(points: Sequence[Point]) -> Bounds:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _on_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> bool:
    """点是否落在线段上（含端点），容差随线段长度缩放。"""
    dx = bx - ax
    dy = by - ay
    cross = (px - ax) * dy - (py - ay) * dx
    tolerance = 1e-9 * max(1.0, math.hypot(dx, dy))
    if abs(cross) > tolerance:
        return False
    return min(ax, bx) - tolerance <= px <= max(ax, bx) + tolerance and min(ay, by) - tolerance <= py <= max(ay, by) + tolerance


def point_in_polygon(x: float, y: float, polygon: Sequence[Point]) -> bool:
    """奇偶规则判断点是否在多边形内；边界视为命中。

    网格共用边算作命中（先遍历到的格子优先），真正的格间空隙返回 ``False``。
    """
    inside = False
    count = len(polygon)
    for index in range(count):
        ax, ay = polygon[index]
        bx, by = polygon[(index + 1) % count]
        if _on_segment(x, y, ax, ay, bx, by):
            return True
        if (ay > y) != (by > y):
            intersection_x = ax + (y - ay) * (bx - ax) / (by - ay)
            if x < intersection_x:
                inside = not inside
    return inside


class BoardGeometry:
    """一组格子的几何索引。"""

    def __init__(self, tiles: Iterable[PolygonTile]):
        self._tiles = tuple(tiles)
        self._polygons: dict[str, tuple[Point, ...]] = {}
        self._bounds: dict[str, Bounds] = {}
        for tile in self._tiles:
            self._polygons[tile.id] = tile.board_polygon
            self._bounds[tile.id] = polygon_bounds(tile.board_polygon)
        if not self._bounds:
            raise ValueError("BoardGeometry 需要至少一个格子")
        boxes = tuple(self._bounds.values())
        self.bounds: Bounds = (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )

    @property
    def tiles(self) -> tuple[PolygonTile, ...]:
        return self._tiles

    def polygon(self, tile_id: str) -> tuple[Point, ...]:
        return self._polygons[tile_id]

    def contains(self, tile_id: str, x: float, y: float) -> bool:
        box = self._bounds[tile_id]
        if not (box[0] <= x <= box[2] and box[1] <= y <= box[3]):
            return False
        return point_in_polygon(x, y, self._polygons[tile_id])

    def hit_test(self, x: float, y: float) -> str | None:
        """返回命中的格子 ID；落在格间空隙返回 ``None``。"""
        for tile in self._tiles:
            box = self._bounds[tile.id]
            if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                if point_in_polygon(x, y, self._polygons[tile.id]):
                    return tile.id
        return None


__all__ = ["BoardGeometry", "Bounds", "Point", "point_in_polygon", "polygon_bounds"]
