import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .catalog import LayoutEntry
from .install import find_game_dir, game_font
from .titlematch import scan_title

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


if __name__ == "__main__":
    unittest.main()
