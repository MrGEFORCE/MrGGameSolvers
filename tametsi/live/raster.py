"""多边形栅格化与亮度计算的共用小工具。"""

from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw

Point = tuple[float, float]
Window = tuple[int, int, int, int]  # x0, y0, x1, y1（含端点）


def polygon_window(polygon, shape) -> Window | None:
    """多边形在画面内需要的裁剪窗口；完全落在画面外时返回 ``None``。"""
    height, width = shape[:2]
    xs = [point[0] for point in polygon]
    ys = [point[1] for point in polygon]
    x0 = max(0, int(math.floor(min(xs))) - 1)
    x1 = min(width - 1, int(math.ceil(max(xs))) + 1)
    y0 = max(0, int(math.floor(min(ys))) - 1)
    y1 = min(height - 1, int(math.ceil(max(ys))) + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def rasterize(polygon, window: Window) -> np.ndarray:
    """把多边形画进窗口大小的布尔掩膜。"""
    x0, y0, x1, y1 = window
    canvas = Image.new("L", (x1 - x0 + 1, y1 - y0 + 1), 0)
    ImageDraw.Draw(canvas).polygon([(x - x0, y - y0) for x, y in polygon], fill=255)
    return np.asarray(canvas) > 127


def luminance(sub: np.ndarray) -> np.ndarray:
    """Rec.601 亮度，``sub`` 为 ``(H, W, 3)`` 的浮点数组。"""
    return sub @ np.array([0.299, 0.587, 0.114], dtype=np.float32)


__all__ = ["Window", "luminance", "polygon_window", "rasterize"]
