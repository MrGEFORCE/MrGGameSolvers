"""向游戏窗口发送一次鼠标点击。

阶段 2 唯一会改变游戏状态的模块：每次调用只发一个左键或右键（按下 + 抬起），
调用方负责先完成窗口、坐标与目标格的预检。坐标一律是屏幕像素。

正常点击后不归位。持续识别失败时可单独移出待复核格，消除悬停描边。

实测（Windows 11 + Java AWT 的 Tametsi）：

- 左键翻开格子；右键在「旗 ⇄ 问号 ⇄ 无标记」之间切换。
- 该窗口接受普通 ``mouse_event`` 注入，不需要额外的消息伪造。
- 系统 DPI 缩放会把 ``SetCursorPos`` 的落点挪开，因此点击后核对光标实际位置。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys
import time
from typing import Callable

_BUTTON_FLAGS = {
    "left": (0x0002, 0x0004),  # MOUSEEVENTF_LEFTDOWN / LEFTUP
    "right": (0x0008, 0x0010),  # MOUSEEVENTF_RIGHTDOWN / RIGHTUP
}


class InputError(RuntimeError):
    """无法把光标移到目标位置或点击参数非法。"""


def _user32():
    if sys.platform != "win32":
        raise InputError("鼠标点击只在 Windows 上可用")
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDPIAware()
    except Exception:  # pragma: no cover - 旧系统
        pass
    return user32


def cursor_position() -> tuple[int, int]:
    user32 = _user32()
    point = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        raise InputError("读取光标位置失败")
    return (int(point.x), int(point.y))


def clear_hover_if_unchanged(expected: tuple[int, int], target: tuple[int, int]) -> bool:
    """只移开仍停在原处的光标，不发送按键。"""
    return cursor_position() == expected and bool(_user32().SetCursorPos(*target))


def send_click(
    x: float,
    y: float,
    *,
    button: str = "left",
    hold: float = 0.04,
    settle: float = 0.03,
    tolerance: float = 2.0,
    attempts: int = 3,
    on_press: Callable[[float], None] | None = None,
    guard: Callable[[], None] | None = None,
) -> tuple[int, int]:
    """把光标移到屏幕坐标 ``(x, y)`` 并按一次指定键，返回实际落点。

    定位会重试几次：期间用户或系统可能挪动光标。按下前再核对一次落点，
    仍偏离就抛 :class:`InputError`，不发送按键。

    ``guard`` 是按下前的最后一道核对（前台窗口、落点处的接收窗口）；它抛异常时
    直接向上传播，**不发送任何按键**。``on_press`` 在实际发出“按下”事件的位置收到
    一个 ``tametsi.live.latency.now()``（``perf_counter``）时间戳，批次执行据此统计
    真实的按下间隔，并与计划、GUI、预检等标记在同一时钟上折算首击延迟。
    """
    if button not in _BUTTON_FLAGS:
        raise InputError(f"不支持的鼠标键 {button!r}")
    user32 = _user32()
    target = (int(round(x)), int(round(y)))
    actual = target
    for _ in range(max(1, attempts)):
        if not user32.SetCursorPos(target[0], target[1]):
            raise InputError(f"无法把光标移到 {target}")
        time.sleep(settle)
        actual = cursor_position()
        if abs(actual[0] - target[0]) <= tolerance and abs(actual[1] - target[1]) <= tolerance:
            break
    else:
        raise InputError(
            f"光标落点 {actual} 与目标 {target} 相差超过 {tolerance}px（可能受 DPI 缩放或人工移动影响）"
        )
    actual = cursor_position()
    if abs(actual[0] - target[0]) > tolerance or abs(actual[1] - target[1]) > tolerance:
        raise InputError(f"按下前光标又移到 {actual}，与目标 {target} 不符，已放弃本次点击")
    down, up = _BUTTON_FLAGS[button]
    if guard is not None:
        # 光标已就位，但在按下之前再核对一次窗口：失焦或落点被别的窗口接管就放弃。
        guard()
    if on_press is not None:
        # 与发出按下事件同处取样，保证批次间隔来自真实输入时刻。
        # 阶段 2A：改用与计划/GUI/预检同一个高精度时钟（monotonic 在 Windows 上只有
        # 1/64 秒分辨率，会把 60~80 毫秒的点击节拍量化成 62/78）。
        from .latency import now as press_now

        on_press(press_now())
    user32.mouse_event(down, 0, 0, 0, 0)
    time.sleep(hold)
    user32.mouse_event(up, 0, 0, 0, 0)
    return actual


__all__ = ["InputError", "cursor_position", "send_click"]
