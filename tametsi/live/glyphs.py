"""数字/问号模板的归一化、匹配与存取。

模板用“文字掩膜”的归一化位图表示，与颜色无关（白色数字、黄色线索标签、
浅蓝标题都走同一套归一化），因此同一套模板既能读格内数字，也能读外围线索。

模板目录默认 ``tametsi/live/.local-data/glyphs/``，被 ``.gitignore`` 排除：
模板是从真实游戏画面裁剪出来的素材，不随仓库分发。缺少模板时识别会把
已翻开的格子标成 ``unreadable``，并提示先运行 ``learn``。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

CANVAS_WIDTH = 24
CANVAS_HEIGHT = 32
GLYPH_HEIGHT = 28
MATCH_THRESHOLD = 0.55


def default_directory() -> Path:
    return Path(__file__).resolve().parent / ".local-data" / "glyphs"


def binarize(luminance: np.ndarray, threshold: float) -> np.ndarray:
    """按亮度阈值二值化。"""
    return luminance > threshold


def component_boxes(
    mask: np.ndarray, *, min_area_ratio: float = 0.04
) -> list[tuple[np.ndarray, tuple[int, int, int, int]]]:
    """把文字掩膜拆成字符，返回 ``(字符掩膜, 窗口内包围盒 x0,y0,x1,y1)``。"""
    if not mask.any():
        return []
    labels, count = ndimage.label(mask, structure=np.ones((3, 3), dtype=int))
    boxes = []
    for index in range(1, count + 1):
        ys, xs = np.nonzero(labels == index)
        area = len(xs)
        boxes.append((int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()), area))
    if not boxes:
        return []
    largest = max(box[4] for box in boxes)
    boxes = [box for box in boxes if box[4] >= max(6, largest * min_area_ratio)]
    boxes.sort(key=lambda box: box[0])
    merged: list[list[int]] = []
    for box in boxes:
        if merged and _should_merge(merged[-1], box):
            merged[-1] = [
                min(merged[-1][0], box[0]),
                min(merged[-1][1], box[1]),
                max(merged[-1][2], box[2]),
                max(merged[-1][3], box[3]),
                merged[-1][4] + box[4],
            ]
        else:
            merged.append(list(box))
    return [
        (mask[y0 : y1 + 1, x0 : x1 + 1].copy(), (x0, y0, x1, y1))
        for x0, y0, x1, y1, _area in merged
    ]


def component_groups(mask: np.ndarray, *, min_area_ratio: float = 0.04) -> list[np.ndarray]:
    """把文字掩膜拆成“单个字符”的掩膜列表（按 x 从左到右）。

    连通域按 x 区间重叠合并：一个字符即使分成上下两笔（例如 ``?``）也会合并。
    面积过小的噪点被丢弃。
    """
    return [group for group, _box in component_boxes(mask, min_area_ratio=min_area_ratio)]


def _overlap_ratio(left, right) -> float:
    overlap = min(left[2], right[2]) - max(left[0], right[0]) + 1
    if overlap <= 0:
        return 0.0
    width = min(left[2] - left[0] + 1, right[2] - right[0] + 1)
    return overlap / max(1, width)


def _should_merge(left, right) -> bool:
    """同一个字符的上下两笔（如 ``?`` 的钩与点）合并；相邻字符或图标不合并。"""
    if _overlap_ratio(left, right) <= 0.5:
        return False
    vertical_gap = max(0, max(left[1], right[1]) - min(left[3], right[3]) - 1)
    tallest = max(left[3] - left[1] + 1, right[3] - right[1] + 1)
    return vertical_gap <= 0.35 * tallest


def normalize_glyph(mask: np.ndarray) -> np.ndarray | None:
    """把单个字符掩膜缩放到固定画布，返回 ``0..1`` 的浮点数组。"""
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    crop = mask[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    height, width = crop.shape
    if height < 3 or width < 1:
        return None
    target_width = max(1, min(CANVAS_WIDTH, int(round(width * GLYPH_HEIGHT / height))))
    resized = Image.fromarray((crop.astype(np.uint8) * 255)).resize(
        (target_width, GLYPH_HEIGHT), Image.BILINEAR
    )
    values = np.asarray(resized, dtype=np.float32) / 255.0
    canvas = np.zeros((CANVAS_HEIGHT, CANVAS_WIDTH), dtype=np.float32)
    y0 = (CANVAS_HEIGHT - GLYPH_HEIGHT) // 2
    x0 = (CANVAS_WIDTH - target_width) // 2
    canvas[y0 : y0 + GLYPH_HEIGHT, x0 : x0 + target_width] = values
    return canvas


def _ncc(left: np.ndarray, right: np.ndarray) -> float:
    a = left - float(left.mean())
    b = right - float(right.mean())
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denominator < 1e-6:
        return 0.0
    return float((a * b).sum() / denominator)


@dataclass
class GlyphTemplate:
    label: str
    canvas: np.ndarray
    samples: int = 1


@dataclass
class GlyphMatch:
    label: str | None
    score: float
    runner_up: str | None = None
    runner_up_score: float = 0.0

    @property
    def ok(self) -> bool:
        return self.label is not None

    def to_json(self) -> dict:
        return {
            "label": self.label,
            "score": round(self.score, 4),
            "runner_up": self.runner_up,
            "runner_up_score": round(self.runner_up_score, 4),
        }


class GlyphStore:
    """一组字符模板，支持增量学习与最近邻匹配。

    同一字符可能以不同字号出现（格内数字、外围线索、颜色计数）。归一化后
    形状接近，但描边比例仍有差异，因此每个字符保留若干模板（在线聚类），
    匹配时取所有模板里最接近的一个。
    """

    # 阶段 12：原来 0.93 / 4 会把“同一字符的不同画法”（格内白字、旋转后的线索黄字、
    # 暗化线索）平均成一张模糊模板，并在新增样式时按插入顺序挤掉旧样式。现在只在
    # 几乎完全一致时才平均，容量放大，满载时淘汰样本数最少的模板。
    MERGE_NCC = 0.97
    MAX_PER_LABEL = 12

    def __init__(self, templates: dict[str, list[GlyphTemplate]] | None = None):
        self.templates: dict[str, list[GlyphTemplate]] = {
            label: list(items) for label, items in (templates or {}).items()
        }
        #: 阶段 2B-2：模板内容每变一次就加一。逐格增量缓存把它编进键里，
        #: 运行中补学模板（含原地平均）会让旧读数失效，不会继续沿用。
        self.revision = 0

    def __len__(self) -> int:
        return sum(len(items) for items in self.templates.values())

    def __contains__(self, label: str) -> bool:
        return label in self.templates

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(sorted(self.templates))

    def add_sample(self, label: str, canvas: np.ndarray) -> None:
        """把一次观测并入模板：足够接近就增量平均，否则另起一个模板。"""
        self.revision += 1
        bucket = self.templates.setdefault(label, [])
        best = None
        best_score = -2.0
        for template in bucket:
            score = _ncc(canvas, template.canvas)
            if score > best_score:
                best_score, best = score, template
        if best is not None and best_score >= self.MERGE_NCC:
            total = best.samples + 1
            best.canvas = ((best.canvas * best.samples + canvas) / total).astype(np.float32)
            best.samples = total
            return
        if len(bucket) >= self.MAX_PER_LABEL:
            # 满载时淘汰证据最少的模板（样本数相同时淘汰最早的），避免新样式把旧样式的
            # 模板整批挤出。
            weakest = min(range(len(bucket)), key=lambda index: (bucket[index].samples, index))
            bucket.pop(weakest)
        bucket.append(GlyphTemplate(label=label, canvas=canvas.copy(), samples=1))

    def snapshot(self) -> "GlyphStore":
        """只读副本：容器、``samples`` 与 ``revision`` 都是新的，模板数组共用。

        阶段 2B-3：后台预读线程不能和主线程共用一份可变字库。``add_sample`` 只会给
        ``GlyphTemplate.canvas`` 重新绑定一个新数组（不原地改旧数组），所以共用数组是安全的：
        后台要么读到旧数组，要么读到新数组，两种都是当时真实存在过的模板。
        """
        frozen = GlyphStore(
            {
                label: [
                    GlyphTemplate(label=item.label, canvas=item.canvas, samples=item.samples)
                    for item in items
                ]
                for label, items in self.templates.items()
            }
        )
        frozen.revision = self.revision
        return frozen

    def match(self, canvas: np.ndarray, *, threshold: float = MATCH_THRESHOLD) -> GlyphMatch:
        if not self.templates:
            return GlyphMatch(None, 0.0)
        scored = sorted(
            (
                (_ncc(canvas, template.canvas), label)
                for label, items in self.templates.items()
                for template in items
            ),
            reverse=True,
        )
        best_score, best_label = scored[0]
        runner = scored[1] if len(scored) > 1 else (0.0, None)
        if best_score < threshold:
            return GlyphMatch(None, best_score, runner[1], runner[0])
        return GlyphMatch(best_label, best_score, runner[1], runner[0])

    # ---- 存取 -------------------------------------------------------------

    def save(self, directory: str | Path | None = None) -> Path:
        target = Path(directory) if directory is not None else default_directory()
        target.mkdir(parents=True, exist_ok=True)
        meta = {}
        for label, items in self.templates.items():
            name = _label_to_name(label)
            for index, template in enumerate(items):
                file_name = f"{name}_{index}"
                array = np.clip(template.canvas * 255.0, 0, 255).astype(np.uint8)
                Image.fromarray(array, mode="L").save(target / f"{file_name}.png")
                meta[file_name] = {"label": label, "samples": template.samples}
        (target / "templates.json").write_text(
            json.dumps({"version": 2, "canvas": [CANVAS_WIDTH, CANVAS_HEIGHT], "templates": meta},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return target

    @classmethod
    def load(cls, directory: str | Path | None = None) -> "GlyphStore":
        target = Path(directory) if directory is not None else default_directory()
        meta_path = target / "templates.json"
        if not meta_path.is_file():
            return cls()
        meta = json.loads(meta_path.read_text(encoding="utf-8")).get("templates", {})
        templates: dict[str, list[GlyphTemplate]] = {}
        for name, info in meta.items():
            path = target / f"{name}.png"
            if not path.is_file():
                continue
            with Image.open(path) as image:
                canvas = np.asarray(image.convert("L"), dtype=np.float32) / 255.0
            if canvas.shape != (CANVAS_HEIGHT, CANVAS_WIDTH):
                continue
            label = str(info.get("label", name))
            templates.setdefault(label, []).append(
                GlyphTemplate(label=label, canvas=canvas, samples=int(info.get("samples", 1)))
            )
        return cls(templates)


def _label_to_name(label: str) -> str:
    return { "?": "question", "/": "slash" }.get(label, label)


def label_from_name(name: str) -> str:
    return {"question": "?", "slash": "/"}.get(name, name)


__all__ = [
    "CANVAS_HEIGHT",
    "CANVAS_WIDTH",
    "GLYPH_HEIGHT",
    "MATCH_THRESHOLD",
    "GlyphMatch",
    "GlyphStore",
    "GlyphTemplate",
    "binarize",
    "component_boxes",
    "component_groups",
    "default_directory",
    "label_from_name",
    "normalize_glyph",
]
