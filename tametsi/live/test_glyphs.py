"""模板库的增量学习口径：只在同一样式内平均，满载时淘汰证据最少的模板。

阶段 10 训练把 Combination Lock IV 外围的 ``5`` 平均成了一张模糊模板（六条线索置信度
掉到 0.90 以下），阶段 12 因此把合并阈值调严、容量放大，并改成按样本数淘汰。
"""

from __future__ import annotations

import unittest

import numpy as np

from .glyphs import CANVAS_HEIGHT, CANVAS_WIDTH, GlyphStore, GlyphTemplate, _ncc


def _canvas(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (rng.random((CANVAS_HEIGHT, CANVAS_WIDTH)) > 0.55).astype(np.float32)


class GlyphStoreTests(unittest.TestCase):
    def test_question_mark_survives_large_tile_filter(self) -> None:
        from .recognize import _glyph_like_groups, _read_glyph_text
        from .glyphs import normalize_glyph

        mark = np.zeros((23, 12), dtype=bool)
        mark[:3, :] = mark[:11, -3:] = mark[9:12, 5:] = True
        mark[10:17, 5:8] = mark[20:, 5:8] = True
        store = GlyphStore()
        store.add_sample("?", normalize_glyph(mark))
        for size in (46, 349):
            mask = np.zeros((size, size), dtype=bool)
            y, x = (size - 23) // 2, (size - 12) // 2
            mask[y:y + 23, x:x + 12] = mark
            text, _, _, ok = _read_glyph_text(_glyph_like_groups(mask), store, threshold=0.8)
            self.assertTrue(ok)
            self.assertEqual(text, "?")

    def test_almost_identical_samples_are_averaged(self) -> None:
        store = GlyphStore()
        base = _canvas(1)
        store.add_sample("7", base)
        store.add_sample("7", np.clip(base + 0.005, 0.0, 1.0))
        bucket = store.templates["7"]
        self.assertEqual(len(bucket), 1)
        self.assertEqual(bucket[0].samples, 2)

    def test_different_styles_get_their_own_template(self) -> None:
        store = GlyphStore()
        first = _canvas(2)
        second = _canvas(3)
        self.assertLess(_ncc(first, second), GlyphStore.MERGE_NCC)
        store.add_sample("5", first)
        store.add_sample("5", second)
        self.assertEqual(len(store.templates["5"]), 2)
        # 两个样式的原样输入都能匹配回 '5'，不会因为平均而掉到阈值以下。
        for style in (first, second):
            match = store.match(style)
            self.assertEqual(match.label, "5")

    def test_full_bucket_evicts_the_weakest_template_not_the_oldest(self) -> None:
        store = GlyphStore()
        store.MAX_PER_LABEL = 2
        stable = _canvas(4)
        weak = _canvas(5)
        newcomer = _canvas(6)
        for _ in range(3):
            store.add_sample("4", stable)
        for _ in range(2):
            store.add_sample("4", weak)
        store.add_sample("4", newcomer)
        bucket = store.templates["4"]
        self.assertEqual(len(bucket), 2)
        kept = {template.samples for template in bucket}
        self.assertEqual(kept, {3, 1})
        # 证据最多的模板还在，被淘汰的是样本少的那个。
        self.assertTrue(any(np.allclose(item.canvas, stable) for item in bucket))
        self.assertFalse(any(np.allclose(item.canvas, weak) for item in bucket))

    def test_explicit_templates_survive_round_trip(self) -> None:
        store = GlyphStore({"8": [GlyphTemplate("8", _canvas(7), samples=3)]})
        self.assertEqual(len(store), 1)
        self.assertEqual(store.labels, ("8",))
        self.assertIn("8", store)


if __name__ == "__main__":
    unittest.main()
