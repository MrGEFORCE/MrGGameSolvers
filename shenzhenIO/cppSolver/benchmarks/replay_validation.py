"""Replay routes against the Python model, independently of the native prover."""

from cv.autoplay import Board, is_cleared, model_auto, parse_move, planned_effect
from storage.route_history import normalize_opening_board


def verify_route(text, board):
    route = text.splitlines()
    if not route or route[0] != f"FOUND {len(route) - 1}":
        raise ValueError("Malformed FOUND response")
    rows = [row.split() for row in normalize_opening_board(board).splitlines()]
    columns = tuple(tuple(row[i] for row in rows[1:-1] if row[i] != "--") for i in range(8))
    state = model_auto(Board(columns, tuple(rows[-1][1:])))
    for index, line in enumerate(route[1:], 1):
        try:
            move = parse_move(line)
            if move[0] == "move":
                if move[1] == move[2]:
                    raise ValueError("Source equals destination")
                if move[1].startswith("free") and move[2].startswith("free"):
                    raise ValueError("Moves between free cells are outside the solver action model")
            state = model_auto(planned_effect(state, move))
        except (ValueError, RuntimeError, IndexError) as exc:
            raise ValueError(f"Illegal action {index}: {line}. {exc}") from exc
    if not is_cleared(state):
        raise ValueError("Route does not clear the board")
    return len(route) - 1
