"""输出原始截图、叠加图与可重放 JSON，并构造求解器可用的 ``Observation``。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ..pos_det import Puzzle
from ..solver import Observation
from .calibration import (
    Calibration,
    calibration_path,
    calibrate_auto,
    load_calibration,
    save_calibration,
)
from .glyphs import GlyphStore
from .recognize import Recognition, TileState, recognize
from .theme import DEFAULT_THEME, Theme
from .window import WindowInfo

DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / ".local-data" / "output"


@dataclass
class AnalysisResult:
    """一帧画面的完整分析结果。"""

    puzzle: Puzzle
    frame: np.ndarray
    calibration: Calibration
    recognition: Recognition
    window: WindowInfo | None = None
    frame_source: str = ""
    generated_at: str = ""

    @property
    def status(self) -> str:
        return self.recognition.status

    def to_json(self) -> dict:
        recognition = self.recognition
        observation = recognition.observation
        return {
            "version": 2,
            "generated_at": self.generated_at,
            "status": recognition.status,
            "trusted": recognition.trusted,
            "frame": {
                "source": self.frame_source,
                "width": int(self.frame.shape[1]),
                "height": int(self.frame.shape[0]),
                "background": list(_background(self.frame, self.recognition)),
            },
            "window": self.window.to_json() if self.window is not None else None,
            "puzzle": {
                "path": self.puzzle.source,
                "id": self.puzzle.id,
                "title": self.puzzle.title,
                "tiles": len(self.puzzle.tiles),
                "clue_lines": len(self.puzzle.clue_lines),
                "color_groups": len(self.puzzle.color_groups),
            },
            "theme": recognition.theme.to_json(),
            "calibration": self.calibration.to_json(),
            "tiles": {tile_id: reading.to_json() for tile_id, reading in recognition.tiles.items()},
            "flags": sorted(recognition.flags),
            "clue_lines": {key: reading.to_json() for key, reading in recognition.clues.items()},
            "clue_counts": {key: reading.to_json() for key, reading in recognition.counts.items()},
            "review": [item.to_json() for item in recognition.review],
            "excluded": [item.to_json() for item in recognition.excluded],
            # 阶段 2B-2：这一帧的逐格增量判定（没有走增量时不写，保持旧 reading.json 的形状）。
            **({"incremental": recognition.incremental} if recognition.incremental else {}),
            # 阶段 2B-3：这一帧采用了多少格提前识别的候选（没有候选时不写）。
            **({"advance": recognition.advance} if recognition.advance else {}),
            "observation": {
                "open_clues": {
                    tile_id: value for tile_id, value in sorted(observation.open_clues.items())
                },
                "clue_counts": {key: value for key, value in sorted(observation.clue_counts.items())},
                "confirmed_mines": sorted(observation.confirmed_mines),
            },
            "summary": recognition.stats,
        }


def _background(image: np.ndarray, recognition: Recognition | None = None) -> tuple[int, int, int]:
    """画面主色：识别时已经算过就直接用，避免序列化时再跑一遍全图 ``np.unique``。"""
    if recognition is not None and recognition.background is not None:
        return recognition.background
    from .calibration import frame_background

    return frame_background(image)


# ---- 标定选择 --------------------------------------------------------------


def resolve_calibration(
    puzzle: Puzzle,
    image: np.ndarray,
    *,
    path: str | Path | None = None,
    auto: bool = True,
    theme: Theme = DEFAULT_THEME,
    count_anchors=(),
    save: bool = True,
) -> Calibration:
    """按显式路径或默认路径取标定；没有就自动标定（并落盘）。"""
    size = (int(image.shape[1]), int(image.shape[0]))
    if path is not None:
        calibration = load_calibration(path)
        if calibration.puzzle_id != puzzle.id:
            raise ValueError(f"标定文件属于 {calibration.puzzle_id}，与 {puzzle.id} 不一致")
        if tuple(calibration.client_size) != size:
            raise ValueError(
                f"标定记录客户区 {tuple(calibration.client_size)}，当前画面 {size}；请重新校准"
            )
        return calibration
    default_path = calibration_path(puzzle.id, size)
    if default_path.is_file():
        return load_calibration(default_path)
    siblings = sorted(default_path.parent.glob(f"{puzzle.id}_*.json"))
    if siblings:
        sizes = [path.stem.rsplit("_", 1)[-1] for path in siblings]
        raise ValueError(
            f"已有标定 {sizes} 与当前画面 {size[0]}x{size[1]} 不一致；请用当前画面重新校准"
        )
    if not auto:
        raise ValueError(f"没有找到标定文件 {default_path}，且未启用自动标定")
    calibration = calibrate_auto(puzzle, image, theme=theme.name, count_anchors=count_anchors)
    if save:
        save_calibration(calibration)
    return calibration


def analyze(
    puzzle: Puzzle,
    image: np.ndarray,
    *,
    info: WindowInfo | None = None,
    calibration: Calibration | None = None,
    theme: Theme = DEFAULT_THEME,
    glyphs: GlyphStore | None = None,
    auto_calibrate: bool = True,
    frame_source: str = "",
    count_cache=None,
    save_cache: bool = True,
    column_countdown: bool = False,
    cache=None,
    advance=None,
    background_hint: tuple[int, int, int] | None = None,
    background_probe: bool | None = None,
) -> AnalysisResult:
    """标定（如需要）+ 识别，返回可序列化的结果。

    ``cache`` 是阶段 2B-2 的会话级逐格增量缓存；不给就整帧全读。
    ``advance`` 是阶段 2B-3 的「标雷期间提前识别」候选；不给就不采用任何候选。
    ``background_hint`` 是阶段 2B-4 的背景色候选（上一帧主色），严格过半才采信。
    ``background_probe`` 是阶段 3A-B 的候选精确统计，只在严格过半没命中时尝试。
    """
    if calibration is None:
        calibration = resolve_calibration(puzzle, image, auto=auto_calibrate, theme=theme)
    recognition = recognize(
        puzzle,
        image,
        calibration,
        theme=theme,
        glyphs=glyphs,
        count_cache=count_cache,
        save_cache=save_cache,
        column_countdown=column_countdown,
        cache=cache,
        advance=advance,
        background_hint=background_hint,
        background_probe=background_probe,
    )
    return AnalysisResult(
        puzzle=puzzle,
        frame=image,
        calibration=calibration,
        recognition=recognition,
        window=info,
        frame_source=frame_source,
        generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
    )


def build_observation(recognition: Recognition) -> Observation:
    """已经由 ``recognize`` 构造；此函数用于显式重建（不做额外猜测）。"""
    return recognition.observation


# ---- 叠加图 ----------------------------------------------------------------


def _font(size: int):
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


_STATE_COLORS = {
    TileState.UNOPENED: (150, 150, 150),
    TileState.OPENED: (0, 220, 130),
    TileState.FLAGGED: (255, 235, 120),
    TileState.QUESTION: (255, 170, 40),
    TileState.UNREADABLE: (235, 70, 70),
}


def render_overlay(result: AnalysisResult) -> Image.Image:
    """在原始画面上画出格子轮廓、格子 ID、读数、线索锚点与计数读取框。"""
    base = Image.fromarray(result.frame).convert("RGB")
    draw = ImageDraw.Draw(base)
    recognition = result.recognition
    calibration = result.calibration
    withheld = {(item.kind, item.id) for item in recognition.excluded}

    tile_heights = []
    for tile in result.puzzle.tiles:
        polygon = calibration.tile_polygon(tile)
        if not polygon:
            continue
        tile_heights.append(max(point[1] for point in polygon) - min(point[1] for point in polygon))
    tile_height = float(np.median(tile_heights)) if tile_heights else 24.0
    id_font = _font(max(7, int(tile_height * 0.20)))
    value_font = _font(max(9, int(tile_height * 0.34)))

    for tile in result.puzzle.tiles:
        reading = recognition.tiles.get(tile.id)
        polygon = calibration.tile_polygon(tile)
        if reading is None:
            continue
        color = _STATE_COLORS.get(reading.state, (200, 200, 200))
        draw.polygon(polygon, outline=color, width=max(1, int(tile_height * 0.04)))
        xs = [point[0] for point in polygon]
        ys = [point[1] for point in polygon]
        x0, y0 = min(xs), min(ys)
        x1, y1 = max(xs), max(ys)
        draw.text((x0 + 2, y0 + 1), tile.id, font=id_font, fill=(255, 255, 255), stroke_width=1,
                  stroke_fill=(0, 0, 0))
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        label = ""
        if reading.state is TileState.OPENED:
            label = reading.text if reading.text is not None else str(reading.value)
            if reading.text == "":
                label = "0"
        elif reading.state is TileState.FLAGGED:
            label = "F"
        elif reading.state is TileState.QUESTION:
            label = "?"
        elif reading.state is TileState.UNREADABLE:
            label = "!"
        if label:
            if ("tile", tile.id) in withheld:
                label += "*"
                color = (255, 120, 120)
            draw.text((cx, cy), label, font=value_font, fill=color, anchor="mm", stroke_width=1,
                      stroke_fill=(0, 0, 0))

    anchor_font = _font(max(9, int(tile_height * 0.30)))
    for index, line in enumerate(result.puzzle.clue_lines):
        key = f"line:{index}"
        reading = recognition.clues.get(key)
        pixel = calibration.to_pixel(line.text_location[0], line.text_location[1])
        x, y = pixel
        draw.ellipse((x - 3, y - 3, x + 3, y + 3), outline=(255, 210, 0), width=2)
        text = reading.text if reading and reading.text else "?"
        color = (255, 210, 0) if reading and reading.value is not None else (255, 90, 90)
        if reading is not None and reading.source != "hud":
            # 采用布局公开值/缓存值：画出采用值与来源，画面 OCR 候选只留在诊断 JSON 里。
            text = f"{reading.value}[{reading.source}]"
        if reading is not None and reading.conflict:
            color = (235, 70, 70)
        if ("clue", key) in withheld:
            text += "*"
            color = (255, 120, 120)
        draw.text((x + 5, y), text, font=anchor_font, fill=color, anchor="lm", stroke_width=1,
                  stroke_fill=(0, 0, 0))

    for key, reading in recognition.counts.items():
        x, y, w, h = reading.box
        color = (255, 210, 0) if reading.value is not None else (255, 90, 90)
        if reading.value is None:
            label = f"{key}=?"
        elif reading.flags_in_scope:
            label = f"{key}={reading.hud_value}->{reading.value}"
        else:
            label = f"{key}={reading.value}"
        if ("count", key) in withheld:
            label += "*"
            color = (255, 120, 120)
        draw.rectangle((x - w / 2, y - h / 2, x + w / 2, y + h / 2), outline=color, width=2)
        draw.text((x - w / 2, y - h / 2 - 2), label, font=anchor_font,
                  fill=color, anchor="lb", stroke_width=1, stroke_fill=(0, 0, 0))

    _draw_header(draw, result)
    return base


def _draw_header(draw: ImageDraw.ImageDraw, result: AnalysisResult) -> None:
    recognition = result.recognition
    calibration = result.calibration
    lines = [
        f"{result.puzzle.title}  [{result.puzzle.id}]",
        f"client {result.frame.shape[1]}x{result.frame.shape[0]}  scale={calibration.scale:.6f}  "
        f"offset=({calibration.offset[0]:.3f}, {calibration.offset[1]:.3f})",
        f"calib={calibration.method}  theme={recognition.theme.name}  status={recognition.status}",
        f"opened {recognition.stats['opened']}  flagged {recognition.stats['flagged']}  "
        f"question {recognition.stats['question']}  unreadable {recognition.stats['unreadable']}  "
        f"review {len(recognition.review)}",
    ]
    font = _font(13)
    padding = 6
    widths = []
    height = 0
    for line in lines:
        box = draw.textbbox((0, 0), line, font=font)
        widths.append(box[2] - box[0])
        height += (box[3] - box[1]) + 4
    panel_width = max(widths) + padding * 2
    panel_height = height + padding * 2
    draw.rectangle((4, 4, 4 + panel_width, 4 + panel_height), fill=(0, 0, 0))
    y = 4 + padding
    for line in lines:
        draw.text((4 + padding, y), line, font=font, fill=(230, 230, 230))
        y += 17


# ---- 落盘 ------------------------------------------------------------------


def _timestamp_slug() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def write_report(
    result: AnalysisResult,
    out_dir: str | Path | None = None,
    *,
    save_frame: bool = True,
    overlay: bool = True,
) -> dict[str, str]:
    """写出原始画面、叠加图与 JSON，返回各文件路径。"""
    target = Path(out_dir) if out_dir is not None else (
        DEFAULT_OUTPUT_ROOT / result.puzzle.id / _timestamp_slug()
    )
    target.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}
    if save_frame:
        frame_path = target / "frame.png"
        Image.fromarray(result.frame).save(frame_path)
        written["frame"] = str(frame_path)
    if overlay:
        overlay_path = target / "overlay.png"
        render_overlay(result).save(overlay_path)
        written["overlay"] = str(overlay_path)
    json_path = target / "reading.json"
    json_path.write_text(
        json.dumps(result.to_json(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    written["json"] = str(json_path)
    return written


def compare_readings(left: dict, right: dict, *, limit: int = 20) -> list[str]:
    """比较两份读数，返回差异描述（用于“同一 PNG 重跑一致”的验证）。"""
    differences: list[str] = []
    for section in ("tiles", "clue_lines", "clue_counts", "observation", "excluded"):
        a = left.get(section, {})
        b = right.get(section, {})
        for key in sorted(set(a) | set(b)):
            if a.get(key) != b.get(key):
                differences.append(f"{section}.{key}: {a.get(key)!r} != {b.get(key)!r}")
                if len(differences) >= limit:
                    differences.append("…（已截断）")
                    return differences
    calib_a = left.get("calibration", {})
    calib_b = right.get("calibration", {})
    for key in ("puzzle_id", "client_size", "scale", "offset", "method"):
        if calib_a.get(key) != calib_b.get(key):
            differences.append(f"calibration.{key}: {calib_a.get(key)!r} != {calib_b.get(key)!r}")
    return differences


__all__ = [
    "AnalysisResult",
    "DEFAULT_OUTPUT_ROOT",
    "analyze",
    "build_observation",
    "compare_readings",
    "render_overlay",
    "resolve_calibration",
    "write_report",
]
