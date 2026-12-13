"""阶段 2B-2：逐格增量识别——只在输入确定未变时跳过已开格与已标雷格的昂贵识别。

这一层不解释语义，只回答两件事：

1. **这一帧哪几个格子可以沿用上一帧的取样与读数？** 判据是「这一格依赖的像素逐字节相同，
   且主题、标定、字库、阈值、帧背景都没变」。任何一项拿不准就重读。
2. **这一帧要不要强制全读？** 抽检帧（每隔 ``audit_every`` 帧）与比对模式必须全读，
   用全读结果回头核对「本来会跳过」的那些格。

为什么逐格比较是安全的：``TileVisual`` 与 ``TileReading`` 都是「该格取样窗口内的像素 +
主题 + 字库 + 阈值」的纯函数，窗口外的像素、HUD、线索、计数都不参与。因此窗口像素逐字节
相同就意味着取样结果与读数必然相同，不需要再猜。反过来，只要有一个字节不同就重读，
不做任何容差——这一层宁可多读，也不拿容差去换速度。

因此这里**不**缓存：未翻格、问号格、读不出的格、需要复核的格、HUD 计数、线索数值、
窗口身份、胜利判定。那些一律取自当前帧。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable

import numpy as np

if TYPE_CHECKING:  # 只为类型；运行时不引入识别模块，避免循环导入
    from ..pos_det import Puzzle
    from .recognize import Recognition, TileReading, TileVisual
    from .theme import Theme

#: 只有这两种画面状态允许沿用上一帧的读数：已翻开（数字是画面事实）与已标雷（旗是画面状态）。
#: 未翻格是下一步动作的候选，问号格与读不出的格本来就不可信，全部逐帧重读。
REUSABLE_STATES = ("opened", "flagged")

#: 开关取值：``off`` 每帧全读（等价于没有本阶段），``on`` 增量 + 周期抽检，``compare`` 每帧全读
#: 但仍按增量规则算出「本来会跳过谁」，把差异记进日志（诊断用，不省时间）。
MODES = ("off", "on", "compare")


@dataclass(frozen=True)
class CachedTile:
    """上一帧某一格的取样结果与读数（只在像素逐字节相同时才被沿用）。"""

    visual: "TileVisual"
    reading: "TileReading"


@dataclass
class FramePlan:
    """一帧的增量判定结果。"""

    mode: str = "off"
    full: bool = False
    audit: bool = False
    reason: str = ""
    reuse: dict[str, CachedTile] = field(default_factory=dict)
    reread: dict[str, str] = field(default_factory=dict)
    expected: dict[str, "TileReading"] = field(default_factory=dict)
    background: tuple | None = None

    @property
    def reused(self) -> int:
        return len(self.reuse)

    @property
    def reread_count(self) -> int:
        return len(self.reread)

    def read_reasons(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for reason in self.reread.values():
            counts[reason] = counts.get(reason, 0) + 1
        return counts


def _glyph_key(glyphs) -> tuple | None:
    """字库键：内容相同就视为同一份字库，补学/替换会让键变化。

    不用 ``id()``：对象被回收后 ``id()`` 可能被新对象复用，那会造成假命中；
    也不用整份模板哈希——``revision`` 在每次补学时加一，已经能覆盖原地平均。
    """
    if glyphs is None:
        return None
    labels = tuple(getattr(glyphs, "labels", ()) or ())
    samples = 0
    for items in getattr(glyphs, "templates", {}).values():
        samples += sum(int(getattr(item, "samples", 0)) for item in items)
    return (len(glyphs), labels, samples, getattr(glyphs, "revision", None))


def _signature(
    puzzle: "Puzzle",
    calibration,
    theme: "Theme",
    glyphs,
    threshold: float,
    column_countdown: bool,
    shape: tuple[int, int],
) -> tuple:
    """缓存键：任何一项变化都必须让整份缓存失效。"""
    return (
        str(puzzle.id),
        tuple(int(v) for v in shape),
        round(float(calibration.scale), 6),
        tuple(round(float(v), 6) for v in calibration.offset),
        tuple(calibration.client_size),
        theme.name,
        tuple(round(float(v), 4) for v in theme.to_json().values() if isinstance(v, (int, float))),
        _glyph_key(glyphs),
        round(float(threshold), 6),
        bool(column_countdown),
    )


class FrameCache:
    """一个绑定会话一份的逐格增量缓存。

    只被 ``LiveBackend``（每个绑定一份）持有；换关、换标定、几何或主题变化都会换签名，
    旧内容自然作废。显式作废走 :meth:`invalidate`（暂停、停止、撤旗、冲突、整帧待复核等）。
    """

    def __init__(
        self,
        *,
        mode: str = "on",
        audit_every: int = 5,
        keep_geometry: bool = True,
    ) -> None:
        self.mode = mode if mode in MODES else "on"
        # 0 或负数表示不抽检（见 ``TimingConfig.audit_every``）。
        self.audit_every = int(audit_every)
        self.keep_geometry = bool(keep_geometry)
        self._signature: tuple | None = None
        self._frame: np.ndarray | None = None
        self._background: tuple | None = None
        self._entries: dict[str, CachedTile] = {}
        self._geometry: dict[str, object] = {}
        self._forced: set[str] = set()
        self._since_audit = 0
        # ---- 统计（只进日志，不参与判断）--------------------------------
        self.frames = 0
        self.full_frames = 0
        self.audit_frames = 0
        self.audit_diffs = 0
        self.tiles = 0
        self.tiles_reused = 0
        self.last_plan: FramePlan | None = None
        self.last_audit: dict | None = None
        self.skip_reasons: dict[str, int] = {}
        self.read_reasons: dict[str, int] = {}
        self.invalidations: dict[str, int] = {}

    # ---- 生命周期 -----------------------------------------------------

    @property
    def usable(self) -> bool:
        return self.mode != "off" and self._frame is not None and bool(self._entries)

    @property
    def geometry(self) -> dict[str, object]:
        """本会话的几何取样结果（窗口、掩膜、内缩区、描边环），换签名时整份丢弃。"""
        return self._geometry

    @property
    def entries(self) -> int:
        return len(self._entries)

    def memory_bytes(self) -> int:
        """缓存占用（字节）：上一帧整图 + 每格取样数组 + 几何掩膜。

        只用于验收报告与界面提示：这里存的是像素与掩膜，不存画面文件。
        """
        total = 0 if self._frame is None else int(self._frame.nbytes)
        for entry in self._entries.values():
            visual = entry.visual
            total += int(visual.luma.nbytes)
            total += int(visual.mask.nbytes) + int(visual.inner.nbytes) + int(visual.text.nbytes)
        for geometry in self._geometry.values():
            mask = getattr(geometry, "mask", None)
            if mask is not None:
                total += int(mask.nbytes)
            inner = getattr(geometry, "inner", None)
            if inner is not None:
                total += int(inner.nbytes)
            ring = getattr(geometry, "ring", None)
            if ring is not None:
                total += int(ring.nbytes)
        return total

    def invalidate(self, reason: str) -> None:
        """作废逐格读数，下一次识别整帧重读（几何缓存保留，它只依赖标定与主题）。"""
        if not self._entries and self._frame is None:
            return
        self.invalidations[reason] = self.invalidations.get(reason, 0) + 1
        self._entries = {}
        self._frame = None

    def force_tiles(self, tile_ids: Iterable[str]) -> None:
        """把这些格子登记为「下一帧必须重读」（上批动作目标、撤旗目标等）。"""
        self._forced = {str(tile_id) for tile_id in tile_ids}

    # ---- 判定 ---------------------------------------------------------

    def plan(
        self,
        puzzle: "Puzzle",
        image: np.ndarray,
        calibration,
        theme: "Theme",
        glyphs,
        threshold: float,
        *,
        background: tuple | None = None,
        column_countdown: bool = False,
    ) -> FramePlan:
        """算出这一帧哪些格可以沿用上一帧。**只读**，不改缓存。"""
        signature = _signature(
            puzzle, calibration, theme, glyphs, threshold, column_countdown, image.shape[:2]
        )
        if signature != self._signature:
            # 换关/换标定/换主题/换字库：旧内容一律不算数。
            self._signature = signature
            self._entries = {}
            self._frame = None
            if not self.keep_geometry:
                self._geometry = {}
        forced = self._forced
        self._forced = set()
        if self.mode == "off":
            return self._count(FramePlan(mode="off", full=True, reason="disabled"), puzzle)
        if self._frame is None or not self._entries:
            # 冷帧（首帧、刚作废、刚换签名）：整帧全读，抽检计数照样推进，
            # 否则 audit_every 会永远差一帧才触发。
            return self._count(FramePlan(mode=self.mode, full=True, reason="cold"), puzzle)

        audit = (
            self.mode == "on"
            and self.audit_every > 0
            and self._since_audit >= self.audit_every
        )
        compare = self.mode == "compare"
        plan = FramePlan(
            mode=self.mode,
            full=bool(audit or compare),
            audit=audit,
            reason="audit" if audit else ("compare" if compare else ""),
            background=background,
        )
        previous = self._frame
        background_same = background is not None and background == self._background
        for tile in puzzle.tiles:
            cached = self._entries.get(tile.id)
            if cached is None:
                plan.reread[tile.id] = "unknown"
                continue
            state = cached.reading.state.value
            if state not in REUSABLE_STATES:
                plan.reread[tile.id] = f"state:{state}"
                continue
            if tile.id in forced:
                plan.reread[tile.id] = "forced"
                continue
            if not background_same:
                plan.reread[tile.id] = "background"
                continue
            x0, y0, x1, y1 = cached.visual.window
            if not np.array_equal(previous[y0 : y1 + 1, x0 : x1 + 1], image[y0 : y1 + 1, x0 : x1 + 1]):
                plan.reread[tile.id] = "changed"
                continue
            plan.reuse[tile.id] = cached
            if audit or compare:
                # 全读帧：本来会跳过的格也要有「预期读数」，供全读后逐个比对。
                plan.expected[tile.id] = cached.reading
        return self._count(plan, puzzle)

    def _count(self, plan: FramePlan, puzzle: "Puzzle") -> FramePlan:
        """推进抽检计数与整局统计（冷帧与关闭模式也要计入，否则分母偏小）。"""
        self.frames += 1
        if plan.full:
            self.full_frames += 1
        if plan.audit:
            self._since_audit = 0
            self.audit_frames += 1
        elif plan.mode == "on":
            self._since_audit += 1
        self.tiles += len(puzzle.tiles)
        self.tiles_reused += plan.reused
        for reason, count in plan.read_reasons().items():
            self.read_reasons[reason] = self.read_reasons.get(reason, 0) + count
        self.skip_reasons["reused"] = self.skip_reasons.get("reused", 0) + plan.reused
        self.last_plan = plan
        return plan

    def commit(
        self,
        image: np.ndarray,
        visuals: dict,
        tiles: dict,
        *,
        background: tuple | None,
        keep: Iterable[str] | None = None,
    ) -> None:
        """把这一帧可信的逐格结果存成下一帧的候选。

        ``keep`` 是这一帧真正**可信**的格（整帧 ok、没有复核项）；只有这些格会进缓存。

        未翻格、问号格也存一条：它们**不会**被沿用（见 ``REUSABLE_STATES``），
        但下一帧据此把"为什么重读"写成 ``state:unopened`` 而不是笼统的 ``unknown``。
        """
        entries: dict[str, CachedTile] = {}
        for tile_id, visual in visuals.items():
            if keep is not None and tile_id not in keep:
                continue
            reading = tiles.get(tile_id)
            if reading is None:
                continue
            if reading.state.value == "opened" and reading.text not in ("", "?") and (
                reading.confidence < reading.minimum_confidence
            ):
                # 低置信数字不进缓存：它本来就要复核，不能靠"像素没变"一直沿用。
                continue
            entries[tile_id] = CachedTile(visual=visual, reading=reading)
        self._entries = entries
        self._frame = image
        self._background = background
        self.last_plan = None

    # ---- 抽检 ---------------------------------------------------------

    def audit_diff(
        self,
        plan: FramePlan,
        tiles: dict,
    ) -> dict:
        """比对「本来会跳过」的读数与全读结果，只报会影响动作的差异。

        影响动作 = 画面状态、数字或文本不同；填充色、置信度这类不影响求解的差异只计数。
        """
        diff: list[str] = []
        soft = 0
        for tile_id, expected in plan.expected.items():
            actual = tiles.get(tile_id)
            if actual is None:
                continue
            if (
                actual.state is not expected.state
                or actual.value != expected.value
                or actual.text != expected.text
            ):
                diff.append(tile_id)
            elif actual.fill != expected.fill or abs(actual.confidence - expected.confidence) > 1e-9:
                soft += 1
        self.audit_diffs += len(diff)
        result = {
            "audited": len(plan.expected),
            "diff_tiles": len(diff),
            "diff_samples": diff[:20],
            "soft_diffs": soft,
        }
        self.last_audit = result
        return result


def perf_summary(cache: FrameCache | None) -> dict:
    """把一次会话的增量统计整理成日志/界面用的字典（没有缓存时返回空字典）。"""
    if cache is None:
        return {}
    tiles = max(1, cache.tiles)
    return {
        "mode": cache.mode,
        "frames": cache.frames,
        "full_frames": cache.full_frames,
        "audit_frames": cache.audit_frames,
        "audit_diffs": cache.audit_diffs,
        "tiles": cache.tiles,
        "tiles_reused": cache.tiles_reused,
        "reuse_rate": round(cache.tiles_reused / tiles, 4),
        "skip_reasons": dict(cache.skip_reasons),
        "read_reasons": dict(cache.read_reasons),
        "invalidations": dict(cache.invalidations),
        "entries": cache.entries,
        "memory_mb": round(cache.memory_bytes() / 1048576.0, 2),
    }


__all__ = [
    "CachedTile",
    "FrameCache",
    "FramePlan",
    "MODES",
    "REUSABLE_STATES",
    "perf_summary",
]
