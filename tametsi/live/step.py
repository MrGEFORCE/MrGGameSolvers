"""单步执行：从可信快照求一个动作，预检之后最多发送一次真实点击，再确认并重新求解。

阶段 2 的约定：

- 动作只能来自当前**可信**快照（``status == "ok"``）的 ``solve_round()`` 结果。
- 默认只输出计划；``execute=True`` 时才发一次点击，一次调用只做一个动作。
- 点击前重新读取窗口与目标格，核对 HWND、PID、前台窗口、客户区原点与尺寸、关卡与目标格状态，
  并确认点击点能反投影回目标多边形内部。
- 点击后轮询目标格，等预期状态连续稳定出现；随后整帧重识别，更新 ``Observation`` 并再求解一轮。
- 窗口变化、反馈超时或读数不明时停下并保存前后帧。插旗是切换动作，超时会先重读一次状态。

本模块只在 ``execute=True`` 时改变游戏状态。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Sequence

import numpy as np

from ..pos_det import Puzzle
from ..solver import Action, ActionKind, Observation, RoundResult, RoundStatus, solve_round
from ..solver.offline import topology_from_puzzle
from .calibration import Calibration
from .glyphs import GlyphStore
from .identity import LevelIdentity, check_title_only, probe_frame, title_summary
from .input import InputError, send_click
from .recognize import (
    Recognition,
    RecognitionError,
    TileReading,
    TileState,
    read_tile,
    same_frame_reading,
)
from .report import DEFAULT_OUTPUT_ROOT, AnalysisResult, analyze, write_report
from .theme import DEFAULT_THEME, Theme
from .victory import background_victory, victory_visible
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
    require_press_target,
)

DEFAULT_POLL_INTERVAL = 0.15
DEFAULT_POLL_BUDGET = 5.0
STABLE_READS = 2
DEFAULT_TIME_LIMIT = 15.0

_REVEALABLE = (TileState.UNOPENED, TileState.QUESTION)
#: 已经可以撤销的旗：只有画面可靠识别为旗时才允许右键切换。
_FLAGGED = (TileState.FLAGGED,)
#: 撤销一次旗之后可能出现的状态（取决于实测的右键循环）。
_CLEARED = (TileState.QUESTION, TileState.UNOPENED)


class StepError(RuntimeError):
    """快照不可信、求解没有可执行动作，或预检不通过。

    ``status`` 保留求解器状态（``complete`` / ``stalled`` / ...），``observation``
    保留本轮实际使用的观察，方便连续运行入口据此给出明确的停止原因。
    """

    def __init__(
        self,
        detail: str,
        *,
        status: str | None = None,
        observation: Observation | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.observation = observation


def _polygon_centroid(polygon) -> tuple[float, float]:
    """多边形的面积重心；退化时退回顶点平均值。"""
    area = 0.0
    cx = 0.0
    cy = 0.0
    count = len(polygon)
    for index in range(count):
        x1, y1 = polygon[index]
        x2, y2 = polygon[(index + 1) % count]
        cross = x1 * y2 - x2 * y1
        area += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(area) < 1e-9:
        return (
            sum(point[0] for point in polygon) / count,
            sum(point[1] for point in polygon) / count,
        )
    return (cx / (3.0 * area), cy / (3.0 * area))


def _choose_action(actions: tuple[Action, ...]) -> Action:
    """先清掉挡住已证明安全格的错误旧旗，再翻格，最后才插旗；同类按棋盘顺序。"""
    for kind in (ActionKind.UNFLAG, ActionKind.REVEAL, ActionKind.FLAG):
        same = [action for action in actions if action.kind is kind]
        if same:
            return same[0]
    return actions[0]


def _expected_states(kind: ActionKind) -> tuple[TileState, ...]:
    if kind is ActionKind.UNFLAG:
        return _FLAGGED
    return _REVEALABLE


def _action_allowed(action: Action, reading: TileReading | None) -> bool:
    """动作要求目标格当前处于它真正能作用的状态。

    ``reveal`` / ``flag`` 作用于未翻/问号格；``unflag`` 只作用于可靠识别为旗的格子。
    """
    if reading is None:
        return False
    if action.kind is ActionKind.UNFLAG:
        return reading.state in _FLAGGED
    return reading.state in _REVEALABLE


def _absorbed_observation(
    topology,
    observation: Observation,
    visible_flags,
    time_limit: float,
    confirmed_mines=frozenset(),
    trace: dict | None = None,
    explain: bool = False,
) -> tuple[Observation, RoundResult]:
    """把「求解器证明是雷、且画面上已经插旗」的格子并入 ``confirmed_mines`` 再重解。

    单步命令每次都从画面重建观察，这条规则让上一轮插的旗在下一轮被认作已确认的雷，
    否则求解器会把同一格再判一次插旗。``confirmed_mines`` 传入跨轮累计的结果，
    防止某一帧漏认旗时丢掉已经确认的雷。

    收敛界：每一轮至少把一个可见旗并入 ``confirmed``，而 ``confirmed`` 只增不减且包含于
    ``visible_flags``，所以最多 ``len(visible_flags)`` 轮就会没有新旗可并入（阶段 1 之前
    硬编码 20，棋盘上旗多于 20 面时可能悄悄返回仍含「已插旗」动作的结果）。用尽界仍未
    收敛时返回 ``ERROR`` 而不是伪完整结果，由调用方安全停下。
    """
    confirmed = set(observation.confirmed_mines) | set(confirmed_mines)
    observation = Observation(observation.open_clues, observation.clue_counts, frozenset(confirmed))
    # 自动路径保持旧调用签名（默认不记录解释），只有单步请求才带 explain。
    extra = {"explain": True} if explain else {}
    result = solve_round(topology, observation, time_limit=time_limit, **extra)
    flags = set(visible_flags)
    limit = len(flags) + 1
    passes = 0
    for _ in range(limit):
        if result.status is not RoundStatus.PROGRESS:
            break
        proven_flags = {
            action.tile_id
            for action in result.actions
            if action.kind is ActionKind.FLAG and action.tile_id in flags
        }
        new = proven_flags - confirmed
        if not new:
            break
        confirmed |= new
        passes += 1
        observation = Observation(
            observation.open_clues, observation.clue_counts, frozenset(confirmed)
        )
        extra = {"explain": True} if explain else {}
        result = solve_round(topology, observation, time_limit=time_limit, **extra)
    else:
        # 到界仍在每轮并入新旗：不可能收敛（理论上不会发生），如实报告未完成。
        result = RoundResult(
            RoundStatus.ERROR,
            detail=f"可见旗重证在 {limit} 轮内未收敛，没有输出完整结果",
        )
    if trace is not None:
        trace.update(
            {
                "absorb_passes": passes,
                "absorb_limit": limit,
                "visible_flags": len(flags),
                "confirmed_mines": len(confirmed),
            }
        )
    return observation, result


def _matches(kind: ActionKind, reading: TileReading) -> bool:
    if kind is ActionKind.REVEAL:
        return reading.state is TileState.OPENED
    if kind is ActionKind.UNFLAG:
        return reading.state in _CLEARED
    return reading.state is TileState.FLAGGED


def _observation_summary(observation: Observation) -> dict:
    return {
        "open_clues": {key: value for key, value in sorted(observation.open_clues.items())},
        "clue_counts": {key: value for key, value in sorted(observation.clue_counts.items())},
        "confirmed_mines": sorted(observation.confirmed_mines),
    }


def _round_summary(result: RoundResult) -> dict:
    return {
        "status": result.status.value,
        "detail": result.detail,
        "action_count": len(result.actions),
        "actions": [{"kind": action.kind.value, "tile_id": action.tile_id} for action in result.actions],
    }


def observation_delta(previous: Observation, current: Observation) -> dict:
    """比较两次观察：区分「新增可见信息」和「与已知信息冲突」。

    新增翻格/新增线索是可以重新求解的变化；已确认的读数被改写或丢失则属于矛盾，
    连续运行必须停下来，而不是带着被改写的历史继续点击。
    """
    added_open = {
        key: value for key, value in current.open_clues.items() if key not in previous.open_clues
    }
    removed_open = [key for key in previous.open_clues if key not in current.open_clues]
    changed_open = {
        key: [previous.open_clues[key], current.open_clues[key]]
        for key in previous.open_clues
        if key in current.open_clues and previous.open_clues[key] != current.open_clues[key]
    }
    added_counts = {
        key: value for key, value in current.clue_counts.items() if key not in previous.clue_counts
    }
    removed_counts = [key for key in previous.clue_counts if key not in current.clue_counts]
    changed_counts = {
        key: [previous.clue_counts[key], current.clue_counts[key]]
        for key in previous.clue_counts
        if key in current.clue_counts and previous.clue_counts[key] != current.clue_counts[key]
    }
    consistent = not (removed_open or changed_open or removed_counts or changed_counts)
    changed = bool(
        consistent
        and (added_open or added_counts or set(current.confirmed_mines) ^ set(previous.confirmed_mines))
    )
    return {
        "added_open": added_open,
        "removed_open": removed_open,
        "changed_open": changed_open,
        "added_counts": added_counts,
        "removed_counts": removed_counts,
        "changed_counts": changed_counts,
        "added_mines": sorted(set(current.confirmed_mines) - set(previous.confirmed_mines)),
        "removed_mines": sorted(set(previous.confirmed_mines) - set(current.confirmed_mines)),
        "consistent": consistent,
        "changed": changed,
    }


# ---- 计划 ------------------------------------------------------------------


@dataclass
class StepPlan:
    kind: ActionKind
    tile_id: str
    client_point: tuple[float, float]
    source_point: tuple[float, float]
    polygon: tuple[tuple[float, float], ...]
    screen_point: tuple[int, int] | None
    candidates: tuple[Action, ...]
    round_status: str
    round_detail: str
    observation: dict
    safety: dict | None = None

    def to_json(self) -> dict:
        return {
            "action": {"kind": self.kind.value, "tile_id": self.tile_id},
            "client_point": [round(v, 2) for v in self.client_point],
            "source_point": [round(v, 3) for v in self.source_point],
            "screen_point": list(self.screen_point) if self.screen_point else None,
            "polygon": [[round(x, 2), round(y, 2)] for x, y in self.polygon],
            "candidates": [f"{a.kind.value}:{a.tile_id}" for a in self.candidates],
            "round_status": self.round_status,
            "round_detail": self.round_detail,
            "observation": self.observation,
            "safety": self.safety,
        }


@dataclass(frozen=True)
class PreflightCheck:
    name: str
    ok: bool
    detail: str = ""

    def to_json(self) -> dict:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


@dataclass
class BatchProbe:
    """批内每次派发前的轻量核对：窗口几何 + 一帧裸抓 + 目标格单格读数。

    与点击前的完整验证（整帧重识别 + 重解）不同，这里只确认“这一格此刻还能不能点”：
    窗口没移位、仍在最前、目标格仍是未翻/问号（插旗时不是已有旗）。
    """

    ok: bool
    tile_id: str
    code: str = ""
    detail: str = ""
    reading: TileReading | None = None
    capture_s: float = 0.0
    read_s: float = 0.0
    client_origin: tuple[int, int] | None = None
    #: 这次探测抓到的那一帧裸画面（阶段 2B-3：标雷期间借它做提前识别）。
    #: 不进 ``to_json``：它是像素，不是日志字段，也不该被序列化进事件或历史。
    frame: np.ndarray | None = None
    #: 阶段 2B-4：这次探测的分段耗时（互不重叠，合计等于 ``total``）。
    #: 除了 ``background_fast`` 与 ``region`` 之外都是毫秒数。
    timings: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "ok": self.ok,
            "tile_id": self.tile_id,
            "code": self.code,
            "detail": self.detail,
            "state": None if self.reading is None else self.reading.state.value,
            "value": None if self.reading is None else self.reading.value,
            "capture_s": round(self.capture_s, 4),
            "read_s": round(self.read_s, 4),
            "client_origin": list(self.client_origin) if self.client_origin else None,
            "timings": dict(self.timings) if self.timings else None,
        }


def solve_snapshot(
    puzzle: Puzzle,
    result: AnalysisResult,
    *,
    time_limit: float = DEFAULT_TIME_LIMIT,
    confirmed_mines=frozenset(),
    trace: dict | None = None,
    explain: bool = False,
) -> tuple[Observation, RoundResult]:
    """把一帧可信画面的观察与跨轮已确认雷合并后求解。

    ``trace`` 给出时填入可见旗重证轮数等诊断计数（性能日志用）；``explain=True`` 只在
    单步请求时打开，让本轮求解顺带记录来源（阶段 2C）。
    """
    topology = topology_from_puzzle(puzzle)
    return _absorbed_observation(
        topology,
        result.recognition.observation,
        result.recognition.flags,
        time_limit,
        confirmed_mines,
        trace,
        explain,
    )


def plan_step(
    puzzle: Puzzle,
    result: AnalysisResult,
    *,
    info: WindowInfo | None = None,
    time_limit: float = DEFAULT_TIME_LIMIT,
    confirmed_mines=frozenset(),
    solved: tuple[Observation, RoundResult] | None = None,
) -> StepPlan:
    """从可信快照求解并选出本次唯一的动作。

    ``confirmed_mines`` 是跨轮累计的已确认雷；``solved`` 允许调用方复用刚刚算过的
    观察与求解结果，避免在「点击前重新校验」时把同一帧算两遍。
    """
    observation, round_result = _resolve_solution(
        puzzle, result, time_limit=time_limit, confirmed_mines=confirmed_mines, solved=solved
    )
    usable = _usable_actions(result, round_result)
    if not usable:
        raise StepError(
            "求解给出的动作都已被画面状态满足（格子已翻开或已插旗），没有可执行的新动作",
            status=round_result.status.value,
            observation=observation,
        )
    action = _choose_action(tuple(usable))
    return _plan_for(puzzle, result, action, info, observation, round_result)


def plan_actions(
    puzzle: Puzzle,
    result: AnalysisResult,
    actions: tuple[Action, ...],
    *,
    info: WindowInfo | None = None,
    time_limit: float = DEFAULT_TIME_LIMIT,
    confirmed_mines=frozenset(),
    solved: tuple[Observation, RoundResult] | None = None,
) -> list[StepPlan]:
    """为同一份证明快照里的给定动作逐个生成点击计划。

    批次共享同一个 ``Observation`` 与 ``RoundResult``：调用方只做一次整帧识别与求解，
    这里只负责把每个动作换算成可点击的坐标，并核对它确实在本轮证明的候选里。
    """
    observation, round_result = _resolve_solution(
        puzzle, result, time_limit=time_limit, confirmed_mines=confirmed_mines, solved=solved
    )
    plans: list[StepPlan] = []
    for action in actions:
        proven = _proven_action(action, round_result)
        if proven is None:
            raise StepError(
                f"动作 {action.kind.value} {action.tile_id} 不在本轮求解证明的候选里"
                f"（求解状态 {round_result.status.value}）",
                status=round_result.status.value,
                observation=observation,
            )
        if not _action_allowed(action, result.recognition.tiles.get(action.tile_id)):
            raise StepError(
                f"动作 {action.kind.value} {action.tile_id} 已被画面状态满足，无法派发",
                status=round_result.status.value,
                observation=observation,
            )
        plans.append(_plan_for(puzzle, result, action, info, observation, round_result))
    return plans


def _proven_action(action: Action, round_result: RoundResult) -> Action | None:
    """``unflag`` 由求解器证明的同一格 ``reveal`` 背书，其余动作必须原样出现在证明里。"""
    if action.kind is ActionKind.UNFLAG:
        reveal = Action(ActionKind.REVEAL, action.tile_id)
        return reveal if reveal in round_result.actions else None
    return action if action in round_result.actions else None


def plan_batch(
    puzzle: Puzzle,
    result: AnalysisResult,
    *,
    info: WindowInfo | None = None,
    time_limit: float = DEFAULT_TIME_LIMIT,
    confirmed_mines=frozenset(),
    solved: tuple[Observation, RoundResult] | None = None,
    size: int = 1,
) -> list[StepPlan]:
    """从同一份证明快照里挑出一批动作并生成计划（翻格优先，其次插旗）。

    ``size`` 是批次上限，实际数量还受本轮证明的候选数量限制；``size == 1`` 时
    与 :func:`plan_step` 选出同一个动作。
    """
    observation, round_result = _resolve_solution(
        puzzle, result, time_limit=time_limit, confirmed_mines=confirmed_mines, solved=solved
    )
    usable = _usable_actions(result, round_result)
    if not usable:
        raise StepError(
            "求解给出的动作都已被画面状态满足（格子已翻开或已插旗），没有可执行的新动作",
            status=round_result.status.value,
            observation=observation,
        )
    ordered = [action for action in usable if action.kind is ActionKind.UNFLAG]
    ordered += [action for action in usable if action.kind is ActionKind.REVEAL]
    ordered += [action for action in usable if action.kind is ActionKind.FLAG]
    chosen = tuple(ordered[: max(1, size)])
    if chosen and chosen[0].kind is ActionKind.UNFLAG:
        # 去旗是切换动作：一次最多派发一个物理点击，确认并重建观察后再继续。
        chosen = chosen[:1]
    return plan_actions(
        puzzle,
        result,
        chosen,
        info=info,
        time_limit=time_limit,
        confirmed_mines=confirmed_mines,
        solved=(observation, round_result),
    )


def _resolve_solution(
    puzzle: Puzzle,
    result: AnalysisResult,
    *,
    time_limit: float,
    confirmed_mines,
    solved: tuple[Observation, RoundResult] | None,
) -> tuple[Observation, RoundResult]:
    """校验快照可信并给出（可复用的）观察与求解结果。"""
    recognition = result.recognition
    if not recognition.trusted:
        raise StepError(
            f"当前快照状态 {recognition.status}（待复核 {len(recognition.review)} 项、"
            f"扣下读数 {len(recognition.excluded)} 项），不允许执行动作"
        )
    if solved is not None:
        observation, round_result = solved
    else:
        observation, round_result = _absorbed_observation(
            topology_from_puzzle(puzzle),
            recognition.observation,
            recognition.flags,
            time_limit,
            confirmed_mines,
        )
    if round_result.status is not RoundStatus.PROGRESS or not round_result.actions:
        raise StepError(
            f"求解状态 {round_result.status.value}：{round_result.detail}；没有可执行动作",
            status=round_result.status.value,
            observation=observation,
        )
    return observation, round_result


def _usable_actions(result: AnalysisResult, round_result: RoundResult) -> list[Action]:
    """把求解证明映射成画面此刻真正能派发的动作（阶段 10 含去旗）。

    已证明安全的格子如果画面上是旗，直接左键翻通常无效，于是先计划一次右键
    ``unflag``；去旗确认后重新抓帧、重证，再计划翻格。
    """
    tiles = result.recognition.tiles
    usable: list[Action] = []
    for action in round_result.actions:
        reading = tiles.get(action.tile_id)
        if reading is None:
            continue
        if action.kind is ActionKind.REVEAL and reading.state in _FLAGGED:
            usable.append(Action(ActionKind.UNFLAG, action.tile_id))
            continue
        if _action_allowed(action, reading):
            usable.append(action)
    return usable


def _plan_for(
    puzzle: Puzzle,
    result: AnalysisResult,
    action: Action,
    info: WindowInfo | None,
    observation: Observation,
    round_result: RoundResult,
) -> StepPlan:
    """把一个已证明的动作换算成点击计划。"""
    tile = puzzle.tile_or_none(action.tile_id)
    if tile is None:
        raise StepError(f"求解返回了当前关卡不存在的格子 {action.tile_id}")
    polygon = result.calibration.tile_polygon(tile)
    client_point = _polygon_centroid(polygon)
    source_point = result.calibration.to_source(client_point[0], client_point[1])
    if not puzzle.geometry.contains(tile.id, source_point[0], source_point[1]):
        raise StepError(
            f"点击点 {client_point} 反投影到源坐标 ({source_point[0]:.2f}, {source_point[1]:.2f}) "
            f"不在格子 {tile.id} 的多边形内，标定可能失效"
        )
    screen_point = None
    if info is not None:
        screen_point = (
            int(round(info.client_origin[0] + client_point[0])),
            int(round(info.client_origin[1] + client_point[1])),
        )
    safety = None
    if action.kind is ActionKind.UNFLAG:
        safety = {
            "proven_by": "solver",
            "proven_action": {"kind": "reveal", "tile_id": action.tile_id},
            "round_status": round_result.status.value,
            "detail": (
                f"格子 {action.tile_id} 已由当前公开观察证明安全，"
                "画面上仍有旧旗挡住，先撤销旧旗再重新证明并翻开"
            ),
        }
    return StepPlan(
        kind=action.kind,
        tile_id=action.tile_id,
        client_point=client_point,
        source_point=source_point,
        polygon=tuple(polygon),
        screen_point=screen_point,
        candidates=round_result.actions,
        round_status=round_result.status.value,
        round_detail=round_result.detail,
        observation=_observation_summary(observation),
        safety=safety,
    )


# ---- 预检 ------------------------------------------------------------------


def preflight(
    puzzle: Puzzle,
    result: AnalysisResult,
    info: WindowInfo,
    plan: StepPlan,
    frame: np.ndarray,
    *,
    theme: Theme = DEFAULT_THEME,
    glyphs: GlyphStore | None = None,
    canvas: CanvasGeometry | None = None,
    canvas_size: tuple[int, int] | None = None,
    canvas_offset: tuple[int, int] = (0, 0),
    recognition: Recognition | None = None,
) -> tuple[list[PreflightCheck], WindowInfo | None, TileReading | None]:
    """点击前的全部核对；返回检查项、重新读取的窗口信息和目标格当前读数。

    阶段 13 起按**画布**核对：画布尺寸取自标定（默认 ``result.calibration.client_size``）。
    窗口移动只改变画布原点，这时用当前原点重算 ``plan.screen_point``（画布内坐标与画面
    内容都不变），并把重算写进检查项；客户区小于画布或画布越屏直接判失败。

    阶段 2A：``recognition`` 必须是**这张 ``frame`` 的**识别结果（``AnalysisResult``
    里的那一份）。给出时复用它的背景色与目标格读数，不再对同一帧重做全图
    ``np.unique``；给出别的帧的识别结果则等于用错状态，调用方必须传 ``None``。
    """
    checks, current, geometry = _window_checks(
        puzzle,
        result,
        info,
        canvas=canvas,
        canvas_size=canvas_size,
        canvas_offset=canvas_offset,
    )
    tail, reading = _plan_checks(
        puzzle,
        result,
        plan,
        current,
        geometry,
        frame,
        theme=theme,
        glyphs=glyphs,
        canvas_size=canvas_size,
        canvas_offset=canvas_offset,
        recognition=recognition,
    )
    return checks + tail, current, reading


def preflight_many(
    puzzle: Puzzle,
    result: AnalysisResult,
    info: WindowInfo,
    plans: Sequence[StepPlan],
    frame: np.ndarray,
    *,
    theme: Theme = DEFAULT_THEME,
    glyphs: GlyphStore | None = None,
    canvas: CanvasGeometry | None = None,
    canvas_size: tuple[int, int] | None = None,
    canvas_offset: tuple[int, int] = (0, 0),
    recognition: Recognition | None = None,
) -> list[tuple[list[PreflightCheck], TileReading | None]]:
    """同一帧上一批计划的预检：窗口级核对只做一次，逐目标只补目标格与落点。

    与逐个调用 :func:`preflight` 的结果逐项等价（同一顺序、同样的检查名与文案），
    区别只在于不再对每个目标重复 ``find_window`` / ``foreground_hwnd`` /
    ``canvas_geometry``，也不重复计算全图背景色。不同帧必须分开调用。
    """
    checks, current, geometry = _window_checks(
        puzzle,
        result,
        info,
        canvas=canvas,
        canvas_size=canvas_size,
        canvas_offset=canvas_offset,
    )
    results: list[tuple[list[PreflightCheck], TileReading | None]] = []
    for plan in plans:
        tail, reading = _plan_checks(
            puzzle,
            result,
            plan,
            current,
            geometry,
            frame,
            theme=theme,
            glyphs=glyphs,
            canvas_size=canvas_size,
            canvas_offset=canvas_offset,
            recognition=recognition,
        )
        results.append((list(checks) + tail, reading))
    return results


def _window_checks(
    puzzle: Puzzle,
    result: AnalysisResult,
    info: WindowInfo,
    *,
    canvas: CanvasGeometry | None,
    canvas_size: tuple[int, int] | None,
    canvas_offset: tuple[int, int],
) -> tuple[list[PreflightCheck], WindowInfo | None, CanvasGeometry | None]:
    """与具体目标无关的那部分核对：窗口、进程、画布、前台、标定。"""
    checks: list[PreflightCheck] = []
    current: WindowInfo | None = None
    geometry: CanvasGeometry | None = None
    size = tuple(int(v) for v in (canvas_size or result.calibration.client_size))
    try:
        current = find_window(hwnd=info.hwnd)
    except WindowError as exc:
        checks.append(PreflightCheck("window", False, str(exc)))
    if current is not None:
        checks.append(PreflightCheck("window", True, f"hwnd={current.hwnd} pid={current.pid}"))
        checks.append(
            PreflightCheck("pid", current.pid == info.pid, f"捕获时 {info.pid}，当前 {current.pid}")
        )
        geometry = canvas_geometry(current, size, offset=canvas_offset)
        checks.append(
            PreflightCheck(
                "canvas",
                not geometry.clipped and geometry.on_screen,
                f"客户区 {current.client_size}，画布 {list(size)}@{list(geometry.canvas_origin)}"
                + ("，被裁切" if geometry.clipped else "")
                + ("，越出屏幕" if not geometry.on_screen else ""),
            )
        )
        if canvas is not None and canvas.canvas_origin != geometry.canvas_origin:
            checks.append(
                PreflightCheck(
                    "canvas_moved",
                    True,
                    f"画布原点 {list(canvas.canvas_origin)} → {list(geometry.canvas_origin)}："
                    "窗口移动后按新原点重算屏幕坐标（画布内容不变）",
                )
            )
        if canvas is not None and canvas.client_size != geometry.client_size:
            checks.append(
                PreflightCheck(
                    "canvas_resized",
                    True,
                    f"客户区 {list(canvas.client_size)} → {list(geometry.client_size)}："
                    "画布尺寸不变，抓帧仍是画布子矩形",
                )
            )
        if canvas is not None and canvas.dpi != geometry.dpi:
            checks.append(
                PreflightCheck(
                    "canvas_dpi",
                    canvas.dpi == geometry.dpi,
                    f"DPI {canvas.dpi} → {geometry.dpi}：显示缩放变化需要重新标定",
                )
            )
        foreground = foreground_hwnd()
        checks.append(
            PreflightCheck("foreground", foreground == current.hwnd, f"前台窗口 {foreground}")
        )
        calibration = result.calibration
        checks.append(
            PreflightCheck(
                "calibration",
                calibration.puzzle_id == puzzle.id
                and tuple(calibration.client_size) == size,
                f"{calibration.puzzle_id} {tuple(calibration.client_size)}",
            )
        )
    return checks, current, geometry


def _plan_checks(
    puzzle: Puzzle,
    result: AnalysisResult,
    plan: StepPlan,
    current: WindowInfo | None,
    geometry: CanvasGeometry | None,
    frame: np.ndarray,
    *,
    theme: Theme,
    glyphs: GlyphStore | None,
    canvas_size: tuple[int, int] | None,
    canvas_offset: tuple[int, int],
    recognition: Recognition | None = None,
) -> tuple[list[PreflightCheck], TileReading | None]:
    """与某一个目标相关的核对：目标格读数、落点是否仍在画布内与屏幕换算。"""
    checks: list[PreflightCheck] = []
    size = tuple(int(v) for v in (canvas_size or result.calibration.client_size))
    reading: TileReading | None = None
    if recognition is not None and result.frame is not frame:
        # 识别结果不是这张帧的：宁可重算一遍，也不复用别的帧的读数与背景色。
        recognition = None
    reuse = same_frame_reading(recognition, result.calibration, theme, plan.tile_id)
    try:
        if reuse is not None:
            reading = reuse
        else:
            reading = read_tile(
                puzzle,
                frame,
                result.calibration,
                plan.tile_id,
                theme=theme,
                glyphs=glyphs,
                background=None if recognition is None else recognition.background,
            )
    except RecognitionError as exc:
        checks.append(PreflightCheck("target_state", False, str(exc)))
    if reading is not None:
        expected = _expected_states(plan.kind)
        checks.append(
            PreflightCheck(
                "target_state",
                reading.state in expected,
                f"格子 {plan.tile_id} 当前 {reading.state.value}，动作 {plan.kind.value}",
            )
        )

    if geometry is not None:
        # 窗口移动后按当前画布原点重算屏幕坐标；画布内坐标不变。
        plan.screen_point = geometry.point(plan.client_point[0], plan.client_point[1])

    width = int(size[0])
    height = int(size[1])
    inside_client = (
        0 <= plan.client_point[0] < width and 0 <= plan.client_point[1] < height
    )
    checks.append(
        PreflightCheck(
            "click_point",
            inside_client,
            f"画布像素 ({plan.client_point[0]:.1f}, {plan.client_point[1]:.1f}) / {width}x{height}",
        )
    )
    screen_ok = plan.screen_point is not None
    if screen_ok and current is not None:
        geometry_now = geometry or canvas_geometry(current, size, offset=canvas_offset)
        screen_ok = geometry_now.point(plan.client_point[0], plan.client_point[1]) == plan.screen_point
        checks.append(
            PreflightCheck("screen_point", screen_ok, f"屏幕像素 {plan.screen_point}")
        )
    else:
        checks.append(PreflightCheck("screen_point", False, "缺少窗口位置，无法换算屏幕坐标"))
    return checks, reading


# ---- 点击反馈 --------------------------------------------------------------


@dataclass
class Feedback:
    result: str
    attempts: int
    frame: np.ndarray | None
    reading: TileReading | None
    detail: str = ""
    elapsed: float = 0.0
    interval: float = 0.0
    capture_s: float = 0.0
    read_s: float = 0.0
    sleep_s: float = 0.0

    def to_json(self) -> dict:
        return {
            "result": self.result,
            "attempts": self.attempts,
            "elapsed_s": round(self.elapsed, 3),
            "interval_s": round(self.interval, 4),
            "capture_s": round(self.capture_s, 4),
            "read_s": round(self.read_s, 4),
            "sleep_s": round(self.sleep_s, 4),
            "detail": self.detail,
            "reading": {
                "state": self.reading.state.value,
                "value": self.reading.value,
                "text": self.reading.text,
                "confidence": round(self.reading.confidence, 3),
            }
            if self.reading is not None
            else None,
        }


def await_feedback(
    puzzle: Puzzle,
    info: WindowInfo,
    calibration: Calibration,
    plan: StepPlan,
    *,
    theme: Theme = DEFAULT_THEME,
    glyphs: GlyphStore | None = None,
    interval: float = DEFAULT_POLL_INTERVAL,
    budget: float = DEFAULT_POLL_BUDGET,
    on_pause=None,
    wait_focus=None,
    canvas_size: tuple[int, int] | None = None,
    canvas_offset: tuple[int, int] = (0, 0),
) -> Feedback:
    """轮询目标格，直到预期状态连续 ``STABLE_READS`` 次出现或预算用完。

    轮询内部各段耗时分别累计：等待间隔（``sleep_s``）、抓帧（``capture_s``）、
    单格识别（``read_s``），汇总时只把 ``elapsed`` 计入确认延迟，避免重复累计。

    ``on_pause`` / ``wait_focus`` 由连续运行器传入：失焦时先报告暂停，再等待用户
    把目标窗口切回前台；恢复后继续轮询，等待失败才返回 ``lost-focus``。

    ``canvas_size`` 给出时按画布抓帧：窗口移动/放大不打断轮询，客户区小于画布或画布
    越屏才算 ``window-changed``。
    """
    started = time.monotonic()
    deadline = started + budget
    attempts = 0
    previous: TileReading | None = None
    stable = 0
    last_frame: np.ndarray | None = None
    last_reading: TileReading | None = None
    capture_total = 0.0
    read_total = 0.0
    sleep_total = 0.0
    while time.monotonic() < deadline:
        sleep_started = time.perf_counter()
        time.sleep(interval)
        sleep_total += time.perf_counter() - sleep_started
        attempts += 1
        try:
            current = find_window(hwnd=info.hwnd)
        except WindowError as exc:
            return _feedback(
                "window-changed",
                attempts,
                last_frame,
                last_reading,
                f"窗口消失：{exc}",
                started=started,
            )
        if current.pid != info.pid:
            return _feedback(
                "window-changed",
                attempts,
                last_frame,
                last_reading,
                f"进程已变化：pid {current.pid}",
                started=started,
            )
        if canvas_size is not None:
            geometry = canvas_geometry(current, canvas_size, offset=canvas_offset)
            if geometry.clipped or not geometry.on_screen:
                return _feedback(
                    "window-changed",
                    attempts,
                    last_frame,
                    last_reading,
                    f"画布不可用：客户区 {current.client_size}、画布 {geometry.screen_rect}",
                    started=started,
                )
        elif current.client_size != info.client_size:
            return _feedback(
                "window-changed",
                attempts,
                last_frame,
                last_reading,
                f"窗口或客户区已变化：pid {current.pid}，客户区 {current.client_size}",
                started=started,
            )
        if foreground_hwnd() != info.hwnd:
            detail = "目标窗口不在前台"
            if on_pause is not None:
                on_pause("lost-focus", detail)
            if wait_focus is not None and wait_focus():
                continue
            return _feedback(
                "lost-focus", attempts, last_frame, last_reading, detail, started=started
            )
        capture_started = time.perf_counter()
        try:
            if canvas_size is not None:
                frame = capture_canvas(
                    current, canvas_size, offset=canvas_offset, focus=False, settle=0.0
                )[0]
            else:
                frame = capture_client(info, focus=False, settle=0.0)
        except WindowError as exc:
            return _feedback(
                "window-changed", attempts, last_frame, last_reading, str(exc), started=started
            )
        capture_total += time.perf_counter() - capture_started
        if background_victory(frame, puzzle, calibration) or victory_visible(frame):
            return _feedback("victory", attempts, frame, None, "已检测到胜利画面",
                             capture_total, read_total, sleep_total, interval, started=started)
        read_started = time.perf_counter()
        try:
            reading = read_tile(puzzle, frame, calibration, plan.tile_id, theme=theme, glyphs=glyphs)
        except RecognitionError as exc:
            return _feedback(
                "unclear",
                attempts,
                frame,
                last_reading,
                str(exc),
                capture_total,
                read_total,
                sleep_total,
                interval,
                started=started,
            )
        read_total += time.perf_counter() - read_started
        last_frame, last_reading = frame, reading
        if _matches(plan.kind, reading):
            stable = stable + 1 if reading == previous else 1
            previous = reading
            if stable >= STABLE_READS:
                return _feedback(
                    "confirmed",
                    attempts,
                    frame,
                    reading,
                    "",
                    capture_total,
                    read_total,
                    sleep_total,
                    interval,
                    started=started,
                )
        else:
            previous = None
            stable = 0
    return _feedback(
        "timeout",
        attempts,
        last_frame,
        last_reading,
        f"格子 {plan.tile_id} 在 {budget:.2f}s 内未能稳定确认，最后读数为 "
        + (f"{last_reading.state.value} {last_reading.note}" if last_reading else "缺失"),
        capture_total,
        read_total,
        sleep_total,
        interval,
        started=started,
    )


def _feedback(
    result: str,
    attempts: int,
    frame: np.ndarray | None,
    reading: TileReading | None,
    detail: str = "",
    capture_s: float = 0.0,
    read_s: float = 0.0,
    sleep_s: float = 0.0,
    interval: float = 0.0,
    *,
    started: float | None = None,
) -> Feedback:
    elapsed = 0.0 if started is None else max(0.0, time.monotonic() - started)
    return Feedback(
        result,
        attempts,
        frame,
        reading,
        detail,
        elapsed=elapsed,
        interval=interval,
        capture_s=capture_s,
        read_s=read_s,
        sleep_s=sleep_s,
    )


# ---- 执行 ------------------------------------------------------------------


@dataclass
class StepReport:
    puzzle: Puzzle
    calibration: Calibration
    info: WindowInfo | None = None
    snapshot_before: AnalysisResult | None = None
    snapshot_after: AnalysisResult | None = None
    plan: StepPlan | None = None
    checks: tuple[PreflightCheck, ...] = ()
    mode: str = "preview"
    executed: bool = False
    click: dict | None = None
    feedback: dict | None = None
    confirmed: dict | None = None
    observation_after: dict | None = None
    next_round: dict | None = None
    verification: dict | None = None
    # 阶段 11：绑定身份与最近一次边界核对（标题 + 已翻格数字 + 稳定计数）。
    binding: dict | None = None
    identity: dict | None = None
    stop: str | None = None
    stop_detail: str = ""
    artifacts: dict = field(default_factory=dict)
    out_dir: Path | None = None
    generated_at: str = ""

    @property
    def ok(self) -> bool:
        return self.stop is None

    def to_json(self) -> dict:
        return {
            "version": 1,
            "generated_at": self.generated_at,
            "mode": self.mode,
            "stop": self.stop,
            "stop_detail": self.stop_detail,
            "window": self.info.to_json() if self.info is not None else None,
            "puzzle": {
                "path": self.puzzle.source,
                "id": self.puzzle.id,
                "title": self.puzzle.title,
            },
            "calibration": {
                "client_size": list(self.calibration.client_size),
                "scale": round(self.calibration.scale, 6),
                "offset": [round(v, 6) for v in self.calibration.offset],
                "method": self.calibration.method,
            },
            "snapshot_before": None
            if self.snapshot_before is None
            else {
                "status": self.snapshot_before.status,
                "observation": _observation_summary(self.snapshot_before.recognition.observation),
                "excluded": [item.to_json() for item in self.snapshot_before.recognition.excluded],
            },
            "plan": self.plan.to_json() if self.plan is not None else None,
            "checks": [check.to_json() for check in self.checks],
            "executed": self.executed,
            "click": self.click,
            "feedback": self.feedback,
            "confirmed": self.confirmed,
            "snapshot_after_status": None
            if self.snapshot_after is None
            else self.snapshot_after.status,
            "observation_after": self.observation_after,
            "next_round": self.next_round,
            "verification": self.verification,
            "binding": self.binding,
            "identity": self.identity,
            "artifacts": self.artifacts,
        }


def write_step_report(report: StepReport, out_dir: str | Path | None = None) -> StepReport:
    target = (
        Path(out_dir)
        if out_dir is not None
        else DEFAULT_OUTPUT_ROOT / report.puzzle.id / f"step_{datetime.now():%Y%m%d_%H%M%S}"
    )
    target.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, str] = {}
    if report.snapshot_before is not None:
        artifacts.update(
            {f"before_{key}": value for key, value in write_report(report.snapshot_before, target / "before").items()}
        )
    if report.snapshot_after is not None:
        artifacts.update(
            {f"after_{key}": value for key, value in write_report(report.snapshot_after, target / "after").items()}
        )
    step_path = target / "step.json"
    report.out_dir = target
    report.artifacts = artifacts
    report.artifacts["step"] = str(step_path)
    step_path.write_text(
        json.dumps(report.to_json(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def _best_effort_snapshot(
    puzzle: Puzzle,
    info: WindowInfo,
    calibration: Calibration,
    *,
    theme: Theme,
    glyphs: GlyphStore | None,
    count_cache=None,
) -> AnalysisResult | None:
    """停止时再抓一帧，作为“后帧”留档；失败则返回 ``None``。"""
    try:
        frame = capture_canvas(info, calibration.client_size, focus=False, settle=0.0)[0]
        return analyze(
            puzzle,
            frame,
            info=info,
            calibration=calibration,
            theme=theme,
            glyphs=glyphs,
            frame_source="window",
            count_cache=count_cache,
        )
    except (WindowError, RecognitionError):
        return None


def execute_step(
    puzzle: Puzzle,
    *,
    info: WindowInfo,
    calibration: Calibration,
    glyphs: GlyphStore | None = None,
    theme: Theme = DEFAULT_THEME,
    execute: bool = False,
    time_limit: float = DEFAULT_TIME_LIMIT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    poll_budget: float = DEFAULT_POLL_BUDGET,
    hold: float = 0.04,
    locate_settle: float = 0.02,
    after_settle: float = 0.15,
    count_cache=None,
    out_dir: str | Path | None = None,
    title_probe=None,
    identity=None,
) -> StepReport:
    """抓一帧 → 计划 → （可选）一次点击 → 确认 → 新快照与下一轮计划。"""
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    canvas_size = (int(calibration.client_size[0]), int(calibration.client_size[1]))
    report = StepReport(
        puzzle=puzzle,
        calibration=calibration,
        info=info,
        mode="execute" if execute else "preview",
        generated_at=generated_at,
    )
    try:
        before, geometry = capture_canvas(info, canvas_size)
    except WindowError as exc:
        report.stop = "window"
        report.stop_detail = f"抓取失败：{exc}"
        return write_step_report(report, out_dir)
    try:
        info = find_window(hwnd=info.hwnd)
    except WindowError as exc:
        report.stop = "window"
        report.stop_detail = f"抓取后窗口消失：{exc}"
        return write_step_report(report, out_dir)
    if (
        info.client_origin != geometry.client_origin
        or info.client_size != geometry.client_size
    ):
        report.stop = "window-changed"
        report.stop_detail = (
            f"抓取期间窗口几何变化：画布原点 {geometry.client_origin} / 客户区 "
            f"{geometry.client_size}，当前 {info.client_origin} / {info.client_size}"
        )
        return write_step_report(report, out_dir)
    report.info = info
    report.verification = {"canvas": geometry.to_json()}
    snapshot = analyze(
        puzzle,
        before,
        info=info,
        calibration=calibration,
        theme=theme,
        glyphs=glyphs,
        frame_source="window",
        count_cache=count_cache,
    )
    report.snapshot_before = snapshot
    # 阶段 11：先核对标题；标题可靠读出其他关卡时，预览与执行都直接停下。
    title = None
    if title_probe is not None:
        probe = probe_frame(title_probe, before)
        title = title_summary(probe, puzzle.id)
        report.binding = {
            "title": title,
            "puzzle": {"id": puzzle.id, "title": puzzle.title},
        }
        if title["conflict"]:
            report.identity = {
                "ok": False,
                "code": "title-conflict",
                "detail": (
                    f"画面标题更像「{title['top_label']}」（{title['top_id']}），"
                    f"与所选「{puzzle.title} [{puzzle.id}]」不一致；未发送任何输入"
                ),
                "title": title,
            }
            report.stop = "title-conflict"
            report.stop_detail = report.identity["detail"]
            return write_step_report(report, out_dir)
    if not snapshot.recognition.trusted:
        report.stop = "untrusted-snapshot"
        report.stop_detail = (
            f"当前帧状态 {snapshot.status}：待复核 {len(snapshot.recognition.review)} 项，"
            f"扣下读数 {len(snapshot.recognition.excluded)} 项；不执行任何动作"
        )
        return write_step_report(report, out_dir)
    if identity is None:
        # 阶段 12/13：没有标题探针时也要从可信帧建立**结构基线**（线索读数、已翻格与
        # 已翻格数字都是关卡常量/公开结构），并与 ``run/session`` 走同一套核对。
        identity = LevelIdentity.from_snapshot(
            puzzle, snapshot, title_confirmed=bool(title is not None and title.get("match"))
        )
        if report.binding is not None:
            report.binding["identity"] = {
                "puzzle_id": identity.puzzle_id,
                "title_confirmed": identity.title_confirmed,
                "clue_values": len(identity.clue_values),
                "opened_ids": len(identity.opened_ids),
                "opened_values": len(identity.opened_values),
            }
        if not (identity.clue_values or identity.opened_ids):
            report.identity = {
                "ok": False,
                "code": "identity-unverifiable",
                "detail": (
                    "这一帧既无线索读数也无已翻格，无法建立结构基线来核对关卡身份；"
                    "未发送任何输入"
                ),
                "title": title,
            }
            report.stop = "identity-unverifiable"
            report.stop_detail = report.identity["detail"]
            return write_step_report(report, out_dir)
    report.identity = (
        None
        if identity is None
        else {
            "ok": True,
            "code": None,
            "detail": "绑定帧建立身份基线"
            + ("（标题已确认）" if identity.title_confirmed else "（结构核对，标题未确认）"),
            "title": title,
        }
    )

    try:
        plan = plan_step(puzzle, snapshot, info=info, time_limit=time_limit)
    except StepError as exc:
        report.stop = "solver"
        report.stop_detail = str(exc)
        return write_step_report(report, out_dir)
    report.plan = plan

    verified_snapshot = snapshot
    if execute:
        try:
            fresh = capture_canvas(info, canvas_size, focus=False, settle=0.0)[0]
        except WindowError as exc:
            report.stop = "window-changed"
            report.stop_detail = f"点击前重新抓取失败：{exc}"
            return write_step_report(report, out_dir)
        # 阶段 3 修正：点击前不只核对目标格，而是用最新帧重新做整帧识别，
        # 缺提示区、换关或画面待复核都在这里停下，绝不带着旧计划点击。
        try:
            fresh_snapshot = analyze(
                puzzle,
                fresh,
                info=info,
                calibration=calibration,
                theme=theme,
                glyphs=glyphs,
                frame_source="window",
                count_cache=count_cache,
            )
        except RecognitionError as exc:
            report.stop = "verify-untrusted"
            report.stop_detail = f"点击前最新帧无法识别：{exc}；未执行点击"
            return write_step_report(report, out_dir)
        report.verification.update(
            {
                "status": fresh_snapshot.status,
                "trusted": fresh_snapshot.recognition.trusted,
                "replanned": False,
            }
        )
        if not fresh_snapshot.recognition.trusted:
            report.stop = "verify-untrusted"
            report.stop_detail = (
                f"点击前最新整帧状态 {fresh_snapshot.status}："
                f"待复核 {len(fresh_snapshot.recognition.review)} 项，"
                f"扣下读数 {len(fresh_snapshot.recognition.excluded)} 项；未执行点击"
            )
            return write_step_report(report, out_dir)
        # 阶段 11：点击前的新帧同样要核对关卡身份（标题 + 已翻格数字 + 稳定计数）。
        if identity is not None or title_probe is not None:
            probe = probe_frame(title_probe, fresh)
            checked = (
                identity.check(fresh_snapshot, title_probe=probe)
                if identity is not None
                else check_title_only(puzzle.id, puzzle.title, probe)
            )
            if checked is not None:
                report.identity = checked
                if not checked["ok"]:
                    report.stop = checked["code"]
                    report.stop_detail = checked["detail"]
                    # 保留触发冲突的那张画面，供事后核对。
                    report.snapshot_after = fresh_snapshot
                    return write_step_report(report, out_dir)
        delta = observation_delta(
            snapshot.recognition.observation, fresh_snapshot.recognition.observation
        )
        report.verification["delta"] = delta
        if not delta["consistent"]:
            report.stop = "inconsistent"
            report.stop_detail = (
                "点击前最新帧改写了已确认的观察（已翻格或线索计数），"
                "无法证明原计划仍然成立；未执行点击"
            )
            return write_step_report(report, out_dir)
        if delta["changed"]:
            # 可见信息有新增：用最新观察重新求解，再决定动作。
            try:
                plan = plan_step(
                    puzzle,
                    fresh_snapshot,
                    info=info,
                    time_limit=time_limit,
                )
            except StepError as exc:
                report.stop = "solver"
                report.stop_detail = f"点击前观察已变化，重新求解后停止：{exc}"
                return write_step_report(report, out_dir)
            report.plan = plan
            report.verification["replanned"] = True
            report.verification["replanned_tile_id"] = plan.tile_id
        verified_snapshot = fresh_snapshot
    else:
        fresh = before
    checks, _current, _reading = preflight(
        puzzle,
        verified_snapshot,
        info,
        plan,
        fresh,
        theme=theme,
        glyphs=glyphs,
        canvas=geometry,
        canvas_size=canvas_size,
        recognition=(
            verified_snapshot.recognition if verified_snapshot.frame is fresh else None
        ),
    )
    report.checks = tuple(checks)
    if not all(check.ok for check in checks):
        report.stop = "preflight"
        report.stop_detail = "; ".join(
            f"{check.name}: {check.detail}" for check in checks if not check.ok
        )
        return write_step_report(report, out_dir)
    if not execute:
        report.stop_detail = "预览模式：只输出计划与预检结果，未发送点击（加 --execute 才执行一次真实动作）"
        return write_step_report(report, out_dir)

    button = "left" if plan.kind is ActionKind.REVEAL else "right"

    def _press_guard() -> None:
        """按下前最后一道核对（阶段 14）：前台、几何、落点接收窗口与目标画布坐标。

        预检之后窗口如果又移动，旧屏幕点会漂到别的画布坐标；``expect_canvas`` 让这种
        “仍在同一 HWND 内”的漂移也被拒绝，不发送任何按键。
        """
        target = plan.screen_point
        if target is None:
            raise PressTargetError("window-changed", "计划缺少屏幕坐标", {"ok": False})
        result = require_press_target(
            info,
            target[0],
            target[1],
            canvas_size=canvas_size,
            canvas_offset=(0, 0),
            expect_canvas=plan.client_point,
        )
        report.verification["press_target"] = result

    try:
        actual = send_click(
            plan.screen_point[0],
            plan.screen_point[1],
            button=button,
            hold=hold,
            settle=locate_settle,
            guard=_press_guard,
        )
    except PressTargetError as exc:
        report.stop = "window-changed"
        report.stop_detail = f"按下前落点核对失败：{exc.detail}"
        report.verification["press_target"] = exc.info
        return write_step_report(report, out_dir)
    except InputError as exc:
        report.stop = "input"
        report.stop_detail = f"点击失败：{exc}"
        return write_step_report(report, out_dir)
    report.executed = True
    report.click = {
        "kind": plan.kind.value,
        "tile_id": plan.tile_id,
        "button": button,
        "screen_point": list(actual),
        "client_point": [round(v, 2) for v in plan.client_point],
    }

    feedback = await_feedback(
        puzzle,
        info,
        calibration,
        plan,
        theme=theme,
        glyphs=glyphs,
        interval=poll_interval,
        budget=poll_budget,
    )
    if feedback.result == "timeout" and feedback.frame is not None:
        # 插旗是切换动作：超时后先重读一次，可能是反馈来得晚。
        time.sleep(0.4)
        try:
            late_frame = capture_canvas(info, canvas_size, focus=False, settle=0.0)[0]
            late_reading = read_tile(
                puzzle, late_frame, calibration, plan.tile_id, theme=theme, glyphs=glyphs
            )
        except (WindowError, RecognitionError):
            late_frame, late_reading = None, None
        if late_frame is not None and late_reading is not None and _matches(plan.kind, late_reading):
            feedback = Feedback(
                "confirmed",
                feedback.attempts + 1,
                late_frame,
                late_reading,
                "超时后重读确认",
                feedback.elapsed,
            )
        else:
            detail = feedback.detail
            if late_reading is not None:
                detail += f"；重读后仍是 {late_reading.state.value}"
            if feedback.frame.shape == before.shape and np.array_equal(feedback.frame, before):
                detail += "；画面与点击前完全相同（没有收到任何反馈）"
            feedback.detail = detail
    report.feedback = feedback.to_json()
    if feedback.result != "confirmed" or feedback.frame is None or feedback.reading is None:
        report.stop = feedback.result if feedback.result != "confirmed" else "unclear"
        report.stop_detail = feedback.detail
        # 已经发过点击：再抓一帧留作前后对照，便于定位。
        report.snapshot_after = _best_effort_snapshot(
            puzzle, info, calibration, theme=theme, glyphs=glyphs, count_cache=count_cache
        )
        return write_step_report(report, out_dir)

    try:
        after = capture_canvas(info, canvas_size, focus=False, settle=after_settle)[0]
    except WindowError as exc:
        report.stop = "window-changed"
        report.stop_detail = f"确认后重新抓取失败：{exc}"
        return write_step_report(report, out_dir)
    snapshot_after = analyze(
        puzzle,
        after,
        info=info,
        calibration=calibration,
        theme=theme,
        glyphs=glyphs,
        frame_source="window",
        count_cache=count_cache,
    )
    report.snapshot_after = snapshot_after
    confirmed = snapshot_after.recognition.tiles.get(plan.tile_id)
    if confirmed is None or not _matches(plan.kind, confirmed):
        # 整帧里目标格可能被动画/遮挡影响；目标格单独轮询已经稳定确认过，以它为准。
        if feedback.reading is not None and _matches(plan.kind, feedback.reading):
            confirmed = feedback.reading
        else:
            report.stop = "unclear-reading"
            report.stop_detail = (
                f"点击后整帧重识别里格子 {plan.tile_id} 是 "
                f"{confirmed.state.value if confirmed else '缺失'}，与预期不符"
            )
            return write_step_report(report, out_dir)
    report.confirmed = {"tile_id": plan.tile_id, **confirmed.to_json()}

    # 阶段 3 修正：目标格已确认、但整帧待复核时，记录已经发生的动作并暂停，
    # 不用一帧不可信的读数推进下一轮。
    if not snapshot_after.recognition.trusted:
        report.stop = "after-review"
        report.stop_detail = (
            f"点击已执行且目标格 {plan.tile_id} 已确认，但点击后整帧状态是 "
            f"{snapshot_after.status}（待复核 {len(snapshot_after.recognition.review)} 项，"
            f"扣下读数 {len(snapshot_after.recognition.excluded)} 项）；暂停，等待人工确认"
        )
        return write_step_report(report, out_dir)

    observation = snapshot_after.recognition.observation
    if plan.kind is ActionKind.FLAG:
        # 已由求解器证明、且画面确认插旗，才进入 confirmed_mines。
        observation = Observation(
            observation.open_clues, observation.clue_counts, observation.confirmed_mines | {plan.tile_id}
        )
    try:
        observation, next_round = _absorbed_observation(
            topology_from_puzzle(puzzle),
            observation,
            snapshot_after.recognition.flags,
            time_limit,
        )
        report.observation_after = _observation_summary(observation)
        report.next_round = _round_summary(next_round)
        report.next_round["snapshot_status"] = snapshot_after.status
    except Exception as exc:  # pragma: no cover - 求解器内部错误只影响“下一轮”
        report.observation_after = _observation_summary(observation)
        report.next_round = {"status": "error", "detail": str(exc), "actions": []}
    return write_step_report(report, out_dir)


__all__ = [
    "BatchProbe",
    "DEFAULT_POLL_BUDGET",
    "DEFAULT_POLL_INTERVAL",
    "DEFAULT_TIME_LIMIT",
    "Feedback",
    "PreflightCheck",
    "StepError",
    "StepPlan",
    "StepReport",
    "await_feedback",
    "execute_step",
    "observation_delta",
    "plan_actions",
    "plan_batch",
    "plan_step",
    "preflight",
    "preflight_many",
    "solve_snapshot",
    "write_step_report",
]
