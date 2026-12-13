"""主线胜利后的单次切关。只在后台任务中等待游戏过场。"""

from dataclasses import dataclass, field, replace
from threading import Event

from ..live.calibration import CalibrationError, calibrate_auto
from ..live.catalog import resolve_layout
from ..live.input import send_click
from ..live.victory import victory_visible
from ..live.window import capture_canvas, find_window, foreground_hwnd, require_press_target
from .live import LiveError, LiveSession


def next_level(puzzle_id: str) -> int | None:
    digits = puzzle_id.removeprefix("MAIN")
    if digits == puzzle_id or not digits.isdigit() or not 1 <= int(digits) < 100:
        return None
    return int(digits) + 1


@dataclass
class Advance:
    number: int
    cancelled: Event = field(default_factory=Event)
    clicked: bool = False

    def run(self, session: LiveSession) -> LiveSession | None:
        if not session.options.execute or not session.bound or not session.window:
            raise LiveError("需要先绑定可执行的主线关卡")
        if next_level(session.puzzle.id) != self.number:
            raise LiveError("当前绑定已变化，停止推进")
        spec = f"preset:{self.number}"
        puzzle = resolve_layout(spec, game_dir=session.game_dir)
        window = session.window
        size = session.backend.canvas_size
        offset = session.backend.canvas_offset

        def capture():
            current = find_window(hwnd=window.hwnd)
            if current.pid != window.pid or foreground_hwnd() != window.hwnd:
                raise LiveError("游戏窗口变化或失去前台，停止推进")
            frame, geometry = capture_canvas(current, size, offset=offset, focus=False, settle=0)
            return current, frame, geometry

        if not self.clicked:
            # 棋盘刚刚解完时，等待胜利背景和右侧按钮都出现。
            for _ in range(20):
                if self.cancelled.wait(0.2):
                    return None
                _, frame, geometry = capture()
                if victory_visible(frame):
                    break
            else:
                raise LiveError("未确认胜利和下一关按钮，未点击")
            # Drawer.drawWonButton 三角形的重心。
            point = (size[0] - 200 / 3, size[1] / 2)
            screen = geometry.point(*point)

            def guard():
                require_press_target(window, *screen, canvas_size=size, canvas_offset=offset,
                                     expect_canvas=point)
                if self.cancelled.is_set():
                    raise LiveError("已停止推进，未点击下一关")

            send_click(*screen, guard=guard)
            self.clicked = True

        # 过场只重试截图和匹配。即使中途停止再恢复也不重复按下一关。
        reason = "仍停留在胜利页"
        for attempt in range(8):
            if self.cancelled.wait(1.0 if attempt == 0 else 0.35):
                return None
            current, frame, geometry = capture()
            if victory_visible(frame):
                continue
            probe = session.title_probe(frame) if session.title_probe else {}
            candidates = probe.get("candidates") or []
            if probe.get("reliable") and candidates and candidates[0]["id"] != puzzle.id:
                reason = f"当前标题为 {candidates[0]['label']}"
                continue
            # 不能以旧标定缓存是否存在判断新棋盘是否已加载。
            try:
                fit = calibrate_auto(puzzle, frame)
            except CalibrationError as exc:
                reason = str(exc)
                continue
            if not fit.validation.get("ok"):
                reason = "新棋盘几何尚未对齐"
                continue
            if self.cancelled.is_set():
                return None
            new = LiveSession(replace(session.options, calibration=None, puzzle_path=None))
            new.connected = True
            new.game_dir, new.window = session.game_dir, current
            new.frame_image, new.canvas_geometry = frame, geometry
            new.title_probe = session.title_probe
            event = new.bind_layout(spec, capture=False)
            check = event["verification"]
            title = check.get("title") or {}
            if title.get("reliable") and not title.get("match"):
                raise LiveError(f"目标第 {self.number} 关与当前标题冲突，停止推进")
            if check["ok"] and new.identity is not None and not self.cancelled.is_set():
                return new
            reason = "；".join(check["checks"]) or "未能核对棋盘"
        raise LiveError(f"未匹配到第 {self.number} 关，已停止推进。{reason}")
