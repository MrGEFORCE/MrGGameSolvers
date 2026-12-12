"""Back up stats.sqlite3 and overwrite solver metrics in `deals` from a replay.jsonl."""

import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from itertools import zip_longest
import json
from pathlib import Path
import sqlite3

from storage.data_paths import DATA_ROOT, HISTORY_PATH
from storage.route_history import normalize_opening_board
from storage.timing_history import History, SOLVER_COLUMNS


def backup_database(source: Path, dest: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    if source.resolve() == dest.resolve():
        raise ValueError("Backup must be a separate SQLite file")
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)


def verify_existing_backup(source: Path, backup: Path) -> None:
    if source.resolve() == backup.resolve():
        raise ValueError("Backup must be a separate SQLite file")
    with (
        closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as stored,
    ):
        if stored.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("Existing backup failed SQLite integrity check")
        if any(a != b for a, b in zip_longest(src.iterdump(), stored.iterdump())):
            raise ValueError("Active database changed since the pre-replay backup")


def load_replay(replay_path: Path) -> dict[str, dict]:
    by_case: dict[str, dict] = {}
    with replay_path.open(encoding="utf-8-sig") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if row["case_id"] in by_case:
                raise ValueError(f"Duplicate replay result for {row['case_id']}")
            by_case[row["case_id"]] = row
    return by_case


def apply_replay(database: Path, replay_path: Path, backup_path: Path, *,
                 require_verified=False, preexisting_backup=False) -> dict:
    replay = load_replay(replay_path)
    if require_verified:
        for case_id, row in replay.items():
            if (row["status"] not in ("SOLVED", "NO_SOLUTION") or
                    (row["status"] == "SOLVED" and row.get("path_verified") is not True) or
                    row.get("solver_backend") not in ("cpu", "cuda_hybrid") or
                    row.get("solver_memory_preset") not in ("perf", "low_memory") or
                    row.get("used_gpu") not in (0, 1)):
                raise ValueError(f"Unverified or unlabeled replay result for {case_id}")
    if preexisting_backup:
        verify_existing_backup(database, backup_path)
    else:
        backup_database(database, backup_path)
    with closing(History(database)):
        pass

    updated = 0
    matched_solved = 0
    matched_no_solution = 0
    unmatched = 0

    with closing(sqlite3.connect(database, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT run_id, deal, outcome, opening_board FROM deals").fetchall()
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
                    if require_verified:
                        raise ValueError(f"Missing replay result for active board {case_id}")
                    unmatched += 1
                    continue

                m = rep["metrics"]
                solver = tuple(rep.get(name) for name, _ in SOLVER_COLUMNS)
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
                            opening_optimal_found = ?,
                            solver_backend = ?,
                            solver_memory_preset = ?,
                            used_gpu = ?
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
                            *solver,
                            row["run_id"],
                            row["deal"],
                        ),
                    )
                    matched_solved += 1
                    updated += 1
                elif rep["status"] == "NO_SOLUTION":
                    if require_verified and row["outcome"] == "won":
                        raise ValueError(f"No-solution result contradicts a recorded win for {case_id}")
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
                            opening_optimal_found = NULL,
                            solver_backend = ?,
                            solver_memory_preset = ?,
                            used_gpu = ?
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
                            *solver,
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
    parser.add_argument("--preexisting-backup", action="store_true",
                        help="Verify and use the supplied snapshot taken before replay")
    parser.add_argument("--require-verified", action="store_true", help="Reject incomplete or unverified replay data")
    args = parser.parse_args()
    if args.preexisting_backup and args.backup is None:
        parser.error("--preexisting-backup requires --backup")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = args.backup or (
        DATA_ROOT / "archives" / f"{stamp}-before-deals-overwrite" / "stats.sqlite3"
    )
    summary = apply_replay(args.database.resolve(), args.replay.resolve(), backup_path.resolve(),
                           require_verified=args.require_verified, preexisting_backup=args.preexisting_backup)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
