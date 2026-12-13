"""A round loop driven by an adapter and its confirmed observations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .deduction import solve_round
from .model import Action, ActionKind, BoardTopology, Observation, RoundStatus


class AdapterError(RuntimeError):
    """The adapter could not carry out or confirm a requested round."""


class BoardAdapter(Protocol):
    @property
    def topology(self) -> BoardTopology: ...

    def observe(self) -> Observation: ...

    def apply(self, actions: tuple[Action, ...]) -> None: ...

    def completed(self) -> bool: ...


@dataclass(frozen=True)
class RoundEvent:
    number: int
    actions: tuple[Action, ...]
    new_observation: Observation


@dataclass(frozen=True)
class ReplayResult:
    status: RoundStatus
    opening: Observation = field(default_factory=Observation)
    rounds: tuple[RoundEvent, ...] = ()
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "status": self.status.value,
            "detail": self.detail,
            "opening": _observation_dict(self.opening),
            "rounds": [
                {
                    "number": event.number,
                    "status": RoundStatus.PROGRESS.value,
                    "actions": [{"kind": action.kind.value, "tile_id": action.tile_id} for action in event.actions],
                    "new_observation": _observation_dict(event.new_observation),
                }
                for event in self.rounds
            ],
        }


def _observation_dict(observation: Observation) -> dict:
    return {
        "open_clues": dict(observation.open_clues),
        "clue_counts": dict(observation.clue_counts),
        "confirmed_mines": sorted(observation.confirmed_mines),
    }


def confirmed_changes(
    previous: Observation, current: Observation, actions: tuple[Action, ...]
) -> Observation:
    """Verify that ``current`` preserves ``previous`` and confirms every action.

    Returns the newly confirmed part of the observation. Live adapters share this
    check so a clicked action must show up in the next confirmed snapshot.
    """
    if (
        not previous.open_clues.items() <= current.open_clues.items()
        or not previous.clue_counts.items() <= current.clue_counts.items()
        or not previous.confirmed_mines <= current.confirmed_mines
    ):
        raise AdapterError("新快照丢失或改写了已确认的线索或格子状态")
    revealed = {tile: count for tile, count in current.open_clues.items() if tile not in previous.open_clues}
    flagged = current.confirmed_mines - previous.confirmed_mines
    for action in actions:
        if action.kind is ActionKind.UNFLAG:
            # 阶段 10：撤销旧旗只改变画面标记，不新增翻开格或已证实雷。
            if action.tile_id in current.confirmed_mines:
                raise AdapterError(
                    f"新快照仍把 {action.tile_id} 当成已证实雷，取消旗未确认"
                )
            continue
        difference = revealed if action.kind == ActionKind.REVEAL else flagged
        if action.tile_id not in difference:
            raise AdapterError(f"新快照未确认动作 {action.kind.value} {action.tile_id}")
    counts = {clue: count for clue, count in current.clue_counts.items() if clue not in previous.clue_counts}
    return Observation(revealed, counts, flagged)


def run_replay(adapter: BoardAdapter, *, time_limit: float = 15.0) -> ReplayResult:
    """Obtain fresh, confirmed observations between batches, then check completion."""
    opening = Observation()
    events = []
    try:
        topology = adapter.topology
        opening = current = adapter.observe()
        while True:
            result = solve_round(topology, current, time_limit=time_limit)
            if result.status == RoundStatus.COMPLETE and not adapter.completed():
                raise AdapterError("全部格子已有状态，但适配器尚未确认关卡完成")
            if result.status != RoundStatus.PROGRESS:
                return ReplayResult(result.status, opening, tuple(events), result.detail)
            adapter.apply(result.actions)
            observed = adapter.observe()
            changes = confirmed_changes(current, observed, result.actions)
            events.append(RoundEvent(len(events) + 1, result.actions, changes))
            current = observed
    except AdapterError as exc:
        return ReplayResult(RoundStatus.ERROR, opening, tuple(events), str(exc))
