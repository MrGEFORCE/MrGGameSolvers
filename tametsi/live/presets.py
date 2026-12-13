"""主线关卡布局：把 tametsi.exe 归档里只读导出的 ``PuzzlePresets`` 转成 ``pos_det.Puzzle``。

游戏把主线关卡写死在 ``puzzle/PuzzlePresets.class`` 里（``loadPuzzle1..N``），归档内没有
对应的 ``.puz``。这里读取本地导出文件，转换成和 ``.puz`` 完全相同的 ``Puzzle`` 模型，
后续标定、识别、求解与界面全部复用 ``pos_det`` 与 ``BoardTopology``，不新开一套几何。

导出助手 :mod:`tametsi.live.preset_dump` 里的 ``DumpPuzzles.java`` 已纳入源码：它用游戏自带
JDK 反射调用 ``loadPuzzle``，只读地生成导出文件。缓存缺失、游戏版本变化或 JDK 不可用时，
:func:`ensure_presets` 会给出可理解的状态；游戏归档始终只读。

约定：

- 转换只保留**玩家可见**的信息（格子多边形、邻接、线索覆盖、线索文字位置）。导出文件里的
  ``hasMine`` 默认丢弃；只有显式 ``include_answers=True`` 才写进格子的 ``has_mine``，
  供离线验收对照，绝不进入实机求解链路。
- 导出文件与转换后的布局缓存都放在 ``.local-data/``（git 忽略），不写游戏目录。
- 关卡 ID 用 ``MAIN<序号>``，标题保留游戏里的原文（如 ``20: Comb``）；标定文件按这个 ID
  命名，同一关重复运行会复用同一份标定。

命令（仓库根目录）::

    python -m tametsi.live.presets --status
    python -m tametsi.live.presets --build            # 从本机安装重建导出
    python -m tametsi.live.presets --list
    python -m tametsi.live.presets --preset "20: Comb" --dump out/comb_layout.json
    python -m tametsi.live analyze --puzzle "preset:20" --frame window
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from ..pos_det import ClueLine, ColorGroup, Puzzle, Tile
from .install import find_game_dir, game_jdk

DEFAULT_SOURCE = Path(__file__).resolve().parent / ".local-data" / "mainline_presets.json"
DEFAULT_CACHE = Path(__file__).resolve().parent / ".local-data" / "layouts"
JAVA_SOURCE = Path(__file__).resolve().parent / "preset_dump" / "DumpPuzzles.java"
BUILD_META = Path(__file__).resolve().parent / ".local-data" / "presets_build.json"

#: 布局缓存格式版本。2 起 ``clue_lines`` 带上公开雷数（``numMines``）；
#: 旧缓存没有这些字段，读到时按当前预设重建，不会静默丢掉公开值。
CACHE_VERSION = 2


def public_mines(
    raw, covered: tuple[str, ...], known_ids: set[str], *, key: str
) -> tuple[int | None, str]:
    """校验布局里的公开雷数，返回 ``(值, 警告)``。

    只有“字段缺失”才返回 ``None``；``0`` 是合法读数，必须原样保留。范围按覆盖格
    去重后的数量核对，覆盖格必须都在本关里。
    """
    if raw is None:
        return None, ""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None, f"{key} 的 numMines 不是整数（{raw!r}），按缺失处理"
    unknown = [tile for tile in covered if tile not in known_ids]
    if unknown:
        return None, f"{key} 的覆盖格里有 {len(unknown)} 个不在本关（如 {unknown[0]}），按缺失处理"
    limit = len(set(covered))
    if raw < 0 or raw > limit:
        return None, f"{key} 的 numMines={raw} 超出覆盖格数量 0..{limit}，按缺失处理"
    return raw, ""


class PresetError(LookupError):
    """找不到导出文件、序号或标题。"""


def load_presets(path: str | Path | None = None) -> list[dict]:
    source = Path(path) if path is not None else DEFAULT_SOURCE
    if not source.exists():
        raise PresetError(
            f"没有找到主线关卡导出文件 {source}；先运行 "
            "python -m tametsi.live.presets --build 从本机安装重建（只读游戏归档）"
        )
    data = json.loads(source.read_text(encoding="utf-8"))
    # 序号越界时游戏会走默认分支，生成没有标题的占位棋盘；它们不是可进入的关卡。
    return [
        item
        for item in (data.get("presets") or ())
        if str(item.get("title") or "").strip()
    ]


def find_preset(spec: str | int, presets: list[dict] | None = None) -> dict:
    """按序号（``20`` / ``preset:20``）或标题（``20: Comb`` / ``Comb``）找一条预设。"""
    items = presets if presets is not None else load_presets()
    text = str(spec).strip()
    if text.startswith("preset:"):
        text = text.split(":", 1)[1]
    if text.lstrip("-").isdigit():
        index = int(text)
        for item in items:
            if int(item.get("index", -1)) == index:
                return item
        raise PresetError(f"没有序号 {index} 的主线关卡")
    lowered = text.lower()
    exact = [item for item in items if str(item.get("title") or "").lower() == lowered]
    if exact:
        return exact[0]
    partial = [item for item in items if lowered in str(item.get("title") or "").lower()]
    if len(partial) == 1:
        return partial[0]
    if partial:
        titles = ", ".join(f"{item['title']}（{item['index']}）" for item in partial[:8])
        raise PresetError(f"标题 {spec!r} 匹配到多个关卡：{titles}")
    raise PresetError(f"没有标题包含 {spec!r} 的主线关卡")


def puzzle_from_preset(data: dict, *, include_answers: bool = False) -> Puzzle:
    """把一条预设转成 ``pos_det.Puzzle``（只保留玩家可见信息）。"""
    tiles: list[Tile] = []
    for node in data.get("nodes") or ():
        x = float(node.get("x") or 0.0)
        y = float(node.get("y") or 0.0)
        polygon = tuple(
            (float(point[0]), float(point[1])) for point in (node.get("poly") or ())
        )
        if len(polygon) < 3:
            continue
        # 归档里的 ``Node.poly`` 是**以格子中心为原点**的局部多边形；棋盘坐标要加上 ``pos``。
        tiles.append(
            Tile(
                id=str(node["id"]),
                pos=(x, y),
                local_polygon=polygon,
                board_polygon=tuple((x + px, y + py) for px, py in polygon),
                edges=tuple(str(edge) for edge in (node.get("edges") or ())),
                small_tile=bool(node.get("smallTile")),
                has_mine=bool(node.get("hasMine")) if include_answers else False,
            )
        )
    color_groups: list[ColorGroup] = []
    for hint in data.get("hints") or ():
        ids = tuple(str(tile) for tile in hint.get("ids") or ())
        if not ids:
            continue
        rgb = hint.get("color")
        if isinstance(rgb, list) and len(rgb) == 3:
            value = (255 << 24) | (int(rgb[0]) << 16) | (int(rgb[1]) << 8) | int(rgb[2])
            color = str(value - (1 << 32) if value >= (1 << 31) else value)
        else:
            color = str(hint.get("hintColor") or 0)
        color_groups.append(
            ColorGroup(
                ids=ids,
                color=color,
                is_dark=bool(hint.get("isDark")),
                covered_ids=ids,
            )
        )
    clue_lines: list[ClueLine] = []
    warnings: list[str] = []
    centers = {tile.id: tile.center for tile in tiles}
    known_ids = set(centers)
    for column_index, column in enumerate(data.get("columnHints") or ()):
        ids = tuple(str(tile) for tile in column.get("ids") or ())
        if not ids:
            continue
        x, y = column.get("x"), column.get("y")
        if x is None or y is None:
            points = [centers[tile] for tile in ids if tile in centers]
            if not points:
                continue
            x = sum(point[0] for point in points) / len(points)
            y = sum(point[1] for point in points) / len(points)
        value, warning = public_mines(
            column.get("numMines"), ids, known_ids, key=f"columnHints[{column_index}]"
        )
        if warning:
            warnings.append(warning)
        clue_lines.append(
            ClueLine(
                ids=ids,
                text_location=(float(x), float(y)),
                text_rotation=float(column.get("rotation") or 0.0),
                text_size_factor=float(column.get("sizeFactor") or 1.0),
                bent=bool(column.get("bent")),
                covered_ids=ids,
                public_mines=value,
                public_source=(
                    f"preset:{int(data.get('index') or 0)} columnHints[{column_index}]"
                    if value is not None
                    else ""
                ),
            )
        )
    index = int(data.get("index") or 0)
    title = str(data.get("title") or f"主线 {index}")
    return Puzzle(
        id=f"MAIN{index:03d}",
        title=title,
        tiles=tuple(tiles),
        color_groups=tuple(color_groups),
        clue_lines=tuple(clue_lines),
        font_factor=float(data.get("fontFactor") or 1.0),
        tile_text=str(data.get("text") or ""),
        source=f"preset:{index}",
        warnings=tuple(warnings),
    )


def load_layout(
    spec: str | int,
    *,
    source: str | Path | None = None,
    cache_dir: str | Path | None = None,
    include_answers: bool = False,
) -> Puzzle:
    """按序号/标题加载主线布局；转换结果写到本地缓存，重复调用直接复用。"""
    data = find_preset(spec, load_presets(source))
    # 测试和外部导出可以复用主线编号，但不能读写游戏的默认布局缓存。
    if cache_dir is None and source is not None and Path(source).resolve() != DEFAULT_SOURCE.resolve():
        return puzzle_from_preset(data, include_answers=include_answers)
    fingerprint = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    directory = Path(cache_dir) if cache_dir is not None else DEFAULT_CACHE
    directory.mkdir(parents=True, exist_ok=True)
    # 带雷位的缓存单独一份，绝不覆盖实机用的「只看可见信息」缓存。
    name = f"main_{int(data['index']):03d}" + ("_answers" if include_answers else "")
    cached = directory / f"{name}.json"
    payload: dict | None = None
    if cached.exists():
        try:
            loaded = json.loads(cached.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = None
        if (isinstance(loaded, dict) and loaded.get("version") == CACHE_VERSION
                and loaded.get("source_sha256") == fingerprint):
            payload = loaded
    if payload is None:
        # 旧缓存没有公开雷数：直接按当前预设重建并覆盖，避免“文件里有值但缓存里没有”。
        puzzle = puzzle_from_preset(data, include_answers=include_answers)
        payload = puzzle_to_json(puzzle)
        payload["source_sha256"] = fingerprint
        cached.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return puzzle_from_json(payload)


def puzzle_to_json(puzzle: Puzzle) -> dict:
    return {
        "version": CACHE_VERSION,
        "id": puzzle.id,
        "title": puzzle.title,
        "font_factor": puzzle.font_factor,
        "tile_text": puzzle.tile_text,
        "tiles": [
            {
                "id": tile.id,
                "pos": list(tile.pos),
                "board_polygon": [list(point) for point in tile.board_polygon],
                "edges": list(tile.edges),
                "small_tile": tile.small_tile,
                "has_mine": tile.has_mine,
            }
            for tile in puzzle.tiles
        ],
        "color_groups": [
            {
                "ids": list(group.ids),
                "color": group.color,
                "is_dark": group.is_dark,
                "covered_ids": list(group.covered_ids),
            }
            for group in puzzle.color_groups
        ],
        "clue_lines": [
            {
                "ids": list(line.ids),
                "text_location": list(line.text_location),
                "text_rotation": line.text_rotation,
                "text_size_factor": line.text_size_factor,
                "bent": line.bent,
                "covered_ids": list(line.covered_ids),
                "public_mines": line.public_mines,
                "public_source": line.public_source,
            }
            for line in puzzle.clue_lines
        ],
        "source": puzzle.source,
        "warnings": list(puzzle.warnings),
    }


def puzzle_from_json(payload: dict) -> Puzzle:
    tiles = tuple(
        Tile(
            id=str(item["id"]),
            pos=(float(item["pos"][0]), float(item["pos"][1])),
            local_polygon=tuple(
                (float(point[0]) - float(item["pos"][0]), float(point[1]) - float(item["pos"][1]))
                for point in item["board_polygon"]
            ),
            board_polygon=tuple(
                (float(point[0]), float(point[1])) for point in item["board_polygon"]
            ),
            edges=tuple(str(edge) for edge in item.get("edges") or ()),
            small_tile=bool(item.get("small_tile")),
            has_mine=bool(item.get("has_mine")),
        )
        for item in payload.get("tiles") or ()
    )
    return Puzzle(
        id=str(payload["id"]),
        title=str(payload.get("title") or payload["id"]),
        tiles=tiles,
        color_groups=tuple(
            ColorGroup(
                ids=tuple(str(tile) for tile in item.get("ids") or ()),
                color=str(item.get("color")),
                is_dark=bool(item.get("is_dark")),
                covered_ids=tuple(str(tile) for tile in item.get("covered_ids") or ()),
            )
            for item in payload.get("color_groups") or ()
        ),
        clue_lines=tuple(
            ClueLine(
                ids=tuple(str(tile) for tile in item.get("ids") or ()),
                text_location=(
                    float(item["text_location"][0]),
                    float(item["text_location"][1]),
                ),
                text_rotation=float(item.get("text_rotation") or 0.0),
                text_size_factor=float(item.get("text_size_factor") or 1.0),
                bent=bool(item.get("bent")),
                covered_ids=tuple(str(tile) for tile in item.get("covered_ids") or ()),
                public_mines=(
                    None if item.get("public_mines") is None else int(item["public_mines"])
                ),
                public_source=str(item.get("public_source") or ""),
            )
            for item in payload.get("clue_lines") or ()
        ),
        font_factor=float(payload.get("font_factor") or 1.0),
        tile_text=str(payload.get("tile_text") or ""),
        source=str(payload.get("source") or "") or None,
        warnings=tuple(str(text) for text in payload.get("warnings") or ()),
    )


def build_presets(
    game_dir: str | Path,
    *,
    source: str | Path | None = None,
    work_dir: str | Path | None = None,
    timeout: float = 900.0,
) -> dict:
    """用游戏自带 JDK 重新导出 ``PuzzlePresets``（只读游戏归档）。

    ``javac``/``java`` 来自游戏目录下的 JDK；编译产物与导出文件都写在 ``.local-data``。
    编译或运行失败时抛 :class:`PresetError`，并带上工具输出的最后几行。
    """
    directory = Path(game_dir)
    if not (directory / "tametsi.exe").is_file() or not (directory / "puzzles").is_dir():
        raise PresetError(f"{directory} 不是可用的 Tametsi 安装目录（缺少 tametsi.exe 或 puzzles）")
    javac, java = game_jdk(directory)
    if javac is None or java is None:
        raise PresetError(
            f"{directory} 下没有可用的 javac/java（游戏自带 JDK）；"
            "无法从归档重建主线布局"
        )
    archive = directory / "tametsi.exe"
    if not archive.is_file():
        raise PresetError(f"{directory} 下没有 tametsi.exe")
    target = Path(source) if source is not None else DEFAULT_SOURCE
    work = Path(work_dir) if work_dir is not None else (
        Path(__file__).resolve().parent / ".local-data" / "javaprobe"
    )
    classes = work / "out"
    classes.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not JAVA_SOURCE.is_file():  # pragma: no cover - 源码缺失
        raise PresetError(f"缺少导出助手源码 {JAVA_SOURCE}")
    commands = [
        [
            str(javac),
            "-encoding",
            "UTF-8",
            "-cp",
            str(archive),
            "-d",
            str(classes),
            str(JAVA_SOURCE),
        ],
        [
            str(java),
            "-Dfile.encoding=UTF-8",
            "-cp",
            os.pathsep.join([str(archive), str(classes)]),
            "DumpPuzzles",
            str(target),
        ],
    ]
    outputs: list[str] = []
    for command in commands:
        try:
            completed = subprocess.run(
                command,
                cwd=str(work),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PresetError(f"运行 {Path(command[0]).name} 失败：{exc}") from exc
        outputs.append((completed.stdout or "") + (completed.stderr or ""))
        if completed.returncode != 0:
            tail = "\n".join(outputs[-1].strip().splitlines()[-12:])
            raise PresetError(
                f"{Path(command[0]).name} 返回 {completed.returncode}：\n{tail}"
            )
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PresetError(f"导出文件 {target} 无法解析：{exc}") from exc
    count = int(data.get("count") or len(data.get("presets") or ()))
    if count <= 0:
        raise PresetError(f"导出文件 {target} 没有关卡；请确认游戏版本与归档完整")
    stat = archive.stat()
    meta = {
        "game_dir": str(directory),
        "archive_mtime": stat.st_mtime,
        "archive_size": stat.st_size,
        "java_source_mtime": JAVA_SOURCE.stat().st_mtime,
        "count": count,
        "built_at": time.time(),
        "source": str(target),
        "tool_output": outputs[-1][-2000:] if outputs else "",
    }
    try:
        BUILD_META.parent.mkdir(parents=True, exist_ok=True)
        BUILD_META.write_text(
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except OSError:
        pass
    return meta


def presets_status(
    game_dir: str | Path | None = None,
    *,
    source: str | Path | None = None,
) -> dict:
    """导出文件是否存在、是否与当前游戏归档版本一致。"""
    target = Path(source) if source is not None else DEFAULT_SOURCE
    directory = find_game_dir(explicit=game_dir) if game_dir is not None else find_game_dir()
    state = {
        "source": str(target),
        "exists": target.is_file(),
        "game_dir": None if directory is None else str(directory),
        "stale": False,
        "count": None,
        "reason": "",
    }
    if not state["exists"]:
        state["reason"] = "导出文件不存在"
        return state
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        state["count"] = int(data.get("count") or len(data.get("presets") or ()))
    except (OSError, ValueError) as exc:
        state["reason"] = f"导出文件无法解析：{exc}"
        state["stale"] = True
        return state
    if directory is None:
        state["reason"] = "没有找到游戏目录，无法核对版本"
        return state
    archive = directory / "tametsi.exe"
    if not archive.is_file():
        state["reason"] = "游戏目录下没有 tametsi.exe，无法核对版本"
        return state
    meta = {}
    if BUILD_META.is_file():
        try:
            meta = json.loads(BUILD_META.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
    stat = archive.stat()
    if meta.get("archive_mtime") != stat.st_mtime or meta.get("archive_size") != stat.st_size:
        state["stale"] = True
        state["reason"] = "导出文件与当前 tametsi.exe 版本不一致"
    return state


def ensure_presets(
    game_dir: str | Path | None = None,
    *,
    source: str | Path | None = None,
    force: bool = False,
) -> dict:
    """缓存可用就复用，缺失或版本变化时从本机安装重建。"""
    status = presets_status(game_dir, source=source)
    if not force and status["exists"] and not status["stale"]:
        return {"status": "cached", **status}
    directory = find_game_dir(explicit=game_dir) if game_dir is not None else find_game_dir()
    if directory is None:
        raise PresetError(
            "没有找到 Tametsi 安装目录；无法重建主线布局。"
            "请先启动游戏，或设置 TAMETSI_HOME 指向安装目录"
        )
    meta = build_presets(directory, source=source)
    return {
        "status": "built",
        "source": str(Path(source) if source is not None else DEFAULT_SOURCE),
        "exists": True,
        "game_dir": str(directory),
        "stale": False,
        "count": meta.get("count"),
        "reason": "",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="主线关卡布局（来自 PuzzlePresets 的只读导出）")
    parser.add_argument("--source", help="导出文件，默认 .local-data/mainline_presets.json")
    parser.add_argument("--cache-dir", help="布局缓存目录，默认 .local-data/layouts")
    parser.add_argument("--game-dir", help="Tametsi 安装目录；默认按进程/缓存/Steam 查找")
    parser.add_argument("--list", action="store_true", help="列出所有主线关卡")
    parser.add_argument("--preset", help="序号或标题，例如 20 / '20: Comb'")
    parser.add_argument("--dump", help="把转换后的布局写到指定 JSON")
    parser.add_argument("--include-answers", action="store_true", help="保留导出文件里的雷位（仅离线对照）")
    parser.add_argument("--build", action="store_true", help="从本机安装重新导出主线布局")
    parser.add_argument("--status", action="store_true", help="报告导出文件与游戏版本状态")
    args = parser.parse_args(argv)
    if args.status:
        print(json.dumps(presets_status(args.game_dir, source=args.source), ensure_ascii=False, indent=2))
        return 0
    if args.build:
        directory = find_game_dir(explicit=args.game_dir) if args.game_dir else find_game_dir()
        if directory is None:
            print("没有找到 Tametsi 安装目录；请先启动游戏或设置 TAMETSI_HOME")
            return 2
        meta = build_presets(directory, source=args.source)
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        return 0
    if not Path(args.source or DEFAULT_SOURCE).is_file():
        if args.source:
            print(
                f"没有找到主线关卡导出文件 {args.source}；用 --build 或 "
                "--source 指向已有导出文件"
            )
            return 2
        try:
            state = ensure_presets(args.game_dir)
        except PresetError as exc:
            print(f"无法重建主线布局：{exc}")
            return 2
        print(f"已重建主线布局：{state['source']}（{state['count']} 关）")
    presets = load_presets(args.source)
    if args.list:
        for item in presets:
            print(
                f"{item['index']:>3} | {item['title']} | 格子 {len(item['nodes'])} | "
                f"颜色组 {len(item['hints'])} | 线索线 {len(item['columnHints'])} | 雷 {item['numMines']}"
            )
        return 0
    if not args.preset:
        parser.error("需要 --list 或 --preset")
    puzzle = load_layout(
        args.preset,
        source=args.source,
        cache_dir=args.cache_dir,
        include_answers=args.include_answers,
    )
    summary = {
        "id": puzzle.id,
        "title": puzzle.title,
        "tiles": len(puzzle.tiles),
        "color_groups": len(puzzle.color_groups),
        "clue_lines": len(puzzle.clue_lines),
        "source": puzzle.source,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.dump:
        target = Path(args.dump)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(puzzle_to_json(puzzle), ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "BUILD_META",
    "DEFAULT_CACHE",
    "DEFAULT_SOURCE",
    "JAVA_SOURCE",
    "PresetError",
    "build_presets",
    "ensure_presets",
    "find_preset",
    "load_layout",
    "load_presets",
    "presets_status",
    "puzzle_from_json",
    "puzzle_from_preset",
    "puzzle_to_json",
]
