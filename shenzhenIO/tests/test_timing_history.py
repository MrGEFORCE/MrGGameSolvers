from contextlib import closing
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from dashboard.__main__ import DASHBOARD_ID_HEADER, database_key, make_server, render, snapshot
from storage.timing_history import History, WindowTimings


class TimingHistoryTest(unittest.TestCase):
    def test_log_import_preserves_the_split_inside_a_mixed_run(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            log = path / "logs/mixed-run/events.jsonl"
            log.parent.mkdir(parents=True)
            rows = [{"event": "deal_end", "time": "x", "outcome": "won", "deal": deal}
                    for deal in (1, 2)]
            log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            with closing(History(path / "stats.sqlite3")) as history:
                with history.db:
                    history.db.execute("INSERT INTO excluded_deals VALUES ('mixed-run', 1)")
                history.import_logs(path / "logs")
                self.assertEqual(history.db.execute("SELECT deal FROM deals").fetchall(), [(2,)])

    def test_dashboard_and_gui_use_the_same_first_search_samples(self):
        with TemporaryDirectory() as temp:
            database = Path(temp) / "stats.sqlite3"
            with closing(History(database)) as history:
                fixtures = (
                    *(("won", None, value, {}) for value in (0.19, 0.2, 0.3, 0.4, 0.5, 0.75, 1)),
                    ("won", None, 3, {"first_solution_ms": 20}),
                    ("won", None, 1000, {}),
                    ("won", None, None, {}),
                    ("no_solution", "exhausted", 1067.0151, {}),
                    ("no_solution", None, 1000, {}),
                    ("no_solution", "timeout", 20_000, {}),
                    ("no_solution", "memory_limit", 3000, {}),
                    ("error", None, 5000, {}),
                )
                for deal, (outcome, reason, opening_ms, metrics) in enumerate(fixtures, 1):
                    history.record(dict(run_id="history", deal=deal, time="x", outcome=outcome,
                                        no_solution_reason=reason, opening_ms=opening_ms, search_metrics=metrics,
                                        solver_backend="cuda_hybrid", solver_memory_preset="perf"))
                gui_summary = history.summary()

            dashboard = snapshot(database)
            dashboard_values = WindowTimings()
            for row in dashboard["rows"]:
                if row["first_search_ms"] is not None:
                    dashboard_values.add(row["first_search_ms"])
            self.assertEqual(dashboard_values.summary(), gui_summary)
            self.assertEqual(dashboard["edges"][:6], (0.1, 0.15, 0.2, 0.25, 0.35, 0.5))
            self.assertEqual(dashboard["buckets"][:6],
                             ("<0.1", "0.1–0.15", "0.15–0.2", "0.2–0.25", "0.25–0.35", "0.35–0.5"))
            self.assertEqual(gui_summary.count, 9)
            self.assertEqual(gui_summary.maximum, 1000)
            self.assertEqual(gui_summary.buckets, (0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 1))

    def test_import_deduplicates_and_uses_first_solve_with_exact_median(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            log = path / "night-run" / "events.jsonl"
            log.parent.mkdir()
            plan_metrics = {"first_solution_ms": 2, "refinement_ms": 5, "saved_moves": 4,
                            "first_peak_memory_bytes": 1000, "refinement_peak_memory_bytes": 2000,
                            "refinement_max_depth": 26, "refinement_solutions": 2,
                            "refinement_hash_entries": 2030, "refinement_cap_ms": 625}
            opening_board = "8 1\nzh zh zh zh -- -- -- --\nfree -- USED USED\n"
            rows = [
                {"event": "solve_result", "deal": 1, "status": "SOLVED", "elapsed_ms": 7,
                 "search_metrics": plan_metrics},
                {"event": "solve_result", "deal": 1, "status": "SOLVED", "elapsed_ms": 11},
                {"event": "deal_end", "deal": 1, "outcome": "won", "elapsed_ms": 18, "time": "x",
                 "search_metrics": plan_metrics, "selected_steps": 27, "opening_board": opening_board, "wall_ms": 18000},
                {"event": "deal_end", "deal": 2, "outcome": "won", "opening_ms": 10, "time": "x"},
                {"event": "deal_end", "deal": 3, "outcome": "timeout", "opening_ms": 20, "time": "x"},
                {"event": "deal_end", "deal": 4, "outcome": "no_solution", "opening_ms": 25,
                 "no_solution_reason": "memory_limit", "search_metrics": {"hash_entries": 234}, "time": "x"},
            ]
            log.write_text("".join(json.dumps(row) + "\n" for row in rows) + "{partial", encoding="utf-8")
            database = path / "stats.sqlite3"
            with closing(History(database)) as history:
                history.import_logs(path)
                history.import_logs(path)
                history.record(dict(run_id="night-run", deal=1, time="x", outcome="won", opening_ms=99))
                count = history.db.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
                self.assertEqual(count, 4)
                self.assertEqual(history.db.execute("""SELECT opening_ms, elapsed_ms, first_solution_ms,
                                      refinement_ms, saved_moves, first_peak_memory_bytes,
                                      refinement_peak_memory_bytes, refinement_max_depth, refinement_solutions,
                                      refinement_hash_entries, selected_steps, opening_board, wall_ms, refinement_cap_ms
                                      FROM deals WHERE deal=1""").fetchone(),
                                 (2, 18, 2, 5, 4, 1000, 2000, 26, 2, 2030, 27, opening_board, 18000, 625))
                self.assertEqual(history.db.execute("SELECT saved_moves, opening_board FROM deals WHERE deal=2").fetchone(),
                                 (None, None))
                self.assertEqual(history.db.execute("""SELECT outcome, no_solution_reason, hash_entries
                                      FROM deals WHERE deal=4""").fetchone(),
                                 ("no_solution", "memory_limit", 234))
                from_db = history.summary()
            current = WindowTimings()
            current.add(2)
            current.add(10)
            self.assertEqual(from_db, current.summary())
            self.assertEqual(from_db.median, 6)
            with closing(History(database)) as history:
                self.assertEqual(history.summary(), from_db)
                with history.db:
                    history.db.execute("INSERT INTO excluded_runs VALUES ('night-run')")
                    history.db.execute("DELETE FROM deals WHERE run_id='night-run'")
                    history.db.execute("DELETE FROM imported_logs")
                history.import_logs(path)
                self.assertEqual(history.db.execute("SELECT COUNT(*) FROM deals").fetchone()[0], 0)

    def test_opening_optimal_found_persists_backfills_and_reaches_dashboard(self):
        with TemporaryDirectory() as temp:
            database = Path(temp) / "stats.sqlite3"
            with closing(History(database)) as history:
                history.record(dict(run_id="r1", deal=1, time="2026-12-08T01:00:00", outcome="won",
                                    opening_ms=1.0, opening_solution_search="exhausted",
                                    opening_optimal_found=True,
                                    solver_backend="cuda_hybrid", solver_memory_preset="perf"))
                history.record(dict(run_id="r1", deal=2, time="2026-12-08T01:01:00", outcome="won",
                                    opening_ms=2.0, opening_solution_search="unfinished",
                                    opening_optimal_found=False,
                                    solver_backend="cuda_hybrid", solver_memory_preset="perf"))
                history.record(dict(run_id="r1", deal=3, time="2026-12-08T01:02:00", outcome="won",
                                    opening_ms=1.5, opening_solution_search="exhausted",
                                    solver_backend="cuda_hybrid", solver_memory_preset="perf"))
                history.record(dict(run_id="r1", deal=4, time="2026-12-08T01:03:00", outcome="no_solution",
                                    no_solution_reason="exhausted",
                                    solver_backend="cuda_hybrid", solver_memory_preset="perf"))
            rows = {row["deal"]: row["opening_optimal_found"] for row in snapshot(database)["rows"]}
            self.assertEqual(rows, {1: 1, 2: 0, 3: 1, 4: None})

    def test_dashboard_only_counts_cuda_hybrid_perf_deals(self):
        with TemporaryDirectory() as temp:
            database = Path(temp) / "stats.sqlite3"
            with closing(History(database)) as history:
                modes = (
                    (1, "cuda_hybrid", "perf", 1),
                    (2, "cuda_hybrid", "low_memory", 1),
                    (3, "cpu", "perf", 0),
                    (4, "cpu", "low_memory", 0),
                    (5, None, None, None),
                )
                for deal, backend, preset, used_gpu in modes:
                    history.record(dict(run_id="mixed", deal=deal, time=f"2026-12-12T00:0{deal}:00",
                                        outcome="won", opening_ms=float(deal),
                                        solver_backend=backend, solver_memory_preset=preset, used_gpu=used_gpu))
            data = snapshot(database)
            self.assertEqual([row["deal"] for row in data["rows"]], [1])
            self.assertEqual(data["scope"]["total_deals"], 5)
            self.assertEqual(data["scope"]["included_deals"], 1)
            self.assertEqual(data["scope"]["excluded_deals"], 4)
            html, count = render(database)
            self.assertEqual(count, 1)
            self.assertIn("仅统计「CUDA 混合 + 高性能版」模式下的对局数据", html)

    def test_dashboard_server_handles_requests_without_stderr(self):
        with TemporaryDirectory() as temp:
            database = Path(temp) / "stats.sqlite3"
            with closing(History(database)) as history:
                history.record(dict(run_id="r1", deal=1, time="2026-12-12T00:00:00", outcome="won",
                                    opening_ms=1.2, solver_backend="cuda_hybrid", solver_memory_preset="perf"))
            server = make_server(database, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                opener = build_opener(ProxyHandler({}))
                base = f"http://127.0.0.1:{server.server_port}"
                with patch.object(sys, "stderr", None):
                    with opener.open(f"{base}/health", timeout=5) as resp:
                        self.assertEqual(resp.status, 204)
                        self.assertEqual(resp.headers.get(DASHBOARD_ID_HEADER), database_key(database))
                    with opener.open(f"{base}/", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body = resp.read().decode("utf-8")
                        self.assertIn("深圳纸牌 · 求解看板", body)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
