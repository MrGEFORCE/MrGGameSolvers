"""Capture the SHENZHEN I/O window or test one directed background click."""

import argparse
from pathlib import Path
from threading import Event
from time import sleep

import cv2
import win32con
import win32gui


def game_window():
    hwnd = win32gui.FindWindow("SDL_app", "SHENZHEN I/O")
    if not hwnd:
        raise RuntimeError("SHENZHEN I/O is not running.")
    if win32gui.IsIconic(hwnd):
        raise RuntimeError("The game is minimized. Leave it in a window behind your other apps.")
    return hwnd


def capture_window(hwnd, timeout=3.0):
    try:
        from windows_capture import WindowsCapture
    except ModuleNotFoundError as exc:
        if exc.name != "windows_capture":
            raise
        raise RuntimeError("Install windows-capture==2.0.1 in the desktop Python environment.") from exc

    capture = WindowsCapture(window_hwnd=hwnd, cursor_capture=False)
    finished = Event()
    frames = []

    @capture.event
    def on_frame_arrived(frame, control):
        frames.append(frame.frame_buffer[:, :, :3].copy())
        control.stop()
        finished.set()

    @capture.event
    def on_closed():
        finished.set()

    worker = capture.start_free_threaded()
    if finished.wait(timeout):
        worker.wait()
    else:
        worker.stop()
    if not frames:
        raise RuntimeError("Windows Graphics Capture did not return a frame.")
    image = frames[0]
    if not image.any():
        raise RuntimeError("Windows Graphics Capture returned a black frame.")
    return image


def click_background(hwnd, x, y):
    """Send a click to client coordinates without moving the physical cursor."""
    foreground = win32gui.GetForegroundWindow()
    if not foreground or foreground == hwnd or win32gui.IsIconic(hwnd):
        raise RuntimeError("The click requires a restored game window in the background.")
    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    if not (left <= x < right and top <= y < bottom and x <= 32767 and y <= 32767):
        raise ValueError("The click is outside the game client area.")

    point = (y << 16) | x
    flags = win32con.SMTO_BLOCK | win32con.SMTO_ABORTIFHUNG | 0x0020  # SMTO_ERRORONEXIT
    win32gui.SendMessageTimeout(hwnd, win32con.WM_MOUSEMOVE, 0, point, flags, 300)
    if win32gui.GetForegroundWindow() != foreground:
        raise RuntimeError("The foreground changed before the button press.")
    try:
        win32gui.SendMessageTimeout(
            hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, point, flags, 300
        )
        sleep(0.05)
    finally:
        win32gui.SendMessageTimeout(hwnd, win32con.WM_LBUTTONUP, 0, point, flags, 300)
    return win32gui.GetForegroundWindow() == foreground


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the captured window as a PNG")
    parser.add_argument("--click", type=int, nargs=2, metavar=("X", "Y"),
                        help="send one click at explicitly supplied client coordinates")
    args = parser.parse_args()

    try:
        hwnd = game_window()
        foreground = win32gui.GetForegroundWindow()
        before = capture_window(hwnd)
        print(f"Captured {before.shape[1]}x{before.shape[0]}, "
              f"game in foreground: {hwnd == foreground}")
        result = before
        if args.click:
            same_foreground = click_background(hwnd, *args.click)
            sleep(0.15)
            result = capture_window(hwnd)
            print(f"Foreground unchanged across click: {same_foreground}")
            if before.shape == result.shape:
                print(f"Pixels changed: {(before != result).any(axis=2).sum()}")
        if args.output:
            ok, png = cv2.imencode(".png", result)
            if not ok:
                raise RuntimeError("PNG encoding failed.")
            args.output.write_bytes(png.tobytes())
    except (RuntimeError, ValueError, OSError, win32gui.error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
