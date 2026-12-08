"""Play the current SHENZHEN I/O deal from a verified foreground window."""

import argparse
from collections import Counter, deque
import ctypes as ct
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import subprocess
import tempfile
import time

import cv2
import mss
import numpy as np
import win32api
import win32con
import win32gui

from . import const, utils


DRAGONS = ("bai", "fa", "zh")
DRAGON_BUTTON_Y = {"zh": 79, "fa": 162, "bai": 246}
EMPTY = const.EMPTY
USED = "USED"
NUMBERS = {f"{suit}{rank}" for suit in "rgb" for rank in range(1, 10)}
FRAME_SIZE = (795, 1368)


class StopRequested(RuntimeError):
    pass


class InputInterrupted(RuntimeError):
    pass


def check_stop(stop):
    if stop is not None and stop.is_set():
        raise StopRequested()


@dataclass(frozen=True)
class Board:
    columns: tuple
    free: tuple

    def cards(self):
        return [card for col in self.columns for card in col] + [
            card for card in self.free if card not in (EMPTY, USED)
        ]

    def solver_input(self):
        height = max(map(len, self.columns))
        rows = [" ".join(f"{(col[i] if i < len(col) else EMPTY):<3}" for col in self.columns).rstrip()
                for i in range(height)]
        free = " ".join(f"{card:<4}" for card in self.free).rstrip()
        return "\n".join([f"8 {height}", *rows, "free " + free]) + "\n"


def validate(board):
    counts = Counter(board.cards())
    for suit in "rgb":
        ranks = [rank for rank in range(1, 10) if f"{suit}{rank}" in counts]
        if ranks and ranks != list(range(ranks[0], 10)):
            raise ValueError(f"inconsistent {suit} foundation")
    if any(count not in (0, 4) for count in (counts[card] for card in DRAGONS)):
        raise ValueError("incomplete dragon group in observed board")
    if board.free.count(USED) != sum(counts[card] == 0 for card in DRAGONS):
        raise ValueError("inconsistent locked free cells")
    if any(count > 1 for card, count in counts.items() if card not in DRAGONS):
        raise ValueError("duplicate numbered card or flower")


def recognize(image, *, allow_empty=False):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    columns = []
    for col in range(const.cols):
        x = const.start_x + col * (const.size + const.gap_x)
        cards = []
        for y in range(const.start_y, 714, const.size + const.gap_y):
            edge = y - 5
            upper = gray[edge-1, x+36:x+102].astype(np.int16)
            lower = gray[edge+1, x+36:x+102].astype(np.int16)
            if np.mean((lower - upper > 16) & (lower > 195)) < 0.75:
                break
            card = utils.match_tile(gray[y:y+const.size, x:x+const.size])
            if card == EMPTY:
                raise ValueError(f"could not identify column {col}, row {len(cards)}")
            cards.append(card)
        columns.append(tuple(cards))

    free = []
    for i in range(3):
        x = const.start_x + i * (const.size + const.gap_x)
        tile = gray[50:77, x:x+const.size]
        if np.median(tile) >= 120:
            card = utils.match_tile(tile)
            if card == EMPTY:
                raise ValueError(f"could not identify free cell {i}")
            free.append(card)
        elif np.median(gray[90:205, x+15:x+95]) >= 100:
            free.append(USED)
        else:
            free.append(EMPTY)
    board = Board(tuple(columns), tuple(free))
    if allow_empty and not any(board.columns) and all(card == EMPTY for card in board.free):
        return board
    validate(board)
    return board


def foundation_point(image, board, suit):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    slots = [const.start_x + i * (const.size + const.gap_x) for i in (5, 6, 7)]
    rank = min(int(card[1]) for card in board.cards() if card in NUMBERS and card[0] == suit)
    if rank == 1:
        scores = [-float(np.median(gray[50:77, x:x+const.size])) / 255 for x in slots]
    else:
        tpl = next(tpl for name, tpl in utils.templates if name == f"{suit}{rank - 1}")
        # The symbol's vertical offset varies by rank (e.g. g7 starts at y=44).
        scores = [float(cv2.matchTemplate(gray[40:82, x-3:x+const.size+3], tpl,
                                          cv2.TM_CCOEFF_NORMED).max()) for x in slots]
    score, slot = max(zip(scores, slots))
    if score < (0.80 if rank > 1 else -0.40):
        raise RuntimeError(f"Cannot locate the {suit} foundation.")
    return slot + 54, 118


# Give the game a frame to read the new source position before pressing.
DRAG_START_PAUSE = 0.017
DRAG_MOVE_INTERVAL = 0.017
DRAG_DROP_PAUSE = 0.017
DRAG_POINTS = 1
CONSERVATIVE_DRAG = (8, 0.020, 0.016, 0.032)
VERIFY_STABILITY = 0.40
MATCHED_DRAG_STABILITY = 0.225
FIRST_COLLECT_MATCH_STABILITY = 0.10
UNCHANGED_BOARD_TIMEOUT = 0.80
PREDICTED_VERIFICATION = True


@dataclass(frozen=True)
class ReplayTiming:
    min_release_gap_ms: int = 260
    confirm_stable_ms: int = 0


def add_replay_timing_arguments(parser):
    def milliseconds(value):
        parsed = int(value)
        if parsed < 0:
            raise argparse.ArgumentTypeError("expected a non-negative number of milliseconds")
        return parsed

    parser.add_argument("--min-release-gap-ms", type=milliseconds, default=ReplayTiming.min_release_gap_ms,
                        help="minimum time from releasing the mouse to the next press (default: %(default)s ms)")
    parser.add_argument("--confirm-stable-ms", type=milliseconds, default=ReplayTiming.confirm_stable_ms,
                        help="minimum wait for an extra check after an exact board match (default: %(default)s ms)")


class ForegroundGame:
    def __init__(self, stop=None, on_wait=lambda: None, *, min_release_gap_ms=ReplayTiming.min_release_gap_ms):
        self.window = self.find_window()
        if win32gui.GetForegroundWindow() != self.window:
            on_wait()
            deadline = time.monotonic() + 10
            while win32gui.GetForegroundWindow() != self.window and time.monotonic() < deadline:
                check_stop(stop)
                time.sleep(0.10)
        check_stop(stop)
        self.require_foreground()
        self.screen = mss.mss()
        self.last_frame = None
        self.last_frame_at = None
        self.last_release_at = None
        self.min_release_gap_ms = min_release_gap_ms
        self.stop = stop

    @staticmethod
    def find_window():
        window = win32gui.FindWindow("SDL_app", "SHENZHEN I/O")
        if not window:
            raise RuntimeError("SHENZHEN I/O is not open.")
        return window

    def restore_foreground(self):
        self.window = self.find_window()
        if win32gui.IsIconic(self.window):
            ct.windll.user32.ShowWindowAsync(wintypes.HWND(self.window), win32con.SW_RESTORE)
        if win32gui.GetForegroundWindow() != self.window:
            win32gui.SetForegroundWindow(self.window)
        self.require_foreground()

    def close(self):
        self.screen.close()

    def require_foreground(self):
        if win32gui.GetForegroundWindow() != self.window:
            raise InputInterrupted("The game lost foreground focus.")

    def frame(self):
        self.require_foreground()
        rect = wintypes.RECT()
        bounds = ct.windll.dwmapi.DwmGetWindowAttribute
        bounds.argtypes = [wintypes.HWND, wintypes.DWORD, ct.c_void_p, wintypes.DWORD]
        if bounds(self.window, 9, ct.byref(rect), ct.sizeof(rect)):
            raise RuntimeError("Could not read the game window bounds.")
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if (height, width) != FRAME_SIZE:
            raise RuntimeError(f"Expected a 1368x795 game frame, got {width}x{height}.")
        image = np.array(self.screen.grab(dict(left=rect.left, top=rect.top,
                                               width=width, height=height)))[:, :, :3]
        self.require_foreground()
        self.origin = rect.left, rect.top
        self.last_frame = image
        self.last_frame_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        return image

    def point(self, point):
        self.require_foreground()
        absolute = self.origin[0] + point[0], self.origin[1] + point[1]
        hit = win32gui.WindowFromPoint(absolute)
        if win32gui.GetAncestor(hit, win32con.GA_ROOT) != self.window:
            raise InputInterrupted("The game is covered at the intended mouse position.")
        try:
            win32api.SetCursorPos(absolute)
        except win32api.error as exc:
            raise InputInterrupted(str(exc)) from exc

    def perform(self, move, board, *, conservative_drag=False):
        if move[0] == "collect":
            start = end = (602, DRAGON_BUTTON_Y[move[1]])
        else:
            _, source, target, size = move
            start = card_point(board, source, size)
            if target.startswith("home"):
                frame = self.last_frame if self.last_frame is not None else self.frame()
                end = foundation_point(frame, board, target[-1])
            else:
                end = card_point(board, target, 0)
        return self.gesture(start, end, conservative_drag=conservative_drag)

    def gesture(self, start, end, *, conservative_drag=False):
        dragging = start != end
        points, start_pause, interval, drop_pause = (CONSERVATIVE_DRAG if conservative_drag else
                                                     (DRAG_POINTS, DRAG_START_PAUSE, DRAG_MOVE_INTERVAL, DRAG_DROP_PAUSE))
        previous_release = self.last_release_at
        pause = start_pause if dragging else 0.035
        if previous_release is not None and self.min_release_gap_ms:
            start_at = previous_release + self.min_release_gap_ms / 1000 - pause
            while (remaining := start_at - time.perf_counter()) > 0:
                if self.stop is None:
                    time.sleep(remaining)
                else:
                    self.stop.wait(remaining)
                    check_stop(self.stop)
        check_stop(self.stop)
        self.point(start)
        if pause:
            time.sleep(pause)
        check_stop(self.stop)
        self.require_foreground()
        pressed_at = time.perf_counter()
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        try:
            if dragging:
                for part in range(1, points + 1):
                    time.sleep(interval)
                    self.point(tuple(a + (b - a) * part // points for a, b in zip(start, end)))
                # Keep the button down long enough for the game to see the final cursor position.
                time.sleep(drop_pause)
            else:
                time.sleep(0.06)
        finally:
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            self.last_release_at = time.perf_counter()
        if previous_release is not None:
            return (pressed_at - previous_release) * 1000


def card_point(board, location, size):
    index = int(location[-1])
    x = const.start_x + index * (const.size + const.gap_x) + 54
    if location.startswith("free"):
        return x, 118
    cards = board.columns[index]
    row = max(0, len(cards) - max(1, size))
    return x, const.start_y + row * (const.size + const.gap_y) + 9


def solve(board, solver, directory):
    inp, out = directory / "input.txt", directory / "output.txt"
    inp.write_text(board.solver_input(), encoding="ascii")
    out.unlink(missing_ok=True)
    start = time.perf_counter()
    subprocess.run([str(solver), str(inp), str(out)], check=True, timeout=20,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    elapsed = (time.perf_counter() - start) * 1000
    first, *lines = out.read_text(encoding="ascii").splitlines()
    if first != f"FOUND {len(lines)}" or not lines:
        raise RuntimeError(f"The solver did not return a usable plan ({first}).")
    print(f"Planned {len(lines)} actions in {elapsed:.0f} ms", flush=True)
    return deque(parse_move(line) for line in lines)


def parse_move(line):
    collect = re.fullmatch(r"collect (bai|fa|zh) -> (free[0-2])", line)
    if collect:
        return ("collect", *collect.groups())
    transfer = re.fullmatch(
        r"move (col[0-7]|free[0-2]) -> (col[0-7]|free[0-2]|home[rgb])(?: x([2-9]))?", line
    )
    if transfer:
        return ("move", transfer[1], transfer[2], int(transfer[3] or 1))
    raise RuntimeError(f"Unexpected solver action: {line}")


def planned_effect(board, move):
    cols = [list(col) for col in board.columns]
    free = list(board.free)
    if move[0] == "collect":
        _, card, target = move
        index = int(target[-1])
        if free[index] not in (EMPTY, card):
            raise ValueError("the solver chose an occupied collection slot")
        revealed = sum(bool(col and col[-1] == card) for col in cols) + free.count(card)
        if revealed != 4:
            raise ValueError("a dragon collection requires exactly four exposed cards")
        for col in cols:
            if col and col[-1] == card:
                col.pop()
        free = [EMPTY if item == card else item for item in free]
        free[index] = USED
    else:
        _, source, target, size = move
        i = int(source[-1])
        if source.startswith("col"):
            if len(cols[i]) < size:
                raise ValueError("the intended stack is missing")
            moving = cols[i][-size:]
            del cols[i][-size:]
        else:
            if size != 1 or free[i] in (EMPTY, USED):
                raise ValueError("the intended free-cell card is missing")
            moving, free[i] = [free[i]], EMPTY
        if target.startswith("home"):
            candidates = [card for card in board.cards() if card in NUMBERS and card[0] == target[-1]]
            if size != 1 or not candidates or moving[0] != min(candidates):
                raise ValueError("the intended card cannot advance that foundation")
        elif target.startswith("col"):
            j = int(target[-1])
            chain = ([cols[j][-1]] if cols[j] else []) + moving
            for a, b in zip(chain, chain[1:]):
                if a not in NUMBERS or b not in NUMBERS or a[0] == b[0] or int(a[1]) != int(b[1]) + 1:
                    raise ValueError("the intended stack cannot land on the target")
            cols[j].extend(moving)
        else:
            j = int(target[-1])
            if size != 1 or free[j] != EMPTY:
                raise ValueError("the intended free cell is occupied")
            free[j] = moving[0]
    return Board(tuple(map(tuple, cols)), tuple(free))


def same_after_auto(expected, observed):
    removable = NUMBERS | {"hua"}
    return (
        all(before[:len(after)] == after and all(card in removable for card in before[len(after):])
            for before, after in zip(expected.columns, observed.columns))
        and all(a == b or (a in removable and b == EMPTY) for a, b in zip(expected.free, observed.free))
    )


def model_auto(board):
    cols = [list(col) for col in board.columns]
    free = list(board.free)
    while True:
        remaining = [card for group in [*cols, free] for card in group if card in NUMBERS]
        lowest = [min((card for card in remaining if card[0] == suit), default="") for suit in "rgb"]
        minimum = min((card[1] for card in lowest if card), default="0")
        removable = {card for card in lowest if card and card[1] <= max("2", minimum)} | {"hua"}
        changed = False
        for col in cols:
            if col and col[-1] in removable:
                col.pop()
                changed = True
        for i, card in enumerate(free):
            if card in removable:
                free[i] = EMPTY
                changed = True
        if not changed:
            return Board(tuple(map(tuple, cols)), tuple(free))


def is_cleared(board):
    return not board.cards() and board.free.count(USED) == 3


def win_marker(frame):
    if not isinstance(frame, np.ndarray) or frame.shape[:2] != FRAME_SIZE:
        return None
    digits = cv2.cvtColor(frame[754:773, 210:280], cv2.COLOR_BGR2GRAY) > 90
    return digits if 25 <= np.count_nonzero(digits) <= 400 else None


def win_marker_changed(before, frame):
    after = win_marker(frame)
    return before is not None and after is not None and np.count_nonzero(before != after) >= 8


def matching_effect(before, intended, move, observed):
    alternatives = [intended]
    if move[0] == "collect":
        index = int(move[2][-1])
        for i, card in enumerate(before.free):
            if i != index and card in (EMPTY, move[1]):
                free = list(intended.free)
                free[index], free[i] = free[i], USED
                alternatives.append(Board(intended.columns, tuple(free)))
    return observed != before and any(same_after_auto(effect, observed) for effect in alternatives)


def predicted_animation_delay(automatic_cards, *, collect):
    # Sampled from normal replay. Verify the predicted board after this delay.
    animations = automatic_cards + int(collect)
    return animations * 0.260 if animations else 0.09


def wait_for_effect(game, before, intended, move, timeout=7, stop=None, *, timing=None,
                    confirm_stable_ms=ReplayTiming.confirm_stable_ms):
    previous = None
    stable_since = 0
    unchanged_since = None
    started = time.monotonic()
    deadline = started + timeout
    problem = "the board did not change"
    counter = win_marker(getattr(game, "last_frame", None))
    steady = model_auto(intended)
    matching_drag = move[0] == "move"
    automatic_cards = len(intended.cards()) - len(steady.cards())
    initial_delay = (predicted_animation_delay(automatic_cards, collect=not matching_drag)
                     if PREDICTED_VERIFICATION else 0.10)
    initial_delay = min(initial_delay, max(0, timeout - 0.10))
    stable_window = VERIFY_STABILITY
    poll_interval = 0.10
    next_delay = initial_delay
    frames = 0
    if timing is not None:
        timing.update(frames=0, capture_ms=0.0, recognition_ms=0.0,
                      automatic_cards=automatic_cards, first_probe_ms=initial_delay * 1000)
    while time.monotonic() < deadline:
        delay = next_delay
        next_delay = poll_interval
        if previous is not None:
            remaining = max(0.0, stable_since + stable_window - time.monotonic())
            delay = remaining if PREDICTED_VERIFICATION and previous == steady else min(delay, remaining)
        delay = max(0.0, min(delay, deadline - time.monotonic()))
        if stop is None:
            time.sleep(delay)
        else:
            stop.wait(delay)
        check_stop(stop)
        capture_started = time.monotonic()
        frame = game.frame()
        recognition_started = time.monotonic()
        frames += 1
        if timing is not None:
            timing["frames"] = frames
            timing["capture_ms"] += (recognition_started - capture_started) * 1000
        try:
            observed = recognize(frame, allow_empty=True)
        except ValueError as exc:
            problem = str(exc)
            previous = None
            unchanged_since = None
            continue
        finally:
            if timing is not None:
                timing["recognition_ms"] += (time.monotonic() - recognition_started) * 1000
        if observed == before:
            now = time.monotonic()
            previous = None
            if unchanged_since is None:
                unchanged_since = now
            elif now - unchanged_since >= UNCHANGED_BOARD_TIMEOUT:
                raise InputInterrupted(f"Could not verify {move}: the board did not change.")
            continue
        unchanged_since = None
        if not observed.cards() and all(card == EMPTY for card in observed.free):
            if is_cleared(steady) and win_marker_changed(counter, frame):
                if timing is not None:
                    timing["finish_observed"] = "blank"
                return steady
            previous = None
            continue
        if matching_effect(before, intended, move, observed):
            if is_cleared(observed):
                if timing is not None:
                    timing["finish_observed"] = "cleared"
                return observed
            now = time.monotonic()
            exact_match = observed == steady
            if exact_match and timing is not None:
                timing.setdefault("full_match_ms", (now - started) * 1000)
            if observed != previous:
                stable_since = now
                if exact_match and PREDICTED_VERIFICATION:
                    stable_window = confirm_stable_ms / 1000
                    if not matching_drag and frames == 1:
                        # Collected cards can look settled before the game accepts input again.
                        stable_window = max(stable_window, FIRST_COLLECT_MATCH_STABILITY)
                        if timing is not None:
                            timing["collect_recheck_ms"] = stable_window * 1000
                else:
                    stable_window = MATCHED_DRAG_STABILITY if matching_drag and exact_match else VERIFY_STABILITY
            if now - stable_since >= stable_window:
                if timing is not None and stable_window:
                    timing["stable_ms"] = (now - stable_since) * 1000
                return observed
            previous = observed
        elif observed != before:
            problem = f"unexpected state: {observed}"
            previous = None
    raise RuntimeError(f"Could not verify {move}: {problem}.")


def read_board(game, timeout=4, stop=None):
    deadline = time.monotonic() + timeout
    while True:
        check_stop(stop)
        try:
            return recognize(game.frame())
        except ValueError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--solver", required=True, type=Path)
    parser.add_argument("--play", action="store_true", help="execute the plan in the foreground game")
    parser.add_argument("--limit", type=int, default=100, help="maximum number of game actions")
    add_replay_timing_arguments(parser)
    args = parser.parse_args()
    solver = args.solver.resolve(strict=True)
    ct.windll.user32.SetProcessDPIAware()
    utils.load_templates()
    game = ForegroundGame(
        min_release_gap_ms=args.min_release_gap_ms,
        on_wait=lambda: print("Switch to SHENZHEN I/O within 10 seconds to start.", flush=True),
    )
    board = read_board(game)
    print(board.solver_input(), end="", flush=True)

    with tempfile.TemporaryDirectory(prefix="shenzhen-autoplay-") as temp:
        directory = Path(temp)
        plan = deque()
        step = 0
        reuse_verified_board = False
        while step < args.limit:
            if not board.cards() and board.free.count(USED) == 3:
                print(f"Verified a cleared board after {step} actions.", flush=True)
                return
            if not plan:
                plan = solve(board, solver, directory)
                reuse_verified_board = False
            if not args.play:
                print(*plan, sep="\n")
                return
            if not reuse_verified_board:
                current = read_board(game)
                if current != board:
                    if not same_after_auto(board, current):
                        raise RuntimeError("The board changed before the planned move.")
                    board = current
                    plan.clear()
                    continue
            move = plan.popleft()
            intended = planned_effect(board, move)
            game.perform(move, board)
            board = wait_for_effect(game, board, intended, move, confirm_stable_ms=args.confirm_stable_ms)
            step += 1
            print(f"{step}: {move} verified; {len(board.cards())} cards left", flush=True)
            reuse_verified_board = board == model_auto(intended)
            if not reuse_verified_board:
                plan.clear()
                print("Replanning from the observed automatic moves.", flush=True)
        print(f"Stopped after {args.limit} verified actions.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))
