"""同帧读格微基准：``read_tile`` 不传背景色 vs 传同一帧背景色。

用途（PHASE_2A_PROMPT.md 的「复现读格开销」）：

- **同一帧、同一批目标格**：只加载一次帧，两种读法读的格子完全一致。
- **复现旧开销**：不传 ``background`` 时 ``read_tile`` 会对**每一格**重做一遍全图
  ``np.unique``；这是阶段 2A 要消掉的重复计算。
- **证明读数不变**：两种读法读出的 ``state`` / ``fill`` / ``note`` 必须逐格相同，
  省下来的只能是重复计算，不能是识别质量的妥协。
- **预热后重复**：默认预热 1 次、重复 5 次，报样本数、中位数、P95。
- **不改用户的标定/计数/模板**：``save=False`` / ``save_cache=False``。

用法::

    python -m tametsi.live.bench_read                     # Menger Sponge 前 30 格
    python -m tametsi.live.bench_read --tiles 60          # 改格子数
    python -m tametsi.live.bench_read --frame F.png --puzzle extra:X853
    python -m tametsi.live.bench_read --json              # 机器可读输出

这个基准只回答「同一帧里单格复读的固定开销有多大」，不构成整局提升的证据：
整局提升还要看真机首击链路日志（见 ``tametsi.live.perf``）。
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from ..pos_det import Puzzle
from .bench import DEFAULT_SAMPLES, LOCAL_DATA
from .calibration import frame_background
from .catalog import resolve_layout
from .counts import CountCache
from .glyphs import GlyphStore
from .perf import percentiles
from .recognize import MATCH_THRESHOLD, Recognition, TileReading, read_tile, recognize, same_frame_reading
from .report import resolve_calibration
from .theme import DEFAULT_THEME
from .window import load_frame

#: 默认读取的目标格数量（Menger Sponge 前 30 格，与路线图计时实验同口径）。
DEFAULT_TILES = 30


def reading_signature(reading: TileReading) -> tuple:
    """一格读数的可比较摘要（用来证明两种读法结果一致）。

    除了 ``state`` 还把 ``value`` / ``text`` / ``confidence`` / ``fill`` 一并纳入：
    如果换个背景色会改变模板匹配得分，这里就会不等，省时也就不能算合法优化。
    """
    return (
        reading.tile_id,
        reading.state.value,
        reading.value,
        reading.text,
        round(float(reading.confidence), 6),
        reading.note or "",
        None if reading.fill is None else tuple(int(v) for v in reading.fill),
    )


def pick_tiles(puzzle: Puzzle, count: int) -> list[str]:
    """按关卡定义顺序取前 ``count`` 个格子（``count <= 0`` 表示全部）。"""
    ids = [tile.id for tile in puzzle.tiles]
    if count and count > 0:
        return ids[: int(count)]
    return ids


def benchmark_tiles(
    puzzle: Puzzle,
    image,
    calibration,
    tile_ids: list[str],
    *,
    theme=DEFAULT_THEME,
    glyphs: GlyphStore | None = None,
    threshold: float = MATCH_THRESHOLD,
    repeats: int = 5,
    warmup: int = 1,
    recognition=None,
) -> dict:
    """同一帧上对照三种读法的开销：

    - ``recomputed``：每格重算背景色（阶段 1 的写法）。
    - ``reused``：复用同一帧背景色（2A 的 ``background`` 参数）。
    - ``recognition``：直接复用整帧识别读数（2A 的 ``same_frame_reading``，预检/批内
      探测走这条路；只在 ``recognition`` 给出时测）。

    三种读法读出的格子必须完全一致，否则省时不算合法优化。
    """
    repeats = max(1, int(repeats))
    glyphs = glyphs if glyphs is not None else GlyphStore.load()

    # 背景色只算一次，作为「复用」路径的输入，并单独计时。
    background_samples: list[float] = []
    background = None
    for _ in range(max(1, int(warmup)) + repeats):
        started = time.perf_counter()
        value = frame_background(image)
        background_samples.append((time.perf_counter() - started) * 1000.0)
        if background is None:
            background = value
    background_ms = background_samples[max(0, int(warmup)):]

    def read_recomputed(tile_id: str) -> TileReading:
        return read_tile(
            puzzle, image, calibration, tile_id,
            theme=theme, glyphs=glyphs, threshold=threshold,
        )

    def read_reused(tile_id: str) -> TileReading:
        return read_tile(
            puzzle, image, calibration, tile_id,
            theme=theme, glyphs=glyphs, threshold=threshold,
            background=background,
        )

    def read_recognition(tile_id: str):
        return same_frame_reading(recognition, calibration, theme, tile_id)

    modes: dict[str, dict] = {
        "recomputed": {"read": read_recomputed},
        "reused": {"read": read_reused},
    }
    if recognition is not None:
        modes["recognition"] = {"read": read_recognition}

    results: dict[str, dict] = {}
    readings: dict[str, list[tuple]] = {}
    for name, options in modes.items():
        reader = options["read"]
        for _ in range(max(0, int(warmup))):
            for tile_id in tile_ids:
                reader(tile_id)
        totals: list[float] = []
        per_tile: dict[str, list[float]] = {tile_id: [] for tile_id in tile_ids}
        signature: list[tuple] = []
        for _ in range(repeats):
            batch_started = time.perf_counter()
            signature = []
            for tile_id in tile_ids:
                started = time.perf_counter()
                reading = reader(tile_id)
                per_tile[tile_id].append((time.perf_counter() - started) * 1000.0)
                signature.append(None if reading is None else reading_signature(reading))
            totals.append((time.perf_counter() - batch_started) * 1000.0)
        readings[name] = signature
        p50, p95 = percentiles(totals)
        tile_p50, tile_p95 = percentiles([v for values in per_tile.values() for v in values])
        results[name] = {
            "samples": len(totals),
            "tiles": len(tile_ids),
            "total_median_ms": round(p50, 3),
            "total_p95_ms": round(p95, 3),
            "per_tile_median_ms": round(tile_p50, 3),
            "per_tile_p95_ms": round(tile_p95, 3),
        }

    baseline = readings["recomputed"]
    same = all(readings[name] == baseline for name in readings)
    recomputed = results["recomputed"]["total_median_ms"]
    reused = results["reused"]["total_median_ms"]
    ratio = (recomputed / reused) if reused > 0 else 0.0
    return {
        "repeats": repeats,
        "warmup": warmup,
        "tile_count": len(tile_ids),
        "tiles": list(tile_ids),
        "background": list(background) if background is not None else None,
        "background_ms": {
            "samples": len(background_ms),
            "median_ms": round(percentiles(background_ms)[0], 3),
            "p95_ms": round(percentiles(background_ms)[1], 3),
        },
        "results": results,
        "readings_identical": same,
        "saved_ms": round(recomputed - reused, 3),
        "speedup": round(ratio, 2),
        "diff": (
            []
            if same
            else [
                {"tile": index, "recomputed": list(base), "other": list(other)}
                for name in readings
                if name != "recomputed"
                for index, (base, other) in enumerate(zip(baseline, readings[name]))
                if base != other
            ]
        ),
    }


def benchmark_sample(
    sample: dict,
    *,
    root: str | Path | None = None,
    tiles: int = DEFAULT_TILES,
    repeats: int = 5,
    warmup: int = 1,
    glyphs: GlyphStore | None = None,
) -> dict:
    """解析布局 + 只读识别 + 单格复读对照；样本缺失时返回 ``{"skipped": 原因}``。"""
    base = Path(root) if root is not None else LOCAL_DATA
    frame_path = Path(sample["frame"])
    if not frame_path.is_absolute():
        frame_path = base / frame_path
    if not frame_path.is_file():
        return {"name": sample.get("name"), "puzzle": sample.get("puzzle"), "skipped": "本地样本缺失"}
    try:
        puzzle = resolve_layout(sample["puzzle"])
    except Exception as exc:  # noqa: BLE001 - 缺游戏目录时按“跳过”报告
        return {
            "name": sample.get("name"),
            "puzzle": sample.get("puzzle"),
            "skipped": f"布局不可解析：{type(exc).__name__}: {exc}",
        }
    image = load_frame(frame_path)
    calibration = resolve_calibration(puzzle, image, save=False)
    if glyphs is None:
        glyphs = GlyphStore.load()
    # 先整帧识别一次：第三种读法（复用识别读数）需要这份结果做输入。
    # 识别本身不计入对照，两个读法吃的是同一份 ``Recognition``。
    recognition = recognize(
        puzzle,
        image,
        calibration,
        glyphs=glyphs,
        count_cache=CountCache.load(puzzle.id, (int(image.shape[1]), int(image.shape[0]))),
        save_cache=False,
    )
    measured = benchmark_tiles(
        puzzle,
        image,
        calibration,
        pick_tiles(puzzle, tiles),
        glyphs=glyphs,
        repeats=repeats,
        warmup=warmup,
        recognition=recognition,
    )
    return {
        "name": sample.get("name") or puzzle.title,
        "puzzle": puzzle.id,
        "title": puzzle.title,
        "frame": str(sample["frame"]),
        "note": sample.get("note") or "",
        "recognize_status": recognition.status,
        "recognize_ms": recognition.timings.get("total"),
        **measured,
    }


def format_sample(sample: dict) -> str:
    """一个样本的人类可读报告。"""
    name = sample.get("name") or "样本"
    if sample.get("skipped"):
        return f"== {name} [{sample.get('puzzle')}] 跳过：{sample['skipped']}"
    results = sample["results"]
    recomputed = results["recomputed"]
    reused = results["reused"]
    reused_recognition = results.get("recognition")
    labels = {
        "recomputed": "逐格重算背景",
        "reused": "复用同帧背景",
        "recognition": "复用识别读数",
    }
    lines = [
        f"== {name} [{sample['puzzle']}] {sample['title']}  帧 {sample['frame']}",
        f"   目标格 {sample['tile_count']} 个 | 本帧背景色 {tuple(sample['background'])}"
        f" | 单独计算 {sample['background_ms']['median_ms']:.1f} ms",
        f"   预热 {sample['warmup']} 次，重复 {sample['repeats']} 次"
        f"（整帧识别 {sample.get('recognize_ms') or 0:.1f} ms，状态 {sample.get('recognize_status')}）",
        "   读法            样本  合计中位数ms  P95ms  单格中位数ms  单格P95ms",
    ]
    for key in ("recomputed", "reused", "recognition"):
        item = results.get(key)
        if item is None:
            continue
        lines.append(
            f"   {labels[key].ljust(12)}{item['samples']:>6}"
            f"{item['total_median_ms']:>13.1f}{item['total_p95_ms']:>8.1f}"
            f"{item['per_tile_median_ms']:>14.2f}{item['per_tile_p95_ms']:>10.2f}"
        )
    lines.append(
        f"   复用背景省 {sample['saved_ms']:.1f} ms（{sample['speedup']:.1f}×）"
        + (
            f"；复用识别读数再省 "
            f"{recomputed['total_median_ms'] - reused_recognition['total_median_ms']:.1f} ms"
            if reused_recognition
            else ""
        )
        + f"；各读法读数{'完全一致' if sample['readings_identical'] else '不一致'}"
    )
    if not sample["readings_identical"]:
        for item in sample["diff"][:8]:
            lines.append(f"     差异 {item['tile']}：{item['recomputed']} → {item['other']}")
    lines.append(
        "   注意：这里省下的是同一帧里单格复读的固定开销，"
        "不等于整局提速；整局要看真机首击链路日志。"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Tametsi 同帧读格微基准：逐格重算背景色 vs 复用同帧背景色"
    )
    parser.add_argument("--frame", help="客户区 PNG 路径；给出时只跑这一个样本")
    parser.add_argument("--puzzle", help="关卡（名称/编号/preset:N/extra:ID/.puz）")
    parser.add_argument("--root", help="默认样本根目录，默认为 tametsi/live/.local-data")
    parser.add_argument(
        "--tiles", type=int, default=DEFAULT_TILES,
        help=f"读取的目标格数量，0 表示全部（默认 {DEFAULT_TILES}）",
    )
    parser.add_argument("--repeats", type=int, default=5, help="预热后的重复次数（默认 5）")
    parser.add_argument("--warmup", type=int, default=1, help="预热次数（默认 1）")
    parser.add_argument("--json", action="store_true", help="输出原始 JSON")
    args = parser.parse_args(argv)

    samples = [DEFAULT_SAMPLES[0]]
    if args.frame:
        if not args.puzzle:
            parser.error("--frame 需要同时给出 --puzzle")
        samples = [{"name": Path(args.frame).stem, "puzzle": args.puzzle, "frame": args.frame}]

    glyphs = GlyphStore.load()
    reports = []
    for sample in samples:
        try:
            reports.append(
                benchmark_sample(
                    sample,
                    root=args.root,
                    tiles=args.tiles,
                    repeats=args.repeats,
                    warmup=args.warmup,
                    glyphs=glyphs,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 单个样本失败不影响其他样本
            reports.append(
                {
                    "name": sample.get("name"),
                    "puzzle": sample.get("puzzle"),
                    "skipped": f"对照失败：{type(exc).__name__}: {exc}",
                }
            )
    if args.json:
        print(json.dumps({"samples": reports}, ensure_ascii=False, indent=2))
    else:
        for report in reports:
            print(format_sample(report))
            print()
        print("未修改任何标定、计数或模板缓存。")
    return 0


__all__ = [
    "DEFAULT_TILES",
    "benchmark_sample",
    "benchmark_tiles",
    "format_sample",
    "main",
    "pick_tiles",
    "reading_signature",
]


if __name__ == "__main__":
    raise SystemExit(main())
