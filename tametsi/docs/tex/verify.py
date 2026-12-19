"""Run from the repository root with python -m tametsi.docs.tex.verify."""
from itertools import product
import sys

from tametsi.solver import ActionKind, BoardTopology, Observation, RoundStatus, solve_round
from tametsi.solver.offline import OfflineBoard


def check_example():
    ids = tuple("abcdefgpqr")
    scopes = dict(pair="ab", triple="abc", link="cd", choice="efg",
                  empty="pq", full="qr")
    board = BoardTopology(ids, {i: () for i in ids},
                          {k: tuple(v) for k, v in scopes.items()})
    obs = Observation({}, {k: int(k != "empty") for k in scopes})
    layouts = []
    for bits in product((0, 1), repeat=len(ids)):
        x = dict(zip(ids, bits))
        if all(sum(x[i] for i in scopes[k]) == n for k, n in obs.clue_counts.items()):
            layouts.append(x)
    fixed = {i: layouts[0][i] for i in ids if len({x[i] for x in layouts}) == 1}
    result = solve_round(board, obs)
    actual = {a.tile_id: int(a.kind == ActionKind.FLAG) for a in result.actions}
    assert len(layouts) == 6 and actual == fixed == dict(c=0, d=1, p=0, q=0, r=1)
    assert (result.propagation_actions, result.exact_actions, result.model_calls) == (3, 2, 4)
    print("Example:", len(layouts), "layouts,", actual, "calls:", result.model_calls)


def check_screens():
    """Replay Figs. 1 and 2 using the confirmed flags shown in Fig. 3."""
    from pathlib import Path
    import numpy as np
    from PIL import Image
    from tametsi.live.catalog import resolve_layout
    from tametsi.live.counts import CountCache
    from tametsi.live.recognize import recognize
    from tametsi.live.report import resolve_calibration
    from tametsi.solver.offline import topology_from_puzzle

    puzzle = resolve_layout("preset:100")
    board = topology_from_puzzle(puzzle)
    adj = board.adjacency
    assert len(adj) == 156 and sum(map(len, adj.values())) == 1040
    assert all(i in adj[j] for i in adj for j in adj[i])
    assert [len(board.clue_scopes[f"color:{i}"]) for i in range(4)] == [34, 18, 34, 18]
    for filename, opened, flags in (("game.png", 52, 0), ("game_in_solve.png", 90, 17)):
        with Image.open(Path(__file__).parent / "figures" / filename) as image:
            frame = np.asarray(image.convert("RGB").crop((1, 26, 1025, 794)))
        calibration = resolve_calibration(puzzle, frame, save=False)
        reading = recognize(puzzle, frame, calibration, save_cache=False,
                            count_cache=CountCache(puzzle.id, calibration.client_size))
        obs = reading.observation
        assert len(obs.open_clues) == opened and len(reading.flags) == flags
        assert obs.clue_counts["total"] == 47
        assert [obs.clue_counts[f"color:{i}"] for i in range(4)] == [13, 8, 15, 11]
        print(filename, opened, "opened,", flags, "flags")
    # The GUI records all 17 as proven. A screenshot alone cannot certify flags.
    position = Observation(obs.open_clues, obs.clue_counts, reading.flags)
    result = solve_round(board, position, explain=True)
    assert (result.propagation_actions, result.frontier_tiles, result.exact_actions) == (22, 27, 9)
    assert len(result.actions) == 31
    assert sum(a.kind == ActionKind.REVEAL for a in result.actions) == 10
    assert result.actions[0].tile_id == "19"
    assert obs.open_clues["35"] == 3
    assert set(adj["35"]) == set("19 20 21 34 36 49 50 51".split())
    for step, clue, scope, count in [(1, 21, "36 37", 2), (2, 51, "66", 0),
                                     (3, 50, "34 49", 2), (4, 35, "19", 0)]:
        assert any(row["round"] == step and f"adj:{clue}" in row["constraint_ids"]
                   and set(row["scope"]) == set(scope.split()) and row["count"] == count
                   for row in result.explain["propagation"]["rounds"])
    print("Tile 19 verified in pass 4. Batch: 10 reveals, 21 flags.")


def replay(spec, strategy):
    from tametsi.live.catalog import resolve_layout

    board = OfflineBoard(resolve_layout("extra:" + spec, include_answers=True))
    rounds = propagated = exact = calls = peak = 0
    while not board.completed():
        result = solve_round(board.topology, board.observe(), strategy=strategy)
        if result.status != RoundStatus.PROGRESS or not result.actions:
            raise RuntimeError((spec, strategy, result.status, result.detail))
        board.apply(result.actions)
        rounds += 1
        propagated += result.propagation_actions
        exact += result.exact_actions
        calls += result.model_calls
        peak = max(peak, result.frontier_tiles)
    print(board.title, strategy, rounds, propagated, exact, calls, peak)


if __name__ == "__main__":
    check_example()
    if "--screens" in sys.argv:
        check_screens()
    if "--replay" in sys.argv:
        print("Level, strategy, rounds, propagation, exact, calls, peak k")
        for level in ("X450WATER1", "X501GIRIH2", "X782W2", "X896"):
            for mode in ("legacy", "complete"):
                replay(level, mode)
