"""逐格增量识别的离线回放基准（阶段 2B-2）。

按**真实时间顺序**重放一段已保存的实机帧序列，同一帧分别做：

- **全读**：不给缓存，整帧识别（也就是 ``incremental_mode="off"`` 的效果）；
- **增量**：按会话缓存逐帧判定，只重读变化/未知/上批目标的格。

逐格比对两次的读数（状态、数值、文本），再比对两边的 ``Observation`` 与求解动作，
最后报告两边的耗时。任何一格不一致都会让退出码非零——这个工具首先是**正确性检查**，
其次才是速度对照。

用法：

```
python -m tametsi.live.bench_incremental                    # 默认 menger_run 序列
python -m tametsi.live.bench_incremental --sequence 目录 --audit-every 3
python -m tametsi.live.bench_incremental --no-solve         # 只比识别，不跑求解
python -m tametsi.live.bench_incremental --json
```

序列目录的约定与 ``stage12_acceptance`` 一致：到处都有 ``frame.png``，
``reading.json`` 提供关卡与标定。没有这类素材时用合成盘（见 ``test_incremental``）。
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
from .calibration import Calibration
from .glyphs import GlyphStore
from .incremental import FrameCache
from .recognize import Recognition, recognize
from .report import AnalysisResult
from .step import solve_snapshot

DEFAULT_SEQUENCE = (
    Path(__file__).resolve().parent / ".local-data/stage12_acceptance/menger_run"
)


def _order(path: Path) -> tuple:
    """时间顺序：opening → 各步 before/after → victory。"""
    parts = path.parts
    if "opening" in parts:
        return (0, 0, 0)
    if "victory" in parts:
        return (9, 0, 0)
    step = 0
    for part in parts:
        if part.startswith("step_"):
            try:
                step = int(part.split("_", 1)[1])
            except ValueError:
                step = 0
    place = path.parent.name
    return (1, step, 0 if place == "before" else 1)


def frames(sequence: Path) -> list[Path]:
    """按时间顺序列出序列里的 ``frame.png``。"""
    found = [path for path in sequence.rglob("frame.png") if path.is_file()]
    return sorted(found, key=_order)


def _reading_json(frame: Path) -> dict:
    for candidate in (frame.parent / "reading.json", frame.parent.parent / "reading.json"):
        if candidate.is_file():
            return json.loads(candidate.read_text(encoding="utf-8"))
    raise SystemExit(f"找不到 {frame} 旁边的 reading.json（需要它给关卡与标定）")


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _analysis(puzzle, image, calibration, recognition: Recognition) -> AnalysisResult:
    """求解只用到 ``recognition``；这里补一个最小的分析结果外壳。"""
    return AnalysisResult(
        puzzle=puzzle,
        frame=image,
        calibration=calibration,
        recognition=recognition,
        frame_source="replay",
    )


def _diff_tiles(reference: dict, other: dict) -> list[str]:
    diff: list[str] = []
    for tile_id, expected in reference.items():
        actual = other.get(tile_id)
        if actual is None:
            diff.append(f"{tile_id}:缺失")
            continue
        if (
            actual.state is not expected.state
            or actual.value != expected.value
            or actual.text != expected.text
        ):
            diff.append(
                f"{tile_id}:{expected.state.value}/{expected.value}/{expected.text}"
                f"→{actual.state.value}/{actual.value}/{actual.text}"
            )
    return diff


def run(
    sequence: Path,
    *,
    audit_every: int,
    solve: bool,
    time_limit: float = 15.0,
) -> dict:
    """按顺序回放；返回对照结果（不一致项放进 ``problems``）。"""
    paths = frames(sequence)
    if not paths:
        raise SystemExit(f"{sequence} 里没有 frame.png")
    first = _reading_json(paths[0])
    puzzle = catalog.resolve_layout(first["puzzle"]["id"])
    calibration = Calibration.from_json(first["calibration"])
    # 两次识别必须用同一份字库对象/内容：缓存键据此判断"字库有没有换"。
    glyphs = GlyphStore.load()
    cache = FrameCache(mode="on", audit_every=audit_every)

    rows: list[dict] = []
    full_ms: list[float] = []
    incremental_ms: list[float] = []
    problems: list[str] = []
    for path in paths:
        label = str(path.relative_to(sequence))
        image = np.asarray(Image.open(path).convert("RGB"))
        try:
            reference = recognize(puzzle, image, calibration, glyphs=glyphs)
        except Exception as exc:  # 画面与标定不符时明确报错，不静默跳过
            problems.append(f"{label}: 全读失败 {type(exc).__name__}: {exc}")
            continue
        started = time.perf_counter()
        incremental = recognize(puzzle, image, calibration, glyphs=glyphs, cache=cache)
        elapsed = (time.perf_counter() - started) * 1000.0
        incremental_ms.append(elapsed)
        full_ms.append(float(reference.timings.get("total") or 0.0))

        diff = _diff_tiles(reference.tiles, incremental.tiles)
        if diff:
            problems.append(f"{label}: 逐格不一致 {diff[:5]}")
        if reference.observation.open_clues != incremental.observation.open_clues:
            problems.append(f"{label}: Observation 不一致")
        actions = {"full": [], "incremental": []}
        if solve:
            for key, result in (("full", reference), ("incremental", incremental)):
                _observation, solved = solve_snapshot(
                    puzzle,
                    _analysis(puzzle, image, calibration, result),
                    time_limit=time_limit,
                    confirmed_mines=frozenset(),
                )
                actions[key] = sorted(
                    [action.kind.value, action.tile_id] for action in solved.actions
                )
            if actions["full"] != actions["incremental"]:
                problems.append(f"{label}: 求解动作不一致")
        rows.append(
            {
                "frame": label,
                "status": incremental.status,
                "reused": int(incremental.incremental.get("reused") or 0),
                "read": int(incremental.incremental.get("read") or 0),
                "full_ms": round(full_ms[-1], 1),
                "incremental_ms": round(elapsed, 1),
                "diff": len(diff),
                "actions": len(actions["full"]),
            }
        )
    return {
        "sequence": str(sequence),
        "frames": len(rows),
        "audit_every": audit_every,
        "solve": bool(solve),
        "full_p50_ms": round(_percentile(full_ms, 0.5), 1),
        "full_p95_ms": round(_percentile(full_ms, 0.95), 1),
        "incremental_p50_ms": round(_percentile(incremental_ms, 0.5), 1),
        "incremental_p95_ms": round(_percentile(incremental_ms, 0.95), 1),
        "cache": {
            "tiles": cache.tiles,
            "tiles_reused": cache.tiles_reused,
            "reuse_rate": round(cache.tiles_reused / max(1, cache.tiles), 4),
            "audit_frames": cache.audit_frames,
            "audit_diffs": cache.audit_diffs,
            "read_reasons": dict(cache.read_reasons),
            "invalidations": dict(cache.invalidations),
        },
        "problems": problems,
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tametsi.live.bench_incremental",
        description="逐格增量识别的离线回放基准（同一序列对比全读与增量）",
    )
    parser.add_argument("--sequence", default=str(DEFAULT_SEQUENCE), help="含 frame.png 的序列目录")
    parser.add_argument("--audit-every", type=int, default=5, help="每多少帧整帧全读抽检一次")
    parser.add_argument("--no-solve", dest="solve", action="store_false", help="不比较求解动作")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args(argv)
    result = run(Path(args.sequence), audit_every=args.audit_every, solve=args.solve)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not result["problems"] else 1
    print(f"序列：{result['sequence']}（{result['frames']} 帧，抽检间隔 {result['audit_every']}）")
    print(
        f"  全读     P50 {result['full_p50_ms']:.1f} ms / P95 {result['full_p95_ms']:.1f} ms"
    )
    print(
        f"  增量     P50 {result['incremental_p50_ms']:.1f} ms / "
        f"P95 {result['incremental_p95_ms']:.1f} ms"
    )
    cache = result["cache"]
    print(
        f"  沿用 {cache['tiles_reused']} / {cache['tiles']} 格（{cache['reuse_rate'] * 100:.0f}%），"
        f"抽检 {cache['audit_frames']} 次不一致 {cache['audit_diffs']} 格"
    )
    if cache["read_reasons"]:
        print("  重读原因：" + "，".join(f"{k}={v}" for k, v in sorted(cache["read_reasons"].items())))
    if result["problems"]:
        print(f"  不一致 {len(result['problems'])} 处：")
        for item in result["problems"][:10]:
            print(f"    {item}")
        return 1
    print("  逐格读数、Observation 与求解动作全部一致")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
