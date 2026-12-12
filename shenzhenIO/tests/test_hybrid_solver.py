import json
import ctypes as ct
import os
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from cppSolver.benchmarks.apply_replay_to_deals import apply_replay, backup_database
from cppSolver.benchmarks.replay_validation import verify_route
from cppSolver.solver_dll import (
    Backend, CancelCallback, CudaInfo, DEFAULT_DLL, ExhaustedPhase, FoundSolution, HybridStats, MemoryPreset,
    NativeResult, Result, SearchMetrics, Solver, Status, WatchedSolver, probe_cuda,
)
from storage.timing_history import History


DLL = Path(os.getenv("SHENZHEN_TEST_DLL", DEFAULT_DLL))
BOARD = """8 5
g4 g7 zh b3 g3 r5 fa g6
fa b7 fa bai b4 r2 bai g8
b9 g2 g1 g5 r8 g9 bai zh
r1 -- r7 b8 r3 r6 b2 r9
fa -- zh b6 bai b5 r4 zh
free -- -- --
"""
NO_SOLUTION_BOARD = "8 1\nbai -- -- -- -- -- -- --\nfree -- -- --\n"


class SolverStorageTests(unittest.TestCase):
    def test_live_record_and_both_replay_outcomes(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            db, backup, replay = (root / name for name in ("stats.sqlite3", "backup.sqlite3", "replay.jsonl"))
            boards = (BOARD, NO_SOLUTION_BOARD)
            with closing(History(db)) as history:
                for i, board in enumerate(boards, 1):
                    history.record(dict(run_id="test", deal=i, time="test", outcome="won" if i == 1 else "no_solution",
                                        opening_board=board,
                                        solver_backend="cpu", solver_memory_preset="low_memory", used_gpu=0))
            rows = [
                dict(case_id=sha256(board.encode()).hexdigest(), status=status, elapsed_ms=35, metrics={},
                     solver_backend="cuda_hybrid", solver_memory_preset="perf", used_gpu=1 - i,
                     path_verified=i == 0, result="FOUND 0\n" if i == 0 else "NO_SOLUTION\n")
                for i, (board, status) in enumerate(zip(boards, ("SOLVED", "NO_SOLUTION")))
            ]
            replay.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            backup_database(db, backup)
            result = apply_replay(db, replay, backup, require_verified=True, preexisting_backup=True)
            self.assertEqual((result["solved"], result["no_solution"]), (1, 1))
            query = "SELECT solver_backend, solver_memory_preset, used_gpu FROM deals ORDER BY deal"
            with closing(sqlite3.connect(backup)) as conn:
                self.assertEqual(conn.execute(query).fetchall(), [("cpu", "low_memory", 0)] * 2)
            with closing(History(db)) as history:
                self.assertEqual(history.db.execute(query).fetchall(),
                                 [("cuda_hybrid", "perf", 1), ("cuda_hybrid", "perf", 0)])
            with self.assertRaisesRegex(ValueError, "changed since the pre-replay backup"):
                apply_replay(db, replay, backup, require_verified=True, preexisting_backup=True)

    def test_verifier_rejects_self_move(self):
        with self.assertRaisesRegex(ValueError, "Source equals destination"):
            verify_route("FOUND 1\nmove col0 -> col0\n", BOARD)


@unittest.skipUnless(DLL.is_file(), "Native solver DLL not built")
class NativeHybridTests(unittest.TestCase):
    def test_warm_cuda_reports_host_phase_peaks(self):
        if not probe_cuda(DLL).available:
            self.skipTest("CUDA companion unavailable")
        with closing(Solver(DLL)) as solver:
            self.assertTrue(solver.warmup_cuda())
            for frontier in (0, 1, 0):
                result = solver.solve(BOARD, backend=Backend.CUDA_HYBRID, handoff_frontier=frontier)
                self.assertEqual(result.status, Status.SOLVED)
                self.assertEqual(result.hybrid.used_gpu, frontier == 1)
                for peak in (result.metrics.first_peak_memory_bytes, result.metrics.refinement_peak_memory_bytes):
                    self.assertGreater(peak, 0)
                    self.assertLess(peak, 512 * 2**20)

    def test_legacy_solve_abi(self):
        with closing(Solver(DLL)) as solver:
            native = NativeResult()
            try:
                status = solver._dll.shenzhen_solve(BOARD.encode(), 20_000, CancelCallback(), None, ct.byref(native))
                self.assertEqual(status, Status.SOLVED)
                self.assertEqual(verify_route(ct.string_at(native.text).decode(), BOARD), 20)
            finally:
                solver._dll.shenzhen_free(native.text)

    def test_pure_cpu_degradation_and_new_c_abi(self):
        with TemporaryDirectory() as temp:
            no_cuda = Path(temp) / DLL.name
            shutil.copyfile(DLL, no_cuda)
            self.assertFalse(probe_cuda(no_cuda).available)
            for preset in MemoryPreset:
                with closing(WatchedSolver(no_cuda, backend=Backend.CUDA_HYBRID, memory_preset=preset,
                                           handoff_frontier=1)) as solver:
                    result = solver.solve(BOARD)
                    self.assertEqual((result.status, result.exhausted_phase), (Status.SOLVED, ExhaustedPhase.REFINEMENT))
                    self.assertEqual(verify_route(result.text, BOARD), 20)
                    self.assertFalse(result.hybrid.used_gpu)
                    self.assertEqual(result.solver_metadata()["solver_memory_preset"], preset.storage_name)

    def test_worker_reuse_and_restart(self):
        with closing(WatchedSolver(DLL)) as solver:
            self.assertEqual(solver.solve(BOARD).status, Status.SOLVED)
            original = solver._process
            self.assertEqual(solver.solve(BOARD).status, Status.SOLVED)
            self.assertIs(original, solver._process)
            stop = Event()
            stop.set()
            self.assertEqual(solver.solve(BOARD, stop=stop).status, Status.CANCELLED)
            original.kill()
            original.wait()
            self.assertEqual(solver.solve(BOARD).status, Status.SOLVED)
            self.assertIsNot(original, solver._process)

    def test_gpu_handoff_both_presets(self):
        if not probe_cuda(DLL).available:
            self.skipTest("CUDA companion unavailable")
        with closing(Solver(DLL)) as solver:
            self.assertTrue(solver.warmup_cuda())
            for preset in MemoryPreset:
                result = solver.solve(BOARD, backend=Backend.CUDA_HYBRID, memory_preset=preset, handoff_frontier=1)
                self.assertTrue(result.hybrid.used_gpu)
                self.assertFalse(result.hybrid.gpu_fallback)
                self.assertGreater(result.hybrid.gpu_max_kernel_ms, 0)
                self.assertLess(result.hybrid.gpu_max_kernel_ms, 55)
                self.assertEqual(verify_route(result.text, BOARD), 20)
                self.assertEqual(result.exhausted_phase, ExhaustedPhase.REFINEMENT)


@unittest.skipUnless(sys.platform == "win32", "GUI uses Windows hotkeys")
class GuiSolverSelectionTests(unittest.TestCase):
    def test_default_selection_with_and_without_cuda(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 unavailable")
        from gui_app import window

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temp, patch.object(window.ct.windll.user32, "RegisterHotKey", return_value=0):
            for info, expected in ((CudaInfo(reason="missing DLL"), Backend.CPU),
                                   (CudaInfo(available=True, device_name="CUDA test device"), Backend.CUDA_HYBRID)):
                with self.subTest(available=info.available), patch.object(window, "probe_cuda", return_value=info):
                    gui = window.Window(DLL, Path(temp) / "history.sqlite3")
                    self.assertTrue(gui.history_loader.wait(5000))
                    self.assertTrue(gui.cuda_loader.wait(5000))
                    app.processEvents()
                    self.assertEqual(gui.backend.currentData(), expected)
                    self.assertEqual(gui.backend.isEnabled(), info.available)
                    self.assertEqual(gui.memory_preset.currentData(), MemoryPreset.PERF)
                    gui.close()

    def test_solving_flow_tracks_stages_and_gpu_handoff(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 unavailable")
        from gui_app import window

        app = QApplication.instance() or QApplication([])
        flow = window.SolutionList()
        stats = window.DealStatistics()
        flow.begin_solve({"solver_backend": "cuda_hybrid", "solver_memory_preset": "perf"})
        self.assertEqual(flow.count(), 1)
        self.assertIn("CUDA 混合 · 高性能版", flow.item(0).text())

        result = Result(
            status=Status.SOLVED,
            text="FOUND 20\n",
            elapsed_ms=45.5,
            metrics=SearchMetrics(
                hash_entries=1200, peak_memory_bytes=20 * 2**20,
                first_solution_ms=0.8, refinement_ms=44.7, saved_moves=6,
                refinement_hash_entries=120_000, refinement_peak_memory_bytes=80 * 2**20,
            ),
            solutions=(
                FoundSolution(26, 1200, 20 * 2**20, 0.8),
                FoundSolution(20, 121_200, 80 * 2**20, 45.5),
            ),
            exhausted_phase=ExhaustedPhase.REFINEMENT,
            hybrid=HybridStats(
                used_gpu=True, gpu_fallback=False,
                cpu_pre_handoff_ms=5.2, handoff_transfer_ms=1.1,
                gpu_search_ms=38.4, gpu_hash_entries=115_000,
                gpu_vram_bytes=256 * 2**20, gpu_max_kernel_ms=9.3,
            ),
            backend=Backend.CUDA_HYBRID,
            memory_preset=MemoryPreset.PERF,
        )
        stats.show_metrics(dict(workers=8, hash_entries=1200, first_peak_memory_bytes=20 * 2**20,
                                max_depth=26, refinement_ms=44.7, refinement_solutions=1,
                                refinement_hash_entries=120_000, refinement_peak_memory_bytes=80 * 2**20,
                                saved_moves=6))
        stats.show_hybrid(result.hybrid)
        self.assertEqual(stats.refinement["加时后峰值内存"].text(), "80.0 MiB")
        self.assertEqual(stats.refinement["加时峰值显存"].text(), "256.0 MiB")
        stats.show_hybrid(HybridStats(used_gpu=False))
        self.assertEqual(stats.refinement["加时峰值显存"].text(), "—")

        flow.show_result(result)
        lines = [flow.item(i).text() for i in range(flow.count())]
        self.assertEqual(len(lines), 4)
        self.assertIn("阶段1", lines[0])
        self.assertIn("交接至 CUDA", lines[1])
        self.assertIn("CUDA宽层求解", lines[2])
        self.assertIn("显存 256.0 MiB", lines[2])
        self.assertIn("20 步（省 6 步）", lines[3])
        self.assertIn("45.50 ms", lines[3])
        app.processEvents()
