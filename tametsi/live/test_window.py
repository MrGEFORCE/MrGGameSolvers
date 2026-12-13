"""阶段 14：按下前的目标坐标锁定。

回放“预检通过后窗口又移动”的情形：旧屏幕点仍落在同一个 HWND 内，但在新画布中已经
对应到别的坐标，必须拒绝（零派发）。同几何时放行。
"""

from __future__ import annotations

import unittest
from unittest import mock

from tametsi.live import window as window_module
from tametsi.live.window import PressTargetError, WindowInfo, require_press_target


class _User32:
    """只实现 ``require_press_target`` 与 ``canvas_geometry`` 用到的接口。"""

    def __init__(self, foreground: int) -> None:
        self.foreground = foreground

    def GetAncestor(self, hwnd: int, flag: int) -> int:  # noqa: N802 - Win32 命名
        return hwnd

    def IsChild(self, parent: int, child: int) -> int:  # noqa: N802
        return 0

    def GetForegroundWindow(self) -> int:  # noqa: N802
        return self.foreground

    def GetSystemMetrics(self, index: int) -> int:  # noqa: N802
        return {76: 0, 77: 0, 78: 3840, 79: 2160}.get(index, 0)

    def GetDpiForWindow(self, hwnd: int) -> int:  # noqa: N802
        return 96


BASE = WindowInfo(
    hwnd=657664,
    pid=36500,
    title="Tametsi",
    class_name="SunAwtFrame",
    window_rect=(1361, 445, 2391, 1242),
    client_size=(1024, 768),
    client_origin=(1364, 471),
)
#: 计划里的画布目标与它对应的屏幕点（阶段 13 的实机记录）。
TARGET = (378.0, 250.0)
SCREEN = (1742, 721)


def _moved(dx: int, dy: int) -> WindowInfo:
    return WindowInfo(
        hwnd=BASE.hwnd,
        pid=BASE.pid,
        title=BASE.title,
        class_name=BASE.class_name,
        window_rect=(
            BASE.window_rect[0] + dx,
            BASE.window_rect[1] + dy,
            BASE.window_rect[2] + dx,
            BASE.window_rect[3] + dy,
        ),
        client_size=BASE.client_size,
        client_origin=(BASE.client_origin[0] + dx, BASE.client_origin[1] + dy),
    )


def _run(current: WindowInfo):
    user32 = _User32(foreground=BASE.hwnd)
    with mock.patch.object(window_module, "_user32", return_value=user32), mock.patch.object(
        window_module, "_info_from_hwnd", return_value=current
    ), mock.patch.object(window_module, "window_from_point", return_value=BASE.hwnd):
        return require_press_target(
            BASE,
            SCREEN[0],
            SCREEN[1],
            canvas_size=BASE.client_size,
            expect_canvas=TARGET,
        )


class PressTargetCanvasTests(unittest.TestCase):
    def test_moved_window_is_rejected_even_though_the_point_stays_inside(self) -> None:
        """窗口向左上移动 (70,50)：旧点仍在同一 HWND 内，但画布坐标变成 (448,300)。"""
        with self.assertRaises(PressTargetError) as caught:
            _run(_moved(-70, -50))
        error = caught.exception
        self.assertEqual(error.code, "window-changed")
        self.assertIn("偏离计划目标", error.detail)
        self.assertEqual(error.info["expected_canvas"], [378.0, 250.0])
        self.assertEqual(error.info["client_point"], [448.0, 300.0])
        self.assertEqual(error.info["drift"], [70.0, 50.0])
        self.assertTrue(error.info["inside_client"])
        self.assertTrue(error.info["same_window"])

    def test_same_geometry_passes_with_zero_drift(self) -> None:
        info = _run(BASE)
        self.assertTrue(info["ok"])
        self.assertEqual(info["drift"], [0.0, 0.0])
        self.assertIn("偏差 (+0.0, +0.0)px", info["detail"])

    def test_tolerance_allows_sub_pixel_rounding(self) -> None:
        info = _run(_moved(0, 0))
        self.assertEqual(info["client_point"], [378.0, 250.0])

    def test_small_move_beyond_tolerance_is_rejected(self) -> None:
        with self.assertRaises(PressTargetError):
            _run(_moved(-2, 0))

    def test_without_expect_canvas_the_move_still_passes(self) -> None:
        """只做旧口径核对（没有计划目标）时，窗口移动不再算错——用于只关心落点的调用。"""
        user32 = _User32(foreground=BASE.hwnd)
        with mock.patch.object(window_module, "_user32", return_value=user32), mock.patch.object(
            window_module, "_info_from_hwnd", return_value=_moved(-70, -50)
        ), mock.patch.object(window_module, "window_from_point", return_value=BASE.hwnd):
            info = require_press_target(BASE, SCREEN[0], SCREEN[1], canvas_size=BASE.client_size)
        self.assertTrue(info["ok"])
        self.assertIsNone(info["expected_canvas"])
        self.assertTrue(info["moved"])


if __name__ == "__main__":
    unittest.main()
