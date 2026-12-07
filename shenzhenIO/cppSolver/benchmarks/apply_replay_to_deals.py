"""Back up stats.sqlite3 and overwrite solver metrics in `deals` from a replay.jsonl."""

import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from storage.data_paths import DATA_ROOT, HISTORY_PATH
from storage.route_history import normalize_opening_board
from storage.timing_history import History


def backup_database(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)


def load_replay(replay_path: Path) -> dict[str, dict]:
    by_case: dict[str, dict] = {}
    with replay_path.open(encoding="utf-8-sig") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            by_case[row["case_id"]] = row
    return by_case


def apply_replay(database: Path, replay_path: Path, backup_path: Path) -> dict:
    backup_database(database, backup_path)
    with closing(History(database)):
        pass
    replay = load_replay(replay_path)

    updated = 0
    matched_solved = 0
    matched_no_solution = 0
    unmatched = 0

    with closing(sqlite3.connect(database, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT run_id, deal, outcome, opening_board FROM deals"
        ).fetchall()

        with conn:
            for row in rows:
                board = row["opening_board"]
                if not board:
                    unmatched += 1
                    continue
                try:
                    case_id = sha256(normalize_opening_board(board).encode()).hexdigest()
                except ValueError:
                    unmatched += 1
                    continue
                rep = replay.get(case_id)
                if rep is None:
                    unmatched += 1
                    continue

                m = rep["metrics"]
                if rep["status"] == "SOLVED":
                    header, *path = rep["result"].splitlines()
                    if header != f"FOUND {len(path)}":
                        raise ValueError(f"Malformed route for {case_id}")
                    search_state = (
                        "exhausted"
                        if rep.get("exhausted_phase") == "REFINEMENT"
                        else "unfinished"
                    )
                    conn.execute(
                        """
                        UPDATE deals SET
                            opening_ms = ?,
                            elapsed_ms = ?,
                            hash_entries = ?,
                            peak_memory_bytes = ?,
                            memory_budget_bytes = ?,
                            max_depth = ?,
                            workers = ?,
                            first_solution_ms = ?,
                            refinement_ms = ?,
                            saved_moves = ?,
                            first_peak_memory_bytes = ?,
                            refinement_peak_memory_bytes = ?,
                            refinement_max_depth = ?,
                            refinement_solutions = ?,
                            refinement_hash_entries = ?,
                            refinement_cap_ms = ?,
                            selected_steps = ?,
                            opening_solution_json = ?,
                            opening_solution_search = ?,
                            opening_optimal_found = ?
                        WHERE run_id = ? AND deal = ?
                        """,
                        (
                            m.get("first_solution_ms"),
                            rep["elapsed_ms"],
                            m.get("hash_entries"),
                            m.get("peak_memory_bytes"),
                            m.get("memory_budget_bytes"),
                            m.get("max_depth"),
                            m.get("workers"),
                            m.get("first_solution_ms"),
                            m.get("refinement_ms"),
                            m.get("saved_moves"),
                            m.get("first_peak_memory_bytes"),
                            m.get("refinement_peak_memory_bytes"),
                            m.get("refinement_max_depth"),
                            m.get("refinement_solutions"),
                            m.get("refinement_hash_entries"),
                            m.get("refinement_cap_ms"),
                            len(path),
                            json.dumps(path, separators=(",", ":")),
                            search_state,
                            1 if search_state == "exhausted" else 0,
                            row["run_id"],
                            row["deal"],
                        ),
                    )
                    matched_solved += 1
                    updated += 1
                elif rep["status"] == "NO_SOLUTION":
                    conn.execute(
                        """
                        UPDATE deals SET
                            opening_ms = NULL,
                            elapsed_ms = ?,
                            no_solution_reason = 'exhausted',
                            hash_entries = ?,
                            peak_memory_bytes = ?,
                            memory_budget_bytes = ?,
                            max_depth = ?,
                            workers = ?,
                            first_solution_ms = NULL,
                            refinement_ms = NULL,
                            saved_moves = NULL,
                            first_peak_memory_bytes = ?,
                            refinement_peak_memory_bytes = NULL,
                            refinement_max_depth = NULL,
                            refinement_solutions = NULL,
                            refinement_hash_entries = NULL,
                            refinement_cap_ms = ?,
                            selected_steps = NULL,
                            opening_solution_json = NULL,
                            opening_solution_search = NULL,
                            opening_optimal_found = NULL
                        WHERE run_id = ? AND deal = ?
                        """,
                        (
                            rep["elapsed_ms"],
                            m.get("hash_entries"),
                            m.get("peak_memory_bytes"),
                            m.get("memory_budget_bytes"),
                            m.get("max_depth"),
                            m.get("workers"),
                            m.get("first_peak_memory_bytes"),
                            m.get("refinement_cap_ms"),
                            row["run_id"],
                            row["deal"],
                        ),
                    )
                    matched_no_solution += 1
                    updated += 1
                else:
                    unmatched += 1

    return {
        "backup": str(backup_path),
        "total_deals": len(rows),
        "updated": updated,
        "solved": matched_solved,
        "no_solution": matched_no_solution,
        "unmatched": unmatched,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay", type=Path, help="Path to replay.jsonl from backtest_history replay")
    parser.add_argument("--database", type=Path, default=HISTORY_PATH)
    parser.add_argument("--backup", type=Path, help="Explicit backup .sqlite3 path")
    args = parser.parse_args()

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = args.backup or (
        DATA_ROOT / "archives" / f"{stamp}-before-deals-overwrite" / "stats.sqlite3"
    )
    summary = apply_replay(args.database.resolve(), args.replay.resolve(), backup_path.resolve())
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
