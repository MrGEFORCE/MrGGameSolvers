import copy
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .bench_incremental import DEFAULT_SEQUENCE, frames
from .catalog import LayoutEntry
from .identity import title_summary
from .install import find_game_dir, game_font
from .run import LiveBackend
from .titlematch import TitleScorer, scan_title

GAME_DIR = find_game_dir()
REGULAR = game_font(GAME_DIR)
FONT_DIR = REGULAR.parent if REGULAR is not None else None


def _entries() -> list[LayoutEntry]:
    return [
        LayoutEntry("MAIN020", "20: Comb", "main", "preset:20", "主线", index=20),
        LayoutEntry("X501GIRIH1", "Girih I", "extra", "extra:X501GIRIH1", "额外关卡"),
        LayoutEntry("X901ARROW", "Slings and Arrows", "extra", "extra:X901ARROW", "额外关卡"),
        LayoutEntry("X853", "Menger Sponge", "extra", "extra:X853", "额外关卡"),
    ]


def _title_frame(title: str, *, vertical: bool = True, size: int = 24) -> np.ndarray:
    """用游戏字体在真实位置画一个标题；竖排时逆时针旋转 90°。"""
    assert REGULAR is not None
    font = ImageFont.truetype(str(REGULAR.parent / "DejaVuSans-Bold.ttf"), size)
    width = int(font.getlength(title)) + 8
    text = Image.new("L", (width, size + 8), 0)
    ImageDraw.Draw(text).text((4, 2), title, fill=255, font=font)
    tight = text.getbbox()
    assert tight is not None
    text = text.crop(tight)
    if vertical:
        text = text.rotate(90, expand=True)
    frame = Image.new("RGB", (1024, 768), (20, 0, 35))
    color = Image.new("RGB", text.size, (102, 179, 255))
    frame.paste(color, (46, 520), text)
    return np.asarray(frame)


@unittest.skipUnless(
    FONT_DIR is not None and (FONT_DIR / "DejaVuSans-Bold.ttf").is_file(),
    "本机没有游戏自带字体，跳过标题识别测试",
)
class TitleMatchTests(unittest.TestCase):
    def test_vertical_title_is_recognized(self) -> None:
        report = scan_title(
            _title_frame("Girih I"), _entries(), font_path=str(REGULAR)
        )
        self.assertTrue(report["available"])
        self.assertTrue(report["reliable"], report)
        self.assertEqual(report["candidates"][0]["title"], "Girih I")
        self.assertEqual(report["region"], "left")

    def test_mainline_number_title_is_recognized(self) -> None:
        report = scan_title(
            _title_frame("20: Comb"), _entries(), font_path=str(REGULAR)
        )
        self.assertTrue(report["reliable"], report)
        self.assertEqual(report["candidates"][0]["title"], "20: Comb")

    def test_colored_tiles_above_board_do_not_replace_title(self) -> None:
        for color in ((92, 0, 156), (82, 179, 255)):
            frame = _title_frame("20: Comb").copy()
            for x in range(175, 810, 34):
                frame[46:78, x:x + 32] = color
            report = scan_title(frame, _entries(), font_path=str(REGULAR))
            self.assertTrue(report["reliable"], report)
            self.assertEqual(report["region"], "left")
            self.assertEqual(report["candidates"][0]["id"], "MAIN020")

    def test_empty_picture_falls_back_to_manual_search(self) -> None:
        frame = np.zeros((768, 1024, 3), dtype=np.uint8)
        frame[:, :] = (20, 0, 35)
        report = scan_title(frame, _entries(), font_path=str(REGULAR))
        self.assertFalse(report["reliable"])
        self.assertEqual(report["reason_code"], "no-text")
        self.assertEqual(report["candidates"], [])

    def test_missing_font_is_reported(self) -> None:
        report = scan_title(
            _title_frame("Girih I"), _entries(), font_path=str(Path("missing.ttf"))
        )
        self.assertFalse(report["available"])
        self.assertEqual(report["reason_code"], "no-font")


def _top_title_frame(title: str, *, size: int = 24) -> np.ndarray:
    """顶部横排标题（区域 ``top``），用于验证区域来源变化时缓存不复用。"""
    assert REGULAR is not None
    font = ImageFont.truetype(str(REGULAR.parent / "DejaVuSans-Bold.ttf"), size)
    width = int(font.getlength(title)) + 8
    text = Image.new("L", (width, size + 8), 0)
    ImageDraw.Draw(text).text((4, 2), title, fill=255, font=font)
    frame = Image.new("RGB", (1024, 768), (20, 0, 35))
    color = Image.new("RGB", text.size, (102, 179, 255))
    frame.paste(color, (200, 8), text)
    return np.asarray(frame)


def _stripped(result: dict) -> dict:
    """去掉只作诊断的 ``cache`` / ``timings``，用于逐帧比较完整返回数据。"""
    payload = copy.deepcopy(result)
    payload.pop("cache", None)
    payload.pop("timings", None)
    return payload


@unittest.skipUnless(
    FONT_DIR is not None and (FONT_DIR / "DejaVuSans-Bold.ttf").is_file(),
    "本机没有游戏自带字体，跳过标题识别测试",
)
class TitleScorerTests(unittest.TestCase):
    """阶段 3A：同一图案复用评分，但每帧都重新提取且完整结果必须一致。"""

    def setUp(self) -> None:
        self.entries = _entries()
        self.font = str(REGULAR)
        self.frame = _title_frame("20: Comb")

    def _scorer(self, **kwargs) -> TitleScorer:
        return TitleScorer(self.entries, font_path=self.font, **kwargs)

    def test_identical_frame_hits_the_cache_with_an_identical_result(self) -> None:
        scorer = self._scorer()
        first = scorer.scan(self.frame)
        second = scorer.scan(self.frame)
        self.assertEqual(first["cache"]["status"], "miss")
        self.assertEqual(second["cache"]["status"], "hit")
        self.assertEqual(_stripped(first), _stripped(second))
        self.assertGreaterEqual(scorer.stats["hits"], 1)
        self.assertEqual(scorer.stats["misses"], 1)
        self.assertEqual(scorer.stats["scored"], 1)
        # 命中时评分耗时为 0，提取耗时仍按本帧记录（不能把旧评分算到这一帧）。
        self.assertGreaterEqual(second["timings"]["extract"], 0.0)
        self.assertEqual(second["timings"]["score"], 0.0)

    def test_returned_dict_mutation_does_not_pollute_the_cache(self) -> None:
        scorer = self._scorer()
        first = scorer.scan(self.frame)
        first["candidates"].clear()
        first["reliable"] = False
        second = scorer.scan(self.frame)
        self.assertTrue(second["candidates"])
        self.assertEqual(second["candidates"][0]["title"], "20: Comb")

    def test_one_ink_pixel_change_invalidates_the_score(self) -> None:
        scorer = self._scorer()
        baseline = scorer.scan(self.frame)
        changed = self.frame.copy()
        mask = (changed[:, :, 2].astype(int) - changed[:, :, 0].astype(int)) >= 50
        ys, xs = np.nonzero(mask)
        self.assertGreater(len(xs), 10)
        # 改包围盒内部的墨迹像素：图案字节变化，但区域与形状不变。
        index = int(np.argmin((ys - ys.mean()) ** 2 + (xs - xs.mean()) ** 2))
        changed[int(ys[index]), int(xs[index])] = (20, 0, 35)
        updated = scorer.scan(changed)
        self.assertEqual(updated["cache"]["status"], "miss")
        self.assertEqual(updated["cache"]["reason"], "pattern-changed")
        self.assertEqual(_stripped(updated), _stripped(scan_title(
            changed, self.entries, font_path=self.font
        )))
        self.assertEqual(_stripped(baseline), _stripped(scorer.scan(self.frame)))

    def test_region_switch_is_not_reused(self) -> None:
        scorer = self._scorer()
        left = scorer.scan(self.frame)
        top = scorer.scan(_top_title_frame("20: Comb"))
        self.assertEqual(left["region"], "left")
        self.assertEqual(top["region"], "top")
        self.assertEqual(top["cache"]["status"], "miss")
        self.assertEqual(top["cache"]["reason"], "pattern-changed")
        self.assertEqual(_stripped(top), _stripped(scan_title(
            _top_title_frame("20: Comb"), self.entries, font_path=self.font
        )))

    def test_title_disappears_then_recovers(self) -> None:
        scorer = self._scorer()
        first = scorer.scan(self.frame)
        blank = np.zeros((768, 1024, 3), dtype=np.uint8)
        blank[:, :] = (20, 0, 35)
        missing = scorer.scan(blank)
        self.assertEqual(missing["reason_code"], "no-text")
        self.assertFalse(missing["reliable"])
        recovered = scorer.scan(self.frame)
        self.assertEqual(recovered["cache"]["status"], "hit")
        self.assertEqual(_stripped(recovered), _stripped(first))

    def test_catalog_content_and_order_invalidate_the_score(self) -> None:
        scorer = self._scorer()
        scorer.scan(self.frame)
        reordered = list(reversed(self.entries))
        scorer.entries = tuple(reordered)
        updated = scorer.scan(self.frame)
        self.assertEqual(updated["cache"]["reason"], "catalog-changed")
        self.assertEqual(_stripped(updated), _stripped(scan_title(
            self.frame, reordered, font_path=self.font
        )))

    def test_font_file_replacement_invalidates_the_score(self) -> None:
        directory = Path(tempfile.mkdtemp(prefix="tametsi-font-"))
        self.addCleanup(shutil.rmtree, directory, True)
        for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"):
            source = FONT_DIR / name
            if source.is_file():
                shutil.copy(source, directory / name)
        font_path = str(directory / "DejaVuSans.ttf")
        scorer = TitleScorer(self.entries, font_path=font_path)
        first = scorer.scan(self.frame)
        bold = directory / "DejaVuSans-Bold.ttf"
        self.assertTrue(bold.is_file())
        stat = bold.stat()
        os.utime(bold, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        updated = scorer.scan(self.frame)
        self.assertEqual(updated["cache"]["reason"], "font-changed")
        self.assertEqual(_stripped(updated), _stripped(first))

    def test_reuse_off_matches_the_plain_scan_every_frame(self) -> None:
        scorer = self._scorer(reuse=False)
        for _ in range(2):
            cached = scorer.scan(self.frame)
            self.assertEqual(cached["cache"]["status"], "miss")
            self.assertEqual(_stripped(cached), _stripped(scan_title(
                self.frame, self.entries, font_path=self.font
            )))
        self.assertEqual(scorer.stats["scored"], 2)
        self.assertEqual(scorer.stats["hits"], 0)

    def test_identity_check_still_runs_when_the_title_score_is_reused(self) -> None:
        scorer = self._scorer()

        class _Identity:
            def __init__(self) -> None:
                self.calls = 0

            def check(self, snapshot, *, title_probe=None):
                self.calls += 1
                return {"ok": True, "title": title_summary(title_probe, "MAIN020")}

        backend = object.__new__(LiveBackend)
        backend.title_probe = scorer
        backend.identity = _Identity()
        backend.puzzle = SimpleNamespace(id="MAIN020", title="20: Comb")
        snapshot = SimpleNamespace(frame=self.frame)
        first = backend.identity_check(snapshot)
        second = backend.identity_check(snapshot)
        self.assertEqual(backend.identity.calls, 2)
        self.assertEqual(first["title"]["match"], True)
        self.assertEqual(second["title"]["match"], True)
        self.assertEqual(backend.last_title_cache["status"], "hit")
        self.assertIsNotNone(backend.last_title_ms)
        self.assertIsNotNone(backend.last_structure_ms)
        self.assertGreaterEqual(
            backend.last_identity_ms, backend.last_title_ms + backend.last_structure_ms - 1e-6
        )


@unittest.skipUnless(
    FONT_DIR is not None and (FONT_DIR / "DejaVuSans-Bold.ttf").is_file(),
    "本机没有游戏自带字体，跳过标题识别测试",
)
class LenientTitleTests(unittest.TestCase):
    """阶段 4A：额外关候选召回与可靠身份结论分开，同名 .puz 不能被合并。"""

    def setUp(self) -> None:
        self.entries = _entries()
        self.font = str(REGULAR)
        self.frame = _title_frame("Girih I")

    def test_lenient_keeps_candidates_when_title_is_not_reliable(self) -> None:
        from dataclasses import replace

        base = self.entries[1]
        duplicates = [replace(base, id=name, spec=f"extra:{name}") for name in ("A", "B", "C")]
        strict = scan_title(self.frame, duplicates, font_path=self.font)
        lenient = scan_title(self.frame, duplicates, font_path=self.font, lenient=True)
        # 同标题同图案：严格入口因分差不够判为不可靠并清空候选。
        self.assertFalse(strict["reliable"])
        self.assertEqual(strict["candidates"], [])
        # 宽松入口保留真实 .puz 标识，三个同名条目都要出现，但依然不是可靠身份。
        self.assertFalse(lenient["reliable"])
        self.assertTrue(lenient["lenient"])
        self.assertEqual([item["id"] for item in lenient["candidates"][:3]], ["A", "B", "C"])
        self.assertEqual(lenient["reason_code"], "ambiguous")

    def test_lenient_flag_participates_in_the_cache_key(self) -> None:
        scorer = TitleScorer(self.entries, font_path=self.font, lenient=True)
        first = scorer.scan(self.frame)
        self.assertTrue(first["lenient"])
        scorer.lenient = False
        strict = scorer.scan(self.frame)
        self.assertFalse(strict["lenient"])
        self.assertEqual(strict["cache"]["status"], "miss")
        self.assertEqual(strict["cache"]["reason"], "lenient-changed")

    def test_saved_girih_frame_keeps_the_same_top_candidate(self) -> None:
        path = (
            Path(__file__).parent / ".local-data" / "stage11_acceptance"
            / "girih_run1" / "opening" / "frame.png"
        )
        if not path.is_file():
            self.skipTest("本机没有保存的 Girih 开局帧")
        image = np.asarray(Image.open(path).convert("RGB"))
        entries = [entry for entry in self.entries if entry.kind == "extra"]
        strict = scan_title(image, entries, font_path=self.font)
        lenient = scan_title(image, entries, font_path=self.font, lenient=True)
        self.assertTrue(strict["reliable"], strict)
        self.assertEqual(strict["candidates"][0]["id"], "X501GIRIH1")
        self.assertEqual(lenient["candidates"][0]["id"], "X501GIRIH1")
        self.assertEqual(
            [item["id"] for item in strict["candidates"]],
            [item["id"] for item in lenient["candidates"]],
        )


@unittest.skipUnless(
    FONT_DIR is not None and (FONT_DIR / "DejaVuSans-Bold.ttf").is_file(),
    "本机没有游戏自带字体，跳过标题识别测试",
)
class MengerTitleReplayTests(unittest.TestCase):
    """按 ``bench_incremental.frames`` 的顺序回放 38 帧，逐帧比对完整结果。"""

    def test_saved_menger_frames_match_the_uncached_scorer(self) -> None:
        sequence = DEFAULT_SEQUENCE
        paths = frames(sequence)
        if len(paths) < 2:
            self.skipTest(f"{sequence} 没有保存帧")
        entries = _entries()
        font = str(REGULAR)
        scorer = TitleScorer(entries, font_path=font)
        differences: list[str] = []
        hits = 0
        for path in paths:
            image = np.asarray(Image.open(path).convert("RGB"))
            plain = scan_title(image, entries, font_path=font)
            reused = scorer.scan(image)
            if _stripped(plain) != _stripped(reused):
                differences.append(str(path))
            if reused["cache"]["status"] == "hit":
                hits += 1
            self.assertEqual(
                title_summary(plain, "X853"), title_summary(reused, "X853")
            )
        self.assertFalse(differences, f"{len(differences)} 帧结果不同：{differences[:3]}")
        self.assertEqual(scorer.stats["requests"], len(paths))
        self.assertEqual(scorer.stats["hits"], hits)
        self.assertEqual(scorer.stats["scored"], len(paths) - hits)
        self.assertGreaterEqual(hits, 30)


if __name__ == "__main__":
    unittest.main()
