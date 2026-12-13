"""首击延迟的分段打点（阶段 2A）。

一条“计划 → 第一次真实按下”的链路横跨 GUI 线程、线程池与派发线程，因此：

- **只用同一个时钟**：``time.perf_counter()``（Windows 上是
  ``QueryPerformanceCounter``）。``time.monotonic()`` 在 Windows 上只有 1/64 秒
  分辨率，量不出 10 毫秒级的段；两种时钟的起点不同，混用会把间隔算成负数或几十秒。
- **只记标记，不记结论**：各段按标记顺序两两相减；嵌套关系（例如执行前截图与识别
  都含在“执行前整帧”里）由调用方在事件里另记，不在本模块相加。
- **不声称测得物理显示**：``gui_paint`` 只表示 GUI 线程把绘制请求提交给 Qt
  （``update()`` 返回）；真正合成与上屏不在本进程可测范围内。

用法::

    marks = {"plan": latency.now()}
    ...
    marks["gui_plan"] = latency.now()
    latency.chain(marks)   # {"plan_to_gui": 3.2, ..., "plan_to_first_press": 812.5}
"""

from __future__ import annotations

import time

#: 链路顺序：相邻两项相减得到一段耗时。任何一段缺失，后面的段全部跳过。
CHAIN = (
    "plan",  # 计划生成完成（控制器准备返回计划事件）
    "gui",  # GUI 线程收到计划事件
    "paint",  # 画板绘制请求已提交（update() 返回，不等于上屏）
    "dispatch",  # 派发线程已提交任务
    "apply",  # 适配器真正开始执行（线程池排队结束）
    "verify",  # 执行前整帧（截图 + 识别）完成
    "identity",  # 关卡身份核对完成
    "solve",  # 重解完成
    "planned",  # 按证明快照重建逐动作计划完成
    "preflight",  # 逐目标预检完成
    "probe",  # 第一个目标的批内轻量核对完成
    "press",  # 第一次真实按下
    "last",  # 最后一次真实按下
    "tail",  # 批尾整帧确认完成
)

#: 段名：``A_to_B``。
SEGMENTS = tuple(
    f"{start}_to_{end}" for start, end in zip(CHAIN, CHAIN[1:])
)

#: 首击前后的关键节点。
KEY_MARKS = ("plan", "gui", "paint", "dispatch", "press")


def now() -> float:
    """本链路唯一的时间源（秒）。"""
    return time.perf_counter()


def mark(marks: dict | None, name: str) -> float | None:
    """在 ``marks`` 上打一个标记；``marks`` 为 ``None`` 时什么都不做。"""
    if marks is None:
        return None
    value = now()
    marks[name] = value
    return value


def chain(marks: dict | None) -> dict[str, float]:
    """把标记换算成相邻段耗时（毫秒）；缺失的段直接不出现。

    另外给出三个跨段合计：

    - ``plan_to_first_press``：计划生成到第一次真实按下（本阶段的主指标）；
    - ``plan_to_first_probe``：计划生成到第一次批内探测完成；
    - ``dispatch_to_first_press``：派发线程提交到第一次真实按下（线程池 + 适配器）；
    - ``preflight_to_first_press``：逐目标预检完成到第一次真实按下。
    """
    marks = marks or {}
    spans: dict[str, float] = {}
    for start, end in zip(CHAIN, CHAIN[1:]):
        first, second = marks.get(start), marks.get(end)
        if first is None or second is None:
            continue
        spans[f"{start}_to_{end}"] = round((second - first) * 1000.0, 3)
    for name, start, end in (
        ("plan_to_first_press", "plan", "press"),
        ("plan_to_first_probe", "plan", "probe"),
        ("dispatch_to_first_press", "dispatch", "press"),
        ("preflight_to_first_press", "preflight", "press"),
    ):
        first, second = marks.get(start), marks.get(end)
        if first is not None and second is not None:
            spans[name] = round((second - first) * 1000.0, 3)
    return spans


def missing(marks: dict | None, *, until: str = "press") -> list[str]:
    """链路里在 ``until`` 之前缺失的标记名（用于诊断“为什么没有首击延迟”）。"""
    marks = marks or {}
    absent: list[str] = []
    for name in CHAIN:
        if name not in marks:
            absent.append(name)
        if name == until:
            break
    return absent


__all__ = ["CHAIN", "KEY_MARKS", "SEGMENTS", "chain", "mark", "missing", "now"]
