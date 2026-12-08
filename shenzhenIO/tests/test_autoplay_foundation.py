import unittest
from unittest.mock import Mock, patch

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


class EffectTimingTest(unittest.TestCase):
    def verify_move(self, move, *, exact_model=True, predicted=False, automatic=False, confirm_stable_ms=0,
                    initially_unchanged=False):
        before = autoplay.Board((("r3",),) + ((),) * 7, (autoplay.EMPTY,) * 3)
        after = autoplay.Board(((), ("r3",)) + ((),) * 6, (autoplay.EMPTY,) * 3)
        intended = (autoplay.Board((("g1",), ("r3",), ("b1",)) + ((),) * 5, after.free)
                    if automatic else after)
        steady = after if exact_model else before
        clock, sleeps, timing = [0.0], [], {}
        game = Mock()

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        def recognize(*args, **kwargs):
            clock[0] += 0.06
            if initially_unchanged and len(sleeps) == 1:
                return before
            return after

        with (
            patch.object(autoplay.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(autoplay.time, "sleep", side_effect=sleep),
            patch.object(autoplay, "recognize", side_effect=recognize),
            patch.object(autoplay, "win_marker", return_value=None),
            patch.object(autoplay, "model_auto", return_value=steady),
            patch.object(autoplay, "matching_effect", return_value=True),
            patch.object(autoplay, "PREDICTED_VERIFICATION", predicted),
        ):
            observed = autoplay.wait_for_effect(game, before, intended, move, timing=timing,
                                                confirm_stable_ms=confirm_stable_ms)
        self.assertEqual(observed, after)
        return timing, sleeps

    def test_poll_stops_waiting_at_the_stability_boundary_for_exact_drags(self):
        timing, sleeps = self.verify_move(("move", "col0", "col1", 1))
        self.assertEqual(timing["frames"], 3)
        self.assertAlmostEqual(timing["recognition_ms"], 180)
        self.assertAlmostEqual(sleeps[-1], 0.065)
        self.assertGreaterEqual(timing["stable_ms"], 225)

    def test_collect_and_nonexact_drags_use_the_longer_window(self):
        for move, exact in [(("collect", "bai", "free0"), True), (("move", "col0", "col1", 1), False)]:
            with self.subTest(move=move):
                timing, sleeps = self.verify_move(move, exact_model=exact)
                self.assertEqual(timing["frames"], 4)
                self.assertAlmostEqual(timing["recognition_ms"], 240)
                self.assertAlmostEqual(sleeps[-1], 0.08)
                self.assertGreaterEqual(timing["stable_ms"], 400)

    def test_predicted_verification_confirms_on_the_first_exact_frame(self):
        timing, sleeps = self.verify_move(("move", "col0", "col1", 1), predicted=True, automatic=True)
        self.assertEqual(timing["automatic_cards"], 2)
        self.assertEqual(timing["frames"], 1)
        self.assertEqual(sleeps, [0.52])
        self.assertAlmostEqual(timing["full_match_ms"], 580)

    def test_positive_stability_rechecks_the_exact_board_after_the_requested_delay(self):
        timing, sleeps = self.verify_move(("move", "col0", "col1", 1), predicted=True, confirm_stable_ms=35)
        self.assertEqual(timing["frames"], 2)
        self.assertAlmostEqual(sleeps[0], 0.09)
        self.assertAlmostEqual(sleeps[1], 0.035)

    def test_predicted_verification_polls_partial_matches_until_stable(self):
        timing, sleeps = self.verify_move(("move", "col0", "col1", 1), predicted=True, exact_model=False)
        self.assertEqual(timing["frames"], 4)
        self.assertAlmostEqual(sleeps[0], 0.09)
        self.assertGreaterEqual(timing["stable_ms"], 400)

    def test_collect_adds_one_animation_unit_to_the_shared_timer(self):
        timing, sleeps = self.verify_move(("collect", "bai", "free0"), predicted=True, automatic=True)
        self.assertEqual(timing["automatic_cards"], 2)
        self.assertAlmostEqual(sleeps[0], 0.78)
        self.assertAlmostEqual(sleeps[1], 0.10)
        self.assertEqual(timing["frames"], 2)
        self.assertEqual(timing["collect_recheck_ms"], 100)

    def test_collect_does_not_add_a_recheck_when_first_probe_is_too_early(self):
        timing, sleeps = self.verify_move(("collect", "bai", "free0"), predicted=True, initially_unchanged=True)
        self.assertEqual(sleeps, [0.26, 0.10])
        self.assertEqual(timing["frames"], 2)
        self.assertNotIn("collect_recheck_ms", timing)

    def test_missed_collection_exits_after_continuously_seeing_the_original_board(self):
        before = autoplay.Board((("bai",),) * 4 + ((),) * 4, (autoplay.EMPTY, autoplay.USED, autoplay.USED))
        move = ("collect", "bai", "free0")
        intended = autoplay.planned_effect(before, move)
        now = [0.0]
        with (
            patch.object(autoplay.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(autoplay.time, "sleep", side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)),
            patch.object(autoplay, "recognize", return_value=before),
            self.assertRaisesRegex(autoplay.InputInterrupted, "the board did not change"),
        ):
            autoplay.wait_for_effect(Mock(), before, intended, move)
        self.assertGreaterEqual(now[0], 1.06)
        self.assertLess(now[0], 1.17)

    def test_gesture_measures_gap_at_the_mouse_events(self):
        game = autoplay.ForegroundGame.__new__(autoplay.ForegroundGame)
        game.require_foreground = Mock()
        game.last_release_at = None
        game.min_release_gap_ms = 0
        game.stop = None
        now = [0.0]
        point_times, button_times = [], []
        game.point = lambda position: point_times.append((position, now[0]))

        def sleep(seconds):
            now[0] += seconds

        with (
            patch.object(autoplay.time, "perf_counter", side_effect=lambda: now[0]),
            patch.object(autoplay.time, "sleep", side_effect=sleep),
            patch.object(autoplay.win32api, "mouse_event", side_effect=lambda event, *_: button_times.append((event, now[0]))),
        ):
            self.assertIsNone(game.gesture((10, 20), (30, 40)))
            self.assertEqual([position for position, _ in point_times], [(10, 20), (30, 40)])
            self.assertEqual([event for event, _ in button_times],
                             [autoplay.win32con.MOUSEEVENTF_LEFTDOWN, autoplay.win32con.MOUSEEVENTF_LEFTUP])
            self.assertAlmostEqual(button_times[0][1] - point_times[0][1], 0.017)
            now[0] += 0.12
            self.assertAlmostEqual(game.gesture((30, 40), (50, 60)), 137)
            now[0] += 0.15
            self.assertAlmostEqual(game.gesture((50, 60), (50, 60)), 185)
            game.min_release_gap_ms = 215
            now[0] += 0.12
            self.assertAlmostEqual(game.gesture((50, 60), (50, 60)), 215)
            now[0] += 0.12
            self.assertAlmostEqual(game.gesture((50, 60), (70, 80)), 215)
            now[0] += 0.25
            self.assertAlmostEqual(game.gesture((70, 80), (90, 100)), 267)


if __name__ == "__main__":
    unittest.main()
