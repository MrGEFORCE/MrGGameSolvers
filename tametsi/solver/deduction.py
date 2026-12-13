"""Prove reveal and flag actions from public observations with HiGHS feasibility."""

from __future__ import annotations

from collections.abc import Iterable
from math import isfinite
from time import monotonic

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .model import Action, ActionKind, BoardTopology, Observation, RoundResult, RoundStatus

Constraint = tuple[frozenset[str], int]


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


def _reduce(
    rows: Iterable[Constraint], safe: set[str], mines: set[str]
) -> dict[frozenset[str], int]:
    reduced: dict[frozenset[str], int] = {}
    known = safe | mines
    for scope, count in rows:
        rest = scope - known
        remaining = count - len(scope & mines)
        if not 0 <= remaining <= len(rest):
            raise _Stopped(RoundStatus.INCONSISTENT, "线索雷数与已知格或覆盖范围矛盾")
        if rest and reduced.setdefault(rest, remaining) != remaining:
            raise _Stopped(RoundStatus.INCONSISTENT, "相同覆盖范围的线索给出了不同雷数")
    return reduced


def _propagate(
    rows: dict[frozenset[str], int],
) -> tuple[dict[frozenset[str], int], set[str], set[str]]:
    found_safe: set[str] = set()
    found_mines: set[str] = set()
    while rows:
        safe: set[str] = set()
        mines: set[str] = set()
        for scope, count in rows.items():
            if count == 0:
                safe.update(scope)
            elif count == len(scope):
                mines.update(scope)
        if not (safe or mines):
            break
        if safe & mines:
            raise _Stopped(RoundStatus.INCONSISTENT, "线索同时要求同一格为安全格及雷格")
        found_safe.update(safe)
        found_mines.update(mines)
        rows = _reduce(rows.items(), safe, mines)
    return rows, found_safe, found_mines


class _IntegerModel:
    def __init__(self, tiles: tuple[str, ...], rows: dict[frozenset[str], int], deadline: float):
        index = {tile: offset for offset, tile in enumerate(tiles)}
        self.deadline = deadline
        self.size = len(tiles)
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
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise _Stopped(RoundStatus.TIMEOUT, "本轮证明已超时")
        constraints = [self.constraint]
        if maximum_score is not None:
            constraints.append(LinearConstraint(objective, -np.inf, maximum_score))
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


def solve_round(
    topology: BoardTopology, observation: Observation, *, time_limit: float = 15.0
) -> RoundResult:
    """Return a proven batch, or a status without actions. Time limit is per round."""
    if not isfinite(time_limit) or time_limit < 0:
        return RoundResult(RoundStatus.INVALID, detail="时限必须是非负有限秒数")
    deadline = monotonic() + time_limit
    try:
        rows = _constraints(topology, observation)
        safe, mines = set(observation.open_clues), set(observation.confirmed_mines)
        unknown = set(topology.tile_ids) - safe - mines
        rows, reveal, flag = _propagate(_reduce(rows, safe, mines))
        if not unknown:
            return RoundResult(RoundStatus.COMPLETE)
        if rows:
            frontier = set().union(*rows)
            tiles = tuple(tile for tile in topology.tile_ids if tile in frontier)
            model = _IntegerModel(tiles, rows, deadline)
            baseline = model.witness(np.zeros(len(tiles)))
            if baseline is None:
                return RoundResult(RoundStatus.INCONSISTENT, detail="当前线索没有任何一致的雷图")
            if not (reveal or flag):
                forced = _forced_variables(model, baseline)
                for tile, value, fixed in zip(tiles, baseline, forced):
                    if fixed:
                        (flag if value else reveal).add(tile)
        actions = tuple(Action(ActionKind.REVEAL, tile) for tile in topology.tile_ids if tile in reveal)
        actions += tuple(Action(ActionKind.FLAG, tile) for tile in topology.tile_ids if tile in flag)
        if not actions:
            return RoundResult(RoundStatus.STALLED, detail="当前线索没有可确定的动作")
        return RoundResult(RoundStatus.PROGRESS, actions)
    except _Stopped as exc:
        return RoundResult(exc.status, detail=str(exc))
