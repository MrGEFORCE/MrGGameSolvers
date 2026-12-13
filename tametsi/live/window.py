"""Win32 窗口定位与客户区抓取（仅 Windows）。

实机观察的第一步：找到 Tametsi 窗口、取客户区尺寸与屏幕原点、抓取客户区像素。
本模块只读，不注入任何点击或按键。

实测要点（Windows 11 + Java AWT 的 Tametsi）：

- ``PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT)`` 对该 Java 窗口返回整片空白，
  不能用于抓帧，只能用屏幕拷贝。
- 屏幕拷贝要求窗口在屏幕最前面；``SetForegroundWindow`` 单独调用常被系统拒绝，
  需要 ``AttachThreadInput`` 借用前台窗口的输入队列后再置前。

阶段 13 的实测结论（见 ``stage13_acceptance/geometry/geometry.json``）：

- 游戏画布固定 **1024×768**，锚定**客户区左上角**（画布偏移 ``(0, 0)``），不随窗口缩放：
  客户区放大只是露出桌面，客户区缩小是裁切画布（右上角的 HUD 会被切掉）。
- 客户区越出屏幕时，屏幕拷贝中越界部分是纯黑填充（BitBlt 越界补黑），底部还可能压到
  任务栏；这类帧不能用来识别，必须整块拒绝。
- 因此抓帧按**画布子矩形**进行，屏幕坐标 = ``画布原点 + 画布坐标``；窗口移动只改变画布
  原点，客户区变大不影响画布内容，只有客户区小于画布或画布越出屏幕才必须停下。

阶段 2B-4 的抓图后端（本轮改动）：

- 实机所有抓帧统一走 :func:`grab_region`：把请求矩形原样交给 ``BitBlt``，**绝不先抓
  全屏/虚拟桌面再裁剪**。之前用的 ``PIL.ImageGrab.grab(bbox=...)`` 在本机会先拷整块
  虚拟桌面（2560×1440）再裁出 1024×768，实测每次约 37 ms；mss 10.1 的 Windows 后端
  直接把 ``left/top/width/height`` 传给 ``BitBlt``，同一矩形约 8~10 ms。
- 两种后端拿到的都是桌面合成后的像素（遮挡物照样出现在画面里），因此这里只换抓图后端，
  不改变“窗口必须在最前”的语义，也不改变任何几何核对、计时字段或异常类型。
- mss 句柄按线程各一份（``RegionGrabber``），只在创建它的线程抓图，也只在该线程释放；
  抓图失败先把句柄释放掉再抛 :class:`WindowError`，下一次自动重建。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakSet

import numpy as np
from PIL import Image


class WindowError(RuntimeError):
    """窗口不存在、无法置前或抓取失败。"""


class PressTargetError(WindowError):
    """按下前的落点核对失败：``code`` 可直接作为暂停/停止原因。"""

    def __init__(self, code: str, detail: str, info: dict) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.info = info


@dataclass(frozen=True)
class WindowInfo:
    """一个可见顶层窗口的标识与几何信息（屏幕像素）。"""

    hwnd: int
    pid: int
    title: str
    class_name: str
    window_rect: tuple[int, int, int, int]
    client_size: tuple[int, int]
    client_origin: tuple[int, int]

    def to_json(self) -> dict:
        left, top, right, bottom = self.window_rect
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "title": self.title,
            "class": self.class_name,
            "window_rect": [left, top, right, bottom],
            "client_size": list(self.client_size),
            "client_origin": list(self.client_origin),
        }


#: ``GetSystemMetrics`` 的虚拟屏幕索引（多显示器时为桌面整体）。
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


@dataclass(frozen=True)
class CanvasGeometry:
    """游戏实际绘制的画布在屏幕上的位置。

    游戏画布是固定尺寸（实测 1024×768），锚定客户区左上角；客户区放大只露出桌面，
    缩小则裁切画布。所有点击坐标都是“画布坐标”，屏幕坐标由 :meth:`point` 换算。
    """

    hwnd: int
    client_origin: tuple[int, int]
    client_size: tuple[int, int]
    canvas_size: tuple[int, int]
    canvas_offset: tuple[int, int] = (0, 0)
    screen_bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    dpi: int = 0

    @property
    def canvas_origin(self) -> tuple[int, int]:
        return (
            self.client_origin[0] + self.canvas_offset[0],
            self.client_origin[1] + self.canvas_offset[1],
        )

    @property
    def screen_rect(self) -> tuple[int, int, int, int]:
        x, y = self.canvas_origin
        return (x, y, x + self.canvas_size[0], y + self.canvas_size[1])

    @property
    def clipped(self) -> bool:
        """客户区是否小于画布（画布右下角被窗口边界切掉）。"""
        return (
            self.client_size[0] < self.canvas_offset[0] + self.canvas_size[0]
            or self.client_size[1] < self.canvas_offset[1] + self.canvas_size[1]
        )

    @property
    def on_screen(self) -> bool:
        """整块画布是否都在虚拟屏幕内（越界部分会被屏幕拷贝补黑）。"""
        left, top, right, bottom = self.screen_rect
        sx, sy, sr, sb = self.screen_bounds
        return left >= sx and top >= sy and right <= sr and bottom <= sb

    def point(self, x: float, y: float) -> tuple[int, int]:
        """画布坐标 → 屏幕像素。"""
        origin_x, origin_y = self.canvas_origin
        return (int(round(origin_x + x)), int(round(origin_y + y)))

    def canvas_point(self, x: float, y: float) -> tuple[float, float]:
        """屏幕像素 → 画布坐标（点不在画布内时仍按同一变换换算）。"""
        origin_x, origin_y = self.canvas_origin
        return (x - origin_x, y - origin_y)

    def to_json(self) -> dict:
        left, top, right, bottom = self.screen_rect
        return {
            "hwnd": self.hwnd,
            "client_origin": list(self.client_origin),
            "client_size": list(self.client_size),
            "canvas_size": list(self.canvas_size),
            "canvas_offset": list(self.canvas_offset),
            "canvas_origin": list(self.canvas_origin),
            "screen_rect": [left, top, right, bottom],
            "screen_bounds": list(self.screen_bounds),
            "clipped": self.clipped,
            "on_screen": self.on_screen,
            "dpi": self.dpi,
        }


def screen_bounds() -> tuple[int, int, int, int]:
    """虚拟屏幕矩形 ``(left, top, right, bottom)``（多显示器为整体）。"""
    user32 = _user32()
    left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    width = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    height = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    return (left, top, left + width, top + height)


def window_dpi(hwnd: int) -> int:
    """窗口所在显示器的 DPI（旧系统退回设备 DPI）；96 表示 100% 缩放。"""
    user32 = _user32()
    try:
        return int(user32.GetDpiForWindow(hwnd))
    except Exception:  # pragma: no cover - 旧系统没有该 API
        dc = user32.GetDC(0)
        try:
            return int(user32.GetDeviceCaps(dc, 88))
        finally:
            user32.ReleaseDC(0, dc)


def canvas_geometry(
    info: WindowInfo,
    canvas_size: tuple[int, int],
    *,
    offset: tuple[int, int] = (0, 0),
) -> CanvasGeometry:
    """按当前窗口信息构造画布几何（不改动窗口，也不抓帧）。"""
    return CanvasGeometry(
        hwnd=info.hwnd,
        client_origin=info.client_origin,
        client_size=info.client_size,
        canvas_size=(int(canvas_size[0]), int(canvas_size[1])),
        canvas_offset=(int(offset[0]), int(offset[1])),
        screen_bounds=screen_bounds(),
        dpi=window_dpi(info.hwnd),
    )


def _user32():
    if sys.platform != "win32":
        raise WindowError("窗口抓取只在 Windows 上可用")
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDPIAware()
    except Exception:  # pragma: no cover - 旧系统
        pass
    return user32


def _kernel32():
    return ctypes.windll.kernel32


def _info_from_hwnd(user32, hwnd: int) -> WindowInfo:
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    client = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(client))
    origin = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(origin))
    return WindowInfo(
        hwnd=int(hwnd),
        pid=int(pid.value),
        title=buffer.value,
        class_name=cls.value,
        window_rect=(rect.left, rect.top, rect.right, rect.bottom),
        client_size=(client.right - client.left, client.bottom - client.top),
        client_origin=(origin.x, origin.y),
    )


def list_windows() -> tuple[WindowInfo, ...]:
    """枚举所有可见且有标题的顶层窗口。"""
    user32 = _user32()
    result: list[WindowInfo] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _param):
        if user32.IsWindowVisible(hwnd):
            info = _info_from_hwnd(user32, hwnd)
            if info.title:
                result.append(info)
        return True

    user32.EnumWindows(callback_type(callback), 0)
    return tuple(result)


def find_window(
    *,
    title: str | None = None,
    hwnd: int | None = None,
    pid: int | None = None,
    class_name: str | None = None,
) -> WindowInfo:
    """按句柄、PID 或标题子串定位窗口。

    同时给出多个条件时全部必须匹配；标题比较忽略大小写。
    """
    if hwnd is not None:
        user32 = _user32()
        if not user32.IsWindow(hwnd):
            raise WindowError(f"窗口句柄不存在: {hwnd}")
        info = _info_from_hwnd(user32, hwnd)
        if title and title.lower() not in info.title.lower():
            raise WindowError(f"窗口 {hwnd} 标题 {info.title!r} 不匹配 {title!r}")
        return info
    if title is None and pid is None and class_name is None:
        raise WindowError("至少需要 title / hwnd / pid / class 之一")
    candidates = []
    for info in list_windows():
        if pid is not None and info.pid != pid:
            continue
        if class_name is not None and class_name.lower() not in info.class_name.lower():
            continue
        if title is not None and title.lower() not in info.title.lower():
            continue
        candidates.append(info)
    if not candidates:
        raise WindowError(f"找不到匹配的窗口: title={title!r} pid={pid} class={class_name!r}")
    if len(candidates) > 1 and title is not None:
        exact = [c for c in candidates if c.title.lower() == title.lower()]
        if len(exact) == 1:
            return exact[0]
    if len(candidates) > 1:
        described = ", ".join(f"{c.hwnd}:{c.title}" for c in candidates)
        raise WindowError(f"匹配到多个窗口，请用 --hwnd 指定: {described}")
    return candidates[0]


def foreground_hwnd() -> int:
    """当前前台窗口的句柄（没有则返回 0）。"""
    return int(_user32().GetForegroundWindow())


def bring_to_front(info: WindowInfo, *, timeout: float = 1.5) -> bool:
    """把窗口置前并尝试获得焦点，返回是否已成为前台窗口。"""
    user32 = _user32()
    kernel32 = _kernel32()
    if user32.GetForegroundWindow() == info.hwnd:
        return True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        foreground = user32.GetForegroundWindow()
        foreground_thread = user32.GetWindowThreadProcessId(foreground, None)
        current_thread = kernel32.GetCurrentThreadId()
        user32.AttachThreadInput(current_thread, foreground_thread, True)
        try:
            user32.BringWindowToTop(info.hwnd)
            user32.SetForegroundWindow(info.hwnd)
            user32.SetFocus(info.hwnd)
        finally:
            user32.AttachThreadInput(current_thread, foreground_thread, False)
        time.sleep(0.15)
        if user32.GetForegroundWindow() == info.hwnd:
            return True
    return False


GA_ROOT = 2


def window_from_point(x: float, y: float) -> int:
    """屏幕落点处接收鼠标输入的最内层窗口句柄（可能是子窗口）。"""
    user32 = _user32()
    point = wintypes.POINT(int(round(x)), int(round(y)))
    hwnd = int(user32.WindowFromPoint(point))
    if not hwnd:
        raise WindowError(f"落点 ({x:.0f}, {y:.0f}) 处没有窗口")
    return hwnd


def require_press_target(
    baseline: WindowInfo,
    x: float,
    y: float,
    *,
    foreground: int | None = None,
    canvas_size: tuple[int, int] | None = None,
    canvas_offset: tuple[int, int] = (0, 0),
    expect_canvas: tuple[float, float] | None = None,
    tolerance: float = 1.0,
) -> dict:
    """按下前的最后一道核对：前台窗口、几何、落点处的接收窗口与目标画布坐标。

    给出 ``canvas_size`` 时按“游戏画布”核对（阶段 13）：窗口可以移动、客户区可以比画布
    大，只要画布完整可见且落点在画布内就放行；窗口矩形与客户区几何的变化会记进结果
    （``moved`` / ``resized``），屏幕坐标仍能按当前画布原点复算。

    ``expect_canvas``（阶段 14）是计划里的**画布目标坐标**。预检之后窗口如果又移动，
    旧屏幕点在当前画布中会落到别的坐标；即使它仍落在同一个 HWND 内，这里也会拒绝，
    保证“预检通过、按下前又移动”不会点到相邻格。

    返回可直接写进轨迹的核对结果；不满足时抛 :class:`PressTargetError`，
    带上同样的字段与 ``code``（``lost-focus`` / ``window-changed``）。
    """
    user32 = _user32()
    receiver = window_from_point(x, y)
    root = int(user32.GetAncestor(receiver, GA_ROOT)) or receiver
    same_window = receiver == baseline.hwnd
    is_child = False if same_window else bool(user32.IsChild(baseline.hwnd, receiver))
    if foreground is None:
        foreground = int(user32.GetForegroundWindow())
    current = _info_from_hwnd(user32, baseline.hwnd)
    point = (int(round(x)), int(round(y)))
    geometry = None
    if canvas_size is None:
        client_point = (point[0] - current.client_origin[0], point[1] - current.client_origin[1])
        inside = (
            0 <= client_point[0] < current.client_size[0]
            and 0 <= client_point[1] < current.client_size[1]
        )
    else:
        geometry = canvas_geometry(current, canvas_size, offset=canvas_offset)
        client_point = geometry.canvas_point(point[0], point[1])
        inside = (
            0 <= client_point[0] < geometry.canvas_size[0]
            and 0 <= client_point[1] < geometry.canvas_size[1]
        )
    drift = None
    if expect_canvas is not None:
        drift = (
            round(client_point[0] - float(expect_canvas[0]), 2),
            round(client_point[1] - float(expect_canvas[1]), 2),
        )
    info = {
        "ok": True,
        "point": [point[0], point[1]],
        "client_point": [round(client_point[0], 2), round(client_point[1], 2)],
        "expected_canvas": None if expect_canvas is None else [round(float(v), 2) for v in expect_canvas],
        "drift": None if drift is None else list(drift),
        "foreground": foreground,
        "receiver": receiver,
        "root": root,
        "baseline": baseline.hwnd,
        "same_window": same_window,
        "is_child": is_child,
        "inside_client": inside,
        "moved": current.client_origin != baseline.client_origin,
        "resized": current.client_size != baseline.client_size,
        "canvas": None if geometry is None else geometry.to_json(),
        "code": None,
        "detail": "",
    }
    if drift is not None and (abs(drift[0]) > tolerance or abs(drift[1]) > tolerance):
        # 预检之后窗口又移动/缩放：旧屏幕点仍可能落在同一 HWND 内，但已经不对应目标格。
        raise PressTargetError(
            "window-changed",
            f"落点 {point} 在当前画布中是 ({client_point[0]:.1f}, {client_point[1]:.1f})，"
            f"偏离计划目标 ({expect_canvas[0]:.1f}, {expect_canvas[1]:.1f}) "
            f"共 ({drift[0]:+.1f}, {drift[1]:+.1f})px（预检后窗口又移动或缩放）；"
            "已作废本次点击，请重新抓帧并生成新计划",
            {**info, "ok": False, "code": "window-changed"},
        )
    if geometry is not None:
        if geometry.clipped:
            raise PressTargetError(
                "window-changed",
                f"客户区 {current.client_size} 小于画布 {geometry.canvas_size}，画面被裁切",
                {**info, "ok": False, "code": "window-changed"},
            )
        if not geometry.on_screen:
            raise PressTargetError(
                "window-changed",
                f"画布 {geometry.screen_rect} 越出屏幕 {geometry.screen_bounds}",
                {**info, "ok": False, "code": "window-changed"},
            )
    elif current.client_origin != baseline.client_origin or current.client_size != baseline.client_size:
        raise PressTargetError(
            "window-changed",
            f"窗口几何已变化：捕获时原点 {baseline.client_origin} 尺寸 {baseline.client_size}，"
            f"当前原点 {current.client_origin} 尺寸 {current.client_size}",
            {**info, "ok": False, "code": "window-changed"},
        )

    if foreground != baseline.hwnd:
        raise PressTargetError(
            "lost-focus",
            f"按下前目标窗口不在前台（前台 {foreground}，目标 {baseline.hwnd}）",
            {**info, "ok": False, "code": "lost-focus"},
        )
    if not (same_window or is_child):
        raise PressTargetError(
            "window-changed",
            f"落点 {point} 处接收输入的窗口 {receiver}（顶层 {root}）不是目标窗口 "
            f"{baseline.hwnd} 或其子窗口",
            {**info, "ok": False, "code": "window-changed"},
        )
    if not inside:
        raise PressTargetError(
            "window-changed",
            f"落点 {point} 不在目标窗口客户区内（客户区坐标 {client_point}）",
            {**info, "ok": False, "code": "window-changed"},
        )
    info["detail"] = (
        f"落点 {point} 由窗口 {receiver}"
        + ("（目标窗口本身）" if same_window else "（目标窗口的子窗口）")
        + " 接收"
    )
    if drift is not None:
        info["detail"] += (
            f"；画布落点 ({client_point[0]:.1f}, {client_point[1]:.1f}) "
            f"与计划目标偏差 ({drift[0]:+.1f}, {drift[1]:+.1f})px"
        )
    return info


# ---- 区域抓取（阶段 2B-4） --------------------------------------------------

#: 只记录一次的区域抓图统计（进程累计；会话按开始/结束时取差）。
_STAT_LOCK = threading.Lock()
_STATS: dict = {"grabs": 0, "rebuilds": 0, "failures": 0, "sizes": {}}
#: 每个线程一份句柄；句柄只允许在创建它的线程里抓图与释放。
_LOCAL = threading.local()
# 统计不应延长退出线程的抓图器寿命。
_GRABBERS: WeakSet[RegionGrabber] = WeakSet()


def _mss_screen():
    """新建一个 mss 实例（延迟导入：离线回放与测试不需要它）。"""
    import mss  # noqa: PLC0415 - 只在真正抓图时导入

    return mss.mss()


def validated_rect(left, top, width, height) -> tuple[int, int, int, int]:
    """校验抓图矩形：必须是整像素、宽高为正，否则抛 :class:`WindowError`（不抓图）。"""
    try:
        left, top, width, height = int(left), int(top), int(width), int(height)
    except (TypeError, ValueError) as exc:
        raise WindowError(
            f"抓图矩形非法：left={left!r} top={top!r} width={width!r} height={height!r}"
        ) from exc
    if width <= 0 or height <= 0:
        raise WindowError(f"抓图矩形宽高必须为正：{width}×{height}（left={left}, top={top}）")
    return (left, top, width, height)


class RegionGrabber:
    """一个线程一份的屏幕区域抓图器（mss 的 Windows 后端直接 BitBlt 请求矩形）。

    只做三件事：按矩形抓一帧 BGRA、把 BGRA 转成**独立、C 连续**的 RGB 数组、失败时释放
    句柄好让下一次重建。句柄不跨线程共用：``owner`` 记创建它的线程，抓图与释放都要求
    回到那个线程。
    """

    def __init__(self, factory=None) -> None:
        self._factory = factory if factory is not None else _mss_screen
        self._screen = None
        self.owner = threading.get_ident()
        self.grabs = 0
        self.rebuilds = 0
        self.failures = 0
        self.last_rect: tuple[int, int, int, int] | None = None

    @property
    def open(self) -> bool:
        return self._screen is not None

    def _handle(self):
        if self._screen is None:
            self._screen = self._factory()
        return self._screen

    def grab_bgra(self, left, top, width, height) -> np.ndarray:
        """按矩形抓一帧，返回 ``(height, width, 4)`` 的 BGRA（新分配的缓冲）。"""
        if threading.get_ident() != self.owner:
            # 句柄属于创建它的线程：跨线程调用会共用同一个 GDI 缓冲，直接拒绝。
            raise WindowError("区域抓图句柄不能在别的线程使用")
        rect = validated_rect(left, top, width, height)
        try:
            screen = self._handle()
            shot = screen.grab(
                {"left": rect[0], "top": rect[1], "width": rect[2], "height": rect[3]}
            )
            array = np.asarray(shot, dtype=np.uint8)
            if array.shape != (rect[3], rect[2], 4):
                raise ValueError(f"区域抓取尺寸不符，得到 {array.shape}")
        except Exception as exc:  # mss 的失败类型随驱动而异，统一成 WindowError
            self.failures += 1
            self.close()
            self.rebuilds += 1
            with _STAT_LOCK:
                _STATS["failures"] += 1
                _STATS["rebuilds"] += 1
            raise WindowError(
                f"区域抓取失败（{rect[2]}×{rect[3]} @ {rect[0]},{rect[1]}）：{exc}"
            ) from exc
        self.grabs += 1
        self.last_rect = rect
        key = f"{rect[2]}x{rect[3]}"
        with _STAT_LOCK:
            _STATS["grabs"] += 1
            _STATS["sizes"][key] = _STATS["sizes"].get(key, 0) + 1
        return array

    def close(self) -> bool:
        """在所属线程释放句柄；返回之前是否真的有句柄。"""
        screen, self._screen = self._screen, None
        if screen is None:
            return False
        try:
            screen.close()
        except Exception:  # pragma: no cover - 释放失败不影响后续重建
            self.failures += 1
        return True


def region_grabber() -> RegionGrabber:
    """取当前线程的区域抓图器（第一次调用时创建，并在本线程登记）。"""
    grabber = getattr(_LOCAL, "grabber", None)
    if grabber is None:
        grabber = RegionGrabber()
        _LOCAL.grabber = grabber
        with _STAT_LOCK:
            _GRABBERS.add(grabber)
    return grabber


def close_region_grabber() -> bool:
    """释放当前线程的句柄（只允许在本线程调用）；返回是否释放成功。"""
    grabber = getattr(_LOCAL, "grabber", None)
    if grabber is None:
        return False
    released = grabber.close()
    _LOCAL.grabber = None
    with _STAT_LOCK:
        _GRABBERS.discard(grabber)
    return released


def grab_region(
    left,
    top,
    width: int,
    height: int,
    *,
    timings: dict | None = None,
) -> np.ndarray:
    """按屏幕矩形抓一帧，返回 ``(height, width, 3)`` 的 uint8 RGB。

    这是实机唯一抓图入口：矩形原样交给后端 ``BitBlt``，不先抓全屏也不裁显示器。
    返回数组是新分配的、C 连续的 RGB（不是下一帧会被覆盖的屏幕缓冲，也不是 BGRA）。
    ``timings`` 给出时填入 ``grab``（抓取）与 ``convert``（通道重排 + 复制）毫秒耗时。
    """
    grabber = region_grabber()
    started = time.perf_counter()
    raw = grabber.grab_bgra(left, top, width, height)
    grabbed = time.perf_counter()
    # ``raw[:, :, 2::-1]`` 是 BGRA 里的 BGR 反序（→RGB）；ascontiguousarray 强制复制，
    # 既不与 mss 的内部缓冲共享，也不是负步长视图。
    rgb = np.ascontiguousarray(raw[:, :, 2::-1])
    finished = time.perf_counter()
    if timings is not None:
        timings["grab"] = round((grabbed - started) * 1000.0, 3)
        timings["convert"] = round((finished - grabbed) * 1000.0, 3)
    return rgb


def grab_stats() -> dict:
    """进程累计的区域抓图统计（次数、按尺寸计数、句柄重建/失败、线程数）。"""
    with _STAT_LOCK:
        return {
            "grabs": _STATS["grabs"],
            "rebuilds": _STATS["rebuilds"],
            "failures": _STATS["failures"],
            "threads": len(_GRABBERS),
            "sizes": dict(_STATS["sizes"]),
            "backend": "mss:bitblt",
        }


def reset_grab_stats() -> None:
    """把累计统计归零（测试与会话起止对比用；不影响句柄）。"""
    with _STAT_LOCK:
        _STATS.update({"grabs": 0, "rebuilds": 0, "failures": 0, "sizes": {}})


def capture_client(info: WindowInfo, *, focus: bool = True, settle: float = 0.25) -> np.ndarray:
    """抓取窗口客户区的屏幕像素，返回 ``(H, W, 3)`` 的 uint8 RGB 数组。

    ``focus=True`` 时先把窗口置前：该游戏不接受后台像素，屏幕拷贝会拿到遮挡物。
    抓取后若客户区尺寸与调用时不一致（窗口被缩放），抛 :class:`WindowError`。
    """
    user32 = _user32()
    if focus and not bring_to_front(info):
        raise WindowError(
            "无法把 Tametsi 窗口置前（可能被系统拒绝或被全屏窗口占用）。"
            "请手动切到游戏窗口后重试，或用 --frame 载入已保存的 PNG。"
        )
    time.sleep(settle)
    current = _info_from_hwnd(user32, info.hwnd)
    if current.client_size != info.client_size:
        raise WindowError(
            f"客户区尺寸已变化: 校准记录 {info.client_size}，当前 {current.client_size}；请重新校准"
        )
    x, y = current.client_origin
    width, height = current.client_size
    if width <= 0 or height <= 0:
        raise WindowError(f"客户区尺寸非法: {current.client_size}")
    # 只请求客户区矩形：客户区大于屏幕时由 BitBlt 补黑（与旧的全屏拷贝再裁剪一致）。
    array = grab_region(x, y, width, height)
    if array.size == 0 or array.shape[:2] != (height, width):
        raise WindowError(f"客户区抓取形状 {array.shape} 与客户区 {(height, width, 3)} 不一致")
    return array


def capture_canvas(
    info: WindowInfo,
    canvas_size: tuple[int, int],
    *,
    offset: tuple[int, int] = (0, 0),
    focus: bool = True,
    settle: float = 0.25,
    timings: dict | None = None,
) -> tuple[np.ndarray, CanvasGeometry]:
    """只抓“游戏画布”那一块屏幕像素，返回 ``(画面, 画布几何)``。

    画布尺寸来自标定（实测 1024×768）。抓帧前后各读一次窗口：几何按抓帧时的原点计算；
    客户区小于画布（被裁切）或画布越出虚拟屏幕（会补黑）都直接抛 :class:`WindowError`，
    不返回一半黑边/一半桌面的画面。

    ``timings`` 给出时填入分段毫秒耗时（``settle`` 主动等待、``geometry`` 窗口几何核对、
    ``grab`` 区域 BitBlt、``convert`` BGRA→RGB 复制、``region_w``/``region_h`` 底层请求的
    矩形尺寸、``total``）。只用于性能日志，异常路径不回填。
    """
    # 用 perf_counter：Windows 上 ``time.monotonic()`` 的分辨率只有 1/64 秒，
    # 抓帧分段会被量化成 0 或 15.6 毫秒，测不出真实开销。
    started = time.perf_counter()
    user32 = _user32()
    if focus and not bring_to_front(info):
        raise WindowError(
            "无法把 Tametsi 窗口置前（可能被系统拒绝或被全屏窗口占用）。"
            "请手动切到游戏窗口后重试，或用 --frame 载入已保存的 PNG。"
        )
    time.sleep(settle)
    waited = time.perf_counter()
    current = _info_from_hwnd(user32, info.hwnd)
    geometry = canvas_geometry(current, canvas_size, offset=offset)
    if geometry.clipped:
        raise WindowError(
            f"客户区 {current.client_size} 小于画布 {geometry.canvas_size}，"
            "游戏画面被窗口边界裁切；请把窗口放大到至少画布尺寸"
        )
    if not geometry.on_screen:
        raise WindowError(
            f"画布 {geometry.screen_rect} 越出屏幕 {geometry.screen_bounds}；"
            "越界部分会被补黑，无法用于识别，请把窗口移回屏幕内"
        )
    checked = time.perf_counter()
    left, top, right, bottom = geometry.screen_rect
    width, height = right - left, bottom - top
    interval: dict = {}
    array = grab_region(left, top, width, height, timings=interval)
    if array.size == 0:
        raise WindowError("抓取到空画面")
    expected = (canvas_size[1], canvas_size[0], 3)
    if array.shape != expected:
        raise WindowError(f"画布抓取形状 {array.shape} 与画布 {expected} 不一致")
    if timings is not None:
        finished = time.perf_counter()
        timings.update(
            {
                "settle": round((waited - started) * 1000.0, 3),
                "geometry": round((checked - waited) * 1000.0, 3),
                "grab": interval.get("grab", 0.0),
                "convert": interval.get("convert", 0.0),
                # 底层请求的区域（也是 BitBlt 的矩形）：尺寸恒定，值是抓图证据而非耗时。
                "region_w": width,
                "region_h": height,
                "total": round((finished - started) * 1000.0, 3),
            }
        )
    return array, geometry


def load_frame(path: str | Path) -> np.ndarray:
    """载入已保存的客户区 PNG，返回 ``(H, W, 3)`` 的 uint8 RGB 数组。"""
    path = Path(path)
    if not path.is_file():
        raise WindowError(f"画面文件不存在: {path}")
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"), dtype=np.uint8)


__all__ = [
    "CanvasGeometry",
    "PressTargetError",
    "RegionGrabber",
    "WindowError",
    "WindowInfo",
    "bring_to_front",
    "canvas_geometry",
    "capture_canvas",
    "capture_client",
    "close_region_grabber",
    "find_window",
    "foreground_hwnd",
    "grab_region",
    "grab_stats",
    "list_windows",
    "load_frame",
    "region_grabber",
    "require_press_target",
    "reset_grab_stats",
    "screen_bounds",
    "validated_rect",
    "window_dpi",
    "window_from_point",
]
