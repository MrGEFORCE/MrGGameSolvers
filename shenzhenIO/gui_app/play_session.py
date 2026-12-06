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


def wait_for_deal(game, stop, *, previous=None, empty=False, new=False, timeout=10):
    deadline = time.monotonic() + timeout
    last = None
    stable_since = 0.0
    while time.monotonic() < deadline:
        game_io.check_stop(stop)
        try:
            board = game_io.recognize(game.frame(), allow_empty=True)
        except ValueError:
            board = None
        is_blank = blank(board)
        if empty and not is_blank:
            board = None
        if new and (is_blank or board == previous or
                    (board is not None and not all(cell == game_io.EMPTY for cell in board.free))):
            board = None

        now = time.monotonic()
        if board != last:
            stable_since, last = now, board
        elif board is not None and now - stable_since >= 0.35:
            return board
        time.sleep(0.10)
    raise BoardUnavailable("没有读到稳定的纸牌局面。请确认游戏处于纸牌页面。")


def start_next(game, stop, reference, previous, won, remember):
    if won:
        # The game clears the board after its win animation.
        wait_for_deal(game, stop, empty=True)
    image = game.frame()
    actual = image[NEW_GAME_LABEL].astype(np.int16)
    if np.mean(np.max(np.abs(actual - reference), axis=2) > 25) > 0.20:
        raise RuntimeError("无法确认「新游戏」按钮。请确认没有其他窗口或弹窗遮挡。")

    try:
        previous = game_io.recognize(image, allow_empty=True)
    except ValueError:
        pass
    game_io.check_stop(stop)
    remember(previous)
    game.gesture(NEW_GAME_POINT, NEW_GAME_POINT)
    return wait_for_deal(game, stop, previous=previous, new=True)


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


def log_search(result, trace, journal, publish):
    trace.elapsed_ms += result.elapsed_ms
    trace.search_metrics = asdict(result.metrics)
    trace.no_solution_reason = NO_SOLUTION_REASONS.get(result.status)
    if trace.opening_ms is None and result.status == Status.SOLVED:
        first = result.metrics.first_solution_ms
        trace.opening_ms = result.elapsed_ms if first is None else first
        publish("time", trace.opening_ms)
    if journal:
        journal.event("solve_result", deal=trace.number, status=result.status.name,
                      elapsed_ms=result.elapsed_ms, total_ms=trace.elapsed_ms,
                      no_solution_reason=trace.no_solution_reason,
                      search_metrics=trace.search_metrics,
                      solutions=[asdict(item) for item in result.solutions],
                      exhausted_phase=int(result.exhausted_phase))
    publish("metrics", trace.search_metrics)
    publish("solutions", (result.solutions, result.exhausted_phase))


def play_deal(game, board, solver, stop, publish, *, trace=None, journal=None):
    trace = trace if trace is not None else DealTrace(1)
    trace.initial = trace.initial or board
    trace.observed = trace.model = board
    deadline = time.monotonic() + DEAL_WATCHDOG_SECONDS
    verified_boards = {board}
    plan = deque()
    performed_lines = []
    unchanged = 0
    while True:
        game_io.check_stop(stop)
        if cleared(board):
            return "won", trace.elapsed_ms, board
        if time.monotonic() >= deadline:
            raise RuntimeError("单局回放超过 3 分钟，跳过本局。")

        if not plan:
            remaining = int(SEARCH_BUDGET_MS - trace.elapsed_ms)
            if remaining <= 0:
                trace.no_solution_reason = "timeout"
                trace.reason = "本局累计求解时间已达到 20 秒。"
                publish("plan", ("TIMEOUT", *performed_lines))
                return "no_solution", trace.elapsed_ms, board
            trace.stage = "solving"
            publish("phase", "正在求解")
            if journal:
                journal.event("solve_begin", deal=trace.number, budget_ms=remaining)
            result = solver.solve(board.solver_input(), remaining, stop)
            game_io.check_stop(stop)
            log_search(result, trace, journal, publish)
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
        intended = steady = counter = None
        try:
            trace.stage = "read_before_step"
            current = game_io.read_board(game, stop=stop)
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
            game.perform(move, board)
            publish("board", steady)
            trace.stage = "verify_step"
            board = game_io.wait_for_effect(game, board, intended, move, stop=stop)
        except game_io.StopRequested:
            raise
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            stack = traceback.format_exc() if journal else None
            recovery_started = time.monotonic()
            observed = reobserve(game, stop, trace, journal, publish)
            deadline += time.monotonic() - recovery_started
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
                delay = min(4, 0.25 * 2 ** min(4, unchanged - 1))
                if journal:
                    if unchanged == 1:
                        journal.failure(trace, "unchanged", message, game=game, stack=stack)
                    journal.event("step_unchanged", deal=trace.number, step=trace.step,
                                  action=line, attempts=unchanged, message=message)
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
                          replan=board != steady)
        performed_lines.append(line)
        if board != steady:
            plan.clear()
            publish("board", board)


def preview_deal(solver, stop, publish, journal):
    publish("log", str(journal.path))
    journal.event("session_start", mode="preview")
    trace = DealTrace(1)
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

    def remember(board):
        nonlocal clicked_from
        clicked_from = board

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
                board = start_next(game, stop, label, trace.observed, won=won, remember=remember)
            journal.event("new_deal_ready", after_deal=trace.number, retries=retries)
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


def connect_game(stop, journal, publish):
    last_error = None
    while True:
        game_io.check_stop(stop)
        try:
            return game_io.ForegroundGame(
                stop=stop, on_wait=lambda: publish("phase", "请切回游戏")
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


def run_session(solver, count, stop, publish, journal=None, resume=None):
    journal = journal if journal is not None else RunLog()
    publish("log", str(journal.path))
    journal.event("session_start", mode="endless" if count is None else "fixed", count=count)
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
        with closing(connect_game(stop, journal, publish)) as game:
            board = None
            while count is None or number <= count:
                game_io.check_stop(stop)
                trace = DealTrace(number)
                journal.event("deal_begin", deal=number)
                stack = None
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
                    outcome, elapsed, board = play_deal(
                        game, board, solver, stop, publish, trace=trace, journal=journal
                    )
                except game_io.StopRequested:
                    raise
                except Exception as exc:
                    game_io.check_stop(stop)
                    outcome, elapsed = "error", trace.elapsed_ms
                    trace.reason = f"{type(exc).__name__}: {exc}"
                    stack = traceback.format_exc()

                if outcome != "won":
                    folder = journal.failure(trace, outcome, trace.reason, game=game, stack=stack)
                    publish("failure", (number, trace.reason, str(folder)))
                completed += 1
                record = dict(run_id=journal.run_id, deal=number, outcome=outcome,
                              opening_ms=trace.opening_ms, elapsed_ms=elapsed,
                              opening_board=trace.initial.solver_input() if trace.initial is not None else None,
                              opening_solution=trace.opening_solution,
                              opening_solution_search=trace.opening_solution_search,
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
