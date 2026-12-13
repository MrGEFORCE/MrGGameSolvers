"""胜利画面识别。

局中背景为 NORMAL_BG，胜利后变为 WIN_BG。主线 100 和 Extra 行尾没有右侧箭头。
已绑定关卡按格子多边形外的背景色判胜。无布局的独立探针保留箭头检查。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw

WIN_BG = (230, 240, 255)
NORMAL_BG = (20, 0, 35)
DEFAULT_TOLERANCE = 26
CORNER_THRESHOLD = 0.50
MIN_BRIGHT_CORNERS = 3
BORDER_THRESHOLD = 0.35
# 右侧三角按钮：实测真实胜利帧该区域蓝色占比 0.13（阶段 3 固定小框为 0.25）。
WIN_BUTTON_THRESHOLD = 0.04
# 整屏几乎全是 WIN_BG（没有按钮）时，即便角落全部达标也不认。
UNIFORM_FRACTION = 0.995


@dataclass(frozen=True)
class VictoryDetection:
    confirmed: bool
    score: float
    detail: str
    samples: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "confirmed": self.confirmed,
            "score": round(self.score, 4),
            "detail": self.detail,
            "samples": self.samples,
        }


def _near_fraction(patch: np.ndarray, color: tuple[int, int, int], tolerance: int) -> float:
    if patch.size == 0:
        return 0.0
    difference = np.abs(patch.astype(np.int16) - np.array(color, dtype=np.int16)).max(axis=2)
    return float((difference <= tolerance).mean())


def _luma(rgb: tuple[float, float, float]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def background_victory(frame: np.ndarray, puzzle, calibration) -> VictoryDetection | None:
    """在已绑定画布上按棋盘外的背景色判胜，无需 OCR、HUD 或箭头。"""
    # 先稀疏采样，普通深色帧不必绘制掩膜。用较小色差排除纯白和浅灰旗位。
    step = 8
    rgb = frame[::step, ::step, :3].astype(np.int16)
    light = np.max(np.abs(rgb - np.asarray(WIN_BG, dtype=np.int16)), axis=2) <= 10
    if light.sum() < 32:
        return None
    mask = Image.new("L", (rgb.shape[1], rgb.shape[0]), 0)
    draw = ImageDraw.Draw(mask)
    for tile in puzzle.tiles:
        points = [(round(x / step), round(y / step)) for x, y in calibration.tile_polygon(tile)]
        draw.polygon(points, fill=1)
    outside = np.asarray(mask) == 0
    pixels = rgb[outside]
    if len(pixels) < 32:
        return None
    # 标题、边缘数字和按钮也在棋盘外，取占多数的背景样本计算均色。
    matches = light[outside]
    fraction = float(matches.mean())
    if fraction < 0.55:
        return None
    mean = pixels[matches].mean(axis=0).round(1).tolist()
    return VictoryDetection(True, fraction, f"棋盘外胜利背景 {fraction:.1%}，均色 {mean}",
                            {"background_fraction": fraction, "background_rgb": mean,
                             "background_samples": len(pixels)})


def victory_visible(frame: np.ndarray) -> bool:
    """快速排除普通深色棋盘。胜利至少有三个亮角，因而顶部必有一个亮角。"""
    height, width = frame.shape[:2]
    patch = max(10, min(width, height) // 18)
    y, margin = max(8, height // 24), max(8, width // 24)
    return any(
        _near_fraction(frame[y:y + patch, x:x + patch], WIN_BG, DEFAULT_TOLERANCE)
        >= CORNER_THRESHOLD
        for x in (margin, width - margin - patch)
    ) and detect_victory(frame).confirmed


def detect_victory(
    frame: np.ndarray,
    *,
    win_bg: tuple[int, int, int] = WIN_BG,
    tolerance: int = DEFAULT_TOLERANCE,
) -> VictoryDetection:
    """判断一帧客户区是否是胜利画面；返回可序列化的检测记录。"""
    if frame.ndim != 3 or frame.shape[2] < 3:
        return VictoryDetection(False, 0.0, "画面不是三通道 RGB")
    height, width = frame.shape[:2]
    if width < 120 or height < 120:
        return VictoryDetection(False, 0.0, f"客户区过小 {width}x{height}，无法判断")

    patch = max(10, min(width, height) // 18)
    margin_x = max(8, width // 24)
    margin_y = max(8, height // 24)
    boxes = {
        "top_left": (margin_y, margin_y),
        "top_right": (margin_y, width - margin_x - patch),
        "bottom_left": (height - margin_y - patch, margin_x),
        "bottom_right": (height - margin_y - patch, width - margin_x - patch),
    }
    corners: dict[str, float] = {}
    for name, (y, x) in boxes.items():
        corners[name] = round(_near_fraction(frame[y : y + patch, x : x + patch], win_bg, tolerance), 4)

    band_x = max(4, int(width * 0.08))
    band_y = max(4, int(height * 0.08))
    border = np.concatenate(
        [
            frame[:band_y].reshape(-1, 3),
            frame[height - band_y :].reshape(-1, 3),
            frame[band_y : height - band_y, :band_x].reshape(-1, 3),
            frame[band_y : height - band_y, width - band_x :].reshape(-1, 3),
        ]
    )
    border_fraction = round(_near_fraction(border.reshape(-1, 1, 3), win_bg, tolerance), 4)

    # 右侧中部三角按钮：按比例取框，窗口尺寸变化时仍能覆盖按钮。
    button_x0 = int(width * 0.90)
    button_x1 = max(button_x0 + 1, int(width * 0.985))
    button_y0 = int(height * 0.44)
    button_y1 = max(button_y0 + 1, int(height * 0.56))
    button = frame[button_y0:button_y1, button_x0:button_x1]
    if button.size:
        blue = button.astype(np.int16)
        button_fraction = round(
            float(
                (
                    (blue[:, :, 2] - blue[:, :, 0] > 25)
                    & (blue[:, :, 2] > 90)
                ).mean()
            ),
            4,
        )
        button_pixels = int(
            (
                (blue[:, :, 2] - blue[:, :, 0] > 25)
                & (blue[:, :, 2] > 90)
            ).sum()
        )
    else:
        button_fraction = 0.0
        button_pixels = 0

    bright_corners = sum(1 for value in corners.values() if value >= CORNER_THRESHOLD)
    overall = frame.reshape(-1, 1, 3)
    overall_fraction = round(_near_fraction(overall, win_bg, tolerance), 4)
    mean_rgb = tuple(float(value) for value in frame.reshape(-1, 3).mean(axis=0))
    uniform = overall_fraction >= UNIFORM_FRACTION
    background_ok = bright_corners >= MIN_BRIGHT_CORNERS and border_fraction >= BORDER_THRESHOLD
    button_ok = button_fraction >= WIN_BUTTON_THRESHOLD
    samples = {
        "corners": corners,
        "bright_corners": bright_corners,
        "border_fraction": border_fraction,
        "overall_fraction": overall_fraction,
        "win_button_fraction": button_fraction,
        "win_button_pixels": button_pixels,
        "win_button_box": [button_x0, button_y0, button_x1, button_y1],
        "uniform": uniform,
        "mean_rgb": [round(value, 1) for value in mean_rgb],
        "mean_luma": round(_luma(mean_rgb), 1),
    }
    confirmed = background_ok and button_ok and not uniform
    if confirmed:
        detail = (
            f"胜利画面：{bright_corners}/4 个角接近 WIN_BG，外圈占比 {border_fraction:.2f}，"
            f"右侧按钮占比 {button_fraction:.2f}"
        )
    elif background_ok and not button_ok:
        detail = (
            f"非胜利画面：背景接近 WIN_BG（亮角 {bright_corners}/4，外圈 {border_fraction:.2f}），"
            f"但右侧没有三角按钮证据（占比 {button_fraction:.2f} < {WIN_BUTTON_THRESHOLD}）；"
            "疑似纯色画面或按钮被遮挡"
        )
    else:
        detail = (
            f"非胜利画面：亮角 {bright_corners}/4，外圈占比 {border_fraction:.2f}，"
            f"整体占比 {overall_fraction:.2f}，按钮占比 {button_fraction:.2f}"
        )
    score = border_fraction * 0.5 + (bright_corners / 4.0) * 0.3 + min(button_fraction, 0.25)
    return VictoryDetection(confirmed, score, detail, samples)


__all__ = [
    "BORDER_THRESHOLD",
    "CORNER_THRESHOLD",
    "NORMAL_BG",
    "VictoryDetection",
    "WIN_BG",
    "WIN_BUTTON_THRESHOLD",
    "detect_victory",
    "background_victory",
]
