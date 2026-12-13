"""Tametsi 棋盘几何与线索拓扑（位置检测前置模块）。

公开接口::

    from tametsi.pos_det import load_puzzle, render_file, validate_directory

    puzzle = load_puzzle("2018_01_15_A.puz")
    puzzle.geometry.bounds          # 棋盘源坐标包围盒
    puzzle.hit_test(220.0, 92.0)    # -> Tile | None（空隙为 None）
    puzzle.neighbors("0")           # EDGES 邻接
    puzzle.clue_lines_covering("0") # 线索覆盖
    render_file("2018_01_15_A.puz", show_answers=False)
"""

from .geometry import BoardGeometry, point_in_polygon, polygon_bounds
from .parser import ClueLine, ColorGroup, Puzzle, PuzParseError, Tile, load_puzzle, parse_puzzle
from .render import render_file, render_html
from .validate import FileReport, summarize, validate_directory, validate_file, validate_puzzle

__all__ = [
    "BoardGeometry",
    "ClueLine",
    "ColorGroup",
    "FileReport",
    "PuzParseError",
    "Puzzle",
    "Tile",
    "load_puzzle",
    "parse_puzzle",
    "point_in_polygon",
    "polygon_bounds",
    "render_file",
    "render_html",
    "summarize",
    "validate_directory",
    "validate_file",
    "validate_puzzle",
]
