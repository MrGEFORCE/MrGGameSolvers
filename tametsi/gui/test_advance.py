"""离线验证连续推进，不调用系统输入。"""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from . import advance
from .live import LiveError, LiveOptions


class AdvanceTests(unittest.TestCase):
    def setUp(self):
        self.task = advance.Advance(14)
        self.task.cancelled.wait = lambda delay: self.task.cancelled.is_set()
        window = NS(hwnd=12, pid=34)
        self.session = NS(
            options=LiveOptions(), bound=True, window=window, puzzle=NS(id="MAIN013"),
            backend=NS(canvas_size=(1024, 768), canvas_offset=(0, 0)),
            game_dir=None, title_probe=Mock(return_value={}),
        )
        self.won = True
        self.geometry = NS(point=lambda x, y: (round(x), round(y)))
        self.click = Mock(side_effect=self.press)
        self.new = Mock()
        self.new.bind_layout.return_value = {"verification": {"ok": True}}
        mocks = patch.multiple(
            advance, resolve_layout=Mock(return_value=NS(id="MAIN014")),
            find_window=Mock(return_value=window), foreground_hwnd=lambda: 12,
            capture_canvas=lambda *a, **kw: (self.won, self.geometry),
            victory_visible=bool, require_press_target=Mock(), send_click=self.click,
            calibrate_auto=Mock(return_value=NS(validation={"ok": True})),
            LiveSession=Mock(return_value=self.new),
        )
        mocks.start()
        self.addCleanup(mocks.stop)

    def press(self, x, y, guard):
        guard()
        self.won = False

    def test_order(self):
        self.assertEqual(advance.next_level("MAIN009"), 10)
        self.assertEqual(advance.next_level("MAIN099"), 100)
        self.assertIsNone(advance.next_level("MAIN100"))
        self.assertIsNone(advance.next_level("X703"))

    def test_wait_for_victory(self):
        self.won = False
        with self.assertRaisesRegex(LiveError, "未确认胜利"):
            self.task.run(self.session)
        self.click.assert_not_called()

    def test_resume_after_click(self):
        def stop(x, y, guard):
            self.press(x, y, guard)
            self.task.cancelled.set()

        self.click.side_effect = stop
        self.assertIsNone(self.task.run(self.session))
        self.new.bind_layout.assert_not_called()
        self.task.cancelled.clear()
        self.assertIs(self.task.run(self.session), self.new)
        self.click.assert_called_once()
        self.assertEqual(self.click.call_args.args, (957, 384))
        self.new.bind_layout.assert_called_once_with("preset:14", capture=False)

    def test_title_conflict(self):
        self.session.title_probe.return_value = {
            "reliable": True, "candidates": [{"id": "MAIN015", "label": "15"}],
        }
        with self.assertRaisesRegex(LiveError, "未匹配到第 14 关"):
            self.task.run(self.session)
        self.click.assert_called_once()
        self.new.bind_layout.assert_not_called()
