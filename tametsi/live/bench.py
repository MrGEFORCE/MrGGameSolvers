"""同帧离线对照：旧策略（``legacy``）与完整策略（``complete``）。

用途（PHASE_1_PROMPT.md 的「先留下可比较的基线」）：

- **同一帧、同一公开观察**：只识别一次画面，两种策略吃同一份 ``Observation``。
- **不复制求解器**：旧策略是 ``solve_round(strategy="legacy")``，与线上阶段 0 的
  「传播有收获就跳过强制性证明」完全同一份实现。
- **不改用户的标定/计数/模板**：载入已有标定、模板与计数缓存，识别时
  ``save_cache=False``、``save=False``，不会写回任何缓存文件。
- **预热后重复**：默认预热 1 次、重复 5 次，报样本数、中位数、P95、状态与动作集合差异。

用法::

    python -m tametsi.live.bench                    # 三个默认样本（缺哪个就标记跳过）
    python -m tametsi.live.bench --repeats 7        # 改重复次数
    python -m tametsi.live.bench --frame F.png --puzzle extra:X853
    python -m tametsi.live.bench --flags-as-mines   # 复现路线图的计时实验（非生产口径）
    python -m tametsi.live.bench --json             # 机器可读输出

默认样本在 ``live/.local-data/``：Menger Sponge（``extra:X853``）、UFO（``preset:31``）
与 Doughnut（``preset:29``）。Doughnut 那一帧当前可能需要复核，只作异常样本。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from ..pos_det import Puzzle
from ..solver import (
    BoardTopology,
    Observation,
    STRATEGY_COMPLETE,
    STRATEGY_LEGACY,
    solve_round,
)
from .catalog import resolve_layout
from .counts import CountCache
from .glyphs import GlyphStore
from .perf import percentiles
from .recognize import recognize
from .report import resolve_calibration
from .window import load_frame

LOCAL_DATA = Path(__file__).resolve().parent / ".local-data"

#: 默认样本：``frame`` 相对 ``.local-data``；``note`` 说明为什么只能当诊断样本。
DEFAULT_SAMPLES = (
    {
        "name": "Menger Sponge",
        "puzzle": "extra:X853",
        "frame": "stage12_acceptance/menger_run/opening/frame.png",
        "note": "",
    },
    {
        "name": "UFO",
        "puzzle": "preset:31",
        "frame": "output/ufo_public_clue_review/client_frame.png",
        "note": "",
    },
    {
        "name": "Doughnut",
        "puzzle": "preset:29",
        "frame": "output/doughnut_color_hud_review/client_frame.png",
        "note": "这一帧可能需要复核，只作异常样本，不代表正式口径",
    },
)


def observation_fingerprint(observation: Observation) -> str:
    """同一公开观察的稳定指纹（用来证明两次对照吃的是同一份输入）。"""
    payload = json.dumps(
        {
            "open_clues": sorted(observation.open_clues.items()),
            "clue_counts": sorted(observation.clue_counts.items()),
            "confirmed_mines": sorted(observation.confirmed_mines),
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha1(payload).hexdigest()[:12]


def observe_frame(
    puzzle: Puzzle,
    frame_path: str | Path,
    *,
    flags_as_mines: bool = False,
    glyphs: GlyphStore | None = None,
) -> dict:
    """只读识别一帧，返回 ``{"observation", "recognition", "fingerprint", "summary"}``。

    ``flags_as_mines`` 只给离线计时实验用：把画面旗当成已知雷会让残余约束变小，
    与生产路径（必须先证明旗）不可比。
    """
    image = load_frame(frame_path)
    calibration = resolve_calibration(puzzle, image, save=False)
    cache = CountCache.load(puzzle.id, (int(image.shape[1]), int(image.shape[0])))
    recognition = recognize(
        puzzle,
        image,
        calibration,
        glyphs=glyphs if glyphs is not None else GlyphStore.load(),
        count_cache=cache,
        save_cache=False,
    )
    observation = recognition.observation
    if flags_as_mines:
        observation = Observation(
            observation.open_clues,
            observation.clue_counts,
            frozenset(recognition.flags),
        )
    return {
        "observation": observation,
        "recognition": recognition,
        "fingerprint": observation_fingerprint(observation),
        "summary": {
            "status": recognition.status,
            "trusted": recognition.trusted,
            "tiles": len(puzzle.tiles),
            "opened": len(observation.open_clues),
            "clue_counts": len(observation.clue_counts),
            "visible_flags": len(recognition.flags),
            "confirmed_mines": len(observation.confirmed_mines),
            "review": len(recognition.review),
            "excluded": len(recognition.excluded),
            "recognize_ms": recognition.timings.get("total"),
        },
    }


def benchmark_observation(
    topology: BoardTopology,
    observation: Observation,
    *,
    repeats: int = 5,
    warmup: int = 1,
    time_limit: float = 15.0,
) -> dict:
    """同一观察下重复跑两种策略，返回耗时与动作集合的对照。"""
    repeats = max(1, int(repeats))
    results: dict[str, dict] = {}
    for strategy in (STRATEGY_LEGACY, STRATEGY_COMPLETE):
        for _ in range(max(0, int(warmup))):
            solve_round(topology, observation, time_limit=time_limit, strategy=strategy)
        samples: list[float] = []
        result = None
        for _ in range(repeats):
            started = time.perf_counter()
            result = solve_round(
                topology, observation, time_limit=time_limit, strategy=strategy
            )
            samples.append((time.perf_counter() - started) * 1000.0)
        assert result is not None
        p50, p95 = percentiles(samples)
        results[strategy] = {
            "samples": len(samples),
            "median_ms": round(p50, 3),
            "p95_ms": round(p95, 3),
            "min_ms": round(min(samples), 3),
            "max_ms": round(max(samples), 3),
            "status": result.status.value,
            "detail": result.detail,
            "actions": [f"{action.kind.value}:{action.tile_id}" for action in result.actions],
            "action_count": len(result.actions),
            "propagation_actions": result.propagation_actions,
            "exact_actions": result.exact_actions,
            "frontier_tiles": result.frontier_tiles,
            "model_calls": result.model_calls,
            "stages_ms": result.stages_ms,
        }
    legacy = set(results[STRATEGY_LEGACY]["actions"])
    complete = set(results[STRATEGY_COMPLETE]["actions"])
    return {
        "repeats": repeats,
        "warmup": warmup,
        "time_limit": time_limit,
        "fingerprint": observation_fingerprint(observation),
        "results": results,
        "diff": {
            "added": sorted(complete - legacy),
            "removed": sorted(legacy - complete),
            "kept": len(legacy & complete),
        },
    }


def benchmark_sample(
    sample: dict,
    *,
    root: str | Path | None = None,
    repeats: int = 5,
    warmup: int = 1,
    time_limit: float = 15.0,
    flags_as_mines: bool = False,
    glyphs: GlyphStore | None = None,
) -> dict:
    """解析布局 + 只读识别 + 双策略对照；样本缺失时返回 ``{"skipped": 原因}``。"""
    base = Path(root) if root is not None else LOCAL_DATA
    frame_path = base / sample["frame"]
    if not Path(sample["frame"]).is_absolute() and not frame_path.is_file():
        return {"name": sample.get("name"), "puzzle": sample.get("puzzle"), "skipped": "本地样本缺失"}
    try:
        puzzle = resolve_layout(sample["puzzle"])
    except Exception as exc:  # noqa: BLE001 - 缺游戏目录时按“跳过”报告
        return {
            "name": sample.get("name"),
            "puzzle": sample.get("puzzle"),
            "skipped": f"布局不可解析：{type(exc).__name__}: {exc}",
        }
    observed = observe_frame(
        puzzle, frame_path, flags_as_mines=flags_as_mines, glyphs=glyphs
    )
    topology = _topology(puzzle)
    measured = benchmark_observation(
        topology,
        observed["observation"],
        repeats=repeats,
        warmup=warmup,
        time_limit=time_limit,
    )
    return {
        "name": sample.get("name") or puzzle.title,
        "puzzle": puzzle.id,
        "title": puzzle.title,
        "frame": sample["frame"],
        "note": sample.get("note") or "",
        "flags_as_mines": flags_as_mines,
        "observed": observed["summary"],
        "topology": {
            "tiles": len(topology.tile_ids),
            "clue_scopes": len(topology.clue_scopes),
        },
        **measured,
    }


def _topology(puzzle: Puzzle) -> BoardTopology:
    from ..solver.offline import topology_from_puzzle

    return topology_from_puzzle(puzzle)


def format_sample(sample: dict) -> str:
    """一个样本的人类可读报告。"""
    name = sample.get("name") or "样本"
    if sample.get("skipped"):
        return f"== {name} [{sample.get('puzzle')}] 跳过：{sample['skipped']}"
    observed = sample["observed"]
    lines = [
        f"== {name} [{sample['puzzle']}] {sample['title']}"
        f"  帧 {sample['frame']}"
        + (f"（{sample['note']}）" if sample.get("note") else ""),
        f"   格子 {sample['topology']['tiles']}"
        f" | 已翻开 {observed['opened']}"
        f" | 线索/计数 {observed['clue_counts']}"
        f" | 画面旗 {observed['visible_flags']}"
        f" | 已证实雷 {observed['confirmed_mines']}"
        f" | 状态 {observed['status']}"
        f"（待复核 {observed['review']}，扣下 {observed['excluded']}）",
        f"   同一观察指纹 {sample['fingerprint']}"
        f"（预热 {sample['warmup']} 次，重复 {sample['repeats']} 次，时限 {sample['time_limit']:.0f}s）",
        "   策略        样本  中位数ms    P95ms   动作数  状态",
    ]
    for strategy in (STRATEGY_LEGACY, STRATEGY_COMPLETE):
        item = sample["results"][strategy]
        lines.append(
            f"   {strategy.ljust(10)}{item['samples']:>4}"
            f"{item['median_ms']:>11.1f}{item['p95_ms']:>9.1f}"
            f"{item['action_count']:>8}  {item['status']}"
        )
    legacy = sample["results"][STRATEGY_LEGACY]
    complete = sample["results"][STRATEGY_COMPLETE]
    lines.append(
        f"   完整策略新增 {len(sample['diff']['added'])} 个、移除 "
        f"{len(sample['diff']['removed'])} 个、共同 {sample['diff']['kept']} 个动作"
        f"（传播 {complete['propagation_actions']} + 证明 {complete['exact_actions']}，"
        f"约束覆盖 {complete['frontier_tiles']} 格，HiGHS {complete['model_calls']} 次）"
        f"；旧策略 HiGHS {legacy['model_calls']} 次"
    )
    if sample["diff"]["added"]:
        lines.append("     新增：" + ", ".join(sample["diff"]["added"][:24])
                     + (" …" if len(sample["diff"]["added"]) > 24 else ""))
    stages = complete.get("stages_ms") or {}
    if stages:
        lines.append(
            "   完整策略分段（毫秒）："
            + "，".join(f"{key}={value:.2f}" for key, value in stages.items())
        )
    if sample.get("flags_as_mines"):
        lines.append(
            "   注意：本行按「画面旗即已知雷」计时，只用于与路线图对照；"
            "生产路径必须先证明旗。"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Tametsi 同帧离线基准：旧策略 vs 完整策略（不写任何缓存、不发送输入）"
    )
    parser.add_argument("--frame", help="客户区 PNG 路径；给出时只跑这一个样本")
    parser.add_argument("--puzzle", help="关卡（名称/编号/preset:N/extra:ID/.puz）")
    parser.add_argument("--root", help="默认样本根目录，默认为 tametsi/live/.local-data")
    parser.add_argument("--repeats", type=int, default=5, help="预热后的重复次数（默认 5）")
    parser.add_argument("--warmup", type=int, default=1, help="预热次数（默认 1）")
    parser.add_argument("--time-limit", type=float, default=15.0, help="单轮时限（秒，默认 15）")
    parser.add_argument(
        "--flags-as-mines",
        action="store_true",
        help="把画面旗当已知雷（只复现路线图计时实验；非生产口径）",
    )
    parser.add_argument("--json", action="store_true", help="输出原始 JSON")
    args = parser.parse_args(argv)

    samples = list(DEFAULT_SAMPLES)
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
                    repeats=args.repeats,
                    warmup=args.warmup,
                    time_limit=args.time_limit,
                    flags_as_mines=args.flags_as_mines,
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
        skipped = sum(1 for item in reports if item.get("skipped"))
        print(f"共 {len(reports)} 个样本，跳过 {skipped} 个；未修改任何标定、计数或模板缓存。")
    return 0


__all__ = [
    "DEFAULT_SAMPLES",
    "benchmark_observation",
    "benchmark_sample",
    "format_sample",
    "main",
    "observation_fingerprint",
    "observe_frame",
]


if __name__ == "__main__":
    raise SystemExit(main())
