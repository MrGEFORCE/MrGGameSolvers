"""没有手工读取框时，自动定位右侧 HUD 的总数与颜色计数。

手工标定（``Calibration.count_anchors``）优先：只要存在任何一条锚点，识别流程就完全
按锚点读，不会调用本模块。没有锚点时，这里按画面自己找行：

1. 只在棋盘投影右侧的条带里找像素：亮度明显高于背景，或者有明显色度（暗色变体）。
2. 连通域按字符尺寸过滤（高度像数字、宽高比像数字），再按纵向重叠聚成行；
   整行必须是 1-4 个高度相近的字符，宽高比不能像装饰图标。
3. 每行取字符核心像素的中位色。只在右上角接受近白色的总数行；其余颜色按**色度**（各通道除以最大
   通道）与布局里 ``color_groups`` 的颜色比对——HUD 会把同一色系的颜色画亮/画暗，
   只比色度就能容忍这类明暗变化。
4. 只有唯一对上的行才作为读数框输出；对不上、对上多行、被画面边缘裁切、行高明显
   异常（可能被遮挡）的键都扣下，并在 ``withheld`` 里写明原因。

扣下的键仍会以 ``CountReading(value=None)`` 出现在识别结果里（``source="unlocated"``），
所以界面与验收脚本能说清楚“缺的是哪一行、为什么扣下”，求解器则看不到它。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage

from ..pos_det import Puzzle
from .calibration import Calibration, CountAnchor, frame_background
from .raster import luminance as luma_array
from .theme import chroma_spread, luma

# 单个字符的尺寸过滤（1024x768 客户区实测数字高约 20px；留出缩放与两位数的余量）。
CHAR_MIN_HEIGHT = 7
CHAR_MAX_HEIGHT = 44
CHAR_MIN_WIDTH = 2
CHAR_MAX_ASPECT = 2.8
# 整行：最多 4 位数字，宽高比上限用来排除装饰图标。
ROW_MAX_CHARS = 4
ROW_MAX_ASPECT = 5.0
ROW_MIN_HEIGHT_RATIO = 0.6
# 色度（归一化 RGB）匹配阈值：紫色 92,0,156 画亮成 144,0,234 时距离约 0.03。
COLOR_TOLERANCE = 0.30
COLOR_MARGIN = 0.06
NEUTRAL_SPREAD = 30
NEUTRAL_MIN_LUMA = 140
# Tametsi 把总数右对齐到画布右侧 40px，普通行与角标行的顶部为 40px / 80px。
# 给实际字形留余量，同时排除教程里棋盘下方的白字。
HUD_RIGHT_INSET = 40
HUD_RIGHT_TOLERANCE = 26
TOTAL_MAX_TOP = 120


@dataclass(frozen=True)
class HudRow:
    """一条候选计数行（是否对上键都保留，便于诊断）。"""

    box: tuple[float, float, float, float]
    bbox: tuple[int, int, int, int]
    color: tuple[int, int, int]
    key: str | None = None
    kind: str = "unknown"
    distance: float | None = None
    note: str = ""
    candidates: tuple[str, ...] = ()

    def to_json(self) -> dict:
        data = {
            "box": [round(v, 2) for v in self.box],
            "bbox": list(self.bbox),
            "color": list(self.color),
            "key": self.key,
            "kind": self.kind,
        }
        if self.distance is not None:
            data["distance"] = round(self.distance, 3)
        if self.note:
            data["note"] = self.note
        return data


@dataclass(frozen=True)
class HudLayout:
    """一次自动定位的结果：可读的行、扣下的键与原因。"""

    rows: tuple[HudRow, ...] = ()
    anchors: tuple[CountAnchor, ...] = ()
    withheld: dict[str, str] = field(default_factory=dict)
    strip: tuple[int, int, int, int] = (0, 0, 0, 0)
    notes: tuple[str, ...] = ()

    def to_json(self) -> dict:
        return {
            "strip": list(self.strip),
            "rows": [row.to_json() for row in self.rows],
            "anchors": [anchor.to_json() for anchor in self.anchors],
            "withheld": dict(sorted(self.withheld.items())),
            "notes": list(self.notes),
        }


# ---- 颜色 ------------------------------------------------------------------


# 额外关卡（``.puz``）的颜色组写的是颜色名，主线预设写的是 ARGB 整数。
# 这张表只在“画面里取不到该颜色组的格子颜色”时兜底；实际优先用画面取样的颜色。
NAME_COLORS: dict[str, tuple[int, int, int]] = {
    "RED": (216, 40, 37),
    "ORANGE": (234, 139, 37),
    "YELLOW": (218, 210, 0),
    "GREEN": (112, 214, 55),
    "BLUE": (82, 179, 255),
    "INDIGO": (69, 69, 234),
    "VIOLET": (144, 0, 234),
    "PINK": (234, 51, 234),
}


# 游戏 draw.ColorPresets 的 TILE_*_DARK 棋盘色对应标准 HUD 色。
# 深色版的色相也有变化，单靠亮度归一化无法覆盖绿色和蓝色。
DARK_TO_HUD = {
    (165, 20, 16): NAME_COLORS["RED"],
    (191, 100, 23): NAME_COLORS["ORANGE"],
    (194, 187, 0): NAME_COLORS["YELLOW"],
    (22, 158, 15): NAME_COLORS["GREEN"],
    (55, 114, 204): NAME_COLORS["BLUE"],
    (39, 39, 169): NAME_COLORS["INDIGO"],
    (92, 0, 156): NAME_COLORS["VIOLET"],
    (181, 22, 181): NAME_COLORS["PINK"],
}


def group_color(value: str) -> tuple[int, int, int] | None:
    """布局颜色：ARGB 有符号整数（如 ``-1428502``）或颜色名（如 ``VIOLET``）。"""
    text = str(value).strip()
    if not text:
        return None
    try:
        packed = int(text, 0) & 0xFFFFFF
    except ValueError:
        return NAME_COLORS.get(text.upper())
    return ((packed >> 16) & 0xFF, (packed >> 8) & 0xFF, packed & 0xFF)



def chromaticity(color: tuple[int, int, int]) -> tuple[float, float, float] | None:
    """按最大通道归一化；全黑返回 ``None``。"""
    peak = max(int(v) for v in color)
    if peak <= 0:
        return None
    return (color[0] / peak, color[1] / peak, color[2] / peak)


def color_distance(left: tuple[int, int, int], right: tuple[int, int, int]) -> float:
    """两个颜色的色度距离（0 表示同色相，明暗不影响）。"""
    a = chromaticity(left)
    b = chromaticity(right)
    if a is None or b is None:
        return 9.0
    return max(abs(a[index] - b[index]) for index in range(3))


def sampled_group_color(
    group,
    visuals: dict | None,
    theme,
) -> tuple[int, int, int] | None:
    """从画面里该颜色组还未翻开的格子取填充色中位数。

    HUD 的数字与该组格子的绘制颜色同源，取样比布局里的声明更能跟上明暗变化；
    覆盖格都已经翻开/插旗时返回 ``None``，由调用方退回布局颜色。
    """
    if not visuals:
        return None
    fills = []
    for tile_id in group.covered_ids:
        visual = visuals.get(tile_id)
        if visual is None:
            continue
        if chroma_spread(visual.fill) > theme.chromatic_spread:
            fills.append(visual.fill)
    if not fills:
        return None
    merged = np.median(np.array(fills, dtype=np.float32), axis=0)
    return (int(round(merged[0])), int(round(merged[1])), int(round(merged[2])))


def expected_keys(
    puzzle: Puzzle,
    visuals: dict | None = None,
    theme=None,
) -> list[tuple[str, str, tuple[int, int, int] | None]]:
    """该关 HUD 应当出现的行：``(键, 类型, 参考颜色)``；总数行颜色为 ``None``。"""
    keys: list[tuple[str, str, tuple[int, int, int] | None]] = [("total", "total", None)]
    for index, group in enumerate(puzzle.color_groups):
        color = None
        if theme is not None:
            color = sampled_group_color(group, visuals, theme)
        if color is None:
            color = group_color(group.color)
        keys.append((f"color:{index}", "color", color))
    return keys


# ---- 定位 ------------------------------------------------------------------


def _components(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
    labels, count = ndimage.label(mask)
    if not count:
        return []
    objects = ndimage.find_objects(labels)
    found: list[tuple[int, int, int, int]] = []
    for index, slices in enumerate(objects, start=1):
        if slices is None:
            continue
        height = slices[0].stop - slices[0].start
        width = slices[1].stop - slices[1].start
        if height < CHAR_MIN_HEIGHT or height > CHAR_MAX_HEIGHT:
            continue
        if width < CHAR_MIN_WIDTH or width > CHAR_MAX_ASPECT * height:
            continue
        area = int((labels[slices] == index).sum())
        if area < 0.12 * height * width:
            continue
        found.append((int(slices[1].start), int(slices[0].start), int(slices[1].stop - 1), int(slices[0].stop - 1)))
    return found


def _row_groups(boxes: list[tuple[int, int, int, int]]) -> list[list[tuple[int, int, int, int]]]:
    """按纵向重叠把字符聚成行；同一行内相邻字符的横向距离不能太大。"""
    rows: list[list[tuple[int, int, int, int]]] = []
    for box in sorted(boxes, key=lambda item: (item[1] + item[3]) / 2.0):
        x0, y0, x1, y1 = box
        height = y1 - y0 + 1
        placed = False
        for row in rows:
            rx0 = min(item[0] for item in row)
            rx1 = max(item[2] for item in row)
            ry0 = min(item[1] for item in row)
            ry1 = max(item[3] for item in row)
            overlap = min(y1, ry1) - max(y0, ry0) + 1
            row_height = ry1 - ry0 + 1
            if overlap < 0.5 * min(height, row_height):
                continue
            gap = max(rx0 - x1 - 1, x0 - rx1 - 1)
            if gap > max(height, row_height):
                continue
            row.append(box)
            placed = True
            break
        if not placed:
            rows.append([box])
    return rows


def _row_bbox(row: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    return (
        min(item[0] for item in row),
        min(item[1] for item in row),
        max(item[2] for item in row),
        max(item[3] for item in row),
    )


def _row_color(image: np.ndarray, row: list[tuple[int, int, int, int]], background_luma: float) -> tuple[int, int, int]:
    """取字符核心像素的中位色；跳过抗锯齿边缘，避免混进背景色。"""
    values = []
    height = image.shape[0]
    for x0, y0, x1, y1 in row:
        sub = image[max(0, y0) : min(height, y1 + 1), max(0, x0) : min(image.shape[1], x1 + 1)].astype(np.float32)
        if sub.size == 0:
            continue
        luminance = luma_array(sub)
        spread = sub.max(axis=2) - sub.min(axis=2)
        core = (luminance > background_luma + 60.0) | (spread > 55.0)
        selected = sub[core] if core.any() else sub.reshape(-1, 3)
        values.append(np.median(selected, axis=0))
    if not values:
        return (0, 0, 0)
    merged = np.median(np.stack(values), axis=0)
    return (int(round(merged[0])), int(round(merged[1])), int(round(merged[2])))


def _strip(puzzle: Puzzle, calibration: Calibration, image: np.ndarray) -> tuple[int, int, int, int]:
    """只搜索右上计数区，避免右下角音符与某个颜色组同时匹配。"""
    height, width = image.shape[:2]
    # 首行可能因规则图标下移，各颜色行间隔约 40 px，预留字符高度和行距余量。
    bottom = min(height * 2 // 3, TOTAL_MAX_TOP + CHAR_MAX_HEIGHT + 48 * len(puzzle.color_groups))
    right = 0.0
    for tile in puzzle.tiles:
        for x, _y in calibration.tile_polygon(tile):
            right = max(right, x)
    left = int(round(right)) + 4
    if left >= width - 8:
        return (width, 0, width, bottom)
    return (max(0, left), 0, width, bottom)


def locate_hud(
    image: np.ndarray,
    puzzle: Puzzle,
    calibration: Calibration,
    *,
    background_luma: float | None = None,
    visuals: dict | None = None,
    theme=None,
) -> HudLayout:
    """在棋盘右侧找计数行，返回锚点与扣下原因。"""
    if background_luma is None:
        background_luma = luma(frame_background(image))
    strip = _strip(puzzle, calibration, image)
    x0, y0, x1, y1 = strip
    keys = expected_keys(puzzle, visuals, theme)
    if x1 - x0 < 16:
        return HudLayout(
            withheld={key: "棋盘右侧没有可读区域（棋盘的投影包围盒已顶到客户区右边缘）" for key, _kind, _ in keys},
            strip=strip,
        )
    sub = image[y0:y1, x0:x1].astype(np.float32)
    luminance = luma_array(sub)
    spread = sub.max(axis=2) - sub.min(axis=2)
    mask = (luminance > background_luma + 40.0) | (
        (spread > 45.0) & (luminance > background_luma + 18.0)
    )
    boxes = [
        (bx + x0, by + y0, bx2 + x0, by2 + y0)
        for bx, by, bx2, by2 in _components(mask)
    ]
    groups = _row_groups(boxes)
    rows: list[HudRow] = []
    notes: list[str] = []
    for row in groups:
        bbox = _row_bbox(row)
        # 白色和彩色计数共用右边界，棋盘旁边的斜线索不参与颜色匹配。
        if abs(bbox[2] - (x1 - HUD_RIGHT_INSET)) > HUD_RIGHT_TOLERANCE:
            continue
        height = bbox[3] - bbox[1] + 1
        width = bbox[2] - bbox[0] + 1
        if len(row) > ROW_MAX_CHARS or width > ROW_MAX_ASPECT * height:
            continue
        heights = [item[3] - item[1] + 1 for item in row]
        if max(heights) > 1.6 * min(heights):
            notes.append(f"({bbox[0]},{bbox[1]}) 一行里的字符高度差异过大，按装饰忽略")
            continue
        color = _row_color(image, row, background_luma)
        neutral = max(color) - min(color) <= NEUTRAL_SPREAD and max(color) >= NEUTRAL_MIN_LUMA
        if neutral and bbox[1] > TOTAL_MAX_TOP:
            continue
        rows.append(
            HudRow(
                box=(bbox[0] + (width - 1) / 2.0, bbox[1] + (height - 1) / 2.0, max(32.0, width + 22.0), max(28.0, height + 16.0)),
                bbox=bbox,
                color=color,
                kind="total" if neutral else "unknown",
            )
        )
    # 彩色计数在总数下方。总数缺失时仍可读取颜色行，不猜测总数的位置。
    totals = [row for row in rows if row.kind == "total"]
    if len(totals) == 1:
        rows = [row for row in rows if row.kind == "total" or row.bbox[1] > totals[0].bbox[3]]
    if not rows:
        return HudLayout(
            withheld={key: "棋盘右侧没有找到像计数行的一组数字" for key, _kind, _ in keys},
            strip=strip,
            notes=tuple(notes),
        )
    # 行高基准：同帧计数行的高度应当接近；明显偏矮的行可能是被遮挡或被画面边缘裁切。
    median_height = float(np.median([row.bbox[3] - row.bbox[1] + 1 for row in rows]))
    height_image, width_image = image.shape[:2]
    for index, row in enumerate(rows):
        bx0, by0, bx1, by1 = row.bbox
        clipped = bx0 <= 0 or by0 <= 0 or bx1 >= width_image - 1 or by1 >= height_image - 1
        short = (by1 - by0 + 1) < ROW_MIN_HEIGHT_RATIO * median_height
        note = ""
        if clipped:
            note = "计数行贴到画面边缘，读数可能被裁切"
        elif short:
            note = "该行字符明显比其他计数行矮，可能被遮挡或裁切"
        # 颜色归类
        color = row.color
        if row.kind == "total":
            # 白色数字：总数行。该关只有一条总数约束，直接归键。
            rows[index] = HudRow(row.box, row.bbox, color, key="total", kind="total", note=note)
            continue
        distances = []
        for key, kind, target in keys:
            if target is None:
                continue
            distance = color_distance(color, target)
            if target in DARK_TO_HUD:
                distance = min(distance, color_distance(color, DARK_TO_HUD[target]))
            distances.append((distance, key, kind))
        if not distances:
            rows[index] = HudRow(row.box, row.bbox, color, key=None, kind="unknown", note=note)
            continue
        distances.sort()
        best_distance, best_key, best_kind = distances[0]
        if best_distance > COLOR_TOLERANCE:
            rows[index] = HudRow(row.box, row.bbox, color, key=None, kind="unknown", note=note)
            continue
        ambiguous = len(distances) > 1 and distances[1][0] - best_distance < COLOR_MARGIN
        if ambiguous:
            candidates = tuple(
                key for distance, key, _kind in distances if distance - best_distance < COLOR_MARGIN
            )
            rows[index] = HudRow(
                row.box, row.bbox, color, key=None, kind="unknown",
                distance=best_distance,
                note=note or f"颜色同时接近 {' / '.join(candidates)}，无法确定对应关系",
                candidates=candidates,
            )
            continue
        rows[index] = HudRow(
            row.box, row.bbox, color, key=best_key, kind=best_kind,
            distance=best_distance, note=note,
        )
    return _resolve(rows, keys, strip, tuple(notes))


def _resolve(
    rows: list[HudRow],
    keys: list[tuple[str, str, tuple[int, int, int] | None]],
    strip: tuple[int, int, int, int],
    notes: tuple[str, ...],
) -> HudLayout:
    """把行归到具体键：唯一对上才算读数，其余扣下并给原因。"""
    by_key: dict[str, list[HudRow]] = {key: [] for key, _kind, _ in keys}
    unmatched: list[HudRow] = []
    for row in rows:
        if row.candidates:
            for key in row.candidates:
                by_key.setdefault(key, []).append(row)
        elif row.key is None:
            unmatched.append(row)
        else:
            by_key.setdefault(row.key, []).append(row)
    withheld: dict[str, str] = {}
    anchors: list[CountAnchor] = []
    unresolved: list[str] = []
    for key, kind, target in keys:
        candidates = by_key.get(key, [])
        if not candidates:
            if kind == "total":
                withheld[key] = "右侧没有找到近白色的总数行"
            elif target is not None:
                withheld[key] = (
                    f"右侧没有找到颜色为 #{target[0]:02X}{target[1]:02X}{target[2]:02X} 的计数行"
                    "（可能被遮挡，或该颜色组不参与 HUD 显示）"
                )
            else:
                # 只有这种“连参考颜色都没有”的键才允许按排除法兜底。
                withheld[key] = "布局里这个颜色组的颜色无法解析"
                unresolved.append(key)
            continue
        if len(candidates) > 1 or candidates[0].candidates:
            where = "、".join(f"({row.bbox[0]},{row.bbox[1]})" for row in candidates)
            withheld[key] = f"右侧有 {len(candidates)} 行都匹配 {key}（{where}），无法确定读取哪一行"
            continue
        row = candidates[0]
        if row.note:
            withheld[key] = row.note
            continue
        anchors.append(CountAnchor(key, row.box))
    if len(unresolved) == 1 and len(unmatched) == 1:
        row = unmatched[0]
        if max(row.color) - min(row.color) > NEUTRAL_SPREAD and not row.note:
            # 只剩一个颜色组没对上、也只剩一行有颜色的数字：按排除法唯一确定。
            key = unresolved[0]
            del withheld[key]
            anchors.append(CountAnchor(key, row.box))
            notes = notes + (f"{key} 按排除法对应到 ({row.bbox[0]},{row.bbox[1]}) 的计数行",)
            unmatched = []
    if unmatched:
        detail = "、".join(
            f"({row.bbox[0]},{row.bbox[1]}) 颜色 #{row.color[0]:02X}{row.color[1]:02X}{row.color[2]:02X} 未对上颜色组"
            for row in unmatched
        )
        for key in list(withheld):
            if withheld[key].startswith("右侧没有找到"):
                withheld[key] = f"{withheld[key]}；另有 {len(unmatched)} 行数字没有对上（{detail}）"
        notes = notes + (f"未归类计数行 {len(unmatched)} 行：{detail}",)
    return HudLayout(
        rows=tuple(rows),
        anchors=tuple(anchors),
        withheld=withheld,
        strip=strip,
        notes=notes,
    )


__all__ = [
    "HudLayout",
    "HudRow",
    "chromaticity",
    "color_distance",
    "expected_keys",
    "group_color",
    "locate_hud",
]
