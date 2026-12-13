"""统一关卡目录：按名称、编号或路径解析布局（CLI、GUI、历史回放共用）。

主线关卡写死在 ``tametsi.exe`` 的 ``puzzle/PuzzlePresets.class`` 里，用
:mod:`tametsi.live.presets` 的只读导出与布局缓存；额外关卡来自安装目录的
``puzzles/*.puz``。两边都转成同一个 :class:`tametsi.pos_det.Puzzle`，因此标定、
识别、求解、界面和轨迹回放不需要区分来源。

解析入口 :func:`resolve_layout` 支持这些写法：

- ``preset:20``、``20``、``20: Comb``、``Comb`` —— 主线关卡；
- ``main:20`` / ``extra:X501GIRIH1`` —— 显式指定来源；
- ``Girih I`` —— 按标题在主线与额外关卡里搜索；
- ``<路径>.puz`` —— 直接读文件（调试入口）。

同名时 :class:`LayoutLookupError` 会列出每个候选的编号与来源，由调用方选择；
搜索接口 :meth:`LayoutCatalog.search` 返回带来源标签的条目，供 GUI 下拉框使用。
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, replace
from pathlib import Path

from ..pos_det import Puzzle, load_puzzle
from . import presets
from .install import ExtraPuzzle, find_game_dir, list_extra_puzzles


class LayoutLookupError(LookupError):
    """找不到关卡，或同名候选需要用户指定来源。"""


def _load_extra_layout(path: str | Path) -> Puzzle:
    """复现游戏 Puzzle.setHintMineCounts，只补充已有黄色线索的公开总数。"""
    puzzle = load_puzzle(path)
    if not puzzle.clue_lines or puzzle.warnings or not any(t.has_mine for t in puzzle.tiles):
        # 纯几何文件可能已去掉全部 HAS_MINE，不能把缺失值解释成全零。
        return puzzle
    lines = []
    for index, line in enumerate(puzzle.clue_lines):
        if (line.public_mines is None and line.covered_ids
                and set(line.ids) == set(line.covered_ids)):
            # 游戏使用 HashSet，每个格子只计一次。插旗不改变绝对线索。
            line = replace(
                line,
                public_mines=sum(puzzle.tile(i).has_mine for i in line.covered_ids),
                public_source=f"{Path(path).name} COLUMN_HINT[{index}]",
            )
        lines.append(line)
    return replace(puzzle, clue_lines=tuple(lines))


@dataclass(frozen=True)
class LayoutEntry:
    """目录里的一条布局；``spec`` 可直接交给 :func:`resolve_layout`。"""

    id: str
    title: str
    kind: str  # "main" | "extra"
    spec: str
    source: str
    index: int | None = None
    path: str | None = None
    tiles: int | None = None

    @property
    def label(self) -> str:
        if self.kind == "main":
            return f"[主线 {self.index:03d}] {self.title}"
        return f"[额外 {self.id}] {self.title}"

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "spec": self.spec,
            "source": self.source,
            "index": self.index,
            "path": self.path,
            "tiles": self.tiles,
            "label": self.label,
        }


class LayoutCatalog:
    """主线预设 + 安装目录额外关卡的联合目录。"""

    def __init__(
        self,
        *,
        game_dir: str | Path | None = None,
        presets_source: str | Path | None = None,
        game_dir_explicit: bool = False,
        use_install_cache: bool = True,
    ) -> None:
        self.game_dir = find_game_dir(
            explicit=game_dir, use_cache=use_install_cache
        )
        self.game_dir_explicit = game_dir_explicit and self.game_dir is not None
        self.presets_source = Path(presets_source) if presets_source is not None else None
        self.notes: list[str] = []
        self.mainline_ok = False
        self.extra_ok = False
        self.entries: list[LayoutEntry] = []
        self.refresh()

    # -- 构建 ---------------------------------------------------------

    def refresh(self) -> list[LayoutEntry]:
        self.notes = []
        entries: list[LayoutEntry] = []
        try:
            items = presets.load_presets(self.presets_source)
        except presets.PresetError as exc:
            self.mainline_ok = False
            self.notes.append(str(exc))
        else:
            self.mainline_ok = True
            for item in items:
                index = int(item.get("index", 0))
                entries.append(
                    LayoutEntry(
                        id=f"MAIN{index:03d}",
                        title=str(item.get("title") or f"主线 {index}"),
                        kind="main",
                        spec=f"preset:{index}",
                        source="主线 PuzzlePresets",
                        index=index,
                        tiles=len(item.get("nodes") or ()),
                    )
                )
        if self.game_dir is None:
            self.extra_ok = False
            self.notes.append(
                "没有找到 Tametsi 安装目录；额外关卡不可搜索（可设 TAMETSI_HOME 或先启动游戏）"
            )
        else:
            self.extra_ok = True
            for item in self._extra_items():
                entries.append(
                    LayoutEntry(
                        id=item.id,
                        title=item.title,
                        kind="extra",
                        spec=item.path,
                        source=f"额外关卡 {Path(item.path).name}",
                        path=item.path,
                    )
                )
        self.entries = entries
        return entries

    def _extra_items(self) -> list[ExtraPuzzle]:
        if self.game_dir is None:
            return []
        try:
            return list_extra_puzzles(self.game_dir)
        except OSError as exc:  # pragma: no cover - 磁盘错误
            self.notes.append(f"读取额外关卡失败：{exc}")
            return []

    # -- 查询 ---------------------------------------------------------

    def search(self, text: str = "", *, limit: int = 40) -> list[LayoutEntry]:
        """按标题、编号或 ID 子串搜索；空串返回全部（主线在前）。"""
        query = str(text or "").strip()
        if not query:
            return list(self.entries[:limit])
        lowered = query.lower()
        scored: list[tuple[int, int, LayoutEntry]] = []
        for index, entry in enumerate(self.entries):
            title = entry.title.lower()
            score = None
            if entry.id.lower() == lowered or entry.spec.lower() == lowered:
                score = 0
            elif query.lstrip("+-").isdigit() and entry.index == int(query):
                score = 0
            elif title == lowered:
                score = 1
            elif title.startswith(lowered):
                score = 2
            elif lowered in title:
                score = 3
            elif lowered in entry.id.lower():
                score = 4
            if score is not None:
                scored.append((score, index, entry))
        scored.sort(key=lambda item: (item[0], item[1]))
        return [entry for _score, _index, entry in scored[:limit]]

    def resolve(self, spec: str | int | LayoutEntry) -> LayoutEntry:
        """把用户输入解析成唯一条目；路径与显式来源前缀优先。"""
        if isinstance(spec, LayoutEntry):
            return spec
        text = str(spec).strip()
        if not text:
            raise LayoutLookupError("关卡名不能为空")
        candidate = Path(text)
        if candidate.is_file() and candidate.suffix.lower() == ".puz":
            for entry in self.entries:
                if entry.path and Path(entry.path) == candidate:
                    return entry
            return LayoutEntry(
                id=candidate.stem,
                title=candidate.stem,
                kind="extra",
                spec=str(candidate),
                source="显式 .puz 文件",
                path=str(candidate),
            )
        prefix, rest = "", text
        for known in ("preset:", "main:", "extra:"):
            if text.lower().startswith(known):
                prefix, rest = known, text.split(":", 1)[1].strip()
                break
        if prefix == "extra:":
            for entry in self.entries:
                if entry.kind == "extra" and (
                    entry.id.lower() == rest.lower()
                    or entry.title.lower() == rest.lower()
                    or Path(entry.path or "").stem.lower() == rest.lower()
                ):
                    return entry
            raise LayoutLookupError(f"没有 ID 或标题为 {rest!r} 的额外关卡")
        if prefix in ("preset:", "main:"):
            return self._resolve_main(rest)
        if not self.mainline_ok and self.game_dir is not None:
            # 导出缓存缺失时按本机安装重建一次，再按名称搜索。
            self._ensure_mainline()
        if rest.lstrip("+-").isdigit():
            return self._resolve_main(rest)
        matches = self.search(rest, limit=40)
        exact = [entry for entry in matches if entry.title.lower() == rest.lower()]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            listed = "；".join(f"{entry.label}（{entry.source}）" for entry in exact)
            raise LayoutLookupError(f"标题 {rest!r} 同时匹配多个关卡：{listed}；请选择来源")
        if len(matches) == 1:
            return matches[0]
        if matches:
            listed = "；".join(f"{entry.label}（{entry.source}）" for entry in matches[:8])
            raise LayoutLookupError(f"输入 {rest!r} 匹配到多个关卡：{listed}")
        raise LayoutLookupError(f"没有标题或编号包含 {rest!r} 的关卡")

    def _resolve_main(self, text: str) -> LayoutEntry:
        if not self.mainline_ok:
            self._ensure_mainline()
        mains = [entry for entry in self.entries if entry.kind == "main"]
        for entry in mains:
            if text.lstrip("+-").isdigit() and entry.index == int(text):
                return entry
            if entry.title.lower() == text.lower():
                return entry
        partial = [entry for entry in mains if text.lower() in entry.title.lower()]
        if len(partial) == 1:
            return partial[0]
        if len(partial) > 1:
            listed = "；".join(f"{entry.label}（{entry.source}）" for entry in partial[:8])
            raise LayoutLookupError(f"主线标题 {text!r} 匹配到多个关卡：{listed}")
        if not self.mainline_ok:
            raise LayoutLookupError(
                "主线布局缓存不可用：" + "；".join(self.notes)
            )
        raise LayoutLookupError(f"没有编号或标题为 {text!r} 的主线关卡")

    def _ensure_mainline(self) -> None:
        """缓存缺失时按本机安装自动重建（由 :mod:`presets` 管理路径与过程）。"""
        if self.game_dir is None:
            return
        try:
            presets.ensure_presets(self.game_dir, source=self.presets_source)
        except presets.PresetError as exc:
            self.notes.append(str(exc))
            return
        self.refresh()

    def load(self, spec: str | int | LayoutEntry, *, include_answers: bool = False) -> Puzzle:
        entry = self.resolve(spec)
        if entry.kind == "main":
            if entry.index is None:
                raise LayoutLookupError(f"主线条目 {entry.label} 缺少编号")
            return presets.load_layout(
                entry.index,
                source=self.presets_source,
                include_answers=include_answers,
            )
        if not entry.path:
            raise LayoutLookupError(f"额外关卡 {entry.label} 缺少文件路径")
        return _load_extra_layout(entry.path)

    def to_json(self) -> dict:
        return {
            "game_dir": None if self.game_dir is None else str(self.game_dir),
            "mainline_ok": self.mainline_ok,
            "extra_ok": self.extra_ok,
            "notes": list(self.notes),
            "entries": [entry.to_json() for entry in self.entries],
        }


def resolve_layout(
    spec: str | int | LayoutEntry,
    *,
    catalog: LayoutCatalog | None = None,
    game_dir: str | Path | None = None,
    presets_source: str | Path | None = None,
    include_answers: bool = False,
) -> Puzzle:
    """统一解析入口：名称、编号、``preset:`` / ``main:`` / ``extra:`` 或 ``.puz`` 路径。"""
    if isinstance(spec, LayoutEntry):
        entry = spec
        catalog = catalog or LayoutCatalog(
            game_dir=game_dir, presets_source=presets_source
        )
        return catalog.load(entry, include_answers=include_answers)
    text = str(spec).strip()
    puz = Path(text)
    if puz.is_file() and puz.suffix.lower() == ".puz":
        return _load_extra_layout(puz)
    catalog = catalog or LayoutCatalog(game_dir=game_dir, presets_source=presets_source)
    return catalog.load(text, include_answers=include_answers)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tametsi 关卡目录（主线 + 额外关卡）")
    parser.add_argument("--game-dir", help="Tametsi 安装目录；默认按进程/缓存/Steam 查找")
    parser.add_argument("--presets-source", help="主线导出文件，默认 .local-data/mainline_presets.json")
    parser.add_argument("--search", default="", help="按名称或编号搜索")
    parser.add_argument("--list", action="store_true", help="列出目录条目")
    parser.add_argument("--resolve", help="解析一条并输出摘要")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    args = parser.parse_args(argv)
    catalog = LayoutCatalog(
        game_dir=args.game_dir, presets_source=args.presets_source
    )
    if args.resolve:
        puzzle = catalog.load(args.resolve)
        summary = {
            "id": puzzle.id,
            "title": puzzle.title,
            "tiles": len(puzzle.tiles),
            "color_groups": len(puzzle.color_groups),
            "clue_lines": len(puzzle.clue_lines),
            "source": puzzle.source,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    if not args.list and not args.search:
        parser.error("需要 --list、--search 或 --resolve")
    entries = catalog.search(args.search, limit=10000)
    if args.json:
        print(
            json.dumps(
                {
                    "catalog": catalog.to_json(),
                    "results": [entry.to_json() for entry in entries],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if catalog.game_dir is not None:
        print(f"游戏目录: {catalog.game_dir}")
    for note in catalog.notes:
        print(f"注意: {note}")
    for entry in entries:
        print(f"{entry.label}  ←  {entry.spec}  ({entry.source})")
    print(f"共 {len(entries)} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "LayoutCatalog",
    "LayoutEntry",
    "LayoutLookupError",
    "resolve_layout",
]
