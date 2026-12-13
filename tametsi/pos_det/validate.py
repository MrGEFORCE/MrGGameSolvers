"""批量校验：重复 ID、邻接引用、线索引用、顶点格式。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from .geometry import polygon_bounds
from .parser import Puzzle, PuzParseError, load_puzzle


@dataclass
class FileReport:
    path: Path
    puzzle: Puzzle | None = None
    issues: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


def _polygon_area(points: tuple[tuple[float, float], ...]) -> float:
    total = 0.0
    for index, (x1, y1) in enumerate(points):
        x2, y2 = points[(index + 1) % len(points)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def validate_puzzle(puzzle: Puzzle) -> list[str]:
    """对已解析关卡做结构校验，返回问题描述列表。"""
    issues: list[str] = list(puzzle.warnings)
    known = puzzle.tiles_by_id

    for tile in puzzle.tiles:
        xs = [point[0] for point in tile.board_polygon]
        ys = [point[1] for point in tile.board_polygon]
        if len(set(zip(xs, ys))) < 3:
            issues.append(f"格子 {tile.id}: 去重后顶点不足 3 个")
        if _polygon_area(tile.board_polygon) <= 0.0:
            issues.append(f"格子 {tile.id}: 多边形面积为零")
        if not all(math.isfinite(value) for point in tile.board_polygon for value in point):
            issues.append(f"格子 {tile.id}: 棋盘坐标含 NaN/Inf")
        for edge_id in tile.edges:
            if edge_id not in known:
                issues.append(f"格子 {tile.id}: EDGES 引用了不存在的格子 {edge_id}")

    for group in puzzle.color_groups:
        for tile_id in group.ids:
            if tile_id not in known:
                issues.append(f"颜色组 {group.color}: IDS 引用了不存在的格子 {tile_id}")

    for index, line in enumerate(puzzle.clue_lines):
        if not line.covered_ids:
            issues.append(f"线索线 #{index}: IDS 没有命中任何格子")
        for tile_id in line.ids:
            if tile_id not in known:
                issues.append(f"线索线 #{index}: IDS 引用了不存在的格子 {tile_id}")
        if not math.isfinite(line.text_rotation):
            issues.append(f"线索线 #{index}: TEXT_ROTATION 非有限值")
        if line.text_size_factor <= 0.0:
            issues.append(f"线索线 #{index}: TEXT_SIZE_FACTOR 非正数")

    # 全局包围盒必须有效。
    min_x, min_y, max_x, max_y = puzzle.geometry.bounds
    if not (max_x > min_x and max_y > min_y):
        issues.append("棋盘包围盒退化")
    for tile in puzzle.tiles:
        box = polygon_bounds(tile.board_polygon)
        if box[0] < min_x - 1e-9 or box[2] > max_x + 1e-9 or box[1] < min_y - 1e-9 or box[3] > max_y + 1e-9:
            issues.append(f"格子 {tile.id}: 顶点超出全局包围盒")

    return issues


def validate_file(path: str | Path) -> FileReport:
    file_path = Path(path)
    report = FileReport(path=file_path)
    try:
        puzzle = load_puzzle(file_path)
    except PuzParseError as exc:
        report.issues.append(f"解析失败: {exc}")
        return report
    report.puzzle = puzzle
    report.issues.extend(validate_puzzle(puzzle))
    return report


def validate_directory(directory: str | Path) -> list[FileReport]:
    directory = Path(directory)
    return [validate_file(path) for path in sorted(directory.glob("*.puz"))]


def summarize(reports: list[FileReport]) -> dict[str, int]:
    puzzles = [report.puzzle for report in reports if report.puzzle is not None]
    return {
        "files": len(reports),
        "parsed": len(puzzles),
        "tiles": sum(len(puzzle.tiles) for puzzle in puzzles),
        "color_groups": sum(len(puzzle.color_groups) for puzzle in puzzles),
        "clue_lines": sum(len(puzzle.clue_lines) for puzzle in puzzles),
        "issues": sum(len(report.issues) for report in reports),
        "failed_files": sum(1 for report in reports if not report.ok),
    }


__all__ = ["FileReport", "summarize", "validate_directory", "validate_file", "validate_puzzle"]
