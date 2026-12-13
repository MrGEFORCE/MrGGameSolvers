"""逐步事件接口：CLI、后续 GUI 与回放共用的执行控制器（阶段 4）。

``StepController`` 把“计划 → 暂停 → 明确执行一次 → 确认/暂停/终局”拆成两个显式调用：

- ``prepare()`` 只读：抓最新帧、整帧识别、求解、生成唯一动作计划与预检结果，返回
  ``plan`` 事件并保持暂停；这个调用不发送任何输入。帧不可信、求解停滞或没有可用动作时
  返回 ``pause`` 事件，解完则返回 ``end``。
- ``execute(action_id)``：必须先有已准备的计划，且 ``action_id`` 与之一致；随后复用
  ``LiveAdapter.apply()`` 的安全流程（点击前最新帧整帧重识别与重解、预检、一次点击、
  反馈确认、点击后整帧），返回 ``confirm`` 或 ``pause``/``end``。

所有事件都可序列化，并用三类稳定 ID 关联：

- ``level_id``：关卡 ID（``puzzle.id``）；
- ``snapshot_id``：本次计划/确认所依据的整帧快照；
- ``action_id``：一次明确的动作。

事件里保留点击前冻结的 ``Observation``、候选动作、已有格子与线索 ID、点击坐标、可选
截图引用，以及阶段 5 的 ``evidence`` 占位（由求解层填充）。确认事件额外记录点击后的
新观察与所有自动展开的格子。

失焦由后端在抓帧/轮询时先回调 ``pause()`` 报告暂停，再等待用户切回前台；控制器同时
兜底处理 ``SessionStop("lost-focus")``，暂停后重新验证，绝不带着旧计划追加点击。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Callable

from ..pos_det import Puzzle
from ..solver import Action, ActionKind, Observation, RoundStatus
from ..solver.evidence import DEFAULT_EVIDENCE_TIME_LIMIT
from ..solver.replay import AdapterError
from . import latency
from .evidence import EvidenceLookupError
from .identity import IDENTITY_CODES
from .incremental import perf_summary as incremental_summary

if TYPE_CHECKING:  # 只在类型检查时导入：``python -m tametsi.live.perf`` 需要它没被包导入
    from .perf import PerfLog
from .run import (
    DEFAULT_TIMING,
    DEFAULT_VICTORY_BUDGET,
    ApplyOutcome,
    LiveAdapter,
    LiveBackendProtocol,
    LiveSnapshot,
    SessionStop,
    Solution,
    _hud_counts,
    _observation_summary,
    _round_summary,
    _untrusted_code,
    victory_observation,
)
from .step import StepError, StepPlan, plan_batch
from .timing import TimingConfig
from .window import grab_stats


def _grab_delta(before: dict | None, after: dict) -> dict:
    """区域抓图统计的「本局」增量（进程计数取差）；没有基线时返回空字典。"""
    if not before:
        return {}
    sizes = {}
    for key, value in (after.get("sizes") or {}).items():
        delta = int(value) - int((before.get("sizes") or {}).get(key, 0))
        if delta:
            sizes[str(key)] = delta
    return {
        "backend": after.get("backend"),
        "grabs": int(after.get("grabs", 0)) - int(before.get("grabs", 0)),
        "rebuilds": int(after.get("rebuilds", 0)) - int(before.get("rebuilds", 0)),
        "failures": int(after.get("failures", 0)) - int(before.get("failures", 0)),
        "sizes": sizes,
    }


def _click_summary(plan: StepPlan) -> dict | None:
    if plan.screen_point is None:
        return None
    return {
        "button": "left" if plan.kind is ActionKind.REVEAL else "right",
        "screen_point": list(plan.screen_point),
        "client_point": [round(value, 2) for value in plan.client_point],
        "source_point": [round(value, 3) for value in plan.source_point],
    }


@dataclass
class PreparedPlan:
    """``prepare()`` 之后、``execute()`` / ``execute_batch()`` 之前保持暂停的那份计划。

    批次共享同一份证明快照；``plan``/``action`` 是第一个动作，保持单步语义不变。
    """

    plan: StepPlan
    action: Action
    solution: Solution
    snapshot: LiveSnapshot
    event: dict
    plans: tuple[StepPlan, ...] = ()
    actions: tuple[Action, ...] = ()
    action_ids: tuple[str, ...] = ()
    batch_id: str | None = None
    #: 本计划对应的轮次 ID（与性能日志的 ``round_id`` 一致）。
    round_id: str | None = None
    #: 首击链路标记：``plan`` 在这里写下，GUI 侧补 ``gui_plan`` / ``gui_paint`` /
    #: ``dispatch``，派发侧补其余（见 :mod:`tametsi.live.latency`）。
    marks: dict = field(default_factory=dict)


class StepController:
    """计划、确认、暂停与终局事件的可序列化执行控制器。"""

    def __init__(
        self,
        puzzle: Puzzle,
        backend: LiveBackendProtocol,
        *,
        execute: bool = False,
        time_limit: float = 15.0,
        victory_budget: float = DEFAULT_VICTORY_BUDGET,
        timings: TimingConfig | None = None,
        focus_wait: float | None = None,
    ) -> None:
        self.puzzle = puzzle
        self.backend = backend
        self.execute_enabled = execute
        self.victory_budget = victory_budget
        self.timings = (
            timings if timings is not None else getattr(backend, "timings", None) or DEFAULT_TIMING
        )
        self.focus_wait = self.timings.focus_wait if focus_wait is None else focus_wait
        self.adapter = LiveAdapter(
            puzzle, backend, execute=execute, time_limit=time_limit, timings=self.timings
        )
        self.level_id = puzzle.id
        self.events: list[dict] = []
        self.pending: PreparedPlan | None = None
        self.last_outcome: ApplyOutcome | None = None
        self.ended: dict | None = None
        self._event_seq = 0
        self._snapshot_seq = 0
        self._action_seq = 0
        # 业务批次序号：只在这里（prepare 生成 batch_id 时）递增。性能日志另有
        # ``_perf_batch_seq``，开关日志不会改变业务 ID（阶段 2A 修正）。
        self._batch_seq = 0
        self._focus_resumes = 0
        self._subscribers: list[Callable[[dict], None]] = []
        # 阶段 1：轻量性能日志。每局一份 JSONL；写盘失败只让日志自我降级。
        # 延迟导入：``python -m tametsi.live.perf`` 要求包导入阶段不预先加载该模块。
        from .perf import PerfLog

        self.perf = PerfLog()
        self._run_label: str | None = None
        self._round_seq = 0
        self._perf_batch_seq = 0
        #: 在途派发计数：停止时若还有批次在跑，日志延后收尾，不丢掉它的记录。
        self._inflight = 0
        self._pending_close: str | None = None
        #: 仅 ``end=error`` 的会话保留简短错误类型、阶段与原因（阶段 4A）。
        self._close_error: tuple[str | None, str | None] = (None, None)
        #: 阶段 2B-4：区域抓图统计的起点（``begin_run`` 时刷新，收尾时取差）。
        self._grab_baseline: dict | None = None
        #: 当前计划的链路标记（``latency.CHAIN``）；GUI 在别的线程补写。
        self._marks: dict = {}
        #: 解释/复证的调用次数（自动流程必须为 0）。
        self.explain_calls = 0
        # 阶段 7：暂停/停止从界面直接传到批次派发边界，尚未发出的点击不再发送。
        self._cancel_requested = False
        self.adapter.cancel = lambda: self._cancel_requested
        # 后端发现失焦时先让控制器发暂停事件，再等待用户显式恢复。
        try:
            backend.on_pause = self.pause
        except AttributeError:  # pragma: no cover - 只读后端
            pass

    # -- 订阅与序列化 -------------------------------------------------

    def subscribe(self, callback: Callable[[dict], None]) -> None:
        self._subscribers.append(callback)

    def _emit(self, event: dict) -> dict:
        if (event.get("victory") or {}).get("confirmed"):
            self.pending = None
            self.ended = self._base("end", status="victory", code="victory",
                                    detail="已确认胜利，自动运行已停止")
        self.events.append(event)
        for callback in self._subscribers:
            callback(event)
        return event

    def _base(self, kind: str, **fields) -> dict:
        self._event_seq += 1
        event = {
            "type": kind,
            "sequence": self._event_seq,
            "level_id": self.level_id,
            "time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        }
        event.update(fields)
        return event

    def to_json(self) -> dict:
        calibration = getattr(self.backend, "calibration", None)
        return {
            "version": 2,
            "level_id": self.level_id,
            "mode": "execute" if self.execute_enabled else "preview",
            "timing": self.timings.to_json(),
            "calibration": None
            if calibration is None
            else {
                "client_size": list(calibration.client_size),
                "scale": round(calibration.scale, 6),
                "offset": [round(value, 6) for value in calibration.offset],
                "method": calibration.method,
            },
            "ended": self.ended,
            "events": self.events,
        }

    # -- 推理依据（阶段 6） -------------------------------------------

    def evidence(
        self,
        action_id: str | None = None,
        *,
        time_limit: float | None = None,
        minimize: bool = True,
        verify: bool = True,
    ) -> dict:
        """为暂停中的计划动作生成依据；不发送任何输入，也不改变计划。

        ``action_id`` 缺省取计划里的第一个动作。依据只用点击前冻结的观察与棋盘拓扑，
        因此可以在暂停期间随时重算；``verify=True`` 时顺带做一次独立复证。
        """
        from .evidence import evidence_for_plan, verify_with_puzzle
        from .explain import recorded_view

        # 自动流程不应该走到这里；计数进日志，验收时按 0 检查（阶段 2A）。
        self.explain_calls += 1
        prepared = self.pending
        if prepared is None:
            raise EvidenceLookupError("还没有已准备好的计划；先调用 prepare()")
        recorded = prepared.event.get("recorded")
        if recorded:
            # 阶段 2C：单步计划在求解时已经记下来源，这里只做视图转换，
            # 不重新求解、不最小化、不做 verify_with_puzzle。
            batch = prepared.event.get("batch")
            action_data = prepared.event.get("action")
            batch_id = None
            proof_id = prepared.event.get("snapshot_id")
            if batch:
                batch_id = batch.get("batch_id")
                proof_id = batch.get("proof_id") or proof_id
                if action_id is not None:
                    matches = [
                        item
                        for item in batch.get("actions") or ()
                        if item.get("action_id") == action_id
                    ]
                    if not matches:
                        raise EvidenceLookupError(
                            f"计划 {batch_id} 里没有动作 {action_id}"
                        )
                    action_data = matches[0].get("action") or action_data
                action_id = action_id or (batch.get("action_ids") or [None])[0]
            elif action_id is not None and action_id != prepared.event.get("action_id"):
                raise EvidenceLookupError(
                    f"计划 {prepared.event.get('action_id')} 与请求 {action_id} 不一致"
                )
            summary = prepared.event.get("observation") or {}
            observation = Observation(
                dict(summary.get("open_clues") or {}),
                dict(summary.get("clue_counts") or {}),
                frozenset(summary.get("confirmed_mines") or ()),
            )
            action = Action(ActionKind(action_data["kind"]), action_data["tile_id"])
            return recorded_view(
                self.puzzle,
                observation,
                action,
                recorded,
                action_id=action_id,
                batch_id=batch_id,
                proof_id=proof_id,
                hud=summary.get("hud_counts"),
            )
        batch = prepared.event.get("batch")
        if batch:
            entries = [
                {
                    "observation": prepared.event.get("observation"),
                    "action": item["action"],
                    "action_id": item["action_id"],
                    "batch_id": batch["batch_id"],
                    "proof_id": batch.get("proof_id"),
                    "snapshot_id": prepared.event.get("snapshot_id"),
                    "sequence": prepared.event.get("sequence"),
                }
                for item in batch["actions"]
            ]
            if action_id is not None:
                entries = [item for item in entries if item["action_id"] == action_id]
                if not entries:
                    raise EvidenceLookupError(
                        f"计划 {batch['batch_id']} 里没有动作 {action_id}"
                    )
            else:
                entries = entries[:1]
        else:
            if action_id is not None and action_id != prepared.event.get("action_id"):
                raise EvidenceLookupError(
                    f"计划 {prepared.event.get('action_id')} 与请求 {action_id} 不一致"
                )
            entries = [
                {
                    "observation": prepared.event.get("observation"),
                    "action": prepared.event.get("action"),
                    "action_id": prepared.event.get("action_id"),
                    "batch_id": None,
                    "proof_id": prepared.event.get("snapshot_id"),
                    "snapshot_id": prepared.event.get("snapshot_id"),
                    "sequence": prepared.event.get("sequence"),
                }
            ]
        result = []
        for entry in entries:
            data = evidence_for_plan(
                entry,
                self.puzzle,
                calibration=getattr(self.backend, "calibration", None),
                time_limit=time_limit or DEFAULT_EVIDENCE_TIME_LIMIT,
                minimize=minimize,
            )
            if verify:
                data["verification"] = verify_with_puzzle(data, self.puzzle)
            result.append(data)
        return result[0] if len(result) == 1 else {"actions": result}

    # -- 计划 ---------------------------------------------------------

    def request_stop(self) -> None:
        """请求停止派发：批次里尚未发出的点击在下一次采样时取消（线程安全）。"""
        self._cancel_requested = True
        self._invalidate_carry("stop")
        self._invalidate_frames("stop")
        self.perf.event("pause", code="stop-requested")

    def _invalidate_carry(self, reason: str) -> None:
        """作废"复用上一批批尾快照"的资格（阶段 2B-1）；后端不支持时什么都不做。"""
        invalidate = getattr(self.adapter, "invalidate_carry", None)
        if invalidate is not None:
            invalidate(reason)

    def _invalidate_frames(self, reason: str) -> None:
        """作废逐格增量缓存（阶段 2B-2）；后端不支持时什么都不做。"""
        invalidate = getattr(self.adapter, "invalidate_frames", None)
        if invalidate is not None:
            invalidate(reason)

    def clear_stop(self) -> None:
        """解除停止请求；手动恢复时调用。"""
        self._cancel_requested = False

    @property
    def stop_requested(self) -> bool:
        return self._cancel_requested

    # -- 性能日志（阶段 1） -------------------------------------------

    def begin_run(self, label: str = "auto") -> None:
        """显式开一局性能日志（GUI 按 F9 启动、CLI 连续运行时调用）。"""
        self._run_label = label
        self._pending_close = None
        #: 阶段 2B-4：区域抓图的进程累计计数在这一刻的基线（收尾时取差，免得跨局累加）。
        self._grab_baseline = grab_stats()
        self.perf.begin_run(
            self.level_id,
            mode=label,
            execute=self.execute_enabled,
            batch_size=int(self.timings.batch_size),
            batch_interval=float(self.timings.batch_interval),
            time_limit=float(self.adapter.time_limit),
            # 阶段 2B-4：区域抓图是唯一后端；这里只记背景统计是否走快路。
            grab="mss:bitblt",
            background_fast=bool(getattr(self.timings, "background_fast", True)),
            # 阶段 3A/4A：记录本局实际生效的候选背景统计开关（是否启用、非模式名）。
            background_probe=bool(getattr(self.timings, "background_probe", False)),
        )

    def end_run(
        self, code: str | None = None, *, error: str | None = None, stage: str | None = None
    ) -> None:
        """结束这一局的性能日志；还有在途批次时先记下原因，等它结束再收尾。

        ``error`` / ``stage`` 只在 ``end=error`` 的会话里给出：保留简短错误类型与发生阶段，
        旧 JSONL 没有这两项仍能读取（缺省不写）。
        """
        if error:
            self._close_error = (str(error), None if stage is None else str(stage))
        if self._inflight > 0:
            # 停止/暂停发生在批次中途：立刻关文件会把这一批的 action/batch 丢掉。
            self._pending_close = code or "deferred"
            return
        self._close_now(code)

    def _close_now(self, code: str | None) -> None:
        self._pending_close = None
        # 阶段 2B-1：把"按用途分开的真实抓图次数"和"复用命中/失效原因"整包写进 end 行。
        captures = getattr(self.adapter, "capture_purposes", None) or None
        reuse = getattr(self.adapter, "reuse_stats", None) or None
        # 阶段 2B-2：逐格增量识别的整局统计（跳过/重读格数、原因、抽检差异、作废原因）。
        backend = getattr(self.adapter, "backend", None)
        incremental = incremental_summary(getattr(backend, "frame_cache", None)) or None
        # 阶段 2B-3：标雷期间提前识别的整局统计（提交/完成/取消/迟到/命中格数）。
        advance_stats = getattr(self.adapter, "advance_stats", None)
        advance = (advance_stats() if callable(advance_stats) else None) or None
        # 阶段 2B-4：区域抓图的本局次数/尺寸（进程累计取差），以及背景快路命中数。
        grab = _grab_delta(getattr(self, "_grab_baseline", None), grab_stats())
        error, error_stage = getattr(self, "_close_error", (None, None))
        self._close_error = (None, None)
        extra = {}
        if error:
            extra["error"] = error[:300]
        if error_stage:
            extra["error_stage"] = error_stage
        self.perf.close(
            code,
            explain_calls=self.explain_calls,
            captures=captures,
            reuse=reuse,
            incremental=incremental,
            advance=advance,
            grab=grab or None,
            **extra,
        )

    def close(self) -> None:
        """释放控制器：结束性能日志（换关时旧控制器不再使用）。"""
        self.end_run(self.ended.get("status") if self.ended else None)

    def mark(self, name: str, at: float | None = None) -> float | None:
        """在首击链路上补一个标记（GUI 线程调用；只影响性能日志）。"""
        value = latency.now() if at is None else at
        marks = getattr(self.pending, "marks", None)
        target = marks if marks is not None else self._marks
        target[name] = value
        return value

    def _ensure_run(self, limit: int | None) -> None:
        """没有已开启的日志时按调用方式自动开一局，保证 GUI 不改代码也能采到数据。"""
        if self.perf.recording:
            return
        label = self._run_label or ("auto" if limit is None else "manual")
        self.begin_run(label)

    def _perf_round(
        self,
        solution: Solution,
        plans,
        *,
        size: int,
        cap: int,
        plan_ms: float,
        preflight_ms: float,
        round_id: str,
        snapshot_id: str,
        batch_id: str | None,
        reuse: dict | None = None,
    ) -> None:
        if not self.perf.recording:
            return
        snapshot = solution.snapshot
        recognition = snapshot.analysis.recognition
        meta = getattr(self.adapter, "last_solve_meta", None) or {}
        identity_ms = getattr(self.backend, "last_identity_ms", None)
        title_ms = getattr(self.backend, "last_title_ms", None)
        structure_ms = getattr(self.backend, "last_structure_ms", None)
        title_cache = getattr(self.backend, "last_title_cache", None)
        # 复用批尾快照的这一轮没有抓图与整帧识别：这两项写 ``null``，既不重复计入上一帧
        # 的耗时，也不会把 0 当成"抓得特别快"混进分位数。复用帧仍会执行身份核对，标题探针
        # 与结构核对的计时真实发生，必须保留（阶段 4A 修正）。
        reused = bool(reuse and reuse.get("hit"))
        self.perf.event(
            "round",
            n=self._round_seq,
            round_id=round_id,
            snapshot_id=snapshot_id,
            batch_id=batch_id,
            status=solution.result.status.value,
            explanation_recorded=solution.result.explain is not None,
            trusted=snapshot.trusted,
            snapshot_status=snapshot.status,
            candidates=len(solution.result.actions),
            planned=len(plans),
            batch_size=size,
            batch_cap=cap,
            reused=reused,
            reuse=None if reuse is None else reuse,
            ms={
                "capture": None if reused else round(snapshot.capture_s * 1000.0, 3),
                "wait": None if reused else round(snapshot.wait_s * 1000.0, 3),
                "recognize": None if reused else round(snapshot.analyze_s * 1000.0, 3),
                "title": None if identity_ms is None else round(identity_ms, 3),
                "title_probe": None if title_ms is None else round(title_ms, 3),
                "structure": None if structure_ms is None else round(structure_ms, 3),
                "solve": round(solution.solve_s * 1000.0, 3),
                "plan": round(plan_ms, 3),
                "preflight": round(preflight_ms, 3),
            },
            recognize_ms=None if reused else (recognition.timings or None),
            # 阶段 3A：标题评分复用的本次结果（hit/miss + 失效原因）；不影响身份结论。
            # 复用帧同样重新提取图案并完整核对身份，命中/未命中是真实发生的，保留。
            title_cache=title_cache,
            # 阶段 2B-2：这一帧的逐格增量判定（跳过/重读格数、原因、抽检差异）。
            # 复用批尾快照的轮次不再写一遍：那张帧的判定已经记在它自己的事件里。
            incremental=None if reused else (recognition.incremental or None),
            solve_ms=meta.get("stages_ms") or None,
            counts={
                "propagation": meta.get("propagation_actions"),
                "exact": meta.get("exact_actions"),
                "frontier": meta.get("frontier_tiles"),
                "model_calls": meta.get("model_calls"),
                "absorb_passes": meta.get("absorb_passes"),
                "visible_flags": meta.get("visible_flags"),
                "confirmed_mines": meta.get("confirmed_mines"),
            },
        )

    def prepare(
        self, limit: int | None = None, *, carry: bool = False, explain: bool = False
    ) -> dict:
        """生成计划并暂停；不发送任何输入。

        ``limit`` 是本次允许计划的动作上限（连续运行用它给剩余预算封顶）。批次大小
        还受 ``timings.batch_size`` 与本轮证明的候选数量限制。

        ``carry=True`` 只允许"同一次连续自动运行"使用：先问适配器能不能复用上一批的
        批尾整帧（阶段 2B-1）；不能就按原流程抓新帧。手动预览、首轮、暂停恢复一律
        走 ``carry=False``，也就是全新观察。

        ``explain=True`` 只给单步请求使用（阶段 2C）：让这次求解顺带记录来源约束、
        传播规则与整数模型行。自动运行保持 ``False``，不构建任何解释数据。
        """
        if self.ended is not None:
            return self.ended
        return self._retry_on_focus(
            lambda: self._prepare_once(limit, carry=carry, explain=explain)
        )

    def _prepare_once(
        self, limit: int | None, *, carry: bool = False, explain: bool = False
    ) -> dict:
        self.pending = None
        try:
            setattr(self.adapter, "explain_next", bool(explain))
        except AttributeError:  # pragma: no cover - 只读适配器
            pass
        try:
            if carry:
                self.adapter.observe(carry=True)
            else:
                self.adapter.observe()
        finally:
            try:
                self.adapter.explain_next = False
            except AttributeError:  # pragma: no cover
                pass
        snapshot = self.adapter.snapshot
        solution = self.adapter.solution
        if snapshot is None or solution is None:
            return self.pause("untrusted-snapshot", "没有可用的快照或求解结果；未发送输入")
        recognition = snapshot.analysis.recognition
        if not snapshot.trusted:
            return self.pause(
                _untrusted_code(snapshot.status),
                f"整帧状态 {snapshot.status}：待复核 {len(recognition.review)} 项，"
                f"扣下读数 {len(recognition.excluded)} 项；未发送输入",
            )
        self._ensure_run(limit)
        if solution.result.status is RoundStatus.COMPLETE:
            return self._end("board-complete", "求解器认为棋盘已解完，等待胜利画面")
        if solution.result.status is not RoundStatus.PROGRESS or not solution.result.actions:
            return self.pause(
                f"solver-{solution.result.status.value}",
                solution.result.detail or "没有可执行动作",
            )
        # 批次大小：``batch_size == 0`` 表示本轮全部可执行动作（自动模式的默认口径），
        # ≥1 是显式批上限；``limit`` 再给剩余预算封顶（连续运行传剩余动作数）。
        cap = int(self.timings.batch_size)
        size = len(solution.result.actions) if cap <= 0 else cap
        if limit is not None:
            size = min(size, max(1, int(limit)))
        size = max(1, size)
        started = time.perf_counter()
        try:
            plans = plan_batch(
                self.puzzle,
                snapshot.analysis,
                info=snapshot.window,
                time_limit=self.adapter.time_limit,
                confirmed_mines=frozenset(self.adapter.confirmed_mines),
                solved=(solution.observation, solution.result),
                size=size,
            )
        except StepError as exc:
            if "已被画面状态满足" in str(exc):
                return self.pause(
                    "no-action", "求解给出动作，但画面状态已全部满足，没有可执行的新动作"
                )
            return self.pause("solver", str(exc))
        plan_ms = (time.perf_counter() - started) * 1000.0
        plans = tuple(plans)
        actions = tuple(Action(plan.kind, plan.tile_id) for plan in plans)
        started = time.perf_counter()
        # 同一帧上一批计划：窗口级核对只做一次，目标读数复用本帧识别结果（阶段 2A）。
        plan_checks = self._preflight_all(plans, snapshot)
        preflight_ms = (time.perf_counter() - started) * 1000.0
        checks_json = [[check.to_json() for check in checks] for checks in plan_checks]

        # 先定稳定 ID，再写 round 事件：日志里的 round / batch / action 用业务 ID 关联。
        self._snapshot_seq += 1
        snapshot_id = f"snap-{self._snapshot_seq:04d}"
        action_ids: list[str] = []
        for _plan in plans:
            self._action_seq += 1
            action_ids.append(f"act-{self._action_seq:04d}")
        batch_id = None
        batch_event = None
        if len(plans) > 1:
            self._batch_seq += 1
            batch_id = f"batch-{self._batch_seq:04d}"
        self._round_seq += 1
        round_id = f"round-{self._round_seq:04d}"
        reuse = getattr(self.adapter, "last_reuse", None)
        self._perf_round(
            solution,
            plans,
            size=size,
            cap=cap,
            plan_ms=plan_ms,
            preflight_ms=preflight_ms,
            round_id=round_id,
            snapshot_id=snapshot_id,
            batch_id=batch_id,
            reuse=reuse,
        )
        if batch_id is not None:
            batch_event = {
                "batch_id": batch_id,
                "proof_id": snapshot_id,
                "size": len(plans),
                "action_ids": list(action_ids),
                "actions": [
                    {
                        "action_id": action_id,
                        "action": {"kind": item.kind.value, "tile_id": item.tile_id},
                        "click": _click_summary(item),
                        "checks": checks,
                    }
                    for item, action_id, checks in zip(plans, action_ids, checks_json)
                ],
            }
        observation = solution.observation
        first = plans[0]
        before_reading = recognition.tiles.get(first.tile_id)
        marks: dict = {}
        latency.mark(marks, "plan")
        event = self._base(
            "plan",
            snapshot_id=snapshot_id,
            round_id=round_id,
            action_id=action_ids[0],
            action={"kind": first.kind.value, "tile_id": first.tile_id},
            plan=first.to_json(),
            batch=batch_event,
            round=_round_summary(solution.result),
            observation=_observation_summary(observation, hud=_hud_counts(snapshot)),
            safety=first.safety,
            state_before=None if before_reading is None else before_reading.state.value,
            candidates=[
                {"kind": candidate.kind.value, "tile_id": candidate.tile_id}
                for candidate in solution.result.actions
            ],
            tiles={
                "opened": sorted(observation.open_clues),
                "candidates": sorted({item.tile_id for item in solution.result.actions}),
            },
            clues=sorted(list(recognition.clues.keys()) + list(recognition.counts.keys())),
            click=_click_summary(first),
            checks=checks_json[0],
            screenshot=None,
            evidence=None,
            # 阶段 2C：单步请求求解时记下的来源；自动路径为 None。
            recorded=solution.result.explain,
            timings={
                "capture_s": round(snapshot.capture_s, 4),
                "wait_s": round(snapshot.wait_s, 4),
                "recognize_s": round(snapshot.analyze_s, 4),
                "solve_s": round(solution.solve_s, 4),
                "plan_s": round(plan_ms / 1000.0, 4),
                "preflight_s": round(preflight_ms / 1000.0, 4),
                "batch_size": len(plans),
                "batch_cap": cap,
                "candidates": len(solution.result.actions),
                "propagation_actions": solution.result.propagation_actions,
                "exact_actions": solution.result.exact_actions,
                "model_calls": solution.result.model_calls,
                "preflight_targets": len(plans),
            },
        )
        self.pending = PreparedPlan(
            plan=first,
            action=actions[0],
            solution=solution,
            snapshot=snapshot,
            event=event,
            plans=plans,
            actions=actions,
            action_ids=tuple(action_ids),
            batch_id=batch_id,
            round_id=round_id,
            marks=marks,
        )
        self._marks = marks
        return self._emit(event)

    def _preflight_all(self, plans, snapshot) -> list[list["PreflightCheck"]]:
        """一批计划的预检；后端支持同帧批量核对时走批量，否则逐个核对。

        两条路径的检查项、顺序与文案一致；批量路径只是不再逐目标重复窗口核对与
        全图背景色计算（见 :func:`step.preflight_many`）。
        """
        many = getattr(self.backend, "preflight_many", None)
        if many is not None:
            return [list(checks) for checks, _reading in many(tuple(plans), snapshot)]
        return [self.backend.preflight(plan, snapshot)[0] for plan in plans]

    # -- 执行一次 -----------------------------------------------------

    def execute(self, action_id: str | None = None) -> dict:
        """执行已准备的那一个动作；每个计划最多执行一次（单步语义）。"""
        if self.ended is not None:
            return self.ended
        prepared = self.pending
        if prepared is None:
            return self.pause("no-plan", "还没有已准备好的计划；先调用 prepare()")
        if action_id is not None and action_id != prepared.event["action_id"]:
            return self.pause(
                "stale-plan",
                f"计划 {prepared.event['action_id']} 与请求 {action_id} 不一致；请重新 prepare()",
                action_id=prepared.event["action_id"],
            )
        if not self.execute_enabled:
            return self.pause(
                "preview", "控制器处于预览模式（execute=False），没有发送输入",
                action_id=prepared.event["action_id"],
            )
        self.pending = None
        return self._retry_on_focus(lambda: self._execute_once(prepared))

    def execute_batch(self, batch_id: str | None = None) -> dict:
        """执行已准备的那一批动作（同一份证明快照），返回 ``batch_confirm`` 或暂停。"""
        if self.ended is not None:
            return self.ended
        prepared = self.pending
        if prepared is None:
            return self.pause("no-plan", "还没有已准备好的计划；先调用 prepare()")
        if batch_id is not None and batch_id != prepared.batch_id:
            return self.pause(
                "stale-plan",
                f"计划 {prepared.batch_id} 与请求 {batch_id} 不一致；请重新 prepare()",
                action_id=prepared.event["action_id"],
            )
        if not self.execute_enabled:
            return self.pause(
                "preview", "控制器处于预览模式（execute=False），没有发送输入",
                action_id=prepared.event["action_id"],
            )
        self.pending = None
        return self._retry_on_focus(lambda: self._execute_batch_once(prepared))

    def _begin_inflight(self) -> None:
        self._inflight += 1

    def _end_inflight(self) -> None:
        """在途派发结束：停止请求若延后了日志收尾，在这里补上。"""
        self._inflight = max(0, self._inflight - 1)
        if self._inflight == 0 and self._pending_close is not None:
            self._close_now(self._pending_close)

    def _execute_once(self, prepared: PreparedPlan) -> dict:
        self._begin_inflight()
        try:
            return self._execute_once_inner(prepared)
        finally:
            self._end_inflight()

    def _execute_once_inner(self, prepared: PreparedPlan) -> dict:
        # ``dispatch`` 由 GUI 在提交线程池之前打点；这里只在适配器里打 ``apply``，
        # 两者之间的差就是线程池排队时间。
        try:
            self.adapter.apply(
                (prepared.action,),
                action_ids=[prepared.event["action_id"]],
                proof_id=prepared.event["snapshot_id"],
                marks=prepared.marks,
            )
        except (AdapterError, StepError) as exc:
            self._perf_failed("adapter", exc)
            return self.pause("adapter", f"{type(exc).__name__}: {exc}")
        outcome = self.adapter.last_apply
        self.last_outcome = outcome
        if outcome is None:
            return self.pause("adapter", "适配器没有返回执行结果")
        self._perf_outcome(outcome, prepared, batch=None)
        if outcome.stop == "victory":
            return self._end("victory", "已确认胜利，自动运行已停止")
        if outcome.stop == "lost-focus" and not outcome.executed:
            # 点击前失焦：交给 _retry_on_focus 暂停、等待恢复后重新验证。
            raise SessionStop("lost-focus", outcome.stop_detail)
        if outcome.stop:
            return self.pause(
                outcome.stop,
                outcome.stop_detail,
                action_id=prepared.event["action_id"],
                outcome=outcome,
            )
        if not outcome.executed:
            return self.pause("not-executed", "没有执行点击")
        return self._confirm(prepared, outcome)

    def _execute_batch_once(self, prepared: PreparedPlan) -> dict:
        self._begin_inflight()
        try:
            return self._execute_batch_once_inner(prepared)
        finally:
            self._end_inflight()

    def _execute_batch_once_inner(self, prepared: PreparedPlan) -> dict:
        try:
            self.adapter.apply(
                prepared.actions,
                action_ids=list(prepared.action_ids),
                batch_id=prepared.batch_id,
                proof_id=prepared.event["snapshot_id"],
                marks=prepared.marks,
            )
        except (AdapterError, StepError) as exc:
            self._perf_failed("adapter", exc)
            return self.pause("adapter", f"{type(exc).__name__}: {exc}")
        outcome = self.adapter.last_apply
        self.last_outcome = outcome
        if outcome is None:
            return self.pause("adapter", "适配器没有返回执行结果")
        self._perf_outcome(outcome, prepared, batch=True)
        if outcome.stop == "victory":
            return self._end("victory", "已确认胜利，自动运行已停止")
        if outcome.stop == "lost-focus" and not outcome.executed:
            # 一个都没派发：沿用单步的暂停/恢复逻辑，恢复后重新验证。
            raise SessionStop("lost-focus", outcome.stop_detail)
        if outcome.stop:
            event = self.pause(
                outcome.stop,
                outcome.stop_detail,
                action_id=prepared.action_ids[0],
                outcome=outcome,
                batch=self._batch_event(prepared, outcome),
                recoverable=outcome.stop == "lost-focus" and outcome.executed,
            )
            return event
        if not outcome.executed and not outcome.batch:
            return self.pause("not-executed", "没有执行点击")
        if outcome.batch:
            # 全部动作都因自动展开被跳过时 sent 为 0，但批次仍然完成并更新观察。
            return self._confirm_batch(prepared, outcome)
        return self._confirm(prepared, outcome)

    def _perf_failed(self, stage: str, exc: Exception) -> None:
        """记录适配器异常（只记阶段与异常类型，不记可能含路径的文本）。"""
        if not self.perf.recording:
            return
        self.perf.event("error", stage=stage, error_type=type(exc).__name__)

    def _perf_outcome(
        self, outcome: ApplyOutcome, prepared: PreparedPlan, *, batch: bool
    ) -> None:
        """把一次派发（单步或批次）的耗时、处置与原因写进性能日志。

        阶段 2A：日志序号用 ``_perf_batch_seq``，**不再借用业务 ``_batch_seq``**；
        round / batch / action 之间用业务 ID（``round_id`` / ``batch_id`` / ``action_id``）
        关联，关掉日志或写盘失败都不会改变这些 ID。
        """
        if not self.perf.recording:
            return
        self._perf_batch_seq += 1
        index = self._perf_batch_seq
        batch_id = outcome.batch_id or prepared.batch_id
        round_id = prepared.round_id
        timings = outcome.timings or {}

        def seconds_to_ms(key: str) -> float | None:
            value = timings.get(key)
            return None if value is None else round(float(value) * 1000.0, 3)

        entries = outcome.entries or []
        dispositions: dict[str, int] = {}
        confirmed = 0
        probe_capture = 0.0
        probe_read = 0.0
        probe_fast = 0
        probe_regions: dict[str, int] = {}
        for entry in entries:
            disposition = str(entry.get("disposition") or "unsent")
            dispositions[disposition] = dispositions.get(disposition, 0) + 1
            if disposition == "confirmed":
                confirmed += 1
            probe = entry.get("probe") or {}
            probe_capture += float(probe.get("capture_s") or 0.0) * 1000.0
            probe_read += float(probe.get("read_s") or 0.0) * 1000.0
            # 阶段 2B-4：逐目标探测的分段耗时（互不重叠，合起来等于 total）。
            probe_timings = probe.get("timings") or {}
            region = probe_timings.get("region") or []
            label = (
                f"{int(region[0])}x{int(region[1])}" if len(region) == 2 else None
            )
            if label:
                probe_regions[label] = probe_regions.get(label, 0) + 1
            fast = probe_timings.get("fast")
            if fast:
                probe_fast += 1
            action = entry.get("action") or {}
            self.perf.event(
                "action",
                batch=index,
                batch_id=batch_id,
                round_id=round_id,
                action_id=entry.get("action_id"),
                kind=action.get("kind"),
                tile=action.get("tile_id"),
                disposition=disposition,
                interval_ms=None
                if entry.get("press_interval_s") is None
                else round(float(entry["press_interval_s"]) * 1000.0, 3),
                offset_ms=None
                if entry.get("press_offset_s") is None
                else round(float(entry["press_offset_s"]) * 1000.0, 3),
                probe_ms=probe_timings
                and {
                    key: value
                    for key, value in probe_timings.items()
                    if isinstance(value, (int, float)) and key != "fast"
                }
                or None,
                probe_region=label,
                probe_fast=None if fast is None else 1 if fast else 0,
            )
        if not entries:
            # 单步派发没有逐动作条目：按 outcome 合成一条，口径与批次一致。
            if outcome.confirmed:
                disposition = "confirmed"
            elif outcome.executed:
                disposition = "sent-unconfirmed"
            else:
                disposition = str(outcome.stop or "unsent")
            dispositions[disposition] = 1
            confirmed = 1 if disposition == "confirmed" else 0
            action = outcome.action
            self.perf.event(
                "action",
                batch=index,
                batch_id=batch_id,
                round_id=round_id,
                action_id=outcome.action_id,
                kind=None if action is None else action.kind.value,
                tile=None if action is None else action.tile_id,
                disposition=disposition,
                ms={
                    "confirm": seconds_to_ms("confirm_s"),
                    "feedback_capture": seconds_to_ms("feedback_capture_s"),
                    "feedback_read": seconds_to_ms("feedback_read_s"),
                    "feedback_sleep": seconds_to_ms("feedback_sleep_s"),
                },
            )
        self.perf.event(
            "batch",
            n=index,
            batch_id=batch_id,
            round_id=round_id,
            proof_id=prepared.event.get("snapshot_id"),
            mode="batch" if batch else "single",
            end_reason=timings.get("batch_end") or outcome.stop or "confirmed",
            size=len(outcome.requested),
            sent=outcome.sent if batch else (1 if outcome.executed else 0),
            skipped=outcome.skipped,
            unsent=outcome.unsent,
            confirmed=confirmed,
            dispositions=dispositions,
            stop=outcome.stop or None,
            # 首击链路：计划生成 → GUI → 派发 → 首击（毫秒，同一时钟）。
            latency=latency.chain(outcome.marks) or None,
            marks_missing=latency.missing(outcome.marks) or None,
            ms={
                "verify_capture": seconds_to_ms("verify_capture_s"),
                "verify_recognize": seconds_to_ms("verify_recognize_s"),
                "verify_solve": seconds_to_ms("verify_solve_s"),
                "probe_capture": round(probe_capture, 3),
                "probe_read": round(probe_read, 3),
                "span": None if not outcome.presses or len(outcome.presses) < 2
                else round((outcome.presses[-1] - outcome.presses[0]) * 1000.0, 3),
                "interval_median": None
                if outcome.interval_median_s is None
                else round(float(outcome.interval_median_s) * 1000.0, 3),
                "interval_p95": None
                if outcome.interval_p95_s is None
                else round(float(outcome.interval_p95_s) * 1000.0, 3),
                "tail_confirm": seconds_to_ms("tail_confirm_s"),
                "after_capture": seconds_to_ms("after_capture_s"),
                "after_recognize": seconds_to_ms("after_recognize_s"),
                "confirm": seconds_to_ms("confirm_s"),
            },
            # 阶段 2B-2：执行前与批尾这两帧的识别分项（背景/变化/取样/分类/计数/线索）
            # 与增量判定，分开记，便于判断这两段到底花在哪。
            verify_recognize_ms=outcome.timings.get("verify_recognition") or None,
            verify_incremental=outcome.timings.get("verify_incremental") or None,
            after_recognize_ms=outcome.timings.get("after_recognition") or None,
            after_incremental=outcome.timings.get("after_incremental") or None,
            # 阶段 2B-3：本批提前识别的候选/命中/等待/拒绝原因（不参与该批的点击与否）。
            advance=outcome.timings.get("advance") or None,
            # 阶段 2B-4：本批逐目标探测的区域尺寸、背景快路命中数（细节在 action 事件里）。
            probe_regions=probe_regions or None,
            probe_fast=probe_fast or 0,
        )

        conflict = (outcome.verification or {}).get("conflict")
        if conflict:
            self.perf.event(
                "conflict",
                batch_id=batch_id,
                round_id=round_id,
                stage=conflict.get("stage"),
                retried=conflict.get("retried"),
                hover_moved=conflict.get("hover_moved"),
                tiles=conflict.get("tiles"),
                clues=conflict.get("clues"),
                victory=conflict.get("victory"),
                first_frame=conflict.get("first_frame"),
                retry_frame=conflict.get("retry_frame"),
                sent_actions=conflict.get("sent_actions"),
            )

    def _batch_event(self, prepared: PreparedPlan, outcome: ApplyOutcome) -> dict:
        return {
            "batch_id": outcome.batch_id or prepared.batch_id,
            "proof_id": prepared.event["snapshot_id"],
            "size": len(outcome.entries),
            "sent": outcome.sent,
            "skipped": outcome.skipped,
            "unsent": outcome.unsent,
            "actions": [
                {
                    "action_id": entry.get("action_id"),
                    "action": entry["action"],
                    "disposition": entry.get("disposition"),
                }
                for entry in outcome.entries
            ],
        }

    def _confirm_batch(self, prepared: PreparedPlan, outcome: ApplyOutcome) -> dict:
        auto_opened: list[str] = []
        if outcome.observation_before is not None and outcome.observation_after is not None:
            sent_tiles = {
                entry["action"]["tile_id"] for entry in outcome.entries if entry.get("sent")
            }
            auto_opened = sorted(
                set(outcome.observation_after.get("open_clues", {}))
                - set(outcome.observation_before.open_clues)
                - sent_tiles
            )
        self._snapshot_seq += 1
        event = self._base(
            "batch_confirm",
            snapshot_id=f"snap-{self._snapshot_seq:04d}",
            batch_id=outcome.batch_id or prepared.batch_id,
            proof_id=prepared.event["snapshot_id"],
            action_id=prepared.action_ids[0],
            actions=[
                {
                    "action_id": entry.get("action_id"),
                    "action": entry["action"],
                    "disposition": entry.get("disposition"),
                    "sent": entry.get("sent"),
                    "confirmed": entry.get("confirmed"),
                    "click": entry.get("click"),
                    "press_offset_s": entry.get("press_offset_s"),
                    "press_interval_s": entry.get("press_interval_s"),
                    "probe": entry.get("probe"),
                }
                for entry in outcome.entries
            ],
            sent=outcome.sent,
            skipped=outcome.skipped,
            unsent=outcome.unsent,
            span_s=round(outcome.batch_span_s, 4),
            interval_median_s=outcome.interval_median_s,
            interval_p95_s=outcome.interval_p95_s,
            tail_confirm_s=outcome.tail_confirm_s,
            observation_after=outcome.observation_after,
            new_clues=outcome.new_clues,
            auto_opened=auto_opened,
            verification=outcome.verification,
            checks=outcome.checks,
            feedback=None,
            timings=outcome.timings,
            victory=None if outcome.victory is None else outcome.victory.to_json(),
            evidence=None,
        )
        return self._emit(event)

    def _confirm(self, prepared: PreparedPlan, outcome: ApplyOutcome) -> dict:
        auto_opened: list[str] = []
        if outcome.observation_before is not None and outcome.observation_after is not None:
            auto_opened = sorted(
                set(outcome.observation_after.get("open_clues", {}))
                - set(outcome.observation_before.open_clues)
                - {prepared.plan.tile_id}
            )
        self._snapshot_seq += 1
        event = self._base(
            "confirm",
            snapshot_id=f"snap-{self._snapshot_seq:04d}",
            proof_id=prepared.event["snapshot_id"],
            action_id=prepared.event["action_id"],
            action={
                "kind": prepared.action.kind.value,
                "tile_id": prepared.action.tile_id,
            },
            click=outcome.click,
            confirmed=outcome.confirmed,
            observation_after=outcome.observation_after,
            new_clues=outcome.new_clues,
            auto_opened=auto_opened,
            verification=outcome.verification,
            checks=outcome.checks,
            feedback=None if outcome.feedback is None else outcome.feedback.to_json(),
            victory=None if outcome.victory is None else outcome.victory.to_json(),
            timings=outcome.timings,
            state_before=outcome.state_before,
            state_after=outcome.state_after,
            safety=outcome.safety,
            identity=outcome.identity,
            evidence=None,
        )
        return self._emit(event)

    # -- 暂停与终局 ---------------------------------------------------

    def pause(
        self,
        code: str,
        detail: str,
        *,
        action_id: str | None = None,
        outcome: ApplyOutcome | None = None,
        batch: dict | None = None,
        recoverable: bool = False,
    ) -> dict:
        if self.ended is not None:
            return self.ended
        # 关卡身份核对失败：旧计划一律作废，绝不在切关/退出菜单后继续派发。
        if code in IDENTITY_CODES:
            self.pending = None
        # 暂停/失焦/异常：上一次批尾帧不再代表现场，下一轮必须重新抓帧。
        self._invalidate_carry(f"pause:{code}")
        # 逐格增量缓存同理：暂停恢复后整帧重读，不拿暂停前的读数拼现场。
        self._invalidate_frames(f"pause:{code}")
        self.perf.event(
            "pause",
            code=code,
            batch_id=None if batch is None else batch.get("batch_id"),
            sent=None if batch is None else batch.get("sent"),
            unsent=None if batch is None else batch.get("unsent"),
            executed=None if outcome is None else bool(outcome.executed),
            recoverable=bool(recoverable),
        )
        fields: dict = {"code": code, "detail": detail, "action_id": action_id}
        if outcome is not None:
            fields.update(
                {
                    "click": outcome.click,
                    "confirmed": outcome.confirmed,
                    "observation_after": outcome.observation_after,
                    "verification": outcome.verification,
                    "checks": outcome.checks,
                    "timings": outcome.timings,
                    "state_before": outcome.state_before,
                    "state_after": outcome.state_after,
                    "safety": outcome.safety,
                    "identity": outcome.identity,
                }
            )
        if batch is not None:
            fields["batch"] = batch
        if recoverable:
            fields["recoverable"] = True
        return self._emit(self._base("pause", **fields))

    def _end(self, status: str, detail: str, *, code: str | None = None) -> dict:
        self._invalidate_carry(f"end:{code or status}")
        self._invalidate_frames(f"end:{code or status}")
        event = self._base("end", status=status, code=code or status, detail=detail)
        if status == "victory" and self.adapter.snapshot is not None:
            event["observation_after"] = victory_observation(self.adapter.snapshot)
        # 终局即收尾：把这一局的性能日志落盘并结束本次记录。
        self.end_run(code or status)
        self.ended = self._emit(event)
        return self.ended

    # -- 失焦暂停 -----------------------------------------------------

    def _retry_on_focus(self, action: Callable[[], dict]) -> dict:
        while True:
            try:
                event = action()
            except SessionStop as exc:
                if exc.code == "victory":
                    return self._end("victory", exc.detail)
                if exc.code != "lost-focus":
                    return self.pause(exc.code, exc.detail)
                if getattr(exc, "waited", False):
                    # 后端已经发过 pause 事件并按 focus_wait 等待过，直接终止。
                    return self._end(
                        "lost-focus", f"{exc.detail}；等待恢复失败，停止且未追加输入"
                    )
                self.pause(
                    "lost-focus", f"{exc.detail}；已暂停，等待用户把 Tametsi 切回前台"
                )
                if self._focus_resumes >= self.timings.max_focus_resumes:
                    return self._end("lost-focus", "失焦暂停次数达到上限，停止")
                if not self.backend.wait_focus(self.focus_wait):
                    return self._end(
                        "lost-focus",
                        f"{exc.detail}；等待 {self.focus_wait:.0f}s 未恢复前台，停止且未追加输入",
                    )
                self._focus_resumes += 1
                continue
            self._focus_resumes = 0
            return event


__all__ = ["PreparedPlan", "StepController"]
