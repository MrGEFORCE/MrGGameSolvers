"""连续通关：从最新可信观察出发，一次一个动作，跑到胜利画面或明确的停止状态。

阶段 3 的核心约束：

- **点击前**用最新一帧整帧重识别（不是只看目标格），重新校验窗口、关卡与完整观察；
  帧待复核就不点，观察有新增信息就重新求解。
- **点击后**只有整帧可信的新快照才能推进下一轮；目标格已确认但整帧待复核时，
  记录已经发生的动作、保存现场并暂停。
- 复用 ``BoardAdapter`` 的 ``observe()`` / ``apply()`` / ``completed()`` 语义：
  ``LiveAdapter.apply()`` 只执行并确认一个动作；一批里没执行的动作如实记录为未完成。
- 每一步写进 ``trajectory.json``：点击前观察、求解动作、实际点击坐标、确认读数、
  新增线索与分项耗时。停止时保留第一处异常的前后帧。
- 只有识别到实测胜利画面（整屏背景变成 ``WIN_BG`` 且右侧有三角按钮）才报告 ``complete``。

阶段 4 的变化：

- **鼠标只奔赴实际点击目标**：开局和每次点击后都不再移开光标，点击后光标留在目标格上；
  悬停高亮由识别层直接读取（阶段 4 已用真实画面验证）。
- **失焦暂停**：用户负责让 Tametsi 保持前台。抓帧、反馈轮询和确认时发现失焦，先发出暂停
  事件，再等待用户把窗口切回前台；等待超时才以 ``lost-focus`` 停止，期间不发送任何输入。
- **等待参数化**：鼠标定位等待、按键持续、点击后首次观察、反馈轮询与整帧等待都来自
  :class:`tametsi.live.timing.TimingConfig`。
- **逐步事件**：``run_continuous`` 通过 :class:`tametsi.live.session.StepController` 执行，
  计划/确认/暂停/终局事件与 CLI、后续 GUI 共用。

默认预览；只有 ``execute=True``（CLI ``--execute``）才向游戏窗口发送输入。
"""

from __future__ import annotations

import hashlib
import json
import statistics
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol, Sequence

import numpy as np

from ..pos_det import Puzzle
from ..solver import Action, ActionKind, Observation, RoundResult, RoundStatus, solve_round
from ..solver.offline import topology_from_puzzle
from ..solver.replay import AdapterError, confirmed_changes
from .calibration import Calibration
from .counts import CountCache
from .glyphs import GlyphStore
from .input import InputError
from .identity import check_title_only, probe_frame
from .install import column_countdown as read_column_countdown
from . import latency
from .incremental import FrameCache, perf_summary as incremental_summary
from .advance import AdvancePrefetcher, AdvanceRequest, Harvest, freeze
from .recognize import RecognitionError, TileReading, TileState, read_tile
from .report import DEFAULT_OUTPUT_ROOT, AnalysisResult, analyze, write_report
from .step import (
    BatchProbe,
    Feedback,
    PreflightCheck,
    StepError,
    StepPlan,
    await_feedback,
    observation_delta,
    plan_actions,
    plan_step,
    preflight,
    preflight_many,
    solve_snapshot,
)
from .theme import DEFAULT_THEME, Theme
from .timing import TimingConfig
from .victory import VictoryDetection, detect_victory, victory_visible, background_victory
from .window import (
    CanvasGeometry,
    PressTargetError,
    WindowError,
    WindowInfo,
    canvas_geometry,
    capture_canvas,
    capture_client,
    find_window,
    foreground_hwnd,
    grab_stats,
    require_press_target,
)

DEFAULT_MAX_ACTIONS = 400
DEFAULT_VICTORY_BUDGET = 4.0
DEFAULT_TIMING = TimingConfig()
#: 轨迹格式版本。4 起逐动作必须留下点击记录与确认读数（去旗还要求右键），
#: 审计据此做严格核对；更早的轨迹按旧口径回放，仍可复核安全证明。
TRAJECTORY_VERSION = 4
MAX_OBSERVATION_REPLANS = 3

_REVEALABLE = (TileState.UNOPENED, TileState.QUESTION)
_FLAGGED = (TileState.FLAGGED,)
_CLEARED = (TileState.QUESTION, TileState.UNOPENED)


class SessionStop(RuntimeError):
    """窗口、前台或读数条件不再满足，连续运行必须停止。

    ``waited`` 表示后端已经按 ``focus_wait`` 等待过用户切回前台（控制器不必再等一次）。
    """

    def __init__(self, code: str, detail: str, *, waited: bool = False) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.waited = waited


@dataclass
class LiveSnapshot:
    """一帧画布画面 + 它的整帧识别结果 + 抓帧时的画布几何。"""

    frame: np.ndarray
    analysis: AnalysisResult
    window: WindowInfo | None = None
    capture_s: float = 0.0
    analyze_s: float = 0.0
    #: 阶段 13：这一帧的画布在屏幕上的位置；几何变化靠它和新帧对比。
    geometry: CanvasGeometry | None = None
    #: 主动等待（settle）耗时；``capture_s`` 还包含窗口定位与前台核对。
    wait_s: float = 0.0
    #: 抓帧分段耗时（毫秒，仅性能日志）：settle / geometry / grab / total。
    capture_timings: dict = field(default_factory=dict)
    #: 像素真正抓下来的时刻（``latency.now()``，本进程单调时钟）。复用批尾快照时用它算帧龄，
    #: 不能用"现在减去识别耗时"，否则识别越慢越显得新鲜。
    captured_at: float = 0.0
    #: 这张快照的来源：``capture``（现抓）/ ``seed``（绑定帧）/ ``carry``（复用批尾）。
    source: str = "capture"

    @property
    def trusted(self) -> bool:
        return self.analysis.recognition.trusted

    @property
    def status(self) -> str:
        return self.analysis.status


class LiveBackendProtocol(Protocol):
    timings: TimingConfig
    on_pause: Callable[[str, str], None] | None

    def capture(self, *, focus: bool = False, settle: float = 0.0) -> LiveSnapshot: ...

    def preflight(
        self, plan: StepPlan, fresh: LiveSnapshot
    ) -> tuple[list[PreflightCheck], TileReading | None]: ...

    def click(
        self,
        plan: StepPlan,
        *,
        on_press: Callable[[float], None] | None = None,
        guard: Callable[[], None] | None = None,
    ) -> tuple[int, int]: ...

    def probe(self, plan: StepPlan) -> BatchProbe: ...

    def wait_focus(self, timeout: float) -> bool: ...

    def await_feedback(self, plan: StepPlan) -> Feedback: ...

    def victory(self, frame: np.ndarray) -> VictoryDetection: ...

    def await_victory(self, budget: float) -> tuple[LiveSnapshot, VictoryDetection]: ...


# ---- 实机后端 --------------------------------------------------------------


class LiveBackend:
    """把窗口抓取、识别、预检、点击、反馈和胜利判定包成一个可替换后端。"""

    def __init__(
        self,
        puzzle: Puzzle,
        info: WindowInfo,
        calibration: Calibration,
        *,
        glyphs: GlyphStore | None = None,
        theme: Theme = DEFAULT_THEME,
        count_cache: CountCache | None = None,
        timings: TimingConfig | None = None,
        on_pause: Callable[[str, str], None] | None = None,
        identity=None,
        title_probe: Callable[[np.ndarray], dict] | None = None,
        column_countdown: bool | None = None,
    ) -> None:
        self.puzzle = puzzle
        self.info = info
        self.calibration = calibration
        self.glyphs = glyphs if glyphs is not None else GlyphStore.load()
        self.theme = theme
        #: 阶段 13：游戏画布固定为标定时的画面尺寸，锚定客户区左上角；抓帧按画布子矩形
        #: 进行，窗口移动/放大都不改变画布内容，客户区小于画布或画布越屏才必须停下。
        self.canvas_size = (int(calibration.client_size[0]), int(calibration.client_size[1]))
        self.canvas_offset = (0, 0)
        self.count_cache = (
            count_cache
            if count_cache is not None
            else CountCache.load(puzzle.id, self.canvas_size)
        )
        self.baseline = info
        #: 最近一次核对通过的画布几何与窗口几何（用于识别“移动/缩放”事件）。
        self.geometry: CanvasGeometry | None = CanvasGeometry(
            hwnd=info.hwnd,
            client_origin=info.client_origin,
            client_size=info.client_size,
            canvas_size=self.canvas_size,
            canvas_offset=self.canvas_offset,
        )
        self.geometry_events: list[dict] = []
        self.timings = timings if timings is not None else DEFAULT_TIMING
        # 失焦等暂停条件先回调给控制器，再由控制器发暂停事件并等待恢复。
        self.on_pause = on_pause
        # 阶段 10：绑定时的关卡身份；每次边界抓帧后核对当前画面仍是这一关。
        self.identity = identity
        #: 「列倒计数」只在比较线索画面读数与布局公开值时影响口径；默认读游戏配置。
        self.column_countdown = (
            read_column_countdown() if column_countdown is None else bool(column_countdown)
        )
        self.title_probe = title_probe
        # 阶段 11：绑定帧由调用方直接交给适配器复用，不再多抓一张。
        self._seed_snapshot: LiveSnapshot | None = None
        # 最近一次按下前落点核对的结果（成功或失败都保留，供轨迹记录）。
        self.last_press_target: dict | None = None
        #: 最近一次标题/结构身份核对的毫秒耗时（性能日志用）。
        self.last_identity_ms: float | None = None
        #: 阶段 3A：标题探针与结构核对分开计时；缓存只影响评分，不影响身份结论。
        self.last_title_ms: float | None = None
        self.last_structure_ms: float | None = None
        self.last_title_cache: dict | None = None
        #: 阶段 2B-2：逐格增量识别的会话级缓存（与本次绑定同寿命）。
        self.frame_cache = FrameCache(
            mode=getattr(self.timings, "incremental_mode", "on"),
            audit_every=getattr(self.timings, "audit_every", 5),
        )
        #: 阶段 2B-3：标雷期间提前识别。一个绑定一份，最多一个在途任务。
        self.prefetcher = AdvancePrefetcher(
            mode=getattr(self.timings, "advance_mode", "on"),
            min_flags=getattr(self.timings, "advance_min_flags", 5),
            wait=getattr(self.timings, "advance_wait", 0.02),
        )
        #: 最近一次批尾取候选的结果（只用于日志与界面，不参与判断）。
        self.last_advance: Harvest | None = None
        #: 阶段 2B-4：最近一帧的整帧主色，作为下一帧背景统计快路的候选（严格过半才采信）。
        self.last_background: tuple[int, int, int] | None = None

    def seed(self, snapshot: LiveSnapshot) -> None:
        """把一张已经核对过的整帧交给下一次 ``observe()`` 复用。"""
        self._seed_snapshot = snapshot

    def take_seed(self) -> LiveSnapshot | None:
        snapshot, self._seed_snapshot = self._seed_snapshot, None
        return snapshot

    def snapshot_from_frame(
        self,
        image: np.ndarray,
        *,
        captured_at: float | None = None,
        geometry=None,
        frame_source: str = "frozen",
    ) -> LiveSnapshot:
        """在**已冻结的一帧**上做整帧识别，不抓新图（阶段 4A 候选试绑用）。

        进入额外关后要按标题候选排名在同一张帧上逐个试绑；每次重新抓图会让"同一张帧"
        的承诺失效，也会在候选之间读到不同画面。这里只做识别，不改窗口、不抓像素；
        调用方负责窗口/焦点核对与取消。
        """
        started = time.perf_counter()
        try:
            analysis = analyze(
                self.puzzle,
                image,
                info=self.baseline,
                calibration=self.calibration,
                theme=self.theme,
                glyphs=self.glyphs,
                frame_source=frame_source,
                count_cache=self.count_cache,
                column_countdown=self.column_countdown,
                cache=self.frame_cache,
                advance=None,
                # 试绑用的临时会话：即使读数可信也不写计数缓存，避免错误候选污染正式口径。
                save_cache=False,
                background_hint=(
                    self.last_background
                    if getattr(self.timings, "background_fast", True)
                    else None
                ),
                background_probe=getattr(self.timings, "background_probe", None),
            )
        except RecognitionError as exc:
            raise SessionStop("recalibrate", f"识别中止：{exc}") from exc
        finished = time.perf_counter()
        self.last_background = analysis.recognition.background
        return LiveSnapshot(
            frame=image,
            analysis=analysis,
            window=self.baseline,
            analyze_s=finished - started,
            geometry=geometry if geometry is not None else self.geometry,
            captured_at=latency.now() if captured_at is None else captured_at,
            source=frame_source,
        )

    def identity_check(self, snapshot: LiveSnapshot) -> dict | None:
        """用这张整帧核对关卡身份；没有身份信息时返回 ``None``（不参与判断）。

        ``last_identity_ms`` 记录标题探针 + 结构核对的毫秒耗时，只用于性能日志。
        阶段 3A：标题探针即使命中评分缓存，也仍在这张新帧上重新提取图案并完整执行结构
        核对；``last_title_ms`` / ``last_structure_ms`` 分开计时，``last_title_cache``
        记录本次请求是命中还是未命中（含失效原因）。
        """
        started = time.perf_counter()
        self.last_title_cache = None
        probe = None
        if self.title_probe is not None:
            probe = probe_frame(self.title_probe, snapshot.frame)
            if isinstance(probe, dict):
                cache = probe.get("cache")
                self.last_title_cache = dict(cache) if isinstance(cache, dict) else None
        titled = time.perf_counter()
        if self.identity is None:
            # 没有结构基线（例如绑定帧待复核）时仍独立核对标题。
            checked = check_title_only(self.puzzle.id, self.puzzle.title, probe)
        else:
            checked = self.identity.check(snapshot, title_probe=probe)
        finished = time.perf_counter()
        self.last_title_ms = (titled - started) * 1000.0
        self.last_structure_ms = (finished - titled) * 1000.0
        self.last_identity_ms = (finished - started) * 1000.0
        return checked

    def _find_baseline_window(self) -> tuple[WindowInfo, CanvasGeometry]:
        """核对窗口身份与画布可见性；允许窗口移动、客户区放大。

        阶段 13：画布是固定的 1024×768 且锚定客户区左上角，所以
        ``pid/hwnd`` 不变、客户区不小于画布、整块画布都在屏幕内时，画面内容与坐标仍然
        可信；窗口移动只改变画布原点，客户区放大只是多露出桌面。
        """
        try:
            current = find_window(hwnd=self.baseline.hwnd)
        except WindowError as exc:
            raise SessionStop("window-changed", f"窗口消失：{exc}") from exc
        if current.pid != self.baseline.pid:
            raise SessionStop(
                "window-changed", f"进程已变化：捕获时 {self.baseline.pid}，当前 {current.pid}"
            )
        geometry = canvas_geometry(current, self.canvas_size, offset=self.canvas_offset)
        if geometry.clipped:
            raise SessionStop(
                "window-changed",
                f"客户区 {current.client_size} 小于画布 {self.canvas_size}："
                "游戏画面被窗口边界裁切，无法整帧识别；请把窗口放大到至少画布尺寸",
            )
        if not geometry.on_screen:
            raise SessionStop(
                "window-changed",
                f"画布 {geometry.screen_rect} 越出屏幕 {geometry.screen_bounds}："
                "越界部分会被补黑；请把窗口移回屏幕内",
            )
        self._note_geometry(geometry)
        return current, geometry

    def _note_geometry(self, geometry: CanvasGeometry) -> None:
        """记录移动/缩放/DPI 变化，供轨迹与界面显示（不阻止继续核对）。"""
        previous = self.geometry
        if previous is not None:
            if (
                previous.canvas_origin != geometry.canvas_origin
                or previous.client_size != geometry.client_size
                or previous.dpi != geometry.dpi
            ):
                self.geometry_events.append(
                    {
                        "type": "geometry",
                        "moved": previous.canvas_origin != geometry.canvas_origin,
                        "resized": previous.client_size != geometry.client_size,
                        "dpi": [previous.dpi, geometry.dpi],
                        "canvas_origin": [list(previous.canvas_origin), list(geometry.canvas_origin)],
                        "client_size": [list(previous.client_size), list(geometry.client_size)],
                    }
                )
                # 客户区尺寸或 DPI 变化会改变像素与坐标的对应关系：逐格读数不能沿用。
                # 窗口平移不改变画布内容（画布锚定客户区左上角），因此不作废。
                if previous.client_size != geometry.client_size or previous.dpi != geometry.dpi:
                    self.invalidate_frames("geometry")
        self.geometry = geometry

    def invalidate_frames(self, reason: str) -> None:
        """作废逐格增量缓存（阶段 2B-2）：下一次抓帧整帧重读。

        同时作废在途的提前识别任务（阶段 2B-3）：暂停、失焦、停止、换关、撤旗、冲突
        之后，那一批的候选已经不代表当前画面，迟到的结果绝不能跨批次写入。
        """
        cache = getattr(self, "frame_cache", None)
        if cache is not None:
            cache.invalidate(reason)
        prefetcher = getattr(self, "prefetcher", None)
        if prefetcher is not None:
            prefetcher.cancel(reason)

    def force_frames(self, tile_ids) -> None:
        """把指定格子登记为下一帧必须重读（上批动作目标、撤旗目标）。"""
        cache = getattr(self, "frame_cache", None)
        if cache is not None:
            cache.force_tiles(tile_ids)

    def advance_submit(
        self,
        key: str,
        frame: np.ndarray,
        *,
        skip=(),
        expect_opened: str | None = None,
    ) -> str:
        """把一张只读快照交给后台做提前识别；返回空串表示已提交。"""
        prefetcher = getattr(self, "prefetcher", None)
        if prefetcher is None:
            return "no-prefetcher"
        mode = getattr(self.timings, "advance_mode", "on")
        prefetcher.mode = mode if mode in ("off", "on") else "on"
        prefetcher.min_flags = max(1, int(getattr(self.timings, "advance_min_flags", 5) or 1))
        prefetcher.wait = max(0.0, float(getattr(self.timings, "advance_wait", 0.02) or 0.0))
        if prefetcher.mode == "off":
            return "off"
        request = AdvanceRequest(
            key=str(key),
            puzzle=self.puzzle,
            frame=freeze(frame),
            calibration=self.calibration,
            theme=self.theme,
            # 后台不能和主线程共用一份可变字库：补学模板会改变匹配结果。
            glyphs=self.glyphs.snapshot(),
            skip=frozenset(str(tile_id) for tile_id in skip),
            expect_opened=expect_opened,
        )
        return prefetcher.submit(request)

    def cancel_advance(self, reason: str) -> None:
        """作废在途的提前识别任务（迟到结果不跨批次写入）。"""
        prefetcher = getattr(self, "prefetcher", None)
        if prefetcher is not None:
            prefetcher.cancel(reason)

    def wait_focus(self, timeout: float) -> bool:
        """等待用户把目标窗口切回前台；窗口消失或画面不可用时立即返回 ``False``。"""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                current, _geometry = self._find_baseline_window()
            except SessionStop:
                return False
            if foreground_hwnd() == current.hwnd:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self.timings.focus_poll)

    def _ensure_focus(self) -> None:
        """要求目标窗口在前台；失焦时先暂停等待用户显式恢复，超时才停止。"""
        foreground = foreground_hwnd()
        if foreground == self.baseline.hwnd:
            return
        detail = f"目标窗口不在前台（前台 {foreground}，目标 {self.baseline.hwnd}）"
        if self.on_pause is not None:
            self.on_pause("lost-focus", detail)
        if self.timings.focus_wait > 0 and self.wait_focus(self.timings.focus_wait):
            return
        raise SessionStop("lost-focus", detail, waited=self.timings.focus_wait > 0)

    def _current_window(self, *, focus: bool) -> tuple[WindowInfo, CanvasGeometry]:
        current, geometry = self._find_baseline_window()
        if focus:
            return current, geometry
        self._ensure_focus()
        # 等待期间用户可能移动过窗口，恢复后重新核对（画布原点按最新窗口重算）。
        return self._find_baseline_window()

    def capture(
        self,
        *,
        focus: bool = False,
        settle: float | None = None,
        advance_key: str | None = None,
    ) -> LiveSnapshot:
        started = time.perf_counter()
        current, geometry = self._current_window(focus=focus)
        settle_s = (
            settle
            if settle is not None
            else (self.timings.initial_settle if focus else 0.0)
        )
        grab_timings: dict = {}
        try:
            frame, geometry = capture_canvas(
                current,
                self.canvas_size,
                offset=self.canvas_offset,
                focus=focus,
                settle=settle_s,
                timings=grab_timings,
            )
        except WindowError as exc:
            raise SessionStop("window-changed", f"抓取失败：{exc}") from exc
        captured = time.perf_counter()
        try:
            after = find_window(hwnd=self.baseline.hwnd)
        except WindowError as exc:
            raise SessionStop("window-changed", f"抓取后窗口消失：{exc}") from exc
        if after.client_origin != current.client_origin or after.client_size != current.client_size:
            raise SessionStop(
                "window-changed", "抓取期间窗口位置或尺寸发生变化，画面与坐标不再对应"
            )
        #: 阶段 2B-2：模式跟 ``timings`` 走，开关跨会话生效。
        self.frame_cache.mode = getattr(self.timings, "incremental_mode", "on")
        self.frame_cache.audit_every = max(0, int(getattr(self.timings, "audit_every", 5) or 0))
        #: 阶段 2B-3：只有调用方明确点了批次键（批尾帧）才去取提前识别的候选。
        #: 取候选发生在**像素已经到手之后**、识别开始之前；所有点击此时都已完成。
        #: 等待时长单独记在 ``advance.waited_ms``，不计入 ``analyze_s``（并行耗时不能相加）。
        advance = None
        if advance_key is not None:
            prefetcher = getattr(self, "prefetcher", None)
            if prefetcher is not None:
                prefetcher.mode = getattr(self.timings, "advance_mode", "on")
                prefetcher.wait = max(
                    0.0, float(getattr(self.timings, "advance_wait", 0.02) or 0.0)
                )
                advance = prefetcher.harvest(advance_key, frame)
                self.last_advance = advance
        analyzed = time.perf_counter()
        #: 阶段 2B-4：整帧背景色用上一帧主色做候选（严格过半才采信，结果与不传完全一致）。
        background_hint = (
            self.last_background
            if getattr(self.timings, "background_fast", True)
            else None
        )
        try:
            analysis = analyze(
                self.puzzle,
                frame,
                info=after,
                calibration=self.calibration,
                theme=self.theme,
                glyphs=self.glyphs,
                frame_source="window",
                count_cache=self.count_cache,
                column_countdown=self.column_countdown,
                cache=self.frame_cache,
                advance=advance if advance is not None and advance.ok else None,
                background_hint=background_hint,
                background_probe=getattr(self.timings, "background_probe", None),
            )
        except RecognitionError as exc:
            raise SessionStop("recalibrate", f"识别中止：{exc}") from exc
        finished = time.perf_counter()
        self.geometry = geometry
        self.last_background = analysis.recognition.background
        return LiveSnapshot(
            frame=frame,
            analysis=analysis,
            window=after,
            capture_s=captured - started,
            analyze_s=finished - analyzed,
            geometry=geometry,
            wait_s=float(grab_timings.get("settle", 0.0)) / 1000.0,
            capture_timings=grab_timings,
            # 帧龄从像素到手的时刻算起：``analyze`` 再慢也不让这张帧"变新"。
            captured_at=captured,
            source="capture",
        )

    def clear_batch_hover(self, snapshot: LiveSnapshot, last_click: tuple[int, int]) -> bool:
        """只移开仍停在本批最后一次实际点击位置的光标。"""
        from .input import clear_hover_if_unchanged

        if snapshot.geometry is None or foreground_hwnd() != self.baseline.hwnd:
            return False
        try:
            return clear_hover_if_unchanged(last_click, snapshot.geometry.point(12, 100))
        except InputError:
            return False

    def clear_review_hover(self, snapshot: LiveSnapshot) -> bool:
        from .input import clear_hover_if_unchanged, cursor_position

        geometry = snapshot.geometry
        if geometry is None or foreground_hwnd() != self.baseline.hwnd:
            return False
        try:
            position = cursor_position()
            x, y = geometry.canvas_point(*position)
            for item in snapshot.analysis.recognition.review:
                if item.kind != "tile":
                    continue
                tile = self.puzzle.tile_or_none(item.id)
                if tile is None:
                    continue
                cx, cy = self.calibration.tile_center(tile)
                if abs(cx - x) <= 4 and abs(cy - y) <= 4:
                    return clear_hover_if_unchanged(position, geometry.point(12, 100))
        except InputError:
            pass
        return False

    def preflight(
        self, plan: StepPlan, fresh: LiveSnapshot
    ) -> tuple[list[PreflightCheck], TileReading | None]:
        checks, _current, reading = preflight(
            self.puzzle,
            fresh.analysis,
            fresh.window or self.baseline,
            plan,
            fresh.frame,
            theme=self.theme,
            glyphs=self.glyphs,
            canvas=fresh.geometry,
            canvas_size=self.canvas_size,
            canvas_offset=self.canvas_offset,
            # 同一帧的识别结果：复用背景色与目标读数，不再重做全图 np.unique。
            recognition=fresh.analysis.recognition,
        )
        return list(checks), reading

    def preflight_many(
        self, plans: Sequence[StepPlan], fresh: LiveSnapshot
    ) -> list[tuple[list[PreflightCheck], TileReading | None]]:
        """同一帧上一批计划的预检（窗口级核对只做一次，见 :func:`preflight_many`）。"""
        return preflight_many(
            self.puzzle,
            fresh.analysis,
            fresh.window or self.baseline,
            plans,
            fresh.frame,
            theme=self.theme,
            glyphs=self.glyphs,
            canvas=fresh.geometry,
            canvas_size=self.canvas_size,
            canvas_offset=self.canvas_offset,
            recognition=fresh.analysis.recognition,
        )

    def press_guard(self, plan: StepPlan) -> Callable[[], None]:
        """按下前的最后一道核对：前台、画布可见性、落点接收窗口与**目标画布坐标**。

        阶段 14：除了“落点还在窗口里”，还要求旧屏幕点在当前画布中仍等于计划目标。
        预检之后窗口又移动时旧点会漂到相邻格，这里直接拒绝，等新帧和新计划；
        同一位置重复核对通过时不额外抓帧，保持批次的快速派发。

        结果写进 ``last_press_target``，供轨迹记录；失败时抛 :class:`SessionStop`。
        """

        def guard() -> None:
            if plan.screen_point is None:
                raise SessionStop("input", "缺少屏幕坐标，无法核对落点")
            try:
                self.last_press_target = require_press_target(
                    self.baseline,
                    plan.screen_point[0],
                    plan.screen_point[1],
                    canvas_size=self.canvas_size,
                    canvas_offset=self.canvas_offset,
                    expect_canvas=plan.client_point,
                )
            except PressTargetError as exc:
                self.last_press_target = exc.info
                raise SessionStop(exc.code, f"按下前落点核对失败：{exc.detail}") from exc

            except WindowError as exc:
                self.last_press_target = {
                    "ok": False,
                    "code": "window-changed",
                    "point": list(plan.screen_point),
                    "baseline": self.baseline.hwnd,
                    "detail": str(exc),
                }
                raise SessionStop(
                    "window-changed", f"按下前落点核对失败：{exc}"
                ) from exc

        return guard

    def click(
        self,
        plan: StepPlan,
        *,
        on_press: Callable[[float], None] | None = None,
        guard: Callable[[], None] | None = None,
    ) -> tuple[int, int]:
        if plan.screen_point is None:
            raise SessionStop("input", "缺少屏幕坐标，无法点击")
        button = "left" if plan.kind is ActionKind.REVEAL else "right"
        from .input import InputError, send_click

        try:
            return send_click(
                plan.screen_point[0],
                plan.screen_point[1],
                button=button,
                hold=self.timings.hold,
                settle=self.timings.locate_settle,
                tolerance=self.timings.move_tolerance,
                attempts=self.timings.move_attempts,
                on_press=on_press,
                guard=guard if guard is not None else self.press_guard(plan),
            )
        except InputError as exc:
            raise SessionStop("input", f"点击失败：{exc}") from exc

    def probe(self, plan: StepPlan) -> BatchProbe:
        """批内轻量核对：前台 + 画布可见性 + 一帧裸抓 + 目标格单格读数。

        不做整帧识别、不重解。失焦或画面不可用（裁切/越屏/消失）直接抛
        :class:`SessionStop`，由调用方停止派发后续点击；目标格读数交给调用方判断是否跳过。

        阶段 2B-4：分段计时写进 ``BatchProbe.timings``（``check`` 前后台核对、``grab`` 区域
        BitBlt、``convert`` BGRA→RGB、``recheck`` 抓后窗口复核、``victory`` 胜利判定、
        ``background``/``sample``/``classify``/``ocr`` 读格四段、``total`` 合计）。
        这些段互不重叠，合起来等于 ``total``；它们与 ``capture_s``/``read_s`` 是同一段
        时间的两种切法，**不能相加**。
        """
        started = time.perf_counter()
        foreground = foreground_hwnd()
        if foreground != self.baseline.hwnd:
            raise SessionStop(
                "lost-focus",
                f"批内失焦（前台 {foreground}，目标 {self.baseline.hwnd}）；已停止派发后续点击",
            )
        current, _geometry = self._find_baseline_window()
        checked = time.perf_counter()
        grab_timings: dict = {}
        try:
            frame, geometry = capture_canvas(
                current,
                self.canvas_size,
                offset=self.canvas_offset,
                focus=False,
                settle=0.0,
                timings=grab_timings,
            )
        except WindowError as exc:
            raise SessionStop("window-changed", f"批内抓取失败：{exc}") from exc
        captured = time.perf_counter()
        try:
            after = find_window(hwnd=self.baseline.hwnd)
        except WindowError as exc:
            raise SessionStop("window-changed", f"批内窗口消失：{exc}") from exc
        if (
            after.client_origin != current.client_origin
            or after.client_size != current.client_size
        ):
            raise SessionStop(
                "window-changed", "批内窗口位置或尺寸发生变化，剩余动作不再派发"
            )
        rechecked = time.perf_counter()
        won = background_victory(frame, self.puzzle, self.calibration) is not None or victory_visible(frame)
        checked_victory = time.perf_counter()

        def breakdown(region: tuple[int, int], read: dict | None = None, *, done=None) -> dict:
            """把这一帧的各段耗时拼成一份日志用的字典（不重叠，可相加到 ``total``）。"""
            read = read or {}
            return {
                "check": round((checked - started) * 1000.0, 3),
                "settle": grab_timings.get("settle", 0.0),
                "geometry": grab_timings.get("geometry", 0.0),
                "grab": grab_timings.get("grab", 0.0),
                "convert": grab_timings.get("convert", 0.0),
                "recheck": round((rechecked - captured) * 1000.0, 3),
                "victory": round((checked_victory - rechecked) * 1000.0, 3),
                "background": read.get("background", 0.0),
                "background_probe": read.get("background_probe"),
                "background_sample": read.get("background_sample"),
                "background_pack": read.get("background_pack"),
                "background_count": read.get("background_count"),
                "sample": read.get("sample", 0.0),
                "classify": read.get("classify", 0.0),
                "ocr": read.get("ocr", 0.0),
                "total": round(((done or time.perf_counter()) - started) * 1000.0, 3),
                "region": [int(region[0]), int(region[1])],
                # 背景统计是否走了快路：1 命中，0 回落原算法（``None`` 表示没用候选）。
                "fast": read.get("background_fast"),
            }

        region = (geometry.screen_rect[2] - geometry.screen_rect[0],
                  geometry.screen_rect[3] - geometry.screen_rect[1])
        if won:
            return BatchProbe(
                ok=False,
                tile_id=plan.tile_id,
                code="victory",
                detail="已检测到胜利画面",
                timings=breakdown(region),
            )
        hint = (
            self.last_background
            if getattr(self.timings, "background_fast", True)
            else None
        )
        read_timings: dict = {}
        try:
            reading = read_tile(
                self.puzzle,
                frame,
                self.calibration,
                plan.tile_id,
                theme=self.theme,
                glyphs=self.glyphs,
                background_hint=hint,
                background_probe=getattr(self.timings, "background_probe", None),
                timings=read_timings,
            )
        except RecognitionError as exc:
            done = time.perf_counter()
            return BatchProbe(
                ok=False,
                tile_id=plan.tile_id,
                code="unclear",
                detail=f"目标格单格读取失败：{exc}",
                capture_s=captured - started,
                read_s=done - captured,
                client_origin=after.client_origin,
                frame=frame,
                timings=breakdown(region, read_timings, done=done),
            )
        done = time.perf_counter()
        return BatchProbe(
            ok=True,
            tile_id=plan.tile_id,
            reading=reading,
            capture_s=captured - started,
            read_s=done - captured,
            client_origin=after.client_origin,
            frame=frame,
            timings=breakdown(region, read_timings, done=done),
        )

    def await_feedback(self, plan: StepPlan) -> Feedback:
        return await_feedback(
            self.puzzle,
            self.baseline,
            self.calibration,
            plan,
            theme=self.theme,
            glyphs=self.glyphs,
            interval=self.timings.feedback_interval,
            budget=self.timings.feedback_budget,
            on_pause=self.on_pause,
            wait_focus=lambda: self.wait_focus(self.timings.focus_wait),
            canvas_size=self.canvas_size,
            canvas_offset=self.canvas_offset,
        )

    def victory(self, frame: np.ndarray) -> VictoryDetection:
        return background_victory(frame, self.puzzle, self.calibration) or detect_victory(frame)

    def await_victory(self, budget: float) -> tuple[LiveSnapshot, VictoryDetection]:
        deadline = time.monotonic() + max(0.0, budget)
        last: tuple[LiveSnapshot, VictoryDetection] | None = None
        while True:
            snapshot = self.capture(focus=False, settle=self.timings.victory_settle)
            detection = self.victory(snapshot.frame)
            last = (snapshot, detection)
            if detection.confirmed or time.monotonic() >= deadline:
                return last
            time.sleep(self.timings.victory_interval)


# ---- 求解与动作 ------------------------------------------------------------


@dataclass
class Solution:
    snapshot: LiveSnapshot
    observation: Observation
    result: RoundResult
    solve_s: float = 0.0


def _action_allowed(action: Action, snapshot: LiveSnapshot) -> bool:
    reading = snapshot.analysis.recognition.tiles.get(action.tile_id)
    if reading is None:
        return False
    if action.kind is ActionKind.UNFLAG:
        return reading.state in _FLAGGED
    return reading.state in _REVEALABLE


def _choose_action(actions: tuple[Action, ...], snapshot: LiveSnapshot) -> Action | None:
    """先清掉挡住已证明安全格的错误旧旗，再翻格，最后插旗；同类按求解器顺序。"""
    for kind in (ActionKind.UNFLAG, ActionKind.REVEAL, ActionKind.FLAG):
        allowed = [
            action
            for action in actions
            if action.kind is kind and _action_allowed(action, snapshot)
        ]
        if allowed:
            return allowed[0]
    return None


def _proven_action(action: Action, result: RoundResult) -> Action | None:
    """``unflag`` 由同一格的已证明 ``reveal`` 背书；其余动作必须原样出现在证明里。"""
    if action.kind is ActionKind.UNFLAG:
        reveal = Action(ActionKind.REVEAL, action.tile_id)
        return reveal if reveal in result.actions else None
    return action if action in result.actions else None


def _matches(kind: ActionKind, reading: TileReading) -> bool:
    if kind is ActionKind.REVEAL:
        return reading.state is TileState.OPENED
    if kind is ActionKind.UNFLAG:
        return reading.state in _CLEARED
    return reading.state is TileState.FLAGGED


def _batch_target_visible(recognition, action: dict) -> bool:
    tile_id = action["tile_id"]
    kind = ActionKind(action["kind"])
    if kind is ActionKind.REVEAL:
        return tile_id in recognition.observation.open_clues
    reading = recognition.tiles.get(tile_id)
    return reading is not None and _matches(kind, reading)


def _untrusted_code(status: str) -> str:
    """把整帧状态映射成明确的停止代码。"""
    if status == "recalibrate":
        return "recalibrate"
    if status == "needs-review":
        return "needs-review"
    return "untrusted-snapshot"


def _observation_summary(observation: Observation, *, hud: dict | None = None) -> dict:
    """观察摘要；``hud`` 是同一帧的界面计数原始读数（没有就读不到，一律留空）。"""
    summary = {
        "open_clues": {key: value for key, value in sorted(observation.open_clues.items())},
        "clue_counts": {key: value for key, value in sorted(observation.clue_counts.items())},
        "confirmed_mines": sorted(observation.confirmed_mines),
    }
    if hud:
        summary["hud_counts"] = {key: int(value) for key, value in sorted(hud.items())}
    return summary


def _hud_counts(snapshot: "LiveSnapshot | None") -> dict | None:
    """一帧识别到的界面计数原始读数（``hud_value``），不是换算后的绝对值。"""
    if snapshot is None:
        return None
    readings = snapshot.analysis.recognition.counts
    values = {
        key: int(reading.hud_value)
        for key, reading in readings.items()
        if reading.hud_value is not None
    }
    return values or None


def _projected_end(snapshot: LiveSnapshot, previous: Observation, actions: tuple[Action, ...]) -> Observation | None:
    """仅用于胜利画面。用已证明的雷位及实际发送的动作补齐被遮住的格子。"""
    screen = snapshot.analysis.recognition.observation
    flags = set(previous.confirmed_mines)
    opened = dict(previous.open_clues)
    opened.update(screen.open_clues)
    for action in actions:
        if action.kind is ActionKind.FLAG:
            flags.add(action.tile_id)
        elif action.kind is ActionKind.REVEAL:
            opened.setdefault(action.tile_id, None)
    tiles = snapshot.analysis.puzzle.tiles
    if (len(flags) != previous.clue_counts.get("total") or flags.intersection(opened)
            or flags | set(opened) != {t.id for t in tiles}):
        return None
    for tile in tiles:
        if tile.id in flags:
            continue
        value = len(flags.intersection(tile.edges))
        if opened[tile.id] is not None and opened[tile.id] != value:
            return None
        if tile.id not in previous.open_clues and tile.id not in screen.open_clues:
            opened[tile.id] = value
    return Observation(opened, previous.clue_counts, frozenset(flags))


def victory_observation(snapshot: LiveSnapshot, previous: Observation | None = None,
                        actions: tuple[Action, ...] = ()) -> dict | None:
    """胜利帧仍有棋盘。仅在终局显示时采用完整可见的旗位，不作为下一轮证明。"""
    recognition = snapshot.analysis.recognition
    screen = recognition.observation
    flags = recognition.flags
    if not recognition.tiles or set(screen.open_clues) | flags != set(recognition.tiles):
        if previous is not None and actions:
            final = _projected_end(snapshot, previous, actions)
            if final is not None:
                return _observation_summary(final)
        return None
    counts = dict(previous.clue_counts) if previous is not None else {}
    counts.update(screen.clue_counts)
    if counts.get("total", len(flags)) != len(flags):
        return None
    final = Observation(screen.open_clues, counts, flags)
    return _observation_summary(final, hud=_hud_counts(snapshot))


_CONFLICT_LIST_LIMIT = 40


def _conflict_delta(delta: dict | None) -> dict | None:
    """把 ``observation_delta`` 压缩成可写进日志的差异（超长列表只留前 40 项 + 总数）。"""
    if delta is None:
        return None
    added_open = dict(delta.get("added_open") or {})
    return {
        "consistent": bool(delta.get("consistent")),
        "added_open": dict(list(added_open.items())[:_CONFLICT_LIST_LIMIT]),
        "added_open_total": len(added_open),
        "removed_open": list(delta.get("removed_open") or [])[:_CONFLICT_LIST_LIMIT],
        "removed_open_total": len(delta.get("removed_open") or ()),
        "changed_open": dict(
            list((delta.get("changed_open") or {}).items())[:_CONFLICT_LIST_LIMIT]
        ),
        "changed_open_total": len(delta.get("changed_open") or ()),
        "added_counts": dict(list((delta.get("added_counts") or {}).items())[:_CONFLICT_LIST_LIMIT]),
        "removed_counts": list(delta.get("removed_counts") or [])[:_CONFLICT_LIST_LIMIT],
        "changed_counts": dict(
            list((delta.get("changed_counts") or {}).items())[:_CONFLICT_LIST_LIMIT]
        ),
        "added_mines": len(delta.get("added_mines") or ()),
        "removed_mines": len(delta.get("removed_mines") or ()),
    }


def conflict_report(
    *,
    stage: str,
    proof: Observation,
    first: "LiveSnapshot",
    first_delta: dict | None,
    current: "LiveSnapshot",
    current_delta: dict | None,
    retried: bool,
    hover_moved: bool | None,
    victory: "VictoryDetection | None",
    entries: list[dict],
) -> dict:
    """批尾冲突的可核对差异：阶段、两帧差异、涉及格与线索、是否移开光标、终局判定。

    不含截图、不含雷位、不含“答案”：只写公开读数（已翻数字与线索计数）的前后值、
    涉及的格 ID 与线索 ID，以及每个已发送动作的处置。这两个帧的差异就是判断
    “是哪一步对不上”的唯一依据，因此不能只留一句 ``inconsistent``。
    """
    def frame(snapshot: "LiveSnapshot", delta: dict | None) -> dict:
        recognition = snapshot.analysis.recognition
        return {
            "status": snapshot.status,
            "trusted": snapshot.trusted,
            "review": len(recognition.review),
            "excluded": len(recognition.excluded),
            "opened": len(recognition.observation.open_clues),
            "counts": {
                key: value for key, value in sorted(recognition.observation.clue_counts.items())
            },
            "hud": _hud_counts(snapshot),
            "hud_issues": {
                key: reading.to_json() for key, reading in recognition.counts.items()
                if not reading.trusted or reading.hud_value is None
            },
            "delta": _conflict_delta(delta),
        }

    first_frame = frame(first, first_delta)
    current_frame = frame(current, current_delta)
    if retried:
        # 补读一次是否真的改掉了差异：只看“冲突项集合是否变小/变了”。
        before = first_delta or {}
        after = current_delta or {}
        keys = ("removed_open", "changed_open", "removed_counts", "changed_counts")
        first_frame["conflict_items"] = sum(len(before.get(key) or ()) for key in keys)
        current_frame["conflict_items"] = sum(len(after.get(key) or ()) for key in keys)
        current_frame["retry_cleared"] = current_frame["conflict_items"] == 0
    tiles: set[str] = set()
    clues: set[str] = set()
    for delta in (first_delta, current_delta):
        if not delta:
            continue
        tiles |= set(delta.get("removed_open") or ())
        tiles |= set((delta.get("changed_open") or {}).keys())
        tiles |= set((delta.get("added_open") or {}).keys())
        clues |= set(delta.get("removed_counts") or ())
        clues |= set((delta.get("changed_counts") or {}).keys())
        clues |= set((delta.get("added_counts") or {}).keys())
    return {
        "stage": stage,
        "retried": retried,
        "hover_moved": hover_moved,
        "first_frame": first_frame,
        "retry_frame": current_frame if retried else None,
        "tiles": sorted(tiles),
        "clues": sorted(clues),
        "victory": None if victory is None else victory.to_json(),
        "proof": {
            "opened": len(proof.open_clues),
            "counts": len(proof.clue_counts),
            "confirmed_mines": len(proof.confirmed_mines),
        },
        "sent_actions": [
            {
                "action_id": entry.get("action_id"),
                "action": entry.get("action"),
                "disposition": entry.get("disposition"),
                "tail_state": entry.get("tail_state"),
            }
            for entry in entries
            if entry.get("sent") or entry.get("disposition") in ("confirmed", "sent-unconfirmed")
        ][:_CONFLICT_LIST_LIMIT],
    }


def _round_summary(result: RoundResult) -> dict:
    return {
        "status": result.status.value,
        "detail": result.detail,
        "action_count": len(result.actions),
        "actions": [
            {"kind": action.kind.value, "tile_id": action.tile_id} for action in result.actions
        ],
    }


# ---- 适配器 ----------------------------------------------------------------


@dataclass
class ApplyOutcome:
    requested: tuple[Action, ...] = ()
    executed: bool = False
    partial: bool = False
    action: Action | None = None
    action_id: str | None = None
    batch_id: str | None = None
    proof_id: str | None = None
    batch: bool = False
    entries: list[dict] = field(default_factory=list)
    sent: int = 0
    skipped: int = 0
    unsent: int = 0
    presses: list[float] = field(default_factory=list)
    batch_span_s: float = 0.0
    interval_median_s: float | None = None
    interval_p95_s: float | None = None
    tail_confirm_s: float | None = None
    click: dict | None = None
    feedback: Feedback | None = None
    checks: list[dict] = field(default_factory=list)
    verified_snapshot: LiveSnapshot | None = None
    after_snapshot: LiveSnapshot | None = None
    before_solution: Solution | None = None
    observation_before: Observation | None = None
    observation_after: Observation | None = None
    hud_before: dict | None = None
    # 阶段 10：关卡身份核对、去旗的目标前后状态与安全证明。
    identity: dict | None = None
    state_before: str | None = None
    state_after: str | None = None
    safety: dict | None = None
    verification: dict | None = None
    confirmed: dict | None = None
    new_clues: dict | None = None
    victory: VictoryDetection | None = None
    stop: str | None = None
    stop_detail: str = ""
    timings: dict = field(default_factory=dict)
    #: 阶段 2A：首击链路标记（``latency.CHAIN``），只用于性能日志，不参与判断。
    marks: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "requested": [
                {"kind": action.kind.value, "tile_id": action.tile_id}
                for action in self.requested
            ],
            "executed": self.executed,
            "partial": self.partial,
            "action": None
            if self.action is None
            else {"kind": self.action.kind.value, "tile_id": self.action.tile_id},
            "action_id": self.action_id,
            "batch_id": self.batch_id,
            "proof_id": self.proof_id,
            "batch": self.batch,
            "entries": self.entries,
            "sent": self.sent,
            "skipped": self.skipped,
            "unsent": self.unsent,
            "presses": [round(value, 4) for value in self.presses],
            "batch_span_s": round(self.batch_span_s, 4),
            "interval_median_s": self.interval_median_s,
            "interval_p95_s": self.interval_p95_s,
            "tail_confirm_s": self.tail_confirm_s,
            "click": self.click,
            "feedback": None if self.feedback is None else self.feedback.to_json(),
            "checks": self.checks,
            "observation_before": None
            if self.observation_before is None
            else _observation_summary(self.observation_before, hud=self.hud_before),
            "observation_after": self.observation_after,
            "identity": self.identity,
            "state_before": self.state_before,
            "state_after": self.state_after,
            "safety": self.safety,
            "verification": self.verification,
            "confirmed": self.confirmed,
            "new_clues": self.new_clues,
            "victory": None if self.victory is None else self.victory.to_json(),
            "stop": self.stop,
            "stop_detail": self.stop_detail,
            "timings": self.timings,
        }


class LiveAdapter:
    """``BoardAdapter`` 的实机实现。

    - ``observe()`` 返回最新**可信**快照的观察（含跨轮累计的 ``confirmed_mines``）。
    - ``apply()`` 点击前用最新帧整帧重识别并重解。只给一个动作时沿用阶段 4 的单步语义；
      给多个动作时按阶段 5 的批次语义执行：批次开始只做一次完整验证并冻结同一份证明
      快照，批内近连续点击，批尾一次整帧统一确认后再求解。
    - ``completed()`` 由实测胜利画面驱动。
    """

    def __init__(
        self,
        puzzle: Puzzle,
        backend: LiveBackendProtocol,
        *,
        execute: bool,
        time_limit: float = 15.0,
        confirmed_mines=frozenset(),
        timings: TimingConfig | None = None,
    ) -> None:
        self.puzzle = puzzle
        self.backend = backend
        self.execute = execute
        self.time_limit = time_limit
        self.timings = timings if timings is not None else DEFAULT_TIMING
        self.topology = topology_from_puzzle(puzzle)
        self.confirmed_mines: set[str] = set(confirmed_mines)
        self.snapshot: LiveSnapshot | None = None
        self.solution: Solution | None = None
        self.last_apply: ApplyOutcome | None = None
        self.victory: VictoryDetection = VictoryDetection(False, 0.0, "尚未检测")
        self.timings_totals = {
            "captures": 0,
            "capture_s": 0.0,
            "recognize_s": 0.0,
            "solve_s": 0.0,
            "solves": 0,
            "probes": 0,
            "probe_capture_s": 0.0,
            "probe_read_s": 0.0,
            "confirm_s": 0.0,
            "feedback_capture_s": 0.0,
            "feedback_read_s": 0.0,
            "feedback_sleep_s": 0.0,
            "batch_count": 0,
            "batch_actions": 0,
            "batch_tail_s": 0.0,
        }
        self._first_capture = True
        # 阶段 2B-1：连续自动运行复用上一批的批尾整帧。
        # ``_tail_carry`` 记录"哪一张快照、来自哪一批、当时是否真的可以复用"；
        # 只要 ``self.snapshot`` 换了对象（refresh / 新抓帧 / 身份失败），复用自动失效。
        self._tail_carry: dict | None = None
        self._last_capture_purpose = None
        #: 每一类真实抓图的次数（计划 / 执行前 / probe / 批尾 / 重试 / 终局 / 绑定）。
        self.capture_purposes: dict[str, int] = {}
        #: 复用统计：命中、失效次数与失效原因；性能日志收尾时整包写进 ``end`` 行。
        self.reuse_stats: dict = {"hits": 0, "misses": 0, "reasons": {}}
        #: 最近一次复用判定（规划那一轮读它写进 ``round`` 事件）。
        self.last_reuse: dict | None = None
        # 阶段 7：外部（GUI）可以随时把这里置为返回 True 的回调，批内下一次派发前生效。
        self.cancel: Callable[[], bool] | None = None
        # 阶段 10：最近一次边界整帧的身份核对结果（成功或失败都保留，供事件与日志）。
        self.last_identity: dict | None = None
        # 身份核对失败时保留那张画面，供界面显示与事后定位。
        self.last_identity_snapshot: LiveSnapshot | None = None
        self.review_retry: tuple[LiveSnapshot, bool, LiveSnapshot] | None = None
        # 最近一次求解的分解（含可见旗重证轮数），性能日志与验收用。
        self.last_solve_meta: dict = {}
        #: 阶段 2C：下一次求解是否顺带记录单步解释（只由 ``session.prepare(explain=True)`` 打开）。
        self.explain_next = False
        # 阶段 2B-3：本批的提前识别作业（``None`` 表示本批不参与）。
        self._advance: dict | None = None
        self._advance_seq = 0

    # -- 内部 ---------------------------------------------------------

    def identity_stop(self, snapshot: LiveSnapshot, *, allow_reset: bool = False) -> dict | None:
        """核对这张边界整帧是否仍是绑定的那一关；不通过时返回核对结果。"""
        won = background_victory(snapshot.frame, snapshot.analysis.puzzle, snapshot.analysis.calibration)
        if won or victory_visible(snapshot.frame):
            self.snapshot, self.solution = snapshot, None
            self.victory = won or self.backend.victory(snapshot.frame)
            raise SessionStop("victory", "已确认胜利，自动运行已停止")
        checker = getattr(self.backend, "identity_check", None)
        if checker is None:
            return None
        result = checker(snapshot)
        if result is None:
            return None
        # 仅新计划允许同关 RESET。执行旧计划前仍严格检查已翻格是否消失。
        structure = result.get("structure") or {}
        identity = getattr(self.backend, "identity", None)
        if (
            allow_reset and snapshot.trusted and identity is not None
            and result.get("code") == "structure-mismatch"
            and structure.get("lost_opened") and not structure.get("changed_clues")
            and not structure.get("changed_tiles")
            and (result["title"]["match"] or structure.get("matched_clues"))
            and not snapshot.analysis.recognition.flags
        ):
            # 只移除已回盖的格，保留绑定时的数字指纹，供再次翻开时核对。
            self.backend.identity = replace(
                identity, opened_ids=identity.opened_ids.difference(structure["lost_opened"])
            )
            # 同关 RESET：此前记下的逐格读数全部作废（棋盘已回到开局画面）。
            self.invalidate_frames("reset")
            result = checker(snapshot)
        self.last_identity = result
        if result.get("ok"):
            self.last_identity_snapshot = None
            return None
        self.last_identity_snapshot = snapshot
        return result

    def cancelled(self) -> bool:
        """外部是否请求停止（暂停 / 停止）；只在两次点击之间采样。"""
        return bool(self.cancel is not None and self.cancel())

    def record_snapshot(self, snapshot: LiveSnapshot, purpose: str = "plan") -> None:
        """记一次**真实**抓帧与整帧识别。

        复用批尾快照的那一轮**不能**再调用本方法：抓图与识别在那张帧上已经记过一次，
        再记就是重复计时。``purpose`` 用来分开统计计划 / 执行前 / 批尾 / 重试 / 终局。
        """
        self.timings_totals["captures"] += 1
        self._last_capture_purpose = purpose
        self.timings_totals["capture_s"] += snapshot.capture_s
        self.timings_totals["recognize_s"] += snapshot.analyze_s
        self._count_capture(purpose)

    def _count_capture(self, purpose: str) -> None:
        self.capture_purposes[purpose] = self.capture_purposes.get(purpose, 0) + 1

    # -- 阶段 2B-1：批尾快照复用 -------------------------------------

    def _note_tail(
        self,
        snapshot: LiveSnapshot,
        *,
        batch_id: str | None,
        stop: str | None,
        conflict: bool,
        victory: bool,
    ) -> None:
        """记下这一批的批尾整帧，供下一轮规划**一次性**复用。

        这里只登记事实（哪张帧、哪一批、当时算不算成功收尾）；能不能复用由
        :meth:`carry_decision` 在下一轮真正要规划时判断。
        """
        self._tail_carry = {
            "snapshot": snapshot,
            "batch_id": batch_id,
            "retried": self._last_capture_purpose == "retry",
            "puzzle_id": self.puzzle.id,
            "stop": stop,
            "trusted": snapshot.trusted,
            "status": snapshot.status,
            "conflict": bool(conflict),
            "victory": bool(victory),
        }
        if conflict:
            # 批尾整帧冲突说明画面与读数可能不一致：逐格缓存整份作废。
            self.invalidate_frames("conflict")

    def invalidate_carry(self, reason: str) -> None:
        """作废批尾复用（暂停、停止、失焦、换关、几何变化等），并记下原因。"""
        if self._tail_carry is None:
            return
        reasons = self.reuse_stats.setdefault("invalidations", {})
        reasons[reason] = reasons.get(reason, 0) + 1
        self._tail_carry = None

    def invalidate_frames(self, reason: str) -> None:
        """作废逐格增量缓存（阶段 2B-2）；后端不支持时什么都不做。"""
        invalidate = getattr(self.backend, "invalidate_frames", None)
        if invalidate is not None:
            invalidate(reason)

    def force_frames(self, tile_ids) -> None:
        """把指定格子登记为下一帧必须重读（逐格增量识别）。"""
        force = getattr(self.backend, "force_frames", None)
        if force is not None:
            force(tile_ids)

    # -- 阶段 2B-3：标雷期间提前识别 ------------------------------------

    @property
    def advance_supported(self) -> bool:
        """后端是否支持提前识别（测试替身与旧后端没有这一项）。"""
        return getattr(self.backend, "advance_submit", None) is not None

    def advance_stats(self) -> dict:
        """整局的提前识别统计（写进 ``end`` 行；没有提交过就是空字典）。"""
        prefetcher = getattr(self.backend, "prefetcher", None)
        if prefetcher is None:
            return {}
        return prefetcher.stats()

    def _advance_begin(self, outcome: ApplyOutcome, plans) -> None:
        """决定本批是否值得提前识别：只用「严格先翻后标 + 至少 N 面旗」的批次。

        源帧是**首个标雷动作按下前**那一帧 probe 画面：此时本批的翻开都已按下，之后的
        变化只有旗子。少于 ``advance_min_flags`` 面旗时重叠窗口太短，不启动。
        """
        self._advance = None
        if not self.advance_supported:
            return
        if getattr(self.timings, "advance_mode", "on") == "off":
            return
        min_flags = max(1, int(getattr(self.timings, "advance_min_flags", 5) or 1))
        flags = [index for index, plan in enumerate(plans) if plan.kind is ActionKind.FLAG]
        if len(flags) < min_flags:
            return
        first = flags[0]
        if flags != list(range(first, len(plans))):
            # 只有"标雷全部排在最后"（严格先翻后标）时，源帧之后要变的才只有旗子。
            return
        previous = plans[first - 1] if first else None
        expects = previous is not None and previous.kind is ActionKind.REVEAL
        self._advance_seq += 1
        self._advance = {
            "key": f"{outcome.batch_id or 'batch'}#{self._advance_seq}",
            "index": first,
            "next": flags[1:],
            "flags": [plans[index].tile_id for index in flags],
            "expect_opened": previous.tile_id if expects else None,
            "submitted": False,
            "detail": "",
            "done": False,
        }

    def _advance_try(self, probe) -> None:
        """在首个标雷动作的 probe 帧上启动后台预读（只提交一次，不阻塞点击）。"""
        job = self._advance
        if job is None or job["submitted"]:
            return
        frame = getattr(probe, "frame", None)
        if frame is None:
            job["detail"] = "no-frame"
            return
        reason = self.backend.advance_submit(
            job["key"],
            frame,
            skip=job["flags"],
            expect_opened=job["expect_opened"],
        )
        if not reason:
            job["submitted"] = True
            job["detail"] = "submitted"
            return
        job["detail"] = reason
        # 在途任务还没结束（上一批太近）：挪到下一个标雷动作的 probe 再试一次。
        if job["next"]:
            job["index"] = job["next"].pop(0)
        else:
            job["detail"] = f"{reason}:give-up"

    def _advance_cancel(self, reason: str) -> None:
        """作废本批作业（暂停、停止、失焦、换关、批次提前结束）。"""
        job = self._advance
        self._advance = None
        if job is None:
            return
        cancel = getattr(self.backend, "cancel_advance", None)
        if cancel is not None:
            cancel(reason)

    def _advance_merge(self, snapshot: LiveSnapshot) -> dict | None:
        """把这一批的提前识别结果整理成日志块（并入批尾识别结果）。"""
        job = self._advance
        self._advance = None
        if job is None:
            return None
        block: dict = {
            "key": job["key"],
            "index": job["index"],
            "submitted": job["submitted"],
            "detail": job["detail"] or None,
            "flags": len(job["flags"]),
            "expect_opened": job["expect_opened"],
            # 借用的是批内已抓过的 probe 画面：本阶段不额外抓图。
            "extra_captures": 0,
        }
        harvest = getattr(self.backend, "last_advance", None)
        if harvest is not None:
            block.update(
                {
                    "status": harvest.status,
                    "candidates": harvest.tiles,
                    "matched": harvest.matched,
                    "mismatched": harvest.mismatched,
                    "waited_ms": round(harvest.waited_ms, 3),
                    "thread_ms": round(harvest.thread_ms, 3),
                    "sample_ms": round(harvest.sample_ms, 3),
                    "classify_ms": round(harvest.classify_ms, 3),
                    "source_ready": harvest.source_ready,
                }
            )
        recorded = getattr(snapshot.analysis.recognition, "advance", None) or {}
        block["used"] = int(recorded.get("used") or 0)
        block["declined"] = recorded.get("declined")
        return block


    def carry_decision(self) -> tuple[LiveSnapshot | None, str]:
        """上一批的批尾整帧能否用于下一轮规划（只读；返回 ``(快照, 失效原因)``）。"""
        carry = self._tail_carry
        if carry is None:
            return None, "no-tail"
        snapshot: LiveSnapshot = carry["snapshot"]
        if self.snapshot is not snapshot:
            return None, "replaced"
        if carry.get("puzzle_id") != self.puzzle.id:
            return None, "level-changed"
        if not self.timings.carry_tail:
            return None, "disabled"
        if carry.get("stop"):
            return None, f"stop:{carry['stop']}"
        if not carry.get("trusted"):
            return None, f"untrusted:{carry.get('status')}"
        if carry.get("conflict"):
            return None, "conflict"
        if carry.get("victory"):
            return None, "victory"
        if carry.get("retried"):
            return None, "retry"
        if self.cancelled():
            return None, "cancelled"
        if snapshot.captured_at <= 0.0:
            return None, "unknown-age"
        age = latency.now() - snapshot.captured_at
        if age > max(0.0, float(self.timings.carry_max_age)):
            return None, "stale"
        return snapshot, ""

    def _note_reuse(self, hit: bool, reason: str = "", **extra) -> None:
        """记一次复用判定（命中 / 失效原因），供性能日志汇总。"""
        key = "hits" if hit else "misses"
        self.reuse_stats[key] = self.reuse_stats.get(key, 0) + 1
        if not hit and reason:
            reasons = self.reuse_stats.setdefault("reasons", {})
            reasons[reason] = reasons.get(reason, 0) + 1
        record = {"hit": hit}
        if reason:
            record["reason"] = reason
        record.update(extra)
        self.last_reuse = record

    def _observe_carried(self, snapshot: LiveSnapshot) -> Observation:
        """用上一批的批尾整帧规划这一轮。

        复用帧仍要做身份核对（跳过抓图不等于跳过核对）；核对不通过就退回新抓帧，
        让原有流程按同样规则停下——复用是优化，不允许新增停机路径。
        """
        carry = self._tail_carry or {}
        age = max(0.0, latency.now() - snapshot.captured_at)
        # 一次性消费：同一张帧不得连续规划两轮。
        self._tail_carry = None
        try:
            identity = self.identity_stop(snapshot)
        except SessionStop:
            # 胜利画面：照常停下来，不因为走了复用分支而压掉终局事件。
            self._note_reuse(False, "victory-frame", age_ms=round(age * 1000.0, 3))
            raise
        if identity is not None:
            # 身份不成立：不在这里停机，退回新抓帧由原流程处理（它会再核对一次）。
            self._note_reuse(
                False, f"identity:{identity.get('code')}", age_ms=round(age * 1000.0, 3)
            )
            self.snapshot, self.solution = None, None
            return self.observe()
        # 解一定要重算：只复用像素与识别结果，不复用旧计划或旧证明。
        self.solution = self.solve(snapshot)
        result = self.solution.result
        if result.status is not RoundStatus.PROGRESS or not result.actions:
            # 无动作时不会走派发前的现场重验。先用新帧确认，再决定是否停机。
            self._note_reuse(False, "terminal-recheck", age_ms=round(age * 1000.0, 3))
            self.snapshot, self.solution = None, None
            return self.observe()
        self._note_reuse(
            True,
            source_batch=carry.get("batch_id"),
            age_ms=round(age * 1000.0, 3),
        )
        return self.solution.observation

    def solve(self, snapshot: LiveSnapshot, *, explain: bool | None = None) -> Solution:
        started = time.perf_counter()
        # 阶段 2C：只有单步请求会打开解释记录；该标记只消费一次，现场重证不受影响。
        if explain is None:
            explain = bool(getattr(self, "explain_next", False))
            self.explain_next = False
        # 可信整帧只沿用仍有旗的已证明雷。RESET 或手动去旗后重新求证。
        if snapshot.trusted:
            self.confirmed_mines.intersection_update(snapshot.analysis.recognition.flags)
        trace: dict = {}
        observation, result = solve_snapshot(
            self.puzzle,
            snapshot.analysis,
            time_limit=self.time_limit,
            confirmed_mines=frozenset(self.confirmed_mines),
            trace=trace,
            explain=explain,
        )
        elapsed = time.perf_counter() - started
        self.timings_totals["solve_s"] += elapsed
        self.timings_totals["solves"] += 1
        self.timings_totals["propagation_actions"] = (
            self.timings_totals.get("propagation_actions", 0) + result.propagation_actions
        )
        self.timings_totals["exact_actions"] = (
            self.timings_totals.get("exact_actions", 0) + result.exact_actions
        )
        self.timings_totals["model_calls"] = (
            self.timings_totals.get("model_calls", 0) + result.model_calls
        )
        self.last_solve_meta = dict(trace)
        self.last_solve_meta.update(
            {
                "solve_s": round(elapsed, 4),
                "status": result.status.value,
                "candidates": len(result.actions),
                "propagation_actions": result.propagation_actions,
                "exact_actions": result.exact_actions,
                "frontier_tiles": result.frontier_tiles,
                "model_calls": result.model_calls,
                "stages_ms": result.stages_ms,
            }
        )
        self.confirmed_mines = set(observation.confirmed_mines)
        return Solution(snapshot, observation, result, elapsed)

    def _check_frame_audit(self, snapshot: LiveSnapshot) -> None:
        # 复用错误已经由同帧全读证实，悬停补读不能撤销本次停机。
        info = snapshot.analysis.recognition.incremental or {}
        audit = info.get("audit") or {}
        if not audit.get("diff_tiles") or info.get("mode") == "compare":
            return
        self.invalidate_frames("incremental-audit")
        self.invalidate_carry("incremental-audit")
        raise SessionStop(
            "incremental-audit",
            f"增量抽检与全读不一致 {audit['diff_tiles']} 格，已停止派发。"
            f"样例 {audit.get('diff_samples', [])}",
        )

    def _capture(
        self,
        *,
        focus: bool,
        settle: float = 0.0,
        recheck: bool = True,
        purpose: str = "plan",
        advance_key: str | None = None,
    ) -> LiveSnapshot:
        if advance_key is not None and self.advance_supported:
            snapshot = self.backend.capture(focus=focus, settle=settle, advance_key=advance_key)
        else:
            snapshot = self.backend.capture(focus=focus, settle=settle)
        self.record_snapshot(snapshot, purpose)
        self._check_frame_audit(snapshot)
        if (recheck and snapshot.status == "needs-review" and not self.cancelled()
                and not self.backend.victory(snapshot.frame).confirmed):
            # 常规重试耗尽后只补读一次。只在光标仍停在异常格中心时解除悬停。
            clear_hover = getattr(self.backend, "clear_review_hover", None)
            moved = bool(clear_hover and clear_hover(snapshot))
            retry = self.backend.capture(focus=False, settle=0.45)
            self.record_snapshot(retry, "retry")
            self._check_frame_audit(retry)
            self.review_retry = (snapshot, moved, retry)
            return retry
        return snapshot

    # -- BoardAdapter -------------------------------------------------

    def refresh(self) -> None:
        """丢弃缓存快照/解，下一次 ``observe`` 重新抓帧识别（预览前调用）。"""
        self.invalidate_carry("refresh")
        # 手动预览要看到的是「现场全读」，不能拿上一帧的逐格读数凑出来。
        self.invalidate_frames("refresh")
        self.snapshot = None
        self.solution = None

    def observe(self, *, carry: bool = False) -> Observation:
        """取当前观察（必要时抓帧识别）。

        ``carry=True`` 只在连续自动运行里用：先问 :meth:`carry_decision` 能不能复用
        上一批的批尾整帧；不能就退回"新抓一张"的原流程，并把失效原因记进复用统计。
        """
        if carry:
            carried, reason = self.carry_decision()
            if carried is not None:
                return self._observe_carried(carried)
            self._note_reuse(False, reason)
            # 失效就与 ``refresh()`` 等价：丢掉旧快照，按原流程抓新帧。
            self._tail_carry = None
            self.snapshot, self.solution = None, None
        if self.snapshot is None:
            taker = getattr(self.backend, "take_seed", None)
            seeded = None if taker is None else taker()
            if seeded is not None:
                # 绑定阶段抓到的整帧已在入口核对过身份，直接复用，不再多抓一张。
                self._first_capture = False
                self.record_snapshot(seeded, "bind")
                self.snapshot = seeded
            else:
                captured = self._capture(focus=self._first_capture, purpose="plan")
                self._first_capture = False
                identity = self.identity_stop(captured, allow_reset=True)
                if identity is not None:
                    # 身份不成立：不保留这份快照，也不允许用它生成计划。
                    raise SessionStop(identity["code"], identity["detail"])
                self.snapshot = captured
        if self.solution is None:
            self.solution = self.solve(self.snapshot)
        return self.solution.observation

    def apply(
        self,
        actions: tuple[Action, ...],
        *,
        action_ids: list[str | None] | None = None,
        batch_id: str | None = None,
        proof_id: str | None = None,
        marks: dict | None = None,
    ) -> None:
        """执行一次动作或一个批次。批次里每个动作都来自同一份证明快照。

        ``marks`` 是首击链路标记（见 :mod:`tametsi.live.latency`）：控制器把“计划生成”
        与 GUI 侧的“收到计划 / 提交绘制 / 提交派发”放进去，这里补上适配器与输入侧，
        最后写进性能日志。它只用于计时，不参与任何判断。
        """
        if action_ids is None or len(action_ids) != len(actions):
            action_ids = [None] * len(actions)
        outcome = ApplyOutcome(
            requested=tuple(actions),
            batch_id=batch_id,
            proof_id=proof_id,
            batch=len(actions) > 1,
            marks={} if marks is None else marks,
        )
        self.last_apply = outcome
        # 阶段 2B-3：每次派发都从「本批没有提前识别作业」开始；单步永远不会启动它。
        self._advance = None
        latency.mark(outcome.marks, "apply")
        if self.solution is None or self.snapshot is None:
            raise AdapterError("还没有可用的可信观察")
        if not self.execute:
            raise AdapterError("预览模式不执行动作")
        if not actions:
            raise AdapterError("apply() 收到空动作批次")
        if len(actions) == 1:
            self._apply_single(outcome, actions[0], action_ids[0])
        else:
            self._apply_batch(outcome, tuple(actions), action_ids)

    def _press_guard(
        self, plan: StepPlan, record: dict | None = None
    ) -> Callable[[], None] | None:
        """后端的「按下前」核对；后端没有这项能力时返回 ``None``。"""
        maker = getattr(self.backend, "press_guard", None)
        if maker is None:
            return None
        guard = maker(plan)
        if record is None:
            return guard

        def checked() -> None:
            guard()
            record["press_target"] = getattr(self.backend, "last_press_target", None)

        return checked

    def _apply_single(
        self, outcome: ApplyOutcome, requested: Action, action_id: str | None
    ) -> None:
        """阶段 4 的单步语义：点击 → 目标格反馈 → 整帧确认 → 更新观察。"""
        outcome.action = requested
        outcome.action_id = action_id

        # 1) 点击前：最新截图 → 整帧识别 → 重新校验完整观察
        try:
            fresh = self._capture(focus=False, purpose="verify")
        except SessionStop as exc:
            outcome.stop = exc.code
            outcome.stop_detail = f"点击前抓取失败：{exc.detail}"
            return
        outcome.verified_snapshot = fresh
        outcome.timings["verify_capture_s"] = round(fresh.capture_s, 4)
        outcome.timings["verify_recognize_s"] = round(fresh.analyze_s, 4)
        outcome.timings["verify_recognition"] = dict(fresh.analysis.recognition.timings or {})
        outcome.timings["verify_incremental"] = dict(fresh.analysis.recognition.incremental or {})
        latency.mark(outcome.marks, "verify")
        outcome.verification = {"snapshot_status": fresh.status, "trusted": fresh.trusted}
        identity = self.identity_stop(fresh)
        latency.mark(outcome.marks, "identity")
        if identity is not None:
            # 阶段 10：画面身份不成立（切关 / 退回菜单 / 结构不符）：一个点击都不发。
            outcome.stop = identity["code"]
            outcome.stop_detail = identity["detail"]
            outcome.identity = identity
            return
        if not fresh.trusted:
            outcome.stop = _untrusted_code(fresh.status)
            outcome.stop_detail = (
                f"点击前最新整帧状态 {fresh.status}："
                f"待复核 {len(fresh.analysis.recognition.review)} 项，"
                f"扣下读数 {len(fresh.analysis.recognition.excluded)} 项；未执行点击"
            )
            return

        fresh_solution = self.solve(fresh)
        latency.mark(outcome.marks, "solve")
        outcome.before_solution = fresh_solution
        outcome.observation_before = fresh_solution.observation
        outcome.hud_before = _hud_counts(fresh)
        outcome.timings["verify_solve_s"] = round(fresh_solution.solve_s, 4)
        delta = observation_delta(self.solution.observation, fresh_solution.observation)
        outcome.verification["delta"] = delta
        outcome.verification["solve_status"] = fresh_solution.result.status.value
        if not delta["consistent"]:
            outcome.stop = "inconsistent"
            outcome.stop_detail = (
                "点击前最新帧改写了已确认的观察（已翻格或线索计数），无法证明原计划仍成立"
            )
            self.snapshot, self.solution = fresh, fresh_solution
            return
        if delta["changed"]:
            outcome.stop = "observation-changed"
            outcome.stop_detail = "点击前观察到新增信息，已切换到最新快照重新求解；本轮未点击"
            self.snapshot, self.solution = fresh, fresh_solution
            return
        if _proven_action(requested, fresh_solution.result) is None:
            outcome.stop = "action-unproven"
            outcome.stop_detail = (
                f"最新观察重解后不再包含 {requested.kind.value} {requested.tile_id}"
                f"（求解状态 {fresh_solution.result.status.value}）"
            )
            self.snapshot, self.solution = fresh, fresh_solution
            return

        # 2) 生成点击计划并预检
        try:
            plan = plan_step(
                self.puzzle,
                fresh.analysis,
                info=fresh.window,
                time_limit=self.time_limit,
                confirmed_mines=frozenset(self.confirmed_mines),
                solved=(fresh_solution.observation, fresh_solution.result),
            )
        except StepError as exc:
            outcome.stop = "solver"
            outcome.stop_detail = str(exc)
            return
        latency.mark(outcome.marks, "planned")
        if plan.kind != requested.kind or plan.tile_id != requested.tile_id:
            outcome.stop = "action-unproven"
            outcome.stop_detail = (
                f"计划动作 {plan.kind.value} {plan.tile_id} 与请求 "
                f"{requested.kind.value} {requested.tile_id} 不一致"
            )
            return
        checks, _reading = self.backend.preflight(plan, fresh)
        outcome.checks = [check.to_json() for check in checks]
        latency.mark(outcome.marks, "preflight")
        if not all(check.ok for check in checks):
            outcome.stop = "preflight"
            outcome.stop_detail = "; ".join(
                f"{check.name}: {check.detail}" for check in checks if not check.ok
            )
            return

        # 2.5) 阶段 7：预检通过后、按下前再采样一次停止请求（例如 GUI 在等待前台期间点了停止）。
        if plan.kind is ActionKind.UNFLAG:
            before_reading = fresh.analysis.recognition.tiles.get(plan.tile_id)
            outcome.state_before = (
                None if before_reading is None else before_reading.state.value
            )
            outcome.safety = plan.safety
            # 手动撤旗会改掉这一格的画面状态，逐格缓存在这里整份作废。
            self.invalidate_frames("unflag")
        if self.cancelled():
            outcome.stop = "cancelled"
            outcome.stop_detail = "预检已通过，但收到暂停/停止请求；未发送点击"
            return

        # 3) 点击并等待目标格反馈
        button = "left" if plan.kind is ActionKind.REVEAL else "right"
        stamped: list[float] = []
        guard = self._press_guard(plan)
        try:
            actual = self.backend.click(plan, on_press=stamped.append, guard=guard)
        except SessionStop as exc:
            outcome.stop = exc.code
            outcome.stop_detail = exc.detail
            outcome.verification["press_target"] = getattr(self.backend, "last_press_target", None)
            return
        outcome.verification["press_target"] = getattr(self.backend, "last_press_target", None)
        press = stamped[0] if stamped else latency.now()
        outcome.presses = [press]
        outcome.timings["press_t"] = round(press, 4)
        outcome.marks.setdefault("press", press)
        outcome.marks.setdefault("last", press)
        outcome.executed = True
        outcome.action = requested
        outcome.click = {
            "kind": plan.kind.value,
            "tile_id": plan.tile_id,
            "button": button,
            "screen_point": list(actual),
            "client_point": [round(value, 2) for value in plan.client_point],
            "source_point": [round(value, 3) for value in plan.source_point],
        }
        # 阶段 4：不再移开光标。点击后光标就停在刚翻开/插旗的格子上，
        # 悬停高亮由识别层直接读取（真实画面已验证）。
        feedback = self.backend.await_feedback(plan)
        outcome.feedback = feedback
        self.timings_totals["confirm_s"] += feedback.elapsed
        self.timings_totals["feedback_capture_s"] += feedback.capture_s
        self.timings_totals["feedback_read_s"] += feedback.read_s
        self.timings_totals["feedback_sleep_s"] += feedback.sleep_s
        outcome.timings["confirm_s"] = round(feedback.elapsed, 4)
        outcome.timings["confirm_polls"] = feedback.attempts
        outcome.timings["feedback_capture_s"] = round(feedback.capture_s, 4)
        outcome.timings["feedback_read_s"] = round(feedback.read_s, 4)
        outcome.timings["feedback_sleep_s"] = round(feedback.sleep_s, 4)
        if feedback.result not in ("confirmed", "timeout", "victory"):
            outcome.stop = feedback.result
            outcome.stop_detail = feedback.detail
            outcome.after_snapshot = self._safe_capture()
            return

        # 4) 点击后整帧：先看胜利画面，再看可信度。
        # 单格轮询超时也通过整帧复核，绝不重发点击。
        after = None
        victory = None
        capture_total = 0.0
        recognize_total = 0.0
        for attempt in range(max(1, self.timings.after_attempts)):
            if attempt:
                time.sleep(self.timings.after_retry_delay)
            try:
                after = self._capture(
                    focus=False,
                    recheck=attempt + 1 >= self.timings.after_attempts,
                    settle=(
                        self.timings.after_settle
                        if attempt == 0
                        else self.timings.after_retry_settle
                    ),
                    purpose="tail" if attempt == 0 else "retry",
                )
            except SessionStop as exc:
                outcome.stop = exc.code
                outcome.stop_detail = f"点击后重新抓取失败：{exc.detail}"
                return
            capture_total += after.capture_s
            recognize_total += after.analyze_s
            victory = self.backend.victory(after.frame)
            self.victory = victory
            if feedback.result == "confirmed":
                self._record_confirmation(outcome, plan, feedback, after)
            if victory.confirmed or after.trusted:
                break
        assert after is not None
        outcome.after_snapshot = after
        outcome.victory = victory
        outcome.timings["after_capture_s"] = round(capture_total, 4)
        outcome.timings["after_recognize_s"] = round(recognize_total, 4)
        outcome.timings["after_recognition"] = dict(after.analysis.recognition.timings or {})
        outcome.timings["after_incremental"] = dict(after.analysis.recognition.incremental or {})
        latency.mark(outcome.marks, "tail")
        if victory is not None and victory.confirmed:
            outcome.observation_after = victory_observation(after, fresh_solution.observation, (requested,))
            self.snapshot, self.solution = after, None
            return
        if feedback.result in ("timeout", "victory"):
            identity = self.identity_stop(after)
            if identity is not None:
                outcome.stop, outcome.stop_detail = identity["code"], identity["detail"]
                outcome.identity = identity
                return
            reading = after.analysis.recognition.tiles.get(plan.tile_id)
            if not after.trusted or reading is None or not _matches(plan.kind, reading):
                outcome.stop = "timeout" if after.trusted else "after-review"
                state = reading.state.value if reading else "缺失"
                outcome.stop_detail = f"格子 {plan.tile_id} 单格确认超时，整帧复核为 {state}（{after.status}）"
                self.snapshot, self.solution = after, None
                return
            outcome.confirmed = {"tile_id": plan.tile_id, **reading.to_json()}
            outcome.state_after = reading.state.value
            outcome.verification["confirmed_by_full_frame"] = True
        confirmed = outcome.confirmed
        if confirmed is None:
            report_reading = after.analysis.recognition.tiles.get(plan.tile_id)
            outcome.stop = "unclear-reading"
            outcome.stop_detail = (
                f"点击后整帧重识别里格子 {plan.tile_id} 是 "
                f"{report_reading.state.value if report_reading else '缺失'}，与预期不符"
            )
            return
        if not after.trusted:
            outcome.stop = "after-review"
            outcome.stop_detail = (
                f"点击已执行且目标格 {plan.tile_id} 已确认，但点击后整帧状态是 {after.status}"
                f"（待复核 {len(after.analysis.recognition.review)} 项，"
                f"扣下读数 {len(after.analysis.recognition.excluded)} 项）；暂停，等待人工确认"
            )
            return

        # 5) 可信新快照：用同一套确认语义更新到下一轮
        screen = after.analysis.recognition.observation
        mines = set(screen.confirmed_mines) | (self.confirmed_mines & after.analysis.recognition.flags)
        if plan.kind is ActionKind.FLAG:
            mines.add(plan.tile_id)
        new_observation = Observation(screen.open_clues, screen.clue_counts, frozenset(mines))
        try:
            changes = confirmed_changes(
                fresh_solution.observation, new_observation, (plan,)
            )
        except AdapterError as exc:
            outcome.stop = "inconsistent"
            outcome.stop_detail = str(exc)
            return
        outcome.new_clues = _observation_summary(changes)
        outcome.observation_after = _observation_summary(
            new_observation, hud=_hud_counts(after)
        )
        self.confirmed_mines = set(new_observation.confirmed_mines)
        self.snapshot, self.solution = after, None
        # 阶段 2B-1：单步干净收尾的点击后整帧同样可以给下一轮规划复用一次。
        # 上面的各个 return 分支都带着 stop / 未确认的语义，不会登记到这里。
        self._note_tail(
            after,
            batch_id=outcome.batch_id,
            stop=outcome.stop,
            conflict=bool(outcome.verification.get("conflict")),
            victory=False,
        )
        # 阶段 2B-2：这一步点过的格下一帧必须重读。
        self.force_frames([plan.tile_id])

    # -- 批次执行（阶段 5） -------------------------------------------

    def _apply_batch(
        self,
        outcome: ApplyOutcome,
        batch: tuple[Action, ...],
        action_ids: list[str | None],
    ) -> None:
        """同一份证明快照的一批动作：一次完整验证 → 近连续点击 → 一次整帧确认。"""
        outcome.action = batch[0]
        outcome.action_id = action_ids[0] if action_ids else None
        if any(action.kind is ActionKind.UNFLAG for action in batch):
            # 手动撤旗会改掉目标格的画面状态；逐格缓存不能在撤旗之后继续沿用。
            self.invalidate_frames("unflag")

        # 1) 批次开始前只做一次完整验证，并冻结同一份证明快照。
        try:
            fresh = self._capture(focus=False, purpose="verify")
        except SessionStop as exc:
            outcome.stop = exc.code
            outcome.stop_detail = f"批次验证抓取失败：{exc.detail}"
            return
        outcome.verified_snapshot = fresh
        outcome.timings["verify_capture_s"] = round(fresh.capture_s, 4)
        outcome.timings["verify_recognize_s"] = round(fresh.analyze_s, 4)
        outcome.timings["verify_recognition"] = dict(fresh.analysis.recognition.timings or {})
        outcome.timings["verify_incremental"] = dict(fresh.analysis.recognition.incremental or {})
        latency.mark(outcome.marks, "verify")
        outcome.verification = {
            "snapshot_status": fresh.status,
            "trusted": fresh.trusted,
            "mode": "batch",
        }
        identity = self.identity_stop(fresh)
        latency.mark(outcome.marks, "identity")
        if identity is not None:
            # 阶段 10：批次开始前身份就不成立：整批取消，一个点击都不派发。
            outcome.stop = identity["code"]
            outcome.stop_detail = identity["detail"]
            outcome.identity = identity
            return
        if not fresh.trusted:
            outcome.stop = _untrusted_code(fresh.status)
            outcome.stop_detail = (
                f"批次开始前的整帧状态 {fresh.status}："
                f"待复核 {len(fresh.analysis.recognition.review)} 项，"
                f"扣下读数 {len(fresh.analysis.recognition.excluded)} 项；未派发任何点击"
            )
            return
        proof = self.solve(fresh)
        latency.mark(outcome.marks, "solve")
        outcome.before_solution = proof
        outcome.observation_before = proof.observation
        outcome.hud_before = _hud_counts(fresh)
        outcome.timings["verify_solve_s"] = round(proof.solve_s, 4)
        delta = observation_delta(self.solution.observation, proof.observation)
        outcome.verification["delta"] = delta
        outcome.verification["solve_status"] = proof.result.status.value
        if not delta["consistent"]:
            outcome.stop = "inconsistent"
            outcome.stop_detail = (
                "批次开始前的最新帧改写了已确认的观察（已翻格或线索计数），无法证明原计划仍成立"
            )
            self.snapshot, self.solution = fresh, proof
            return
        if delta["changed"]:
            outcome.stop = "observation-changed"
            outcome.stop_detail = "批次开始前观察到新增信息，已切换到最新快照重新求解；本轮未点击"
            self.snapshot, self.solution = fresh, proof
            return
        missing = [action for action in batch if _proven_action(action, proof.result) is None]
        if missing:
            outcome.stop = "action-unproven"
            outcome.stop_detail = (
                "最新观察重解后不再包含 "
                + ", ".join(f"{action.kind.value} {action.tile_id}" for action in missing)
                + f"（求解状态 {proof.result.status.value}）"
            )
            self.snapshot, self.solution = fresh, proof
            return

        # 2) 用同一份证明快照为每个动作生成计划，并逐格预检（不再重解）。
        try:
            plans = plan_actions(
                self.puzzle,
                fresh.analysis,
                batch,
                info=fresh.window,
                time_limit=self.time_limit,
                confirmed_mines=frozenset(self.confirmed_mines),
                solved=(proof.observation, proof.result),
            )
        except StepError as exc:
            outcome.stop = "solver"
            outcome.stop_detail = str(exc)
            return
        latency.mark(outcome.marks, "planned")
        checks: list[dict] = []
        failed: list[str] = []
        # 阶段 2A：同一帧上一批计划共用一次窗口级核对与同一份背景色/逐格读数，
        # 不再对每个目标重做 ``find_window`` 与全图 ``np.unique``。
        started = time.perf_counter()
        many = getattr(self.backend, "preflight_many", None)
        groups = (
            many(tuple(plans), fresh)
            if many is not None
            else [self.backend.preflight(plan, fresh) for plan in plans]
        )
        for plan, (plan_checks, _reading) in zip(plans, groups):
            checks.extend(check.to_json() for check in plan_checks)
            failed.extend(
                f"{plan.tile_id}/{check.name}: {check.detail}"
                for check in plan_checks
                if not check.ok
            )
        outcome.timings["preflight_s"] = round(time.perf_counter() - started, 4)
        outcome.timings["preflight_targets"] = len(plans)
        latency.mark(outcome.marks, "preflight")
        outcome.checks = checks
        if failed:
            outcome.stop = "preflight"
            outcome.stop_detail = "; ".join(failed)
            return
        outcome.verification["planned"] = [
            f"{plan.kind.value}:{plan.tile_id}" for plan in plans
        ]
        outcome.verification["proof_candidates"] = len(proof.result.actions)
        # 阶段 2B-3：本批若满足「先翻后标 + 至少 N 面旗」，在首个标雷动作的 probe 帧上
        # 启动一次后台预读（只读格子，不读 HUD/计数/线索，不调求解器）。
        self._advance_begin(outcome, plans)

        # 3) 批内派发：每次只做轻量窗口/目标核对，然后点击。
        sent_pairs: list[tuple[Action, StepPlan]] = []
        entries: list[dict] = outcome.entries
        # 先把整批动作登记成「未发送」：中途暂停/失焦时，未派发的动作也留在批事件里，
        # 事后能看清 sent / skipped / unsent 的逐动作归属。
        for index, (action, plan) in enumerate(zip(batch, plans)):
            entries.append(
                {
                    "index": index,
                    "action_id": action_ids[index] if index < len(action_ids) else None,
                    "action": {"kind": action.kind.value, "tile_id": action.tile_id},
                    "disposition": "unsent",
                    "sent": False,
                    "confirmed": None,
                    "click": None,
                    "probe": None,
                    "press_t": None,
                    "press_offset_s": None,
                    "press_interval_s": None,
                }
            )
        for index, (action, plan) in enumerate(zip(batch, plans)):
            entry = entries[index]
            if self.cancelled():
                outcome.stop = "cancelled"
                outcome.stop_detail = (
                    f"第 {index + 1}/{len(batch)} 个动作前收到暂停/停止请求；"
                    "未派发的点击已取消"
                )
                break
            # 批内探测各自抓一帧裸画面（不做整帧识别），单独计数，不混进"整帧抓图"。
            self._count_capture("probe")
            try:
                probe = self.backend.probe(plan)
            except SessionStop as exc:
                outcome.stop = exc.code
                outcome.stop_detail = (
                    f"第 {index + 1}/{len(batch)} 个动作前停止派发：{exc.detail}"
                )
                break
            entry["probe"] = probe.to_json()
            if index == 0:
                # 第一格探测完成：计划到首击之间的最后一段。
                latency.mark(outcome.marks, "probe")
            self.timings_totals["probes"] += 1
            self.timings_totals["probe_capture_s"] += probe.capture_s
            self.timings_totals["probe_read_s"] += probe.read_s
            if not probe.ok:
                outcome.stop = probe.code or "unclear"
                outcome.stop_detail = (
                    f"目标格 {plan.tile_id} 的轻量核对失败：{probe.detail}；已停止派发后续点击"
                )
                break
            if self._advance is not None and index == self._advance["index"]:
                # 严格在「这一次按下之前」提交：这一帧画面还没有本批红格的新旗子。
                self._advance_try(probe)
            reading = probe.reading
            state = None if reading is None else reading.state
            # 前一次翻格可能已经自动带开这一格：跳过，不再点击它。
            if action.kind is ActionKind.REVEAL and state is TileState.OPENED:
                entry["disposition"] = "auto-opened"
                continue
            # 插旗是右键切换；已经有旗时再右键会变成问号，因此跳过。
            if action.kind is ActionKind.FLAG and state is TileState.FLAGGED:
                entry["disposition"] = "already-flagged"
                continue
            # 去旗同样是切换动作：这一格已经不再是旗时不再点它。
            if action.kind is ActionKind.UNFLAG and state in _CLEARED:
                entry["disposition"] = "already-cleared"
                continue
            if action.kind is ActionKind.UNFLAG:
                expected_state = state is TileState.FLAGGED
            else:
                expected_state = state in _REVEALABLE
            if not expected_state:
                outcome.stop = "unexpected-target"
                outcome.stop_detail = (
                    f"目标格 {plan.tile_id} 在批内变成 "
                    f"{state.value if state is not None else '缺失'}，与计划不符；"
                    "已停止派发后续点击"
                )
                break
            # 相邻两次“实际按下”的节拍由 batch_interval 控制（与 on_press 同一时钟）。
            if self.timings.batch_interval > 0 and outcome.presses:
                delay = outcome.presses[-1] + self.timings.batch_interval - latency.now()
                if delay > 0:
                    time.sleep(delay)
            stamped: list[float] = []
            guard = self._press_guard(plan, entry)
            try:
                actual = self.backend.click(plan, on_press=stamped.append, guard=guard)
            except SessionStop as exc:
                entry["press_target"] = getattr(self.backend, "last_press_target", None)
                outcome.stop = exc.code
                outcome.stop_detail = (
                    f"第 {index + 1}/{len(batch)} 个动作点击失败：{exc.detail}"
                )
                break
            entry["press_target"] = getattr(self.backend, "last_press_target", None)
            press = stamped[0] if stamped else latency.now()
            previous = outcome.presses[-1] if outcome.presses else None
            outcome.presses.append(press)
            entry["disposition"] = "sent"
            entry["sent"] = True
            entry["press_t"] = round(press, 4)
            entry["press_offset_s"] = round(press - outcome.presses[0], 4)
            entry["press_interval_s"] = (
                None if previous is None else round(press - previous, 4)
            )
            entry["click"] = {
                "kind": plan.kind.value,
                "tile_id": plan.tile_id,
                "button": "left" if plan.kind is ActionKind.REVEAL else "right",
                "screen_point": list(actual),
                "client_point": [round(value, 2) for value in plan.client_point],
                "source_point": [round(value, 3) for value in plan.source_point],
            }
            outcome.marks.setdefault("press", press)
            outcome.marks["last"] = press
            sent_pairs.append((action, plan))
        self._summarize_batch(outcome, entries)

        # 4) 失焦/窗口变化/输入失败：不追加点击，直接交给控制器处理。
        if outcome.stop and not sent_pairs:
            # 一个都没点出去：棋盘没变，冻结的证明快照仍然有效，恢复后可直接复用。
            self._advance_cancel(outcome.stop)
            self.snapshot, self.solution = fresh, proof
            return
        if outcome.stop in ("lost-focus", "window-changed", "input"):
            # 已经点出去一部分：观察必须重新抓取，不能带着旧证明继续。
            self._advance_cancel(outcome.stop)
            self.snapshot, self.solution = None, None
            return

        # 5) 批尾一次整帧：统一确认整批，再更新观察。
        self._confirm_batch(outcome, fresh, proof, sent_pairs)

    def _summarize_batch(self, outcome: ApplyOutcome, entries: list[dict]) -> None:
        presses = outcome.presses
        outcome.executed = bool(presses)
        outcome.sent = len(presses)
        outcome.skipped = sum(
            1
            for entry in entries
            if entry["disposition"] in ("auto-opened", "already-flagged", "already-cleared")
        )
        outcome.unsent = max(
            0, len(outcome.requested) - outcome.sent - outcome.skipped
        )
        outcome.partial = bool(outcome.stop and presses)
        if presses:
            outcome.batch_span_s = presses[-1] - presses[0]
            outcome.timings["batch_span_s"] = round(outcome.batch_span_s, 4)
        intervals = [
            entry["press_interval_s"]
            for entry in entries
            if entry.get("press_interval_s") is not None
        ]
        if intervals:
            outcome.interval_median_s = round(statistics.median(intervals), 4)
            outcome.interval_p95_s = round(_percentile(intervals, 0.95), 4)
            outcome.timings["interval_median_s"] = outcome.interval_median_s
            outcome.timings["interval_p95_s"] = outcome.interval_p95_s
        outcome.timings["batch_presses"] = outcome.sent
        outcome.timings["batch_skipped"] = outcome.skipped
        outcome.timings["batch_unsent"] = outcome.unsent
        self.timings_totals["batch_count"] += 1
        self.timings_totals["batch_actions"] += len(outcome.requested)

    def _confirm_batch(
        self,
        outcome: ApplyOutcome,
        fresh: LiveSnapshot,
        proof: Solution,
        sent_pairs: list[tuple[Action, StepPlan]],
    ) -> None:
        """批尾共用整帧；已知信息冲突时先消除悬停、补读一次，再逐动作确认。"""
        tail_started = latency.now()
        after: LiveSnapshot | None = None
        victory: VictoryDetection | None = None
        capture_total = 0.0
        recognize_total = 0.0
        conflict_first: LiveSnapshot | None = None
        conflict_first_delta: dict | None = None
        hover_moved: bool | None = None
        retried = False
        advance_key = None if self._advance is None else self._advance["key"]
        sent_actions = tuple(action for action, _ in sent_pairs)
        for attempt in range(max(1, self.timings.after_attempts)):
            if attempt:
                time.sleep(self.timings.after_retry_delay)
            try:
                after = self._capture(
                    focus=False,
                    recheck=attempt + 1 >= self.timings.after_attempts,
                    settle=(
                        self.timings.after_settle
                        if attempt == 0
                        else self.timings.after_retry_settle
                    ),
                    purpose="tail" if attempt == 0 else "retry",
                    # 只有第一次批尾抓图带批次键：候选只属于这一批的这一帧。
                    advance_key=advance_key if attempt == 0 else None,
                )
            except SessionStop as exc:
                outcome.stop = exc.code
                outcome.stop_detail = f"批尾重新抓取失败：{exc.detail}"
                self._advance_cancel(exc.code)
                self.snapshot, self.solution = None, None
                return
            capture_total += after.capture_s
            recognize_total += after.analyze_s
            victory = self.backend.victory(after.frame)
            self.victory = victory
            # 画面可读时游戏仍可能没处理完最后一次点击。仅补抓，不重发。
            if victory.confirmed or (after.trusted and all(
                _batch_target_visible(after.analysis.recognition, entry["action"])
                for entry in outcome.entries if entry["disposition"] == "sent"
            )):
                break
        assert after is not None
        after_delta = observation_delta(proof.observation, after.analysis.recognition.observation)
        if (not after_delta["consistent"] and sent_pairs and not outcome.stop
                and not self.cancelled() and after.trusted and not victory.confirmed):
            conflict_first, conflict_first_delta = after, after_delta
            last_click = next(tuple(e["click"]["screen_point"]) for e in reversed(outcome.entries)
                              if e["disposition"] == "sent")
            clear_hover = getattr(self.backend, "clear_batch_hover", None)
            hover_moved = bool(clear_hover and clear_hover(after, last_click))
            outcome.verification["hover_retry"] = {"moved": hover_moved}
            try:
                after = self._capture(
                    focus=False, settle=0.45, recheck=False, purpose="retry"
                )
            except SessionStop as exc:
                outcome.stop = exc.code
                outcome.stop_detail = f"批尾解除悬停后重新抓取失败：{exc.detail}"
                self._advance_cancel(exc.code)
                self.snapshot, self.solution = None, None
                return
            retried = True
            capture_total += after.capture_s
            recognize_total += after.analyze_s
            victory = self.backend.victory(after.frame)
            self.victory = victory
            after_delta = observation_delta(proof.observation, after.analysis.recognition.observation)
        outcome.after_snapshot = after
        outcome.victory = victory
        # 阶段 2B-3：把这一批的提前识别结果（候选、命中、等待、拒绝原因）写进批次耗时。
        advance_block = self._advance_merge(after)
        if advance_block is not None:
            outcome.timings["advance"] = advance_block
        outcome.timings["after_capture_s"] = round(capture_total, 4)
        outcome.timings["after_recognize_s"] = round(recognize_total, 4)
        outcome.timings["after_recognition"] = dict(after.analysis.recognition.timings or {})
        outcome.timings["after_incremental"] = dict(after.analysis.recognition.incremental or {})
        if outcome.presses:
            tail_confirm = latency.now() - outcome.presses[-1]
            outcome.tail_confirm_s = round(tail_confirm, 4)
            outcome.timings["tail_confirm_s"] = outcome.tail_confirm_s
            self.timings_totals["batch_tail_s"] += tail_confirm
        else:  # pragma: no cover - 只有全部跳过时才会走到
            outcome.timings["tail_confirm_s"] = round(latency.now() - tail_started, 4)
        latency.mark(outcome.marks, "tail")
        if victory is not None and victory.confirmed:
            outcome.observation_after = victory_observation(after, proof.observation, sent_actions)
            outcome.stop = None
            outcome.stop_detail = ""
            outcome.timings["batch_end"] = "victory"
            self.snapshot, self.solution = after, None
            return

        screen = after.analysis.recognition.observation
        flags_on_screen = set(after.analysis.recognition.flags)
        mines = set(screen.confirmed_mines) | (self.confirmed_mines & flags_on_screen)
        outcome.verification["after_delta"] = after_delta

        confirmed_sent: list[Action] = []
        unconfirmed: list[str] = []
        for entry in outcome.entries:
            kind = entry["action"]["kind"]
            tile_id = entry["action"]["tile_id"]
            reading = after.analysis.recognition.tiles.get(tile_id)
            entry["tail_state"] = None if reading is None else reading.state.value
            if entry["disposition"] == "sent":
                ok = _batch_target_visible(after.analysis.recognition, entry["action"])
                if ok and kind == ActionKind.FLAG.value:
                    mines.add(tile_id)
                if ok:
                    entry["disposition"] = "confirmed"
                    entry["confirmed"] = (
                        {"tile_id": tile_id, **reading.to_json()}
                        if reading is not None
                        else {"tile_id": tile_id, "state": entry["tail_state"]}
                    )
                    confirmed_sent.append(Action(ActionKind(kind), tile_id))
                else:
                    entry["disposition"] = "sent-unconfirmed"
                    unconfirmed.append(f"{kind} {tile_id}")
            elif entry["disposition"] == "auto-opened":
                # 没点它：批尾整帧证明是前一次翻格的连带展开。
                if tile_id in screen.open_clues and reading is not None:
                    entry["confirmed"] = {"tile_id": tile_id, **reading.to_json()}
            elif entry["disposition"] == "already-flagged":
                if tile_id in flags_on_screen and reading is not None:
                    entry["confirmed"] = {"tile_id": tile_id, **reading.to_json()}
                    mines.add(tile_id)
            elif entry["disposition"] == "already-cleared":
                if reading is not None and reading.state in _CLEARED:
                    entry["confirmed"] = {"tile_id": tile_id, **reading.to_json()}

        new_observation = Observation(
            screen.open_clues, screen.clue_counts, frozenset(mines)
        )

        if not after_delta["consistent"]:
            outcome.stop = "inconsistent"
            outcome.stop_detail = "批尾整帧丢失或改写了已确认的线索或格子状态"
            # 阶段 2A：把两帧差异写清楚（不写截图、不写雷位），供事后定位到格/线索。
            outcome.verification["conflict"] = conflict_report(
                stage="tail-hover-retry" if retried else "tail-first-frame",
                proof=proof.observation,
                first=conflict_first if conflict_first is not None else after,
                first_delta=conflict_first_delta if retried else after_delta,
                current=after,
                current_delta=after_delta,
                retried=retried,
                hover_moved=hover_moved,
                victory=victory,
                entries=outcome.entries,
            )
        else:
            try:
                changes = confirmed_changes(
                    proof.observation, new_observation, tuple(confirmed_sent)
                )
                outcome.new_clues = _observation_summary(changes)
            except AdapterError as exc:
                outcome.stop = "inconsistent"
                outcome.stop_detail = str(exc)
                outcome.verification["conflict"] = conflict_report(
                    stage="tail-confirmed-changes",
                    proof=proof.observation,
                    first=after,
                    first_delta=after_delta,
                    current=after,
                    current_delta=after_delta,
                    retried=retried,
                    hover_moved=hover_moved,
                    victory=victory,
                    entries=outcome.entries,
                )
        outcome.observation_after = _observation_summary(new_observation, hud=_hud_counts(after))
        self.confirmed_mines = set(new_observation.confirmed_mines)
        self.snapshot, self.solution = after, None

        if not after.trusted:
            outcome.stop = "after-review"
            outcome.stop_detail = (
                f"批次已执行 {outcome.sent} 次点击且逐动作状态已记录，但批尾整帧状态是 "
                f"{after.status}（待复核 {len(after.analysis.recognition.review)} 项，"
                f"扣下读数 {len(after.analysis.recognition.excluded)} 项）；暂停，等待人工确认"
            )
            outcome.timings["batch_end"] = "after-review"
            return
        if unconfirmed and not outcome.stop:
            outcome.stop = "batch-unconfirmed"
            outcome.stop_detail = (
                f"批尾整帧没有确认 {len(unconfirmed)} 个已发送动作："
                + ", ".join(unconfirmed)
            )
        # 整批为什么结束：胜利、某个停止码，或全部确认。性能日志与验收按这一项归因。
        outcome.timings["batch_end"] = outcome.stop or "confirmed"
        # 阶段 2B-1：只有"整批干净收尾"的批尾整帧才允许给下一轮规划复用一次；
        # 冲突、未确认、待复核、身份问题都在这里带 stop 登记，下一轮不会拿到它。
        self._note_tail(
            after,
            batch_id=outcome.batch_id,
            stop=outcome.stop,
            conflict=bool(outcome.verification.get("conflict")),
            victory=False,
        )
        # 阶段 2B-2：本批点过的格下一帧必须重读，不拿上一帧的读数顶替。
        self.force_frames([action.tile_id for action in outcome.requested])

    def completed(self) -> bool:
        if self.snapshot is None:
            return False
        self.victory = self.backend.victory(self.snapshot.frame)
        return self.victory.confirmed

    # -- 辅助 ---------------------------------------------------------

    def _record_confirmation(
        self,
        outcome: ApplyOutcome,
        plan: StepPlan,
        feedback: Feedback,
        after: LiveSnapshot,
    ) -> None:
        reading = after.analysis.recognition.tiles.get(plan.tile_id)
        if reading is not None and _matches(plan.kind, reading):
            outcome.confirmed = {"tile_id": plan.tile_id, **reading.to_json()}
            outcome.state_after = reading.state.value
            return
        if feedback.reading is not None and _matches(plan.kind, feedback.reading):
            outcome.confirmed = {"tile_id": plan.tile_id, **feedback.reading.to_json()}
            outcome.state_after = feedback.reading.state.value

    def _safe_capture(self) -> LiveSnapshot | None:
        try:
            return self._capture(focus=False, settle=0.0, purpose="final")
        except SessionStop:
            return None


# ---- 报告 ------------------------------------------------------------------


@dataclass
class RunStep:
    index: int
    observation_before: dict
    round: dict
    action: dict
    action_id: str | None = None
    batch_id: str | None = None
    proof_id: str | None = None
    batch_index: int | None = None
    batch_size: int | None = None
    disposition: str = "sent"
    press_offset_s: float | None = None
    press_interval_s: float | None = None
    probe: dict | None = None
    press_target: dict | None = None
    click: dict | None = None
    confirmed: dict | None = None
    new_clues: dict | None = None
    observation_after: dict | None = None
    verification: dict | None = None
    checks: list[dict] = field(default_factory=list)
    timings: dict = field(default_factory=dict)
    state_before: str | None = None
    state_after: str | None = None
    safety: dict | None = None
    snapshot_status_after: str | None = None
    victory: dict | None = None
    stop: str | None = None
    stop_detail: str = ""
    before_snapshot: LiveSnapshot | None = field(default=None, repr=False)
    after_snapshot: LiveSnapshot | None = field(default=None, repr=False)
    verify_snapshot: LiveSnapshot | None = field(default=None, repr=False)
    artifacts: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "index": self.index,
            "action_id": self.action_id,
            "batch_id": self.batch_id,
            "proof_id": self.proof_id,
            "batch_index": self.batch_index,
            "batch_size": self.batch_size,
            "disposition": self.disposition,
            "press_offset_s": self.press_offset_s,
            "press_interval_s": self.press_interval_s,
            "probe": self.probe,
            "press_target": self.press_target,
            "observation_before": self.observation_before,
            "round": self.round,
            "action": self.action,
            "click": self.click,
            "confirmed": self.confirmed,
            "new_clues": self.new_clues,
            "observation_after": self.observation_after,
            "verification": self.verification,
            "checks": self.checks,
            "timings": self.timings,
            "state_before": self.state_before,
            "state_after": self.state_after,
            "safety": self.safety,
            "snapshot_status_after": self.snapshot_status_after,
            "victory": self.victory,
            "stop": self.stop,
            "stop_detail": self.stop_detail,
            "artifacts": self.artifacts,
        }


@dataclass
class RunReport:
    puzzle: Puzzle
    calibration: Calibration | None = None
    window: WindowInfo | None = None
    mode: str = "preview"
    status: str = "stopped"
    stop: str | None = None
    stop_detail: str = ""
    steps: list[RunStep] = field(default_factory=list)
    batches: list[dict] = field(default_factory=list)
    replans: list[dict] = field(default_factory=list)
    pauses: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    timing: dict = field(default_factory=dict)
    preview: dict | None = None
    victory: VictoryDetection | None = None
    totals: dict = field(default_factory=dict)
    artifacts: dict = field(default_factory=dict)
    out_dir: Path | None = None
    generated_at: str = ""
    opening_snapshot: LiveSnapshot | None = field(default=None, repr=False)
    victory_snapshot: LiveSnapshot | None = field(default=None, repr=False)

    @property
    def completed(self) -> bool:
        return self.status == "complete"

    def to_json(self) -> dict:
        return {
            "version": TRAJECTORY_VERSION,
            "generated_at": self.generated_at,
            "mode": self.mode,
            "status": self.status,
            "stop": self.stop,
            "stop_detail": self.stop_detail,
            "window": self.window.to_json() if self.window is not None else None,
            "puzzle": {
                "path": self.puzzle.source,
                "id": self.puzzle.id,
                "title": self.puzzle.title,
                "tiles": len(self.puzzle.tiles),
                "clue_lines": len(self.puzzle.clue_lines),
                "color_groups": len(self.puzzle.color_groups),
            },
            "calibration": None
            if self.calibration is None
            else {
                "client_size": list(self.calibration.client_size),
                "scale": round(self.calibration.scale, 6),
                "offset": [round(value, 6) for value in self.calibration.offset],
                "method": self.calibration.method,
            },
            "victory": None if self.victory is None else self.victory.to_json(),
            "timing": self.timing,
            "preview": self.preview,
            "replans": self.replans,
            "pauses": self.pauses,
            "events": self.events,
            "steps": [step.to_json() for step in self.steps],
            "batches": self.batches,
            "totals": self.totals,
            "artifacts": self.artifacts,
        }


def _build_step(index: int, outcome: ApplyOutcome) -> RunStep:
    solution = outcome.before_solution
    action = outcome.action or (outcome.requested[0] if outcome.requested else None)
    step = RunStep(
        index=index,
        observation_before={}
        if outcome.observation_before is None
        else _observation_summary(outcome.observation_before, hud=outcome.hud_before),
        round={} if solution is None else _round_summary(solution.result),
        action={}
        if action is None
        else {"kind": action.kind.value, "tile_id": action.tile_id},
        action_id=outcome.action_id,
        batch_id=outcome.batch_id,
        proof_id=outcome.proof_id,
        click=outcome.click,
        confirmed=outcome.confirmed,
        new_clues=outcome.new_clues,
        observation_after=outcome.observation_after,
        verification=outcome.verification,
        checks=outcome.checks,
        timings=outcome.timings,
        state_before=outcome.state_before,
        state_after=outcome.state_after,
        safety=outcome.safety,
        snapshot_status_after=None
        if outcome.after_snapshot is None
        else outcome.after_snapshot.status,
        victory=None if outcome.victory is None else outcome.victory.to_json(),
        stop=outcome.stop,
        stop_detail=outcome.stop_detail,
        before_snapshot=outcome.verified_snapshot,
        after_snapshot=outcome.after_snapshot,
        verify_snapshot=outcome.verified_snapshot,
    )
    return step


def _build_batch_steps(start: int, outcome: ApplyOutcome) -> list[RunStep]:
    """批次里的每个动作各写一条轨迹，共享同一份证明快照。"""
    solution = outcome.before_solution
    observation_before = (
        {}
        if outcome.observation_before is None
        else _observation_summary(outcome.observation_before, hud=outcome.hud_before)
    )
    round_summary = {} if solution is None else _round_summary(solution.result)
    steps: list[RunStep] = []
    for entry in outcome.entries:
        steps.append(
            RunStep(
                index=start + len(steps) + 1,
                observation_before=observation_before,
                round=round_summary,
                action=entry["action"],
                action_id=entry.get("action_id"),
                batch_id=outcome.batch_id,
                proof_id=outcome.proof_id,
                batch_index=entry.get("index"),
                batch_size=len(outcome.entries),
                disposition=entry.get("disposition", "unsent"),
                press_offset_s=entry.get("press_offset_s"),
                press_interval_s=entry.get("press_interval_s"),
                probe=entry.get("probe"),
                press_target=entry.get("press_target"),
                click=entry.get("click"),
                confirmed=entry.get("confirmed"),
                new_clues=outcome.new_clues,
                observation_after=outcome.observation_after,
                verification=outcome.verification,
                checks=outcome.checks,
                timings={
                    # 2A 起按下的时间戳是 ``perf_counter``（``latency.now()``），
                    # 与计划/GUI/预检同一时钟；旧键名 ``press_monotonic`` 不再沿用。
                    "press_t": entry.get("press_t"),
                    "press_offset_s": entry.get("press_offset_s"),
                    "press_interval_s": entry.get("press_interval_s"),
                    "probe_capture_s": (entry.get("probe") or {}).get("capture_s"),
                    "probe_read_s": (entry.get("probe") or {}).get("read_s"),
                },
                snapshot_status_after=None
                if outcome.after_snapshot is None
                else outcome.after_snapshot.status,
                victory=None if outcome.victory is None else outcome.victory.to_json(),
                stop=outcome.stop,
                stop_detail=outcome.stop_detail,
                before_snapshot=outcome.verified_snapshot,
                after_snapshot=outcome.after_snapshot,
                verify_snapshot=outcome.verified_snapshot,
            )
        )
    return steps


def _batch_summary(outcome: ApplyOutcome, action_ids: list[str | None]) -> dict:
    """一次批次的可审计摘要：证明快照、逐动作 ID 与实际派发情况。"""
    dispositions: dict[str, int] = {}
    for entry in outcome.entries:
        key = entry.get("disposition", "unsent")
        dispositions[key] = dispositions.get(key, 0) + 1
    return {
        "batch_id": outcome.batch_id,
        "proof_id": outcome.proof_id,
        "size": len(outcome.requested),
        "sent": outcome.sent,
        "skipped": outcome.skipped,
        "unsent": outcome.unsent,
        "dispositions": dispositions,
        "action_ids": [entry.get("action_id") for entry in outcome.entries] or action_ids,
        "actions": [
            {
                "action_id": entry.get("action_id"),
                "action": entry["action"],
                "disposition": entry.get("disposition"),
                "press_offset_s": entry.get("press_offset_s"),
                "press_interval_s": entry.get("press_interval_s"),
            }
            for entry in outcome.entries
        ],
        "first_press_s": round(outcome.presses[0], 4) if outcome.presses else None,
        "last_press_s": round(outcome.presses[-1], 4) if outcome.presses else None,
        "span_s": round(outcome.batch_span_s, 4),
        "interval_median_s": outcome.interval_median_s,
        "interval_p95_s": outcome.interval_p95_s,
        "tail_confirm_s": outcome.tail_confirm_s,
        "stop": outcome.stop,
        "stop_detail": outcome.stop_detail,
        "partial": outcome.partial,
    }


def _percentile(values: list[float], ratio: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
    return ordered[index]


def _press_t(step) -> float | None:
    """一次按下的时钟读数；旧轨迹里这个键叫 ``press_monotonic``。"""
    timings = getattr(step, "timings", None) or {}
    value = timings.get("press_t", timings.get("press_monotonic"))
    return None if value is None else float(value)


def _finalize(report: RunReport, adapter: LiveAdapter, started: float) -> None:
    timings = dict(adapter.timings_totals)
    timings["total_s"] = round(time.monotonic() - started, 3)
    for key in (
        "capture_s",
        "recognize_s",
        "solve_s",
        "probe_capture_s",
        "probe_read_s",
        "confirm_s",
        "feedback_capture_s",
        "feedback_read_s",
        "feedback_sleep_s",
        "batch_tail_s",
    ):
        timings[key] = round(float(timings.get(key, 0.0)), 3)
    # 整帧识别次数与求解次数：批量执行时它们应远小于动作数。
    timings["full_frame_recognitions"] = timings["captures"]
    timings["solve_calls"] = timings["solves"]
    timings["actions"] = sum(1 for step in report.steps if step.click is not None)
    timings["reveals"] = sum(
        1
        for step in report.steps
        if step.click is not None and step.action.get("kind") == ActionKind.REVEAL.value
    )
    timings["flags"] = sum(
        1
        for step in report.steps
        if step.click is not None and step.action.get("kind") == ActionKind.FLAG.value
    )
    timings["unflags"] = sum(
        1
        for step in report.steps
        if step.click is not None and step.action.get("kind") == ActionKind.UNFLAG.value
    )
    latencies = [
        float(step.timings["confirm_s"])
        for step in report.steps
        # 批量动作没有逐格反馈轮询，确认延迟由批尾整帧单独统计。
        if step.click is not None and "confirm_s" in step.timings
    ]
    if latencies:
        timings["confirm_median_s"] = round(statistics.median(latencies), 3)
        timings["confirm_p95_s"] = round(_percentile(latencies, 0.95), 3)
        timings["confirm_max_s"] = round(max(latencies), 3)
    timings["confirm_samples"] = len(latencies)
    # 整段运行的首击→末击（单步与批量同口径）。旧轨迹里这一列叫 ``press_monotonic``。
    presses = [
        float(_press_t(step))
        for step in report.steps
        if _press_t(step) is not None
    ]
    if presses:
        timings["first_press_s"] = round(presses[0], 4)
        timings["last_press_s"] = round(presses[-1], 4)
        timings["click_span_s"] = round(presses[-1] - presses[0], 4)
    # 批次口径：首击到末击、批内按下间隔、批尾确认。
    batches = report.batches
    timings["batch_count"] = len(batches)
    timings["batch_actions"] = sum(int(batch.get("size") or 0) for batch in batches)
    timings["batch_sent"] = sum(int(batch.get("sent") or 0) for batch in batches)
    timings["batch_skipped"] = sum(int(batch.get("skipped") or 0) for batch in batches)
    timings["batch_unsent"] = sum(int(batch.get("unsent") or 0) for batch in batches)
    spans = [float(batch.get("span_s") or 0.0) for batch in batches if batch.get("sent", 0) > 1]
    if spans:
        timings["batch_span_median_s"] = round(statistics.median(spans), 3)
        timings["batch_span_max_s"] = round(max(spans), 3)
    intervals = [
        float(step.press_interval_s)
        for step in report.steps
        if step.press_interval_s is not None
    ]
    if intervals:
        timings["press_interval_median_s"] = round(statistics.median(intervals), 4)
        timings["press_interval_p95_s"] = round(_percentile(intervals, 0.95), 4)
    tails = [
        float(batch["tail_confirm_s"])
        for batch in batches
        if batch.get("tail_confirm_s") is not None
    ]
    if tails:
        timings["batch_tail_median_s"] = round(statistics.median(tails), 3)
        timings["batch_tail_max_s"] = round(max(tails), 3)
    # 只统计失焦暂停；停止时的最终 pause 事件不算一次暂停。
    timings["focus_pauses"] = sum(
        1 for event in report.pauses if event.get("code") == "lost-focus"
    )
    report.totals = timings


def write_run_report(report: RunReport, out_dir: str | Path | None = None) -> RunReport:
    target = (
        Path(out_dir)
        if out_dir is not None
        else DEFAULT_OUTPUT_ROOT / report.puzzle.id / f"run_{datetime.now():%Y%m%d_%H%M%S}"
    )
    target.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, str] = {}

    def save_snapshot(snapshot: LiveSnapshot | None, name: str) -> None:
        if snapshot is None:
            return
        written = write_report(snapshot.analysis, target / name)
        for key, path in written.items():
            artifacts[f"{name}_{key}"] = path

    save_snapshot(report.opening_snapshot, "opening")
    for step in report.steps:
        # 批次成员共享同一份证明快照与批尾帧，只写一次，避免重复落盘。
        if step.batch_id is not None and step.batch_index not in (0, None):
            continue
        base = f"steps/step_{step.index:03d}"
        save_snapshot(step.verify_snapshot, f"{base}/before")
        save_snapshot(step.after_snapshot, f"{base}/after")
    save_snapshot(report.victory_snapshot, "victory")
    if report.victory is not None and report.victory.confirmed:
        victory_path = target / "victory" / "victory.json"
        victory_path.parent.mkdir(parents=True, exist_ok=True)
        victory_path.write_text(
            json.dumps(report.victory.to_json(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        artifacts["victory_json"] = str(victory_path)
    if report.stop and report.stop not in ("complete", "preview"):
        stop_path = target / "stop.json"
        stop_payload = {
            "stop": report.stop,
            "stop_detail": report.stop_detail,
            "last_step": len(report.steps),
            "replans": report.replans,
            "pauses": report.pauses,
        }
        stop_path.write_text(
            json.dumps(stop_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        artifacts["stop"] = str(stop_path)
    if report.events:
        events_path = target / "events.jsonl"
        events_path.write_text(
            "\n".join(json.dumps(event, ensure_ascii=False) for event in report.events) + "\n",
            encoding="utf-8",
        )
        artifacts["events"] = str(events_path)
    trajectory = target / "trajectory.json"
    report.out_dir = target
    report.artifacts = artifacts
    report.artifacts["trajectory"] = str(trajectory)
    trajectory.write_text(
        json.dumps(report.to_json(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


# ---- 连续运行 --------------------------------------------------------------


def run_continuous(
    puzzle: Puzzle,
    backend: LiveBackendProtocol,
    *,
    execute: bool = False,
    max_actions: int = DEFAULT_MAX_ACTIONS,
    time_limit: float = 15.0,
    victory_budget: float = DEFAULT_VICTORY_BUDGET,
    timings: TimingConfig | None = None,
    out_dir: str | Path | None = None,
    save_artifacts: bool = True,
) -> RunReport:
    """从一局干净开局连续运行到胜利或明确的停止状态。

    执行流程与 ``StepController`` 共用：每轮先 ``prepare()`` 得到计划（不发送输入），
    再 ``execute(action_id)`` 执行一次；轨迹、逐步事件与停止原因都来自同一条链路。
    """
    from .session import StepController

    started = time.monotonic()
    timing = (
        timings
        if timings is not None
        else getattr(backend, "timings", None) or DEFAULT_TIMING
    )
    report = RunReport(
        puzzle=puzzle,
        mode="execute" if execute else "preview",
        timing=timing.to_json(),
        generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
    )
    controller = StepController(
        puzzle,
        backend,
        execute=execute,
        time_limit=time_limit,
        victory_budget=victory_budget,
        timings=timing,
    )
    adapter = controller.adapter
    controller.begin_run("execute" if execute else "preview")
    try:
        event = controller.prepare(limit=max(1, max_actions))
        if adapter.snapshot is not None:
            report.opening_snapshot = adapter.snapshot
            report.window = adapter.snapshot.window
            report.calibration = adapter.snapshot.analysis.calibration
        streak = 0
        while True:
            if adapter.completed():
                report.status = "complete"
                report.stop = "complete"
                report.victory = adapter.victory
                report.victory_snapshot = adapter.snapshot
                break
            if event["type"] == "end":
                if event.get("status") == "board-complete":
                    victory_snapshot, victory = backend.await_victory(victory_budget)
                    adapter.record_snapshot(victory_snapshot)
                    adapter.snapshot, adapter.solution = victory_snapshot, None
                    report.victory = victory
                    report.victory_snapshot = victory_snapshot
                    if victory.confirmed:
                        report.status = "complete"
                        report.stop = "complete"
                    else:
                        report.stop = "complete-unconfirmed"
                        report.stop_detail = (
                            "求解器认为棋盘已解完，但等待 "
                            f"{victory_budget:.1f}s 内没有识别到胜利画面；不报告通关"
                        )
                else:
                    report.stop = event.get("code") or "end"
                    report.stop_detail = event.get("detail", "")
                break
            if event["type"] == "pause":
                if event["code"] == "observation-changed":
                    streak += 1
                    report.replans.append(
                        {
                            "after_step": len(report.steps),
                            "detail": event.get("detail", ""),
                            "verification": event.get("verification"),
                        }
                    )
                    if streak > MAX_OBSERVATION_REPLANS:
                        report.stop = "observation-unstable"
                        report.stop_detail = (
                            f"连续 {streak} 次在点击前发现观察变化，画面可能仍在变化；停止"
                        )
                        break
                    event = controller.prepare(limit=max(1, max_actions - len(report.steps)))
                    continue
                if event.get("code") == "lost-focus" and event.get("recoverable"):
                    # 批中被失焦打断：已经发出的点击已记录，等用户切回前台再重新观察。
                    if backend.wait_focus(controller.focus_wait):
                        event = controller.prepare(
                            limit=max(1, max_actions - len(report.steps))
                        )
                        continue
                    report.stop = "lost-focus"
                    report.stop_detail = event.get("detail", "")
                    break
                report.stop = event["code"]
                report.stop_detail = event.get("detail", "")
                break
            # plan 事件
            if not execute:
                report.preview = {
                    "plan": event["plan"],
                    "round": event["round"],
                    "observation": event["observation"],
                    "snapshot_status": adapter.snapshot.status if adapter.snapshot else None,
                }
                report.stop = "preview"
                report.stop_detail = (
                    "预览模式：只输出第一轮计划与预检依据，未发送输入（加 --execute 才执行）"
                )
                break
            if len(report.steps) >= max_actions:
                report.stop = "budget"
                report.stop_detail = f"已达到动作上限 {max_actions}，停止"
                break

            batch_info = event.get("batch") or {}
            if batch_info.get("size", 0) > 1:
                result_event = controller.execute_batch(batch_info.get("batch_id"))
            else:
                result_event = controller.execute(event["action_id"])
            outcome = controller.last_outcome
            if result_event.get("status") == "victory" and adapter.completed():
                report.status = report.stop = "complete"
                report.victory = adapter.victory
                report.victory_snapshot = adapter.snapshot
                break
            if outcome is not None and outcome.stop == "observation-changed":
                streak += 1
                report.replans.append(
                    {
                        "after_step": len(report.steps),
                        "detail": outcome.stop_detail,
                        "verification": outcome.verification,
                    }
                )
                if streak > MAX_OBSERVATION_REPLANS:
                    report.stop = "observation-unstable"
                    report.stop_detail = (
                        f"连续 {streak} 次在点击前发现观察变化，画面可能仍在变化；停止"
                    )
                    break
                event = controller.prepare(limit=max(1, max_actions - len(report.steps)))
                continue
            if outcome is None:
                report.stop = result_event.get("status") or result_event.get("code") or "pause"
                report.stop_detail = result_event.get("detail", "")
                break
            if outcome.batch:
                report.steps.extend(_build_batch_steps(len(report.steps), outcome))
                report.batches.append(
                    _batch_summary(outcome, list(batch_info.get("action_ids") or []))
                )
            else:
                report.steps.append(_build_step(len(report.steps) + 1, outcome))
            streak = 0
            if outcome.victory is not None and outcome.victory.confirmed:
                report.status = "complete"
                report.stop = "complete"
                report.victory = outcome.victory
                report.victory_snapshot = outcome.after_snapshot
                break
            if outcome.stop == "lost-focus" and outcome.executed:
                # 批中失焦：已发出的点击已记录，等用户切回前台再重新观察（不追加旧计划）。
                if backend.wait_focus(controller.focus_wait):
                    event = controller.prepare(
                        limit=max(1, max_actions - len(report.steps))
                    )
                    continue
                report.stop = "lost-focus"
                report.stop_detail = outcome.stop_detail
                report.victory = outcome.victory
                break
            if outcome.stop:
                report.stop = outcome.stop
                report.stop_detail = outcome.stop_detail
                report.victory = outcome.victory
                break
            event = controller.prepare(limit=max(1, max_actions - len(report.steps)))
    except SessionStop as exc:
        report.stop = exc.code
        report.stop_detail = exc.detail
    except StepError as exc:
        report.stop = "solver"
        report.stop_detail = str(exc)
    except (WindowError, RecognitionError) as exc:
        report.stop = "window"
        report.stop_detail = str(exc)
    except Exception as exc:  # pragma: no cover - 未预期异常也要留下现场
        report.stop = "error"
        report.stop_detail = f"{type(exc).__name__}: {exc}"
    finally:
        report.events = list(controller.events)
        report.pauses = [item for item in report.events if item.get("type") == "pause"]
        _finalize(report, adapter, started)
        # 一局结束就落盘（成功、异常、停止都写 end 行）；写失败只影响日志本身。
        # 文件路径要在 ``end_run`` 之前取：close 之后 ``perf.path`` 会被释放。
        perf_path = None if controller.perf.path is None else str(controller.perf.path)
        controller.end_run(report.stop or report.status)
        report.totals["perf"] = {
            "path": perf_path,
            "events": controller.perf.written,
            "failures": controller.perf.failures,
        }
        if save_artifacts:
            write_run_report(report, out_dir)
    return report


# ---- 轨迹复核与离线对照 ----------------------------------------------------


#: 一次合法去旗之后的画面状态（实测右键是「未翻 ↔ 旗」二元切换，question 兼容其他构建）。
_UNFLAG_RESULT_STATES = (
    TileState.QUESTION.value,
    TileState.UNOPENED.value,
)
#: 真正发生过点击的处置；其余处置没有物理动作，不要求执行确认。
_CLICKED_DISPOSITIONS = ("sent", "confirmed", "sent-unconfirmed")
#: 处置与实际动作矛盾：写了点击/确认却标成“未发送”。
_CONTRADICTION = "有点击记录却标为未发送"


def _audit_execution(
    step: dict,
    recorded: dict,
    *,
    unflag: bool,
    disposition: str,
    strict: bool = False,
) -> dict:
    """物理执行结果：是否真的点过、点的是不是同一格、前后状态与确认读数是否自洽。

    ``strict`` 为真（轨迹格式 ≥ 4）时：标为已发送的动作必须留下点击记录，去旗还必须
    留下**真实右键**与目标格确认状态；处置写成未派发（``unsent`` / ``auto-opened`` 等）
    却带着点击或确认数据的记录一律拒绝。
    """
    tile_id = recorded.get("tile_id")
    click = step.get("click") or {}
    confirmed = step.get("confirmed") or {}
    result: dict = {
        "applicable": disposition in _CLICKED_DISPOSITIONS,
        "confirmed": None,
        "state_before": step.get("state_before"),
        "state_after": step.get("state_after"),
        "target": tile_id,
        "strict": strict,
        "problems": [],
        "detail": "",
    }
    if disposition not in _CLICKED_DISPOSITIONS and (click or (disposition == "unsent" and confirmed)):
        # 阶段 13：不只是 ``unsent``，任何“未派发”处置（如 ``auto-opened``）都不能带着
        # **点击记录**；严格口径下这类记录与物理动作矛盾，直接拒绝。只有确认读数、
        # 没有点击的 auto-opened 记录是合法的（格子自己翻开，我们没有派发输入）。
        if disposition == "unsent" or strict:
            result.update(applicable=True, confirmed=False)
            result["problems"].append(_CONTRADICTION)
            if disposition != "unsent":
                result["problems"].append(
                    f"处置为 {disposition}（未派发），却带着点击/确认数据"
                )
            result["detail"] = (
                f"处置为 {disposition}（未派发），但轨迹记录了点击/确认读数；"
                "处置与物理动作矛盾，不能作为“未发送”回放"
            )
            return result
    if not result["applicable"]:
        result["detail"] = f"处置 {disposition}：没有发生点击，不要求物理确认"
        return result
    if not unflag:
        if not confirmed:
            result["confirmed"] = False
            result["problems"].append("缺少目标格的执行确认读数")
        elif confirmed.get("tile_id") not in (None, tile_id):
            result["confirmed"] = False
            result["problems"].append("确认读数的目标格与动作不一致（目标被篡改）")
        else:
            result["confirmed"] = True
        result["detail"] = (
            "有目标格确认读数" if result["confirmed"] else "；".join(result["problems"])
        )
        return result
    problems = result["problems"]
    before = step.get("state_before")
    after = step.get("state_after")
    if strict and not click:
        problems.append("标为已发送的去旗缺少点击记录")
    if before is None:
        problems.append("缺少去旗前的画面状态 state_before")
    elif before != TileState.FLAGGED.value:
        problems.append(f"state_before 是 {before!r}，不是 flagged")
    if after is None:
        problems.append("缺少去旗后的画面状态 state_after")
    elif after not in _UNFLAG_RESULT_STATES:
        problems.append(f"state_after 是 {after!r}，不是合法的去旗结果")
    if not confirmed:
        # 阶段 10/11 的轨迹只记录 state_before/state_after 与 safety，没有单独的确认
        # 对象；前后状态本身就是可复核的读数。新的严格口径要求 sent 必须带确认读数。
        if strict and disposition != "sent-unconfirmed":
            problems.append("标为已发送的去旗缺少确认读数")
    else:
        if confirmed.get("tile_id") != tile_id:
            problems.append("确认读数的目标格与动作不一致（目标被篡改）")
        if strict and confirmed.get("state") is None:
            problems.append("去旗的确认读数缺少目标状态 state")
        elif after is not None and confirmed.get("state") not in (None, after):
            problems.append("确认读数与 state_after 不一致（伪造状态）")
    if click:
        if click.get("tile_id") != tile_id:
            problems.append("点击记录的目标格与动作不一致（目标被篡改）")
        # 阶段 13：严格口径要求去旗点击必须是**明确的右键**，缺字段不再放行。
        if strict and click.get("button") is None:
            problems.append("去旗点击记录缺少右键字段 button")
        elif click.get("button") not in (None, "right"):
            problems.append(f"去旗点击记录为 {click.get('button')}，不是右键")
    result["confirmed"] = not problems
    result["detail"] = (
        "去旗的前后状态、目标与确认读数一致" if not problems else "；".join(problems)
    )
    return result


def audit_trajectory(
    trajectory: dict,
    puzzle: Puzzle,
    *,
    time_limit: float = 15.0,
) -> dict:
    """从保存的点击前 ``Observation`` 重跑推理，并用离线回放做独立对照。"""
    from ..solver.offline import OfflineBoard
    from ..solver.replay import run_replay

    topology = topology_from_puzzle(puzzle)
    audits = []
    batches: dict[str, dict] = {}
    strict = int(trajectory.get("version") or 3) >= TRAJECTORY_VERSION
    for step in trajectory.get("steps", []):
        data = step.get("observation_before") or {}
        observation = Observation(
            data.get("open_clues", {}),
            data.get("clue_counts", {}),
            frozenset(data.get("confirmed_mines", [])),
        )
        observation_id = _observation_fingerprint(data)
        result = solve_round(topology, observation, time_limit=time_limit)
        recorded = step.get("action") or {}
        target = (recorded.get("kind"), recorded.get("tile_id"))
        proven = [(action.kind.value, action.tile_id) for action in result.actions]
        recorded_candidates = {
            (item.get("kind"), item.get("tile_id"))
            for item in (step.get("round") or {}).get("actions", [])
        }
        proven_set = set(proven)
        # 阶段 1：完整策略证明的动作是旧策略（传播后就停）记录集合的超集。历史轨迹只记
        # 了一部分已证明动作是合法的，因此要求「记录的动作全部在证明里」；超出证明集合
        # （记录了未证明的格子）才算不一致。
        candidates_match = not recorded_candidates or recorded_candidates <= proven_set
        candidates_maximal = not recorded_candidates or recorded_candidates == proven_set
        unflag = recorded.get("kind") == ActionKind.UNFLAG.value
        disposition = step.get("disposition") or "sent"
        tile_id = recorded.get("tile_id")
        safety_problems: list[str] = []
        if unflag:
            # 去旗本身不翻格：由同一格的已证明 reveal 背书，并核对记录的安全证明。
            target_proven = ("reveal", tile_id) in proven
            proof = step.get("safety") or {}
            proven_action = proof.get("proven_action") or {}
            if not proof:
                safety_problems.append("缺少安全证明 safety")
            elif (
                proven_action.get("kind") != ActionKind.REVEAL.value
                or proven_action.get("tile_id") != tile_id
            ):
                safety_problems.append(
                    "安全证明的目标不是同一格的 reveal（目标被篡改）"
                )
            if tile_id in observation.confirmed_mines:
                safety_problems.append("目标格在冻结观察里已是已证实雷")
        else:
            target_proven = target in proven and target[0] is not None
        safety_ok = (
            result.status is RoundStatus.PROGRESS
            and target_proven
            and candidates_match
            and not safety_problems
        )
        execution = _audit_execution(
            step, recorded, unflag=unflag, disposition=disposition, strict=strict
        )
        audits.append(
            {
                "index": step.get("index"),
                "action_id": step.get("action_id"),
                "batch_id": step.get("batch_id"),
                "proof_id": step.get("proof_id"),
                "observation_id": observation_id,
                "disposition": disposition,
                "recorded_action": recorded,
                "unflag": unflag,
                "state_before": step.get("state_before"),
                "state_after": step.get("state_after"),
                "safety": step.get("safety"),
                "status": result.status.value,
                "proven_count": len(proven),
                "recorded_candidate_count": len(recorded_candidates),
                "candidates_match": candidates_match,
                # 安全证明（能否从冻结观察独立复证）与物理执行结果是两件事。
                "proven": safety_ok,
                "safety_proof": {
                    "ok": safety_ok,
                    "target_proven": target_proven,
                    "candidates_match": candidates_match,
                    "problems": safety_problems,
                },
                "execution": execution,
                "executed": execution["confirmed"],
                "detail": result.detail,
            }
        )
        batch_id = step.get("batch_id")
        if batch_id:
            group = batches.setdefault(
                batch_id,
                {
                    "batch_id": batch_id,
                    "proof_id": step.get("proof_id"),
                    "actions": 0,
                    "proven": 0,
                    "proof_ids": set(),
                    "observation_ids": set(),
                    "shared_observation": True,
                    "shared_consistent": True,
                    "dispositions": {},
                },
            )
            group["actions"] += 1
            group["proven"] += 1 if safety_ok else 0
            if step.get("proof_id"):
                group["proof_ids"].add(step["proof_id"])
            group["observation_ids"].add(observation_id)
            disposition = step.get("disposition") or "sent"
            group["dispositions"][disposition] = group["dispositions"].get(disposition, 0) + 1
    for group in batches.values():
        proof_ids = sorted(group.pop("proof_ids"))
        observation_ids = sorted(group.pop("observation_ids"))
        group["proof_ids"] = proof_ids
        group["observation_ids"] = observation_ids
        # 旧轨迹没有 proof_id：不做共享证明编号检查，只核对冻结观察。
        group["shared_proof_id"] = len(proof_ids) <= 1
        group["shared_observation"] = len(observation_ids) <= 1
        group["shared_consistent"] = group["shared_proof_id"] and group["shared_observation"]
        if group["proof_id"] is None and proof_ids:
            group["proof_id"] = proof_ids[0]
    steps = trajectory.get("steps", [])
    replay = None
    source = str(puzzle.source or "")
    has_mines = any(tile.has_mine for tile in puzzle.tiles)
    if not steps:
        offline = {
            "status": "unavailable",
            "available": False,
            "rounds": None,
            "detail": "轨迹没有动作，无法做离线对照",
            "complete": False,
        }
    elif source.startswith("preset:"):
        # 主线导出只含几何与公开线索，不记录 REVEALED / SECRET，开局状态不完整；
        # 把去雷布局交给离线模拟会得到「1 轮完成」的假结论，因此明确标为不可用。
        offline = {
            "status": "unavailable",
            "available": False,
            "rounds": None,
            "detail": (
                "公开主线布局不含雷位与初始翻开状态（导出不记录 REVEALED/SECRET）；"
                "离线对照不可用，逐动作证明仍然有效"
            ),
            "complete": False,
        }
    elif not has_mines:
        offline = {
            "status": "unavailable",
            "available": False,
            "rounds": None,
            "detail": "布局不含雷位（公开布局）；离线对照不可用",
            "complete": False,
        }
    else:
        replay = run_replay(OfflineBoard(puzzle), time_limit=time_limit)
        offline = {
            "status": replay.status.value,
            "available": True,
            "rounds": len(replay.rounds),
            "detail": replay.detail,
            "complete": replay.status is RoundStatus.COMPLETE,
        }
    shared_consistent = all(group["shared_consistent"] for group in batches.values())
    all_proven = bool(audits) and all(item["proven"] for item in audits)
    unflag_audits = [item for item in audits if item["unflag"]]
    unflag_checked = [
        item for item in unflag_audits if item["execution"]["applicable"]
    ]
    rejected = [item for item in unflag_checked if item["execution"]["confirmed"] is False]
    # 处置与实际动作矛盾的记录（写了点击却标“未发送”）与动作类型无关，单独列出并拒绝。
    contradicted = [
        item
        for item in audits
        if _CONTRADICTION in (item["execution"].get("problems") or ())
    ]
    # 已派发但这一帧还没拿到确认读数的动作（例如胜利前最后几步）：不算拒绝，
    # 单独列出，报告“已发但缺乏确认”。
    unconfirmed = [
        item
        for item in audits
        if item["disposition"] in _CLICKED_DISPOSITIONS
        and item["execution"]["confirmed"] is False
        and _CONTRADICTION not in (item["execution"].get("problems") or ())
        and item not in rejected
    ]
    execution_ok = not rejected and not contradicted
    return {
        "version": 4,
        "puzzle": {"id": puzzle.id, "title": puzzle.title},
        "steps": audits,
        "batches": list(batches.values()),
        "all_proven": all_proven,
        "execution_ok": execution_ok,
        "execution_strict": strict,
        "execution_checked": len(unflag_checked),
        "execution_rejected": [
            {
                "index": item["index"],
                "action_id": item.get("action_id"),
                "problems": item["execution"]["problems"],
            }
            for item in rejected
        ],
        "execution_contradicted": [
            {
                "index": item["index"],
                "action_id": item.get("action_id"),
                "disposition": item["disposition"],
                "problems": item["execution"]["problems"],
            }
            for item in contradicted
        ],
        "execution_unconfirmed": [
            {
                "index": item["index"],
                "action_id": item.get("action_id"),
                "disposition": item["disposition"],
                "problems": item["execution"]["problems"],
            }
            for item in unconfirmed
        ],
        "unflag": {
            "total": len(unflag_audits),
            "safety_proven": sum(1 for item in unflag_audits if item["proven"]),
            "executed_confirmed": sum(
                1 for item in unflag_checked if item["execution"]["confirmed"]
            ),
            "not_applicable": len(unflag_audits) - len(unflag_checked),
        },
        "shared_consistent": shared_consistent,
        "ok": all_proven and execution_ok and shared_consistent,
        "offline": offline,
    }


def _observation_fingerprint(observation: dict) -> str:
    """冻结观察的稳定指纹：同批动作必须得到同一个值。"""
    canonical = json.dumps(observation or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha1(canonical).hexdigest()[:12]


__all__ = [
    "ApplyOutcome",
    "DEFAULT_MAX_ACTIONS",
    "DEFAULT_TIMING",
    "DEFAULT_VICTORY_BUDGET",
    "LiveAdapter",
    "LiveBackend",
    "LiveBackendProtocol",
    "LiveSnapshot",
    "RunReport",
    "RunStep",
    "SessionStop",
    "Solution",
    "audit_trajectory",
    "run_continuous",
    "write_run_report",
]
