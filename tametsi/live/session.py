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

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from ..pos_det import Puzzle
from ..solver import Action, ActionKind, RoundStatus
from ..solver.evidence import DEFAULT_EVIDENCE_TIME_LIMIT
from ..solver.replay import AdapterError
from .evidence import EvidenceLookupError
from .identity import IDENTITY_CODES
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
        self._batch_seq = 0
        self._focus_resumes = 0
        self._subscribers: list[Callable[[dict], None]] = []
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

        prepared = self.pending
        if prepared is None:
            raise EvidenceLookupError("还没有已准备好的计划；先调用 prepare()")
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

    def clear_stop(self) -> None:
        """解除停止请求；手动恢复时调用。"""
        self._cancel_requested = False

    @property
    def stop_requested(self) -> bool:
        return self._cancel_requested

    def prepare(self, limit: int | None = None) -> dict:
        """生成计划并暂停；不发送任何输入。

        ``limit`` 是本次允许计划的动作上限（连续运行用它给剩余预算封顶）。批次大小
        还受 ``timings.batch_size`` 与本轮证明的候选数量限制。
        """
        if self.ended is not None:
            return self.ended
        return self._retry_on_focus(lambda: self._prepare_once(limit))

    def _prepare_once(self, limit: int | None) -> dict:
        self.pending = None
        self.adapter.observe()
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
        if solution.result.status is RoundStatus.COMPLETE:
            return self._end("board-complete", "求解器认为棋盘已解完，等待胜利画面")
        if solution.result.status is not RoundStatus.PROGRESS or not solution.result.actions:
            return self.pause(
                f"solver-{solution.result.status.value}",
                solution.result.detail or "没有可执行动作",
            )
        size = max(1, int(self.timings.batch_size))
        if limit is not None:
            size = min(size, max(1, int(limit)))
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
        plans = tuple(plans)
        actions = tuple(Action(plan.kind, plan.tile_id) for plan in plans)
        plan_checks = [self.backend.preflight(plan, snapshot)[0] for plan in plans]
        checks_json = [[check.to_json() for check in checks] for checks in plan_checks]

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
        event = self._base(
            "plan",
            snapshot_id=snapshot_id,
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
            timings={
                "capture_s": round(snapshot.capture_s, 4),
                "recognize_s": round(snapshot.analyze_s, 4),
                "solve_s": round(solution.solve_s, 4),
                "batch_size": len(plans),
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
        )
        return self._emit(event)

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

    def _execute_once(self, prepared: PreparedPlan) -> dict:
        try:
            self.adapter.apply(
                (prepared.action,),
                action_ids=[prepared.event["action_id"]],
                proof_id=prepared.event["snapshot_id"],
            )
        except (AdapterError, StepError) as exc:
            return self.pause("adapter", f"{type(exc).__name__}: {exc}")
        outcome = self.adapter.last_apply
        self.last_outcome = outcome
        if outcome is None:
            return self.pause("adapter", "适配器没有返回执行结果")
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
        try:
            self.adapter.apply(
                prepared.actions,
                action_ids=list(prepared.action_ids),
                batch_id=prepared.batch_id,
                proof_id=prepared.event["snapshot_id"],
            )
        except (AdapterError, StepError) as exc:
            return self.pause("adapter", f"{type(exc).__name__}: {exc}")
        outcome = self.adapter.last_apply
        self.last_outcome = outcome
        if outcome is None:
            return self.pause("adapter", "适配器没有返回执行结果")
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
        event = self._base("end", status=status, code=code or status, detail=detail)
        if status == "victory" and self.adapter.snapshot is not None:
            event["observation_after"] = victory_observation(self.adapter.snapshot)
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
