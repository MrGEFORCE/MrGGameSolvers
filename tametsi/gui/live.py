"""实机会话：先连接窗口看到画面，再绑定关卡；之后复用同一个 ``StepController``。

连接与关卡识别拆成两个状态（阶段 9）：

- :meth:`LiveSession.connect` 只做窗口定位、客户区抓取与（可选）显式布局绑定：
  Tametsi 进程只有一个可见窗口时直接连接，多个候选时抛 :class:`LiveError` 并带上
  ``candidates``，由界面让用户选择；没有游戏进程时给出明确状态。
- :meth:`LiveSession.bind_layout` 用统一的 :func:`tametsi.live.catalog.resolve_layout`
  解析名称、编号、``preset:`` 或 ``.puz``，再抓一帧做标定与识别核对，最后建立
  ``LiveBackend`` 与 ``StepController``。绑定前界面仍可显示截图，但单步/自动保持关闭。
- :meth:`LiveSession.unbind` 在换关时取消未发出的输入、清掉旧计划，窗口连接保留。

界面只负责调用这里的同步方法（放进后台线程），以及读取状态；截图、识别与取证都在
调用方的后台线程里完成，这里不进界面事件循环。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..live.calibration import CalibrationError, recheck_centers
from ..live.catalog import LayoutLookupError, resolve_layout
from ..live.counts import CountCache
from ..live.evidence import EvidenceLookupError, evidence_for_plan, verify_with_puzzle
from ..live.explain import recorded_view
from ..live.glyphs import GlyphStore
from ..live.install import declared_canvas, find_game_dir, tametsi_windows
from ..live.identity import IDENTITY_CODES, LevelIdentity
from ..live.report import DEFAULT_OUTPUT_ROOT, resolve_calibration, write_report
from ..live.run import LiveBackend, SessionStop, _observation_summary
from ..live.session import StepController
from ..live.timing import PRESETS, TimingConfig
from ..live.window import (
    CanvasGeometry,
    WindowError,
    WindowInfo,
    bring_to_front,
    canvas_geometry,
    capture_canvas,
    capture_client,
    find_window,
)
from ..pos_det import Puzzle
from ..solver import Action, ActionKind, Observation


class LiveError(RuntimeError):
    """连接失败、窗口不匹配或状态不允许当前操作。"""

    def __init__(self, message: str, *, candidates=None, code: str | None = None) -> None:
        super().__init__(message)
        self.candidates = list(candidates or ())
        self.code = code


@dataclass
class LiveOptions:
    """一次实机会话的输入；``puzzle_path`` 可选，日常连接不需要它。"""

    puzzle_path: str | None = None
    title: str | None = "Tametsi"
    hwnd: int | None = None
    calibration: str | None = None
    preset: str = "fast"
    batch_size: int | None = None
    focus_wait: float | None = None
    execute: bool = True
    game_dir: str | None = None


class LiveSession:
    """把与实机交互的所有可变状态封装在一起（不要跨线程同时调用）。"""

    def __init__(self, options: LiveOptions | None = None) -> None:
        self.options = options or LiveOptions()
        self.puzzle: Puzzle | None = None
        self.controller: StepController | None = None
        self.backend: LiveBackend | None = None
        self.window: WindowInfo | None = None
        self.calibration = None
        self.connected = False
        self.frame_image: np.ndarray | None = None
        self._review_frame: np.ndarray | None = None
        self.game_dir: Path | None = None
        self.last_plan: dict | None = None
        self.plans: dict[str, dict] = {}
        self.log: list[dict] = []
        self.binding: dict | None = None
        # 阶段 10：绑定时的关卡身份，以及界面提供的标题探针（按当前帧读标题）。
        self.identity = None
        self.title_probe = None
        # 阶段 13：最近一次抓帧的画布几何（窗口移动/缩放/DPI 变化靠它识别）。
        self.canvas_geometry: CanvasGeometry | None = None
        #: 阶段 2C：浏览单步来源的次数（只读记录，不触发求解或复证）。
        self.explain_views = 0

    @property
    def bound(self) -> bool:
        return self.puzzle is not None and self.controller is not None

    # -- 连接 ---------------------------------------------------------

    @property
    def timings(self) -> TimingConfig:
        timings = PRESETS.get(self.options.preset, TimingConfig.fast)()
        if self.options.batch_size is not None:
            # ``0`` 与 ``StepController`` 的口径一致：本轮全部已证明动作（不设上限）。
            timings = timings.with_changes(batch_size=max(0, int(self.options.batch_size)))
        if not self.reuse_enabled():
            # 阶段 2B-1 的独立回退开关：只关"复用上一批批尾快照"，其余安全检查不变。
            timings = timings.with_changes(carry_tail=False)
        mode = self.incremental_mode()
        if mode != "on":
            # 阶段 2B-2 的独立开关：``off`` 每帧全读，``compare`` 全读 + 比对（诊断）。
            timings = timings.with_changes(incremental_mode=mode)
        if self.advance_enabled():
            timings = timings.with_changes(advance_mode="on")
        if not self.background_fast_enabled():
            # 阶段 2B-4 的对照开关：只关背景统计快路，区域截图始终启用。
            timings = timings.with_changes(background_fast=False)
        probe = self.background_probe_mode()
        if probe is not None:
            # 阶段 3A-B 的独立开关：未设置环境变量时沿用 TimingConfig 默认值。
            timings = timings.with_changes(background_probe=probe)
        return timings

    @staticmethod
    def reuse_enabled() -> bool:
        """批尾复用是否启用；``TAMETSI_REUSE=0`` 可整段关掉（不需要改代码）。"""
        value = os.environ.get("TAMETSI_REUSE", "1").strip().lower()
        return value not in ("0", "false", "no", "off")

    @staticmethod
    def incremental_mode() -> str:
        """逐格增量识别的模式：``TAMETSI_INCREMENTAL=0`` 关闭，``compare`` 只比对不省时。"""
        value = os.environ.get("TAMETSI_INCREMENTAL", "on").strip().lower()
        if value in ("0", "false", "no", "off"):
            return "off"
        if value == "compare":
            return "compare"
        return "on"

    @staticmethod
    def advance_enabled() -> bool:
        """标雷预读默认关闭，设置 TAMETSI_ADVANCE=1 可做实机对照。"""
        value = os.environ.get("TAMETSI_ADVANCE", "0").strip().lower()
        return value in ("1", "true", "yes", "on")

    @staticmethod
    def background_fast_enabled() -> bool:
        """背景统计快路（阶段 2B-4）默认开启；``TAMETSI_BG_FAST=0`` 只关它，用于同版对照。"""
        value = os.environ.get("TAMETSI_BG_FAST", "1").strip().lower()
        return value not in ("0", "false", "no", "off")

    @staticmethod
    def background_probe_mode() -> bool | None:
        """背景候选精确统计（阶段 3A-B）：``TAMETSI_BG_PROBE=0/1`` 强制开关。

        未设置时返回 ``None``，由 :class:`~tametsi.live.timing.TimingConfig` 的默认值决定。
        """
        value = os.environ.get("TAMETSI_BG_PROBE")
        if value is None or not value.strip():
            return None
        return value.strip().lower() not in ("0", "false", "no", "off")

    @staticmethod
    def discover_windows() -> list[WindowInfo]:
        """按 Tametsi 进程身份列出可见窗口；没有进程名时退回标题匹配。"""
        return list(tametsi_windows())

    def connect(self, window: WindowInfo | None = None) -> dict:
        """定位窗口并抓一帧；不解锁单步/自动，除非 ``options.puzzle_path`` 显式给出。"""
        info = window
        if info is None:
            if self.options.hwnd is not None:
                try:
                    info = find_window(hwnd=self.options.hwnd)
                except WindowError as exc:
                    raise LiveError(f"窗口不存在：{exc}") from exc
            else:
                candidates = self.discover_windows()
                if not candidates:
                    raise LiveError(
                        "没有找到运行中的 Tametsi 窗口；请先启动游戏并进入关卡",
                        code="no-window",
                    )
                if len(candidates) > 1:
                    raise LiveError(
                        f"找到 {len(candidates)} 个 Tametsi 窗口，请选择要连接的那个",
                        candidates=candidates,
                        code="multiple-windows",
                    )
                info = candidates[0]
        timings = self.timings
        try:
            image = capture_client(info, settle=timings.initial_settle)
            info = find_window(hwnd=info.hwnd)
        except WindowError as exc:
            raise LiveError(f"抓取画面失败：{exc}", code="capture-failed") from exc
        discovered = find_game_dir(explicit=self.options.game_dir, pid=info.pid)
        self.game_dir = discovered
        declared = declared_canvas(discovered)
        geometry = None
        if declared is not None:
            size = (min(declared[0], info.client_size[0]), min(declared[1], info.client_size[1]))
            try:
                image, geometry = capture_canvas(info, size, focus=False, settle=0.0)
            except WindowError as exc:
                # 画布被裁切或越屏时仍先显示客户区，但明确记录画布不可用。
                geometry = canvas_geometry(info, size)
                geometry = None if geometry.clipped or not geometry.on_screen else geometry
                self.log.append({"type": "canvas-warning", "detail": str(exc)})
        self.canvas_geometry = geometry or canvas_geometry(
            info, (image.shape[1], image.shape[0])
        )
        self.window = info
        self._review_frame = None
        self.frame_image = image
        self.connected = True
        self.puzzle = None
        self.controller = None
        self.backend = None
        self.calibration = None
        self.binding = None
        self.identity = None
        self.plans.clear()
        self.last_plan = None
        event = {
            "type": "connect",
            "window": info.to_json(),
            "client_size": list(info.client_size),
            "canvas": self.canvas_geometry.to_json(),
            "game_dir": None if discovered is None else str(discovered),
            "bound": False,
        }
        self.log.append(event)
        if self.options.puzzle_path:
            self.bind_layout(self.options.puzzle_path, capture=False)
        return event

    def bind_layout(
        self,
        spec,
        *,
        capture: bool = True,
        title_probe=None,
        frame=None,
        save_calibration: bool = True,
    ) -> dict:
        """解析布局、抓帧标定并建立后端/控制器；失败抛 :class:`LiveError`。

        ``frame`` 给定时只在这一张**冻结帧**上标定与识别，不抓新图（阶段 4A 候选试绑）。
        ``save_calibration=False`` 时自动标定结果只留在内存，候选失败不会污染正式标定缓存。
        """
        self._review_frame = None
        if not self.connected or self.window is None:
            raise LiveError("尚未连接窗口", code="not-connected")
        try:
            puzzle = resolve_layout(spec, game_dir=self.game_dir)
        except (LayoutLookupError, LookupError, ValueError) as exc:
            raise LiveError(f"无法解析关卡：{exc}", code="layout") from exc
        try:
            size = self._canvas_size(self.window)
            if frame is not None:
                image = frame
                if self.canvas_geometry is None:
                    self.canvas_geometry = canvas_geometry(self.window, size)
            elif capture or self.frame_image is None:
                image, geometry = capture_canvas(
                    self.window, size, settle=self.timings.initial_settle
                )
                self.canvas_geometry = geometry
                self.frame_image = image
                self.window = find_window(hwnd=self.window.hwnd)
            else:
                image = self.frame_image
                if self.canvas_geometry is None:
                    self.canvas_geometry = canvas_geometry(self.window, size)
            calibration = resolve_calibration(
                puzzle,
                image,
                path=self.options.calibration,
                auto=True,
                save=save_calibration,
            )
        except (WindowError, CalibrationError, ValueError) as exc:
            raise LiveError(f"标定失败：{exc}", code="calibration") from exc
        backend = LiveBackend(
            puzzle,
            self.window,
            calibration,
            glyphs=GlyphStore.load(),
            count_cache=CountCache.load(puzzle.id, self.window.client_size),
            timings=self.timings,
            title_probe=title_probe if title_probe is not None else self.title_probe,
        )
        frozen = None
        if frame is not None:
            try:
                frozen = backend.snapshot_from_frame(image, geometry=self.canvas_geometry)
            except SessionStop as exc:
                raise LiveError(f"冻结帧识别失败：{exc}", code=exc.code) from exc
        verification, snapshot = self._verify_binding(
            backend, puzzle, calibration, snapshot=frozen
        )
        identity = None
        if snapshot is not None:
            identity = LevelIdentity.from_snapshot(
                puzzle,
                snapshot,
                title_confirmed=bool((verification.get("title") or {}).get("match")),
            )
            backend.identity = identity
            # 阶段 11：绑定帧直接交给适配器复用，预览不再多抓一张。
            backend.seed(snapshot)
        timings = self.timings
        # 阶段 1：自动模式一轮派发本轮全部已证明动作（``batch_size == 0`` 即不设上限）；
        # 显式 ``batch_size`` 仍是硬上限，单步预览仍由 ``limit=1`` 限制。
        controller = StepController(
            puzzle,
            backend,
            execute=self.options.execute,
            timings=timings,
            focus_wait=self.options.focus_wait
            if self.options.focus_wait is not None
            else self.timings.focus_wait,
        )
        self.puzzle = puzzle
        self.backend = backend
        self.controller = controller
        self.calibration = calibration
        self.identity = identity
        if self.canvas_geometry is None or self.canvas_geometry.canvas_size != tuple(
            calibration.client_size
        ):
            self.canvas_geometry = canvas_geometry(self.window, calibration.client_size)
        self.plans.clear()
        self.last_plan = None
        event = {
            "type": "bind",
            "level_id": puzzle.id,
            "title": puzzle.title,
            "source": puzzle.source,
            "tiles": len(puzzle.tiles),
            "clue_lines": len(puzzle.clue_lines),
            "color_groups": len(puzzle.color_groups),
            "window": self.window.to_json(),
            "canvas": self.canvas_geometry.to_json(),
            "calibration": calibration.method,
            "observation": {} if snapshot is None else _observation_summary(
                snapshot.analysis.recognition.observation
            ),
            "hud_counts": {} if snapshot is None else {
                key: r.hud_value for key, r in snapshot.analysis.recognition.counts.items()
                if r.trusted and r.hud_value is not None
            },
            "verification": verification,
            "identity": None if identity is None else {
                "puzzle_id": identity.puzzle_id,
                "clue_values": len(identity.clue_values),
                "opened_ids": len(identity.opened_ids),
                "title_confirmed": identity.title_confirmed,
            },
        }
        self.binding = event
        self.log.append(event)
        return event

    def _verify_binding(
        self, backend: LiveBackend, puzzle: Puzzle, calibration, *, snapshot=None
    ) -> tuple[dict, object | None]:
        """绑定前核对：标定几何、可见线索与线索位置；同时返回这一帧供身份核对用。

        ``snapshot`` 给定时直接核对该冻结帧，不再抓新图（阶段 4A 候选试绑）。
        """
        checks: list[str] = []
        warnings: list[str] = []
        stats: dict = {}
        validation = calibration.validation or {}
        ok = True
        if validation:
            if validation.get("tiles_outside_count"):
                ok = False
                checks.append(
                    f"标定后有 {validation['tiles_outside_count']} 个格子落在客户区外"
                )
            if validation.get("within_tolerance") is not None and validation.get("puzzle_tiles"):
                checks.append(
                    f"几何残差 {validation.get('residual_max_px')}px，"
                    f"{validation['within_tolerance']}/{validation['puzzle_tiles']} 格在容差内"
                )
            if validation.get("ok") is False:
                ok = False
                checks.append("自动标定自检未通过")
        if snapshot is None:
            try:
                snapshot = backend.capture(focus=False, settle=0.0)
            except (WindowError, Exception) as exc:  # noqa: BLE001 - 核对失败不阻止手动绑定
                warnings.append(f"绑定时的整帧识别失败：{exc}")
                stats = {}
        if snapshot is not None:
            try:
                stats = dict(snapshot.analysis.recognition.stats or {})
            except Exception:  # noqa: BLE001 - 冻结帧/抓帧都应带识别结果
                stats = {}
        if stats:
            if puzzle.clue_lines and not stats.get("clue_read"):
                ok = False
                checks.append(
                    f"没有读到任何线索线读数（共 {len(puzzle.clue_lines)} 条）"
                )
            else:
                checks.append(
                    f"线索线读数 {stats.get('clue_read', 0)}/{len(puzzle.clue_lines)}，"
                    f"已翻格读数 {stats.get('observation_tiles', 0)}，"
                    f"未读格 {stats.get('unreadable', 0)}"
                )
            if stats.get("misaligned_tiles"):
                # 细描边受像素取整影响。用本帧的连通域复核，不能拿缓存残差放行。
                current = stats.get("center_check") or recheck_centers(calibration, puzzle, snapshot.frame)
                if current and snapshot.analysis.recognition.status != "recalibrate":
                    checks.append(
                        f"{stats['misaligned_tiles']} 个格子描边较弱，当前帧全部格心通过复核"
                        f"（最大偏差 {current['residual_max_px']}px）"
                    )
                else:
                    ok = False
                    checks.append(f"{stats['misaligned_tiles']} 个格子与轮廓对齐异常")
            if puzzle.color_groups and not stats.get("counts_read"):
                layout = stats.get("count_layout") or {}
                reasons = "；".join(
                    f"{key}：{reason}" for key, reason in (layout.get("withheld") or {}).items()
                )
                warnings.append(
                    "右侧颜色/总数计数没有读到"
                    + (f"（{reasons}）" if reasons else "")
                    + "；界面只能用线索与已翻格推进"
                )
            if stats.get("unreadable"):
                warnings.append(
                    f"{stats['unreadable']} 个已翻格没有读出数字（缺字符模板或画面遮挡）"
                )
        title = None
        if snapshot is not None and backend.title_probe is not None:
            try:
                probe = backend.title_probe(snapshot.frame)
            except Exception as exc:  # noqa: BLE001 - 标题识别失败按“读不到”处理
                probe = {"reliable": False, "candidates": [], "reason": str(exc)}
            candidates = list(probe.get("candidates") or ())
            top = candidates[0] if candidates else {}
            title = {
                "reliable": bool(probe.get("reliable")) and bool(candidates),
                "top_id": top.get("id"),
                "top_label": top.get("label"),
                "match": bool(probe.get("reliable")) and top.get("id") == puzzle.id,
                "reason": probe.get("reason"),
            }
            if title["reliable"] and not title["match"]:
                warnings.append(
                    f"画面标题是「{title['top_label']}」，与所选「{puzzle.title}」不同；请复核"
                )
        return (
            {
                "ok": ok,
                "checks": checks,
                "warnings": warnings,
                "stats": stats,
                "title": title,
                "validation": {
                    key: validation.get(key)
                    for key in (
                        "detected_tiles",
                        "puzzle_tiles",
                        "within_tolerance",
                        "tiles_outside_count",
                        "residual_max_px",
                        "ok",
                    )
                    if key in validation
                },
            },
            snapshot,
        )

    def unbind(self) -> None:
        """保留窗口连接，清掉布局与控制器；旧计划一并作废。"""
        self.end_perf("unbind")
        self.puzzle = None
        self.controller = None
        self.backend = None
        self.calibration = None
        self.binding = None
        self.identity = None
        self._review_frame = None
        self.plans.clear()
        self.last_plan = None

    def close(self) -> None:
        self.connected = False
        self.unbind()

    # -- 性能日志（阶段 1） -------------------------------------------

    def begin_perf(self, label: str = "auto") -> None:
        """按 F9 启动时开一局性能日志；控制器不可用时什么都不做。"""
        controller = self.controller
        if controller is None:
            return
        controller.begin_run(label)

    def end_perf(self, code: str | None = None, *, error: str | None = None,
                 stage: str | None = None) -> None:
        """停止、胜利、换关、失败时收尾；写盘失败不影响任何安全检查。"""
        controller = self.controller
        if controller is None:
            return
        controller.end_run(code, error=error, stage=stage)

    def mark(self, name: str) -> None:
        """在首击链路上补一个标记（``gui_plan`` / ``gui_paint`` / ``dispatch``）。

        只写性能日志用的时间戳；不在连接/绑定期间调用，避免给旧计划串上标记。
        """
        controller = self.controller
        if controller is None:
            return
        controller.mark(name)

    # -- 计划与执行 ---------------------------------------------------

    def _require(self) -> StepController:
        if not self.connected:
            raise LiveError("尚未连接窗口")
        if self.controller is None or self.puzzle is None:
            raise LiveError("已连接窗口，但还没有绑定关卡")
        return self.controller

    def _canvas_size(self, info: WindowInfo) -> tuple[int, int]:
        """当前会话的画布尺寸：优先用最近一次画布几何，其次用游戏声明的尺寸。"""
        if self.canvas_geometry is not None:
            return self.canvas_geometry.canvas_size
        declared = declared_canvas(self.game_dir)
        if declared is not None:
            return (
                min(declared[0], info.client_size[0]),
                min(declared[1], info.client_size[1]),
            )
        if self.frame_image is not None:
            return (int(self.frame_image.shape[1]), int(self.frame_image.shape[0]))
        return info.client_size

    def current_geometry(self) -> CanvasGeometry | None:
        """按当前窗口位置算出的画布几何；无法读取窗口时返回 ``None``。"""
        if self.window is None:
            return None
        try:
            info = find_window(hwnd=self.window.hwnd)
        except WindowError:
            return None
        return canvas_geometry(info, self._canvas_size(info))

    def geometry_changed(self, geometry: CanvasGeometry | None) -> bool:
        """窗口移动/缩放/DPI 变化（画布内坐标不变，但屏幕坐标与会话状态要重建）。"""
        recorded = self.canvas_geometry
        if recorded is None or geometry is None:
            return False
        return (
            recorded.canvas_origin != geometry.canvas_origin
            or recorded.client_size != geometry.client_size
            or recorded.dpi != geometry.dpi
        )

    def recover_geometry(self, geometry: CanvasGeometry | None = None) -> dict:
        """窗口变化后重新抓帧、校准并核对关卡，再生成新预览（阶段 13）。

        顺序固定：作废未派发的计划（保留日志与已发历史）→ 按新画布原点抓帧 →
        核对关卡身份 → 复用/重建标定 → 重新预览。任何一步不能核对就停在可理解的
        暂停状态，并把原因写进事件；不会带着旧计划发送输入。
        """
        geometry = geometry or self.current_geometry()
        previous = self.canvas_geometry
        event: dict = {
            "type": "geometry",
            "status": "paused",
            "code": None,
            "detail": "",
            "window": None if self.window is None else self.window.to_json(),
            "previous": None if previous is None else previous.to_json(),
            "current": None if geometry is None else geometry.to_json(),
            "invalidated": {},
            "identity": None,
            "preview": None,
        }
        # 1) 作废未派发的计划：清掉动作 id 映射并请求在派发边界停止。
        invalidated = len(self.plans) + (1 if self.last_plan is not None else 0)
        self.plans.clear()
        self.last_plan = None
        if self.controller is not None:
            self.controller.request_stop()
        event["invalidated"] = {
            "plans": invalidated,
            "stop_requested": self.controller is not None,
            "sent_kept": len([item for item in self.log if item.get("type") == "execute"]),
        }
        if geometry is None or self.window is None:
            event.update(code="geometry-unknown", detail="读不到窗口，无法重新截图")
            self.log.append(event)
            return event
        if not self.bound or self.puzzle is None or self.backend is None:
            # 没绑定关卡时只需要刷新截图，不涉及计划与身份。
            try:
                image, geometry = capture_canvas(
                    self.window, geometry.canvas_size, focus=True, settle=0.15
                )
            except WindowError as exc:
                event.update(code="geometry-unusable", detail=str(exc))
                self.log.append(event)
                return event
            self.canvas_geometry = geometry
            self.frame_image = image
            self.window = find_window(hwnd=self.window.hwnd)
            event.update(status="recovered", detail="窗口变化后重新截图（尚未绑定关卡）")
            self.log.append(event)
            return event
        # 2) 先证明画布可用（裁切/越屏会被 capture_canvas 拒绝）。
        try:
            image, geometry = capture_canvas(
                self.window, geometry.canvas_size, focus=True, settle=0.15
            )
        except WindowError as exc:
            event.update(
                code="geometry-unusable",
                detail=f"窗口变化后画面不可用：{exc}；保持暂停，请把窗口移回屏幕并放大到画布尺寸",
            )
            self.log.append(event)
            return event
        self.canvas_geometry = geometry
        self.frame_image = image
        self.window = find_window(hwnd=self.window.hwnd)
        # 3) 用新帧重建后端抓帧 → 核对关卡身份 → 复用同尺寸标定。
        try:
            snapshot = self.backend.capture(focus=False, settle=0.0)
        except SessionStop as exc:
            event.update(
                code=exc.code, detail=f"重新抓帧失败：{exc.detail}；保持暂停"
            )
            self.log.append(event)
            return event
        if self.identity is not None:
            checked = self.identity.check(snapshot)
            event["identity"] = checked
            if checked is not None and not checked.get("ok"):
                event.update(
                    code=checked.get("code") or "identity-conflict",
                    detail=f"{checked.get('detail')}｜窗口变化后未恢复执行",
                )
                self.log.append(event)
                return event
        if not snapshot.trusted:
            event.update(
                code="geometry-unverifiable",
                detail=(
                    f"窗口变化后的帧状态是 {snapshot.status}；无法核对画面，"
                    "保持在暂停状态，请复核后再重试"
                ),
            )
            self.log.append(event)
            return event
        # 画布尺寸没变（游戏按固定尺寸绘制）时沿用已有标定；变了才重新标定。
        if tuple(self.calibration.client_size) != geometry.canvas_size:
            try:
                self.calibration = resolve_calibration(
                    self.puzzle, snapshot.frame, path=None, auto=True
                )
            except (CalibrationError, ValueError) as exc:
                event.update(
                    code="recalibrate", detail=f"画布尺寸变化后无法重新标定：{exc}"
                )
                self.log.append(event)
                return event
        self.backend.seed(snapshot)
        # 4) 可信的新预览可用后才恢复执行。
        if self.controller is not None:
            self.controller.clear_stop()
        plan_event = self.prepare(limit=1, _recovering=True)
        event.update(
            status="recovered",
            code=None,
            detail="窗口变化后已重新抓帧、核对关卡并生成新预览",
            preview=plan_event,
        )
        self.log.append(event)
        return event

    def _record_review(self, controller, event: dict) -> None:
        adapter = getattr(controller, "adapter", None)
        if event.get("code") in IDENTITY_CODES:
            failed = getattr(adapter, "last_identity_snapshot", None)
            if failed is not None:
                directory = DEFAULT_OUTPUT_ROOT / "last-identity"
                try:
                    write_report(failed.analysis, directory, overlay=False)
                    (directory / "identity.json").write_text(
                        json.dumps(adapter.last_identity, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    event["detail"] += f" · 身份核对记录已保存至 {directory}"
                except (OSError, ValueError, TypeError) as exc:
                    event["detail"] += f" · 保存诊断失败 {exc}"
        retry = getattr(adapter, "review_retry", None)
        if retry is None:
            return
        adapter.review_retry = None
        before, moved, after = retry
        # 成功时保留触发重读的异常帧，失败时展示最后一次真正卡住的读数。
        failed = after if after.status == "needs-review" else before
        items = failed.analysis.recognition.review
        labels = {"tile": "格子", "count": "计数", "clue": "线索", "frame": "画面"}
        reasons = "，".join(
            f"{labels.get(i.kind, i.kind)} {i.id}：{i.reason}" for i in items[:3]
        )
        note = f"{reasons} · {'移开悬停光标后' if moved else '等待后'}重读 {after.status}"
        try:
            directory = DEFAULT_OUTPUT_ROOT / "last-review"
            write_report(failed.analysis, directory, overlay=False)
            note += f" · 异常帧和读数保存在 {directory}"
        except (OSError, ValueError, TypeError) as exc:
            note += f" · 保存诊断失败 {exc}"
        event["review_note"] = note
        if event.get("type") == "pause" and after.status == "needs-review" and event.get("code") in (
            "after-review", "needs-review", "unclear-reading",
        ):
            event["review_tile"] = next((i.id for i in items if i.kind == "tile"), None)
            event["detail"] = f"{reasons} · 请查看「窗口截图」，点「预览计划」重读或「自动运行」继续"
            self.frame_image = after.frame
            self._review_frame = after.frame

    def _focus_for_manual_request(self) -> dict | None:
        """从 GUI 发起的操作需先让出前台，连续批次不在这里等待。"""
        controller = self._require()
        if not bring_to_front(self.window):
            return controller.pause("lost-focus", "无法将 Tametsi 切到前台，未发送输入")
        time.sleep(1.0)
        if controller.stop_requested:
            return controller.pause("paused", "启动等待期间已取消，未发送输入")
        return None

    def execute_manual(self, action_id: str) -> dict:
        """复用预览的动作 ID，由执行入口重新核对现场，不重新选动作。"""
        failure = self._focus_for_manual_request()
        return failure if failure is not None else self.execute(action_id)

    def prepare_auto(self, *, limit: int | None = None, explain: bool = False) -> dict:
        failure = self._focus_for_manual_request()
        if failure is not None:
            return failure
        # 绑定后可能已操作或重置过棋盘，不能复用绑定时的画面。
        self.backend.take_seed()
        return self.prepare(limit=limit, explain=explain)

    def prepare(
        self,
        limit: int | None = 1,
        *,
        carry: bool = False,
        _recovering: bool = False,
        explain: bool = False,
    ) -> dict:
        """生成计划。

        ``carry=True`` 仅供**连续自动运行**的轮次之间使用（阶段 2B-1）：允许适配器
        一次性复用上一批的批尾整帧；能否复用它自己判断，失效就照旧抓新帧。手动预览、
        首轮、暂停恢复、窗口恢复一律 ``carry=False``，也就是全新观察。
        """
        controller = self._require()
        self._review_frame = None
        # 阶段 13：窗口移动/缩放/DPI 变化时先作废旧计划并重建会话，再重新预览。
        if not _recovering:
            geometry = self.current_geometry()
            if geometry is not None and self.geometry_changed(geometry):
                return self.recover_geometry(geometry)
        # 预览必须基于当前画面：丢掉绑定/上一轮缓存的快照，避免退出棋盘或切关后
        # 仍用旧画面给出计划。只有连续自动的 carry 分支保留上一批批尾帧，且复用资格
        # 由适配器判定（身份、帧龄、冲突、胜利等），不在这里放宽。
        adapter = getattr(controller, "adapter", None)
        if adapter is not None and hasattr(adapter, "refresh") and not carry:
            adapter.refresh()
        if getattr(controller, "ended", None) is not None:
            # 同一窗口可以 RESET 重玩，重新从画面判断是否结束。
            controller.ended = None
        event = controller.prepare(limit=limit, carry=carry, explain=explain)
        self._record_review(controller, event)
        if isinstance(self.backend, LiveBackend):
            self.identity = self.backend.identity
        self.log.append(event)
        if event.get("type") == "plan":
            self.last_plan = event
            self._remember_plan(event)
            frame = self.frame()
            if frame is not None:
                self.frame_image = frame
        else:
            self.last_plan = None
        return event

    def _remember_plan(self, event: dict) -> None:
        """记住每个动作对应的冻结观察，事后可按动作重算依据。"""
        batch = event.get("batch") or {}
        actions = batch.get("actions") or ()
        if actions:
            for item in actions:
                action_id = item.get("action_id")
                if action_id:
                    self.plans[action_id] = event
        elif event.get("action_id"):
            self.plans[event["action_id"]] = event

    def execute(self, action_id: str | None = None) -> dict:
        controller = self._require()
        # 阶段 13：窗口变了就先作废旧计划并重建会话；旧 action_id 不再派发。
        geometry = self.current_geometry()
        if geometry is not None and self.geometry_changed(geometry):
            return self.recover_geometry(geometry)
        event = controller.execute(action_id)
        self._record_review(controller, event)
        self.log.append(event)
        self.last_plan = None
        return event

    def execute_batch(self, batch_id: str | None = None) -> dict:
        controller = self._require()
        geometry = self.current_geometry()
        if geometry is not None and self.geometry_changed(geometry):
            return self.recover_geometry(geometry)
        event = controller.execute_batch(batch_id)
        self._record_review(controller, event)
        self.log.append(event)
        self.last_plan = None
        return event

    def resume(self) -> None:
        """用户显式恢复：解除停止请求，下一次 prepare/execute 才继续。"""
        controller = self._require()
        controller.clear_stop()

    def request_stop(self, reason: str = "paused") -> None:
        """暂停/停止：未发出的点击在批次派发边界取消，已发出的动作照常记录。"""
        if self.controller is None:
            return
        self.controller.request_stop()
        self.log.append({"type": "stop-request", "code": reason, "manual": True})

    # -- 状态 ---------------------------------------------------------

    def evidence(
        self,
        action_id: str | None = None,
        *,
        time_limit: float = 2.0,
        verify: bool = True,
    ) -> dict:
        """暂停中的计划：直接问控制器要依据（不发送输入）。"""
        controller = self._require()
        return controller.evidence(action_id, time_limit=time_limit, verify=verify)

    def evidence_for_action(
        self,
        action_id: str,
        *,
        time_limit: float = 2.0,
    ) -> dict:
        """按已保存的冻结观察重算某个动作的依据（执行之后也能查）。"""
        self._require()
        if self.puzzle is None:
            raise LiveError("尚未绑定关卡")
        entry = self.plans.get(action_id)
        if entry is None:
            raise EvidenceLookupError(f"没有动作 {action_id} 的冻结观察")
        action = entry.get("action") or {}
        for item in (entry.get("batch") or {}).get("actions") or ():
            if item.get("action_id") == action_id:
                action = item.get("action") or action
                break
        if not action:
            raise EvidenceLookupError(f"动作 {action_id} 缺少定义")
        recorded = entry.get("recorded")
        if recorded:
            # 阶段 2C：直接使用单步求解时记下的来源，不再求解/复证。
            self.explain_views += 1
            summary = entry.get("observation") or {}
            observation = Observation(
                dict(summary.get("open_clues") or {}),
                dict(summary.get("clue_counts") or {}),
                frozenset(summary.get("confirmed_mines") or ()),
            )
            return recorded_view(
                self.puzzle,
                observation,
                Action(ActionKind(action["kind"]), action["tile_id"]),
                recorded,
                action_id=action_id,
                batch_id=(entry.get("batch") or {}).get("batch_id"),
                proof_id=entry.get("snapshot_id"),
                hud=summary.get("hud_counts"),
            )
        data = evidence_for_plan(
            {"observation": entry.get("observation"), "action": action},
            self.puzzle,
            calibration=self.calibration,
            time_limit=time_limit,
        )
        data["verification"] = verify_with_puzzle(data, self.puzzle)
        return data

    def hud_layout(self) -> dict:
        snapshot = self._snapshot()
        if snapshot is None:
            return {}
        return snapshot.analysis.recognition.stats.get("count_layout") or {}

    def hud_readings(self) -> dict | None:
        """最近一帧识别到的界面计数原始读数（换算前的 HUD 数字）。"""
        snapshot = self._snapshot()
        if snapshot is None:
            return None
        readings = snapshot.analysis.recognition.counts
        values = {
            key: int(reading.hud_value)
            for key, reading in readings.items()
            if reading.hud_value is not None
        }
        return values or None

    def count_notes(self) -> dict:
        """最近一帧被扣下/没读到的计数行原因（键 → 原因）。"""
        snapshot = self._snapshot()
        if snapshot is None:
            return {}
        readings = snapshot.analysis.recognition.counts
        return {
            key: reading.note or "这一帧没有读到该行"
            for key, reading in readings.items()
            if reading.value is None
        }

    def current_observation(self):
        snapshot = self._snapshot()
        if snapshot is None or not snapshot.trusted:
            return None
        solution = self.controller.adapter.solution
        return solution.observation if solution is not None else None

    def _snapshot(self):
        controller = self.controller
        adapter = None if controller is None else getattr(controller, "adapter", None)
        return None if adapter is None else adapter.snapshot

    def frame(self):
        if self._review_frame is not None:
            return self._review_frame
        snapshot = self._snapshot()
        if snapshot is not None:
            self.frame_image = snapshot.frame
        return self.frame_image

    def identity_failure_frame(self):
        """身份核对失败时保留的那张画面（没有失败过就返回 ``None``）。"""
        controller = self.controller
        adapter = None if controller is None else getattr(controller, "adapter", None)
        snapshot = None if adapter is None else getattr(adapter, "last_identity_snapshot", None)
        return None if snapshot is None else snapshot.frame

    def level_label(self) -> str:
        puzzle = self.puzzle
        if puzzle is None:
            return "已连接窗口（未绑定关卡）" if self.connected else "未连接"
        return f"{puzzle.title} [{puzzle.id}]"

    def to_json(self) -> dict:
        controller = self.controller
        return {
            "level_id": None if self.puzzle is None else self.puzzle.id,
            "window": None if self.window is None else self.window.to_json(),
            "connected": self.connected,
            "bound": self.bound,
            "game_dir": None if self.game_dir is None else str(self.game_dir),
            "binding": self.binding,
            "options": {
                "puzzle_path": self.options.puzzle_path,
                "preset": self.options.preset,
                "execute": self.options.execute,
            },
            "events": [] if controller is None else controller.events,
        }


__all__ = ["LiveError", "LiveOptions", "LiveSession"]
