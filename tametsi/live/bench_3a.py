"""阶段 3A 只读离线基准：标题评分复用与精确背景候选统计。

这个基准**只读磁盘上的保存帧**，不抓屏、不发送输入，回答两个问题：

1. **A（标题评分复用）**：同一批帧按 ``bench_incremental.frames`` 的顺序回放，
   ``scan_title``（无缓存基准）与 ``TitleScorer``（按图案字节复用评分）的完整返回是否
   逐帧一致，命中率与 P50/P95 差多少。
2. **B（背景候选统计）**：同一帧上比较原始整帧统计、2B-4 严格过半快路、3A-B 候选精确
   计数三种做法，返回的背景值必须完全相同；再报各自耗时与命中/回落次数。

默认样本是 ``live/.local-data`` 里的 Menger Sponge 回放序列、UFO 与 Doughnut 保存帧。
**没有 X894 Satellite / X896 Weave 的保存帧**，所以这两关只能用合成“不过半”图案演示
候选统计的证明与回落路径；不要用本基准的离线差值推算整局速度。区域抓图的 mss 成本仍由
``bench_grab`` 测量；A 与 B 作用在不同阶段，同时开启就是两个开关各自为真（旧版 / 仅 A /
仅 B / A+B 的对照可分别从两节读数组合）。

用法::

    python -m tametsi.live.bench_3a
    python -m tametsi.live.bench_3a --repeats 5 --json
    python -m tametsi.live.bench_3a --sequence 目录 -o tametsi/live/.local-data/bench_3a/run.json
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
from PIL import Image

from .bench_incremental import DEFAULT_SEQUENCE, frames
from .calibration import frame_background
from .catalog import LayoutCatalog
from .install import game_font
from .perf import percentiles
from .titlematch import TitleScorer, scan_title

LOCAL_DATA = Path(__file__).resolve().parent / ".local-data"

#: 背景样本：三张真实保存帧 + 两张合成“不过半”图案（只在没有实机帧时演示路径）。
BACKGROUND_FRAMES = (
    ("UFO", LOCAL_DATA / "output/ufo_public_clue_review/client_frame.png"),
    ("Doughnut", LOCAL_DATA / "output/doughnut_color_hud_review/client_frame.png"),
    ("Menger Sponge", LOCAL_DATA / "stage12_acceptance/menger_run/opening/frame.png"),
)


def _summary(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50_ms": 0.0, "p95_ms": 0.0, "total_ms": 0.0}
    p50, p95 = percentiles(values)
    return {
        "n": len(values),
        "p50_ms": round(p50, 3),
        "p95_ms": round(p95, 3),
        "total_ms": round(float(sum(values)), 3),
    }


def _stripped(result: dict) -> dict:
    """去掉只作诊断的缓存/计时字段，比较完整业务结果。"""
    payload = dict(result)
    payload.pop("cache", None)
    payload.pop("timings", None)
    return payload


def _bands(rows, shape: tuple[int, int] = (768, 1024)) -> np.ndarray:
    height, width = shape
    image = np.zeros((height, width, 3), dtype=np.uint8)
    y = 0
    for color, fraction in rows:
        stop = min(height, y + int(round(height * fraction)))
        image[y:stop] = color
        y = stop
    if y < height:
        image[y:] = rows[-1][0]
    return image


def _load(path: Path) -> np.ndarray | None:
    if not path.is_file():
        return None
    return np.asarray(Image.open(path).convert("RGB"))


def run_title(paths, *, repeats: int, warmup: int) -> dict:
    """回放标题序列，比较无缓存评分与按图案复用评分。"""
    catalog = LayoutCatalog()
    entries = tuple(catalog.entries)
    font = game_font(catalog.game_dir)
    if not entries or font is None:
        return {
            "available": False,
            "reason": "关卡目录或游戏字体不可用，跳过标题评分对照",
        }
    images = []
    for path in paths:
        image = _load(Path(path))
        if image is not None:
            images.append((str(path), image))
    if not images:
        return {"available": False, "reason": "序列里没有可读的 frame.png"}

    scorer = TitleScorer(entries, font_path=str(font))
    old_times: list[float] = []
    new_times: list[float] = []
    cold_new: list[float] = []
    cold_scored: list[float] = []
    differences: list[str] = []
    hits = 0
    misses = 0
    for pass_index in range(warmup + repeats + 1):
        for label, image in images:
            started = time.perf_counter()
            old = scan_title(image, entries, font_path=str(font))
            old_ms = (time.perf_counter() - started) * 1000.0
            started = time.perf_counter()
            new = scorer.scan(image)
            new_ms = (time.perf_counter() - started) * 1000.0
            if _stripped(old) != _stripped(new):
                differences.append(label)
            if pass_index == 0:
                cold_new.append(new_ms)
                if new["cache"]["status"] == "miss":
                    cold_scored.append(new_ms)
                continue
            if pass_index <= warmup:
                continue  # 预热：图案已进缓存，不计入分位
            old_times.append(old_ms)
            new_times.append(new_ms)
            if new["cache"]["status"] == "hit":
                hits += 1
            else:
                misses += 1
    return {
        "available": True,
        "frames": len(images),
        "sequence": str(paths[0]) if paths else None,
        "repeats": repeats,
        "warmup": warmup,
        "old": _summary(old_times),
        "reuse": _summary(new_times),
        "cold_reuse": _summary(cold_new),
        "cold_scored": _summary(cold_scored),
        "cold_hits": len(cold_new) - len(cold_scored),
        "hits": hits,
        "misses": misses,
        "hit_rate": round(hits / max(1, hits + misses), 4),
        "stats": dict(scorer.stats),
        "differences": differences[:10],
        "same": not differences,
    }


def _bench_background(image: np.ndarray, *, repeats: int, warmup: int) -> dict:
    plain = frame_background(image, probe=False)
    modes = {
        "old": [],
        "strict": [],
        "probe": [],
    }
    probe_modes: dict[str, int] = {}
    strict_hits = 0
    for index in range(warmup + repeats):
        started = time.perf_counter()
        old = frame_background(image, probe=False)
        old_ms = (time.perf_counter() - started) * 1000.0
        started = time.perf_counter()
        strict_parts: dict = {}
        strict = frame_background(image, plain, timings=strict_parts, probe=False)
        strict_ms = (time.perf_counter() - started) * 1000.0
        started = time.perf_counter()
        probe_parts: dict = {}
        probed = frame_background(image, plain, timings=probe_parts, probe=True)
        probe_ms = (time.perf_counter() - started) * 1000.0
        if old != plain or strict != plain or probed != plain:
            raise SystemExit("背景统计结果不一致：优化路径改变了返回值")
        if index < warmup:
            continue
        modes["old"].append(old_ms)
        modes["strict"].append(strict_ms)
        modes["probe"].append(probe_ms)
        strict_hits += int(strict_parts.get("background_fast") or 0)
        mode = str(probe_parts.get("background_mode"))
        probe_modes[mode] = probe_modes.get(mode, 0) + 1
    return {
        "background": list(plain),
        "old": _summary(modes["old"]),
        "strict": _summary(modes["strict"]),
        "probe": _summary(modes["probe"]),
        "strict_hits": strict_hits,
        "probe_modes": probe_modes,
    }


def run_background(*, repeats: int, warmup: int) -> dict:
    rows = []
    for name, path in BACKGROUND_FRAMES:
        image = _load(path)
        if image is None:
            rows.append({"name": name, "path": str(path), "available": False})
            continue
        row = {"name": name, "path": str(path), "available": True}
        row.update(_bench_background(image, repeats=repeats, warmup=warmup))
        rows.append(row)
    synthetic = {
        "不过半：40/35/25（可证明）": _bands(
            [((20, 0, 35), 0.40), ((30, 0, 45), 0.35), ((40, 0, 55), 0.25)]
        ),
        "不过半：40/40/20（平票回落）": _bands(
            [((20, 0, 35), 0.40), ((30, 0, 45), 0.40), ((40, 0, 55), 0.20)]
        ),
    }
    for name, image in synthetic.items():
        row = {"name": name, "path": None, "available": True, "synthetic": True}
        row.update(_bench_background(image, repeats=repeats, warmup=warmup))
        rows.append(row)
    return {
        "frames": rows,
        "repeats": repeats,
        "warmup": warmup,
        "note": (
            "保存帧只有 UFO、Doughnut、Menger Sponge；X894 Satellite / X896 Weave "
            "没有离线保存帧，不能据此推算整局收益"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tametsi.live.bench_3a",
        description="阶段 3A 只读离线基准：标题评分复用与精确背景候选统计",
    )
    parser.add_argument("--sequence", default=str(DEFAULT_SEQUENCE), help="标题回放序列目录")
    parser.add_argument("--repeats", type=int, default=3, help="预热后的重复次数")
    parser.add_argument("--warmup", type=int, default=1, help="预热次数")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("-o", "--out", help="JSON 输出路径")
    args = parser.parse_args(argv)

    repeats = max(1, int(args.repeats))
    warmup = max(0, int(args.warmup))
    sequence = Path(args.sequence)
    paths = frames(sequence) if sequence.is_dir() else []
    result = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "backend": "offline-frames",
        "note": "只读离线基准；不抓屏、不发送输入。整局收益须由 F9 日志给出",
        "sequence": str(sequence),
        "title": run_title(paths, repeats=repeats, warmup=warmup),
        "background": run_background(repeats=repeats, warmup=warmup),
    }
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        print(f"已写入 {target}")
    if args.json or not args.out:
        print(text)
        return 0 if result["title"].get("same", True) else 1

    title = result["title"]
    print(f"标题回放：{title.get('frames')} 帧，预热 {warmup}，重复 {repeats}")
    if title.get("available"):
        print(
            f"  旧版（无缓存） P50 {title['old']['p50_ms']:.1f} / "
            f"P95 {title['old']['p95_ms']:.1f} ms"
        )
        print(
            f"  A 复用评分   P50 {title['reuse']['p50_ms']:.1f} / "
            f"P95 {title['reuse']['p95_ms']:.1f} ms"
        )
        print(
            f"  冷启动首轮   P50 {title['cold_reuse']['p50_ms']:.1f} ms，"
            f"其中真正评分 {title['cold_scored']['n']} 帧 "
            f"P50 {title['cold_scored']['p50_ms']:.1f} ms，"
            f"首轮命中 {title['cold_hits']} / {title['cold_reuse']['n']}"
        )
        print(
            f"  预热后      命中 {title['hits']} / {title['hits'] + title['misses']}"
            f"（{title['hit_rate'] * 100:.0f}%），结果一致 {title['same']}"
        )
    else:
        print(f"  跳过：{title.get('reason')}")
    print("背景统计（同一帧三档，返回值必须相同）：")
    for row in result["background"]["frames"]:
        if not row.get("available"):
            print(f"  {row['name']}：缺失 {row['path']}")
            continue
        print(
            f"  {row['name']}：旧 {row['old']['p50_ms']:.2f} / "
            f"过半 {row['strict']['p50_ms']:.2f} / "
            f"候选 {row['probe']['p50_ms']:.2f} ms"
            f"（过半命中 {row.get('strict_hits')}/{repeats}"
            f"，候选路径 {row.get('probe_modes')}）"
        )
    print(f"  说明：{result['background']['note']}")
    return 0 if title.get("same", True) else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
