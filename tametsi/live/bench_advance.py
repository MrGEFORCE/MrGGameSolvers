"""标雷期间提前识别的离线回放基准（阶段 2B-3）。

按**真实时间顺序**把一段已保存的帧序列切成连续三元组 ``(verify, source, tail)``，
模拟一批动作的形状：

- ``verify``：批次开始前的整帧（冻结证明、建上一帧缓存）；
- ``source``：本批翻开都按下之后、标雷开始之前的那一帧（相当于首个标雷 probe 画面）；
- ``tail``：末击之后的真实批尾帧。

``source → tail`` 之间发生变化的格就是"本批红格"（会被跳过，不进候选）。两侧从**同一份**
``verify`` 缓存状态出发：

- **关**：末击后按 2B-2 的规则整帧识别（只沿用 verify 帧里没变的格）；
- **开**：先用后台任务读 ``source`` 的非红格，末击后逐格核对像素再沿用，其余仍重读。

逐格、``Observation``、求解动作三项都必须一致，再看耗时。这只说明「同一序列、同一字库下
提前识别与不提前识别等价」，**不是** X894/X895/X896 的实测收益：真实批次的旗数、标雷
窗口与画面变化都比这里更宽。

用法：

```
python -m tametsi.live.bench_advance
python -m tametsi.live.bench_advance --sequence 目录 --no-solve
python -m tametsi.live.bench_advance --json
```
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

from . import catalog
from .advance import AdvancePrefetcher, AdvanceRequest, freeze
from .bench_incremental import DEFAULT_SEQUENCE, _analysis, _diff_tiles, _percentile, _reading_json, frames
from .calibration import Calibration
from .glyphs import GlyphStore
from .incremental import FrameCache
from .recognize import recognize
from .step import solve_snapshot
from .theme import DEFAULT_THEME


def _load(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"))


def _changed_tiles(puzzle, source: np.ndarray, tail: np.ndarray, calibration) -> set[str]:
    """``source → tail`` 像素有变化的格：在回放里扮演"本批红格"。"""
    changed: set[str] = set()
    for tile in puzzle.tiles:
        center = calibration.tile_center(tile)
        if center is None:  # pragma: no cover - 标定正常时不会走到
            continue
        x = int(round(center[0]))
        y = int(round(center[1]))
        half = 10
        x0, x1 = max(0, x - half), min(source.shape[1] - 1, x + half)
        y0, y1 = max(0, y - half), min(source.shape[0] - 1, y + half)
        if not np.array_equal(source[y0 : y1 + 1, x0 : x1 + 1], tail[y0 : y1 + 1, x0 : x1 + 1]):
            changed.add(tile.id)
    return changed


def run(sequence: Path, *, solve: bool, time_limit: float = 15.0) -> dict:
    paths = frames(sequence)
    if len(paths) < 3:
        raise SystemExit(f"{sequence} 里只有 {len(paths)} 帧，至少要 3 帧才能切成一批")
    first = _reading_json(paths[0])
    puzzle = catalog.resolve_layout(first["puzzle"]["id"])
    calibration = Calibration.from_json(first["calibration"])
    glyphs = GlyphStore.load()

    rows: list[dict] = []
    off_ms: list[float] = []
    on_ms: list[float] = []
    thread_ms: list[float] = []
    problems: list[str] = []
    used_tiles = 0
    candidate_tiles = 0
    for index in range(1, len(paths) - 1):
        verify = _load(paths[index - 1])
        source = _load(paths[index])
        tail = _load(paths[index + 1])
        label = str(paths[index].relative_to(sequence)).replace("\\", "/")
        changed = _changed_tiles(puzzle, source, tail, calibration)

        # 关：2B-2 的规则，从 verify 那一帧的缓存状态出发。
        off_cache = FrameCache(mode="on", audit_every=99)
        try:
            recognize(puzzle, verify, calibration, glyphs=glyphs, cache=off_cache, save_cache=False)
            started = time.perf_counter()
            off = recognize(puzzle, tail, calibration, glyphs=glyphs, cache=off_cache,
                            save_cache=False)
            off_ms.append((time.perf_counter() - started) * 1000.0)
        except Exception as exc:
            problems.append(f"{label}: 未开启侧识别失败 {type(exc).__name__}: {exc}")
            continue

        on_cache = FrameCache(mode="on", audit_every=99)
        recognize(puzzle, verify, calibration, glyphs=glyphs, cache=on_cache, save_cache=False)
        prefetcher = AdvancePrefetcher(mode="on", min_flags=1, wait=2.0)
        reason = prefetcher.submit(
            AdvanceRequest(
                key=f"replay#{index}",
                puzzle=puzzle,
                frame=freeze(source),
                calibration=calibration,
                theme=DEFAULT_THEME,
                glyphs=glyphs.snapshot(),
                skip=frozenset(changed),
            )
        )
        if reason:  # pragma: no cover - 回放里不会有在途任务
            problems.append(f"{label}: 预读没提交（{reason}）")
            continue
        harvest = prefetcher.harvest(f"replay#{index}", tail)
        prefetcher.close()
        thread_ms.append(float(harvest.thread_ms))
        candidate_tiles += int(harvest.tiles)
        try:
            started = time.perf_counter()
            on = recognize(puzzle, tail, calibration, glyphs=glyphs, cache=on_cache,
                           advance=harvest if harvest.ok else None, save_cache=False)
            on_ms.append((time.perf_counter() - started) * 1000.0)
        except Exception as exc:
            problems.append(f"{label}: 开启侧识别失败 {type(exc).__name__}: {exc}")
            continue

        diff = _diff_tiles(off.tiles, on.tiles)
        if diff:
            problems.append(f"{label}: 逐格不一致 {diff[:5]}")
        if off.observation.open_clues != on.observation.open_clues:
            problems.append(f"{label}: Observation 不一致")
        actions = {"off": [], "on": []}
        if solve:
            for key, result in (("off", off), ("on", on)):
                _observation, solved = solve_snapshot(
                    puzzle,
                    _analysis(puzzle, tail, calibration, result),
                    time_limit=time_limit,
                    confirmed_mines=frozenset(),
                )
                actions[key] = sorted([action.kind.value, action.tile_id] for action in solved.actions)
            if actions["off"] != actions["on"]:
                problems.append(f"{label}: 求解动作不一致")
        used = int(on.advance.get("used") or 0)
        used_tiles += used
        rows.append(
            {
                "triple": label,
                "targets": len(changed),
                "candidates": int(harvest.tiles),
                "used": used,
                "mismatched": int(harvest.mismatched),
                "declined": on.advance.get("declined"),
                "off_ms": round(off_ms[-1], 1),
                "on_ms": round(on_ms[-1], 1),
                "thread_ms": round(float(harvest.thread_ms), 1),
                "diff": len(diff),
                "actions": len(actions["off"]),
            }
        )
    return {
        "sequence": str(sequence),
        "triples": len(rows),
        "solve": bool(solve),
        "off_p50_ms": round(_percentile(off_ms, 0.5), 1),
        "off_p95_ms": round(_percentile(off_ms, 0.95), 1),
        "on_p50_ms": round(_percentile(on_ms, 0.5), 1),
        "on_p95_ms": round(_percentile(on_ms, 0.95), 1),
        "prefetch_thread_p50_ms": round(_percentile(thread_ms, 0.5), 1),
        "prefetch_thread_p95_ms": round(_percentile(thread_ms, 0.95), 1),
        "candidates": candidate_tiles,
        "used": used_tiles,
        "problems": problems,
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tametsi.live.bench_advance",
        description="标雷期间提前识别的离线回放基准（同一序列对比不提前识别与提前识别）",
    )
    parser.add_argument("--sequence", default=str(DEFAULT_SEQUENCE), help="含 frame.png 的序列目录")
    parser.add_argument("--no-solve", dest="solve", action="store_false", help="不比较求解动作")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args(argv)
    result = run(Path(args.sequence), solve=args.solve)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not result["problems"] else 1
    print(f"序列：{result['sequence']}（{result['triples']} 个三元组）")
    print(f"  不提前   P50 {result['off_p50_ms']:.1f} ms / P95 {result['off_p95_ms']:.1f} ms")
    print(f"  提前识别 P50 {result['on_p50_ms']:.1f} ms / P95 {result['on_p95_ms']:.1f} ms")
    print(
        f"  后台预读本身：P50 {result['prefetch_thread_p50_ms']:.1f} ms / "
        f"P95 {result['prefetch_thread_p95_ms']:.1f} ms"
        "（它发生在标雷期间，与点击重叠，不能与上面的耗能相加）"
    )
    print(
        f"  候选 {result['candidates']} 格，采用 {result['used']} 格"
        f"（{result['used'] / max(1, result['candidates']) * 100:.0f}%）"
    )
    if result["problems"]:
        print(f"  不一致 {len(result['problems'])} 处：")
        for item in result["problems"][:10]:
            print(f"    {item}")
        return 1
    print("  逐格读数、Observation 与求解动作全部一致")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
