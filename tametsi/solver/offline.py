"""File-backed adapter. Ground truth is confined to simulation and action validation."""

from __future__ import annotations

from pathlib import Path

from ..pos_det import Puzzle, load_puzzle
from .model import Action, ActionKind, BoardTopology, Observation
from .replay import AdapterError


def topology_from_puzzle(puzzle: Puzzle) -> BoardTopology:
    """Project the static information shared by replay and live adapters."""
    scopes = {f"color:{index}": group.ids for index, group in enumerate(puzzle.color_groups)}
    scopes.update({f"line:{index}": line.ids for index, line in enumerate(puzzle.clue_lines)})
    scopes["total"] = puzzle.tile_ids
    return BoardTopology(puzzle.tile_ids, {tile.id: tile.edges for tile in puzzle.tiles}, scopes)


class OfflineBoard:
    def __init__(self, puzzle: Puzzle):
        self.topology = topology_from_puzzle(puzzle)
        self.title = puzzle.title
        self._puzzle = puzzle
        self._open = {}
        self._flagged: set[str] = set()
        for tile in puzzle.tiles:
            if tile.revealed:
                if tile.has_mine:
                    self._flagged.add(tile.id)
                else:
                    self._open[tile.id] = self._visible_number(tile.id)
        self._counts = {key: puzzle.mine_count(scope) for key, scope in self.topology.clue_scopes.items()}

    @classmethod
    def load(cls, path: str | Path) -> OfflineBoard:
        return cls(load_puzzle(path))

    def _visible_number(self, tile_id: str) -> int | None:
        if self._puzzle.tile(tile_id).secret:
            return None
        return self._puzzle.mine_count(self.topology.adjacency[tile_id])

    def observe(self) -> Observation:
        return Observation(self._open, self._counts, frozenset(self._flagged))

    def apply(self, actions: tuple[Action, ...]) -> None:
        targets = set()
        for action in actions:
            tile = self._puzzle.tile_or_none(action.tile_id)
            if tile is None:
                raise AdapterError(f"动作引用了未知格子 {action.tile_id}")
            if action.kind not in (ActionKind.REVEAL, ActionKind.FLAG, ActionKind.UNFLAG):
                raise AdapterError(f"回放无法执行动作 {action.kind!r}")
            if tile.id in targets:
                raise AdapterError(f"动作重复操作格子 {tile.id}")
            if action.kind is ActionKind.UNFLAG:
                if tile.id not in self._flagged:
                    raise AdapterError(f"回放拒绝取消未插旗的格子 {tile.id}")
            elif tile.id in self._open or tile.id in self._flagged:
                raise AdapterError(f"动作重复操作格子 {tile.id}")
            if action.kind == ActionKind.REVEAL and tile.has_mine:
                raise AdapterError(f"回放拒绝翻开 {tile.id}")
            if action.kind == ActionKind.FLAG and not tile.has_mine:
                raise AdapterError(f"回放拒绝标雷 {tile.id}")
            targets.add(tile.id)

        for action in actions:
            if action.kind == ActionKind.FLAG:
                self._flagged.add(action.tile_id)
            elif action.kind == ActionKind.UNFLAG:
                self._flagged.discard(action.tile_id)
            else:
                self._open[action.tile_id] = self._visible_number(action.tile_id)

    def completed(self) -> bool:
        return all(
            tile.id in (self._flagged if tile.has_mine else self._open)
            for tile in self._puzzle.tiles
        )
