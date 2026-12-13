"""阶段 2B-3：标雷期间提前识别（可关闭的并行实验）。

**它解决什么**：一批动作严格「先翻开、再标雷」。翻开一结束，棋盘上除了之后要插旗的
红格，其余格子在标雷期间不会变；而标雷要花掉几百毫秒到几秒（每次右键之间还有节拍）。
这段时间原本空着，末击之后才整帧重识别。本模块把「非红格的取样 + 分类 + 数字识别」
挪进这段空档，末击后只需要读红格、HUD 与计数。

**为什么可以沿用**：``TileVisual`` 与 ``TileReading`` 只依赖该格的取样窗口像素、主题、
字库与阈值。后台在一张**更早**的帧上读出的结果，只要最终帧里同一个窗口逐字节相同，
读数就必然相同——不是"大概一样"，是同一个纯函数喂了同一份输入。因此这里不做容差：

- 窗口像素必须逐字节相同（:meth:`AdvancePrefetcher.harvest` 逐格 ``np.array_equal``）；
- 整帧背景必须相同（背景变了，``background_fraction`` 就不可比）；
- 标定、主题、字库、阈值必须相同（批次键 + 请求里带的内容键）；
- 本批的红格（标雷目标）绝不进候选——它们正是标雷期间会变的格子。

**它不做什么**：不调用求解器，不写正式 ``FrameCache``（阶段 2B-2 的会话缓存）、不写
计数缓存、不写证明/历史/GUI/业务日志；不读 HUD、界面剩余数、线索与胜利（那些在标雷
期间还没有定稿，末击后仍按原流程读当前帧）；不把计划旗当成画面旗或已确认动作。

**失败方向**：候选没就绪、被取消、批次换了、迟到、像素不符，一律返回空候选，末击后
按原流程整帧识别——只是没省到时间，不会换掉任何一格读数。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np

from .recognize import (
    DEFAULT_THEME,
    MATCH_THRESHOLD,
    TileHint,
    TileState,
    read_tiles_only,
)

if TYPE_CHECKING:  # 只为类型
    from ..pos_det import Puzzle
    from .calibration import Calibration
    from .glyphs import GlyphStore
    from .theme import Theme

#: 开关取值：``off`` 完全按原流程（末击后整帧识别），``on`` 在标雷期间启动一个后台任务。
ADVANCE_MODES = ("off", "on")

#: 候选任务的状态。
STATUS_OFF = "off"
STATUS_IDLE = "idle"
STATUS_PENDING = "pending"
STATUS_OK = "ok"
STATUS_LATE = "late"
STATUS_CANCELLED = "cancelled"
STATUS_ERROR = "error"
STATUS_SHAPE = "shape"


@dataclass
class AdvanceRequest:
    """一次后台预读请求：一张只读快照 + 这一关的只读输入。

    ``frame`` **不可**在主线程继续使用之外被修改；调用方交出去之后就不要再写它。
    这里不复制像素（一次复制约 2 MB，且主线程本来就不改这张数组），只标记为只读视图。
    """

    key: str
    puzzle: "Puzzle"
    frame: np.ndarray
    calibration: "Calibration"
    theme: "Theme"
    glyphs: "GlyphStore"
    threshold: float = MATCH_THRESHOLD
    #: 本批的红格（标雷目标）：绝不进候选。
    skip: frozenset[str] = frozenset()
    #: 最后一个翻开的格：用来判断「这张快照里翻开是否已经生效」。
    expect_opened: str | None = None

    @property
    def snapshot_bytes(self) -> int:
        return int(self.frame.nbytes)


@dataclass
class AdvanceResult:
    """后台任务的产出：候选格 + 它的来历与耗时（只用于日志）。"""

    key: str
    puzzle_id: str
    #: 来源快照（只读）。批尾逐格比对像素时用它，用完即随结果一起丢掉。
    frame: np.ndarray | None = None
    hints: dict[str, TileHint] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    background: tuple[int, int, int] | None = None
    #: 快照里「最后一个翻开的格」是否已经是翻开状态；``None`` 表示没有这一项要求。
    source_ready: bool | None = None
    thread_ms: float = 0.0
    sample_ms: float = 0.0
    classify_ms: float = 0.0
    background_ms: float = 0.0
    started_at: float = 0.0
    snapshot_bytes: int = 0
    error: str = ""


@dataclass
class Harvest:
    """末击后取候选的结果：``ok`` 时 ``hints`` 才可用。"""

    status: str
    key: str = ""
    hints: dict[str, TileHint] = field(default_factory=dict)
    background: tuple[int, int, int] | None = None
    puzzle_id: str | None = None
    tiles: int = 0
    matched: int = 0
    mismatched: int = 0
    waited_ms: float = 0.0
    source_ready: bool | None = None
    thread_ms: float = 0.0
    sample_ms: float = 0.0
    classify_ms: float = 0.0
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK

    def to_json(self) -> dict:
        return {
            "status": self.status,
            "key": self.key or None,
            "tiles": self.tiles,
            "matched": self.matched,
            "mismatched": self.mismatched,
            "waited_ms": round(self.waited_ms, 3),
            "source_ready": self.source_ready,
            "thread_ms": round(self.thread_ms, 3),
            "sample_ms": round(self.sample_ms, 3),
            "classify_ms": round(self.classify_ms, 3),
            "detail": self.detail or None,
        }


def freeze(image: np.ndarray) -> np.ndarray:
    """把一张帧包成**只读视图**交给后台（不复制像素，也不允许后台写它）。"""
    view = image.view()
    view.flags.writeable = False
    return view


def _read_request(request: AdvanceRequest, geometry: dict) -> AdvanceResult:
    """默认执行体：只读格子（不读 HUD/计数/线索），跑在后台线程里。"""
    started = time.perf_counter()
    hints, diagnostics = read_tiles_only(
        request.puzzle,
        request.frame,
        request.calibration,
        theme=request.theme,
        glyphs=request.glyphs,
        threshold=request.threshold,
        only=[tile.id for tile in request.puzzle.tiles if tile.id not in request.skip],
        geometry=geometry,
    )
    timings = diagnostics.get("timings") or {}
    result = AdvanceResult(
        key=request.key,
        puzzle_id=request.puzzle.id,
        frame=request.frame,
        hints=hints,
        skipped=dict(diagnostics.get("skipped") or {}),
        background=diagnostics.get("background"),
        thread_ms=(time.perf_counter() - started) * 1000.0,
        sample_ms=float(timings.get("sample") or 0.0),
        classify_ms=float(timings.get("classify") or 0.0),
        background_ms=float(timings.get("background") or 0.0),
        started_at=started,
        snapshot_bytes=request.snapshot_bytes,
    )
    # 「最后一次翻开是否已生效」：这一项只写日志，不参与是否采用候选的判断。
    # 没生效时那张快照里该格还是未翻，末击后像素对不上，自然会被逐格比对拒掉。
    if request.expect_opened is not None:
        reading = hints.get(request.expect_opened)
        result.source_ready = bool(reading is not None and reading.reading.state is TileState.OPENED)
    return result


class AdvancePrefetcher:
    """一个绑定会话一份：最多一个在途任务，迟到结果绝不跨批次写入。

    线程只是一次性的 ``threading.Thread``，不做线程池：一批至多启动一次，批尾取完结果
    就结束。任务在途时新的请求直接被拒（``busy``），避免线程堆积与无界等待。
    """

    def __init__(
        self,
        *,
        mode: str = "on",
        min_flags: int = 5,
        wait: float = 0.02,
        runner=None,
    ) -> None:
        self.mode = mode if mode in ADVANCE_MODES else "on"
        #: 本批至少还剩多少面旗才值得提前识别（少于这个数，重叠窗口还不够一次预读）。
        self.min_flags = max(1, int(min_flags))
        #: 批尾取候选时最多等多久（秒）。它发生在**所有点击都已完成之后**，不会阻塞点击。
        self.wait = max(0.0, float(wait))
        self._runner = runner or _read_request
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._result: AdvanceResult | None = None
        self._key = ""
        self._cancelled = False
        self._reason = ""
        self._done = threading.Event()
        #: 私有几何缓存：只依赖标定与主题，与正式 ``FrameCache.geometry`` 各存一份，
        #: 后台线程不会去动主线程正在写的字典。
        self._geometry: dict = {}
        self._geometry_key: tuple | None = None
        # ---- 统计（只进日志）------------------------------------------------
        self.submitted = 0
        self.dropped: dict[str, int] = {}
        self.completed = 0
        self.cancelled = 0
        self.late = 0
        self.errors = 0
        self.harvested = 0
        self.matched = 0
        self.mismatched = 0
        self.thread_ms = 0.0
        self.snapshot_bytes = 0
        self.last_harvest: Harvest | None = None

    # ---- 生命周期 -----------------------------------------------------

    @property
    def busy(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def submit(self, request: AdvanceRequest) -> str:
        """提交一次预读；返回空字符串表示已提交，否则是**没提交**的原因。"""
        if self.mode == "off":
            return "off"
        with self._lock:
            if self.busy:
                self.dropped["busy"] = self.dropped.get("busy", 0) + 1
                return "busy"
            self.submitted += 1
            self._key = request.key
            self._cancelled = False
            self._reason = ""
            self._result = None
            self._done.clear()
            thread = threading.Thread(
                target=self._work,
                args=(request,),
                name=f"tametsi-advance-{request.key}",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        return ""

    def _geometry_for(self, request: AdvanceRequest) -> dict:
        key = (
            str(request.puzzle.id),
            round(float(request.calibration.scale), 6),
            tuple(round(float(v), 6) for v in request.calibration.offset),
            tuple(int(v) for v in request.calibration.client_size),
            request.theme.name,
            tuple(int(v) for v in request.frame.shape[:2]),
        )
        if key != self._geometry_key:
            # 换关/换标定/换主题/换画布尺寸：几何不再对应，整份丢掉重建。
            self._geometry = {}
            self._geometry_key = key
        return self._geometry

    def _work(self, request: AdvanceRequest) -> None:
        try:
            result = self._runner(request, self._geometry_for(request))
        except BaseException as exc:  # 后台任务绝不把异常带回主线程
            with self._lock:
                self.errors += 1
                self._result = AdvanceResult(
                    key=request.key,
                    puzzle_id=request.puzzle.id,
                    error=f"{type(exc).__name__}: {exc}",
                )
            self._done.set()
            return
        with self._lock:
            if self._cancelled or self._key != request.key:
                # 批次已经作废或换了：结果一律丢弃，不跨批次写入。
                self.cancelled += 1
                self._result = None
            else:
                self.completed += 1
                self.thread_ms += float(result.thread_ms or 0.0)
                self.snapshot_bytes = max(self.snapshot_bytes, int(result.snapshot_bytes or 0))
                self._result = result
        self._done.set()

    def cancel(self, reason: str) -> None:
        """作废在途任务：迟到结果不会写入任何一批。

        线程不在这里 join：它最多再跑完自己那一次只读扫描；``busy`` 会让下一批的请求
        直接落空，从而不会堆积线程。
        """
        with self._lock:
            if self._thread is None and self._result is None and not self._key:
                return
            if self._cancelled:
                return
            self._cancelled = True
            self._reason = reason
            self._result = None
        self._done.set()

    def close(self, timeout: float = 2.0) -> None:
        """收尾：等后台任务退出（它只做一次只读扫描，正常远小于 ``timeout``）。"""
        self.cancel("close")
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    # ---- 取候选 -------------------------------------------------------

    def harvest(self, key: str, image: np.ndarray, *, timeout: float | None = None) -> Harvest:
        """取本批候选，并逐格核对「最终帧里这个窗口是否逐字节相同」。

        只有核对通过的格才进 ``hints``；其余只计数。任何异常状态都返回空候选。
        """
        if self.mode == "off":
            return Harvest(STATUS_OFF)
        if not key or key != self._key:
            # 请求的批次不是当前这一批：既是迟到，也绝不能借用。
            if self._result is not None or self._key:
                self.late += 1
            return Harvest(STATUS_LATE, key=key, detail=f"当前批次 {self._key or '无'}")
        if self._result is None:
            budget = self.wait if timeout is None else max(0.0, float(timeout))
            started = time.perf_counter()
            self._done.wait(budget)
            waited = (time.perf_counter() - started) * 1000.0
            with self._lock:
                result = self._result
                cancelled = self._cancelled
        else:
            waited = 0.0
            with self._lock:
                result = self._result
                cancelled = self._cancelled
        if cancelled:
            return Harvest(STATUS_CANCELLED, key=key, waited_ms=waited, detail=self._reason)
        if result is None:
            return Harvest(STATUS_PENDING, key=key, waited_ms=waited, detail="候选尚未就绪")
        if result.error:
            return Harvest(STATUS_ERROR, key=key, waited_ms=waited, detail=result.error)
        if result.key != key:
            self.late += 1
            return Harvest(STATUS_LATE, key=key, waited_ms=waited, detail=result.key)
        source = result.frame
        if source is None or tuple(source.shape[:2]) != tuple(image.shape[:2]):
            # 画布尺寸变了（换窗口/换标定）：候选一律不可比。
            return Harvest(STATUS_SHAPE, key=key, waited_ms=waited, detail="画布尺寸不一致")
        matched: dict[str, TileHint] = {}
        mismatched = 0
        for tile_id, hint in result.hints.items():
            x0, y0, x1, y1 = hint.visual.window
            if y1 >= image.shape[0] or x1 >= image.shape[1]:
                mismatched += 1
                continue
            if not np.array_equal(
                source[y0 : y1 + 1, x0 : x1 + 1], image[y0 : y1 + 1, x0 : x1 + 1]
            ):
                mismatched += 1
                continue
            matched[tile_id] = hint
        self.harvested += 1
        self.matched += len(matched)
        self.mismatched += mismatched
        harvest = Harvest(
            STATUS_OK,
            key=key,
            hints=matched,
            background=result.background,
            puzzle_id=result.puzzle_id,
            tiles=len(result.hints),
            matched=len(matched),
            mismatched=mismatched,
            waited_ms=waited,
            source_ready=result.source_ready,
            thread_ms=result.thread_ms,
            sample_ms=result.sample_ms,
            classify_ms=result.classify_ms,
        )
        self.last_harvest = harvest
        return harvest

    # ---- 汇总 ---------------------------------------------------------

    def stats(self) -> dict:
        """整局的预读统计（写进 ``end`` 行；没有提交过就返回空字典）。"""
        if not self.submitted:
            return {}
        return {
            "mode": self.mode,
            "submitted": self.submitted,
            "completed": self.completed,
            "cancelled": self.cancelled,
            "late": self.late,
            "errors": self.errors,
            "dropped": dict(self.dropped),
            "harvested": self.harvested,
            "matched": self.matched,
            "mismatched": self.mismatched,
            "thread_ms": round(self.thread_ms, 3),
            "snapshot_mb": round(self.snapshot_bytes / 1048576.0, 2),
        }


__all__ = [
    "ADVANCE_MODES",
    "AdvancePrefetcher",
    "AdvanceRequest",
    "AdvanceResult",
    "Harvest",
    "STATUS_CANCELLED",
    "STATUS_ERROR",
    "STATUS_IDLE",
    "STATUS_LATE",
    "STATUS_OFF",
    "STATUS_OK",
    "STATUS_PENDING",
    "STATUS_SHAPE",
    "freeze",
]
