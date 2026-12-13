import json
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch
from pathlib import Path

from ..pos_det import load_puzzle
from . import catalog
from .catalog import LayoutCatalog, LayoutLookupError, resolve_layout

def _extra_fixture() -> str:
    nodes = "".join(
        f"<NODE><ID>{i}</ID><POS>{i * 20},0</POS>"
        "<POINTS>-9,-9,9,-9,9,9,-9,9</POINTS>"
        f"<HAS_MINE>{str(i < 3).lower()}</HAS_MINE></NODE>"
        for i in range(4)
    )
    return (
        f"<PUZZLE><ID>XTEST</ID><TITLE>Sample Grid</TITLE>{nodes}"
        "<COLUMN_HINT><IDS>0,1,2,3</IDS><TEXT_LOCATION>-20,0</TEXT_LOCATION>"
        "</COLUMN_HINT></PUZZLE>"
    )


def _preset(index: int, title: str, *, num_mines: int = 3) -> dict:
    square = [[-10.0, -10.0], [10.0, -10.0], [10.0, 10.0], [-10.0, 10.0]]
    return {
        "index": index,
        "title": title,
        "numMines": num_mines,
        "nodes": [
            {"id": i, "x": 100.0 + i * 20.0, "y": 200.0, "poly": square, "edges": []}
            for i in range(3)
        ],
        "hints": [],
        "columnHints": [],
    }


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        game = root / "game"
        (game / "puzzles").mkdir(parents=True)
        (game / "tametsi.exe").write_bytes(b"")
        extra = game / "puzzles" / "2018_01_15_A.puz"
        extra.write_text(_extra_fixture(), encoding="utf-8")
        self.extra_path = extra
        self.extra = load_puzzle(extra)
        self.source = root / "presets.json"
        self.source.write_text(
            json.dumps(
                {
                    "count": 2,
                    "presets": [
                        _preset(20, "20: Comb"),
                        _preset(41, "Girih I"),
                        _preset(42, self.extra.title),
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.catalog = LayoutCatalog(
            game_dir=game,
            presets_source=self.source,
        )

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_search_by_title_and_number_covers_both_sources(self) -> None:
        self.assertEqual(self.catalog.search("20")[0].spec, "preset:20")
        self.assertEqual(self.catalog.search("Girih")[0].spec, "preset:41")
        girih = [entry for entry in self.catalog.search("Girih") if entry.kind == "main"]
        self.assertEqual(girih[0].title, "Girih I")
        extra = [entry for entry in self.catalog.entries if entry.kind == "extra"]
        self.assertEqual(len(extra), 1)
        self.assertEqual(extra[0].id, self.extra.id)

    def test_resolve_accepts_number_title_and_explicit_source(self) -> None:
        self.assertEqual(self.catalog.resolve("20").id, "MAIN020")
        self.assertEqual(self.catalog.resolve("preset:20").index, 20)
        self.assertEqual(self.catalog.resolve("20: Comb").index, 20)
        self.assertEqual(self.catalog.resolve("Girih I").index, 41)
        self.assertEqual(self.catalog.resolve(f"extra:{self.extra.id}").id, self.extra.id)
        self.assertEqual(self.catalog.load(str(self.extra_path)).id, self.extra.id)

    def test_duplicate_titles_report_number_and_source(self) -> None:
        with self.assertRaises(LayoutLookupError) as caught:
            self.catalog.resolve(self.extra.title)
        message = str(caught.exception)
        self.assertIn(self.extra.title, message)
        self.assertIn("主线", message)
        self.assertIn("额外关卡", message)
        # 明确来源后仍然可以解析。
        self.assertEqual(
            self.catalog.resolve(f"main:{self.extra.title}").kind, "main"
        )

    def test_fixture_does_not_overwrite_mainline_cache(self) -> None:
        from . import presets
        directory = Path(self.directory.name) / "layouts"
        directory.mkdir()
        cached = directory / "main_020.json"
        cached.write_text("{}", encoding="utf-8")
        with patch.object(presets, "DEFAULT_CACHE", directory):
            self.assertEqual(len(self.catalog.load("20").tiles), 3)
        self.assertEqual(cached.read_text(encoding="utf-8"), "{}")

    def test_load_uses_public_layout_without_mines(self) -> None:
        puzzle = self.catalog.load("20")
        self.assertEqual(puzzle.id, "MAIN020")
        self.assertFalse(any(tile.has_mine for tile in puzzle.tiles))
        extra = self.catalog.load(self.extra.id)
        self.assertTrue(any(tile.has_mine for tile in extra.tiles))

    def test_global_resolver_matches_catalog(self) -> None:
        puzzle = resolve_layout(
            "Girih I",
            game_dir=self.catalog.game_dir,
            presets_source=self.source,
        )
        self.assertEqual(puzzle.title, "Girih I")
        direct = resolve_layout(str(self.extra_path))
        self.assertEqual(direct.id, self.extra.id)

    def test_extra_public_clues_by_name_and_path(self) -> None:
        named = self.catalog.load(self.extra.id)
        direct = resolve_layout(self.extra_path)
        self.assertEqual(named.clue_lines, direct.clue_lines)
        self.assertEqual(named.clue_lines[0].public_mines, 3)
        self.assertIn("COLUMN_HINT[0]", named.clue_lines[0].public_source)

    def test_extra_clue_zero_duplicate_and_missing(self) -> None:
        mine = next(t.id for t in self.extra.tiles if t.has_mine)
        safe = next(t.id for t in self.extra.tiles if not t.has_mine)
        line = self.extra.clue_lines[0]
        lines = (
            replace(line, ids=(safe,), covered_ids=(safe,)),
            replace(line, ids=(mine, mine), covered_ids=(mine,)),
            replace(line, ids=(mine, "missing"), covered_ids=(mine,)),
        )
        puzzle = replace(self.extra, clue_lines=lines)
        with patch.object(catalog, "load_puzzle", return_value=puzzle):
            result = resolve_layout(self.extra_path)
        self.assertEqual([item.public_mines for item in result.clue_lines], [0, 1, None])
        stripped = replace(puzzle, tiles=tuple(replace(t, has_mine=False) for t in puzzle.tiles),
                           _tiles_by_id={})
        with patch.object(catalog, "load_puzzle", return_value=stripped):
            result = resolve_layout(self.extra_path)
        self.assertTrue(all(item.public_mines is None for item in result.clue_lines))


if __name__ == "__main__":
    unittest.main()
