"""Run the offline solver and optionally save its observable round trace."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from time import perf_counter

from ..pos_det import PuzParseError
from .model import ActionKind, RoundStatus
from .offline import OfflineBoard
from .replay import run_replay


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tametsi.solver")
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("replay", help="离线回放 .puz 并逐轮显示已确认的动作")
    replay.add_argument("puz", type=Path)
    replay.add_argument("--time-limit", type=float, default=15, help="每轮证明时限（秒）")
    replay.add_argument("--json", type=Path, help="写出可见观察与动作的 JSON 轨迹")
    args = parser.parse_args(argv)

    try:
        board = OfflineBoard.load(args.puz)
        started = perf_counter()
        result = run_replay(board, time_limit=args.time_limit)
        elapsed = perf_counter() - started
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, PuzParseError, ValueError) as exc:
        print(f"回放失败：{exc}", file=sys.stderr)
        return 1

    print(f"{board.title}：{result.status.value}，{len(result.rounds)} 轮，{elapsed:.3f}s")
    for event in result.rounds:
        revealed = sum(action.kind == ActionKind.REVEAL for action in event.actions)
        print(f"第 {event.number:2d} 轮  翻格 {revealed:3d}  标雷 {len(event.actions) - revealed:3d}")
    if result.detail:
        print(result.detail)
    if args.json:
        print(f"轨迹写入 {args.json}")
    return 0 if result.status == RoundStatus.COMPLETE else 1


if __name__ == "__main__":
    raise SystemExit(main())
