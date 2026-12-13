"""阶段 2B-4 只读基准：区域抓图耗时与背景统计快路。

这个基准**只读屏幕像素，不发送任何输入**：只按窗口客户区/画布矩形调用
``window.capture_client`` / ``window.capture_canvas``（``focus=False``），
再用抓到的帧对比 ``frame_background`` 传不传上一帧背景色的耗时。

回答两个问题：

1. 实机一次区域抓图（BitBlt 请求矩形 + BGRA→RGB 复制）实际花多少毫秒，
   请求的矩形尺寸是多少；
2. 「上一帧背景色」快路在同一帧上是否真的更快，返回值是否与整帧统计完全一致。

它**不**测整局收益：点击间隔、首击延迟、每局秒数、实际点击数、漏点与回退仍要由
F9 实机日志（``python -m tametsi.live.perf``）给出。基准里不出现任何整屏抓取
（旧路径 ``ImageGrab.grab`` 会先拷虚拟桌面），历史数字只引用日志。

用法::

    python -m tametsi.live.bench_grab                    # 默认 20 次，客户区 + 画布
    python -m tametsi.live.bench_grab --samples 30
    python -m tametsi.live.bench_grab --canvas 1024x768 --json
    python -m tametsi.live.bench_grab --frame F.png      # 只离线测背景快路
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np

from .calibration import frame_background
from .perf import percentiles
from .window import (
    WindowError,
    capture_canvas,
    capture_client,
    close_region_grabber,
    find_window,
    grab_region,
    grab_stats,
    load_frame,
    reset_grab_stats,
)

DEFAULT_SAMPLES = 20
DEFAULT_CANVAS = (1024, 768)


def _summary(values: list[float]) -> dict:
    p50, p95 = percentiles(values)
    return {
        "n": len(values),
        "p50_ms": round(p50, 3),
        "p95_ms": round(p95, 3),
        "mean_ms": round(float(np.mean(values)), 3) if values else 0.0,
        "max_ms": round(max(values), 3) if values else 0.0,
    }


def grab_client_benchmark(info, samples: int) -> dict:
    """按客户区矩形抓 N 次（``focus=False``，不改前台、不点击）。"""
    times: list[float] = []
    frame = None
    reset_grab_stats()
    for index in range(samples + 1):
        started = time.perf_counter()
        frame = capture_client(info, focus=False, settle=0.0)
        if index == 0:
            continue  # 预热：第一次要建 mss 句柄、碰页错误，不计入分位
        times.append((time.perf_counter() - started) * 1000.0)
    stats = grab_stats()
    return {
        "region": [info.client_origin[0], info.client_origin[1],
                   info.client_size[0], info.client_size[1]],
        "shape": None if frame is None else list(frame.shape),
        "timings": _summary(times),
        "grab_stats": stats,
    }


def grab_canvas_benchmark(info, canvas, samples: int) -> dict:
    """按画布矩形抓 N 次，并拆分抓取/转换/几何核对耗时。"""
    total: list[float] = []
    grab: list[float] = []
    convert: list[float] = []
    geometry: list[float] = []
    region = None
    frame = None
    reset_grab_stats()
    for index in range(samples + 1):
        parts: dict = {}
        started = time.perf_counter()
        frame, geom = capture_canvas(
            info, canvas, focus=False, settle=0.0, timings=parts
        )
        if index == 0:
            continue
        total.append((time.perf_counter() - started) * 1000.0)
        grab.append(float(parts.get("grab", 0.0)))
        convert.append(float(parts.get("convert", 0.0)))
        geometry.append(float(parts.get("geometry", 0.0)))
        region = [parts.get("region_w"), parts.get("region_h")]
    return {
        "region_wh": region,
        "screen_rect": list(geom.screen_rect),
        "shape": None if frame is None else list(frame.shape),
        "total": _summary(total),
        "grab": _summary(grab),
        "convert": _summary(convert),
        "geometry": _summary(geometry),
        "grab_stats": grab_stats(),
    }


def background_benchmark(frame: np.ndarray, repeats: int) -> dict:
    """同一帧上比较「整帧统计」与「上一帧背景色快路」。"""
    plain_times: list[float] = []
    fast_times: list[float] = []
    plain = fast = None
    hits = 0
    for _ in range(repeats):
        started = time.perf_counter()
        plain = frame_background(frame)
        plain_times.append((time.perf_counter() - started) * 1000.0)
        parts: dict = {}
        started = time.perf_counter()
        fast = frame_background(frame, plain, timings=parts)
        fast_times.append((time.perf_counter() - started) * 1000.0)
        hits += int(parts.get("background_fast") or 0)
    return {
        "background": list(plain or ()),
        "same_result": plain == fast,
        "fast_hits": hits,
        "plain": _summary(plain_times),
        "fast": _summary(fast_times),
        "speedup": round(
            (percentiles(plain_times)[0] / percentiles(fast_times)[0])
            if percentiles(fast_times)[0] > 0
            else 0.0,
            2,
        ),
    }


def rect_benchmark(left: int, top: int, width: int, height: int, samples: int) -> dict:
    """直接按给定矩形抓 N 次（窗口最小化时的等价测法；仍然只读、只请求该矩形）。"""
    total: list[float] = []
    grab: list[float] = []
    convert: list[float] = []
    frame = None
    reset_grab_stats()
    for index in range(samples + 1):
        parts: dict = {}
        started = time.perf_counter()
        frame = grab_region(left, top, width, height, timings=parts)
        if index == 0:
            continue
        total.append((time.perf_counter() - started) * 1000.0)
        grab.append(float(parts.get("grab", 0.0)))
        convert.append(float(parts.get("convert", 0.0)))
    return {
        "region": [left, top, width, height],
        "shape": None if frame is None else list(frame.shape),
        "total": _summary(total),
        "grab": _summary(grab),
        "convert": _summary(convert),
        "grab_stats": grab_stats(),
    }


def _parse_rect(text: str) -> tuple[int, int, int, int]:
    left, top, width, height = (int(item) for item in text.replace(" ", "").split(","))
    return (left, top, width, height)


def _parse_canvas(text: str) -> tuple[int, int]:
    width, height = text.lower().split("x", 1)
    return (int(width), int(height))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="阶段 2B-4 区域抓图只读基准")
    parser.add_argument("--window", default="Tametsi", help="窗口标题（默认 Tametsi）")
    parser.add_argument("--canvas", type=_parse_canvas, default=DEFAULT_CANVAS,
                        help="画布尺寸 WxH（默认 1024x768）")
    parser.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    parser.add_argument("--frame", help="只用这张 PNG 测背景快路，不碰窗口")
    parser.add_argument("--rect", type=_parse_rect,
                        help="直接抓这个屏幕矩形 L,T,W,H（窗口最小化时用；只读）")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("-o", "--out", help="JSON 输出路径")
    args = parser.parse_args(argv)

    result: dict = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "backend": "mss:bitblt",
        "note": "只读基准；不发送输入。整局收益请看 F9 实机日志（tametsi.live.perf）",
    }
    if args.rect:
        result["rect"] = list(args.rect)
        result["grab"] = rect_benchmark(*args.rect, max(1, args.samples))
    elif args.frame:
        frame = load_frame(args.frame)
        result["frame"] = str(args.frame)
        result["shape"] = list(frame.shape)
        result["background"] = background_benchmark(frame, max(1, args.samples))
    else:
        try:
            info = find_window(title=args.window)
        except WindowError as exc:
            print(f"找不到窗口 {args.window!r}：{exc}")
            return 1
        if info.client_size[0] <= 0 or info.client_size[1] <= 0:
            print(
                f"窗口 {args.window!r} 客户区为 {info.client_size}（多半已最小化）："
                "先用 --rect L,T,W,H 测同尺寸区域，或把游戏窗口还原后再跑。"
            )
            return 1
        result["window"] = info.to_json()
        result["client"] = grab_client_benchmark(info, max(1, args.samples))
        canvas = grab_canvas_benchmark(info, tuple(args.canvas), max(1, args.samples))
        result["canvas"] = canvas
        # 用刚抓到的画布帧做背景快路对比（不额外抓图）。
        frame, _geom = capture_canvas(info, tuple(args.canvas), focus=False, settle=0.0)
        result["background"] = background_benchmark(frame, max(1, args.samples))

    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"已写入 {path}")
    if args.json or not args.out:
        print(text)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        close_region_grabber()
