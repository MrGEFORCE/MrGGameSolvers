"""阶段 2B-4：区域抓图与背景统计快路。

覆盖验收要求：

- ``capture_client`` / ``capture_canvas`` 把**请求矩形**原样交给后端（不是抓整屏再裁剪）；
  客户区大于画布、非零偏移、负坐标都按几何换算。
- 越界、裁切、尺寸非法时**不抓图**，直接抛 ``WindowError``。
- 返回独立、C 连续的 uint8 RGB（BGRA 通道重排），连续两帧互不覆盖。
- 抓图句柄按线程复用、只在本线程释放；抓图失败释放并重建，下一次自动恢复。
- 整个 ``tametsi`` 包没有 ``ImageGrab`` 旁路：把 ``PIL.ImageGrab.grab`` 换成“一调用就
  失败”后，两个入口仍只走区域抓图；源码层面用 AST 检查没有任何模块导入/调用它。
"""

from __future__ import annotations

import ast
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from tametsi.live import window as window_module
from tametsi.live.window import (
    RegionGrabber,
    WindowError,
    WindowInfo,
    capture_canvas,
    capture_client,
    close_region_grabber,
    grab_region,
    grab_stats,
    region_grabber,
    reset_grab_stats,
    validated_rect,
)

PACKAGE_ROOT = Path(window_module.__file__).resolve().parents[1]


class FakeScreen:
    """mss 的替身：记录每次请求的矩形，返回 BGRA 帧。"""

    def __init__(self, *, color=(11, 22, 33), fail: bool = False, shape=None) -> None:
        self.color = color
        self.fail = fail
        self.shape = shape
        self.requests: list[dict] = []
        self.closed = 0

    def grab(self, region: dict) -> np.ndarray:
        self.requests.append(dict(region))
        if self.fail:
            raise RuntimeError("模拟 BitBlt 失败")
        height, width = region["height"], region["width"]
        if self.shape is not None:
            height, width = self.shape
        image = np.zeros((height, width, 4), dtype=np.uint8)
        blue, green, red = self.color
        image[..., 0] = blue
        image[..., 1] = green
        image[..., 2] = red
        image[..., 3] = 255
        return image

    def close(self) -> None:
        self.closed += 1


class _User32:
    """``canvas_geometry`` 与 ``window_dpi`` 用到的接口。"""

    def __init__(self, bounds=(0, 0, 3840, 2160), dpi: int = 96) -> None:
        self.bounds = bounds
        self.dpi = dpi

    def GetSystemMetrics(self, index: int) -> int:  # noqa: N802
        left, top, right, bottom = self.bounds
        return {
            76: left,
            77: top,
            78: right - left,
            79: bottom - top,
        }.get(index, 0)

    def GetDpiForWindow(self, hwnd: int) -> int:  # noqa: N802
        return self.dpi


BASE = WindowInfo(
    hwnd=2688912,
    pid=17812,
    title="Tametsi",
    class_name="SunAwtFrame",
    window_rect=(1518, 341, 2548, 1138),
    client_size=(1024, 768),
    client_origin=(1521, 367),
)


def _patched_grab(fake: FakeScreen) -> RegionGrabber:
    """把当前线程的抓图器换成用 ``fake`` 的实例（返回给断言用）。"""
    grabber = RegionGrabber(factory=lambda: fake)
    return grabber


def _call_with_grabber(grabber: RegionGrabber, func, *args, **kwargs):
    with mock.patch.object(window_module, "region_grabber", return_value=grabber):
        return func(*args, **kwargs)


class ValidatedRectTests(unittest.TestCase):
    def test_bad_rect_never_reaches_the_backend(self) -> None:
        fake = FakeScreen()
        grabber = _patched_grab(fake)
        for rect in ((0, 0, 0, 10), (0, 0, 10, 0), (0, 0, -4, 10), ("a", 0, 10, 10)):
            with self.subTest(rect=rect):
                with self.assertRaises(WindowError):
                    _call_with_grabber(grabber, grab_region, *rect)
        self.assertEqual(fake.requests, [])
        self.assertFalse(grabber.open)

    def test_valid_rect_is_passed_through_unchanged(self) -> None:
        self.assertEqual(validated_rect(-500, -300, 1024, 768), (-500, -300, 1024, 768))


class RegionGrabberTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_grab_stats()

    def tearDown(self) -> None:
        close_region_grabber()

    def test_request_region_is_exact_and_converted_to_rgb(self) -> None:
        fake = FakeScreen(color=(10, 20, 30))
        grabber = _patched_grab(fake)
        timings: dict = {}
        first = _call_with_grabber(
            grabber, grab_region, -120, 40, 7, 5, timings=timings
        )
        self.assertEqual(
            fake.requests[0],
            {"left": -120, "top": 40, "width": 7, "height": 5},
        )
        self.assertEqual(first.shape, (5, 7, 3))
        self.assertEqual(first.dtype, np.uint8)
        self.assertTrue(first.flags["C_CONTIGUOUS"])
        # BGRA (10,20,30,255) → RGB (30,20,10)
        self.assertEqual(tuple(int(v) for v in first[0, 0]), (30, 20, 10))
        self.assertIn("grab", timings)
        self.assertIn("convert", timings)

    def test_consecutive_frames_do_not_share_memory(self) -> None:
        fake = FakeScreen(color=(10, 20, 30))
        grabber = _patched_grab(fake)
        first = _call_with_grabber(grabber, grab_region, 0, 0, 4, 3)
        snapshot = first.copy()
        fake.color = (200, 100, 50)
        second = _call_with_grabber(grabber, grab_region, 0, 0, 4, 3)
        # 第二次抓图不能覆盖第一次的数组（旧实现复用同一个屏幕缓冲）。
        self.assertTrue(np.array_equal(first, snapshot))
        self.assertFalse(np.array_equal(first, second))
        self.assertFalse(np.shares_memory(first, second))

    def test_handle_is_per_thread_and_released_in_its_owner(self) -> None:
        grabber = _patched_grab(FakeScreen())
        errors: list[BaseException] = []

        def worker() -> None:
            def run() -> None:
                try:
                    grabber.grab_bgra(0, 0, 2, 2)
                except BaseException as exc:  # noqa: BLE001 - 测试要原样记录
                    errors.append(exc)

            thread = threading.Thread(target=run)
            thread.start()
            thread.join()

        worker()
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], WindowError)
        self.assertIn("别的线程", str(errors[0]))

    def test_failure_closes_and_next_call_rebuilds(self) -> None:
        screens: list[FakeScreen] = []

        def factory() -> FakeScreen:
            screen = FakeScreen(fail=not screens)
            screens.append(screen)
            return screen

        grabber = RegionGrabber(factory=factory)
        with mock.patch.object(window_module, "region_grabber", return_value=grabber):
            with self.assertRaises(WindowError):
                grab_region(0, 0, 8, 8)
            self.assertFalse(grabber.open)
            self.assertEqual(screens[0].closed, 1)
            frame = grab_region(0, 0, 8, 8)  # 第二次自动重建句柄
        self.assertEqual(frame.shape, (8, 8, 3))
        self.assertTrue(grabber.open)
        stats = grab_stats()
        self.assertGreaterEqual(stats["failures"], 1)
        self.assertGreaterEqual(stats["rebuilds"], 1)

    def test_shape_mismatch_is_an_error(self) -> None:
        fake = FakeScreen(shape=(3, 3))
        grabber = _patched_grab(fake)
        with self.assertRaises(WindowError) as caught:
            _call_with_grabber(grabber, grab_region, 0, 0, 8, 8)
        self.assertIn("尺寸不符", str(caught.exception))
        self.assertEqual(fake.closed, 1)
        self.assertGreaterEqual(grab_stats()["failures"], 1)

    def test_factory_failure_retries_on_next_request(self) -> None:
        fake = FakeScreen()
        attempts = iter([None, fake])

        def factory():
            screen = next(attempts)
            if screen is None:
                raise OSError("初始化失败")
            return screen

        grabber = RegionGrabber(factory)
        with self.assertRaisesRegex(WindowError, "初始化失败"):
            grabber.grab_bgra(0, 0, 4, 3)
        self.assertEqual(grabber.grab_bgra(0, 0, 4, 3).shape, (3, 4, 4))
        grabber.close()

    def test_close_reports_whether_a_handle_existed(self) -> None:
        fake = FakeScreen()
        grabber = _patched_grab(fake)
        _call_with_grabber(grabber, grab_region, 0, 0, 2, 2)
        self.assertTrue(grabber.close())
        self.assertFalse(grabber.close())
        self.assertEqual(fake.closed, 1)


class CaptureClientTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_grab_stats()

    def tearDown(self) -> None:
        close_region_grabber()

    def _capture(self, info: WindowInfo, *, current: WindowInfo | None = None):
        fake = FakeScreen()
        grabber = _patched_grab(fake)
        user32 = _User32()
        with mock.patch.object(window_module, "_user32", return_value=user32), mock.patch.object(
            window_module, "_info_from_hwnd", return_value=current or info
        ), mock.patch.object(window_module, "region_grabber", return_value=grabber):
            frame = capture_client(info, focus=False, settle=0.0)
        return frame, fake

    def test_requests_client_rect_with_origin_and_size(self) -> None:
        frame, fake = self._capture(BASE)
        self.assertEqual(
            fake.requests,
            [{"left": 1521, "top": 367, "width": 1024, "height": 768}],
        )
        self.assertEqual(frame.shape, (768, 1024, 3))

    def test_client_larger_than_canvas_and_negative_origin(self) -> None:
        info = WindowInfo(
            hwnd=BASE.hwnd,
            pid=BASE.pid,
            title=BASE.title,
            class_name=BASE.class_name,
            window_rect=(-500, -300, 700, 600),
            client_size=(1200, 900),
            client_origin=(-498, -298),
        )
        _frame, fake = self._capture(info)
        self.assertEqual(
            fake.requests,
            [{"left": -498, "top": -298, "width": 1200, "height": 900}],
        )

    def test_size_change_is_rejected_without_grabbing(self) -> None:
        changed = WindowInfo(
            hwnd=BASE.hwnd,
            pid=BASE.pid,
            title=BASE.title,
            class_name=BASE.class_name,
            window_rect=BASE.window_rect,
            client_size=(1200, 900),
            client_origin=BASE.client_origin,
        )
        with self.assertRaises(WindowError):
            self._capture(BASE, current=changed)

    def test_zero_size_is_rejected_without_grabbing(self) -> None:
        zero = WindowInfo(
            hwnd=BASE.hwnd,
            pid=BASE.pid,
            title=BASE.title,
            class_name=BASE.class_name,
            window_rect=BASE.window_rect,
            client_size=(0, 768),
            client_origin=BASE.client_origin,
        )
        fake = FakeScreen()
        grabber = _patched_grab(fake)
        with mock.patch.object(window_module, "_user32", return_value=_User32()), mock.patch.object(
            window_module, "_info_from_hwnd", return_value=zero
        ), mock.patch.object(window_module, "region_grabber", return_value=grabber):
            with self.assertRaises(WindowError):
                capture_client(BASE, focus=False, settle=0.0)
        self.assertEqual(fake.requests, [])


class CaptureCanvasTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_grab_stats()

    def tearDown(self) -> None:
        close_region_grabber()

    def _capture(
        self,
        *,
        origin=(1521, 367),
        client_size=(1024, 768),
        canvas=(1024, 768),
        offset=(0, 0),
        bounds=(0, 0, 3840, 2160),
        timings=None,
    ):
        current = WindowInfo(
            hwnd=BASE.hwnd,
            pid=BASE.pid,
            title=BASE.title,
            class_name=BASE.class_name,
            window_rect=BASE.window_rect,
            client_size=client_size,
            client_origin=origin,
        )
        fake = FakeScreen()
        grabber = _patched_grab(fake)
        with mock.patch.object(window_module, "_user32", return_value=_User32(bounds)), mock.patch.object(
            window_module, "_info_from_hwnd", return_value=current
        ), mock.patch.object(window_module, "region_grabber", return_value=grabber):
            frame, geometry = capture_canvas(
                current,
                canvas,
                offset=offset,
                focus=False,
                settle=0.0,
                timings=timings,
            )
        return frame, geometry, fake

    def test_requests_canvas_rect_exactly(self) -> None:
        frame, geometry, fake = self._capture()
        self.assertEqual(
            fake.requests,
            [{"left": 1521, "top": 367, "width": 1024, "height": 768}],
        )
        self.assertEqual(geometry.screen_rect, (1521, 367, 2545, 1135))
        self.assertEqual(frame.shape, (768, 1024, 3))

    def test_client_larger_than_canvas_only_grabs_the_canvas(self) -> None:
        _frame, geometry, fake = self._capture(client_size=(1400, 1000))
        self.assertEqual(
            fake.requests,
            [{"left": 1521, "top": 367, "width": 1024, "height": 768}],
        )
        self.assertFalse(geometry.clipped)

    def test_nonzero_offset_shifts_the_rect(self) -> None:
        _frame, _geometry, fake = self._capture(offset=(20, 10), canvas=(1000, 700))
        self.assertEqual(
            fake.requests,
            [{"left": 1541, "top": 377, "width": 1000, "height": 700}],
        )

    def test_negative_coordinates_are_requested_as_is(self) -> None:
        _frame, geometry, fake = self._capture(
            origin=(-500, -300), bounds=(-1920, -1080, 1920, 1080)
        )
        self.assertEqual(
            fake.requests,
            [{"left": -500, "top": -300, "width": 1024, "height": 768}],
        )
        self.assertEqual(geometry.screen_rect, (-500, -300, 524, 468))

    def test_clipped_canvas_is_rejected_without_grabbing(self) -> None:
        with self.assertRaises(WindowError) as caught:
            self._capture(client_size=(800, 600))
        self.assertIn("裁切", str(caught.exception))

    def test_offscreen_canvas_is_rejected_without_grabbing(self) -> None:
        with self.assertRaises(WindowError) as caught:
            self._capture(origin=(1000, 1500), bounds=(0, 0, 1920, 1080))
        self.assertIn("越出屏幕", str(caught.exception))

    def test_invalid_canvas_size_is_rejected_without_grabbing(self) -> None:
        for canvas in ((0, 768), (1024, 0), (-8, 768)):
            with self.subTest(canvas=canvas):
                with self.assertRaises(WindowError):
                    self._capture(canvas=canvas)

    def test_timings_record_the_requested_region(self) -> None:
        timings: dict = {}
        self._capture(timings=timings)
        self.assertEqual(timings["region_w"], 1024)
        self.assertEqual(timings["region_h"], 768)
        for key in ("settle", "geometry", "grab", "convert", "total"):
            self.assertIn(key, timings)
        self.assertGreaterEqual(timings["total"], timings["settle"] + timings["geometry"])


class _ExplodingImageGrab:
    """``PIL.ImageGrab`` 的替身：任何调用都立刻失败。"""

    @staticmethod
    def grab(*_args, **_kwargs):
        raise AssertionError("实机路径不得调用 PIL.ImageGrab.grab（会先抓整屏）")


class NoImageGrabBypassTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_grab_stats()

    def tearDown(self) -> None:
        close_region_grabber()

    def test_both_entry_points_work_with_imagegrab_poisoned(self) -> None:
        fake = FakeScreen()
        grabber = _patched_grab(fake)
        user32 = _User32()
        with mock.patch.object(window_module, "_user32", return_value=user32), mock.patch.object(
            window_module, "_info_from_hwnd", return_value=BASE
        ), mock.patch.object(window_module, "region_grabber", return_value=grabber), mock.patch(
            "PIL.ImageGrab.grab", _ExplodingImageGrab.grab
        ):
            client = capture_client(BASE, focus=False, settle=0.0)
            canvas, _geometry = capture_canvas(
                BASE, (1024, 768), focus=False, settle=0.0
            )
        self.assertEqual(client.shape, (768, 1024, 3))
        self.assertEqual(canvas.shape, (768, 1024, 3))
        self.assertEqual(len(fake.requests), 2)

    def test_no_module_imports_or_calls_imagegrab(self) -> None:
        # 只看随包的实机代码与测试；``.local-data`` 里的历史原型脚本不在运行路径上
        # （阶段 13 的窗口几何探针），按任务约定只引用、不改造。
        offenders: list[str] = []
        for path in PACKAGE_ROOT.rglob("*.py"):
            if ".local-data" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "PIL.ImageGrab":
                    offenders.append(f"{path}: import {node.module}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in ("PIL.ImageGrab", "ImageGrab"):
                            offenders.append(f"{path}: import {alias.name}")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    owner = node.func.value
                    if (
                        node.func.attr == "grab"
                        and isinstance(owner, ast.Name)
                        and owner.id == "ImageGrab"
                    ):
                        offenders.append(f"{path}: ImageGrab.grab()")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
