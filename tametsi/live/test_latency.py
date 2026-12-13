"""阶段 2A：首击链路标记的折算口径（纯函数，无窗口、无输入）。"""

from __future__ import annotations

import unittest

from . import latency


class ChainTests(unittest.TestCase):
    def test_segments_follow_the_documented_order(self) -> None:
        self.assertEqual(
            latency.SEGMENTS,
            tuple(
                f"{start}_to_{end}"
                for start, end in zip(latency.CHAIN, latency.CHAIN[1:])
            ),
        )
        self.assertEqual(latency.CHAIN[0], "plan")
        self.assertIn("press", latency.CHAIN)
        self.assertIn("tail", latency.CHAIN)

    def test_full_chain_converts_to_milliseconds(self) -> None:
        marks = {name: float(index) for index, name in enumerate(latency.CHAIN)}
        spans = latency.chain(marks)
        for start, end in zip(latency.CHAIN, latency.CHAIN[1:]):
            self.assertAlmostEqual(spans[f"{start}_to_{end}"], 1000.0, places=3)
        self.assertAlmostEqual(
            spans["plan_to_first_press"], 1000.0 * latency.CHAIN.index("press"), places=3
        )
        self.assertAlmostEqual(
            spans["dispatch_to_first_press"],
            1000.0 * (latency.CHAIN.index("press") - latency.CHAIN.index("dispatch")),
            places=3,
        )
        self.assertEqual(
            latency.missing(marks, until="press"), []
        )

    def test_missing_marks_skip_the_affected_segments(self) -> None:
        marks = {"plan": 0.0, "apply": 0.5, "press": 0.8, "last": 0.9}
        spans = latency.chain(marks)
        self.assertNotIn("plan_to_gui", spans)
        self.assertNotIn("dispatch_to_apply", spans)
        self.assertNotIn("apply_to_verify", spans)
        self.assertIn("last_to_tail", spans) if "tail" in marks else None
        self.assertAlmostEqual(spans["plan_to_first_press"], 800.0, places=3)
        # 缺失清单覆盖到首击为止——缺哪一段就在哪一段断链。
        self.assertEqual(
            latency.missing(marks, until="press"),
            ["gui", "paint", "dispatch", "verify", "identity", "solve", "planned",
             "preflight", "probe"],
        )

    def test_empty_or_missing_marks_yield_nothing(self) -> None:
        self.assertEqual(latency.chain(None), {})
        self.assertEqual(latency.chain({}), {})
        # 没有任何标记时，缺失清单到首击为止的全部节点。
        self.assertEqual(
            latency.missing(None, until="press"),
            list(latency.CHAIN[: latency.CHAIN.index("press") + 1]),
        )

    def test_single_mark_has_no_segment(self) -> None:
        self.assertEqual(latency.chain({"plan": 1.0}), {})

    def test_mark_records_the_current_clock(self) -> None:
        marks: dict = {}
        started = latency.now()
        value = latency.mark(marks, "plan")
        self.assertGreaterEqual(value, started)
        self.assertEqual(marks["plan"], value)
        self.assertIsNone(latency.mark(None, "plan"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
