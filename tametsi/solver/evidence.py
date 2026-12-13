"""逐动作的推理依据：可独立复证的约束目录、传播链与精确求解证明（阶段 6）。

只用公开观察与棋盘拓扑：

- **原始约束**来自 ``Observation``：已翻开格子的数字（``adj:<格子>``）、线索线
  （``line:<索引>``）、颜色组（``color:<索引>``）与全局计数（``total``）。每条约束保留
  可见读数、绝对值、覆盖格、参与代入的已知格与已知雷、折算后仍未知的格和剩余雷数，
  以及可高亮的来源（格子坐标、线索文字位置、侧栏位置）。
- **基础传播**按约束逐轮赋值并记录推导链：每一步写清用到的约束、推出的格子状态，
  以及依赖的前提或前一步推导。
- **精确求解**不依赖求解器的内部状态：从完整约束集出发，取与目标格连通的约束分量，
  反向假设目标格是雷（翻格）或不是雷（插旗），逐条尝试移除约束并复证，超时保留最后
  一组已经复证的约束。

复证入口 :func:`verify_evidence` 会按证据里保存的观察重建约束目录，核对每条引用的
约束与推导，并重新检查「约束集本身有解、加入反向假设后无解」。
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .model import Action, ActionKind, BoardTopology, Observation

EVIDENCE_VERSION = 1
DEFAULT_EVIDENCE_TIME_LIMIT = 2.0

_KIND_BY_PREFIX = {
    "adj": "number",
    "line": "line",
    "color": "color",
    "total": "total",
}


class EvidenceError(RuntimeError):
    """无法为这个动作生成或复证依据（观察与拓扑不足以证明它）。"""


class _Timeout(RuntimeError):
    """复证或最小化超时。"""


@dataclass(frozen=True)
class ConstraintRecord:
    """一条原始约束及其在当前观察下的折算结果。"""

    id: str
    kind: str
    label: str
    visible: int | None
    absolute: int
    scope: tuple[str, ...]
    known_mines: tuple[str, ...]
    known_safe: tuple[str, ...]
    unknown: tuple[str, ...]
    remaining: int
    source: dict

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "visible": self.visible,
            "absolute": self.absolute,
            "scope": list(self.scope),
            "known_mines": list(self.known_mines),
            "known_safe": list(self.known_safe),
            "unknown": list(self.unknown),
            "remaining": self.remaining,
            "source": self.source,
        }


def constraint_catalog(
    topology: BoardTopology,
    observation: Observation,
    *,
    locations: dict | None = None,
    colors: dict | None = None,
    hud: dict | None = None,
) -> list[ConstraintRecord]:
    """把观察展开成原始约束列表（顺序稳定，ID 可直接引用）。

    ``hud`` 是同一帧截图上的界面计数原始读数。线索与全局计数的 ``visible`` 只填这份
    读数：没有原始读数（旧轨迹、离线重放）时留空，绝不用换算后的绝对值冒充。
    """
    tile_points = (locations or {}).get("tiles", {})
    clue_points = (locations or {}).get("clues", {})
    colors = colors or {}
    hud = hud or {}
    open_clues = set(observation.open_clues)
    known_mines = set(observation.confirmed_mines)
    records: list[ConstraintRecord] = []

    def build(
        constraint_id: str,
        kind: str,
        scope: tuple[str, ...],
        visible: int | None,
        absolute: int,
        source: dict,
        label: str,
    ) -> ConstraintRecord:
        in_mines = tuple(tile for tile in scope if tile in known_mines)
        in_safe = tuple(tile for tile in scope if tile in open_clues)
        unknown = tuple(tile for tile in scope if tile not in known_mines and tile not in open_clues)
        return ConstraintRecord(
            id=constraint_id,
            kind=kind,
            label=label,
            visible=visible,
            absolute=absolute,
            scope=tuple(scope),
            known_mines=in_mines,
            known_safe=in_safe,
            unknown=unknown,
            remaining=absolute - len(in_mines),
            source=source,
        )

    for tile_id in topology.tile_ids:
        if tile_id not in observation.open_clues:
            continue
        value = observation.open_clues[tile_id]
        if value is None:
            continue
        source = {"type": "tile", "tile_id": tile_id}
        if tile_id in tile_points:
            source["point"] = list(tile_points[tile_id])
        records.append(
            build(
                f"adj:{tile_id}",
                "number",
                topology.adjacency[tile_id],
                value,
                int(value),
                source,
                f"adj:{tile_id}={value}",
            )
        )

    for clue_id, absolute in observation.clue_counts.items():
        prefix = clue_id.split(":", 1)[0]
        kind = _KIND_BY_PREFIX.get(prefix, "clue")
        source = {"type": kind, "clue_id": clue_id}
        if clue_id in clue_points:
            source["point"] = list(clue_points[clue_id])
        if kind == "color" and clue_id in colors:
            source["color"] = colors[clue_id]
        records.append(
            build(
                clue_id,
                kind,
                topology.clue_scopes[clue_id],
                None if hud.get(clue_id) is None else int(hud[clue_id]),
                int(absolute),
                source,
                f"{clue_id}={absolute}",
            )
        )
    return records


def propagate(
    topology: BoardTopology,
    observation: Observation,
    catalog: list[ConstraintRecord],
) -> tuple[list[dict], dict[str, str], list[dict]]:
    """从公开观察做不动点传播，返回推导链、每格推导 ID 与前提列表。

    规则与求解器一致：一条约束折算后剩 0 雷 → 覆盖范围内所有未知格安全；
    剩雷数等于未知格数 → 全部是雷。
    """
    premises: list[dict] = []
    known_safe = set(observation.open_clues)
    known_mines = set(observation.confirmed_mines)
    for tile_id in sorted(known_safe & known_mines):
        raise EvidenceError(f"格子 {tile_id} 同时被翻开并确认为雷")
    for tile_id in topology.tile_ids:
        if tile_id in known_safe:
            premises.append(
                {"id": f"premise:{tile_id}", "tile_id": tile_id, "state": "safe", "source": "opened"}
            )
        elif tile_id in known_mines:
            premises.append(
                {"id": f"premise:{tile_id}", "tile_id": tile_id, "state": "mine", "source": "confirmed-mine"}
            )

    derivations: dict[str, str] = {}
    steps: list[dict] = []
    while True:
        progressed = False
        for record in catalog:
            rest = [tile for tile in record.scope if tile not in known_safe and tile not in known_mines]
            if not rest:
                continue
            mines_in_scope = [tile for tile in record.scope if tile in known_mines]
            safe_in_scope = [tile for tile in record.scope if tile in known_safe]
            remaining = record.absolute - len(mines_in_scope)
            if remaining == 0:
                state = "safe"
                rule = "constraint-empty"
            elif remaining == len(rest):
                state = "mine"
                rule = "constraint-full"
            else:
                continue
            step_id = f"d{len(steps):03d}"
            depends_on = sorted(
                {derivations.get(tile) or f"premise:{tile}" for tile in mines_in_scope + safe_in_scope}
            )
            if state == "safe":
                why = (
                    f"{record.label} 覆盖 {len(record.scope)} 格，已证实雷 {len(mines_in_scope)} 个，"
                    f"剩 0 雷；范围内 {len(rest)} 个未知格 → 全部安全"
                )
            else:
                why = (
                    f"{record.label} 覆盖 {len(record.scope)} 格，已证实雷 {len(mines_in_scope)} 个，"
                    f"剩 {remaining} 雷；范围内刚好 {len(rest)} 个未知格 → 全部是雷"
                )
            steps.append(
                {
                    "step_id": step_id,
                    "rule": rule,
                    "constraint_ids": [record.id],
                    "assigned": [{"tile_id": tile, "state": state} for tile in rest],
                    "depends_on": depends_on,
                    "why": why,
                }
            )
            for tile in rest:
                (known_safe if state == "safe" else known_mines).add(tile)
                derivations[tile] = step_id
            progressed = True
        if not progressed:
            break
    return steps, derivations, premises


def _chain_for(target_step: str, steps: list[dict]) -> list[dict]:
    """按依赖顺序回溯出目标动作的推导链（只含被引用的步骤）。"""
    by_id = {step["step_id"]: step for step in steps}
    ordered: list[dict] = []
    seen: set[str] = set()

    def visit(step_id: str) -> None:
        if step_id in seen:
            return
        step = by_id.get(step_id)
        if step is None:
            return
        for dependency in step["depends_on"]:
            if not dependency.startswith("premise:"):
                visit(dependency)
        seen.add(step_id)
        ordered.append(step)

    visit(target_step)
    return ordered


def _component(records: list[ConstraintRecord], target: str) -> list[ConstraintRecord]:
    """取与目标格连通的约束分量（共享未知格即连通）。"""
    by_tile: dict[str, list[int]] = {}
    for index, record in enumerate(records):
        for tile in record.unknown:
            by_tile.setdefault(tile, []).append(index)
    seeds = [index for index, record in enumerate(records) if target in record.scope and record.unknown]
    if not seeds:
        return []
    chosen = set(seeds)
    queue = list(seeds)
    while queue:
        index = queue.pop()
        for tile in records[index].unknown:
            for other in by_tile.get(tile, ()):
                if other not in chosen:
                    chosen.add(other)
                    queue.append(other)
    return [records[index] for index in sorted(chosen)]


def _model(
    records: list[ConstraintRecord], observation: Observation
) -> tuple[list[tuple[tuple[str, ...], int]], list[str]] | None:
    """把约束折算成「未知格和 = 剩余雷」的方程组；矛盾时返回 ``None``。"""
    known_mines = set(observation.confirmed_mines)
    known_safe = set(observation.open_clues)
    rows: list[tuple[tuple[str, ...], int]] = []
    for record in records:
        rest = tuple(tile for tile in record.scope if tile not in known_mines and tile not in known_safe)
        remaining = record.absolute - len(set(record.scope) & known_mines)
        if remaining < 0 or remaining > len(rest):
            return None
        if rest:
            rows.append((rest, remaining))
    tiles = sorted({tile for scope, _ in rows for tile in scope})
    return rows, tiles


def _feasible(
    rows: list[tuple[tuple[str, ...], int]],
    tiles: list[str],
    fixed: dict[str, int],
    deadline: float,
) -> bool:
    """在 ``fixed`` 指定的固定值下判定方程组是否有整数解。"""
    variables = [tile for tile in tiles if tile not in fixed]
    remaining_rows: list[tuple[list[str], int]] = []
    for scope, count in rows:
        rest = [tile for tile in scope if tile not in fixed]
        value = count - sum(1 for tile in scope if fixed.get(tile) == 1)
        if value < 0 or value > len(rest):
            return False
        if rest:
            remaining_rows.append((rest, value))
        elif value != 0:
            return False
    if not variables or not remaining_rows:
        return True
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise _Timeout("复证超时")
    index = {tile: offset for offset, tile in enumerate(variables)}
    row_ids: list[int] = []
    column_ids: list[int] = []
    for number, (scope, _count) in enumerate(remaining_rows):
        row_ids.extend([number] * len(scope))
        column_ids.extend(index[tile] for tile in scope)
    matrix = coo_matrix(
        (np.ones(len(row_ids)), (row_ids, column_ids)),
        shape=(len(remaining_rows), len(variables)),
    ).tocsc()
    counts = np.array([count for _, count in remaining_rows], dtype=int)
    try:
        result = milp(
            np.zeros(len(variables)),
            integrality=np.ones(len(variables), dtype=int),
            bounds=Bounds(np.zeros(len(variables)), np.ones(len(variables))),
            constraints=[LinearConstraint(matrix, counts, counts)],
            options={"time_limit": seconds, "mip_rel_gap": 0.0, "presolve": False},
        )
    except (TypeError, ValueError, RuntimeError) as exc:
        raise EvidenceError(f"HiGHS 复证失败：{exc}") from exc
    if result.status == 0:
        return True
    if result.status == 2:
        return False
    if result.status == 1:
        raise _Timeout("复证超时")
    raise EvidenceError(f"HiGHS 未给出可判定的结果（状态 {result.status}）")


def _prove(
    records: list[ConstraintRecord],
    observation: Observation,
    target: str,
    assumed_mine: int,
    deadline: float,
) -> bool:
    model = _model(records, observation)
    if model is None:
        return False
    rows, tiles = model
    if target not in tiles:
        return False
    if not _feasible(rows, tiles, {}, deadline):
        return False
    return not _feasible(rows, tiles, {target: assumed_mine}, deadline)


def exact_evidence(
    topology: BoardTopology,
    observation: Observation,
    action: Action,
    catalog: list[ConstraintRecord],
    *,
    time_limit: float = DEFAULT_EVIDENCE_TIME_LIMIT,
    minimize: bool = True,
) -> dict:
    """反向假设 + 充分约束集；逐条移除并复证，超时保留最后一组已验证的依据。"""
    if time_limit <= 0:
        raise EvidenceError("时限必须是正数")
    deadline = monotonic() + time_limit
    component = _component(catalog, action.tile_id)
    if not component:
        raise EvidenceError(f"目标格 {action.tile_id} 不在任何未定约束里，无法给出精确求解依据")
    assumed_mine = 1 if action.kind.proves_safe else 0
    try:
        if not _prove(component, observation, action.tile_id, assumed_mine, deadline):
            raise EvidenceError(
                f"完整约束集未能复证 {action.kind.value} {action.tile_id}"
                "（约束集无解，或加入反向假设后仍有解）"
            )
    except _Timeout as exc:
        raise EvidenceError(f"复证完整约束集超时：{exc}") from exc

    sufficient = list(component)
    removed = 0
    timeout = False
    if minimize:
        order = sorted(
            range(len(component)),
            key=lambda index: (action.tile_id in component[index].scope, len(component[index].scope)),
        )
        keep = list(component)
        for index in order:
            candidate = component[index]
            if candidate not in keep or len(keep) <= 1:
                continue
            trial = [record for record in keep if record is not candidate]
            try:
                if _prove(trial, observation, action.tile_id, assumed_mine, deadline):
                    keep = trial
                    removed += 1
            except _Timeout:
                timeout = True
                break
        sufficient = keep

    assumption_state = "mine" if assumed_mine else "safe"
    return {
        "target": {"tile_id": action.tile_id, "state": "safe" if assumed_mine else "mine"},
        "assumption": {
            "tile_id": action.tile_id,
            "state": assumption_state,
            "label": (
                f"假设 {action.tile_id} 是雷" if assumed_mine else f"假设 {action.tile_id} 不是雷"
            ),
        },
        "sufficient": [record.to_json() for record in sufficient],
        "component_size": len(component),
        "sufficient_size": len(sufficient),
        "removed": removed,
        "minimized": minimize and not timeout,
        "timeout": timeout,
        "feasible_without_assumption": True,
        "infeasible_with_assumption": True,
        "why": (
            f"{len(sufficient)} 条原始约束本身有解，但加入「{action.tile_id} "
            f"{'是雷' if assumed_mine else '不是雷'}」后无解 → 该假设不成立"
        ),
    }


def _highlight(
    topology: BoardTopology,
    observation: Observation,
    action: Action,
    used: list[ConstraintRecord],
    catalog: list[ConstraintRecord],
    locations: dict | None,
) -> dict:
    tile_points = (locations or {}).get("tiles", {})
    used_ids = {record.id for record in used}
    inference_tiles = sorted({tile for record in used for tile in record.unknown})
    premise_tiles = sorted({tile for record in used for tile in record.known_mines + record.known_safe})
    target = action.tile_id
    covered = []
    for tile in sorted(set(inference_tiles) | set(premise_tiles) | {target}):
        if tile in set(observation.confirmed_mines):
            role = "known-mine"
        elif tile in observation.open_clues:
            role = "known-safe"
        elif tile == target:
            role = "target"
        else:
            role = "unknown"
        entry = {"tile_id": tile, "role": role}
        if tile in tile_points:
            entry["point"] = list(tile_points[tile])
        covered.append(entry)
    used_unknown = set(inference_tiles)
    reference = []
    seen: set[str] = set()
    for record in catalog:
        if record.id in used_ids or not record.unknown:
            continue
        if not used_unknown.intersection(record.scope):
            continue
        for tile in record.scope:
            if tile in seen or tile in used_unknown:
                continue
            seen.add(tile)
            entry = {"tile_id": tile, "role": "reference"}
            if tile in tile_points:
                entry["point"] = list(tile_points[tile])
            reference.append(entry)
    numbers = [
        {
            "constraint_id": record.id,
            "tile_id": record.source.get("tile_id"),
            "value": record.visible,
            **({"point": record.source["point"]} if "point" in record.source else {}),
        }
        for record in used
        if record.kind == "number"
    ]
    clues = [
        {
            "constraint_id": record.id,
            "kind": record.kind,
            "label": record.label,
            **({"point": record.source["point"]} if "point" in record.source else {}),
            **({"color": record.source["color"]} if "color" in record.source else {}),
        }
        for record in used
        if record.kind != "number"
    ]
    target_point = {"tile_id": target}
    if target in tile_points:
        target_point["point"] = list(tile_points[target])
    return {
        "target": target_point,
        "number_tiles": numbers,
        "clues": clues,
        "covered": covered,
        "inference": sorted(used_unknown),
        "premises": premise_tiles,
        "reference": reference,
    }


def build_evidence(
    topology: BoardTopology,
    observation: Observation,
    action: Action,
    *,
    locations: dict | None = None,
    colors: dict | None = None,
    hud: dict | None = None,
    time_limit: float = DEFAULT_EVIDENCE_TIME_LIMIT,
    minimize: bool = True,
) -> dict:
    """为一个动作生成可复证依据（传播链或精确求解证明）。

    ``hud`` 是同一帧截图上的界面计数原始读数；只影响显示字段 ``visible``，不参与推理。
    """
    catalog = constraint_catalog(topology, observation, locations=locations, colors=colors, hud=hud)
    steps, derivations, premises = propagate(topology, observation, catalog)
    by_id = {record.id: record for record in catalog}
    premise_index = {item["id"]: item for item in premises}
    if action.tile_id in derivations:
        mode = "propagation"
        target_step_id = derivations[action.tile_id]
        chain = _chain_for(target_step_id, steps)
        used_ids: list[str] = []
        for step in chain:
            for constraint_id in step["constraint_ids"]:
                if constraint_id not in used_ids:
                    used_ids.append(constraint_id)
        used = [by_id[constraint_id] for constraint_id in used_ids]
        needed_premises = sorted(
            {
                dependency
                for step in chain
                for dependency in step["depends_on"]
                if dependency.startswith("premise:")
            }
        )
        exact = None
        target_state = "safe" if action.kind.proves_safe else "mine"
        propagated_state = next(
            item["state"]
            for step in chain
            if step["step_id"] == target_step_id
            for item in step["assigned"]
            if item["tile_id"] == action.tile_id
        )
        if propagated_state != target_state:
            raise EvidenceError(
                f"{action.kind.value} {action.tile_id} 与传播结论（{propagated_state}）矛盾"
            )
    else:
        mode = "exact"
        chain = []
        needed_premises = []
        exact = exact_evidence(
            topology,
            observation,
            action,
            catalog,
            time_limit=time_limit,
            minimize=minimize,
        )
        used = [
            record
            for record in catalog
            if record.id in {item["id"] for item in exact["sufficient"]}
        ]
        target_state = "safe" if action.kind.proves_safe else "mine"

    return {
        "version": EVIDENCE_VERSION,
        "mode": mode,
        "action": {"kind": action.kind.value, "tile_id": action.tile_id},
        "target_state": target_state,
        "observation": {
            "open_clues": {tile: value for tile, value in sorted(observation.open_clues.items())},
            "clue_counts": {key: value for key, value in sorted(observation.clue_counts.items())},
            "confirmed_mines": sorted(observation.confirmed_mines),
            **(
                {"hud_counts": {key: int(value) for key, value in sorted(hud.items())}}
                if hud
                else {}
            ),
        },
        "constraints": [record.to_json() for record in used],
        "catalog_size": len(catalog),
        "premises": [premise_index[item] for item in needed_premises if item in premise_index],
        "propagation": {
            "target_step_id": derivations.get(action.tile_id),
            "steps_total": len(steps),
            "chain": chain,
        },
        "exact": exact,
        "highlight": _highlight(topology, observation, action, used, catalog, locations),
        "locations": locations or {},
    }


def verify_evidence(evidence: dict, topology: BoardTopology, *, time_limit: float = 5.0) -> dict:
    """按证据里保存的观察独立复证：约束、推导链与精确求解证明。"""
    errors: list[str] = []
    checks: list[str] = []
    if evidence.get("version") != EVIDENCE_VERSION:
        errors.append(f"证据版本 {evidence.get('version')} 不受支持")
    observation_data = evidence.get("observation") or {}
    try:
        observation = Observation(
            observation_data.get("open_clues", {}),
            observation_data.get("clue_counts", {}),
            frozenset(observation_data.get("confirmed_mines", [])),
        )
    except (TypeError, ValueError) as exc:
        return {"ok": False, "errors": [f"观察无法重建：{exc}"], "checks": checks}
    hud_data = observation_data.get("hud_counts") or None
    catalog = {
        record.id: record
        for record in constraint_catalog(topology, observation, hud=hud_data)
    }
    for key, value in (hud_data or {}).items():
        if not isinstance(value, int):
            errors.append(f"HUD 原始读数 {key} 不是整数：{value!r}")
    action_data = evidence.get("action") or {}
    try:
        action = Action(ActionKind(action_data.get("kind")), action_data.get("tile_id"))
    except (TypeError, ValueError):
        errors.append(f"动作无法解析：{action_data}")
        return {"ok": False, "errors": errors, "checks": checks}
    used: list[ConstraintRecord] = []
    for record in evidence.get("constraints") or []:
        constraint_id = record.get("id")
        raw = catalog.get(constraint_id)
        if raw is None:
            errors.append(f"约束 {constraint_id} 无法从保存的观察重建")
            continue
        for field in ("visible", "absolute", "remaining"):
            if record.get(field) != getattr(raw, field):
                errors.append(
                    f"约束 {constraint_id} 的 {field} 为 {record.get(field)!r}，"
                    f"按观察应为 {getattr(raw, field)!r}"
                )
        for field in ("scope", "known_mines", "known_safe", "unknown"):
            if tuple(record.get(field) or ()) != getattr(raw, field):
                errors.append(f"约束 {constraint_id} 的 {field} 与按观察重建的结果不一致")
        used.append(raw)
    if errors:
        return {"ok": False, "errors": errors, "checks": checks}

    expected = "safe" if action.kind.proves_safe else "mine"
    saved_ids = [record.get("id") for record in evidence.get("constraints") or []]
    if evidence.get("target_state") != expected:
        errors.append(
            f"证据的结论为 {evidence.get('target_state')!r}，与动作方向"
            f"（{action.kind.value} → {expected}）不一致"
        )
    mode = evidence.get("mode")
    if mode == "propagation":
        steps, derivations, premises = propagate(topology, observation, list(catalog.values()))
        target_step = (evidence.get("propagation") or {}).get("target_step_id")
        rebuilt_step = derivations.get(action.tile_id)
        if rebuilt_step != target_step:
            errors.append(
                f"传播链的目标步骤为 {target_step!r}，按观察重建为 {rebuilt_step!r}"
            )
        if rebuilt_step is None:
            errors.append(f"{action.tile_id} 不在传播结论里，无法复证该动作")
            return {"ok": False, "errors": errors, "checks": checks}
        chain = (evidence.get("propagation") or {}).get("chain") or []
        chain_ids = [step.get("step_id") for step in chain]
        rebuilt_chain = _chain_for(rebuilt_step, steps)
        expected_chain = [step["step_id"] for step in rebuilt_chain]
        if chain_ids != expected_chain:
            errors.append(f"推导链为 {chain_ids}，按观察重建应为 {expected_chain}")
        rebuilt = {step["step_id"]: step for step in steps}
        for step in chain:
            actual = rebuilt.get(step.get("step_id"))
            if actual is None:
                errors.append(f"推导步骤 {step.get('step_id')} 无法重建")
                continue
            for field in ("rule", "constraint_ids", "assigned", "depends_on"):
                if actual[field] != step.get(field):
                    errors.append(
                        f"推导步骤 {step.get('step_id')} 的 {field} 与重建结果不一致"
                    )
        referenced: list[str] = []
        for step in rebuilt_chain:
            for constraint_id in step["constraint_ids"]:
                if constraint_id not in referenced:
                    referenced.append(constraint_id)
        if saved_ids != referenced:
            errors.append(
                f"证据的 constraints 为 {saved_ids}，按传播链应为 {referenced}"
                "（缺少或多出被引用的约束）"
            )
        conclusion = next(
            (
                item
                for step in rebuilt_chain
                if step["step_id"] == rebuilt_step
                for item in step["assigned"]
                if item["tile_id"] == action.tile_id
            ),
            None,
        )
        if conclusion is None:
            errors.append(f"目标步骤 {rebuilt_step} 没有推出 {action.tile_id}")
        elif conclusion["state"] != expected:
            errors.append(
                f"传播推出的 {action.tile_id} 为 {conclusion['state']}，"
                f"与动作方向 {action.kind.value}（要求 {expected}）矛盾"
            )
        premise_ids = {item["id"] for item in premises}
        for step in rebuilt_chain:
            for dependency in step["depends_on"]:
                if dependency.startswith("premise:"):
                    if dependency not in premise_ids:
                        errors.append(
                            f"推导步骤 {step['step_id']} 引用了不存在的前提 {dependency}"
                        )
                elif dependency not in {item["step_id"] for item in rebuilt_chain}:
                    errors.append(
                        f"推导步骤 {step['step_id']} 引用了不在链上的 {dependency}"
                    )
        saved_premises = [item.get("id") for item in evidence.get("premises") or []]
        needed_premises = sorted(
            {
                dependency
                for step in rebuilt_chain
                for dependency in step["depends_on"]
                if dependency.startswith("premise:")
            }
        )
        if saved_premises != needed_premises:
            errors.append(
                f"证据的前提为 {saved_premises}，按传播链应为 {needed_premises}"
            )
        if not errors:
            checks.append(
                f"传播链 {len(chain)} 步、{len(referenced)} 条约束与观察重建结果一致，"
                f"{action.tile_id} 由传播推出为 {expected}"
            )
    elif mode == "exact":
        exact = evidence.get("exact") or {}
        assumption = exact.get("assumption") or {}
        assumed_mine = 1 if action.kind.proves_safe else 0
        if assumption.get("tile_id") != action.tile_id:
            errors.append("反向假设的格子与动作目标不一致")
        if assumption.get("state") != ("mine" if assumed_mine else "safe"):
            errors.append("反向假设的状态与动作类型不匹配")
        target = exact.get("target") or {}
        if target.get("tile_id") != action.tile_id or target.get("state") != expected:
            errors.append(
                f"精确证明的结论为 {target!r}，与动作方向"
                f"（{action.kind.value} {action.tile_id} → {expected}）不一致"
            )
        sufficient_ids = [item.get("id") for item in exact.get("sufficient") or []]
        if saved_ids != sufficient_ids:
            errors.append(
                f"证据的 constraints 为 {saved_ids}，与充分约束集 {sufficient_ids} 不一致"
            )
        if len(sufficient_ids) != len(set(sufficient_ids)):
            errors.append(f"充分约束集里有重复项：{sufficient_ids}")
        if not sufficient_ids:
            errors.append("充分约束集为空，无法复证")
        deadline = monotonic() + max(0.1, time_limit)
        try:
            if not _prove(used, observation, action.tile_id, assumed_mine, deadline):
                errors.append("保存的充分约束集未能复证该动作")
            else:
                checks.append(
                    f"{len(used)} 条约束本身有解，加入反向假设后无解"
                )
        except (_Timeout, EvidenceError) as exc:
            errors.append(f"复证充分约束集失败：{exc}")
    else:
        errors.append(f"未知的证据模式 {mode!r}")
    return {"ok": not errors, "errors": errors, "checks": checks}


__all__ = [
    "DEFAULT_EVIDENCE_TIME_LIMIT",
    "EVIDENCE_VERSION",
    "ConstraintRecord",
    "EvidenceError",
    "build_evidence",
    "constraint_catalog",
    "exact_evidence",
    "propagate",
    "verify_evidence",
]
