"""源坐标 → 客户区像素的相似变换标定。

模型只有一个统一缩放加平移（Tametsi 不旋转棋盘）::

    px = tx + scale * sx
    py = ty + scale * sy

标定入口：

- ``calibrate_from_pairs``：手工给出若干已知格中心在客户区里的像素位置。
  这是可复用的校准流程，也是本阶段的基准。
- ``calibrate_auto``：先按格子填充色做连通域，失败时改用「已翻开的深色格」
  与 ``.puz`` 的 ``REVEALED`` 集合配对。方便快速复核，但仍用同一套指标检查。

核对是独立于拟合的：

- 手工标定做留一交叉验证（用其余点拟合、预测被留下的点）。
- 自动标定报告最近邻残差。
- 始终检查每个格子的投影多边形内部是否仍是「格子填充」而不是背景，
  以及整盘轮廓是否落在客户区内。
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
from PIL import Image
from scipy import ndimage

from ..pos_det import Puzzle, Tile
from .raster import luminance as luma_array, polygon_window, rasterize
from .theme import DEFAULT_THEME, Theme

Point = tuple[float, float]
Box = tuple[float, float, float, float]  # x, y, w, h

# 默认保留抗锯齿边缘。窄缝把相邻格连起来时，去掉过渡色再拟合。
# 深灰已翻格 (51,51,51) 与背景 (20,0,35) 的最大通道差为 51。
FILL_THRESHOLDS = (18, 50)


class CalibrationError(RuntimeError):
    """标定点不足、退化或与画面不匹配。"""


@dataclass(frozen=True)
class CountAnchor:
    """颜色计数（棋盘外围的数字）在客户区里的读取框，手工标定。"""

    key: str
    box: Box

    def to_json(self) -> dict:
        return {"key": self.key, "box": [round(v, 3) for v in self.box]}

    @classmethod
    def from_json(cls, data: dict) -> "CountAnchor":
        box = tuple(float(v) for v in data["box"])
        if len(box) != 4:
            raise CalibrationError(f"计数锚点 {data.get('key')} 的 box 必须是 4 个数")
        return cls(str(data["key"]), box)  # type: ignore[arg-type]


@dataclass(frozen=True)
class Calibration:
    """一次标定的完整记录。"""

    puzzle_id: str
    client_size: tuple[int, int]
    scale: float
    offset: Point
    method: str = "auto"
    theme: str = "tametsi-default"
    label_height: float = 0.0
    seed_pairs: tuple[tuple[str, float, float], ...] = ()
    count_anchors: tuple[CountAnchor, ...] = ()
    validation: dict = field(default_factory=dict)
    puzzle_title: str = ""
    puzzle_path: str = ""
    created_at: str = ""

    # ---- 坐标变换 ---------------------------------------------------------

    def to_pixel(self, x: float, y: float) -> Point:
        return (self.offset[0] + self.scale * x, self.offset[1] + self.scale * y)

    def to_source(self, px: float, py: float) -> Point:
        return ((px - self.offset[0]) / self.scale, (py - self.offset[1]) / self.scale)

    def tile_polygon(self, tile: Tile) -> tuple[Point, ...]:
        return tuple(self.to_pixel(x, y) for x, y in tile.board_polygon)

    def tile_center(self, tile: Tile) -> Point:
        cx, cy = tile.center
        return self.to_pixel(cx, cy)

    def with_count_anchors(self, anchors: Iterable[CountAnchor]) -> "Calibration":
        return replace(self, count_anchors=tuple(anchors))

    def with_label_height(self, height: float) -> "Calibration":
        return replace(self, label_height=float(height))

    @property
    def matches_label(self) -> str:
        return f"{self.puzzle_id}_{self.client_size[0]}x{self.client_size[1]}"

    # ---- 序列化 -----------------------------------------------------------

    def to_json(self) -> dict:
        return {
            "version": 1,
            "puzzle_id": self.puzzle_id,
            "puzzle_title": self.puzzle_title,
            "puzzle_path": self.puzzle_path,
            "client_size": list(self.client_size),
            "scale": round(self.scale, 6),
            "offset": [round(self.offset[0], 6), round(self.offset[1], 6)],
            "method": self.method,
            "theme": self.theme,
            "label_height": round(self.label_height, 3),
            "seed_pairs": [
                {"tile_id": tile_id, "pixel": [round(px, 3), round(py, 3)]}
                for tile_id, px, py in self.seed_pairs
            ],
            "count_anchors": [anchor.to_json() for anchor in self.count_anchors],
            "validation": self.validation,
            "created_at": self.created_at,
        }

    @classmethod
    def from_json(cls, data: dict) -> "Calibration":
        return cls(
            puzzle_id=str(data["puzzle_id"]),
            client_size=(int(data["client_size"][0]), int(data["client_size"][1])),
            scale=float(data["scale"]),
            offset=(float(data["offset"][0]), float(data["offset"][1])),
            method=str(data.get("method", "unknown")),
            theme=str(data.get("theme", "tametsi-default")),
            label_height=float(data.get("label_height", 0.0)),
            seed_pairs=tuple(
                (str(pair["tile_id"]), float(pair["pixel"][0]), float(pair["pixel"][1]))
                for pair in data.get("seed_pairs", [])
            ),
            count_anchors=tuple(CountAnchor.from_json(item) for item in data.get("count_anchors", [])),
            validation=dict(data.get("validation", {})),
            puzzle_title=str(data.get("puzzle_title", "")),
            puzzle_path=str(data.get("puzzle_path", "")),
            created_at=str(data.get("created_at", "")),
        )


# ---- 拟合 -----------------------------------------------------------------


def fit_similarity(pairs: Sequence[tuple[Point, Point]]) -> tuple[float, Point]:
    """最小二乘拟合 ``pixel = offset + scale * source``。

    ``pairs`` 是 ``((sx, sy), (px, py))`` 的序列，至少 2 个且源点不能全部重合。
    """
    if len(pairs) < 2:
        raise CalibrationError("相似变换至少需要 2 个标定点")
    source = np.array([pair[0] for pair in pairs], dtype=np.float64)
    pixel = np.array([pair[1] for pair in pairs], dtype=np.float64)
    source_mean = source.mean(axis=0)
    pixel_mean = pixel.mean(axis=0)
    centered = source - source_mean
    denominator = float((centered * centered).sum())
    if denominator <= 1e-9:
        raise CalibrationError("标定点源坐标几乎重合，无法拟合缩放")
    scale = float((centered * (pixel - pixel_mean)).sum() / denominator)
    if not math.isfinite(scale) or scale <= 0:
        raise CalibrationError(f"拟合出的缩放非法: {scale}")
    offset = pixel_mean - scale * source_mean
    return scale, (float(offset[0]), float(offset[1]))


def residuals(calibration: Calibration, pairs: Sequence[tuple[Point, Point]]) -> list[float]:
    """每个标定点的像素残差。"""
    return [
        math.hypot(
            calibration.offset[0] + calibration.scale * source[0] - pixel[0],
            calibration.offset[1] + calibration.scale * source[1] - pixel[1],
        )
        for source, pixel in pairs
    ]


def leave_one_out(pairs: Sequence[tuple[Point, Point]]) -> list[float]:
    """留一交叉验证：用其余点拟合，预测被留下的那个点的误差（像素）。"""
    if len(pairs) < 3:
        return []
    errors = []
    for index in range(len(pairs)):
        subset = [pair for position, pair in enumerate(pairs) if position != index]
        try:
            scale, offset = fit_similarity(subset)
        except CalibrationError:
            continue
        source, pixel = pairs[index]
        errors.append(
            math.hypot(offset[0] + scale * source[0] - pixel[0], offset[1] + scale * source[1] - pixel[1])
        )
    return errors


# ---- 连通域检测 ------------------------------------------------------------


@dataclass(frozen=True)
class DetectedTile:
    center: Point
    area: float
    bbox: tuple[int, int, int, int]  # x0, y0, x1, y1（含端点）

    def to_json(self) -> dict:
        return {
            "center": [round(self.center[0], 2), round(self.center[1], 2)],
            "area": int(self.area),
            "bbox": list(self.bbox),
        }


def frame_background(
    image: np.ndarray,
    candidate: tuple[int, int, int] | None = None,
    *,
    timings: dict | None = None,
    probe: bool | None = None,
) -> tuple[int, int, int]:
    """画面主色，作为格子之间空隙的背景色。

    ``candidate`` 是「上一帧的背景色」（阶段 2B-4 的等价快路）：先精确统计这个 RGB 在当前
    帧的像素数，**严格过半**时它必然是众数（别的颜色最多剩不到一半），可以直接返回，
    省掉整帧打包 + ``np.unique`` 的排序。不过半就继续。

    ``probe`` 是阶段 3A-B 的精确候选统计：从上一帧背景色与抽样推荐的高频色里取少量候选，
    在当前帧逐色**精确计数**。只有当第一名严格领先其他所有候选，且其频数严格大于所有
    未统计像素数之和时，它才必然是全帧众数，此时直接返回；否则回落到整帧打包 +
    ``np.unique``。候选只用于加速，绝不直接采信上帧值或采样众数。``None`` 表示读
    ``TAMETSI_BG_PROBE``（未设置时取模块默认值）。

    ``timings`` 给出时填入 ``background``（总耗时）与 ``background_fast``（1 表示严格过半
    快路命中，0 表示未走或未命中）。走候选统计时另填 ``background_probe``（1 命中 / 0
    回落）、``background_mode``（``majority`` / ``probe`` / ``probe-fallback`` / ``unique``）
    以及互不重叠的 ``background_sample`` / ``background_pack`` / ``background_count`` 毫秒。
    所有路径的返回值与原始 ``np.unique`` 完全一致，平票仍取打包值最小者。
    """
    started = time.perf_counter()
    height, width = image.shape[:2]
    total = int(height) * int(width)
    if candidate is not None:
        hits = _count_rgb(image, candidate)
        if hits * 2 > total:
            if timings is not None:
                timings["background"] = round((time.perf_counter() - started) * 1000.0, 3)
                timings["background_fast"] = 1
                timings["background_mode"] = "majority"
            return (int(candidate[0]), int(candidate[1]), int(candidate[2]))
    if probe is None:
        probe = background_probe_enabled()
    if probe:
        found, packed, parts = _probe_mode(image, candidate, total)
        elapsed = round((time.perf_counter() - started) * 1000.0, 3)
        if found is not None:
            if timings is not None:
                timings["background"] = elapsed
                timings["background_fast"] = 0
                timings["background_probe"] = 1
                timings["background_mode"] = "probe"
                timings["background_sample"] = parts["sample"]
                timings["background_pack"] = parts["pack"]
                timings["background_count"] = parts["count"]
            return found
        if packed is not None:
            # 候选项没被证明：复用已经打好的包再跑原始统计，避免重复分配。
            values, counts = np.unique(packed, return_counts=True)
            value = int(values[int(np.argmax(counts))])
            result = ((value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF)
            if timings is not None:
                timings["background"] = round(
                    (time.perf_counter() - started) * 1000.0, 3
                )
                timings["background_fast"] = 0
                timings["background_probe"] = 0
                timings["background_mode"] = "probe-fallback"
                timings["background_sample"] = parts["sample"]
                timings["background_pack"] = parts["pack"]
                timings["background_count"] = parts["count"]
            return result
    pixels = image.reshape(-1, 3)
    packed = (
        pixels[:, 0].astype(np.int32) << 16
        | pixels[:, 1].astype(np.int32) << 8
        | pixels[:, 2].astype(np.int32)
    )
    values, counts = np.unique(packed, return_counts=True)
    value = int(values[int(np.argmax(counts))])
    result = ((value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF)
    if timings is not None:
        timings["background"] = round((time.perf_counter() - started) * 1000.0, 3)
        timings["background_fast"] = 0
        timings["background_mode"] = "unique"
    return result


#: 阶段 3A-B：候选统计的抽样步长与候选上限。先抽样推荐少量高频色，再在当前帧精确计数。
PROBE_SAMPLE_STRIDE = 4
PROBE_CANDIDATES = 7
#: 候选统计默认值；先用离线基准测量净收益，未证明收益时保持关闭。
DEFAULT_BACKGROUND_PROBE = False


def background_probe_enabled() -> bool:
    """``TAMETSI_BG_PROBE`` 未设置时取 :data:`DEFAULT_BACKGROUND_PROBE`。"""
    value = os.environ.get("TAMETSI_BG_PROBE")
    if value is None or not value.strip():
        return DEFAULT_BACKGROUND_PROBE
    return value.strip().lower() not in ("0", "false", "no", "off")


def _pack_rgb(color: tuple[int, int, int]) -> int:
    return (int(color[0]) << 16) | (int(color[1]) << 8) | int(color[2])


def _pack_pixels(pixels: np.ndarray) -> np.ndarray:
    pixels = pixels.reshape(-1, 3)
    return (
        pixels[:, 0].astype(np.int32) << 16
        | pixels[:, 1].astype(np.int32) << 8
        | pixels[:, 2].astype(np.int32)
    )


def _probe_mode(
    image: np.ndarray,
    candidate: tuple[int, int, int] | None,
    total: int,
) -> tuple[tuple[int, int, int] | None, np.ndarray | None, dict]:
    """精确候选统计；证明候选第一名是众数时返回它，否则返回 ``(None, packed, 分段)``。

    证明条件（缺一不可）：
    - 第一名频数 **严格大于** 其他每个候选的频数（平票不采信）；
    - 第一名频数 **严格大于** 所有未统计像素数之和（未统计=整帧减去各候选频数之和，
      候选已去重，不存在重复计数）。
    满足时任何其他颜色（候选内或候选外）都不可能是众数。
    """
    parts = {"sample": 0.0, "pack": 0.0, "count": 0.0}
    sampled = time.perf_counter()
    sample = image[::PROBE_SAMPLE_STRIDE, ::PROBE_SAMPLE_STRIDE]
    sample_packed = _pack_pixels(sample) if sample.size else np.empty(0, dtype=np.int32)
    if sample_packed.size:
        values, counts = np.unique(sample_packed, return_counts=True)
        order = np.argsort(-counts, kind="stable")[:PROBE_CANDIDATES]
        frequent = [int(value) for value in values[order]]
    else:
        frequent = []
    parts["sample"] = round((time.perf_counter() - sampled) * 1000.0, 3)

    packed_at = time.perf_counter()
    packed = _pack_pixels(image)
    parts["pack"] = round((time.perf_counter() - packed_at) * 1000.0, 3)

    counted = time.perf_counter()
    candidates: list[int] = []
    if candidate is not None:
        candidates.append(_pack_rgb(candidate))
    for value in frequent:
        if value not in candidates:
            candidates.append(value)
    if not candidates:
        parts["count"] = round((time.perf_counter() - counted) * 1000.0, 3)
        return None, packed, parts
    frequencies = [int(np.count_nonzero(packed == value)) for value in candidates]
    parts["count"] = round((time.perf_counter() - counted) * 1000.0, 3)

    leader_index = int(np.argmax(frequencies))
    leader = frequencies[leader_index]
    others = max(
        (value for index, value in enumerate(frequencies) if index != leader_index),
        default=0,
    )
    uninspected = int(total) - sum(frequencies)
    if leader > others and leader > uninspected:
        value = candidates[leader_index]
        return ((value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF), packed, parts
    return None, packed, parts


def _count_rgb(image: np.ndarray, color: tuple[int, int, int]) -> int:
    """精确统计某个 RGB 在整帧里的像素数（三通道逐次比较，比整帧打包排序快一个量级）。"""
    pixels = image.reshape(-1, 3)
    red, green, blue = (int(color[0]), int(color[1]), int(color[2]))
    mask = pixels[:, 0] == red
    mask &= pixels[:, 1] == green
    mask &= pixels[:, 2] == blue
    return int(np.count_nonzero(mask))


def _components(mask: np.ndarray, min_area: float) -> tuple[DetectedTile, ...]:
    labels, count = ndimage.label(mask)
    if count == 0:
        return ()
    areas = np.bincount(labels.ravel())
    areas = areas[1:] if len(areas) > 1 else np.array([])
    objects = ndimage.find_objects(labels)
    found = []
    for index, area in enumerate(areas, start=1):
        if area < min_area:
            continue
        slices = objects[index - 1]
        if slices is None:
            continue
        ys, xs = slices
        x0, y0 = int(xs.start), int(ys.start)
        x1, y1 = int(xs.stop) - 1, int(ys.stop) - 1
        found.append(
            DetectedTile(
                center=((x0 + x1) / 2.0, (y0 + y1) / 2.0),
                area=float(area),
                bbox=(x0, y0, x1, y1),
            )
        )
    found.sort(key=lambda item: item.area, reverse=True)
    return tuple(found)


def detect_tile_centers(
    image: np.ndarray,
    *,
    min_area_ratio: float = 0.3,
    background: tuple[int, int, int] | None = None,
    threshold: int = FILL_THRESHOLDS[0],
) -> tuple[DetectedTile, ...]:
    """按“与背景不同”的色差找连通域，返回格子候选（包围盒中心）。

    适合方格棋盘：格子之间有明显背景缝隙。只保留面积不小于最大连通域
    ``min_area_ratio`` 的部分，以此排除文字与装饰。
    """
    if background is None:
        background = frame_background(image)
    difference = np.abs(image.astype(np.int16) - np.array(background, dtype=np.int16)).max(axis=2)
    mask = difference > threshold
    detected = _components(mask, 0.0)
    if not detected:
        return ()
    largest = detected[0].area
    return tuple(item for item in detected if item.area >= max(60.0, largest * min_area_ratio))


def detect_flat_centers(image: np.ndarray) -> tuple[DetectedTile, ...]:
    """只保留 3×3 邻域颜色平坦的格内像素，切断细缝和悬停描边形成的连接。"""
    rgb = image[:, :, :3]
    size = (3, 3, 1)
    spread = ndimage.maximum_filter(rgb, size=size) - ndimage.minimum_filter(rgb, size=size)
    difference = np.abs(rgb.astype(np.int16) - frame_background(rgb)).max(axis=2)
    return _components((spread.max(axis=2) <= 8) & (difference > 18), 60)


def detect_dark_tiles(image: np.ndarray, *, min_area: float = 120.0) -> tuple[DetectedTile, ...]:
    """找「已翻开的深灰格」：亮度低且几乎没有色度。

    异形拼贴（如 Girih）里格子彼此贴边，按色差找连通域会把整盘连成一片；
    改用深色已翻格当种子点更稳。
    """
    pixels = image.astype(np.float32)
    luminance = luma_array(pixels)
    spread = pixels.max(axis=2) - pixels.min(axis=2)
    mask = (luminance < 100.0) & (spread < 20.0)
    return _components(mask, min_area)


def _polygon_area(points: Sequence[Point]) -> float:
    total = 0.0
    for index, (x1, y1) in enumerate(points):
        x2, y2 = points[(index + 1) % len(points)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def _project(centers: np.ndarray, scale: float, offset: Point) -> np.ndarray:
    return centers * scale + np.array(offset, dtype=np.float64)


def _icp(
    source: np.ndarray,
    detected: np.ndarray,
    scale: float,
    offset: Point,
    *,
    iterations: int = 8,
) -> tuple[float, Point, np.ndarray, np.ndarray]:
    for _ in range(iterations):
        projected = _project(source, scale, offset)
        distances = np.linalg.norm(projected[:, None, :] - detected[None, :, :], axis=2)
        nearest = distances.argmin(axis=1)
        pairs = [(tuple(source[i]), tuple(detected[nearest[i]])) for i in range(len(source))]
        scale, offset = fit_similarity(pairs)
    projected = _project(source, scale, offset)
    distances = np.linalg.norm(projected[:, None, :] - detected[None, :, :], axis=2)
    nearest = distances.argmin(axis=1)
    return scale, offset, nearest, distances[np.arange(len(source)), nearest]


def _estimate_label_height(calibration: Calibration, puzzle: Puzzle) -> float:
    heights = [tile.size[1] * calibration.scale for tile in puzzle.tiles]
    order = sorted(heights)
    median = order[len(order) // 2] if order else 0.0
    return round(median * 0.46, 2)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _median_tile_size(calibration: Calibration, puzzle: Puzzle) -> float:
    sizes = []
    for tile in puzzle.tiles:
        polygon = calibration.tile_polygon(tile)
        xs = [point[0] for point in polygon]
        ys = [point[1] for point in polygon]
        sizes.append(min(max(xs) - min(xs), max(ys) - min(ys)))
    return float(np.median(sizes)) if sizes else 0.0


# ---- 标定入口 --------------------------------------------------------------


def _finalize(
    puzzle: Puzzle,
    image: np.ndarray,
    scale: float,
    offset: Point,
    method: str,
    theme: str,
    seed_pairs: Sequence[tuple[str, float, float]],
    count_anchors: Sequence[CountAnchor],
    label_height: float | None,
    puzzle_path: str | Path | None,
    detected: Sequence[DetectedTile] | None,
    extra_validation: dict | None = None,
) -> Calibration:
    calibration = Calibration(
        puzzle_id=puzzle.id,
        client_size=(int(image.shape[1]), int(image.shape[0])),
        scale=scale,
        offset=offset,
        method=method,
        theme=theme,
        seed_pairs=tuple(seed_pairs),
        count_anchors=tuple(count_anchors),
        puzzle_title=puzzle.title,
        puzzle_path=str(puzzle_path or puzzle.source or ""),
        created_at=_now(),
    )
    calibration = calibration.with_label_height(
        label_height if label_height is not None else _estimate_label_height(calibration, puzzle)
    )
    validation = validate_calibration(calibration, puzzle, image, detected=detected)
    if extra_validation:
        validation.update(extra_validation)
        validation["ok"] = bool(validation.get("ok")) and not any(
            extra_validation.get(key) for key in ("holdout_over_tolerance",)
        )
    return replace(calibration, validation=validation)


def calibrate_from_pairs(
    puzzle: Puzzle,
    image: np.ndarray,
    pairs: Sequence[tuple[str, float, float]],
    *,
    theme: str = "tametsi-default",
    count_anchors: Sequence[CountAnchor] = (),
    label_height: float | None = None,
    puzzle_path: str | Path | None = None,
) -> Calibration:
    """用手工给出的 (格子 ID, 客户区像素 x, y) 拟合，并做留一交叉验证。"""
    if len(pairs) < 2:
        raise CalibrationError("手工标定至少需要 2 个格子")
    source_pixels = []
    seed = []
    for tile_id, px, py in pairs:
        tile = puzzle.tile_or_none(tile_id)
        if tile is None:
            raise CalibrationError(f"标定点引用了未知格子 {tile_id}")
        source_pixels.append((tile.center, (float(px), float(py))))
        seed.append((tile_id, float(px), float(py)))
    scale, offset = fit_similarity(source_pixels)
    errors = leave_one_out(source_pixels)
    extra = {}
    if errors:
        extra = {
            "holdout_pairs": len(errors),
            "holdout_max_px": round(max(errors), 3),
            "holdout_mean_px": round(float(np.mean(errors)), 3),
            "holdout_over_tolerance": max(errors) > 3.0,
        }
    return _finalize(
        puzzle,
        image,
        scale,
        offset,
        "manual-pairs",
        theme,
        seed,
        count_anchors,
        label_height,
        puzzle_path,
        detect_tile_centers(image),
        extra,
    )


def calibrate_auto(
    puzzle: Puzzle,
    image: np.ndarray,
    *,
    theme: str = "tametsi-default",
    count_anchors: Sequence[CountAnchor] = (),
    label_height: float | None = None,
    puzzle_path: str | Path | None = None,
) -> Calibration:
    """自动标定：填充色连通域优先，异形棋盘改用已翻开的深色格做种子。"""
    for threshold in FILL_THRESHOLDS:
        attempt = _try_fill_components(puzzle, image, threshold)
        if attempt is not None:
            break
    method = "auto-fill-components"
    detected = attempt[3] if attempt else None
    if attempt is None:
        attempt = _try_revealed_seeds(puzzle, image)
        method = "auto-revealed-seeds"
        detected = None
    if (attempt is None and str(puzzle.source).startswith("preset:")
            and image.shape[:2] == (768, 1024) and len(puzzle.tiles) >= 3):
        # 主线预设使用原画布坐标。每个投影格心都必须在本帧找到实测对应点。
        flat = detect_flat_centers(image)
        if len(flat) >= len(puzzle.tiles):
            fixed = _finalize(
                puzzle, image, 1.0, (-0.5, -0.5), "auto-preset-interiors", theme,
                (), count_anchors, label_height, puzzle_path, flat,
            )
            if fixed.validation["ok"] and fixed.validation["within_tolerance"] == len(puzzle.tiles):
                return fixed
    if attempt is None and not str(puzzle.source).startswith("preset:") and len(puzzle.tiles) >= 3:
        # 额外关的文件坐标与游戏画布有平移和缩放。拼接处描边相连时，
        # 用平坦内区的点云半径估算初始缩放，再拟合每个格心。
        flat = detect_flat_centers(image)
        if len(flat) >= len(puzzle.tiles):
            source = np.array([tile.center for tile in puzzle.tiles], dtype=float)
            targets = np.array([item.center for item in flat], dtype=float)
            spread = np.mean((source - source.mean(axis=0)) ** 2)
            if spread > 1e-9:
                scale = math.sqrt(np.mean((targets - targets.mean(axis=0)) ** 2) / spread)
                offset = tuple(targets.mean(axis=0) - scale * source.mean(axis=0))
                scale, offset, nearest, distance = _icp(source, targets, scale, offset)
                if len(set(nearest)) == len(source) and distance.max() <= 2.0:
                    fitted = _finalize(
                        puzzle, image, scale, offset, "auto-extra-interiors", theme,
                        (), count_anchors, label_height, puzzle_path, flat,
                    )
                    if fitted.validation["ok"]:
                        return fitted
    if attempt is None:
        raise CalibrationError(
            "自动标定失败：填充色连通域、已翻开深色格和格内区域均未与布局对齐。"
            "请用 --ids ... --interactive 或 --pairs 手工标定。"
        )
    scale, offset, seed_pairs, _ = attempt
    return _finalize(
        puzzle,
        image,
        scale,
        offset,
        method,
        theme,
        seed_pairs,
        count_anchors,
        label_height,
        puzzle_path,
        detected,
        extra_validation={"fill_threshold": threshold} if detected else None,
    )


def _try_fill_components(puzzle: Puzzle, image: np.ndarray, threshold: int):
    tiles = len(puzzle.tiles)
    if tiles < 3:
        return None
    areas = [_polygon_area(tile.board_polygon) for tile in puzzle.tiles]
    if min(areas) <= 0:
        return None
    # 混合拼贴的小格也要参与对齐。第 4 关菱形面积仅为八边形的 21%。
    # 给抗锯齿和边框留出余量，等大格沿用原来的 30% 门槛。
    area_ratio = min(0.3, 0.7 * min(areas) / max(areas))
    detected = detect_tile_centers(image, min_area_ratio=area_ratio, threshold=threshold)
    if len(detected) < max(3, 0.6 * tiles):
        return None
    source = np.array([tile.center for tile in puzzle.tiles], dtype=np.float64)
    targets = np.array([item.center for item in detected], dtype=np.float64)
    source_area = float(np.median(areas))
    detected_area = float(np.median([item.area for item in detected]))
    if source_area <= 0 or detected_area <= 0:
        return None
    if area_ratio < 0.3 and str(puzzle.source).startswith("preset:") and image.shape[:2] == (768, 1024):
        # 主线布局已按游戏画布导出。不要让新纳入的文字、装饰干扰初始中心和缩放。
        scale, offset = 1.0, (-0.5, -0.5)
    else:
        scale = math.sqrt(detected_area / source_area)
        offset = tuple((targets.mean(axis=0) - scale * source.mean(axis=0)).tolist())
    scale, offset, nearest, distance = _icp(source, targets, scale, offset)
    if len(set(nearest.tolist())) < 0.6 * len(source):
        return None
    median_size = float(np.median([min(tile.size) for tile in puzzle.tiles])) * scale
    if distance.max() > max(2.0, 0.15 * median_size):
        return None
    seed = tuple(
        (puzzle.tiles[index].id, float(targets[nearest[index]][0]), float(targets[nearest[index]][1]))
        for index in range(min(3, len(source)))
    )
    return scale, offset, seed, detected


def _try_revealed_seeds(puzzle: Puzzle, image: np.ndarray):
    revealed = [tile for tile in puzzle.tiles if tile.revealed]
    seeds = detect_dark_tiles(image)
    if len(revealed) < 3 or len(seeds) != len(revealed):
        return None
    source = np.array([tile.center for tile in revealed], dtype=np.float64)
    targets = np.array([item.center for item in seeds], dtype=np.float64)
    width_pix = targets[:, 0].max() - targets[:, 0].min()
    height_pix = targets[:, 1].max() - targets[:, 1].min()
    width_src = source[:, 0].max() - source[:, 0].min()
    height_src = source[:, 1].max() - source[:, 1].min()
    ratios = []
    if width_src > 1e-6:
        ratios.append(width_pix / width_src)
    if height_src > 1e-6:
        ratios.append(height_pix / height_src)
    if not ratios:
        return None
    scale = min(ratios)
    offset = tuple((targets.mean(axis=0) - scale * source.mean(axis=0)).tolist())
    scale, offset, nearest, distance = _icp(source, targets, scale, offset)
    if len(set(nearest.tolist())) < len(source):
        return None
    median_size = float(np.median([min(tile.size) for tile in revealed])) * scale
    if distance.max() > max(2.0, 0.15 * median_size):
        return None
    seed = tuple(
        (revealed[index].id, float(targets[nearest[index]][0]), float(targets[nearest[index]][1]))
        for index in range(len(source))
    )
    return scale, offset, seed, None


# ---- 核对 ------------------------------------------------------------------


def recheck_centers(calibration: Calibration, puzzle: Puzzle, image: np.ndarray) -> dict | None:
    """弱描边时用本帧复核原投影。只接受整盘格心都在容差内的结果。"""
    for threshold in (None, *FILL_THRESHOLDS):
        centers = (detect_flat_centers(image) if threshold is None else
                   detect_tile_centers(image, min_area_ratio=0.0, threshold=threshold))
        if len(centers) < len(puzzle.tiles):
            continue
        current = validate_calibration(calibration, puzzle, image, detected=centers)
        if not current["ok"]:
            continue
        if current.get("within_tolerance") == len(puzzle.tiles):
            return current
        # 异形格的平坦内区会因描边和像素取整偏心。仅在本帧整盘填充完好、
        # 平均误差很小且至少九成格心已通过时，允许少数格心多半像素误差。
        if (threshold is None and not current["tiles_below_fill_count"]
                and current["residual_mean_px"] <= 1.0
                and current["within_tolerance"] >= 0.9 * len(puzzle.tiles)
                and current["residual_max_px"] <= 2.5):
            relaxed = validate_calibration(calibration, puzzle, image, detected=centers, tolerance_px=2.5)
            if relaxed["within_tolerance"] == len(puzzle.tiles):
                relaxed["within_2px"] = current["within_tolerance"]
                return relaxed
    return None


def validate_calibration(
    calibration: Calibration,
    puzzle: Puzzle,
    image: np.ndarray,
    *,
    tolerance_px: float = 2.0,
    detected: Sequence[DetectedTile] | None = None,
    theme: Theme = DEFAULT_THEME,
) -> dict:
    """核对投影：格内填充覆盖、整盘轮廓、以及可选的最近邻残差。"""
    height, width = image.shape[:2]
    background = frame_background(image)
    background_array = np.array(background, dtype=np.int16)
    report: dict = {
        "client_size": [int(width), int(height)],
        "puzzle_tiles": len(puzzle.tiles),
    }

    coverages = []
    outside = []
    centers_inside = 0
    for tile in puzzle.tiles:
        polygon = calibration.tile_polygon(tile)
        xs = [point[0] for point in polygon]
        ys = [point[1] for point in polygon]
        if min(xs) < -1 or min(ys) < -1 or max(xs) > width + 1 or max(ys) > height + 1:
            outside.append(tile.id)
            continue
        center = calibration.tile_center(tile)
        if _point_in_polygon(center[0], center[1], polygon):
            centers_inside += 1
        window = polygon_window(polygon, image.shape)
        if window is None:
            coverages.append(0.0)
            continue
        mask = rasterize(polygon, window)
        inner = ndimage.binary_erosion(mask, iterations=2)
        if inner.sum() < 10:
            inner = mask
        x0, y0, x1, y1 = window
        sub = image[y0 : y1 + 1, x0 : x1 + 1].astype(np.int16)
        difference = np.abs(sub - background_array).max(axis=2)
        coverages.append(float((difference[inner] > 18).mean()))

    report["interior_fill_mean"] = round(float(np.mean(coverages)), 4) if coverages else 0.0
    report["interior_fill_min"] = round(float(np.min(coverages)), 4) if coverages else 0.0
    report["tiles_below_fill"] = [
        puzzle.tiles[index].id for index, value in enumerate(coverages) if value < 0.9
    ][:20]
    report["tiles_below_fill_count"] = sum(1 for value in coverages if value < 0.9)
    report["tiles_outside_client"] = outside[:20]
    report["tiles_outside_count"] = len(outside)
    report["centers_inside_polygon"] = centers_inside

    if detected:
        targets = np.array([item.center for item in detected], dtype=np.float64)
        source = np.array([tile.center for tile in puzzle.tiles], dtype=np.float64)
        projected = _project(source, calibration.scale, calibration.offset)
        distances = np.linalg.norm(projected[:, None, :] - targets[None, :, :], axis=2)
        nearest = distances.argmin(axis=1)
        per_tile = distances[np.arange(len(source)), nearest]
        worst_index = np.argsort(-per_tile)[:5]
        report.update(
            {
                "detected_tiles": len(detected),
                "residual_mean_px": round(float(per_tile.mean()), 3),
                "residual_max_px": round(float(per_tile.max()), 3),
                "within_1px": int((per_tile <= 1.0).sum()),
                "within_tolerance": int((per_tile <= tolerance_px).sum()),
                "tolerance_px": tolerance_px,
                "worst_tiles": [
                    {
                        "tile_id": puzzle.tiles[int(index)].id,
                        "residual_px": round(float(per_tile[int(index)]), 3),
                    }
                    for index in worst_index
                ],
            }
        )

    report["ok"] = (
        not outside
        and centers_inside == len(puzzle.tiles)
        and report["interior_fill_mean"] >= 0.95
        and report["tiles_below_fill_count"] <= max(1, len(puzzle.tiles) // 50)
    )
    return report


def _point_in_polygon(x: float, y: float, polygon: Sequence[Point]) -> bool:
    inside = False
    count = len(polygon)
    for index in range(count):
        ax, ay = polygon[index]
        bx, by = polygon[(index + 1) % count]
        if (ay > y) != (by > y):
            if x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
    return inside


# ---- 存取 ------------------------------------------------------------------


def calibration_path(puzzle_id: str, client_size: tuple[int, int], root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else Path(__file__).resolve().parent / ".local-data" / "calibration"
    return base / f"{puzzle_id}_{client_size[0]}x{client_size[1]}.json"


def save_calibration(calibration: Calibration, path: str | Path | None = None) -> Path:
    target = Path(path) if path is not None else calibration_path(calibration.puzzle_id, calibration.client_size)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(calibration.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def load_calibration(path: str | Path) -> Calibration:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Calibration.from_json(data)


# ---- 手工点选（可选交互） --------------------------------------------------


def interactive_pick(
    image: np.ndarray,
    tile_ids: Sequence[str],
    *,
    title: str = "手工标定：依次点击指定格子中心",
    max_view: tuple[int, int] = (1100, 760),
) -> list[tuple[str, float, float]]:
    """在 Tkinter 窗口里按给定顺序点击格子中心，返回 ``(格子 ID, px, py)``。

    依次点击 ``tile_ids`` 里的格子；按 Enter 或关闭窗口结束，Backspace 撤销上一个点。
    """
    import tkinter as tk

    from PIL import ImageTk

    height, width = image.shape[:2]
    scale = min(1.0, max_view[0] / width, max_view[1] / height)
    view_width, view_height = int(width * scale), int(height * scale)
    pil = Image.fromarray(image)
    if scale != 1.0:
        pil = pil.resize((view_width, view_height), Image.LANCZOS)

    root = tk.Tk()
    root.title(title)
    canvas = tk.Canvas(root, width=view_width, height=view_height, highlightthickness=0)
    canvas.pack()
    photo = ImageTk.PhotoImage(pil)
    canvas.create_image(0, 0, image=photo, anchor="nw")
    canvas.image = photo  # type: ignore[attr-defined]

    status = tk.StringVar()
    tk.Label(root, textvariable=status, anchor="w", justify="left").pack(fill="x")
    picks: list[tuple[str, float, float]] = []
    marks: list[int] = []

    def refresh() -> None:
        remaining = tile_ids[len(picks)] if len(picks) < len(tile_ids) else None
        if remaining is None:
            status.set("已点完全部格子，按 Enter 完成。")
        else:
            status.set(f"请点击格子 {remaining}（第 {len(picks) + 1}/{len(tile_ids)} 个）")

    def on_click(event) -> None:
        if len(picks) >= len(tile_ids):
            status.set("点数已足够，按 Enter 完成；Backspace 撤销。")
            return
        tile_id = tile_ids[len(picks)]
        picks.append((tile_id, event.x / scale, event.y / scale))
        marks.append(
            canvas.create_oval(event.x - 5, event.y - 5, event.x + 5, event.y + 5, outline="#00ff88", width=2)
        )
        marks.append(canvas.create_text(event.x + 8, event.y, text=tile_id, fill="#00ff88", anchor="w"))
        refresh()

    def on_undo(_event=None) -> None:
        if not picks:
            return
        picks.pop()
        for _ in range(2):
            if marks:
                canvas.delete(marks.pop())
        refresh()

    canvas.bind("<Button-1>", on_click)
    root.bind("<Return>", lambda _event: root.destroy())
    root.bind("<Escape>", lambda _event: root.destroy())
    root.bind("<BackSpace>", on_undo)
    refresh()
    root.mainloop()
    return picks


__all__ = [
    "Calibration",
    "CalibrationError",
    "CountAnchor",
    "DetectedTile",
    "calibrate_auto",
    "calibrate_from_pairs",
    "calibration_path",
    "detect_dark_tiles",
    "detect_tile_centers",
    "fit_similarity",
    "frame_background",
    "interactive_pick",
    "leave_one_out",
    "load_calibration",
    "residuals",
    "save_calibration",
    "validate_calibration",
]
