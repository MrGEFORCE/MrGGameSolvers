"""Public, answer-free inputs and outputs for one Tametsi deduction round."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Mapping


@dataclass(frozen=True)
class BoardTopology:
    tile_ids: tuple[str, ...]
    adjacency: Mapping[str, tuple[str, ...]]
    clue_scopes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        ids = tuple(self.tile_ids)
        if not ids or any(not isinstance(tile, str) or not tile for tile in ids):
            raise ValueError("棋盘至少需要一个非空字符串格子 ID")
        tiles = set(ids)
        if len(tiles) != len(ids):
            raise ValueError("棋盘有重复的格子 ID")
        adjacency = {tile: tuple(scope) for tile, scope in self.adjacency.items()}
        if adjacency.keys() != tiles:
            raise ValueError("邻接表必须包含每个格子，孤立格使用空元组")
        for tile, scope in adjacency.items():
            if tile in scope:
                raise ValueError(f"格子 {tile!r} 的邻接表包含自身")
            _validate_scope(scope, tiles, f"格子 {tile!r}")
        scopes = {key: tuple(scope) for key, scope in self.clue_scopes.items()}
        for key, scope in scopes.items():
            if not isinstance(key, str) or not key:
                raise ValueError("线索 ID 必须是非空字符串")
            _validate_scope(scope, tiles, f"线索 {key!r}")
        object.__setattr__(self, "tile_ids", ids)
        object.__setattr__(self, "adjacency", MappingProxyType(adjacency))
        object.__setattr__(self, "clue_scopes", MappingProxyType(scopes))


def _validate_scope(scope: tuple[str, ...], tiles: set[str], label: str) -> None:
    if not tiles.issuperset(scope):
        raise ValueError(f"{label} 覆盖了不存在的格子")
    if len(scope) != len(set(scope)):
        raise ValueError(f"{label} 覆盖了重复的格子")


@dataclass(frozen=True)
class Observation:
    """A visible snapshot. Counts are absolute and None denotes an opened question mark."""

    open_clues: Mapping[str, int | None] = field(default_factory=dict)
    clue_counts: Mapping[str, int] = field(default_factory=dict)
    confirmed_mines: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "open_clues", MappingProxyType(dict(self.open_clues)))
        object.__setattr__(self, "clue_counts", MappingProxyType(dict(self.clue_counts)))
        object.__setattr__(self, "confirmed_mines", frozenset(self.confirmed_mines))


class ActionKind(str, Enum):
    REVEAL = "reveal"
    FLAG = "flag"
    #: 阶段 10：撤销一个挡住已证明安全格的旧旗（实机一次右键切换，不改变推理结论）。
    UNFLAG = "unflag"

    @property
    def proves_safe(self) -> bool:
        """这个动作是否在证明目标格**安全**（``reveal`` / ``unflag`` 都是）。"""
        return self is not ActionKind.FLAG


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    tile_id: str


class RoundStatus(str, Enum):
    PROGRESS = "progress"
    COMPLETE = "complete"
    STALLED = "stalled"
    INCONSISTENT = "inconsistent"
    INVALID = "invalid"
    TIMEOUT = "timeout"
    ERROR = "error"


@dataclass(frozen=True)
class RoundResult:
    """一轮求解的结论，附带**不参与推理**的诊断计数（阶段 1 的性能日志用）。

    诊断字段全部 ``compare=False``：同一观察的两次求解除耗时外完全相同，
    既有的等值断言不受计时抖动影响。
    """

    status: RoundStatus
    actions: tuple[Action, ...] = ()
    detail: str = ""
    #: 分段耗时（毫秒，按发生顺序）。各阶段互不重叠，直接相加即本轮求解耗时。
    stages: tuple[tuple[str, float], ...] = field(default=(), compare=False, repr=False)
    #: 传播（不动点）直接推出的动作数。
    propagation_actions: int = field(default=0, compare=False)
    #: 强制性证明新增的动作数（完整策略下与传播动作合并去重后即为全部候选）。
    exact_actions: int = field(default=0, compare=False)
    #: 残余约束覆盖的未知格数（不在任何约束里的自由格不计入）。
    frontier_tiles: int = field(default=0, compare=False)
    #: 本轮 HiGHS 调用次数（含基线可行解与每一轮排除反例）。
    model_calls: int = field(default=0, compare=False)
    #: 阶段 2C：单步请求时的紧凑求解记录（来源约束、传播规则、模型行与强制变量）。
    #: 默认 ``None``，自动流程不构建；不参与等值比较，也不含任何隐藏答案。
    explain: dict | None = field(default=None, compare=False, repr=False)

    def stage_ms(self, name: str) -> float | None:
        """取某一分段的毫秒耗时；没有该阶段（例如传播后无残余约束）返回 ``None``。"""
        for key, value in self.stages:
            if key == name:
                return value
        return None

    @property
    def stages_ms(self) -> dict[str, float]:
        return {key: round(value, 3) for key, value in self.stages}

    @property
    def diagnostics(self) -> dict:
        """可直接并入 JSON 日志的诊断摘要。"""
        return {
            "propagation_actions": self.propagation_actions,
            "exact_actions": self.exact_actions,
            "frontier_tiles": self.frontier_tiles,
            "model_calls": self.model_calls,
            "stages_ms": self.stages_ms,
        }
