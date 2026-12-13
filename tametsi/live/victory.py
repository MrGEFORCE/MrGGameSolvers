"""胜利画面识别。

从游戏可执行文件里的绘制逻辑实测得到：局中背景填充 ``BGCOLOR=(20,0,35)``；
一旦进入胜利状态 ``State.WON_GAME``，``Drawer.fillBG()`` 会改用
``WIN_BG=(230,240,255)`` 填充整个客户区，并在右侧中部画一个半透明三角按钮
（``drawWonButton``）。

阶段 4 起同时要求两类证据，缺一不可：

1. **背景**：客户区四角接近 ``WIN_BG`` 的占比与外圈边框带占比；
2. **界面**：右侧中部三角按钮区域里的蓝色像素占比。

只有背景达标、但整屏纯色（没有按钮）的画面会被判为非胜利——这条用于拒绝
“纯 ``WIN_BG`` 截图/合成帧”；正常棋盘背景是 ``NORMAL_BG``，两项都不达标。
被遮挡时按钮区域被覆盖，同样不会通过。

只有达到阈值才报告“已确认胜利”；画面模糊、被遮挡或只是浅色主题都不会通过。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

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
]
