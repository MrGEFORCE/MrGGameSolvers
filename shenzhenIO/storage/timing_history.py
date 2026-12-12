"""SQLite history and comparable buckets for first-search times, in milliseconds."""

from bisect import bisect_right, insort
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sqlite3
from statistics import median

from .data_paths import HISTORY_PATH

EDGES_MS = (0.10, 0.15, 0.20, 0.25, 0.35, 0.50, 0.75, 1, 2, 5, 10, 20, 50)
BUCKET_LABELS = (
    f"<{EDGES_MS[0]:g}",
    *(f"{low:g}–{high:g}" for low, high in zip(EDGES_MS, EDGES_MS[1:])),
    f"≥{EDGES_MS[-1]:g}",
)
OUTCOMES = ("won", "no_solution", "timeout", "error", "interrupted")
MEASURED = "opening_ms IS NOT NULL AND outcome = 'won'"
METRIC_COLUMNS = ("hash_entries", "peak_memory_bytes", "memory_budget_bytes", "max_depth", "workers")
SOLVER_COLUMNS = (
    ("solver_backend", "TEXT CHECK (solver_backend IN ('cpu', 'cuda_hybrid'))"),
    ("solver_memory_preset", "TEXT CHECK (solver_memory_preset IN ('perf', 'low_memory'))"),
    ("used_gpu", "INTEGER CHECK (used_gpu IN (0, 1))"),
)
PLAN_METRIC_COLUMNS = (
    ("first_solution_ms", "REAL"), ("refinement_ms", "REAL"), ("saved_moves", "INTEGER"),
    ("first_peak_memory_bytes", "INTEGER"), ("refinement_peak_memory_bytes", "INTEGER"),
    ("refinement_max_depth", "INTEGER"), ("refinement_solutions", "INTEGER"),
    ("refinement_hash_entries", "INTEGER"), ("refinement_cap_ms", "INTEGER"),
)


@dataclass(frozen=True)
class Summary:
    count: int = 0
    mean: float | None = None
    median: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    buckets: tuple = (0,) * (len(EDGES_MS) + 1)


def milliseconds(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


class WindowTimings:
    def __init__(self):
        self.samples = []
        self.total = 0.0
        self.buckets = [0] * (len(EDGES_MS) + 1)

    def add(self, ms):
        insort(self.samples, ms)
        self.total += ms
        self.buckets[bisect_right(EDGES_MS, ms)] += 1

    def summary(self):
        if not self.samples:
            return Summary()
        count = len(self.samples)
        return Summary(count, self.total / count, median(self.samples), self.samples[0],
                       self.samples[-1], tuple(self.buckets))


class History:
    def __init__(self, path=HISTORY_PATH):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=5)
        try:
            self.db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS deals (
                    run_id TEXT NOT NULL,
                    deal INTEGER NOT NULL,
                    ended_at TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    opening_ms REAL,
                    elapsed_ms REAL,
                    retries INTEGER NOT NULL,
                    PRIMARY KEY (run_id, deal)
                );
                CREATE TABLE IF NOT EXISTS imported_logs (
                    path TEXT PRIMARY KEY,
                    size INTEGER NOT NULL,
                    modified INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS excluded_runs (run_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS excluded_deals (
                    run_id TEXT NOT NULL,
                    deal INTEGER NOT NULL,
                    PRIMARY KEY (run_id, deal)
                );
                CREATE TRIGGER IF NOT EXISTS ignore_excluded_deals BEFORE INSERT ON deals
                WHEN EXISTS (SELECT 1 FROM excluded_runs WHERE run_id = NEW.run_id)
                BEGIN
                    SELECT RAISE(IGNORE);
                END;
                CREATE TRIGGER IF NOT EXISTS ignore_archived_deals BEFORE INSERT ON deals
                WHEN EXISTS (SELECT 1 FROM excluded_deals WHERE run_id = NEW.run_id AND deal = NEW.deal)
                BEGIN
                    SELECT RAISE(IGNORE);
                END;
            """)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                columns = {column[1] for column in self.db.execute("PRAGMA table_info(deals)")}
                for name, sql_type in (("no_solution_reason", "TEXT"), ("selected_steps", "INTEGER"),
                                       ("wall_ms", "REAL"),
                                       ("opening_board", "TEXT"),
                                       ("opening_solution_json", "TEXT"), ("opening_solution_search", "TEXT"),
                                       ("opening_optimal_found", "INTEGER"),
                                       *((column, "INTEGER") for column in METRIC_COLUMNS),
                                       *PLAN_METRIC_COLUMNS, *SOLVER_COLUMNS):
                    if name not in columns:
                        self.db.execute(f"ALTER TABLE deals ADD COLUMN {name} {sql_type}")
                if "opening_optimal_found" not in columns:
                    self.db.execute("""
                        UPDATE deals
                        SET opening_optimal_found = CASE opening_solution_search
                            WHEN 'exhausted' THEN 1
                            WHEN 'unfinished' THEN 0
                            ELSE NULL END
                        WHERE opening_optimal_found IS NULL AND opening_solution_search IS NOT NULL
                    """)
                self.db.execute(f"""
                    CREATE INDEX IF NOT EXISTS deals_won_opening_ms
                    ON deals(opening_ms) WHERE {MEASURED}
                """)
                self.db.execute("DROP INDEX IF EXISTS deals_measured_opening_ms")
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _record(self, entry):
        outcome = entry.get("outcome")
        if outcome not in OUTCOMES:
            return
        reason = entry.get("no_solution_reason")
        if outcome == "timeout":
            outcome, reason = "no_solution", "timeout"
        metrics = entry.get("search_metrics") or {}
        path = entry.get("opening_solution")
        search = entry.get("opening_solution_search")
        optimal_found = entry.get("opening_optimal_found")
        if optimal_found is None:
            if search == "exhausted":
                optimal_found = 1
            elif search == "unfinished":
                optimal_found = 0
        else:
            optimal_found = 1 if optimal_found else 0
        self.db.execute("""
            INSERT OR IGNORE INTO deals
                (run_id, deal, ended_at, outcome, opening_ms, elapsed_ms, wall_ms, retries,
                 no_solution_reason, hash_entries, peak_memory_bytes, memory_budget_bytes,
                 max_depth, workers, first_solution_ms, refinement_ms, saved_moves, first_peak_memory_bytes,
                 refinement_peak_memory_bytes, refinement_max_depth, refinement_solutions,
                 refinement_hash_entries, refinement_cap_ms, selected_steps, opening_board,
                 opening_solution_json, opening_solution_search, opening_optimal_found,
                 solver_backend, solver_memory_preset, used_gpu)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (entry["run_id"], entry["deal"], entry["time"], outcome,
              milliseconds(entry.get("opening_ms")), milliseconds(entry.get("elapsed_ms")),
              milliseconds(entry.get("wall_ms")),
              entry.get("retries", 0), reason, *(metrics.get(column) for column in METRIC_COLUMNS),
              *(milliseconds(metrics.get(column)) if kind == "REAL" else metrics.get(column)
                for column, kind in PLAN_METRIC_COLUMNS), entry.get("selected_steps"), entry.get("opening_board"),
              json.dumps(path, separators=(",", ":")) if path is not None else None,
              search, optimal_found, *(entry.get(column) for column, _ in SOLVER_COLUMNS)))

    def record(self, entry):
        with self.db:
            self._record(entry)

    def import_logs(self, root):
        for source in sorted(Path(root).glob("*/events.jsonl")):
            info = source.stat()
            key = str(source.resolve())
            version = (info.st_size, info.st_mtime_ns)
            if self.db.execute("SELECT size, modified FROM imported_logs WHERE path=?", (key,)).fetchone() == version:
                continue
            opening = {}
            with source.open(encoding="utf-8", errors="replace") as events, self.db:
                for line in events:
                    try:
                        event = json.loads(line)
                        number = int(event.get("deal", 0))
                    except (ValueError, TypeError, AttributeError):
                        continue
                    if number <= 0:
                        continue
                    run_id = str(event.get("run_id") or source.parent.name)
                    deal_key = (run_id, number)
                    if event.get("event") == "solve_result" and event.get("status") == "SOLVED":
                        elapsed = milliseconds((event.get("search_metrics") or {}).get("first_solution_ms"))
                        if elapsed is None:
                            elapsed = milliseconds(event.get("elapsed_ms"))
                        if elapsed is not None:
                            opening.setdefault(deal_key, elapsed)
                    if event.get("event") == "deal_end" and isinstance(event.get("time"), str):
                        event.update(run_id=run_id, deal=number)
                        event.setdefault("opening_ms", opening.get(deal_key))
                        self._record(event)
                self.db.execute("INSERT OR REPLACE INTO imported_logs VALUES (?, ?, ?)", (key, *version))

    def summary(self):
        buckets_select = ", ".join("COUNT(CASE WHEN opening_ms < ? THEN 1 END)" for _ in EDGES_MS)
        count, mean, low, high, *prefix = self.db.execute(f"""
            SELECT COUNT(*), AVG(opening_ms), MIN(opening_ms), MAX(opening_ms), {buckets_select}
            FROM deals WHERE {MEASURED}
        """, EDGES_MS).fetchone()
        if not count:
            return Summary()
        middle = self.db.execute(f"""
            SELECT opening_ms FROM deals WHERE {MEASURED}
            ORDER BY opening_ms LIMIT ? OFFSET ?
        """, (2 - count % 2, (count - 1) // 2)).fetchall()
        cumulative = (0, *prefix, count)
        return Summary(count, mean, sum(value for value, in middle) / len(middle), low, high,
                       tuple(right - left for left, right in zip(cumulative, cumulative[1:])))
