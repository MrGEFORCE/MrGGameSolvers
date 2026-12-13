"""界面数据视图：棋盘布局、格子状态、依据高亮与计数口径（与 Qt 无关）。

这一层只做「把已有产物变成可画的东西」，方便在没有窗口的环境里单元测试：

- :class:`BoardLayout` 把 ``pos_det`` 的源坐标多边形按比例映射到固定大小的场景坐标；
- :func:`tile_views` / :func:`clue_labels` 把 ``Observation`` 变成格子与线索的显示状态；
- :func:`counts_view` 把界面计数拆成三段口径：**绝对雷数**（求解输入）、
  **按已证实雷折算的剩余值**、**截图 HUD 原始读数**（旧轨迹缺读数时为空）；
- :func:`evidence_view` 把阶段 6 的依据结构摊平成侧栏行，并给出可高亮的集合；
- :class:`HistoryModel` 读取保存的轨迹，按批次 / 动作提供点击前后的视图。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from math import degrees
from pathlib import Path
from typing import Iterable

from ..live.catalog import resolve_layout
from ..live.evidence import (
    calibration_for,
    evidence_for_step,
    observation_from_json,
)
from ..pos_det import Puzzle
from ..solver.evidence import constraint_catalog
from ..solver.model import Action, ActionKind, BoardTopology, Observation
from ..solver.offline import topology_from_puzzle

Point = tuple[float, float]
Bounds = tuple[float, float, float, float]

SCENE_WIDTH = 1020.0
SCENE_HEIGHT = 790.0
SCENE_MARGIN = 46.0


# ---- 棋盘布局 --------------------------------------------------------------


@dataclass(frozen=True)
class BoardLayout:
    """源坐标 → 场景坐标的统一缩放与平移（y 轴同为向下）。"""

    polygons: dict[str, tuple[Point, ...]]
    centers: dict[str, Point]
    scale: float
    offset: Point

    def to_scene(self, x: float, y: float) -> Point:
        return (self.offset[0] + self.scale * x, self.offset[1] + self.scale * y)

    @classmethod
    def from_puzzle(
        cls,
        puzzle: Puzzle,
        *,
        width: float = SCENE_WIDTH,
        height: float = SCENE_HEIGHT,
        margin: float = SCENE_MARGIN,
    ) -> "BoardLayout":
        points = [point for tile in puzzle.tiles for point in tile.board_polygon]
        if not points:
            raise ValueError("关卡没有格子多边形，无法布局")
        points.extend(line.text_location for line in puzzle.clue_lines)
        min_x = min(point[0] for point in points)
        min_y = min(point[1] for point in points)
        max_x = max(point[0] for point in points)
        max_y = max(point[1] for point in points)
        span_x = max(max_x - min_x, 1e-6)
        span_y = max(max_y - min_y, 1e-6)
        available_w = max(width - 2 * margin, 1.0)
        available_h = max(height - 2 * margin, 1.0)
        scale = min(available_w / span_x, available_h / span_y)
        offset_x = margin + (available_w - scale * span_x) / 2.0 - scale * min_x
        offset_y = margin + (available_h - scale * span_y) / 2.0 - scale * min_y
        layout = cls({}, {}, scale, (offset_x, offset_y))
        polygons = {
            tile.id: tuple(layout.to_scene(x, y) for x, y in tile.board_polygon)
            for tile in puzzle.tiles
        }
        centers = {
            tile.id: layout.to_scene(tile.center[0], tile.center[1]) for tile in puzzle.tiles
        }
        return cls(polygons, centers, scale, (offset_x, offset_y))


@dataclass(frozen=True)
class ClueLabel:
    """棋盘边缘线索和右上角的剩余雷数。"""

    key: str
    kind: str
    point: Point
    covered: tuple[str, ...]
    color: str | None = None
    rotation_deg: float = 0.0


def clue_labels(puzzle: Puzzle, layout: BoardLayout) -> dict[str, ClueLabel]:
    labels: dict[str, ClueLabel] = {}
    for index, line in enumerate(puzzle.clue_lines):
        labels[f"line:{index}"] = ClueLabel(
            key=f"line:{index}",
            kind="line",
            point=layout.to_scene(*line.text_location),
            covered=tuple(line.covered_ids),
            rotation_deg=degrees(line.text_rotation),
        )
    labels["total"] = ClueLabel("total", "total", (SCENE_WIDTH - 24, 32), ())
    for index, group in enumerate(puzzle.color_groups):
        labels[f"color:{index}"] = ClueLabel(
            key=f"color:{index}",
            kind="color",
            point=(SCENE_WIDTH - 24, 68 + 36 * index),
            covered=tuple(group.covered_ids),
            color=group.color,
        )
    return labels


# ---- 格子状态 --------------------------------------------------------------

TILE_UNKNOWN = "unknown"
TILE_OPENED = "opened"
TILE_BLANK = "blank"
TILE_FLAGGED = "flagged"


@dataclass(frozen=True)
class TileView:
    tile_id: str
    state: str
    value: int | None = None

    @property
    def label(self) -> str:
        if self.state == TILE_FLAGGED:
            return "旗"
        if self.state == TILE_BLANK:
            return "?"
        if self.state == TILE_OPENED:
            return "" if self.value is None else str(self.value)
        return ""


def tile_views(puzzle: Puzzle, observation: Observation) -> dict[str, TileView]:
    """已翻开的问号没有邻雷数，实际空白格的邻雷数为整数 0。"""
    mines = set(observation.confirmed_mines)
    views: dict[str, TileView] = {}
    for tile in puzzle.tiles:
        if tile.id in mines:
            views[tile.id] = TileView(tile.id, TILE_FLAGGED)
        elif tile.id in observation.open_clues:
            value = observation.open_clues[tile.id]
            if value is None:
                views[tile.id] = TileView(tile.id, TILE_BLANK)
            else:
                views[tile.id] = TileView(tile.id, TILE_OPENED, int(value))
        else:
            views[tile.id] = TileView(tile.id, TILE_UNKNOWN)
    return views


# ---- 计数口径 --------------------------------------------------------------


@dataclass(frozen=True)
class CountRow:
    """一行界面计数，三种口径分开保存，绝不互相顶替。"""

    key: str
    kind: str
    absolute: int | None
    flags: int
    remaining: int | None
    hud: int | None
    hud_saved: bool
    note: str = ""

    @property
    def label(self) -> str:
        if self.kind == "total":
            return "总雷数"
        return self.key

    @property
    def hud_text(self) -> str:
        if not self.hud_saved:
            return "—（无原始读数）"
        return "—" if self.hud is None else str(self.hud)


def counts_view(
    topology: BoardTopology,
    observation: Observation,
    *,
    hud: dict | None = None,
    notes: dict | None = None,
) -> list[CountRow]:
    """按约束目录折算所有界面计数；``hud`` 是截图原始读数（可选）。

    ``notes`` 是这一帧没读到/被扣下的计数行原因（来自自动 HUD 定位）。缺失的行也会
    占一行，绝对值为空并带上原因，界面才能说清楚“缺的是哪一行、为什么扣下”。
    """
    hud = hud or {}
    notes = notes or {}
    rows: list[CountRow] = []
    seen: set[str] = set()
    for record in constraint_catalog(topology, observation):
        if record.kind not in ("total", "color"):
            continue
        seen.add(record.id)
        saved = record.id in hud and hud[record.id] is not None
        rows.append(
            CountRow(
                key=record.id,
                kind=record.kind,
                absolute=record.absolute,
                flags=len(record.known_mines),
                remaining=record.remaining,
                hud=int(hud[record.id]) if saved else None,
                hud_saved=saved,
                note=str(notes.get(record.id) or ""),
            )
        )
    color_keys = tuple(
        sorted(
            (key for key in topology.clue_scopes if key.startswith("color:")),
            key=lambda key: int(key.split(":", 1)[1]),
        )
    )
    for key in ("total",) + color_keys:
        if key in seen:
            continue
        saved = key in hud and hud[key] is not None
        rows.append(
            CountRow(
                key=key,
                kind="total" if key == "total" else "color",
                absolute=None,
                flags=0,
                remaining=None,
                hud=int(hud[key]) if saved else None,
                hud_saved=saved,
                note=str(notes.get(key) or "这一帧没有读到该行计数"),
            )
        )
    return rows


def total_row(rows: Iterable[CountRow]) -> CountRow | None:
    for row in rows:
        if row.kind == "total":
            return row
    return None


# ---- 依据高亮 --------------------------------------------------------------


@dataclass(frozen=True)
class Highlight:
    """一次动作要在棋盘上突出的各类格子。"""

    target: str | None = None
    target_state: str | None = None
    action_label: str = ""
    number_tiles: tuple[tuple[str, int | None], ...] = ()
    clue_keys: tuple[str, ...] = ()
    inference: frozenset[str] = frozenset()
    premises: frozenset[str] = frozenset()
    reference: frozenset[str] = frozenset()
    roles: dict[str, str] = field(default_factory=dict)
    round_targets: tuple[tuple[str, str], ...] = ()

    @property
    def empty(self) -> bool:
        return not (
            self.target
            or self.round_targets
            or self.number_tiles
            or self.clue_keys
            or self.inference
            or self.premises
            or self.reference
        )


ACTION_LABELS = {
    ActionKind.REVEAL: "翻开",
    ActionKind.FLAG: "插旗",
    ActionKind.UNFLAG: "取消错误旗",
}


def action_label(kind) -> str:
    """动作的中文说明；未知类型原样输出。"""
    if isinstance(kind, str):
        try:
            kind = ActionKind(kind)
        except ValueError:
            return kind
    return ACTION_LABELS.get(kind, str(kind))


def highlight_for_action(action: Action, *, label: str | None = None, candidates=()) -> Highlight:
    targets = {
        item["tile_id"]: "safe" if ActionKind(item["kind"]).proves_safe else "mine"
        for item in candidates if item.get("tile_id") and item.get("kind")
    }
    return Highlight(
        target=action.tile_id,
        target_state="safe" if action.kind.proves_safe else "mine",
        action_label=label or f"{action_label(action.kind)} {action.tile_id}",
        round_targets=tuple(targets.items()),
    )


def highlight_from_evidence(evidence: dict | None) -> Highlight:
    if not evidence:
        return Highlight()
    block = evidence.get("highlight") or {}
    target = (block.get("target") or {}).get("tile_id")
    numbers = tuple(
        (item.get("tile_id"), item.get("value")) for item in block.get("number_tiles") or ()
    )
    clues = tuple(item.get("constraint_id") for item in block.get("clues") or () if item.get("constraint_id"))
    roles = {
        item.get("tile_id"): item.get("role")
        for item in block.get("covered") or ()
        if item.get("tile_id")
    }
    action = evidence.get("action") or {}
    kind = action.get("kind")
    label = ""
    if kind and action.get("tile_id"):
        label = f"{action_label(kind)} {action['tile_id']}"
    return Highlight(
        target=target,
        target_state=evidence.get("target_state"),
        action_label=label,
        number_tiles=numbers,
        clue_keys=clues,
        inference=frozenset(block.get("inference") or ()),
        premises=frozenset(block.get("premises") or ()),
        reference=frozenset(
            item.get("tile_id") for item in block.get("reference") or () if item.get("tile_id")
        ),
        roles=roles,
    )


def subset_highlight(
    highlight: Highlight,
    *,
    constraint_ids: Iterable[str] = (),
    tile_ids: Iterable[str] = (),
) -> Highlight:
    """只留下选中那一条依据真正引用的格子与线索（侧栏点选时用）。"""
    ids = {item for item in constraint_ids if item}
    tiles = {item for item in tile_ids if item}
    if not ids and not tiles:
        return highlight
    numbers = tuple(
        item for item in highlight.number_tiles if not ids or f"adj:{item[0]}" in ids
    )
    clues = tuple(key for key in highlight.clue_keys if not ids or key in ids)
    inference = frozenset(highlight.inference & tiles) if tiles else highlight.inference
    premises = frozenset(highlight.premises & tiles) if tiles else highlight.premises
    return Highlight(
        target=highlight.target,
        target_state=highlight.target_state,
        action_label=highlight.action_label,
        number_tiles=numbers,
        clue_keys=clues,
        inference=inference,
        premises=premises,
        reference=highlight.reference,
        roles=highlight.roles,
        round_targets=highlight.round_targets,
    )


# ---- 依据侧栏 --------------------------------------------------------------


@dataclass(frozen=True)
class EvidenceRow:
    label: str
    detail: str
    kind: str = "constraint"
    constraint_ids: tuple[str, ...] = ()
    tile_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceSection:
    title: str
    rows: tuple[EvidenceRow, ...]


@dataclass(frozen=True)
class EvidenceView:
    mode: str
    mode_label: str
    summary: str
    sections: tuple[EvidenceSection, ...]
    verification: dict | None
    highlight: Highlight
    action_id: str | None = None
    action_label: str = ""


def _constraint_detail(record: dict) -> str:
    parts = []
    if record.get("original") is not None:
        parts.append(f"原值 {record['original']}")
    parts.append(f"覆盖 {len(record.get('scope') or ())} 格")
    if record.get("known_mines"):
        parts.append("已证实雷 " + ", ".join(record["known_mines"]))
    if record.get("opened"):
        parts.append("已翻开 " + ", ".join(record["opened"]))
    if record.get("inferred_safe"):
        parts.append("已推定安全 " + ", ".join(record["inferred_safe"]))
    if "opened" not in record and record.get("known_safe"):
        parts.append("已知安全 " + ", ".join(record["known_safe"]))
    if record.get("unknown"):
        parts.append("未知 " + ", ".join(record["unknown"]))
    parts.append(f"剩余 {record.get('remaining')}")
    if record.get("visible") is not None and record.get("visible") != record.get("original"):
        parts.append(f"HUD 读数 {record['visible']}")
    if record.get("visible") is None and record.get("kind") in ("color", "total"):
        parts.append("截图读数未保存")
    return "；".join(parts)


def _recorded_rows(evidence: dict) -> list[EvidenceSection]:
    """阶段 2C：只展示求解时已经用到的记录，不重建证明、不复证。"""
    recorded = evidence.get("recorded") or {}
    constraints = evidence.get("constraints") or ()
    chain = evidence.get("steps") or ()
    action = evidence.get("action") or {}
    target = action.get("tile_id")
    sections: list[EvidenceSection] = []

    if chain:
        last = chain[-1]
        sections.append(
            EvidenceSection(
                "本轮动作",
                (
                    EvidenceRow(
                        label="传播推出" if last.get("rule") else "直接规则",
                        detail=(
                            f"{last.get('why')}；触发 {', '.join(last.get('constraint_ids') or ()) or '—'}；"
                            f"扣除已知 {', '.join(last.get('known_removed') or ()) or '无'}"
                        ),
                        kind="step",
                        constraint_ids=tuple(last.get("constraint_ids") or ()),
                        tile_ids=(target,) if target else (),
                    ),
                ),
            )
        )
    model = evidence.get("model")
    if model:
        rows = [
            EvidenceRow(
                label=f"模型变量 {len(model.get('variables') or ())} 个",
                detail="未知格：" + " ".join(model.get("variables") or ()),
                kind="model",
                tile_ids=tuple(model.get("variables") or ()),
            )
        ]
        for row in model.get("rows") or ():
            rows.append(
                EvidenceRow(
                    label="模型行 · " + (", ".join(row.get("constraint_ids") or ()) or "合并约束"),
                    detail=f"剩余 {row.get('count')} 雷，未知格 " + ", ".join(row.get("scope") or ()),
                    kind="model",
                    constraint_ids=tuple(row.get("constraint_ids") or ()),
                    tile_ids=tuple(row.get("scope") or ()),
                )
            )
        sections.append(EvidenceSection("整数模型（本轮实际输入）", tuple(rows)))

    section_rows = []
    for step in chain:
        assigned = ", ".join(
            f"{item['tile_id']}→{'安全' if item['state'] == 'safe' else '雷'}"
            for item in step.get("assigned") or ()
        )
        section_rows.append(
            EvidenceRow(
                label=f"第 {step.get('round')} 轮 · {step.get('rule')}",
                detail=(
                    f"{step.get('why')}（推出 {assigned}）；"
                    f"触发 {', '.join(step.get('constraint_ids') or ()) or '—'}；"
                    f"扣除已知 {', '.join(step.get('known_removed') or ()) or '无'}"
                ),
                kind="step",
                constraint_ids=tuple(step.get("constraint_ids") or ()),
                tile_ids=tuple(item["tile_id"] for item in step.get("assigned") or ()),
            )
        )
    if section_rows:
        sections.append(EvidenceSection("传播推导（本轮实际触发）", tuple(section_rows)))

    exact_rows = [
        EvidenceRow(
            label=f"{item.get('tile_id')} → {'雷' if item.get('state') == 'mine' else '安全'}",
            detail="由整数模型强制固定",
            kind="step",
            tile_ids=(item.get("tile_id"),),
        )
        for item in recorded.get("exact") or () if model and item["tile_id"] == target
    ]
    if exact_rows:
        sections.append(EvidenceSection("模型强制结论", tuple(exact_rows)))

    constraint_rows = [
        EvidenceRow(
            label=record.get("label") or record.get("id") or "?",
            detail=_constraint_detail(record),
            kind="constraint",
            constraint_ids=(record.get("id"),),
            tile_ids=tuple(
                list(record.get("unknown") or ())
                + list(record.get("known_mines") or ())
            ),
        )
        for record in constraints
    ]
    if constraint_rows:
        sections.append(EvidenceSection("约束明细（原始值与折算）", tuple(constraint_rows)))
    return sections


def evidence_view(evidence: dict | None, *, action_id: str | None = None) -> EvidenceView:
    if not evidence:
        return EvidenceView("none", "无依据", "尚未生成依据", (), None, Highlight(), action_id)
    mode = evidence.get("mode") or "unknown"
    mode_label = {"propagation": "基础传播", "recorded": "求解记录"}.get(mode, "精确求解")
    action = evidence.get("action") or {}
    action_text = f"{action_label(action.get('kind'))} {action.get('tile_id')}"
    if mode == "recorded":
        sections = _recorded_rows(evidence)
        rounds = evidence.get("steps") or ()
        summary = (
            f"{action_text}：{evidence.get('source_label') or '求解记录'}；"
            f"{len(rounds)} 条传播记录、{len(evidence.get('constraints') or ())} 条约束，"
            "直接使用求解记录（未重新求解或复证）"
        )
        return EvidenceView(
            mode=mode,
            mode_label=mode_label,
            summary=summary,
            sections=tuple(sections),
            verification=None,
            highlight=highlight_from_evidence(evidence),
            action_id=action_id or evidence.get("action_id"),
            action_label=action_text,
        )
    sections: list[EvidenceSection] = []
    highlight = highlight_from_evidence(evidence)
    if mode == "propagation":
        steps = (evidence.get("propagation") or {}).get("chain") or ()
        rows = []
        for step in steps:
            assigned = ", ".join(
                f"{item['tile_id']}→{'安全' if item['state'] == 'safe' else '雷'}"
                for item in step.get("assigned") or ()
            )
            rows.append(
                EvidenceRow(
                    label=f"{step.get('step_id')} · {step.get('rule')}",
                    detail=f"{step.get('why')}（推出 {assigned}）",
                    kind="step",
                    constraint_ids=tuple(step.get("constraint_ids") or ()),
                    tile_ids=tuple(item["tile_id"] for item in step.get("assigned") or ()),
                )
            )
        sections.append(EvidenceSection("传播推导链", tuple(rows)))
        summary = (
            f"{action_text} 由 {len(steps)} 步传播推出；"
            f"目标步骤 {evidence.get('propagation', {}).get('target_step_id')}"
        )
    else:
        exact = evidence.get("exact") or {}
        assumption = exact.get("assumption") or {}
        rows = [
            EvidenceRow(
                label="反向假设",
                detail=assumption.get("label") or "—",
                kind="assumption",
                tile_ids=(assumption.get("tile_id"),) if assumption.get("tile_id") else (),
            )
        ]
        for record in evidence.get("constraints") or ():
            rows.append(
                EvidenceRow(
                    label=record.get("label") or record.get("id"),
                    detail=_constraint_detail(record),
                    kind="constraint",
                    constraint_ids=(record.get("id"),),
                    tile_ids=tuple(record.get("unknown") or ()),
                )
            )
        sections.append(EvidenceSection("充分约束集", tuple(rows)))
        summary = (
            f"{action_text}：{len(evidence.get('constraints') or ())} 条约束本身有解，"
            f"加入反向假设后无解"
        )
        if exact.get("timeout"):
            summary += "（最小化超时，保留最后一组已复证约束）"
        elif exact.get("minimized"):
            summary += f"（从 {exact.get('component_size')} 条最小化，移除 {exact.get('removed')} 条）"
    verification = evidence.get("verification")
    if verification is not None:
        sections.append(
            EvidenceSection(
                "独立复证",
                (
                    EvidenceRow(
                        label="通过" if verification.get("ok") else "未通过",
                        detail="；".join(
                            list(verification.get("checks") or ())
                            + list(verification.get("errors") or ())
                        )
                        or "—",
                        kind="verify",
                    ),
                ),
            )
        )
    return EvidenceView(
        mode=mode,
        mode_label=mode_label,
        summary=summary,
        sections=tuple(sections),
        verification=verification,
        highlight=highlight,
        action_id=action_id or evidence.get("action_id"),
        action_label=action_text,
    )


# ---- 历史回放 --------------------------------------------------------------


def board_caption(
    action_id: str | None,
    kind: str,
    tile_id: str,
    *,
    phase: str,
    extra: str = "",
) -> str:
    """棋盘左上角的说明：动作、阶段与附加状态。"""
    action = action_label(kind)
    phase_label = {"before": "点击前", "after": "点击后", "plan": "计划"}.get(phase, phase)
    text = f"{action_id or '—'} · {phase_label} · {action} {tile_id}"
    if extra:
        text += f" · {extra}"
    return text



@dataclass(frozen=True)
class BatchView:
    batch_id: str
    proof_id: str | None
    action_ids: tuple[str, ...]
    size: int


@dataclass(frozen=True)
class StepView:
    """一次点击的显示状态（点击前或点击后）。"""

    action_id: str
    batch_id: str | None
    index: int | None
    action: Action
    phase: str
    observation: Observation
    tiles: dict[str, TileView]
    highlight: Highlight
    counts: tuple[CountRow, ...]
    disposition: str
    detail: str
    hud: dict | None
    frame_note: str = ""
    hud_note: str = ""


class HistoryModel:
    """保存轨迹的回放模型：批次 → 动作 → 点击前后。"""

    def __init__(self, trajectory: dict, puzzle: Puzzle, *, source_path: Path | None = None) -> None:
        self.trajectory = trajectory
        self.puzzle = puzzle
        self.source_path = source_path
        self.topology = topology_from_puzzle(puzzle)
        self.layout = BoardLayout.from_puzzle(puzzle)
        self.labels = clue_labels(puzzle, self.layout)
        self.calibration = calibration_for(puzzle, trajectory.get("calibration"))
        self.steps: tuple[dict, ...] = tuple(trajectory.get("steps") or ())
        self.by_action: dict[str, dict] = {
            step["action_id"]: step for step in self.steps if step.get("action_id")
        }
        self._batch_index: dict[str, tuple[dict, ...]] = {}
        for step in self.steps:
            batch_id = step.get("batch_id")
            if batch_id:
                self._batch_index.setdefault(batch_id, ())
                self._batch_index[batch_id] += (step,)
        self._after_cache: dict[str, Observation] = {}
        self.batches: tuple[BatchView, ...] = self._build_batches()

    # -- 载入 ---------------------------------------------------------

    @classmethod
    def load(cls, trajectory_path: str | Path, *, puzzle_path: str | Path | None = None) -> "HistoryModel":
        path = Path(trajectory_path)
        data = json.loads(path.read_text(encoding="utf-8"))
        puzzle_value = puzzle_path or (data.get("puzzle") or {}).get("path")
        if not puzzle_value:
            raise ValueError("轨迹里没有关卡路径，请显式指定关卡（名称、编号或 .puz）")
        # 与 CLI / 实机共用同一个解析入口：轨迹里可能是 preset:20，也可能只是标题。
        return cls(data, resolve_layout(str(puzzle_value)), source_path=path)

    # -- 批次 ---------------------------------------------------------

    def _build_batches(self) -> tuple[BatchView, ...]:
        recorded = {item.get("batch_id"): item for item in self.trajectory.get("batches") or ()}
        order: list[str] = []
        grouped: dict[str, list[str]] = {}
        for step in self.steps:
            batch_id = step.get("batch_id")
            if not batch_id:
                continue
            if batch_id not in grouped:
                grouped[batch_id] = []
                order.append(batch_id)
            grouped[batch_id].append(step["action_id"])
        batches: list[BatchView] = []
        for batch_id in order:
            item = recorded.get(batch_id) or {}
            action_ids = tuple(
                entry.get("action_id")
                for entry in item.get("actions") or ()
                if entry.get("action_id")
            ) or tuple(grouped[batch_id])
            batches.append(
                BatchView(
                    batch_id=batch_id,
                    proof_id=item.get("proof_id"),
                    action_ids=action_ids,
                    size=item.get("size") or len(action_ids),
                )
            )
        return tuple(batches)

    def step(self, action_id: str) -> dict:
        step = self.by_action.get(action_id)
        if step is None:
            raise KeyError(f"轨迹里没有动作 {action_id}")
        return step

    def _observation_before(self, step: dict) -> Observation:
        return observation_from_json(step.get("observation_before"))

    def _observation_after(self, step: dict) -> Observation:
        action_id = step.get("action_id")
        if action_id in self._after_cache:
            return self._after_cache[action_id]
        data = step.get("observation_after")
        observation = (
            observation_from_json(data) if data else self._observation_before(step)
        )
        self._after_cache[action_id] = observation
        return observation

    def hud_readings(self, step: dict, *, phase: str = "before") -> dict | None:
        """截图 HUD 原始读数；旧轨迹没有保存时返回 ``None``（界面留空）。

        点击前只认点击前那一帧的读数，点击后只认点击后那一帧的读数：两个阶段绝不互相
        顶替。阶段 5 的旧轨迹两头都没有保存，于是两个阶段都留空。
        """
        if phase == "after":
            holders = (step.get("observation_after") or {},)
            key = "hud_counts_after"
        else:
            holders = (step, step.get("observation_before") or {})
            key = "hud_counts"
        for holder in holders:
            if not isinstance(holder, dict):
                continue
            hud = holder.get(key) or holder.get("hud_counts")
            if hud:
                return {str(name): int(value) for name, value in hud.items() if value is not None}
        return None

    def frame_note(self, step: dict, *, phase: str) -> str:
        """说明这一阶段的观察/读数来自哪一帧；批次共用一帧时明确标注。"""
        batch_id = step.get("batch_id")
        peers = self._batch_index.get(batch_id, ())
        if phase == "after":
            if not step.get("observation_after"):
                return "点击后未保存整帧，沿用点击前观察"
            shared = len(peers) > 1 and all(item.get("observation_after") for item in peers)
            if shared:
                return f"点击后共用批尾整帧（{batch_id}，{len(peers)} 个动作只抓一次整帧）"
            return "点击后本动作自己的整帧"
        if not step.get("observation_before"):
            return "没有保存点击前观察"
        shared = len(peers) > 1 and all(item.get("observation_before") for item in peers)
        if shared:
            return f"点击前共用证明快照观察（{batch_id}，{len(peers)} 个动作，{step.get('proof_id') or '—'}）"
        return ""

    def hud_note(self, step: dict, *, phase: str) -> str:
        if self.hud_readings(step, phase=phase) is not None:
            return ""
        if phase == "after" and not step.get("observation_after"):
            return "点击后未保存整帧，因此没有点击后的 HUD 读数"
        return "这一帧没有保存截图 HUD 原始读数"

    def view(self, action_id: str, *, phase: str = "before") -> StepView:
        step = self.step(action_id)
        action_data = step.get("action") or {}
        action = Action(ActionKind(action_data["kind"]), action_data["tile_id"])
        observation = (
            self._observation_after(step) if phase == "after" else self._observation_before(step)
        )
        hud = self.hud_readings(step, phase=phase)
        target = action.tile_id if phase == "before" else None
        peers = self._batch_index.get(step.get("batch_id"), ())
        highlight = highlight_for_action(
            action, candidates=[peer.get("action") or {} for peer in peers]
        ) if target else Highlight()
        tiles = tile_views(self.puzzle, observation)
        if phase == "before" and action.kind is ActionKind.UNFLAG:
            # 去旗前那一格在画面上是旗；观察里不保存旗，这里按动作类型补上显示。
            tiles[action.tile_id] = TileView(action.tile_id, TILE_FLAGGED)
        return StepView(
            action_id=action_id,
            batch_id=step.get("batch_id"),
            index=step.get("index"),
            action=action,
            phase=phase,
            observation=observation,
            tiles=tiles,
            highlight=highlight,
            counts=tuple(counts_view(self.topology, observation, hud=hud)),
            disposition=step.get("disposition") or "sent",
            detail=self.step_detail(step),
            hud=hud,
            frame_note=self.frame_note(step, phase=phase),
            hud_note=self.hud_note(step, phase=phase),
        )

    def step_detail(self, step: dict) -> str:
        parts: list[str] = []
        click = step.get("click") or {}
        if click:
            parts.append(
                f"{'左键' if click.get('button') == 'left' else '右键'} "
                f"客户区 {click.get('client_point')}"
            )
        probe = step.get("probe") or {}
        if probe:
            parts.append(f"轻量核对 {probe.get('state') or '—'}")
        victory = step.get("victory") or {}
        if victory.get("confirmed"):
            parts.append("胜利画面")
        if step.get("stop"):
            parts.append(f"停止 {step.get('stop')}：{step.get('stop_detail')}")
        return "；".join(parts)

    def evidence(self, action_id: str, *, time_limit: float = 2.0) -> dict:
        """为一个已保存的动作生成依据（调用方负责放到后台线程）。"""
        step = self.step(action_id)
        return evidence_for_step(
            step, self.puzzle, calibration=self.calibration, time_limit=time_limit
        )


# ---- 实机历史（本次会话已执行的动作） ---------------------------------------

#: 真正点过鼠标的处置；``unsent`` 一律不进历史，``auto-opened``/``already-flagged`` 记入。
CLICKED_DISPOSITIONS = frozenset({"confirmed", "sent", "sent-unconfirmed"})


def executed_entries(actions: Iterable[dict], *, batch_size: int | None = None) -> list[dict]:
    """从一个批次/确认事件的动作列表里挑出要进历史的条目（跳过未发送）。

    每个条目保留动作定义、处置与批次大小：暂停中断的批次也把已发送、已确认的动作
    逐条留档，事后可以逐个回放与复证。
    """
    entries: list[dict] = []
    for item in actions or ():
        action = item.get("action") or {}
        if not item.get("action_id") or not action:
            continue
        disposition = item.get("disposition") or "confirmed"
        if disposition == "unsent":
            continue
        entries.append(
            {
                "action_id": item["action_id"],
                "action": {"kind": action.get("kind"), "tile_id": action.get("tile_id")},
                "disposition": disposition,
                "batch_size": batch_size,
            }
        )
    return entries


def duplicate_actions(candidates: Iterable[dict], executed: Iterable[dict]) -> list[str]:
    """恢复后核对：新计划里是否有动作指向已执行过（且已点过）的同一目标。"""
    clicked = {
        (entry.get("action", {}).get("kind"), entry.get("action", {}).get("tile_id"))
        for entry in executed
        if entry.get("disposition") in CLICKED_DISPOSITIONS
    }
    duplicates: list[str] = []
    for item in candidates or ():
        action = item.get("action") or item
        if (action.get("kind"), action.get("tile_id")) in clicked:
            duplicates.append(item.get("action_id") or f"{action.get('kind')}:{action.get('tile_id')}")
    return duplicates


def live_step_view(
    puzzle: Puzzle,
    topology: BoardTopology,
    *,
    action_id: str,
    entry: dict,
    plan_event: dict | None,
    phase: str,
) -> StepView | None:
    """实机已执行动作的前/后视图：两个阶段各用自己那一帧的观察与 HUD 读数。"""
    action_data = entry.get("action") or {}
    if not action_data.get("tile_id"):
        return None
    action = Action(ActionKind(action_data.get("kind", "reveal")), str(action_data["tile_id"]))
    plan_observation = None if plan_event is None else plan_event.get("observation")
    observation_data = entry.get("observation_after") if phase == "after" else plan_observation
    if phase == "after" and not observation_data:
        return None
    observation = observation_from_json(observation_data)
    hud = None
    if isinstance(observation_data, dict):
        hud = observation_data.get("hud_counts")
        hud = None if not hud else {str(key): int(value) for key, value in hud.items()}
    batch_id = entry.get("batch_id")
    batch_size = entry.get("batch_size")
    if phase == "after":
        note = (
            f"点击后共用批尾整帧（{batch_id}，{batch_size} 个动作只抓一次整帧）"
            if batch_id and (batch_size or 0) > 1
            else "点击后本动作自己的整帧"
        )
        highlight = Highlight()
    else:
        note = (
            f"点击前共用证明快照观察（{batch_id}，{batch_size} 个动作）"
            if batch_id and (batch_size or 0) > 1
            else ""
        )
        highlight = highlight_for_action(action, candidates=(plan_event or {}).get("candidates") or ())
    tiles = tile_views(puzzle, observation)
    if phase == "before" and action.kind is ActionKind.UNFLAG:
        tiles[action.tile_id] = TileView(action.tile_id, TILE_FLAGGED)
    return StepView(
        action_id=action_id,
        batch_id=batch_id,
        index=None,
        action=action,
        phase=phase,
        observation=observation,
        tiles=tiles,
        highlight=highlight,
        counts=tuple(counts_view(topology, observation, hud=hud)),
        disposition=entry.get("disposition") or "sent",
        detail="",
        hud=hud,
        frame_note=note,
        hud_note="" if hud else "这一帧没有保存截图 HUD 原始读数",
    )


__all__ = [
    "BatchView",
    "BoardLayout",
    "CLICKED_DISPOSITIONS",
    "ClueLabel",
    "CountRow",
    "EvidenceRow",
    "EvidenceSection",
    "EvidenceView",
    "Highlight",
    "HistoryModel",
    "StepView",
    "TILE_BLANK",
    "TILE_FLAGGED",
    "TILE_OPENED",
    "TILE_UNKNOWN",
    "TileView",
    "action_label",
    "board_caption",
    "clue_labels",
    "counts_view",
    "duplicate_actions",
    "evidence_view",
    "executed_entries",
    "highlight_for_action",
    "highlight_from_evidence",
    "live_step_view",
    "subset_highlight",
    "tile_views",
    "total_row",
]
