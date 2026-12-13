"""把求解层的逐动作依据接到轨迹与暂停计划上（阶段 6）。

求解层 :mod:`tametsi.solver.evidence` 只认 ``BoardTopology`` / ``Observation`` /
``Action``；本模块负责把它们从已有产物里取出来，并补上 GUI 需要的点位：

- **轨迹**（``run`` 的 ``trajectory.json``）：每个 ``step`` 都保存了点击前冻结的
  ``observation_before``、``action``、``action_id`` 与 ``batch_id``/``proof_id``。
- **暂停计划**（``session`` 的 ``session.json``）：``plan`` 事件里保存了同一份冻结观察，
  批次计划把每个动作的 ``action_id`` 放在 ``batch.actions`` 里。

点位由 ``.puz`` 的源坐标经标定换算成客户区像素：格子用中心，线索线用
``line.text_location``，颜色计数与全局计数用标定里的读取框中心。旧轨迹只存了
``scale/offset``，因此可以用 :func:`calibration_from_json` 重建；缺标定时点位留空，
其余字段照常输出（旧轨迹缺少的画面读数一律留空，不做推测）。
"""

from __future__ import annotations

import json
from pathlib import Path

from ..pos_det import Puzzle
from ..solver.evidence import (
    DEFAULT_EVIDENCE_TIME_LIMIT,
    EvidenceError,
    build_evidence,
    verify_evidence,
)
from ..solver.model import Action, ActionKind, Observation
from ..solver.offline import topology_from_puzzle
from .calibration import Calibration, load_calibration

REPORT_VERSION = 1


class EvidenceLookupError(ValueError):
    """轨迹或会话里找不到符合条件的动作。"""


# ---- 点位 ------------------------------------------------------------------


def clue_colors(puzzle: Puzzle) -> dict[str, str]:
    """``color:<索引>`` → ``.puz`` 里的颜色串，供 GUI 上色。"""
    return {f"color:{index}": group.color for index, group in enumerate(puzzle.color_groups)}


def calibration_from_json(data: dict | None, puzzle: Puzzle) -> Calibration | None:
    """从轨迹里的精简标定重建 :class:`Calibration`（旧轨迹没有 ``puzzle_id``）。"""
    if not data or "scale" not in data or "offset" not in data:
        return None
    client_size = tuple(int(value) for value in data.get("client_size") or (0, 0))
    if len(client_size) != 2 or min(client_size) <= 0:
        return None
    return Calibration(
        puzzle_id=puzzle.id,
        client_size=client_size,  # type: ignore[arg-type]
        scale=float(data["scale"]),
        offset=(float(data["offset"][0]), float(data["offset"][1])),
        method=str(data.get("method", "trajectory")),
    )


def build_locations(
    puzzle: Puzzle,
    calibration: Calibration | None = None,
) -> dict:
    """把格子中心、线索文字位置与计数读取框换算成客户区像素。

    没有标定时只返回空表：证据其余部分仍然可复证，只是 GUI 没有可高亮的位置。
    """
    locations: dict = {
        "tiles": {},
        "clues": {},
        "client_size": None,
        "calibration": None,
    }
    if calibration is None:
        return locations
    for tile in puzzle.tiles:
        x, y = calibration.tile_center(tile)
        locations["tiles"][tile.id] = [round(x, 2), round(y, 2)]
    for index, line in enumerate(puzzle.clue_lines):
        x, y = calibration.to_pixel(line.text_location[0], line.text_location[1])
        locations["clues"][f"line:{index}"] = [round(x, 2), round(y, 2)]
    for anchor in calibration.count_anchors:
        x, y, _width, _height = anchor.box
        locations["clues"][anchor.key] = [round(x, 2), round(y, 2)]
    locations["client_size"] = list(calibration.client_size)
    locations["calibration"] = {
        "scale": round(calibration.scale, 6),
        "offset": [round(value, 6) for value in calibration.offset],
        "method": calibration.method,
    }
    return locations


# ---- 观察与动作 ------------------------------------------------------------


def observation_from_json(data: dict | None) -> Observation:
    """从轨迹/会话保存的观察摘要重建 ``Observation``（缺字段按空处理）。"""
    data = data or {}
    return Observation(
        {str(tile): value for tile, value in (data.get("open_clues") or {}).items()},
        {str(key): int(value) for key, value in (data.get("clue_counts") or {}).items()},
        frozenset(data.get("confirmed_mines") or ()),
    )


def action_from_json(data: dict | None) -> Action:
    data = data or {}
    try:
        kind = ActionKind(data.get("kind"))
        tile_id = data.get("tile_id")
    except (TypeError, ValueError) as exc:
        raise EvidenceLookupError(f"动作无法解析：{data!r}") from exc
    if not isinstance(tile_id, str) or not tile_id:
        raise EvidenceLookupError(f"动作缺少格子 ID：{data!r}")
    return Action(kind, tile_id)


# ---- 选择 ------------------------------------------------------------------


def select_steps(
    trajectory: dict,
    *,
    index: int | None = None,
    action_id: str | None = None,
    batch_id: str | None = None,
) -> list[dict]:
    """按序号 / 动作 ID / 批次 ID 从轨迹里挑步骤；不传条件时返回全部。"""
    steps = list(trajectory.get("steps") or ())
    chosen = steps
    if index is not None:
        chosen = [step for step in chosen if step.get("index") == index]
    if action_id is not None:
        chosen = [step for step in chosen if step.get("action_id") == action_id]
    if batch_id is not None:
        chosen = [step for step in chosen if step.get("batch_id") == batch_id]
    if not chosen:
        raise EvidenceLookupError(
            f"轨迹里没有匹配的步骤（index={index} action={action_id} batch={batch_id}），"
            f"共 {len(steps)} 步"
        )
    return chosen


def select_plan_actions(
    session: dict,
    *,
    action_id: str | None = None,
    batch_id: str | None = None,
) -> list[dict]:
    """从 ``session.json`` 的 ``plan`` 事件里挑出动作（含暂停中的计划）。"""
    entries: list[dict] = []
    for event in session.get("events") or ():
        if event.get("type") != "plan":
            continue
        batch = event.get("batch")
        if batch:
            for item in batch.get("actions") or ():
                entries.append(
                    {
                        "observation": event.get("observation"),
                        "action": item.get("action"),
                        "action_id": item.get("action_id"),
                        "batch_id": batch.get("batch_id"),
                        "proof_id": batch.get("proof_id"),
                        "snapshot_id": event.get("snapshot_id"),
                        "sequence": event.get("sequence"),
                        "round": event.get("round"),
                        "candidates": event.get("candidates"),
                    }
                )
            continue
        entries.append(
            {
                "observation": event.get("observation"),
                "action": event.get("action"),
                "action_id": event.get("action_id"),
                "batch_id": None,
                "proof_id": event.get("snapshot_id"),
                "snapshot_id": event.get("snapshot_id"),
                "sequence": event.get("sequence"),
                "round": event.get("round"),
                "candidates": event.get("candidates"),
            }
        )
    chosen = entries
    if action_id is not None:
        chosen = [item for item in chosen if item.get("action_id") == action_id]
    if batch_id is not None:
        chosen = [item for item in chosen if item.get("batch_id") == batch_id]
    if not chosen:
        raise EvidenceLookupError(
            f"会话里没有匹配的计划动作（action={action_id} batch={batch_id}），"
            f"共有 {len(entries)} 个计划动作"
        )
    return chosen


# ---- 生成与复证 ------------------------------------------------------------


def _hud_from_step(step: dict) -> dict | None:
    """取同一帧的界面计数原始读数；旧轨迹没有保存时返回 ``None``（显示留空）。"""
    for holder in (step, step.get("observation") or {}, step.get("observation_before") or {}):
        if not isinstance(holder, dict):
            continue
        hud = holder.get("hud_counts")
        if hud:
            return {str(key): int(value) for key, value in hud.items() if value is not None}
    return None


def _build(
    puzzle: Puzzle,
    observation_data: dict | None,
    action_data: dict | None,
    *,
    calibration: Calibration | None,
    locations: dict | None,
    time_limit: float,
    minimize: bool,
    hud: dict | None = None,
) -> dict:
    topology = topology_from_puzzle(puzzle)
    observation = observation_from_json(observation_data)
    action = action_from_json(action_data)
    evidence = build_evidence(
        topology,
        observation,
        action,
        locations=locations if locations is not None else build_locations(puzzle, calibration),
        colors=clue_colors(puzzle),
        hud=hud,
        time_limit=time_limit,
        minimize=minimize,
    )
    evidence["report_version"] = REPORT_VERSION
    evidence["level_id"] = puzzle.id
    evidence["action_id"] = None
    evidence["batch_id"] = None
    evidence["proof_id"] = None
    return evidence


def evidence_for_step(
    step: dict,
    puzzle: Puzzle,
    *,
    calibration: Calibration | None = None,
    time_limit: float = DEFAULT_EVIDENCE_TIME_LIMIT,
    minimize: bool = True,
) -> dict:
    """为一个已保存的轨迹步骤生成依据（观察与动作都取自该步骤）。"""
    evidence = _build(
        puzzle,
        step.get("observation_before"),
        step.get("action"),
        calibration=calibration,
        locations=None,
        time_limit=time_limit,
        minimize=minimize,
        hud=_hud_from_step(step),
    )
    evidence.update(
        {
            "source": "trajectory",
            "step_index": step.get("index"),
            "action_id": step.get("action_id"),
            "batch_id": step.get("batch_id"),
            "proof_id": step.get("proof_id"),
            "disposition": step.get("disposition") or "sent",
        }
    )
    return evidence


def evidence_for_plan(
    entry: dict,
    puzzle: Puzzle,
    *,
    calibration: Calibration | None = None,
    time_limit: float = DEFAULT_EVIDENCE_TIME_LIMIT,
    minimize: bool = True,
) -> dict:
    """为一个暂停中的计划动作生成依据（来自 ``plan`` 事件）。"""
    evidence = _build(
        puzzle,
        entry.get("observation"),
        entry.get("action"),
        calibration=calibration,
        locations=None,
        time_limit=time_limit,
        minimize=minimize,
        hud=_hud_from_step(entry),
    )
    evidence.update(
        {
            "source": "session",
            "step_index": None,
            "action_id": entry.get("action_id"),
            "batch_id": entry.get("batch_id"),
            "proof_id": entry.get("proof_id") or entry.get("snapshot_id"),
            "disposition": "planned",
        }
    )
    return evidence


def verify_with_puzzle(
    evidence: dict, puzzle: Puzzle, *, time_limit: float = 5.0
) -> dict:
    """独立复证：只依赖证据里的观察与 ``.puz`` 重算的棋盘拓扑。"""
    return verify_evidence(evidence, topology_from_puzzle(puzzle), time_limit=time_limit)


def write_evidence(evidence: dict, out_dir: str | Path, *, name: str | None = None) -> Path:
    """把一份依据写成 JSON；文件名优先用动作 ID。"""
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    if name is None:
        label = evidence.get("action_id") or (
            f"step{evidence.get('step_index')}" if evidence.get("step_index") else None
        )
        if label is None:
            label = f"{evidence['action']['kind']}_{evidence['action']['tile_id']}"
        name = f"evidence_{label}"
    target = directory / f"{name}.json"
    target.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def load_calibration_for(
    puzzle: Puzzle,
    *,
    path: str | Path | None = None,
    client_size: tuple[int, int] | None = None,
) -> Calibration | None:
    """按显式路径或默认路径取标定；都找不到时返回 ``None``（点位留空）。"""
    if path is not None:
        return load_calibration(path)
    if client_size is None:
        return None
    from .calibration import calibration_path

    default = calibration_path(puzzle.id, client_size)
    return load_calibration(default) if default.is_file() else None


def calibration_for(
    puzzle: Puzzle,
    data: dict | None,
    *,
    path: str | Path | None = None,
) -> Calibration | None:
    """为轨迹/会话挑标定：显式路径 > 默认标定文件 > 产物里保存的精简标定。

    默认标定文件带颜色计数锚点，缩放与产物一致时优先用它；不一致时退回产物里的
    ``scale/offset``，绝不把两套坐标混用。
    """
    if path is not None:
        return load_calibration(path)
    saved = calibration_from_json(data, puzzle)
    if saved is None:
        return None
    stored = load_calibration_for(puzzle, client_size=saved.client_size)
    if stored is not None and abs(stored.scale - saved.scale) < 1e-3:
        return stored
    return saved


__all__ = [
    "EvidenceLookupError",
    "REPORT_VERSION",
    "action_from_json",
    "build_locations",
    "calibration_for",
    "calibration_from_json",
    "clue_colors",
    "evidence_for_plan",
    "evidence_for_step",
    "load_calibration_for",
    "observation_from_json",
    "select_plan_actions",
    "select_steps",
    "verify_with_puzzle",
    "write_evidence",
]
