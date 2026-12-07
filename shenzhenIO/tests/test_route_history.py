from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cppSolver.benchmarks.route_research import save_search
from dashboard.__main__ import snapshot
from storage.route_history import normalize_opening_board, RouteHistory
from storage.timing_history import History


class RouteHistoryTest(unittest.TestCase):
    def test_partial_route_can_be_retried_and_cannot_replace_a_certificate(self):
        path = ["collect zh -> free0"]
        partial = dict(first_status=0, first_steps=2, first_solution_ms=4, best_steps=len(path), path=path,
                       improvements=[{"steps": 1, "elapsed_ms": 26}], search_ms=85, termination="timeout")
        with TemporaryDirectory() as temp, closing(RouteHistory(Path(temp) / "stats.sqlite3")) as history:
            history.remember_boards([{"case_id": "case", "board": "opening", "sources": []}])
            self.assertEqual(save_search(history, "case", "v1", 30, 0, partial), "partial")
            self.assertEqual(history.completed("v1", 30_000, 0), {"case"})
            self.assertEqual(history.completed("v1", 60_000, 0), set())
            self.assertEqual(list(history.optimal_routes()), [])
            self.assertIsNone(history.db.execute("SELECT optimal_found_ms FROM route_results").fetchone()[0])
            self.assertEqual(save_search(history, "case", "v1", 30, 0, {**partial, "termination": "exhausted"}),
                             "optimal")
            save_search(history, "case", "v1", 30, 0, partial)
            self.assertEqual(history.completed("v1", 60_000, 0), {"case"})
            self.assertEqual(history.completed("v2", 30_000, 0), set())
            route, = history.optimal_routes()
            self.assertEqual((route["opening_board"], route["solver_id"], json.loads(route["path_json"])),
                             ("opening", "v1", path))
            self.assertEqual(route["optimal_found_ms"], 26)

    def test_resume_retries_harness_errors_and_retains_opening_sources(self):
        first = {"run_id": "r1", "deal": 1, "source": "log"}
        second = {"run_id": "r2", "deal": 1, "source": "db"}
        with TemporaryDirectory() as temp:
            database = Path(temp) / "stats.sqlite3"
            with closing(RouteHistory(database)) as history:
                history.remember_boards([{"case_id": "case", "board": "opening", "sources": [first]}])
                save_search(history, "case", "v1", 30, 0, {"termination": "harness_error"})
            with closing(RouteHistory(database)) as history:
                history.remember_boards([{"case_id": "case", "board": "opening", "sources": [second]}])
                self.assertEqual(history.completed("v1", 30_000, 0), set())
                board, = history.boards()
                self.assertEqual(board["sources"], [first, second])

    def test_dashboard_distinguishes_a_stored_candidate_from_a_proven_route(self):
        raw = "8 1\nzh zh zh zh --- --- --- ---\nfree --- USED USED\n"
        board = normalize_opening_board(raw)
        case_id = sha256(board.encode()).hexdigest()
        path = ["collect zh -> free0"]
        with TemporaryDirectory() as temp:
            database = Path(temp) / "stats.sqlite3"
            with closing(History(database)) as history:
                history.record(dict(run_id="r1", deal=1, time="2026-12-05T00:00:00", outcome="won", opening_board=raw,
                                    opening_solution=path, opening_solution_search="unfinished",
                                    search_metrics={"refinement_ms": 500}))
            def values():
                data = snapshot(database)
                return [tuple(r[field] for field in ("stored_steps", "search_state", "optimal_steps"))
                        for r in (data["rows"][0], data["route_boards"][0])]
            self.assertEqual(values(), [(1, 2, None)] * 2)
            with closing(RouteHistory(database)) as history:
                history.remember_boards([{"case_id": case_id, "board": board, "sources": []}])
                save_search(history, case_id, "bench", 60, 0,
                            dict(first_status=0, best_steps=1, termination="exhausted", path=path))
            self.assertEqual(values(), [(1, 4, 1)] * 2)

    def test_dashboard_reports_replay_without_replacing_gameplay_times(self):
        board = "8 1\nzh zh zh zh -- -- -- --\nfree -- USED USED\n"
        case_id = sha256(board.encode()).hexdigest()
        with TemporaryDirectory() as temp:
            database = Path(temp) / "stats.sqlite3"
            with closing(History(database)) as history:
                history.record(dict(run_id="r1", deal=1, time="2026-12-07T00:00:00", outcome="won",
                                    opening_board=board, opening_ms=42))
            self.assertIsNone(snapshot(database)["production_replay"])
            with closing(RouteHistory(database)) as history:
                history.remember_boards([{"case_id": case_id, "board": board, "sources": []}])
                path = ["collect zh -> free0"]
                history.save(case_id, "deep-search", 600_000, 0, "optimal", path, {})
                history.save(case_id, "dll:new", 500, 0, "partial", path,
                             dict(source="production_replay", batch_id="batch", batch_total=2,
                                  first_solution_ms=5, refinement_ms=500, saved_moves=3))
            data = snapshot(database)
            self.assertEqual(data["rows"][0]["first_search_ms"], 42)
            replay = data["production_replay"]
            self.assertEqual((replay["processed"], replay["total"], replay["solved"], replay["proved"],
                              replay["matched_optimum"], replay["first_median_ms"], replay["saved_moves"]),
                             (1, 2, 1, 0, 1, 5, 3))


if __name__ == "__main__":
    unittest.main()
