import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from cv import autoplay as a
from gui_app import play_session as session
from storage.run_log import RunLog
from cppSolver.solver_dll import ExhaustedPhase, FoundSolution, HybridStats, Result, SearchMetrics, Status, WatchedSolver


class ImmediateEvent(Event):
    def wait(self, timeout=None):
        return self.is_set()


class OvernightTest(unittest.TestCase):
    def test_win_transition_waits_for_the_button_after_the_board_clears(self):
        blank = a.Board(((),) * 8, (a.EMPTY,) * 3)
        new_board = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY,) * 3)
        button_ready = np.zeros((*a.FRAME_SIZE, 3), dtype=np.uint8)
        button_hidden = button_ready.copy()
        button_hidden[session.NEW_GAME_LABEL] = 255
        dealt = button_ready.copy()
        frames = iter((button_hidden, button_ready))
        game = Mock(last_frame=button_hidden)
        clock = [0.0]
        timing = {}

        def frame():
            game.last_frame = next(frames, dealt)
            return game.last_frame

        def click(*args):
            self.assertIs(game.last_frame, button_ready)

        game.frame.side_effect = frame
        game.gesture.side_effect = click
        with (
            patch.object(a, "recognize", side_effect=lambda image, **_: new_board if image is dealt else blank),
            patch.object(session.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(session.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)),
        ):
            observed = session.start_next(game, ImmediateEvent(), button_ready[session.NEW_GAME_LABEL], blank,
                                          True, Mock(), timing=timing)
        self.assertEqual(observed, new_board)
        self.assertEqual(timing["win_reset_frames"], 2)
        self.assertEqual(game.gesture.call_count, 1)

    def test_error_timeout_and_no_solution_leave_evidence_and_continue(self):
        board = a.Board((("zh",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        won = a.Board(((),) * 8, (a.USED,) * 3)
        solved = Result(Status.SOLVED, "FOUND 1\ncollect zh -> free0\n", 1.5)
        replies = iter((RuntimeError("injected solver failure"), Result(Status.TIMED_OUT, "TIMEOUT\n", 20_000),
                        Result(Status.MEMORY_LIMIT, "MEMORY_LIMIT\n", 200),
                        Result(Status.NO_SOLUTION, "NO_SOLUTION\n", 2), solved))

        class Solver:
            def solve(self, *_):
                reply = next(replies)
                if isinstance(reply, Exception):
                    raise reply
                return reply

        class Game:
            def __init__(self):
                self.last_frame = cv2.imread(str(a.const.REFERENCE_IMAGE))
                self.last_frame_at = "test frame"
                self.clicks = 0
                self.state = board
                self.restore_calls = 0

            def frame(self):
                return self.last_frame

            def close(self):
                pass

            def restore_foreground(self):
                self.restore_calls += 1
                if self.restore_calls == 2:
                    raise RuntimeError("injected focus failure")

            def gesture(self, *_):
                self.clicks += 1
                self.state = board

            def perform(self, *_):
                self.state = won

        game = Game()
        notices = []
        with TemporaryDirectory() as temp:
            log = RunLog(temp)
            with (
                patch.object(a, "ForegroundGame", return_value=game),
                patch.object(a, "read_board", side_effect=lambda g, **_: g.state),
                patch.object(a, "wait_for_effect", side_effect=lambda g, *_, **__: g.state),
                patch.object(session, "wait_for_deal", return_value=board),
            ):
                session.run_session(Solver(), 5, ImmediateEvent(),
                                    lambda kind, value: notices.append((kind, value)), log)

            outcomes = [value[0] for kind, value in notices if kind == "outcome"]
            self.assertEqual(outcomes, ["error", "no_solution", "no_solution", "no_solution", "won"])
            reasons = [value[2] for kind, value in notices if kind == "outcome"]
            self.assertEqual(reasons, [None, "timeout", "memory_limit", "exhausted", None])
            self.assertEqual(game.clicks, 4)
            events = [json.loads(line) for line in log.events.read_text(encoding="utf-8").splitlines()]
            failures = {event["no_solution_reason"] or event["outcome"]: log.path / event["folder"]
                        for event in events if event["event"] == "failure"}
            self.assertEqual(set(failures), {"error", "timeout", "memory_limit", "exhausted", "recovery"})
            self.assertTrue((failures["error"] / "last-game-frame.png").is_file())
            self.assertIn("injected solver failure", (failures["error"] / "traceback.txt").read_text())
            self.assertEqual((failures["error"] / "input.txt").read_text(), board.solver_input())
            self.assertEqual([event["opening_board"] for event in events if event["event"] == "deal_end"],
                             [board.solver_input()] * 5)
            won_record = next(event for event in events if event["event"] == "deal_end" and event["outcome"] == "won")
            self.assertEqual(won_record["opening_solution"], ["collect zh -> free0"])
            exhausted_record = next(event for event in events if event.get("event") == "deal_end" and
                                    event.get("no_solution_reason") == "exhausted")
            self.assertIsNone(exhausted_record["opening_ms"])
            self.assertEqual(exhausted_record["elapsed_ms"], 2)
            self.assertEqual(events[-1]["event"], "session_end")
            self.assertEqual(events[-1]["completed"], 5)

    def test_preview_uses_saved_metrics_without_moving_or_starting_a_new_game(self):
        board = a.Board((("zh",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        game = Mock(last_frame=None, last_frame_at=None)
        solver = Mock()
        metrics = SearchMetrics(hash_entries=100, peak_memory_bytes=2**20, max_depth=7, workers=10,
                                first_solution_ms=12, refinement_ms=43, saved_moves=29)
        solutions = (FoundSolution(30, 100, 2**20, 12), FoundSolution(1, 150, 2**21, 40))
        solver.solve.return_value = Result(Status.SOLVED, "FOUND 1\ncollect zh -> free0\n", 55, metrics,
                                           solutions, ExhaustedPhase.REFINEMENT,
                                           HybridStats(used_gpu=True, gpu_fallback=True, gpu_max_kernel_ms=56.2))
        publish = Mock()
        with (
            TemporaryDirectory() as temp,
            patch.object(a, "ForegroundGame", return_value=game),
            patch.object(session, "wait_for_deal", return_value=board),
        ):
            log = RunLog(temp)
            session.preview_deal(solver, Event(), publish, log)
            events = [json.loads(line) for line in log.events.read_text(encoding="utf-8").splitlines()]
        solve_event = next(row for row in events if row["event"] == "solve_result")
        self.assertEqual(solve_event["elapsed_ms"], 55)
        self.assertEqual(solve_event["search_metrics"]["hash_entries"], 100)
        self.assertEqual(solve_event["search_metrics"]["saved_moves"], 29)
        self.assertEqual([item["steps"] for item in solve_event["solutions"]], [30, 1])
        self.assertEqual(solve_event["exhausted_phase"], ExhaustedPhase.REFINEMENT)
        self.assertEqual(solve_event["used_gpu"], 1)
        self.assertTrue(solve_event["gpu_fallback"])
        self.assertEqual(solve_event["gpu_max_kernel_ms"], 56.2)
        publish.assert_any_call("time", 12)
        publish.assert_any_call("metrics", solve_event["search_metrics"])
        publish.assert_any_call("solutions", (solutions, ExhaustedPhase.REFINEMENT))
        self.assertFalse(any(row["event"] == "deal_end" for row in events))
        game.perform.assert_not_called()
        game.gesture.assert_not_called()
        self.assertTrue(any(call.args[0] == "preview_outcome" for call in publish.call_args_list))

    def test_retry_solves_the_fresh_board_before_sending_another_move(self):
        before = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        drag = ("move", "col3", "free0", 1)
        collect = ("collect", "bai", "free0")
        after = a.planned_effect(before, ("move", "col3", "col4", 1))
        won = a.planned_effect(after, collect)
        solver = Mock()
        solver.solve.side_effect = [
            Result(Status.SOLVED, "FOUND 2\nmove col3 -> free0\ncollect bai -> free0\n", 2),
            Result(Status.SOLVED, "FOUND 1\ncollect bai -> free0\n", 3),
        ]
        game, trace = Mock(), session.DealTrace(7)
        with (
            patch.object(a, "read_board", side_effect=[before, after]),
            patch.object(a, "wait_for_effect", side_effect=[RuntimeError("verification missed the drop"), won]),
            patch.object(session, "wait_for_deal", return_value=after),
        ):
            outcome, elapsed, final = session.play_deal(
                game, before, solver, Event(), Mock(), trace=trace
            )
        self.assertEqual((outcome, elapsed, final), ("won", 5, won))
        self.assertEqual(trace.retries, 1)
        self.assertEqual(trace.opening_ms, 2)
        self.assertEqual(trace.selected_steps, 2)
        self.assertEqual(solver.solve.call_args_list[1].args[0], after.solver_input())
        self.assertEqual([call.args[0] for call in game.perform.call_args_list], [drag, collect])

    def test_missed_drops_reuse_original_plan_without_consuming_retries(self):
        board = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        won = a.planned_effect(board, ("collect", "bai", "free0"))
        game, solver = Mock(), Mock()
        solver.solve.return_value = Result(Status.SOLVED, "FOUND 1\ncollect bai -> free0\n", 1)
        trace = session.DealTrace(1)
        with (
            patch.object(a, "read_board", return_value=board),
            patch.object(a, "wait_for_effect", side_effect=[RuntimeError("the board did not change")] * 6 + [won]),
            patch.object(session, "wait_for_deal", return_value=board) as reread,
        ):
            outcome, _, _ = session.play_deal(game, board, solver, ImmediateEvent(), Mock(), trace=trace)
        self.assertEqual(outcome, "won")
        self.assertEqual(trace.retries, 0)
        self.assertEqual(reread.call_count, 6)
        self.assertEqual(solver.solve.call_count, 1)
        self.assertEqual(game.perform.call_count, 7)

    def test_missed_drag_retries_with_conservative_timing(self):
        board = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        drag = ("move", "col0", "free0", 1)
        moved = a.planned_effect(board, drag)
        won = a.planned_effect(moved, ("collect", "bai", "free0"))
        game, solver = Mock(), Mock()
        solver.solve.return_value = Result(Status.SOLVED, "FOUND 2\nmove col0 -> free0\ncollect bai -> free0\n", 1)
        game.perform.side_effect = [None, 510.0, 140.0]
        journal = Mock()
        with (
            patch.object(a, "read_board", side_effect=[board, board]) as read,
            patch.object(a, "wait_for_effect", side_effect=[a.InputInterrupted("unchanged"), moved, won]),
            patch.object(session, "wait_for_deal", return_value=board),
        ):
            outcome, _, _ = session.play_deal(game, board, solver, ImmediateEvent(), Mock(), journal=journal)
        self.assertEqual(outcome, "won")
        self.assertEqual(solver.solve.call_count, 1)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(game.perform.call_args_list[1].args, (drag, board))
        self.assertEqual(game.perform.call_args_list[1].kwargs, {"conservative_drag": True})
        final_timing = journal.event.call_args.kwargs["timing"]
        self.assertEqual(final_timing["observe_ms"], 0)
        self.assertEqual(final_timing["release_to_press_ms"], 140)
        retry = next(call.kwargs for call in journal.event.call_args_list if call.args == ("step_unchanged",))
        self.assertEqual(retry["retry_delay_ms"], 150)

    def test_unexpected_board_changes_are_replanned_at_most_five_times(self):
        board = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        changed = a.planned_effect(board, ("move", "col3", "col4", 1))
        sightings = [changed, board, changed, board, changed, board]
        game, solver = Mock(), Mock()
        solver.solve.return_value = Result(Status.SOLVED, "FOUND 1\ncollect bai -> free0\n", 1)
        with (
            patch.object(a, "read_board", side_effect=[board, *sightings]),
            patch.object(a, "wait_for_effect", side_effect=RuntimeError("unexpected board")),
            patch.object(session, "wait_for_deal", side_effect=sightings) as reread,
        ):
            with self.assertRaisesRegex(RuntimeError, "5 次重试"):
                session.play_deal(game, board, solver, Event(), Mock())
        self.assertEqual(reread.call_count, 6)
        self.assertEqual(solver.solve.call_count, 6)
        self.assertEqual(game.perform.call_count, 6)

    def test_retry_does_not_send_a_move_if_the_fresh_board_has_no_solution(self):
        board = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        changed = a.planned_effect(board, ("move", "col3", "col4", 1))
        game, solver = Mock(), Mock()
        solver.solve.side_effect = [
            Result(Status.SOLVED, "FOUND 1\ncollect bai -> free0\n", 1),
            Result(Status.NO_SOLUTION, "NO_SOLUTION\n", 2),
        ]
        with (
            patch.object(a, "read_board", return_value=board),
            patch.object(a, "wait_for_effect", side_effect=RuntimeError("unexpected board")),
            patch.object(session, "wait_for_deal", return_value=changed),
        ):
            outcome, elapsed, _ = session.play_deal(game, board, solver, Event(), Mock())
        self.assertEqual((outcome, elapsed), ("no_solution", 3))
        self.assertEqual(game.perform.call_count, 1)

    def test_final_move_can_be_verified_after_the_win_animation_clears_the_table(self):
        before = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        blank = a.Board(((),) * 8, (a.EMPTY,) * 3)
        move = ("collect", "bai", "free0")
        won = a.planned_effect(before, move)
        previous_frame = np.full((*a.FRAME_SIZE, 3), 45, np.uint8)
        next_frame = previous_frame.copy()
        cv2.putText(previous_frame, "14049", (218, 768), cv2.FONT_HERSHEY_SIMPLEX, .5, (155,) * 3, 1)
        cv2.putText(next_frame, "14050", (218, 768), cv2.FONT_HERSHEY_SIMPLEX, .5, (155,) * 3, 1)
        game = Mock(last_frame=previous_frame)
        game.frame.return_value = next_frame
        with patch.object(a, "recognize", return_value=blank):
            actual = a.wait_for_effect(game, before, won, move, stop=Event())
        self.assertEqual(actual, won)

    def test_resume_on_the_same_board_keeps_the_opening_time(self):
        before = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY, a.USED, a.USED))
        won = a.planned_effect(before, ("collect", "bai", "free0"))
        resume = session.DealTrace(4, observed=before, opening_ms=2, elapsed_ms=7, retries=1)
        solver = Mock()
        solver.solve.return_value = Result(Status.SOLVED, "FOUND 1\ncollect bai -> free0\n", 3)
        game, publish = Mock(), Mock()
        with (
            TemporaryDirectory() as temp,
            patch.object(a, "ForegroundGame", return_value=game),
            patch.object(session, "wait_for_deal", return_value=before),
            patch.object(a, "read_board", return_value=before),
            patch.object(a, "wait_for_effect", return_value=won),
        ):
            session.run_session(solver, 1, Event(), publish, RunLog(temp), resume)
        result = next(call.args[1] for call in publish.call_args_list if call.args[0] == "record")
        self.assertEqual((result["opening_ms"], result["elapsed_ms"], result["retries"]), (2, 10, 1))

    def test_reopen_waits_through_a_blocked_button_and_recovers_an_already_dealt_board(self):
        old = a.Board(((),) * 8, (a.EMPTY,) * 3)
        new = a.Board((("bai",),) * 4 + ((),) * 4, (a.EMPTY,) * 3)
        trace = session.DealTrace(1, observed=old, retries=3)
        game = Mock(last_frame=None, last_frame_at=None)
        attempts = []

        def start_next(game, stop, label, previous, won, remember, *, timing=None):
            attempts.append(previous)
            if len(attempts) == 1:
                raise RuntimeError("新游戏按钮被遮挡")
            remember(old)
            raise session.BoardUnavailable("新牌面暂时不可见")

        with TemporaryDirectory() as temp:
            log = RunLog(temp)
            with (
                patch.object(session, "start_next", side_effect=start_next),
                patch.object(session, "wait_for_deal", return_value=new) as observe,
            ):
                result = session.recover_next(game, ImmediateEvent(), None, trace, False, log, Mock())
        self.assertEqual(result, new)
        self.assertEqual(trace.retries, 3)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(observe.call_args.kwargs["previous"], old)

    def test_watchdog_terminates_a_hung_solver_process(self):
        real_popen = subprocess.Popen
        spawned = []

        def start_hung_worker(_command, **kwargs):
            child = real_popen([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)
            spawned.append(child)
            return child

        with patch("cppSolver.solver_dll.subprocess.Popen", side_effect=start_hung_worker):
            result = WatchedSolver(Path(__file__)).solve("8 0\n", timeout_ms=1)
        self.assertEqual(result.status, Status.TIMED_OUT)
        self.assertIn("watchdog", result.text)
        self.assertIsNotNone(spawned[0].poll())


if __name__ == "__main__":
    unittest.main()
