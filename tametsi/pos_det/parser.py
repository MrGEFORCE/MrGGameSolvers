"""Tametsi ``.puz`` 文件解析。

只负责把源文件转成不可变的几何/线索模型，不涉及窗口、OCR 或求解。
坐标约定：文件中的 ``POS`` 与 ``POINTS`` 都是源坐标（未经显示的缩放），
棋盘顶点 = ``POS + 局部顶点``。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .geometry import BoardGeometry

Point = tuple[float, float]


class PuzParseError(ValueError):
    """源文件结构非法（缺少必要标签、顶点数量为奇数等）。"""


@dataclass(frozen=True)
class Tile:
    """一个格子（源文件中的 ``<NODE>``）。"""

    id: str
    pos: Point
    local_polygon: tuple[Point, ...]
    board_polygon: tuple[Point, ...]
    edges: tuple[str, ...]
    revealed: bool = False
    has_mine: bool = False
    secret: bool = False
    small_tile: bool = False
    x_scaling: float = 1.0
    y_scaling: float = 1.0

    @property
    def center(self) -> Point:
        """包围盒中心，仅用于标签布局，不参与命中判断。"""
        xs = [point[0] for point in self.board_polygon]
        ys = [point[1] for point in self.board_polygon]
        return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)

    @property
    def size(self) -> tuple[float, float]:
        """包围盒宽高（源坐标单位）。"""
        xs = [point[0] for point in self.board_polygon]
        ys = [point[1] for point in self.board_polygon]
        return (max(xs) - min(xs), max(ys) - min(ys))


@dataclass(frozen=True)
class ColorGroup:
    """颜色提示组（``<HINT>``）。

    ``ids`` 保留文件中的原始排列；``covered_ids`` 是去重后的实际覆盖格 ID，
    也是渲染高亮与计数使用的集合。
    """

    ids: tuple[str, ...]
    color: str
    is_dark: bool
    covered_ids: tuple[str, ...]


@dataclass(frozen=True)
class ClueLine:
    """线索线（``<COLUMN_HINT>``）。

    邻接只认 ``EDGES``，线索覆盖只认 ``IDS``；``IDS`` 的排列顺序不参与几何推断。
    """

    ids: tuple[str, ...]
    text_location: Point
    text_rotation: float
    text_size_factor: float
    bent: bool
    covered_ids: tuple[str, ...]
    #: 布局文件登记的公开绝对雷数（主线预设的 ``columnHints[].numMines``）。
    #: 额外关原始文件没有这个字段，由 live.catalog 在加载时汇总。0 是合法读数，缺失才是
    #: ``None``，两者不能混用。
    public_mines: int | None = None
    #: 公开值的来源说明（``preset:31 columnHints[3]`` 之类），便于诊断追溯。
    public_source: str = ""


@dataclass(frozen=True)
class Puzzle:
    """解析后的关卡。

    几何与线索覆盖接口（``geometry`` / ``clue_lines`` / ``color_groups``）不依赖
    雷位；``has_mine`` 只是随格子一起保存的原始字段。
    """

    id: str
    title: str
    tiles: tuple[Tile, ...]
    color_groups: tuple[ColorGroup, ...]
    clue_lines: tuple[ClueLine, ...]
    font_factor: float = 1.0
    tile_text: str = ""
    source: str | None = None
    warnings: tuple[str, ...] = ()
    _tiles_by_id: dict[str, Tile] = field(default_factory=dict, repr=False, compare=False)
    _geometry: BoardGeometry | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        index: dict[str, Tile] = {}
        duplicates = []
        for tile in self.tiles:
            if tile.id in index:
                duplicates.append(tile.id)
            else:
                index[tile.id] = tile
        self._tiles_by_id.update(index)
        if duplicates:
            extra = f"重复格子 ID: {', '.join(duplicates)}"
            object.__setattr__(self, "warnings", self.warnings + (extra,))

    # ---- 查询接口 ---------------------------------------------------------

    def tile(self, tile_id: str) -> Tile:
        """按原始 ID 取格子，未知 ID 抛 ``KeyError``。"""
        return self._tiles_by_id[tile_id]

    def tile_or_none(self, tile_id: str) -> Tile | None:
        return self._tiles_by_id.get(tile_id)

    def neighbors(self, tile_id: str) -> tuple[Tile, ...]:
        """按 ``EDGES`` 返回邻居格子，忽略指向不存在 ID 的引用。"""
        tile = self._tiles_by_id[tile_id]
        result = []
        for edge_id in tile.edges:
            neighbor = self._tiles_by_id.get(edge_id)
            if neighbor is not None:
                result.append(neighbor)
        return tuple(result)

    def color_group_of(self, tile_id: str) -> ColorGroup | None:
        for group in self.color_groups:
            if tile_id in group.covered_ids:
                return group
        return None

    def clue_lines_covering(self, tile_id: str) -> tuple[ClueLine, ...]:
        return tuple(line for line in self.clue_lines if tile_id in line.covered_ids)

    def mine_count(self, tile_ids: Iterable[str]) -> int:
        """给定 ID 集合中的雷数；只用于生成开局线索/答案层。"""
        return sum(1 for tile_id in tile_ids if self._tiles_by_id[tile_id].has_mine)

    def opening_hint(self, tile_id: str) -> int | None:
        """开局可见数字：已翻开、非雷、非问号格才显示邻雷数。"""
        tile = self._tiles_by_id[tile_id]
        if not tile.revealed or tile.secret or tile.has_mine:
            return None
        return sum(1 for neighbor in self.neighbors(tile_id) if neighbor.has_mine)

    def hit_test(self, x: float, y: float) -> Tile | None:
        """点落在哪个格；落在格间空隙返回 ``None``。"""
        tile_id = self.geometry.hit_test(x, y)
        return None if tile_id is None else self._tiles_by_id[tile_id]

    @property
    def geometry(self) -> BoardGeometry:
        if self._geometry is None:
            object.__setattr__(self, "_geometry", BoardGeometry(self.tiles))
        return self._geometry  # type: ignore[return-value]

    @property
    def tile_ids(self) -> tuple[str, ...]:
        return tuple(tile.id for tile in self.tiles)

    @property
    def tiles_by_id(self) -> dict[str, Tile]:
        """原始 ID 到格子的只读索引（调用方不要修改）。"""
        return self._tiles_by_id


# ---- 解析实现 -------------------------------------------------------------


def _find_tag(source: str, tag: str) -> str | None:
    match = re.search(rf"<{tag}>(.*?)</{tag}>", source, re.DOTALL)
    return match.group(1) if match else None


def _require_tag(source: str, tag: str, context: str) -> str:
    value = _find_tag(source, tag)
    if value is None:
        raise PuzParseError(f"{context}: 缺少 <{tag}> 标签")
    return value


def _tag_bool(source: str, tag: str, default: bool = False) -> bool:
    raw = _find_tag(source, tag)
    if raw is None:
        return default
    return raw.strip().lower() == "true"


def _tag_float(source: str, tag: str, default: float) -> float:
    raw = _find_tag(source, tag)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise PuzParseError(f"<{tag}> 不是浮点数: {raw!r}") from exc
    if not math.isfinite(value):
        raise PuzParseError(f"<{tag}> 不是有限浮点数: {raw!r}")
    return value


def _parse_point(raw: str, context: str) -> Point:
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) != 2:
        raise PuzParseError(f"{context}: 坐标应为 2 个浮点数，实际 {len(parts)} 个")
    try:
        x, y = float(parts[0]), float(parts[1])
    except ValueError as exc:
        raise PuzParseError(f"{context}: 坐标不是浮点数: {raw!r}") from exc
    if not (math.isfinite(x) and math.isfinite(y)):
        raise PuzParseError(f"{context}: 坐标含 NaN/Inf")
    return (x, y)


def _parse_polygon(raw: str, context: str) -> tuple[Point, ...]:
    parts = [part.strip() for part in raw.split(",")]
    if parts == [""]:
        raise PuzParseError(f"{context}: 顶点列表为空")
    if len(parts) % 2 != 0:
        raise PuzParseError(f"{context}: 顶点坐标数量为奇数（{len(parts)}）")
    if len(parts) < 6:
        raise PuzParseError(f"{context}: 顶点不足 3 个（{len(parts) // 2} 个）")
    try:
        values = [float(part) for part in parts]
    except ValueError as exc:
        raise PuzParseError(f"{context}: 顶点坐标不是浮点数") from exc
    if not all(math.isfinite(value) for value in values):
        raise PuzParseError(f"{context}: 顶点坐标含 NaN/Inf")
    return tuple((values[i], values[i + 1]) for i in range(0, len(values), 2))


def _parse_id_list(raw: str | None) -> tuple[str, ...]:
    if raw is None:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _covered(raw_ids: tuple[str, ...], known: dict[str, Tile]) -> tuple[str, ...]:
    seen: set[str] = set()
    result = []
    for tile_id in raw_ids:
        if tile_id in known and tile_id not in seen:
            seen.add(tile_id)
            result.append(tile_id)
    return tuple(result)


def _parse_tile(node_source: str, index: int) -> Tile:
    context = f"第 {index + 1} 个 <NODE>"
    tile_id = _require_tag(node_source, "ID", context).strip()
    if not tile_id:
        raise PuzParseError(f"{context}: <ID> 为空")
    pos = _parse_point(_require_tag(node_source, "POS", f"{context} (ID={tile_id})"), f"{context} 的 <POS>")
    points_raw = _require_tag(node_source, "POINTS", f"{context} (ID={tile_id})")
    local = _parse_polygon(points_raw, f"{context} (ID={tile_id}) 的 <POINTS>")
    board = tuple((pos[0] + x, pos[1] + y) for x, y in local)
    pbx = _tag_float(node_source, "X_SCALING", 1.0)
    pby = _tag_float(node_source, "Y_SCALING", 1.0)
    return Tile(
        id=tile_id,
        pos=pos,
        local_polygon=local,
        board_polygon=board,
        edges=_parse_id_list(_find_tag(node_source, "EDGES")),
        revealed=_tag_bool(node_source, "REVEALED"),
        has_mine=_tag_bool(node_source, "HAS_MINE"),
        secret=_tag_bool(node_source, "SECRET"),
        small_tile=_tag_bool(node_source, "SMALL_TILE"),
        x_scaling=pbx,
        y_scaling=pby,
    )


def parse_puzzle(source: str, *, source_path: str | Path | None = None) -> Puzzle:
    """解析 ``.puz`` 文本。非法结构抛 :class:`PuzParseError`。"""
    if _find_tag(source, "PUZZLE") is None:
        raise PuzParseError("不是 Tametsi .puz 文件：缺少 <PUZZLE>")

    puzzle_id = _require_tag(source, "ID", "<PUZZLE>").strip()
    title = _require_tag(source, "TITLE", "<PUZZLE>").strip()
    tile_text = _find_tag(source, "TILE_TEXT")
    node_sources = re.findall(r"<NODE>(.*?)</NODE>", source, re.DOTALL)
    if not node_sources:
        raise PuzParseError(f"{puzzle_id}: 没有任何 <NODE>")

    tiles = tuple(_parse_tile(node_source, index) for index, node_source in enumerate(node_sources))
    known: dict[str, Tile] = {}
    for tile in tiles:
        known.setdefault(tile.id, tile)

    color_groups = []
    for hint_source in re.findall(r"<HINT>(.*?)</HINT>", source, re.DOTALL):
        raw_ids = _parse_id_list(_find_tag(hint_source, "IDS"))
        color = (_find_tag(hint_source, "COLOR") or "").strip()
        if not color:
            raise PuzParseError(f"{puzzle_id}: 颜色组缺少 <COLOR>")
        color_groups.append(
            ColorGroup(
                ids=raw_ids,
                color=color,
                is_dark=_tag_bool(hint_source, "IS_DARK"),
                covered_ids=_covered(raw_ids, known),
            )
        )

    clue_lines = []
    for hint_source in re.findall(r"<COLUMN_HINT>(.*?)</COLUMN_HINT>", source, re.DOTALL):
        raw_ids = _parse_id_list(_find_tag(hint_source, "IDS"))
        clue_lines.append(
            ClueLine(
                ids=raw_ids,
                text_location=_parse_point(
                    _require_tag(hint_source, "TEXT_LOCATION", f"{puzzle_id} 的 <COLUMN_HINT>"),
                    f"{puzzle_id} 的 <TEXT_LOCATION>",
                ),
                text_rotation=_tag_float(hint_source, "TEXT_ROTATION", 0.0),
                text_size_factor=_tag_float(hint_source, "TEXT_SIZE_FACTOR", 1.0),
                bent=_tag_bool(hint_source, "BENT"),
                covered_ids=_covered(raw_ids, known),
            )
        )

    return Puzzle(
        id=puzzle_id,
        title=title,
        tiles=tiles,
        color_groups=tuple(color_groups),
        clue_lines=tuple(clue_lines),
        font_factor=_tag_float(source, "FONT_FACTOR", 1.0),
        tile_text=(tile_text or "").strip(),
        source=str(source_path) if source_path is not None else None,
    )


def load_puzzle(path: str | Path) -> Puzzle:
    """读取并解析一个 ``.puz`` 文件（默认按 UTF-8，非法字节替换）。"""
    file_path = Path(path)
    text = file_path.read_text(encoding="utf-8", errors="replace")
    return parse_puzzle(text, source_path=file_path)


__all__ = [
    "ClueLine",
    "ColorGroup",
    "Point",
    "Puzzle",
    "PuzParseError",
    "Tile",
    "load_puzzle",
    "parse_puzzle",
]
