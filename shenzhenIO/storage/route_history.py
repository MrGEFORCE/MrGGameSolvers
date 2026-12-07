"""SQLite corpus of preserved openings and solver-versioned route research."""

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .data_paths import HISTORY_PATH
from .timing_history import milliseconds


def normalize_opening_board(board):
    rows = [["--" if token == "---" else token for token in row.split()]
            for row in board.splitlines() if row.strip()]
    if not rows or len(rows[0]) != 2:
        raise ValueError("missing board dimensions")
    columns, height = map(int, rows[0])
    if (columns != 8 or height < 0 or len(rows) not in (height + 1, height + 2)
            or any(len(row) != columns for row in rows[1:height + 1])
            or (len(rows) == height + 2 and (len(rows[-1]) != 4 or rows[-1][0] != "free"))):
        raise ValueError("invalid board shape")
    if len(rows) == height + 1:
        rows.append(["free", "--", "--", "--"])
    return "\n".join(" ".join(row) for row in rows) + "\n"


def route_found_ms(steps, metrics):
    if steps == metrics.get("first_steps") or metrics.get("saved_moves") == 0:
        return milliseconds(metrics.get("first_solution_ms"))
    for solution in metrics.get("improvements", ()):
        if solution["steps"] == steps:
            return milliseconds(solution["elapsed_ms"])
    return None


class RouteHistory:
    def __init__(self, path=HISTORY_PATH):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA foreign_keys=ON;
                CREATE TABLE IF NOT EXISTS route_boards (
                    case_id TEXT PRIMARY KEY,
                    opening_board TEXT NOT NULL,
                    sources_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS route_results (
                    case_id TEXT NOT NULL REFERENCES route_boards(case_id),
                    solver_id TEXT NOT NULL,
                    budget_ms INTEGER NOT NULL,
                    memory_mib INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('optimal','no_solution','partial','inconclusive')),
                    steps INTEGER,
                    path_json TEXT,
                    metrics_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    optimal_found_ms REAL,
                    PRIMARY KEY (case_id, solver_id, budget_ms, memory_mib),
                    CHECK ((steps IS NULL) = (path_json IS NULL)),
                    CHECK (status != 'optimal' OR path_json IS NOT NULL)
                );
                CREATE INDEX IF NOT EXISTS route_results_solver ON route_results(solver_id, status);
            """)
            if not self._has_optimal_found_ms():
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    if not self._has_optimal_found_ms():
                        self.db.execute("ALTER TABLE route_results ADD COLUMN optimal_found_ms REAL")
                        old = self.db.execute("""
                            SELECT rowid, steps, metrics_json FROM route_results WHERE status='optimal'
                        """).fetchall()
                        self.db.executemany("UPDATE route_results SET optimal_found_ms=? WHERE rowid=?", (
                            (route_found_ms(row["steps"], json.loads(row["metrics_json"])), row["rowid"])
                            for row in old
                        ))
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _has_optimal_found_ms(self):
        return any(column[1] == "optimal_found_ms" for column in self.db.execute("PRAGMA table_info(route_results)"))

    def remember_boards(self, cases):
        with self.db:
            for case in cases:
                self.db.execute("INSERT OR IGNORE INTO route_boards VALUES (?, ?, '[]')",
                                (case["case_id"], case["board"]))
                row = self.db.execute("SELECT sources_json FROM route_boards WHERE case_id=?",
                                      (case["case_id"],)).fetchone()
                sources = {(s["run_id"], s["deal"], s["source"]): s for s in json.loads(row[0])}
                sources.update({(s["run_id"], s["deal"], s["source"]): s for s in case["sources"]})
                updated = json.dumps(list(sources.values()), ensure_ascii=False)
                if updated != row[0]:
                    self.db.execute("UPDATE route_boards SET sources_json=? WHERE case_id=?", (updated, case["case_id"]))

    def boards(self):
        return [{"case_id": row["case_id"], "board": row["opening_board"], "sources": json.loads(row["sources_json"])}
                for row in self.db.execute("SELECT * FROM route_boards ORDER BY case_id")]

    def completed(self, solver_id, budget_ms, memory_mib):
        return {row[0] for row in self.db.execute("""
            SELECT DISTINCT case_id FROM route_results WHERE solver_id=? AND (
                status IN ('optimal','no_solution') OR
                (budget_ms>=? AND memory_mib=?
                 AND json_extract(metrics_json, '$.termination') NOT IN ('harness_error','error','first_error'))
            )
        """, (solver_id, budget_ms, memory_mib))}

    def batch_timings(self, solver_id, budget_ms, memory_mib):
        row = self.db.execute("""
            SELECT COUNT(wall_ms), COALESCE(SUM(wall_ms), 0)
            FROM (
                SELECT json_extract(metrics_json, '$.wall_ms') AS wall_ms
                FROM route_results
                WHERE solver_id=? AND budget_ms=? AND memory_mib=?
                  AND json_extract(metrics_json, '$.termination') NOT IN ('harness_error','error','first_error')
            )
        """, (solver_id, budget_ms, memory_mib)).fetchone()
        return tuple(row)

    def save(self, case_id, solver_id, budget_ms, memory_mib, status, path, metrics):
        if path is not None and (not isinstance(path, list) or any(not isinstance(move, str) for move in path)):
            raise ValueError("A route must be a list of move strings")
        path_json = json.dumps(path, separators=(",", ":")) if path is not None else None
        steps = len(path) if path is not None else None
        found_ms = route_found_ms(steps, metrics) if status == "optimal" else None
        with self.db:
            self.db.execute("""
                INSERT INTO route_results (case_id, solver_id, budget_ms, memory_mib, status, steps,
                                           path_json, metrics_json, recorded_at, optimal_found_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id, solver_id, budget_ms, memory_mib) DO UPDATE SET
                    status=excluded.status, steps=excluded.steps, path_json=excluded.path_json,
                    metrics_json=excluded.metrics_json, recorded_at=excluded.recorded_at,
                    optimal_found_ms=excluded.optimal_found_ms
                WHERE (route_results.status NOT IN ('optimal','no_solution') AND
                       (excluded.status IN ('optimal','no_solution') OR route_results.steps IS NULL
                        OR excluded.steps <= route_results.steps))
                   OR (excluded.status=route_results.status AND
                       (excluded.status='no_solution' OR
                        (excluded.status='optimal' AND excluded.steps <= route_results.steps)))
            """, (case_id, solver_id, budget_ms, memory_mib, status, steps,
                  path_json, json.dumps(metrics, ensure_ascii=False), datetime.now(timezone.utc).isoformat(), found_ms))

    def optimal_routes(self, solver_id=None):
        return self.db.execute("""
            WITH ranked AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY case_id ORDER BY steps, recorded_at DESC, solver_id) AS choice
                FROM route_results WHERE status='optimal' AND (? IS NULL OR solver_id=?)
            )
            SELECT ranked.case_id, route_boards.opening_board, ranked.solver_id, ranked.path_json,
                   ranked.optimal_found_ms
            FROM ranked JOIN route_boards USING(case_id) WHERE choice=1 ORDER BY ranked.case_id
        """, (solver_id, solver_id))

    def summary(self):
        counts = Counter(row[0] for row in self.db.execute("""
            SELECT CASE MAX(CASE status WHEN 'optimal' THEN 4 WHEN 'no_solution' THEN 3
                                  WHEN 'partial' THEN 2 ELSE 1 END)
                   WHEN 4 THEN 'optimal' WHEN 3 THEN 'no_solution'
                   WHEN 2 THEN 'partial' ELSE 'inconclusive' END
            FROM route_results GROUP BY case_id
        """))
        return {"boards": self.db.execute("SELECT COUNT(*) FROM route_boards").fetchone()[0], **counts}
