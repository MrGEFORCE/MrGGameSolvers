"""Prove reveal and flag actions from public observations with HiGHS feasibility.

两个显式策略（阶段 1）：

- :data:`STRATEGY_COMPLETE`（默认，正式运行）：先传播到不动点，然后**无论传播有没有
  收获**都对残余约束做完整的强制性证明。完整的含义是「同一公开观察下，所有合法雷图
  中取值恒定的未知格都输出」；存在两种取值的格子不输出。不需要猜测，不使用隐藏雷位
  或尚未翻出的数字。
- :data:`STRATEGY_LEGACY`（只作离线对照）：传播只要推出了动作就跳过强制性证明，
  与阶段 0 的线上行为一致。它保留在同一份实现里，避免复制整份求解器做对比。

不可行、超时或证明失败时不输出任何动作（绝不把未证明的格子当成已确定）。
"""

from __future__ import annotations

from collections.abc import Iterable
from math import isfinite
from time import perf_counter

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .model import Action, ActionKind, BoardTopology, Observation, RoundResult, RoundStatus

Constraint = tuple[frozenset[str], int]

#: 完整策略：传播后再证明残余变量的强制取值。
STRATEGY_COMPLETE = "complete"
#: 旧策略：传播有收获就跳过强制性证明（仅离线对照）。
STRATEGY_LEGACY = "legacy"
STRATEGIES = (STRATEGY_COMPLETE, STRATEGY_LEGACY)


class _Stopped(Exception):
    def __init__(self, status: RoundStatus, detail: str) -> None:
        super().__init__(detail)
        self.status = status


def _constraints(topology: BoardTopology, observation: Observation) -> list[Constraint]:
    if not set(topology.tile_ids).issuperset(observation.open_clues.keys() | observation.confirmed_mines):
        raise _Stopped(RoundStatus.INVALID, "观察引用了不存在的格子")
    if observation.open_clues.keys() & observation.confirmed_mines:
        raise _Stopped(RoundStatus.INCONSISTENT, "同一格同时被翻开并确认为雷")
    if not topology.clue_scopes.keys() >= observation.clue_counts.keys():
        raise _Stopped(RoundStatus.INVALID, "观察引用了不存在的线索")

    rows = []
    for tile, count in observation.open_clues.items():
        if count is not None:
            rows.append(_count_constraint(topology.adjacency[tile], count))
    for clue, count in observation.clue_counts.items():
        rows.append(_count_constraint(topology.clue_scopes[clue], count))
    return rows


def _count_constraint(scope: tuple[str, ...], count: int) -> Constraint:
    if type(count) is not int:
        raise _Stopped(RoundStatus.INVALID, "雷数必须是整数")
    return frozenset(scope), count


def _constraint_sources(topology: BoardTopology, observation: Observation) -> list[dict]:
    """阶段 2C：按与 ``constraint_catalog`` 相同的 ID 规则展开原始约束。

    只在 ``explain=True`` 时调用，供单步解释引用；ID 保持 ``adj:<格>`` / ``line:i`` /
    ``color:i`` / ``total``，界面可以直接按同一套 ID 高亮。
    """
    records: list[dict] = []
    for tile, count in observation.open_clues.items():
        if count is None:
            continue
        records.append(
            {
                "id": f"adj:{tile}",
                "kind": "number",
                "scope": tuple(topology.adjacency[tile]),
                "count": int(count),
                "visible": int(count),
                "label": f"adj:{tile}={count}",
            }
        )
    for clue, count in observation.clue_counts.items():
        prefix = clue.split(":", 1)[0]
        kind = {"line": "line", "color": "color", "total": "total"}.get(prefix, "clue")
        records.append(
            {
                "id": clue,
                "kind": kind,
                "scope": tuple(topology.clue_scopes[clue]),
                "count": int(count),
                "visible": int(count),
                "label": f"{clue}={count}",
            }
        )
    return records


def _reduce(
    rows: Iterable[Constraint],
    safe: set[str],
    mines: set[str],
    origins: dict[frozenset[str], list[str]] | None = None,
):
    """扣除已知格后的残余约束。

    ``origins`` 只用于解释记录：把折算后的覆盖集合映射回原始约束 ID（多条合并时全部
    保留）。正常求解不传它，返回类型与旧实现一致。
    """
    reduced: dict[frozenset[str], int] = {}
    merged: dict[frozenset[str], list[str]] = {}
    known = safe | mines
    for scope, count in rows:
        rest = scope - known
        remaining = count - len(scope & mines)
        if not 0 <= remaining <= len(rest):
            raise _Stopped(RoundStatus.INCONSISTENT, "线索雷数与已知格或覆盖范围矛盾")
        if rest and reduced.setdefault(rest, remaining) != remaining:
            raise _Stopped(RoundStatus.INCONSISTENT, "相同覆盖范围的线索给出了不同雷数")
        if rest and origins is not None:
            merged.setdefault(rest, []).extend(origins.get(scope, ()))
    return (reduced, merged) if origins is not None else reduced


def _propagate(
    rows: dict[frozenset[str], int],
    *,
    trace: dict | None = None,
    origins: dict[frozenset[str], list[str]] | None = None,
    raw_scope: dict[str, tuple[str, ...]] | None = None,
    known: set[str] | None = None,
) -> tuple[dict[frozenset[str], int], set[str], set[str]]:
    found_safe: set[str] = set()
    found_mines: set[str] = set()
    rounds = 0
    while rows:
        rounds += 1
        safe: set[str] = set()
        mines: set[str] = set()
        known_before = set(known or ()) | found_safe | found_mines
        for scope, count in rows.items():
            if count == 0:
                assigned = set(scope)
                safe.update(assigned)
                rule = "zero"
            elif count == len(scope):
                assigned = set(scope)
                mines.update(assigned)
                rule = "full"
            else:
                continue
            if trace is not None:
                ids = list(origins.get(scope, ())) if origins else []
                original = (
                    sorted({tile for constraint in ids for tile in raw_scope.get(constraint, ())})
                    if ids and raw_scope
                    else sorted(scope)
                )
                trace["rounds"].append(
                    {
                        "round": rounds,
                        "rule": rule,
                        "constraint_ids": ids,
                        "scope": sorted(scope),
                        "original_scope": original,
                        "count": count,
                        "known_removed": sorted(set(original) & known_before),
                        "assigned": [
                            {"tile_id": tile, "state": "safe" if rule == "zero" else "mine"}
                            for tile in sorted(assigned)
                        ],
                        "why": (
                            "剩余 0，覆盖格全部安全"
                            if rule == "zero"
                            else "剩余等于覆盖数，覆盖格全部是雷"
                        ),
                    }
                )
                for tile in assigned:
                    trace["derivation"].setdefault(tile, len(trace["rounds"]) - 1)
        if not (safe or mines):
            break
        if safe & mines:
            raise _Stopped(RoundStatus.INCONSISTENT, "线索同时要求同一格为安全格及雷格")
        found_safe.update(safe)
        found_mines.update(mines)
        if origins is not None:
            rows, origins = _reduce(rows.items(), safe, mines, origins)
        else:
            rows = _reduce(rows.items(), safe, mines)
    if trace is not None:
        trace["origins"] = dict(origins or {})
    return rows, found_safe, found_mines


class _IntegerModel:
    def __init__(self, tiles: tuple[str, ...], rows: dict[frozenset[str], int], deadline: float):
        index = {tile: offset for offset, tile in enumerate(tiles)}
        self.deadline = deadline
        self.size = len(tiles)
        #: HiGHS 调用次数（性能日志用，不参与推理）。
        self.calls = 0
        constraints = sorted((tuple(sorted(index[tile] for tile in scope)), count) for scope, count in rows.items())
        row_ids = []
        column_ids = []
        for number, (scope, _) in enumerate(constraints):
            row_ids.extend([number] * len(scope))
            column_ids.extend(scope)
        self.matrix = coo_matrix(
            (np.ones(len(row_ids)), (row_ids, column_ids)), shape=(len(rows), self.size)
        ).tocsc()
        self.counts = np.array([count for _, count in constraints], dtype=int)
        self.bounds = Bounds(np.zeros(self.size), np.ones(self.size))
        self.integrality = np.ones(self.size, dtype=int)
        self.constraint = LinearConstraint(self.matrix, self.counts, self.counts)

    def witness(self, objective: np.ndarray, *, maximum_score: int | None = None) -> np.ndarray | None:
        seconds = self.deadline - perf_counter()
        if seconds <= 0:
            raise _Stopped(RoundStatus.TIMEOUT, "本轮证明已超时")
        constraints = [self.constraint]
        if maximum_score is not None:
            constraints.append(LinearConstraint(objective, -np.inf, maximum_score))
        self.calls += 1
        try:
            result = milp(
                objective,
                integrality=self.integrality,
                bounds=self.bounds,
                constraints=constraints,
                # SciPy 1.13.1's HiGHS presolve returned invalid witnesses on real boards.
                options={"time_limit": seconds, "mip_rel_gap": 0.0, "presolve": False},
            )
        except (TypeError, ValueError, RuntimeError) as exc:
            raise _Stopped(RoundStatus.ERROR, f"HiGHS 求解失败：{exc}") from exc
        if result.status == 2:
            return None
        if result.status == 1:
            raise _Stopped(RoundStatus.TIMEOUT, "HiGHS 未在时限内完成证明")
        if result.status != 0 or result.x is None:
            raise _Stopped(RoundStatus.ERROR, f"HiGHS 未给出可验证的结果（状态 {result.status}）")
        rounded = np.rint(result.x)
        if (
            not np.all(np.abs(result.x - rounded) <= 1e-6)
            or not np.all((rounded == 0) | (rounded == 1))
            or not np.array_equal(self.matrix @ rounded, self.counts)
            or (maximum_score is not None and objective @ rounded > maximum_score)
        ):
            raise _Stopped(RoundStatus.ERROR, "HiGHS 的候选解未通过整数约束校验")
        return rounded.astype(np.int8)


def _forced_variables(model: _IntegerModel, baseline: np.ndarray) -> np.ndarray:
    undecided = np.ones(model.size, dtype=bool)
    while undecided.any():
        # Each disagreement lowers the baseline score by one. Infeasibility proves
        # that none of the remaining variables can disagree with the baseline.
        objective = np.zeros(model.size, dtype=np.int64)
        objective[undecided] = 2 * baseline[undecided] - 1
        alternative = model.witness(objective, maximum_score=int(objective @ baseline) - 1)
        if alternative is None:
            break
        undecided &= alternative == baseline
    return undecided


class _Lap:
    """分段计时：每次 :meth:`lap` 记下距上一次调用的毫秒数，各段互不重叠。"""

    def __init__(self) -> None:
        self._last = perf_counter()

    def lap(self, name: str, sink: dict[str, float]) -> None:
        now = perf_counter()
        sink[name] = (now - self._last) * 1000.0
        self._last = now


def _result(
    status: RoundStatus,
    *,
    actions: tuple[Action, ...] = (),
    detail: str = "",
    stages: dict[str, float],
    propagation_actions: int = 0,
    exact_actions: int = 0,
    frontier_tiles: int = 0,
    model_calls: int = 0,
    explain: dict | None = None,
) -> RoundResult:
    return RoundResult(
        status,
        actions,
        detail,
        stages=tuple((name, round(value, 3)) for name, value in stages.items()),
        propagation_actions=propagation_actions,
        exact_actions=exact_actions,
        frontier_tiles=frontier_tiles,
        model_calls=model_calls,
        explain=explain,
    )


def _explanation(
    raw: list[dict],
    trace: dict,
    final_safe: set[str],
    final_mines: set[str],
    model_rows: list[dict] | None,
    variables: list[str],
    exact_cells: list[dict],
    actions: tuple[Action, ...],
) -> dict:
    """阶段 2C：把本轮实际使用的约束、规则与模型行整理成紧凑记录。

    只做数据整理，不重新证明、不读取隐藏答案；``remaining``/``unknown`` 按本轮结束时的
    已确定格折算，原始数与 HUD 读数（这里与绝对数相同）分开保留。
    """
    constraints = []
    for record in raw:
        scope = set(record["scope"])
        known_mines = sorted(scope & final_mines)
        known_safe = sorted(scope & final_safe)
        unknown = sorted(scope - set(known_mines) - set(known_safe))
        constraints.append(
            {
                "id": record["id"],
                "kind": record["kind"],
                "label": record["label"],
                "scope": sorted(scope),
                "original": record["count"],
                "visible": record["visible"],
                "known_mines": known_mines,
                "known_safe": known_safe,
                "unknown": unknown,
                "remaining": record["count"] - len(known_mines),
            }
        )
    return {
        "version": 1,
        "constraints": constraints,
        "propagation": {
            "rounds": trace["rounds"],
            "derivation": dict(trace["derivation"]),
        },
        "model": None
        if model_rows is None
        else {
            "variables": list(variables),
            "rows": model_rows,
            "frontier_tiles": len(variables),
        },
        "exact": exact_cells,
        "actions": [
            {"kind": action.kind.value, "tile_id": action.tile_id} for action in actions
        ],
    }


def solve_round(
    topology: BoardTopology,
    observation: Observation,
    *,
    time_limit: float = 15.0,
    strategy: str = STRATEGY_COMPLETE,
    explain: bool = False,
) -> RoundResult:
    """Return a proven batch, or a status without actions. Time limit is per round.

    ``strategy`` 决定是否在传播有收获后继续证明残余变量；默认完整策略。
    任何异常路径（不可行、超时、HiGHS 失败、整数校验不通过）都不带动作返回。

    ``explain=True`` 只给单步请求使用：在**同一次求解**里顺带记下实际用到的原始约束、
    传播规则、整数模型行与强制变量，写入 ``RoundResult.explain``。默认 ``False`` 时
    不构建任何解释数据，推理路径与计时不变。
    """
    if not isfinite(time_limit) or time_limit < 0:
        return RoundResult(RoundStatus.INVALID, detail="时限必须是非负有限秒数")
    if strategy not in STRATEGIES:
        return RoundResult(RoundStatus.INVALID, detail=f"未知求解策略 {strategy!r}")
    deadline = perf_counter() + time_limit
    stages: dict[str, float] = {}
    lap = _Lap()
    propagation_actions = 0
    exact_actions = 0
    frontier_tiles = 0
    model_calls = 0
    raw: list[dict] | None = None
    trace: dict | None = None
    origins: dict[frozenset[str], list[str]] | None = None
    raw_scope: dict[str, tuple[str, ...]] | None = None
    model_rows: list[dict] | None = None
    model_variables: list[str] = []
    exact_cells: list[dict] = []
    try:
        rows = _constraints(topology, observation)
        lap.lap("constraints", stages)
        if explain:
            raw = _constraint_sources(topology, observation)
            origins = {}
            raw_scope = {record["id"]: record["scope"] for record in raw}
            for record in raw:
                origins.setdefault(frozenset(record["scope"]), []).append(record["id"])
            trace = {"rounds": [], "derivation": {}}
        safe, mines = set(observation.open_clues), set(observation.confirmed_mines)
        unknown = set(topology.tile_ids) - safe - mines
        if origins is not None:
            reduced, origins = _reduce(rows, safe, mines, origins)
        else:
            reduced = _reduce(rows, safe, mines)
        rows, reveal, flag = _propagate(
            reduced,
            trace=trace,
            origins=origins,
            raw_scope=raw_scope,
            known=safe | mines,
        )
        lap.lap("propagate", stages)
        propagation_actions = len(reveal) + len(flag)

        def explained(actions: tuple[Action, ...]) -> dict | None:
            if not explain or raw is None or trace is None:
                return None
            return _explanation(
                raw,
                trace,
                set(observation.open_clues) | reveal,
                set(observation.confirmed_mines) | flag,
                model_rows,
                model_variables,
                exact_cells,
                actions,
            )

        if not unknown:
            actions: tuple[Action, ...] = ()
            return _result(
                RoundStatus.COMPLETE,
                stages=stages,
                propagation_actions=propagation_actions,
                explain=explained(actions),
            )
        if rows:
            # 只有残余约束覆盖的格子才进入整数模型；没有被任何约束覆盖的自由格
            # 不会被某个可行解固定成雷或安全格。
            frontier = set().union(*rows)
            frontier_tiles = len(frontier)
            tiles = tuple(tile for tile in topology.tile_ids if tile in frontier)
            model = _IntegerModel(tiles, rows, deadline)
            if explain:
                final_origins = trace.get("origins") or origins or {}
                model_variables = list(tiles)
                model_rows = [
                    {
                        "constraint_ids": list(final_origins.get(scope, ())),
                        "scope": sorted(scope),
                        "count": count,
                    }
                    for scope, count in rows.items()
                ]
            lap.lap("model_build", stages)
            baseline = model.witness(np.zeros(len(tiles)))
            model_calls = model.calls
            lap.lap("feasibility", stages)
            if baseline is None:
                return _result(
                    RoundStatus.INCONSISTENT,
                    detail="当前线索没有任何一致的雷图",
                    stages=stages,
                    propagation_actions=propagation_actions,
                    frontier_tiles=frontier_tiles,
                    model_calls=model_calls,
                    explain=explained(()),
                )
            if strategy == STRATEGY_COMPLETE or not (reveal or flag):
                # 完整策略：无论传播是否已有收获，都继续证明残余变量。
                forced = _forced_variables(model, baseline)
                model_calls = model.calls
                lap.lap("forced", stages)
                added = 0
                for tile, value, fixed in zip(tiles, baseline, forced):
                    if fixed:
                        # 传播已推出的格子不在残余约束里，这里不会重复计数。
                        (flag if value else reveal).add(tile)
                        added += 1
                        if explain:
                            exact_cells.append(
                                {
                                    "tile_id": tile,
                                    "state": "mine" if value else "safe",
                                }
                            )
                exact_actions = added
        actions = tuple(Action(ActionKind.REVEAL, tile) for tile in topology.tile_ids if tile in reveal)
        actions += tuple(Action(ActionKind.FLAG, tile) for tile in topology.tile_ids if tile in flag)
        if not actions:
            return _result(
                RoundStatus.STALLED,
                detail="当前线索没有可确定的动作",
                stages=stages,
                propagation_actions=propagation_actions,
                exact_actions=exact_actions,
                frontier_tiles=frontier_tiles,
                model_calls=model_calls,
                explain=explained(()),
            )
        return _result(
            RoundStatus.PROGRESS,
            actions=actions,
            stages=stages,
            propagation_actions=propagation_actions,
            exact_actions=exact_actions,
            frontier_tiles=frontier_tiles,
            model_calls=model_calls,
            explain=explained(actions),
        )
    except _Stopped as exc:
        return _result(
            exc.status,
            detail=str(exc),
            stages=stages,
            propagation_actions=propagation_actions,
            exact_actions=0,
            frontier_tiles=frontier_tiles,
            model_calls=model_calls,
            explain=None,
        )
