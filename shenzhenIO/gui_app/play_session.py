"""Run consecutive foreground games using the native solver."""

from collections import deque
from contextlib import closing
from dataclasses import asdict, replace
import time
import traceback

import cv2
import numpy as np

from cv import autoplay as game_io
from storage.run_log import DealTrace, RunLog, timestamp
from cppSolver.solver_dll import ExhaustedPhase, NO_SOLUTION_REASONS, Status


SEARCH_BUDGET_MS = 20_000
DEAL_WATCHDOG_SECONDS = 180
MAX_DEAL_RETRIES = 5
NEW_GAME_POINT = (1228, 757)
NEW_GAME_LABEL = (slice(748, 770), slice(1190, 1268))
WIN_BLANK_STABILITY = 0.0
WIN_RESET_FIRST_PROBE = 1.20
DEAL_FIRST_PROBE = 3.80
REASON_LABELS = {"exhausted": "搜索空间已穷尽", "timeout": "求解超时",
                 "memory_limit": "达到内存保护上限"}


def cleared(board):
    return game_io.is_cleared(board)


def blank(board):
    return board is not None and not any(board.columns) and all(
        card == game_io.EMPTY for card in board.free
    )


class BoardUnavailable(RuntimeError):
    pass


def wait_for_deal(game, stop, *, previous=None, empty=False, new=False, timeout=10, stable_for=0.35,
                  first_probe=0.0, timing=None, frame_ready=None):
    deadline = time.monotonic() + timeout
    last = None
    stable_since = 0.0
    if first_probe:
        delay = min(first_probe, max(0.0, timeout - 0.10))
        if stop is None:
            time.sleep(delay)
        else:
            stop.wait(delay)
    while time.monotonic() < deadline:
        game_io.check_stop(stop)
        if timing is not None:
            timing["frames"] = timing.get("frames", 0) + 1
        try:
            frame = game.frame()
            board = game_io.recognize(frame, allow_empty=True)
        except ValueError:
            board = None
        is_blank = blank(board)
        if empty and not is_blank:
            board = None
        if new and (is_blank or board == previous or
                    (board is not None and not all(cell == game_io.EMPTY for cell in board.free))):
            board = None
        if board is not None and frame_ready is not None and not frame_ready(frame):
            board = None

        now = time.monotonic()
        if board != last:
            stable_since, last = now, board
        if board is not None and now - stable_since >= stable_for:
            return board
        time.sleep(0.10)
    raise BoardUnavailable("没有读到稳定的纸牌局面。请确认游戏处于纸牌页面。")


def start_next(game, stop, reference, previous, won, remember, *, timing=None):
    def new_game_button_visible(image):
        actual = image[NEW_GAME_LABEL].astype(np.int16)
        return np.mean(np.max(np.abs(actual - reference), axis=2) > 25) <= 0.20

    if won:
        # If the final verification still showed the cleared tableau, let
        # the win screen reset before taking the first new screenshot.
        first_probe = WIN_RESET_FIRST_PROBE
        if first_probe and game.last_frame is not None:
            try:
                if blank(game_io.recognize(game.last_frame, allow_empty=True)):
                    first_probe = 0.0
            except ValueError:
                pass
        reset_timing = {}
        wait_for_deal(game, stop, empty=True, stable_for=WIN_BLANK_STABILITY,
                      first_probe=first_probe, timing=reset_timing, frame_ready=new_game_button_visible)
        if timing is not None:
            timing["win_reset_frames"] = reset_timing["frames"]
    image = game.last_frame if won else game.frame()
    if not new_game_button_visible(image):
        raise RuntimeError("无法确认「新游戏」按钮。请确认没有其他窗口或弹窗遮挡。")

    try:
        previous = game_io.recognize(image, allow_empty=True)
    except ValueError:
        pass
    game_io.check_stop(stop)
    remember(previous)
    game.gesture(NEW_GAME_POINT, NEW_GAME_POINT)
    deal_timing = {}
    board = wait_for_deal(game, stop, previous=previous, new=True, first_probe=DEAL_FIRST_PROBE, timing=deal_timing)
    if timing is not None:
        timing["deal_frames"] = deal_timing["frames"]
    return board


def reobserve(game, stop, trace, journal, publish):
    while True:
        game_io.check_stop(stop)
        try:
            game.restore_foreground()
            return wait_for_deal(game, stop)
        except game_io.StopRequested:
            raise
        except Exception as error:
            if journal:
                journal.event("observation_wait", deal=trace.number, step=trace.step, message=str(error))
            publish("recovery", f"等待牌面稳定。{error}")
            stop.wait(2)


def log_search(result, trace, journal, publish, *, wall_ms=None):
    trace.elapsed_ms += result.elapsed_ms
    trace.search_metrics = asdict(result.metrics)
    trace.no_solution_reason = NO_SOLUTION_REASONS.get(result.status)
    solver_fields = result.solver_metadata()
    if trace.solver_backend is None:
        trace.solver_backend = solver_fields["solver_backend"]
        trace.solver_memory_preset = solver_fields["solver_memory_preset"]
    trace.used_gpu = bool(trace.used_gpu or result.hybrid.used_gpu)
    if trace.opening_ms is None and result.status == Status.SOLVED:
        first = result.metrics.first_solution_ms
        trace.opening_ms = result.elapsed_ms if first is None else first
        publish("time", trace.opening_ms)
    if journal:
        backend_details = asdict(result.hybrid) | solver_fields
        journal.event("solve_result", deal=trace.number, status=result.status.name,
                      elapsed_ms=result.elapsed_ms, wall_ms=wall_ms, total_ms=trace.elapsed_ms,
                      no_solution_reason=trace.no_solution_reason,
                      search_metrics=trace.search_metrics,
                      **backend_details,
                      solutions=[asdict(item) for item in result.solutions],
                      exhausted_phase=int(result.exhausted_phase))
    publish("metrics", trace.search_metrics)
    publish("solutions", (result.solutions, result.exhausted_phase))
    publish("solve_flow", result)


def play_deal(game, board, solver, stop, publish, *, trace=None, journal=None, confirm_stable_ms=0):
    trace = trace if trace is not None else DealTrace(1)
    trace.initial = trace.initial or board
    trace.observed = trace.model = board
    deadline = time.monotonic() + DEAL_WATCHDOG_SECONDS
    verified_boards = {board}
    plan = deque()
    performed_lines = []
    unchanged = 0
    reuse_verified_board = False
    while True:
        game_io.check_stop(stop)
        if cleared(board):
            return "won", trace.elapsed_ms, board
        if time.monotonic() >= deadline:
            raise RuntimeError("单局回放超过 3 分钟，跳过本局。")

        if not plan:
            reuse_verified_board = False
            remaining = int(SEARCH_BUDGET_MS - trace.elapsed_ms)
            if remaining <= 0:
                trace.no_solution_reason = "timeout"
                trace.reason = "本局累计求解时间已达到 20 秒。"
                publish("plan", ("TIMEOUT", *performed_lines))
                return "no_solution", trace.elapsed_ms, board
            trace.stage = "solving"
            publish("phase", "正在求解")
            publish("solve_begin", (session_solver_metadata(solver), bool(performed_lines)))
            if journal:
                journal.event("solve_begin", deal=trace.number, budget_ms=remaining)
            search_started = time.monotonic()
            result = solver.solve(board.solver_input(), remaining, stop)
            game_io.check_stop(stop)
            log_search(result, trace, journal, publish, wall_ms=(time.monotonic() - search_started) * 1000)
            if trace.no_solution_reason:
                publish("plan", (*result.text.splitlines(), *performed_lines))
                trace.reason = f"{REASON_LABELS[trace.no_solution_reason]}。{result.text.strip()}"
                return "no_solution", trace.elapsed_ms, board
            if result.status != Status.SOLVED:
                raise RuntimeError(result.text or "DLL 求解失败。")

            header, *lines = result.text.splitlines()
            if header != f"FOUND {len(lines)}" or not lines:
                raise RuntimeError("求解器未返回可执行的操作。")
            if trace.selected_steps is None:
                trace.selected_steps = len(lines)
            plan.extend((line, game_io.parse_move(line)) for line in lines)
            if board == trace.initial and trace.opening_solution is None:
                trace.opening_solution = tuple(lines)
                trace.opening_optimal_found = (result.exhausted_phase == ExhaustedPhase.REFINEMENT)
                if result.exhausted_phase == ExhaustedPhase.REFINEMENT:
                    trace.opening_solution_search = "exhausted"
                elif result.metrics.refinement_ms is not None:
                    trace.opening_solution_search = "unfinished"
            all_lines = (*performed_lines, *lines)
            trace.plan = (f"FOUND {len(all_lines)}", *all_lines)
            publish("plan", trace.plan)

        line, move = plan[0]
        trace.step, trace.action = len(performed_lines) + 1, line
        started = time.monotonic()
        step_timing = {}
        intended = steady = counter = None
        needs_observation = not reuse_verified_board
        reuse_verified_board = False
        try:
            step_timing["observe_ms"] = 0.0
            if needs_observation:
                trace.stage = "read_before_step"
                current = game_io.read_board(game, stop=stop)
                step_timing["observe_ms"] = (time.monotonic() - started) * 1000
                trace.observed = current
                if current != board:
                    if not game_io.same_after_auto(board, current):
                        raise RuntimeError("牌面在执行前发生了意外变化。")
                    board = current
                    plan.clear()
                    publish("board", board)
                    continue

            trace.stage = "execute_step"
            intended = game_io.planned_effect(board, move)
            trace.model = steady = game_io.model_auto(intended)
            game_io.check_stop(stop)
            publish("step", trace.step)
            if journal:
                journal.event("step_begin", deal=trace.number, step=trace.step, action=line)
            counter = game_io.win_marker(getattr(game, "last_frame", None))
            trace.stage = "input_step"
            input_started = time.monotonic()
            conservative_drag = bool(unchanged and move[0] == "move")
            step_timing["conservative_drag"] = conservative_drag
            try:
                if conservative_drag:
                    gap_ms = game.perform(move, board, conservative_drag=True)
                else:
                    gap_ms = game.perform(move, board)
                if performed_lines and gap_ms is not None:
                    step_timing["release_to_press_ms"] = gap_ms
            finally:
                step_timing["input_ms"] = (time.monotonic() - input_started) * 1000
            publish("board", steady)
            trace.stage = "verify_step"
            verify_started = time.monotonic()
            verification = {}
            try:
                board = game_io.wait_for_effect(game, board, intended, move, stop=stop, timing=verification,
                                                confirm_stable_ms=confirm_stable_ms)
                reuse_verified_board = board == steady
            finally:
                step_timing["verify_ms"] = (time.monotonic() - verify_started) * 1000
                step_timing["verification"] = verification
        except game_io.StopRequested:
            raise
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            stack = traceback.format_exc() if journal else None
            recovery_started = time.monotonic()
            observed = reobserve(game, stop, trace, journal, publish)
            recovery_elapsed = time.monotonic() - recovery_started
            deadline += recovery_elapsed
            step_timing["recovery_ms"] = recovery_elapsed * 1000
            if journal:
                journal.event("step_recovery", deal=trace.number, step=trace.step, action=line,
                              stage=trace.stage, timing=step_timing)
            if (steady is not None and blank(observed) and cleared(steady)
                    and game_io.win_marker_changed(counter, getattr(game, "last_frame", None))):
                observed = steady
            trace.observed = observed
            if (steady is not None and not blank(observed)
                    and game_io.matching_effect(board, intended, move, observed)):
                board = observed
                publish("board", board)
            elif blank(observed):
                trace.reason = "未能确认空桌之前的胜利结果。"
                return "interrupted", trace.elapsed_ms, observed
            elif observed == board and (trace.stage != "execute_step" and
                  (trace.stage != "input_step" or isinstance(error, game_io.InputInterrupted))):
                unchanged += 1
                delay = min(4, 0.15 * 2 ** min(5, unchanged - 1))
                if journal:
                    if unchanged == 1:
                        journal.failure(trace, "unchanged", message, game=game, stack=stack)
                    journal.event("step_unchanged", deal=trace.number, step=trace.step,
                                  action=line, attempts=unchanged, retry_delay_ms=delay * 1000, message=message)
                publish("board", board)
                publish("recovery", f"牌面未变化，继续尝试第 {trace.step} 步。")
                deadline += recovery_started - started + delay
                stop.wait(delay)
                continue
            else:
                if trace.retries >= MAX_DEAL_RETRIES:
                    raise RuntimeError(f"本局已用完 {MAX_DEAL_RETRIES} 次重试。{error}") from error
                trace.retries += 1
                if journal:
                    journal.failure(trace, "retry", message, game=game, stack=stack)
                publish("retry", (trace.number, trace.retries, MAX_DEAL_RETRIES))
                trace.observed = trace.model = board = observed
                publish("board", board)
                plan.clear()
                unchanged = 0
                continue

        plan.popleft()
        unchanged = 0
        trace.observed = board
        if board in verified_boards:
            raise RuntimeError("回放再次遇到相同牌面，跳过本局。")
        verified_boards.add(board)
        if journal:
            journal.event("step_verified", deal=trace.number, step=trace.step, action=line,
                          replan=board != steady, wall_ms=(time.monotonic() - started) * 1000,
                          timing=step_timing)
        performed_lines.append(line)
        if board != steady:
            plan.clear()
            publish("board", board)


def session_solver_metadata(solver):
    describe = getattr(type(solver), "solver_metadata", None)
    return describe(solver) if describe is not None else {}


def preview_deal(solver, stop, publish, journal):
    publish("log", str(journal.path))
    solver_fields = session_solver_metadata(solver)
    journal.event("session_start", mode="preview", **solver_fields)
    trace = DealTrace(1, used_gpu=False, **solver_fields)
    try:
        if not game_io.utils.templates:
            game_io.utils.load_templates()
        with closing(game_io.ForegroundGame(
            stop=stop, on_wait=lambda: publish("phase", "请切回游戏")
        )) as game:
            board = wait_for_deal(game, stop)
            if blank(board) or cleared(board):
                raise RuntimeError("请先在游戏中打开一局纸牌。")
            trace.initial = trace.observed = trace.model = board
            publish("preview_board", board)
            trace.stage = "solving"
            publish("phase", "正在判断是否有解")
            publish("solve_begin", (session_solver_metadata(solver), False))
            journal.event("solve_begin", deal=trace.number, budget_ms=SEARCH_BUDGET_MS)
            result = solver.solve(board.solver_input(), SEARCH_BUDGET_MS, stop)
            game_io.check_stop(stop)
            log_search(result, trace, journal, publish)
            trace.plan = tuple(result.text.splitlines())
            publish("plan", trace.plan)
            if result.status == Status.SOLVED:
                publish("preview_outcome", ("有解", "路线已显示，可以在游戏中手动操作。"))
            elif trace.no_solution_reason:
                reason = REASON_LABELS[trace.no_solution_reason]
                journal.failure(trace, "no_solution", f"{reason}。{result.text.strip()}", game=game)
                publish("preview_outcome", ("无解", reason))
            else:
                raise RuntimeError(result.text or "DLL 求解失败。")
    finally:
        journal.event("session_end", completed=0, stopped=stop.is_set())


def recover_next(game, stop, label, trace, won, journal, publish):
    retries = 0
    captured = set()
    clicked_from = None
    clicked_at = None
    started = time.monotonic()
    timing = {}

    def remember(board):
        nonlocal clicked_from, clicked_at
        clicked_from = board
        clicked_at = time.monotonic()

    while True:
        game_io.check_stop(stop)
        try:
            game.restore_foreground()
            board = None
            if clicked_from is not None:
                try:
                    board = wait_for_deal(game, stop, previous=clicked_from, new=True, timeout=1)
                except BoardUnavailable:
                    pass
            if board is None:
                board = start_next(game, stop, label, trace.observed, won=won, remember=remember, timing=timing)
            finished = time.monotonic()
            journal.event("new_deal_ready", after_deal=trace.number, retries=retries,
                          transition_ms=(finished - started) * 1000,
                          before_click_ms=(clicked_at - started) * 1000 if clicked_at is not None else None,
                          after_click_ms=(finished - clicked_at) * 1000 if clicked_at is not None else None,
                          timing=timing)
            return board
        except game_io.StopRequested:
            raise
        except Exception as exc:
            retries += 1
            won = False
            delay = min(15, 2 ** min(retries - 1, 4))
            message = f"{type(exc).__name__}: {exc}"
            journal.event("recovery_retry", after_deal=trace.number, retry=retries,
                          retry_in_seconds=delay, message=message)
            if message not in captured:
                journal.failure(replace(trace, stage="new_game"), "recovery", message,
                                game=game, stack=traceback.format_exc())
                captured.add(message)
            publish("recovery", f"暂时无法开下一局，{delay} 秒后重试。{exc}")
            stop.wait(delay)


def connect_game(stop, journal, publish, *, min_release_gap_ms=game_io.ReplayTiming.min_release_gap_ms):
    last_error = None
    while True:
        game_io.check_stop(stop)
        try:
            return game_io.ForegroundGame(
                stop=stop, on_wait=lambda: publish("phase", "请切回游戏"),
                min_release_gap_ms=min_release_gap_ms,
            )
        except game_io.StopRequested:
            raise
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            if message != last_error:
                journal.event("waiting_for_game", message=message)
                last_error = message
            publish("recovery", f"等待游戏可用。{exc}")
            stop.wait(2)


def run_session(solver, count, stop, publish, journal=None, resume=None, *, replay_timing=game_io.ReplayTiming()):
    journal = journal if journal is not None else RunLog()
    publish("log", str(journal.path))
    solver_fields = session_solver_metadata(solver)
    journal.event("session_start", mode="endless" if count is None else "fixed", count=count,
                  replay_timing=asdict(replay_timing), **solver_fields)
    if not game_io.utils.templates:
        game_io.utils.load_templates()
    reference = cv2.imread(str(game_io.const.REFERENCE_IMAGE))
    if reference is None:
        raise RuntimeError("缺少用于确认新游戏按钮的 ref.png。")
    label = reference[NEW_GAME_LABEL].astype(np.int16)

    number = 1
    completed = 0
    pending = resume
    try:
        with closing(connect_game(stop, journal, publish, min_release_gap_ms=replay_timing.min_release_gap_ms)) as game:
            board = None
            while count is None or number <= count:
                game_io.check_stop(stop)
                trace = DealTrace(number, used_gpu=False, **solver_fields)
                journal.event("deal_begin", deal=number)
                stack = None
                play_started = None
                try:
                    if board is None:
                        publish("phase", "正在识别")
                        board = reobserve(game, stop, trace, journal, publish)
                        if blank(board):
                            trace.observed = board
                            board = recover_next(game, stop, label, replace(trace, number=0),
                                                 False, journal, publish)
                    publish("deal", (number, board))
                    if resume is not None:
                        if board == resume.observed or board == resume.model:
                            trace = replace(resume, number=number)
                            trace.stage, trace.action, trace.step, trace.plan = "solving", None, None, ()
                            trace.reason = ""
                            trace.no_solution_reason = None
                            if trace.opening_ms is not None:
                                publish("time", trace.opening_ms)
                            if trace.search_metrics:
                                publish("metrics", trace.search_metrics)
                            journal.event("deal_resumed", deal=number, opening_ms=trace.opening_ms,
                                          elapsed_ms=trace.elapsed_ms, retries=trace.retries)
                        resume = None
                    pending = trace
                    play_started = time.monotonic()
                    outcome, elapsed, board = play_deal(
                        game, board, solver, stop, publish, trace=trace, journal=journal,
                        confirm_stable_ms=replay_timing.confirm_stable_ms,
                    )
                except game_io.StopRequested:
                    raise
                except Exception as exc:
                    game_io.check_stop(stop)
                    outcome, elapsed = "error", trace.elapsed_ms
                    trace.reason = f"{type(exc).__name__}: {exc}"
                    stack = traceback.format_exc()
                finally:
                    if play_started is not None:
                        trace.wall_ms += (time.monotonic() - play_started) * 1000

                if outcome != "won":
                    folder = journal.failure(trace, outcome, trace.reason, game=game, stack=stack)
                    publish("failure", (number, trace.reason, str(folder)))
                completed += 1
                record = dict(run_id=journal.run_id, deal=number, outcome=outcome,
                              opening_ms=trace.opening_ms, elapsed_ms=elapsed, wall_ms=trace.wall_ms or None,
                              opening_board=trace.initial.solver_input() if trace.initial is not None else None,
                              opening_solution=trace.opening_solution,
                              opening_solution_search=trace.opening_solution_search,
                              opening_optimal_found=trace.opening_optimal_found,
                              solver_backend=trace.solver_backend,
                              solver_memory_preset=trace.solver_memory_preset,
                              used_gpu=None if trace.used_gpu is None else int(trace.used_gpu),
                              selected_steps=trace.selected_steps,
                              no_solution_reason=trace.no_solution_reason,
                              search_metrics=trace.search_metrics,
                              retries=trace.retries, time=timestamp())
                journal.event("deal_end", **record)
                publish("record", record)
                publish("outcome", (outcome, trace.opening_ms, trace.no_solution_reason))
                pending = None
                number += 1
                if count is not None and number > count:
                    return
                publish("phase", "正在开下一局")
                board = recover_next(game, stop, label, trace, outcome == "won", journal, publish)
    except game_io.StopRequested:
        publish("resume", pending)
        raise
    finally:
        journal.event("session_end", completed=completed, stopped=stop.is_set())
