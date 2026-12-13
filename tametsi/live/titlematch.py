"""从客户区截图尝试识别关卡标题，给出匹配候选（阶段 9）。

Tametsi 把标题画在客户区左侧，竖排（自下而上），颜色是固定的浅蓝，字重接近
``DejaVuSans-Bold``。主线 ``20: Comb`` 和额外关 ``Girih I`` 都用同一位置与游戏自带 JDK
里的字体，因此这里：

1. 在左侧竖条与顶部横条里按“浅蓝文字”取掩膜，去掉背景、棋盘与白色 ``RESET``；
2. 左侧竖排标题顺时针旋转 90°，变成从左到右；
3. 用游戏自带字体渲染目录里的候选标题，缩放到与画面同尺寸后做归一化互相关（NCC）；
   先用粗体 48px、无额外字间距做全量首轮，分数接近时再用细体/不同字号/字间距复核前几名；
4. 只有最高分足够高、与第二名差距明确、且倒角距离足够小时才标为“可靠”；否则返回空候选，
   让界面回到按名称搜索。

识别只读画面像素，不依赖游戏状态，也不会因为读不到标题而阻止手动绑定。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

TITLE_HEIGHT = 48
MIN_SCORE = 0.55
MIN_MARGIN = 0.08
MAX_CHAMFER = 1.0
MIN_INK_PIXELS = 120
PRIMARY_SIZE = 48
REFINE_COUNT = 12


@dataclass(frozen=True)
class TitleCandidate:
    id: str
    title: str
    kind: str
    spec: str
    score: float
    label: str

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "spec": self.spec,
            "score": round(self.score, 4),
            "label": self.label,
        }


def _ink_mask(region: np.ndarray) -> np.ndarray:
    """浅蓝标题文字：蓝通道明显高于红/绿，且比白色 ``RESET`` 更饱和。"""
    rgb = region.astype(np.int16)
    red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    # 浅蓝字的绿色分量介于红、蓝之间。紫色棋盘也满足蓝色占优，
    # 不排除它会让顶部格子按像素数压过左侧标题。
    return (blue >= 70) & (green >= red) & (blue - green >= 25) & (blue - red >= 50)


def _crop_ink(mask: np.ndarray) -> np.ndarray | None:
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    return mask[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]


def _regions(frame: np.ndarray) -> list[tuple[str, np.ndarray, bool]]:
    height, width = frame.shape[:2]
    left = frame[int(height * 0.12) : int(height * 0.98), : int(width * 0.10)]
    top = frame[: int(height * 0.10), int(width * 0.10) : int(width * 0.90)]
    result = [("left", left, True)]
    if top.size:
        result.append(("top", top, False))
    return result


def _to_horizontal(mask: np.ndarray) -> np.ndarray:
    """左侧竖排标题顺时针转回水平（画面里是从下往上读的 90° 逆时针旋转）。"""
    return np.ascontiguousarray(np.rot90(mask, k=-1))


def _normalize(mask: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    image = Image.fromarray((mask.astype(np.uint8) * 255))
    if image.size != shape:
        image = image.resize(shape, Image.BILINEAR)
    return np.asarray(image, dtype=np.float32) / 255.0


def _ncc(left: np.ndarray, right: np.ndarray) -> float:
    a = left - float(left.mean())
    b = right - float(right.mean())
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denominator < 1e-6:
        return 0.0
    return float((a * b).sum() / denominator)


@lru_cache(maxsize=4096)
def _render_mask(text: str, font_path: str, size: int, spacing: int) -> np.ndarray | None:
    try:
        font = ImageFont.truetype(font_path, size)
    except OSError:
        return None
    widths = [float(font.getlength(char)) for char in text]
    total = int(sum(widths) + spacing * max(0, len(text) - 1)) + 16
    image = Image.new("L", (max(1, total), size * 2), 0)
    draw = ImageDraw.Draw(image)
    x = 8.0
    for char, advance in zip(text, widths):
        draw.text((x, 8), char, fill=255, font=font)
        x += advance + spacing
    mask = np.asarray(image) > 128
    return _crop_ink(mask)


def _font_files(font_path: str) -> tuple[str, ...]:
    """同一字体目录下的常规、粗体与窄体；缺哪个就跳过哪个。"""
    directory = Path(font_path).parent
    result = [font_path]
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSansCondensed.ttf", "DejaVuSansCondensed-Bold.ttf"):
        candidate = directory / name
        if candidate.is_file() and str(candidate) not in result:
            result.append(str(candidate))
    return tuple(result)


class _Matcher:
    """对一份观测掩膜给候选标题打分；首轮用粗体 48px，接近时再复核。"""

    def __init__(self, mask: np.ndarray, font_path: str) -> None:
        self.mask = mask
        height, width = mask.shape
        self.target = (max(1, int(round(TITLE_HEIGHT * width / max(1, height)))), TITLE_HEIGHT)
        self.observed = _normalize(mask, self.target)
        self.fonts = _font_files(font_path)
        ordered = [font for font in self.fonts if "Bold" in font] + [
            font for font in self.fonts if "Bold" not in font
        ]
        self.primary_fonts = tuple(ordered[:2]) or (font_path,)

    def _score_with(self, text: str, fonts, sizes, spacings) -> float:
        best = -1.0
        for font in fonts:
            for size in sizes:
                for gap in spacings:
                    rendered = _render_mask(text, font, size, gap)
                    if rendered is None:
                        continue
                    value = _ncc(self.observed, _normalize(rendered, self.target))
                    if value > best:
                        best = value
        return best

    def primary(self, text: str) -> float:
        return self._score_with(text, self.primary_fonts, (PRIMARY_SIZE,), (0,))

    def refine(self, text: str) -> float:
        return max(
            self._score_with(text, self.fonts, (48, 64), (0, 2, 4, 6)),
            self.primary(text),
        )

    def chamfer(self, text: str) -> float:
        best = 99.0
        for font in self.primary_fonts:
            for gap in (0, 2):
                rendered = _render_mask(text, font, PRIMARY_SIZE, gap)
                if rendered is None:
                    continue
                normalized = _normalize(rendered, self.target)
                distance_observed = ndimage.distance_transform_edt(~(self.observed > 0.5))
                distance_rendered = ndimage.distance_transform_edt(~(normalized > 0.5))
                value = float(
                    distance_observed[normalized > 0.5].mean()
                    + distance_rendered[self.observed > 0.5].mean()
                ) / 2.0
                best = min(best, value)
        return best


def scan_title(
    frame: np.ndarray,
    entries,
    *,
    font_path: str | None,
    font_dir: str | Path | None = None,
    limit: int = 5,
) -> dict:
    """在截图上找标题并返回匹配候选；读不到时 ``reliable=False`` 且候选为空。"""
    result: dict = {
        "available": True,
        "reliable": False,
        "reason": None,
        "reason_code": None,
        "region": None,
        "candidates": [],
        "top_score": None,
        "runner_up": None,
        "chamfer": None,
        "font": None,
    }
    if frame is None or getattr(frame, "size", 0) == 0:
        result.update(available=False, reason="没有可用的客户区截图", reason_code="no-frame")
        return result
    resolved = font_path
    if resolved is None and font_dir is not None:
        for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
            candidate = Path(font_dir) / name
            if candidate.is_file():
                resolved = str(candidate)
                break
    if not resolved or not Path(resolved).is_file():
        result.update(
            available=False,
            reason="没有找到游戏自带字体（DejaVuSans），无法比对标题",
            reason_code="no-font",
        )
        return result
    texts = [(entry, entry.title) for entry in entries if str(entry.title).strip()]
    if not texts:
        result.update(available=False, reason="关卡目录为空", reason_code="empty-catalog")
        return result

    best_region = None
    best_mask = None
    for name, region, vertical in _regions(frame):
        if region.size == 0:
            continue
        mask = _ink_mask(region)
        ink = int(mask.sum())
        if ink < MIN_INK_PIXELS:
            continue
        if vertical:
            mask = _to_horizontal(mask)
        cropped = _crop_ink(mask)
        if cropped is None:
            continue
        height, width = cropped.shape
        if height < 8 or width < 24:
            continue
        # 游戏标题固定在左侧。蓝色格与标题同色，不能用像素总数决定优先级。
        if ink > cropped.size * 0.65:
            continue
        best_region = name
        best_mask = cropped
        break
    if best_mask is None:
        result.update(reason="画面里没有找到标题文字", reason_code="no-text")
        return result

    matcher = _Matcher(best_mask, resolved)
    scored = sorted(
        ((matcher.primary(entry.title), entry) for entry, _text in texts),
        key=lambda item: item[0],
        reverse=True,
    )
    top_primary, top_entry = scored[0]
    runner_primary = scored[1][0] if len(scored) > 1 else 0.0
    refinable = (top_primary - runner_primary) < 0.12 or top_primary < MIN_SCORE + 0.08
    if refinable:
        head = scored[:REFINE_COUNT]
        refined = sorted(
            ((matcher.refine(entry.title), entry) for _value, entry in head),
            key=lambda item: item[0],
            reverse=True,
        )
        scored = refined + scored[REFINE_COUNT:]
    top = scored[0][0]
    runner = scored[1][0] if len(scored) > 1 else 0.0
    chamfer = matcher.chamfer(scored[0][1].title)

    result["region"] = best_region
    result["top_score"] = round(top, 4)
    result["runner_up"] = round(runner, 4)
    result["chamfer"] = round(chamfer, 3)
    result["font"] = Path(resolved).name

    unique: list[TitleCandidate] = []
    seen_titles: set[str] = set()
    for score, entry in scored:
        key = entry.title.lower()
        if key in seen_titles:
            continue
        seen_titles.add(key)
        unique.append(
            TitleCandidate(
                id=entry.id,
                title=entry.title,
                kind=entry.kind,
                spec=entry.spec,
                score=score,
                label=entry.label,
            )
        )
        if len(unique) >= limit:
            break
    result["candidates"] = [candidate.to_json() for candidate in unique]
    reliable = top >= MIN_SCORE and (top - runner) >= MIN_MARGIN and chamfer <= MAX_CHAMFER
    result["reliable"] = reliable
    if not reliable:
        result["reason"] = (
            f"标题识别不可靠（最高 {top:.2f}、第二 {runner:.2f}、倒角 {chamfer:.2f}）；"
            "请按名称选择"
        )
        result["reason_code"] = "ambiguous"
        result["candidates"] = []
    return result


__all__ = [
    "MAX_CHAMFER",
    "MIN_MARGIN",
    "MIN_SCORE",
    "TitleCandidate",
    "scan_title",
]
