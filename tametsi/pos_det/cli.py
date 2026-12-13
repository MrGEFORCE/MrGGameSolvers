"""命令行入口：渲染调试页 / 批量校验 .puz 文件。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .parser import PuzParseError, load_puzzle
from .render import render_file
from .validate import summarize, validate_directory, validate_file


def _default_output(puzzle_path: Path, answers: bool) -> Path:
    suffix = ".answers.html" if answers else ".html"
    return Path(__file__).with_name("output") / (puzzle_path.stem + suffix)


def _cmd_render(args: argparse.Namespace) -> int:
    puzzle_path = Path(args.puz)
    try:
        puzzle = load_puzzle(puzzle_path)
    except (OSError, PuzParseError) as exc:
        print(f"无法解析 {puzzle_path}: {exc}", file=sys.stderr)
        return 1
    out_path = Path(args.out) if args.out else _default_output(puzzle_path, args.answers)
    written = render_file(puzzle_path, out_path, show_answers=args.answers, puzzle=puzzle)
    print(f"已渲染 {puzzle.title} ({puzzle.id}) -> {written}")
    if args.answers:
        print("已包含答案层：页面右上角默认仍关闭，可手动勾选。")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    target = Path(args.path)
    if target.is_dir():
        reports = validate_directory(target)
    elif target.is_file():
        reports = [validate_file(target)]
    else:
        print(f"路径不存在: {target}", file=sys.stderr)
        return 1

    for report in reports:
        if report.puzzle is not None:
            puzzle = report.puzzle
            status = "OK" if report.ok else "有问题"
            print(
                f"[{status}] {report.path.name}: {puzzle.id} / {puzzle.title} "
                f"| {len(puzzle.tiles)} 格, {len(puzzle.color_groups)} 颜色组, "
                f"{len(puzzle.clue_lines)} 线索线"
            )
        else:
            print(f"[失败] {report.path.name}")
        for issue in report.issues:
            print(f"    - {issue}")

    stats = summarize(reports)
    print(
        f"\n汇总: {stats['parsed']}/{stats['files']} 文件解析成功, "
        f"{stats['tiles']} 格, {stats['color_groups']} 颜色组, {stats['clue_lines']} 线索线, "
        f"{stats['issues']} 条问题, {stats['failed_files']} 个文件未通过"
    )
    return 0 if stats["failed_files"] == 0 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tametsi.pos_det",
        description="Tametsi .puz 几何/线索解析与离线调试渲染",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    render_parser = subparsers.add_parser("render", help="把 .puz 渲染成独立 HTML 调试页")
    render_parser.add_argument("puz", help=".puz 文件路径")
    render_parser.add_argument("-o", "--out", help="输出 HTML 路径（默认写入 pos_det/output/）")
    render_parser.add_argument("--answers", action="store_true", help="附带答案层（HAS_MINE）")
    render_parser.set_defaults(func=_cmd_render)

    validate_parser = subparsers.add_parser("validate", help="批量校验目录或单个 .puz")
    validate_parser.add_argument("path", help=".puz 文件或包含 .puz 的目录")
    validate_parser.set_defaults(func=_cmd_validate)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
