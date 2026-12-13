"""从客户区画面读出格子状态、格内数字与外围线索数值。

识别分工：几何与线索覆盖来自 ``.puz``（源坐标经标定投影到像素），
状态与数值只来自画面。``HAS_MINE`` 只在 ``learn`` 里用来给真实样本贴标签，
识别路径不读雷位。

状态定义：

- ``unopened``：未翻开（包括颜色组提示格）
- ``opened``：已翻开；``value`` 为邻雷数，空白零雷记 ``0``，已翻开的问号 ``text="?"``
- ``flagged``：普通旗，只作为画面状态
- ``question``：未翻开且被标成问号（格子描边变亮白，无格内字符）
- ``unreadable``：填充色或数字无法确认，进入待复核

只有通过复核的读数才写入 ``Observation``：低置信字符、置信度偏低的线索与计数
会列进 ``excluded``，仍保留在叠加图和诊断字段里，但求解器看不到。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Sequence

import numpy as np
from PIL import Image
from scipy import ndimage

from ..pos_det import Puzzle, Tile
from ..solver import Observation
from ..solver.offline import topology_from_puzzle
from .calibration import Calibration, frame_background, recheck_centers
from .counts import CountCache, normalize
from .hud import locate_hud
from .glyphs import (
    MATCH_THRESHOLD,
    GlyphStore,
    component_boxes,
    normalize_glyph,
)
from .raster import luminance as luma_array, polygon_window, rasterize
from .theme import DEFAULT_THEME, Theme, chroma_spread, luma

LOW_CONFIDENCE_TEXT = 0.90
LOW_CONFIDENCE_TILE = 0.85
# 自动定位出来的计数行没有干净开局缓存可以交叉核对，门槛比手工框更严：
# 低于这个分数说明字形本身不可靠（缺笔、粘连、被遮挡），直接扣下。
# 0.80-0.90 这一段是同一字形的字体/笔画差异（例如连续通关时出现的两位数 55、54），
# 读数保留，只在诊断里带上置信度。
AUTO_MIN_CONFIDENCE_TEXT = 0.80


class RecognitionError(RuntimeError):
    """画面与标定/关卡不匹配，无法继续识别。"""


class TileState(str, Enum):
    UNOPENED = "unopened"
    OPENED = "opened"
    FLAGGED = "flagged"
    QUESTION = "question"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class TileReading:
    tile_id: str
    state: TileState
    value: int | None = None
    text: str | None = None
    confidence: float = 0.0
    fill: tuple[int, int, int] | None = None
    note: str = ""

    @property
    def minimum_confidence(self) -> float:
        # 单个 5 的字形在部分缩放下只有约 0.83，其他格内数字沿用原门槛。
        return 0.82 if self.value == 5 and self.text == "5" else LOW_CONFIDENCE_TILE

    def to_json(self) -> dict:
        data = {
            "state": self.state.value,
            "value": self.value,
            "confidence": round(self.confidence, 3),
        }
        if self.text is not None:
            data["text"] = self.text
        if self.fill is not None:
            data["fill"] = list(self.fill)
        if self.note:
            data["note"] = self.note
        return data


@dataclass(frozen=True)
class ClueReading:
    key: str
    value: int | None
    text: str | None
    pixel: tuple[float, float]
    confidence: float = 0.0
    note: str = ""
    # 阶段 12：旋转线索的读取证据（轴对齐线索保持默认值）。
    rotation_deg: float = 0.0
    box: tuple[int, int, int, int] | None = None
    candidates: tuple[dict, ...] = ()
    rejected: tuple[dict, ...] = ()
    mask: str = ""
    #: 采用值的来源：``hud``（画面识别）、``file``（布局公开值）、``cache``（本关缓存）。
    source: str = "hud"
    #: 布局登记的公开绝对雷数（只有 ``source="file"`` 时才被采用）。
    public_value: int | None = None
    #: 该线索覆盖范围内画面上的可见旗数（列倒计数口径换算时使用）。
    flags_in_scope: int = 0
    #: 画面可信读数与公开值不一致；此时读数不进入 Observation 并暂停。
    conflict: bool = False

    def to_json(self) -> dict:
        data = {
            "value": self.value,
            "pixel": [round(self.pixel[0], 2), round(self.pixel[1], 2)],
            "confidence": round(self.confidence, 3),
            "source": self.source,
        }
        if self.public_value is not None:
            data["public_value"] = self.public_value
        if self.flags_in_scope:
            data["flags_in_scope"] = self.flags_in_scope
        if self.conflict:
            data["conflict"] = True
        if self.text is not None:
            data["text"] = self.text
        if self.note:
            data["note"] = self.note
        if self.rotation_deg:
            data["rotation_deg"] = round(self.rotation_deg, 2)
        if self.box is not None:
            data["box"] = [int(v) for v in self.box]
        if self.candidates:
            data["candidates"] = [dict(item) for item in self.candidates]
        if self.rejected:
            data["rejected"] = [dict(item) for item in self.rejected]
        if self.mask:
            data["mask"] = self.mask
        return data


@dataclass(frozen=True)
class CountReading:
    """界面计数读数：``hud_value`` 是画面原始读数，``value`` 是换算后的绝对雷数。"""

    key: str
    hud_value: int | None
    value: int | None
    text: str | None
    box: tuple[float, float, float, float]
    confidence: float = 0.0
    flags_in_scope: int = 0
    source: str = "hud"
    trusted: bool = True
    note: str = ""
    # 这一行是自动定位出来的（没有手工读取框），界面与轨迹据此区分读数来源。
    auto: bool = False

    def to_json(self) -> dict:
        data = {
            "hud_value": self.hud_value,
            "value": self.value,
            "flags_in_scope": self.flags_in_scope,
            "source": self.source,
            "trusted": self.trusted,
            "box": [round(v, 2) for v in self.box],
            "confidence": round(self.confidence, 3),
        }
        if self.auto:
            data["auto"] = True
        if self.text is not None:
            data["text"] = self.text
        if self.note:
            data["note"] = self.note
        return data


@dataclass(frozen=True)
class ReviewItem:
    kind: str
    id: str
    reason: str

    def to_json(self) -> dict:
        return {"kind": self.kind, "id": self.id, "reason": self.reason}


@dataclass
class Recognition:
    puzzle_id: str
    client_size: tuple[int, int]
    theme: Theme
    calibration: Calibration
    tiles: dict[str, TileReading]
    clues: dict[str, ClueReading]
    counts: dict[str, CountReading]
    review: tuple[ReviewItem, ...]
    observation: Observation
    stats: dict = field(default_factory=dict)
    status: str = "ok"
    excluded: tuple[ReviewItem, ...] = ()

    @property
    def trusted(self) -> bool:
        """整帧读数是否全部通过复核（只有可信快照才允许单步执行）。"""
        return self.status == "ok"

    @property
    def flags(self) -> frozenset[str]:
        return frozenset(
            tile_id for tile_id, reading in self.tiles.items()
            if reading.state is TileState.FLAGGED
        )


@dataclass(frozen=True)
class TileVisual:
    """单个格子在画面里的取样结果（不解释语义）。"""

    tile_id: str
    window: tuple[int, int, int, int]
    mask: np.ndarray
    inner: np.ndarray
    luma: np.ndarray
    fill: tuple[int, int, int]
    ring_fraction: float
    white_fraction: float
    background_fraction: float
    border_fraction: float
    text: np.ndarray


# ---- 取样 ------------------------------------------------------------------


def tile_visuals(
    puzzle: Puzzle,
    image: np.ndarray,
    calibration: Calibration,
    theme: Theme = DEFAULT_THEME,
    background: tuple[int, int, int] | None = None,
) -> dict[str, TileVisual]:
    """对每个格子按多边形取内部区域，返回填充色、描边与文字掩膜。

    ``background_fraction`` 表示内缩区域里背景色的占比（投影错位时会升高），
    ``border_fraction`` 表示多边形边缘与填充色不同的像素占比（轮廓是否对得上画面边界）。
    """
    if background is None:
        background = frame_background(image)
    visuals: dict[str, TileVisual] = {}
    for tile in puzzle.tiles:
        visual = tile_visual(tile, image, calibration, theme, background)
        if visual is not None:
            visuals[tile.id] = visual
    return visuals


def tile_visual(
    tile: Tile,
    image: np.ndarray,
    calibration: Calibration,
    theme: Theme = DEFAULT_THEME,
    background: tuple[int, int, int] | None = None,
) -> TileVisual | None:
    """单个格子的取样；投影完全落在客户区之外时返回 ``None``。"""
    if background is None:
        background = frame_background(image)
    background_array = np.array(background, dtype=np.int16)
    polygon = calibration.tile_polygon(tile)
    window = polygon_window(polygon, image.shape)
    if window is None:
        return None
    mask = rasterize(polygon, window)
    if mask.sum() < 12:
        return None
    x0, y0, x1, y1 = window
    sub = image[y0 : y1 + 1, x0 : x1 + 1]
    sub_float = sub.astype(np.float32)
    luminance = luma_array(sub_float)
    fill = tuple(int(round(v)) for v in np.median(sub_float[mask], axis=0))
    inner = ndimage.binary_erosion(mask, iterations=theme.fill_inset_px)
    if inner.sum() < 12:
        inner = mask
    ring = mask & ~ndimage.binary_erosion(mask, iterations=3)
    bright_ring = float((luminance[ring] > theme.ring_luma).mean()) if ring.any() else 0.0
    spread = sub_float.max(axis=2) - sub_float.min(axis=2)
    white = (luminance > 200.0) & (spread < 25.0)
    white_fraction = float(white[inner].mean()) if inner.any() else 0.0
    sub_int = sub.astype(np.int16)
    background_fraction = (
        float((np.abs(sub_int - background_array).max(axis=2)[inner] <= 18).mean())
        if inner.any()
        else 0.0
    )
    border_fraction = (
        float((np.abs(sub_int - np.array(fill, dtype=np.int16)).max(axis=2)[ring] > 12).mean())
        if ring.any()
        else 0.0
    )
    text = inner & (luminance > luma(fill) + theme.text_luma_delta)
    # 悬停描边可沿八边形的斜边伸进文字区。只移除完全贴着内沿的
    # 细线，保留延伸进格内的整个字符（包括与内沿相接的笔画）。
    if text.any() and min(inner.shape) >= 24:
        core = ndimage.binary_erosion(inner, iterations=2)
        if core.any() and (text & ~core).any():
            text = ndimage.binary_propagation(
                text & core, structure=np.ones((3, 3), dtype=bool), mask=text
            )
    return TileVisual(
        tile_id=tile.id,
        window=window,
        mask=mask,
        inner=inner,
        luma=luminance,
        fill=fill,  # type: ignore[arg-type]
        ring_fraction=bright_ring,
        white_fraction=white_fraction,
        background_fraction=background_fraction,
        border_fraction=border_fraction,
        text=text,
    )


# ---- 状态分类 --------------------------------------------------------------


def classify_fill(fill, ring_fraction: float, white_fraction: float, theme: Theme) -> TileState:
    """按填充色亮度/色度、白色占比与描边亮度判断画面状态。"""
    if white_fraction >= theme.flag_white_fraction:
        return TileState.FLAGGED
    # 已翻开的深灰格叠加黄色高亮后呈橄榄色，白色描边仍可见。
    # 仅匹配该混合色，避免把普通彩色未翻格当作空白 0。
    if ring_fraction > 0 and all(abs(int(v) - ref) <= 2 for v, ref in zip(fill, (113, 105, 59))):
        return TileState.OPENED
    if chroma_spread(fill) > theme.chromatic_spread:
        return TileState.UNOPENED  # 颜色组提示格，仍是未翻开
    value = luma(fill)
    if value <= theme.opened_max_luma:
        return TileState.OPENED
    if value >= theme.unopened_max_luma:
        return TileState.FLAGGED
    if ring_fraction >= theme.ring_question_fraction:
        return TileState.QUESTION
    return TileState.UNOPENED


def _read_glyph_text(
    groups: Sequence[np.ndarray],
    glyphs: GlyphStore,
    *,
    threshold: float,
) -> tuple[str, float, str, bool]:
    """把字符掩膜读成字符串，返回 ``(文本, 置信度, 说明, 是否全部匹配)``。"""
    if not groups:
        return "", 1.0, "", True
    labels: list[str] = []
    scores: list[float] = []
    for group in groups:
        canvas = normalize_glyph(group)
        if canvas is None:
            continue
        match = glyphs.match(canvas, threshold=threshold)
        if match.label is None:
            return "".join(labels), float(match.score), "字符模板匹配失败", False
        labels.append(match.label)
        scores.append(match.score)
    text = "".join(labels)
    confidence = float(np.mean(scores)) if scores else 0.0
    return text, confidence, "", True


def _glyph_like_groups(mask: np.ndarray) -> list[np.ndarray]:
    """同一关大小格可以共用字高，不能按格高过滤，否则大格里的问号会被当成空白零。"""
    return [
        group
        for group, (x0, y0, x1, y1) in component_boxes(mask)
        if (y1 - y0 + 1) >= 6
    ]


def _read_tile(
    tile: Tile,
    visual: TileVisual,
    state: TileState,
    glyphs: GlyphStore,
    threshold: float,
) -> TileReading:
    if state is not TileState.OPENED:
        confidence = 0.0 if state is TileState.UNREADABLE else 1.0
        return TileReading(tile.id, state, None, None, confidence, visual.fill)
    groups = _glyph_like_groups(visual.text)
    if not groups:
        return TileReading(tile.id, TileState.OPENED, 0, "", 0.95, visual.fill)
    text, confidence, note, complete = _read_glyph_text(groups, glyphs, threshold=threshold)
    if not complete:
        return TileReading(
            tile.id,
            TileState.UNREADABLE,
            None,
            text or None,
            confidence,
            visual.fill,
            note or "格内字符无法确认",
        )
    if text == "?":
        return TileReading(tile.id, TileState.OPENED, None, "?", confidence, visual.fill)
    if not text.isdigit():
        return TileReading(tile.id, TileState.UNREADABLE, None, text, confidence, visual.fill, "非数字字符")
    return TileReading(tile.id, TileState.OPENED, int(text), text, confidence, visual.fill)


def read_tile(
    puzzle: Puzzle,
    image: np.ndarray,
    calibration: Calibration,
    tile_id: str,
    *,
    theme: Theme | None = None,
    glyphs: GlyphStore | None = None,
    threshold: float = MATCH_THRESHOLD,
    background: tuple[int, int, int] | None = None,
) -> TileReading:
    """只读一个格子，用于点击后轮询目标格是否出现预期状态。"""
    theme = theme or DEFAULT_THEME
    tile = puzzle.tile_or_none(tile_id)
    if tile is None:
        raise RecognitionError(f"关卡 {puzzle.id} 里没有格子 {tile_id}")
    if glyphs is None:
        glyphs = GlyphStore.load()
    if background is None:
        background = frame_background(image)
    visual = tile_visual(tile, image, calibration, theme, background)
    if visual is None:
        return TileReading(tile_id, TileState.UNREADABLE, note="格子投影落在客户区之外")
    if visual.background_fraction > 0.5:
        return TileReading(
            tile_id,
            TileState.UNREADABLE,
            note="格子投影大部分落在背景上，标定可能失效",
            fill=visual.fill,
        )
    state = classify_fill(visual.fill, visual.ring_fraction, visual.white_fraction, theme)
    return _read_tile(tile, visual, state, glyphs, threshold)


# ---- 外围数值 --------------------------------------------------------------


def _read_box(
    image: np.ndarray,
    box: tuple[float, float, float, float],
    background_luma: float,
    theme: Theme,
    glyphs: GlyphStore,
    *,
    threshold: float,
    max_dx: float,
    radius: float = math.inf,
) -> tuple[str, float, str, tuple[float, float, float, float]]:
    """读一个矩形区域里的数字串，返回 ``(文本, 置信度, 说明, 实际框)``。"""
    height, width = image.shape[:2]
    x, y, w, h = box
    x0 = max(0, int(round(x - w / 2)))
    x1 = min(width - 1, int(round(x + w / 2)))
    y0 = max(0, int(round(y - h / 2)))
    y1 = min(height - 1, int(round(y + h / 2)))
    if x1 <= x0 or y1 <= y0:
        return "", 0.0, "读取框在客户区之外", (x, y, w, h)
    sub = image[y0 : y1 + 1, x0 : x1 + 1].astype(np.float32)
    luminance = luma_array(sub)
    mask = luminance > background_luma + 45.0
    if not mask.any():
        return "", 0.0, "区域内没有文字像素", (x, y, w, h)
    groups = component_boxes(mask)
    if not groups:
        return "", 0.0, "字符过小", (x, y, w, h)
    kept = []
    for group, (gx0, gy0, gx1, gy1) in groups:
        if group.shape[0] < 0.4 * h:
            continue
        # 阶段 4：光标停在格子/标签边缘时，游戏会画一条几乎与读取框同高的
        # 高亮描边；它不是字符，按整框高度的连通域丢掉，避免模板匹配失败。
        if group.shape[0] > 0.9 * h:
            continue
        center_x = x0 + (gx0 + gx1) / 2.0
        if math.hypot(center_x - x, y0 + (gy0 + gy1) / 2.0 - y) > radius:
            continue
        if abs(center_x - x) > max_dx:
            continue
        kept.append((center_x, group))
    if not kept:
        return "", 0.0, "文字位置偏离锚点", (x, y, w, h)
    kept.sort(key=lambda item: item[0])
    labels = []
    scores = []
    for _center, group in kept:
        canvas = normalize_glyph(group)
        if canvas is None:
            continue
        match = glyphs.match(canvas, threshold=threshold)
        if match.label is None:
            return "", float(match.score), "字符模板匹配失败", (x, y, w, h)
        labels.append(match.label)
        scores.append(match.score)
    return "".join(labels), float(np.mean(scores)) if scores else 0.0, "", (x, y, w, h)


def _warm_text_mask(sub: np.ndarray, *, strict: bool = True) -> np.ndarray:
    """线索标签的暖色文字像素（黄色系）。

    固定主题下线索标签是 ``(255,230,77)``，通关变暗后是 ``(77,64,26)``，两者色相
    一致、只是整体变暗；灰面、紫面、棋盘轮廓都不满足这个色相比。悬停到线索覆盖的
    格子时，游戏会把格子涂成 ``(161,153,107)`` 一类低饱和的土黄，它的色相比只有
    0.33/0.29，因此先按严格色相比（0.45/0.38）取掩膜；严格掩膜读不出字符时再退回
    宽松阈值，专门照顾被背景混淡的暗化线索。
    """
    values = sub.astype(np.int16)
    red, green, blue = values[:, :, 0], values[:, :, 1], values[:, :, 2]
    scale = np.maximum(np.maximum(red, green), blue).astype(np.float64)
    floor = np.maximum(scale, 1.0)
    red_ratio = 0.45 if strict else 0.28
    green_ratio = 0.38 if strict else 0.20
    return (
        ((red - blue) > red_ratio * floor)
        & ((green - blue) > green_ratio * floor)
        & (scale > 40)
    )


def _rotate_mask(mask: np.ndarray, degrees: float) -> np.ndarray:
    if abs(degrees) < 1e-6:
        return mask
    picture = Image.fromarray((mask * 255).astype(np.uint8))
    rotated = picture.rotate(degrees, resample=Image.BICUBIC, expand=True, fillcolor=0)
    return np.asarray(rotated) > 127


def _clue_radius(calibration, lines, line) -> float:
    """把字符中心限定在最近两个线索锚点的半间距内，保留完整的字形供匹配。"""
    nearest = min((math.dist(line.text_location, other.text_location)
                   for other in lines if other.text_location != line.text_location),
                  default=math.inf)
    return nearest * calibration.scale / 2


def clue_glyph_groups(
    image: np.ndarray,
    calibration: Calibration,
    line,
    *,
    mask: str | None = None,
    radius: float = math.inf,
) -> tuple[list[np.ndarray], dict]:
    """按布局的锚点、字高与旋转角裁出一整块线索文字并校正到水平。

    返回 ``(按阅读顺序排列的字符掩膜, 证据)``。证据记录读取框、旋转角、使用的掩膜、
    被扣下的字符及原因、是否被读取框边缘裁切；识别与 ``learn`` 共用同一套提取逻辑。
    ``mask`` 为 ``"strict"``/``"loose"`` 时只用那一种色相阈值，缺省先严格后宽松。
    """
    size = max(8.0, calibration.label_height * (line.text_size_factor or 1.0))
    pixel = calibration.to_pixel(line.text_location[0], line.text_location[1])
    half = max(12.0, size * 1.6)
    height, width = image.shape[:2]
    x0 = max(0, int(round(pixel[0] - half)))
    y0 = max(0, int(round(pixel[1] - half)))
    x1 = min(width - 1, int(round(pixel[0] + half)))
    y1 = min(height - 1, int(round(pixel[1] + half)))
    info: dict = {
        "box": (x0, y0, x1, y1),
        "rotation_deg": round(math.degrees(float(line.text_rotation)), 2),
        "rejected": [],
        "clipped": False,
    }
    if x1 <= x0 or y1 <= y0:
        return [], info
    crop = image[y0 : y1 + 1, x0 : x1 + 1]
    degrees = -math.degrees(float(line.text_rotation))
    kinds = ("strict", "loose") if mask is None else (mask,)
    last_info: dict | None = None
    for kind in kinds:
        strict = kind == "strict"
        values = _warm_text_mask(crop, strict=strict)
        if values.sum() < 4:
            continue
        kept, attempt = _aligned_glyph_groups(values, degrees, size, radius)
        if last_info is not None:
            attempt["clipped"] = bool(attempt["clipped"] or last_info["clipped"])
            if not attempt["rejected"]:
                attempt["rejected"] = last_info["rejected"]
        last_info = attempt
        if kept:
            info.update(attempt)
            info["mask"] = kind
            return kept, info
    if last_info is not None:
        info.update(last_info)
        info["mask"] = kinds[-1]
    return [], info


def _aligned_glyph_groups(
    mask: np.ndarray, degrees: float, size: float, radius: float = math.inf
) -> tuple[list[np.ndarray], dict]:
    """把一块线索文字掩膜校正到水平，按阅读顺序挑出属于这个标签的字符。"""
    info: dict = {"rejected": [], "clipped": False}
    # 布局给的是整块文字的旋转角；把整块（而不是每个字符单独）转回水平再按 x 排序，
    # 就是阅读顺序。
    rotated = _rotate_mask(mask, degrees)
    # 同一个变换作用在“整块裁切都有效”的掩膜上：旋转后留在有效区内的才算完整字形，
    # 越出有效区说明该字形被读取框边缘切断，读数可能截断。
    interior = ndimage.binary_erosion(
        _rotate_mask(np.ones_like(mask, dtype=bool), degrees), iterations=2
    )
    center_y = rotated.shape[0] / 2.0
    center_x = rotated.shape[1] / 2.0
    kept: list[tuple[float, np.ndarray]] = []
    for group, box in component_boxes(rotated):
        glyph_height, glyph_width = group.shape
        center_x_glyph = (box[0] + box[2]) / 2.0
        center_y_glyph = (box[1] + box[3]) / 2.0
        reason = None
        if math.hypot(center_x_glyph - center_x, center_y_glyph - center_y) > radius:
            reason = "超出相邻线索半间距"
        elif abs(center_y_glyph - center_y) > 0.7 * size:
            reason = "偏离锚点（纵向）"
        elif abs(center_x_glyph - center_x) > 1.6 * size:
            reason = "偏离锚点（横向）"
        else:
            window = interior[box[1] : box[3] + 1, box[0] : box[2] + 1]
            if (group & ~window).any():
                reason = "被读取框边缘裁切"
                info["clipped"] = True
            elif glyph_height < 0.35 * size or glyph_height > 1.05 * size:
                reason = "字符高度不符"
            elif (
                glyph_width < 2
                or glyph_width > 1.05 * size
                or glyph_width / max(1, glyph_height) > 1.15
            ):
                reason = "字符形状不符"
        if reason is not None:
            info["rejected"].append(
                {"reason": reason, "height": int(glyph_height), "width": int(glyph_width)}
            )
            continue
        kept.append((center_x_glyph, group))
    kept.sort(key=lambda item: item[0])
    return [group for _center, group in kept], info


def _read_rotated_clue(
    image: np.ndarray,
    calibration: Calibration,
    line,
    key: str,
    glyphs: GlyphStore,
    threshold: float,
    radius: float = math.inf,
) -> ClueReading:
    """按朝向校正后的整块文字读线索数字；扣下原因与候选值都留在读数里。

    先用严格色相比（排除悬停格子的土黄高亮）；读数低置信或缺失时再用宽松掩膜试一次，
    专门抢救被背景混淡的暗化线索。两次都作为候选记录在读数里。
    """
    pixel = calibration.to_pixel(line.text_location[0], line.text_location[1])
    groups, info = clue_glyph_groups(image, calibration, line, radius=radius)
    reading = _match_rotated_groups(groups, info, key, pixel, glyphs, threshold)
    if reading.value is not None and reading.confidence >= LOW_CONFIDENCE_TEXT:
        return reading
    if info.get("mask") == "loose":
        return reading
    loose_groups, loose_info = clue_glyph_groups(image, calibration, line, mask="loose", radius=radius)
    if not loose_groups:
        return reading
    alternative = _match_rotated_groups(loose_groups, loose_info, key, pixel, glyphs, threshold)
    if alternative.value is not None and alternative.confidence > reading.confidence:
        return alternative
    return reading


def _match_rotated_groups(
    groups: Sequence[np.ndarray],
    info: dict,
    key: str,
    pixel: tuple[float, float],
    glyphs: GlyphStore,
    threshold: float,
) -> ClueReading:
    evidence = {
        "rotation_deg": info["rotation_deg"],
        "box": info["box"],
        "rejected": tuple(info["rejected"]),
        "mask": info.get("mask", ""),
    }
    if not groups:
        reasons = sorted({item["reason"] for item in info["rejected"]})
        note = "读取框内没有线索文字像素"
        if reasons:
            note = "线索字符全部被扣下（" + "、".join(reasons) + "）"
        return ClueReading(key, None, None, pixel, 0.0, note, **evidence)
    labels: list[str] = []
    scores: list[float] = []
    candidates: list[dict] = []
    for group in groups:
        canvas = normalize_glyph(group)
        if canvas is None:
            continue
        match = glyphs.match(canvas, threshold=threshold)
        candidates.append(
            {
                "label": match.label,
                "score": round(float(match.score), 3),
                "runner_up": match.runner_up,
                "runner_up_score": round(float(match.runner_up_score), 3),
            }
        )
        if match.label is None:
            return ClueReading(
                key,
                None,
                None,
                pixel,
                float(match.score),
                "字符模板匹配失败",
                candidates=tuple(candidates),
                **evidence,
            )
        labels.append(match.label)
        scores.append(float(match.score))
    text = "".join(labels)
    confidence = float(np.mean(scores)) if scores else 0.0
    note = ""
    if info["clipped"]:
        note = f"线索文字被读取框边缘裁切，读数可能截断（读成 {text!r}）"
    elif not text.isdigit() or len(text) > 3:
        note = f"线索读数不是合法数字（读成 {text!r}）"
    value = int(text) if not note else None
    return ClueReading(
        key,
        value,
        text or None,
        pixel,
        confidence,
        note,
        candidates=tuple(candidates),
        **evidence,
    )


def _read_clue(
    image: np.ndarray,
    calibration: Calibration,
    line_index: int,
    line,
    background_luma: float,
    theme: Theme,
    glyphs: GlyphStore,
    threshold: float,
    radius: float = math.inf,
) -> ClueReading:
    key = f"line:{line_index}"
    rotated = math.degrees(float(line.text_rotation))
    if line.bent or abs(rotated) > 1.0:
        return _read_rotated_clue(image, calibration, line, key, glyphs, threshold, radius)
    reading = _read_axis_clue(
        image, calibration, line, key, background_luma, theme, glyphs, threshold, radius
    )
    if reading.value is not None:
        return reading
    # 变暗的线索（例如通关帧）亮度贴近背景，轴对齐的亮度阈值会读空；再用色相掩膜补一次。
    alternative = _read_rotated_clue(image, calibration, line, key, glyphs, threshold, radius)
    if alternative.value is not None:
        return alternative
    return reading


CLUE_PROBE_ROTATIONS = (-4.0, 4.0)
CLUE_PROBE_SCALES = (0.92, 1.08)
CLUE_PROBE_SHIFTS = (-0.12, 0.12)


def _probe_clue(
    image: np.ndarray,
    calibration: Calibration,
    line_index: int,
    line,
    glyphs: GlyphStore,
    threshold: float,
    radius: float = math.inf,
) -> ClueReading | None:
    """布局没有公开值时的小范围试探：只围绕布局给出的角度、字高与锚点。

    常规读法已经失败才调用；阈值不变，只换取样窗口。同一个值至少两票、且没有别的
    值同票才算读出来，否则把候选原样带回，由调用方判待复核。
    """
    key = f"line:{line_index}"
    base_pixel = calibration.to_pixel(line.text_location[0], line.text_location[1])
    base_size = max(8.0, calibration.label_height * (line.text_size_factor or 1.0))
    base_rotation = float(line.text_rotation)
    base_factor = float(line.text_size_factor or 1.0)
    votes: dict[str, list[tuple[float, dict]]] = {}
    candidates: list[dict] = []
    for delta_deg in CLUE_PROBE_ROTATIONS:
        for scale in CLUE_PROBE_SCALES:
            for shift in CLUE_PROBE_SHIFTS:
                pixel = (base_pixel[0] + shift * base_size, base_pixel[1])
                location = calibration.to_source(pixel[0], pixel[1])
                variant = replace(
                    line,
                    text_location=(location[0], location[1]),
                    text_rotation=base_rotation + math.radians(delta_deg),
                    text_size_factor=base_factor * scale,
                )
                groups, info = clue_glyph_groups(image, calibration, variant, radius=radius)
                reading = _match_rotated_groups(groups, info, key, pixel, glyphs, threshold)
                if reading.value is None:
                    continue
                candidates.append(
                    {
                        "label": str(reading.value),
                        "score": round(float(reading.confidence), 3),
                        "rotation_deg": round(math.degrees(base_rotation) + delta_deg, 2),
                        "size_scale": scale,
                        "shift": shift,
                    }
                )
                votes.setdefault(str(reading.value), []).append((reading.confidence, info))
    if not candidates:
        return None
    ranked = sorted(votes.items(), key=lambda item: (-len(item[1]), -max(score for score, _ in item[1])))
    label, supporting = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else None
    if len(supporting) < 2 or (runner_up is not None and len(runner_up[1]) >= len(supporting)):
        return ClueReading(
            key,
            None,
            None,
            base_pixel,
            0.0,
            "小范围试探得到分歧读数，未采用",
            candidates=tuple(candidates),
        )
    best_score, best_info = max(supporting, key=lambda item: item[0])
    return ClueReading(
        key,
        int(label),
        label,
        base_pixel,
        float(np.mean([score for score, _ in supporting])),
        f"常规读法失败，按角度/字高/锚点试探读到 {label}（{len(supporting)} 票）",
        rotation_deg=best_info.get("rotation_deg", 0.0),
        box=best_info.get("box"),
        candidates=tuple(candidates),
        rejected=tuple(best_info.get("rejected") or ()),
        mask=str(best_info.get("mask") or ""),
    )


def _line_absolute(value: int, flags_in_scope: int, column_countdown: bool) -> int:
    """把画面上的线索读数换到绝对雷数口径。

    布局公开值本身就是绝对雷数；只有开了「列倒计数」时画面数才是剩余数，需要加回
    覆盖范围内的可见旗。常规模式下画面数已经是绝对雷数，再加旗就重复了。
    """
    return int(value) + int(flags_in_scope) if column_countdown else int(value)


def _apply_public_clue(
    reading: ClueReading,
    line,
    flags_in_scope: int,
    column_countdown: bool,
) -> tuple[ClueReading, str]:
    """采用布局公开值，保留画面 OCR 候选，返回 ``(读数, 冲突原因)``。"""
    public = line.public_mines
    absolute_ocr = (
        None
        if reading.value is None
        else _line_absolute(reading.value, flags_in_scope, column_countdown)
    )
    trustworthy = reading.value is not None and reading.confidence >= LOW_CONFIDENCE_TEXT
    conflict = bool(trustworthy and absolute_ocr != public)
    if conflict:
        note = (
            f"画面读数 {reading.value}（{column_countdown and '列倒计数换算后 ' or ''}"
            f"绝对 {absolute_ocr}，置信度 {reading.confidence:.2f}）与布局公开值 {public} 矛盾"
        )
    elif reading.value is None:
        note = f"画面未读出数值，采用布局公开值 {public}（{line.public_source}）"
    elif not trustworthy:
        note = (
            f"画面只能读到 {reading.value}（置信度 {reading.confidence:.2f}），"
            f"采用布局公开值 {public}（{line.public_source}）"
        )
    else:
        note = f"画面读数 {reading.value} 与布局公开值一致，采用公开值"
    adopted = replace(
        reading,
        value=int(public),
        public_value=int(public),
        source="file",
        flags_in_scope=int(flags_in_scope),
        conflict=conflict,
        note=note,
    )
    if conflict:
        return adopted, note + "；已暂停，未发送任何输入"
    return adopted, ""


def _read_axis_clue(
    image: np.ndarray,
    calibration: Calibration,
    line,
    key: str,
    background_luma: float,
    theme: Theme,
    glyphs: GlyphStore,
    threshold: float,
    radius: float = math.inf,
) -> ClueReading:
    size = max(8.0, calibration.label_height * (line.text_size_factor or 1.0))
    pixel = calibration.to_pixel(line.text_location[0], line.text_location[1])
    box = (pixel[0], pixel[1], size * 2.2, size * 1.5)
    text, confidence, note, used = _read_box(
        image,
        box,
        background_luma,
        theme,
        glyphs,
        threshold=threshold,
        max_dx=size * 0.9,
        radius=radius,
    )
    if not text or not text.isdigit():
        return ClueReading(key, None, text or None, pixel, confidence, note or "线索标签无法确认")
    return ClueReading(key, int(text), text, pixel, confidence)


def _read_counts(
    image: np.ndarray,
    puzzle: Puzzle,
    calibration: Calibration,
    background_luma: float,
    theme: Theme,
    glyphs: GlyphStore,
    threshold: float,
    *,
    flagged,
    scopes,
    cached: dict[str, int] | None = None,
    visuals: dict | None = None,
) -> tuple[dict[str, CountReading], dict | None]:
    """读外围颜色计数，并把界面上的剩余雷数换算回绝对雷数。

    手工标定的读取框优先；``count_anchors`` 为空时才按画面自动定位右侧计数行。
    自动定位不到的键以 ``source="unlocated"`` 扣下，原因写进读数（求解器看不到），
    界面据此说明缺的是哪一行。
    """
    anchors = list(calibration.count_anchors)
    layout = None
    auto_keys: set[str] = set()
    if not anchors:
        layout = locate_hud(
            image,
            puzzle,
            calibration,
            background_luma=background_luma,
            visuals=visuals,
            theme=theme,
        )
        anchors = list(layout.anchors)
        auto_keys = {anchor.key for anchor in anchors}
    readings: dict[str, CountReading] = {}
    for anchor in anchors:
        width = anchor.box[2]
        text, confidence, note, used = _read_box(
            image,
            anchor.box,
            background_luma,
            theme,
            glyphs,
            threshold=threshold,
            max_dx=width * 0.5,
        )
        if not text or not text.isdigit():
            cached_value = (cached or {}).get(anchor.key)
            if cached_value is not None:
                # HUD 字形认不出（例如两位数笔画相连）时，绝对雷数仍可从干净开局缓存得到：
                # 同一关同一尺寸下总数与颜色组总数是不变量，缓存值就是当时读到并核对过的绝对值。
                readings[anchor.key] = CountReading(
                    anchor.key,
                    None,
                    int(cached_value),
                    text or None,
                    used,
                    confidence,
                    source="cache",
                    trusted=True,
                    note=(note or "颜色计数无法确认") + "；沿用干净开局缓存的绝对雷数",
                )
                continue
            readings[anchor.key] = CountReading(
                anchor.key, None, None, text or None, used, confidence,
                source="unlocated" if anchor.key in auto_keys else "hud",
                note=note or "颜色计数无法确认",
            )
            continue
        low_confidence = confidence < LOW_CONFIDENCE_TEXT
        cached_value = (cached or {}).get(anchor.key)
        if low_confidence and cached_value is not None:
            # 连续通关时总数会经过 40-49 这类两位数，两个数字笔画相连成一个连通域，
            # 字形匹配只能给低置信分数。总数与颜色组总数是关卡不变量，干净开局已经
            # 读到并核对过，因此低置信时直接用缓存里的绝对值，原始读数仍留在 JSON。
            readings[anchor.key] = CountReading(
                anchor.key,
                int(text),
                int(cached_value),
                text,
                used,
                confidence,
                source="cache",
                trusted=True,
                note=f"HUD 低置信读数 {text}（{confidence:.2f}），改用干净开局缓存的绝对雷数",
            )
            continue
        if low_confidence and anchor.key in auto_keys and confidence < AUTO_MIN_CONFIDENCE_TEXT:
            # 自动定位出来的行没有缓存可以交叉核对：字形不可靠时宁可扣下，也不把
            # 可疑读数写进求解器；原始文本与置信度留在诊断字段里。
            readings[anchor.key] = CountReading(
                anchor.key,
                int(text),
                None,
                text,
                used,
                confidence,
                source="unlocated",
                trusted=False,
                note=f"HUD 读数置信度偏低 {confidence:.2f}（读成 {text!r}），已扣下",
            )
            continue
        if low_confidence and anchor.key in auto_keys:
            normalized = normalize(
                anchor.key, int(text), scope=scopes.get(anchor.key), flagged=flagged, cached=cached
            )
            readings[anchor.key] = CountReading(
                key=anchor.key,
                hud_value=normalized.hud,
                value=normalized.absolute,
                text=text,
                box=used,
                confidence=confidence,
                flags_in_scope=normalized.flags_in_scope,
                source=normalized.source,
                trusted=normalized.trusted,
                note=f"置信度 {confidence:.2f} 未到复核阈值，按字形差异保留读数",
            )
            continue
        normalized = normalize(
            anchor.key, int(text), scope=scopes.get(anchor.key), flagged=flagged, cached=cached
        )
        readings[anchor.key] = CountReading(
            key=anchor.key,
            hud_value=normalized.hud,
            value=normalized.absolute,
            text=text,
            box=used,
            confidence=confidence,
            flags_in_scope=normalized.flags_in_scope,
            source=normalized.source,
            trusted=normalized.trusted,
            note=normalized.note,
        )
    if layout is not None:
        for key, reason in layout.withheld.items():
            readings[key] = CountReading(
                key, None, None, None, (0.0, 0.0, 0.0, 0.0),
                source="unlocated", trusted=False, note=reason,
            )
    for key in auto_keys:
        if key in readings:
            readings[key] = replace(readings[key], auto=True)
    return readings, (None if layout is None else layout.to_json())


# ---- 主入口 ----------------------------------------------------------------


def recognize(
    puzzle: Puzzle,
    image: np.ndarray,
    calibration: Calibration,
    *,
    theme: Theme | None = None,
    glyphs: GlyphStore | None = None,
    threshold: float = MATCH_THRESHOLD,
    count_cache: CountCache | None = None,
    save_cache: bool = True,
    column_countdown: bool = False,
) -> Recognition:
    """识别一帧画面，返回格子/线索读数与可构造的 ``Observation``。

    计数在这里完成「界面剩余数 → 绝对雷数」换算；没有旗的画面会把读数写进
    ``count_cache``（默认路径），供同一关后续帧交叉核对。
    """
    theme = theme or DEFAULT_THEME
    if calibration.puzzle_id != puzzle.id:
        raise RecognitionError(
            f"标定属于关卡 {calibration.puzzle_id}，当前 .puz 是 {puzzle.id}；请重新校准"
        )
    size = (int(image.shape[1]), int(image.shape[0]))
    if tuple(calibration.client_size) != size:
        raise RecognitionError(
            f"客户区尺寸 {size} 与标定记录 {tuple(calibration.client_size)} 不一致；请重新校准"
        )
    if glyphs is None:
        glyphs = GlyphStore.load()
    if count_cache is None:
        count_cache = CountCache.load(puzzle.id, size)

    background = frame_background(image)
    background_luma = luma(background)
    visuals = tile_visuals(puzzle, image, calibration, theme, background)
    review: list[ReviewItem] = []
    excluded: list[ReviewItem] = []
    tiles: dict[str, TileReading] = {}
    state_counts = {state.value: 0 for state in TileState}

    for tile in puzzle.tiles:
        visual = visuals.get(tile.id)
        if visual is None:
            tiles[tile.id] = TileReading(tile.id, TileState.UNREADABLE, note="格子投影落在客户区之外")
            review.append(ReviewItem("tile", tile.id, "格子投影落在客户区之外"))
            state_counts[TileState.UNREADABLE.value] += 1
            continue
        if visual.background_fraction > 0.5:
            tiles[tile.id] = TileReading(
                tile.id,
                TileState.UNREADABLE,
                note="格子投影大部分落在背景上，标定可能失效",
                fill=visual.fill,
            )
            state_counts[TileState.UNREADABLE.value] += 1
            review.append(ReviewItem("tile", tile.id, "格子投影大部分落在背景上，标定可能失效"))
            continue
        state = classify_fill(visual.fill, visual.ring_fraction, visual.white_fraction, theme)
        reading = _read_tile(tile, visual, state, glyphs, threshold)
        tiles[tile.id] = reading
        state_counts[reading.state.value] += 1
        if reading.state is TileState.UNREADABLE:
            review.append(ReviewItem("tile", tile.id, reading.note or "状态无法确认"))
        elif (
            reading.state is TileState.OPENED
            and reading.text not in ("", "?")
            and reading.confidence < reading.minimum_confidence
        ):
            reason = f"数字置信度偏低 {reading.confidence:.2f}（读成 {reading.text!r}）"
            review.append(ReviewItem("tile", tile.id, reason))
            excluded.append(ReviewItem("tile", tile.id, f"低置信读数 {reading.text!r} 未写入 Observation"))

    flagged = frozenset(
        tile_id for tile_id, reading in tiles.items() if reading.state is TileState.FLAGGED
    )
    scopes = topology_from_puzzle(puzzle).clue_scopes
    counts, count_layout = _read_counts(
        image,
        puzzle,
        calibration,
        background_luma,
        theme,
        glyphs,
        threshold,
        flagged=flagged,
        scopes=scopes,
        cached=dict(count_cache.counts),
        visuals=visuals,
    )
    for key, reading in counts.items():
        if reading.value is None:
            if reading.source == "unlocated":
                # 自动定位没找到/没敢用这一行：只从观察里扣下，不把整帧判成待复核
                # （手工框缺失是常态，界面会把缺了哪一行、为什么扣下说清楚）。
                excluded.append(ReviewItem("count", key, reading.note or "计数行未定位"))
            else:
                review.append(ReviewItem("count", key, reading.note or "颜色计数无法确认"))
        elif not reading.trusted:
            review.append(ReviewItem("count", key, reading.note or "计数换算未通过核对"))
            excluded.append(ReviewItem("count", key, "计数换算未通过核对，未写入 Observation"))
        elif reading.confidence < LOW_CONFIDENCE_TEXT:
            # 计数已经用“干净开局缓存 + 覆盖范围旗数”换算出绝对雷数并核对一致；
            # 此时 HUD 字形置信度只影响界面文本，不影响求解器使用的绝对值。
            # 连续通关时 HUD 会依次出现 0-9 各字形，逐个补模板会频繁打断，
            # 因此只要 `trusted`（缓存核对通过）就采用，低置信仍保留在 JSON 里。
            if reading.trusted and (reading.source in ("hud+flags", "cache") or reading.auto):
                continue
            reason = f"计数读数置信度偏低 {reading.confidence:.2f}"
            review.append(ReviewItem("count", key, reason))
            excluded.append(ReviewItem("count", key, "低置信计数未写入 Observation"))

    clues: dict[str, ClueReading] = {}
    clue_fallback = False
    clue_probed = 0
    clue_conflict = 0
    for index, line in enumerate(puzzle.clue_lines):
        radius = _clue_radius(calibration, puzzle.clue_lines, line)
        reading = _read_clue(image, calibration, index, line, background_luma, theme, glyphs, threshold, radius)
        if reading.value is None and line.public_mines is None:
            # 布局没有公开值：先围绕布局给出的角度/字高/锚点小范围试探，再考虑缓存。
            probed = _probe_clue(image, calibration, index, line, glyphs, threshold, radius)
            if probed is not None:
                reading = probed
                if probed.value is not None:
                    clue_probed += 1
        cached_value = count_cache.counts.get(reading.key)
        if line.public_mines is None and cached_value is not None and (
            reading.value is None or reading.confidence < LOW_CONFIDENCE_TEXT
        ):
            # 线索线的数值是关卡常量，不随旗或翻开变化。同一关此前已在可信帧上读到过，
            # 连续通关时这些字会变暗、置信度掉到阈值以下，这里沿用已确认的数值并留下原始读数。
            reading = ClueReading(
                reading.key,
                int(cached_value),
                reading.text,
                reading.pixel,
                reading.confidence,
                note=f"线索读数低置信（{reading.confidence:.2f}）或缺失，沿用本关已确认的数值",
                rotation_deg=reading.rotation_deg,
                box=reading.box,
                candidates=reading.candidates,
                rejected=reading.rejected,
                mask=reading.mask,
                source="cache",
                flags_in_scope=len(set(line.covered_ids) & flagged),
            )
            clue_fallback = True
        conflict_note = ""
        if line.public_mines is not None:
            # 布局公开值优先：画面读数只作为交叉验证的候选，不再按 OCR 置信度决定待复核。
            reading, conflict_note = _apply_public_clue(
                reading,
                line,
                len(set(line.covered_ids) & flagged),
                column_countdown,
            )
        clues[reading.key] = reading
        if reading.conflict:
            clue_conflict += 1
            review.append(
                ReviewItem(
                    "clue",
                    reading.key,
                    f"{conflict_note}（公开值 {reading.public_value}，"
                    f"画面候选 {reading.text or '未读出'}）",
                )
            )
            excluded.append(ReviewItem("clue", reading.key, "画面值与公开值冲突，未写入 Observation"))
        elif reading.value is None:
            review.append(ReviewItem("clue", reading.key, reading.note or "线索数值无法确认"))
        elif reading.source != "file" and reading.confidence < LOW_CONFIDENCE_TEXT and not reading.note:
            review.append(ReviewItem("clue", reading.key, f"线索读数置信度偏低 {reading.confidence:.2f}"))
            excluded.append(ReviewItem("clue", reading.key, "低置信线索未写入 Observation"))

    observation = _observation_from(tiles, clues, counts, excluded)
    tile_total = len(puzzle.tiles)
    unreadable = state_counts[TileState.UNREADABLE.value]
    opened = state_counts[TileState.OPENED.value]
    border_scores = [visual.border_fraction for visual in visuals.values()]
    # 已翻开与已插旗的格子都不参与轮廓核对：翻开的格子没有描边，旗子还会遮住格内与边缘。
    # 连续通关时这两类格会占多数，只拿真正未翻的格子判断“轮廓是否贴合画面”。
    border_checked = [
        visual.border_fraction
        for tile_id, visual in visuals.items()
        if tiles.get(tile_id) is not None and tiles[tile_id].state is TileState.UNOPENED
    ]
    misaligned = sum(1 for value in border_checked if value < 0.5)
    border_alarm = len(border_checked) >= 5 and misaligned / len(border_checked) > 0.3
    background_hits = sum(1 for visual in visuals.values() if visual.background_fraction > 0.5)
    # 残局仅剩少量未翻格，几条抗锯齿描边就能触发比例报警。
    # 只有本帧整盘投影仍准确时才解除描边报警，其他复核照常执行。
    center_check = None
    if border_alarm and not background_hits and not unreadable:
        center_check = recheck_centers(calibration, puzzle, image)
        border_alarm = center_check is None
    status = "ok"
    if tile_total and (border_alarm or background_hits / tile_total > 0.2):
        status = "recalibrate"
        review.append(
            ReviewItem(
                "frame",
                "board",
                f"格子轮廓与画面边界不对应（低边界占比 {misaligned}/{len(border_checked)}，"
                f"背景命中 {background_hits}）；画面可能不是该关卡或标定已失效",
            )
        )
    elif tile_total and unreadable / tile_total > 0.5:
        status = "recalibrate"
        review.append(ReviewItem("frame", "board", "超过一半格子无法确认，画面或标定可能不匹配"))
    elif review:
        status = "needs-review"

    # 只有整帧可信、且画面上没有旗时，界面读数才等于绝对雷数，可以入缓存。
    if status == "ok" and not flagged:
        clean = {
            key: reading.hud_value
            for key, reading in counts.items()
            if reading.hud_value is not None and reading.trusted
        }
        if clean and count_cache.record_clean(clean) and save_cache:
            count_cache.save()

    # 线索线的数值是关卡常量：整帧可信、且这一帧没有用到任何线索回退时，把它记进
    # 同一份缓存（键是 line:<索引>）。之后变暗或字形缺失的帧可以直接沿用。
    if status == "ok" and not clue_fallback:
        confirmed = {
            reading.key: int(reading.value)
            for reading in clues.values()
            if reading.value is not None
            and reading.source == "hud"
            and reading.confidence >= LOW_CONFIDENCE_TEXT
        }
        if confirmed and count_cache.record_clean(confirmed) and save_cache:
            count_cache.save()

    stats = {
        "tiles": tile_total,
        "opened": opened,
        "unopened": state_counts[TileState.UNOPENED.value],
        "flagged": state_counts[TileState.FLAGGED.value],
        "question": state_counts[TileState.QUESTION.value],
        "unreadable": unreadable,
        "clue_lines": len(puzzle.clue_lines),
        "clue_read": sum(1 for reading in clues.values() if reading.value is not None),
        "clue_public": sum(1 for reading in clues.values() if reading.source == "file"),
        "clue_probed": clue_probed,
        "clue_conflict": clue_conflict,
        "clue_rotated": sum(1 for reading in clues.values() if reading.rotation_deg),
        "counts_read": sum(1 for reading in counts.values() if reading.value is not None),
        "observation_tiles": len(observation.open_clues),
        "observation_clues": len(observation.clue_counts),
        "excluded": len(excluded),
        "border_mean": round(float(np.mean(border_scores)), 3) if border_scores else 0.0,
        "border_checked": len(border_checked),
        "misaligned_tiles": misaligned,
        "center_check": center_check,
        "background_hits": background_hits,
    }
    if count_layout is not None:
        stats["count_layout"] = count_layout
    return Recognition(
        puzzle_id=puzzle.id,
        client_size=size,
        theme=theme,
        calibration=calibration,
        tiles=tiles,
        clues=clues,
        counts=counts,
        review=tuple(review),
        observation=observation,
        stats=stats,
        status=status,
        excluded=tuple(excluded),
    )


def _observation_from(
    tiles: dict[str, TileReading],
    clues: dict[str, ClueReading],
    counts: dict[str, CountReading],
    excluded: Sequence[ReviewItem] = (),
) -> Observation:
    """只把通过复核的读数写进 ``Observation``；待复核项留在诊断字段。"""
    withheld = {(item.kind, item.id) for item in excluded}
    open_clues: dict[str, int | None] = {}
    for tile_id, reading in tiles.items():
        if reading.state is not TileState.OPENED or ("tile", tile_id) in withheld:
            continue
        if reading.text == "?":
            open_clues[tile_id] = None
        elif reading.value is not None:
            open_clues[tile_id] = reading.value
    clue_counts: dict[str, int] = {}
    for key, reading in clues.items():
        if reading.value is not None and ("clue", key) not in withheld:
            clue_counts[key] = reading.value
    for key, reading in counts.items():
        if reading.value is not None and ("count", key) not in withheld:
            clue_counts[key] = reading.value
    return Observation(open_clues, clue_counts, frozenset())


# ---- 模板自举 --------------------------------------------------------------


def learn_glyphs(
    puzzle: Puzzle,
    image: np.ndarray,
    calibration: Calibration,
    *,
    theme: Theme | None = None,
    store: GlyphStore | None = None,
    include_tiles: bool = True,
    include_clues: bool = True,
    count_expectations: dict[str, int] | None = None,
) -> tuple[GlyphStore, dict]:
    """用一帧已标定画面自举字符模板。

    标签来源：``.puz`` 的 ``HAS_MINE`` 推出的邻雷数、``SECRET`` 推出的问号、
    线索线的雷数，以及调用方显式给出的颜色计数期望值（``count_expectations``）。
    标签只在这一步使用，识别路径不读雷位。
    """
    theme = theme or DEFAULT_THEME
    store = store if store is not None else GlyphStore()
    added = {label: 0 for label in list("0123456789") + ["?"]}
    skipped = 0

    if include_tiles:
        visuals = tile_visuals(puzzle, image, calibration, theme)
        for tile in puzzle.tiles:
            visual = visuals.get(tile.id)
            if visual is None:
                continue
            state = classify_fill(visual.fill, visual.ring_fraction, visual.white_fraction, theme)
            if state is not TileState.OPENED:
                continue
            if tile.secret:
                expected = "?"
            else:
                expected = str(sum(1 for neighbor in puzzle.neighbors(tile.id) if neighbor.has_mine))
            groups = _glyph_like_groups(visual.text)
            if expected == "0":
                continue
            if len(groups) != len(expected):
                skipped += 1
                continue
            for group, label in zip(groups, expected):
                canvas = normalize_glyph(group)
                if canvas is None:
                    continue
                store.add_sample(label, canvas)
                added[label] = added.get(label, 0) + 1

    if include_clues:
        background_luma = luma(frame_background(image))
        for line in puzzle.clue_lines:
            expected = str(puzzle.mine_count(line.covered_ids))
            radius = _clue_radius(calibration, puzzle.clue_lines, line)
            size = max(8.0, calibration.label_height * (line.text_size_factor or 1.0))
            if line.bent or abs(math.degrees(float(line.text_rotation))) > 1.0:
                # 弯折/旋转线索：先按布局的旋转角把整块文字校正到水平，再按阅读顺序取字符。
                groups, _info = clue_glyph_groups(image, calibration, line, radius=radius)
            else:
                pixel = calibration.to_pixel(line.text_location[0], line.text_location[1])
                box = (pixel[0], pixel[1], size * 2.2, size * 1.5)
                groups = _groups_in_box(image, box, background_luma, size * 0.9, radius)
            if len(groups) != len(expected):
                skipped += 1
                continue
            for group, label in zip(groups, expected):
                canvas = normalize_glyph(group)
                if canvas is None:
                    continue
                store.add_sample(label, canvas)
                added[label] = added.get(label, 0) + 1

    if count_expectations:
        background_luma = luma(frame_background(image))
        for anchor in calibration.count_anchors:
            expected_value = count_expectations.get(anchor.key)
            if expected_value is None:
                continue
            expected = str(expected_value)
            box = anchor.box
            groups = _groups_in_box(image, box, background_luma, box[2] * 0.5)
            if len(groups) != len(expected):
                skipped += 1
                continue
            for group, label in zip(groups, expected):
                canvas = normalize_glyph(group)
                if canvas is None:
                    continue
                store.add_sample(label, canvas)
                added[label] = added.get(label, 0) + 1
            if len(groups) != len(expected):
                skipped += 1
                continue
            for group, label in zip(groups, expected):
                canvas = normalize_glyph(group)
                if canvas is None:
                    continue
                store.add_sample(label, canvas)
                added[label] = added.get(label, 0) + 1

    report = {"added": {key: value for key, value in added.items() if value}, "skipped": skipped}
    return store, report


def _groups_in_box(image: np.ndarray, box, background_luma: float, max_dx: float,
                   radius: float = math.inf) -> list[np.ndarray]:
    height, width = image.shape[:2]
    x, y, w, h = box
    x0 = max(0, int(round(x - w / 2)))
    x1 = min(width - 1, int(round(x + w / 2)))
    y0 = max(0, int(round(y - h / 2)))
    y1 = min(height - 1, int(round(y + h / 2)))
    if x1 <= x0 or y1 <= y0:
        return []
    sub = image[y0 : y1 + 1, x0 : x1 + 1].astype(np.float32)
    luminance = luma_array(sub)
    mask = luminance > background_luma + 45.0
    kept = []
    for group, (gx0, gy0, gx1, gy1) in component_boxes(mask):
        center_x = x0 + (gx0 + gx1) / 2.0
        if math.hypot(center_x - x, y0 + (gy0 + gy1) / 2.0 - y) > radius:
            continue
        if group.shape[0] < 0.4 * h:
            continue
        if abs(center_x - x) > max_dx:
            continue
        kept.append((center_x, group))
    kept.sort(key=lambda item: item[0])
    return [group for _center, group in kept]


__all__ = [
    "ClueReading",
    "CountReading",
    "Recognition",
    "RecognitionError",
    "ReviewItem",
    "TileReading",
    "TileState",
    "TileVisual",
    "classify_fill",
    "clue_glyph_groups",
    "learn_glyphs",
    "read_tile",
    "recognize",
    "tile_visual",
    "tile_visuals",
]
