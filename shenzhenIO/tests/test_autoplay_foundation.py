import unittest
from unittest.mock import patch

import cv2
import numpy as np

from cv import autoplay


class FoundationPointTest(unittest.TestCase):
    def test_seven_above_the_nominal_glyph_origin(self):
        tiles = autoplay.const.template_dir
        templates = [
            (card, cv2.imread(str(tiles / f"{card}.png"), cv2.IMREAD_GRAYSCALE))
            for card in ("b5", "g7", "r7")
        ]
        screen = np.full(autoplay.FRAME_SIZE, 47, dtype=np.uint8)
        for (_, template), x, y in zip(templates, (882, 1034, 1186), (46, 44, 44)):
            height, width = template.shape
            screen[y:y+height, x:x+width] = template
        board = autoplay.Board(
            (("b6", "b7", "b8", "b9"), ("g8", "g9"), ("r8", "r9"), (), (), (), (), ()),
            (autoplay.EMPTY,) * 3,
        )

        with patch.object(autoplay.utils, "templates", templates):
            image = cv2.cvtColor(screen, cv2.COLOR_GRAY2BGR)
            self.assertEqual(autoplay.foundation_point(image, board, "g"), (1088, 118))
            self.assertEqual(autoplay.foundation_point(image, board, "r"), (1240, 118))
            self.assertEqual(autoplay.foundation_point(image, board, "b"), (936, 118))


if __name__ == "__main__":
    unittest.main()
