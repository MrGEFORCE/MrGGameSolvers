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

import time
from collections import OrderedDict
from copy import deepcopy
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
#: 阶段 4A：宽松候选召回的最低分。它只决定"还要不要保留这个名字进候选列表"，
#: **不改变 ``reliable`` 的判定**（可靠身份仍用 ``MIN_SCORE`` / ``MIN_MARGIN`` /
#: ``MAX_CHAMFER``）。用于进入额外关后按排名逐个试绑，不能当作身份结论。
LENIENT_MIN_SCORE = 0.30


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


@dataclass(frozen=True)
class TitlePattern:
    """从一张帧里提取出的标题图案（已旋转、裁剪，形状 + 字节可逐帧比较）。"""

    region: str
    mask: np.ndarray

    @property
    def shape(self) -> tuple[int, ...]:
        return tuple(int(size) for size in self.mask.shape)

    def signature(self) -> tuple:
        return (self.region, self.shape, self.mask.tobytes())


def _empty_result() -> dict:
    return {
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
        "lenient": False,
    }


def _resolve_targets(
    entries,
    font_path: str | None,
    font_dir: str | Path | None,
) -> tuple[str | None, list[tuple[object, str]], dict | None]:
    """解析字体与目录；给出 ``(字体, 候选文本, 错误结果)``。"""
    resolved = font_path
    if resolved is None and font_dir is not None:
        for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
            candidate = Path(font_dir) / name
            if candidate.is_file():
                resolved = str(candidate)
                break
    if not resolved or not Path(resolved).is_file():
        result = _empty_result()
        result.update(
            available=False,
            reason="没有找到游戏自带字体（DejaVuSans），无法比对标题",
            reason_code="no-font",
        )
        return None, [], result
    texts = [(entry, entry.title) for entry in entries if str(entry.title).strip()]
    if not texts:
        result = _empty_result()
        result.update(available=False, reason="关卡目录为空", reason_code="empty-catalog")
        return None, [], result
    return resolved, texts, None


def extract_title_pattern(frame: np.ndarray) -> tuple[TitlePattern | None, str | None]:
    """按原顺序检查左侧/顶部候选区域，返回进入匹配器的图案或失败原因。

    每帧都必须重新执行这一段（区域选择、蓝色墨迹、旋转、裁剪与有效性）；只有图案完全
    相同才允许复用评分。返回 ``(pattern, None)`` 或 ``(None, reason_code)``。
    """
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
        return TitlePattern(name, cropped), None
    return None, "no-text"


def _glyph_scores(mask: np.ndarray, texts, font_path: str) -> dict[str, float]:
    """逐字归一化互相关，减轻游戏字体和模板字宽、字距不同造成的累计偏移。"""
    spans: list[slice] = []
    boxes = ndimage.find_objects(ndimage.label(mask)[0])
    for x in sorted((box[1] for box in boxes), key=lambda s: s.start):
        # 合并 i、j 等上下分离的笔画。相邻但不相交的字符保持独立。
        if spans and x.start < spans[-1].stop:
            spans[-1] = slice(spans[-1].start, max(spans[-1].stop, x.stop))
        else:
            spans.append(x)
    if len(spans) < 3:
        return {}
    shape = (16, 24)
    observed = [_normalize(_crop_ink(mask[:, x]), shape) for x in spans]
    scores = {}
    for _, title in texts:
        chars = "".join(title.split())
        if len(chars) != len(spans):
            continue
        templates = [_render_mask(c, font_path, PRIMARY_SIZE, 0) for c in chars]
        if any(t is None for t in templates):
            continue
        scores[title] = sum(
            _ncc(a, _normalize(t, shape)) for a, t in zip(observed, templates)
        ) / len(chars)
    return scores


def _score_pattern(
    pattern: TitlePattern,
    texts: list[tuple[object, str]],
    font_path: str,
    limit: int,
    *,
    lenient: bool = False,
) -> dict:
    """对一份已提取的图案跑完整的目录评分（首轮 + 复核 + 倒角）。

    ``lenient`` 只用于额外关的候选召回：不可靠时不再清空候选，而是保留达到
    :data:`LENIENT_MIN_SCORE` 的有序 Top K，并把同名条目按真实 ID 区分（三个
    ``H2O`` 是不同的 ``.puz``）。``reliable`` 仍按严格阈值计算，调用方不得把
    低分候选当成可靠身份。
    """
    result = _empty_result()
    best_region = pattern.region
    best_mask = pattern.mask
    matcher = _Matcher(best_mask, font_path)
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
    result["font"] = Path(font_path).name

    reliable = top >= MIN_SCORE and (top - runner) >= MIN_MARGIN and chamfer <= MAX_CHAMFER
    if lenient and not reliable:
        # 逐字分数只影响试绑顺序。保留严格整行分数和可靠性供身份核验。
        glyphs = _glyph_scores(best_mask, texts, font_path)
        scored = sorted(
            ((max(value, glyphs.get(entry.title, -1.0)), entry) for value, entry in scored),
            key=lambda item: item[0], reverse=True,
        )

    unique: list[TitleCandidate] = []
    seen_titles: set[str] = set()
    for score, entry in scored:
        # 宽松召回必须保留真实 .puz 标识：额外的"三个 H2O"是不同关卡，不能按标题去重。
        key = str(entry.id) if lenient else entry.title.lower()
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
    result["lenient"] = bool(lenient)
    result["reliable"] = reliable
    if not reliable:
        result["reason"] = (
            f"标题识别不可靠（最高 {top:.2f}、第二 {runner:.2f}、倒角 {chamfer:.2f}）；"
            "请按名称选择"
        )
        result["reason_code"] = "ambiguous"
        if lenient:
            # 只保留达到宽松门槛的名字；低分候选仍不是可靠身份，只能拿去逐帧累计排名。
            result["candidates"] = [
                candidate
                for candidate in result["candidates"]
                if float(candidate.get("score") or 0.0) >= LENIENT_MIN_SCORE
            ]
            if not result["candidates"]:
                result["reason_code"] = "no-candidate"
        else:
            result["candidates"] = []
    return result


def scan_title(
    frame: np.ndarray,
    entries,
    *,
    font_path: str | None,
    font_dir: str | Path | None = None,
    limit: int = 5,
    lenient: bool = False,
) -> dict:
    """在截图上找标题并返回匹配候选；读不到时 ``reliable=False`` 且候选为空。

    这是**无缓存基准**：每帧都重新提取图案并跑完整目录评分。实机链路用
    :class:`TitleScorer`，两者共用同一份提取与评分实现。``lenient=True`` 时保留
    不可靠但达到宽松门槛的有序候选（仅供额外关试绑排序，仍不是可靠身份）。
    """
    _empty = _empty_result()
    if frame is None or getattr(frame, "size", 0) == 0:
        _empty.update(available=False, reason="没有可用的客户区截图", reason_code="no-frame")
        return _empty
    resolved, texts, error = _resolve_targets(entries, font_path, font_dir)
    if error is not None:
        return error
    pattern, reason = extract_title_pattern(frame)
    if pattern is None:
        _empty.update(reason="画面里没有找到标题文字", reason_code=reason)
        return _empty
    return _score_pattern(pattern, texts, resolved, limit, lenient=lenient)


#: 影响评分的模块常量。缓存键带上它：改参数（阈值、字高、复核数量）后不会误用旧评分。
SCORE_PARAMS = (
    MIN_SCORE,
    MIN_MARGIN,
    MAX_CHAMFER,
    TITLE_HEIGHT,
    PRIMARY_SIZE,
    REFINE_COUNT,
)

#: 宽松候选召回的参数；进入缓存键，切换严格/宽松不会误用旧评分。
LENIENT_PARAMS = (LENIENT_MIN_SCORE,)


def _font_signature(font_path: str) -> tuple:
    """主字体与备用字体的路径 + 大小 + 修改时间；文件替换后缓存必须失效。"""
    signature = []
    for path in _font_files(font_path):
        try:
            stat = Path(path).stat()
        except OSError:
            signature.append((path, None, None))
            continue
        signature.append((path, int(stat.st_size), int(stat.st_mtime_ns)))
    return tuple(signature)


def _catalog_signature(texts: list[tuple[object, str]]) -> tuple:
    """参与评分的目录内容与**顺序**；增删、改名、换序都换键。"""
    return tuple((str(entry.id), str(title)) for entry, title in texts)


class TitleScorer:
    """按帧提取 + 有界评分缓存（阶段 3A）。

    只有「这一帧最终进入匹配器的图案」与前次完全相同才复用评分：键包含区域来源、
    图案形状与完整字节、字体文件签名、目录内容与顺序、候选上限与评分常量。
    命中时仍每帧重新提取图案；身份/结构核对由调用方另行完整执行，绝不复用结论。

    ``stats`` 记录请求、命中、未命中、失效原因与最近一次的提取/评分耗时；返回字典里
    的 ``cache`` / ``timings`` 只作诊断，不参与身份判断。调用方改写返回值不会污染缓存。
    """

    def __init__(
        self,
        entries,
        *,
        font_path: str | None,
        font_dir: str | Path | None = None,
        limit: int = 5,
        size: int = 4,
        reuse: bool = True,
        lenient: bool = False,
    ) -> None:
        self.entries = tuple(entries)
        self.font_path = font_path
        self.font_dir = font_dir
        self.limit = int(limit)
        self.size = max(1, int(size))
        self.reuse = bool(reuse)
        self.lenient = bool(lenient)
        self._cache: OrderedDict[tuple, dict] = OrderedDict()
        self._last_parts: dict | None = None
        self.stats: dict = {
            "requests": 0,
            "hits": 0,
            "misses": 0,
            "scored": 0,
            "unscored": 0,
            "evictions": 0,
            "invalidations": {},
            "last_extract_ms": 0.0,
            "last_score_ms": 0.0,
            "last_total_ms": 0.0,
        }

    def __call__(self, frame: np.ndarray) -> dict:
        return self.scan(frame)

    def _key(self, pattern: TitlePattern, font_path: str, texts) -> tuple:
        return (
            pattern.signature(),
            font_path,
            _font_signature(font_path),
            _catalog_signature(texts),
            self.limit,
            SCORE_PARAMS,
            self.lenient,
            LENIENT_PARAMS,
        )

    def _miss_reason(self, current: tuple) -> str:
        previous = self._last_parts
        if previous is None:
            return "first"
        if previous == current:
            # 键与上一帧相同却不在缓存里：只可能是被有界缓存挤掉（或复用刚被关掉）。
            return "evicted"
        for index, name in enumerate(
            ("pattern-changed", "font-changed", "font-changed",
             "catalog-changed", "limit-changed", "params-changed",
             "lenient-changed", "params-changed")
        ):
            if index < len(previous) and previous[index] != current[index]:
                return name
        return "pattern-changed"

    def _remember(self, key: tuple, result: dict) -> None:
        if not self.reuse:
            return
        self._cache[key] = deepcopy(result)
        self._cache.move_to_end(key)
        while len(self._cache) > self.size:
            self._cache.popitem(last=False)
            self.stats["evictions"] += 1

    def scan(self, frame: np.ndarray, *, timings: dict | None = None) -> dict:
        started = time.perf_counter()
        self.stats["requests"] += 1
        self.stats["last_extract_ms"] = 0.0
        self.stats["last_score_ms"] = 0.0
        if frame is None or getattr(frame, "size", 0) == 0:
            result = _empty_result()
            result.update(available=False, reason="没有可用的客户区截图", reason_code="no-frame")
            self.stats["unscored"] += 1
            self.stats["last_total_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
            return result
        resolved, texts, error = _resolve_targets(self.entries, self.font_path, self.font_dir)
        if error is not None:
            self.stats["unscored"] += 1
            self.stats["last_total_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
            return error

        extracted = time.perf_counter()
        pattern, reason = extract_title_pattern(frame)
        extract_ms = (time.perf_counter() - extracted) * 1000.0
        self.stats["last_extract_ms"] = round(extract_ms, 3)
        if pattern is None:
            result = _empty_result()
            result.update(reason="画面里没有找到标题文字", reason_code=reason)
            self.stats["unscored"] += 1
            self.stats["last_total_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
            if timings is not None:
                timings.update(
                    extract=round(extract_ms, 3),
                    score=0.0,
                    total=self.stats["last_total_ms"],
                    cache="none",
                )
            return result

        key = self._key(pattern, resolved, texts)
        key_parts = key
        cached = self._cache.get(key) if self.reuse else None
        if cached is not None:
            self._cache.move_to_end(key)
            self.stats["hits"] += 1
            result = deepcopy(cached)
            score_ms = 0.0
            cache_info = {"status": "hit", "reason": None, "reuse": True}
        else:
            scored = time.perf_counter()
            result = _score_pattern(pattern, texts, resolved, self.limit, lenient=self.lenient)
            score_ms = (time.perf_counter() - scored) * 1000.0
            self.stats["misses"] += 1
            self.stats["scored"] += 1
            reason_code = "disabled" if not self.reuse else self._miss_reason(key_parts)
            if reason_code not in ("first", "disabled"):
                self.stats["invalidations"][reason_code] = (
                    self.stats["invalidations"].get(reason_code, 0) + 1
                )
            cache_info = {
                "status": "miss",
                "reason": reason_code,
                "reuse": bool(self.reuse),
            }
            self._remember(key, result)
        self._last_parts = key_parts
        total_ms = (time.perf_counter() - started) * 1000.0
        self.stats["last_score_ms"] = round(score_ms, 3)
        self.stats["last_total_ms"] = round(total_ms, 3)
        result["cache"] = cache_info
        result["timings"] = {
            "extract": round(extract_ms, 3),
            "score": round(score_ms, 3),
            "total": round(total_ms, 3),
        }
        if timings is not None:
            timings.update(
                extract=round(extract_ms, 3),
                score=round(score_ms, 3),
                total=round(total_ms, 3),
                cache=cache_info["status"],
            )
        return result


__all__ = [
    "LENIENT_MIN_SCORE",
    "LENIENT_PARAMS",
    "MAX_CHAMFER",
    "MIN_MARGIN",
    "MIN_SCORE",
    "SCORE_PARAMS",
    "TitleCandidate",
    "TitlePattern",
    "TitleScorer",
    "extract_title_pattern",
    "scan_title",
]
