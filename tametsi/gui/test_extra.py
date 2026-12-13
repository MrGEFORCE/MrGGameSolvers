"""阶段 4A：Extra 导航纯函数、跨会话索引与逐候选试绑（离屏、零真实输入）。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ..live.test_run import _puzzle
from . import advance
from .advance import (
    COLS,
    EXTRA_COUNT,
    ROWS,
    AdvanceState,
    ExtraAdvance,
    candidate_problem,
    extra_cell,
    extra_index,
    extra_point,
    level_kind,
    next_route,
)
from .live import LiveError, LiveOptions


def _window(hwnd=11, pid=22):
    return SimpleNamespace(hwnd=hwnd, pid=pid, client_size=(1024, 768))


def _session(puzzle_id="MAIN099", *, hwnd=11, pid=22):
    return SimpleNamespace(
        options=LiveOptions(),
        bound=True,
        window=_window(hwnd, pid),
        puzzle=SimpleNamespace(id=puzzle_id, title=puzzle_id),
        backend=SimpleNamespace(canvas_size=(1024, 768), canvas_offset=(0, 0)),
        game_dir=None,
        title_probe=None,
    )


def _candidate(index: int, score: float) -> dict:
    return {
        "id": f"E{index}",
        "title": f"Extra {index}",
        "kind": "extra",
        "spec": f"extra:E{index}",
        "label": f"额外 E{index}",
        "score": score,
    }


def _entry(index: int):
    return SimpleNamespace(
        id=f"E{index}", title=f"Extra {index}", kind="extra",
        spec=f"extra:E{index}", label=f"额外 E{index}",
    )


def _ok_event() -> dict:
    return {
        "verification": {"ok": True, "checks": [], "title": {"reliable": False}},
        "identity": {"clue_values": 3, "opened_ids": 0},
    }


class _Scorer:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def __call__(self, frame):
        self.calls += 1
        return self.results[min(self.calls - 1, len(self.results) - 1)]


class _FakeSession:
    """替代 LiveSession：只记录构造、给出绑定事件，不碰窗口。"""

    events: dict = {}
    bound_calls: list = []

    def __init__(self, options):
        self.options = options
        self.connected = False
        self.bound = False
        self.puzzle = None
        self.window = None
        self.game_dir = None
        self.frame_image = None
        self.canvas_geometry = None
        self.title_probe = None
        self.binding = None

    def bind_layout(self, spec, *, capture=True, frame=None, save_calibration=True):
        type(self).bound_calls.append((spec, capture, frame, save_calibration))
        value = type(self).events.get(spec, LiveError("结构不符"))
        if isinstance(value, Exception):
            raise value
        self.bound = True
        self.binding = value
        self.puzzle = SimpleNamespace(
            id=spec.split(":")[-1], title=spec.split(":")[-1]
        )
        return value


class NavigationTests(unittest.TestCase):
    def test_grid_is_ten_by_six_row_major(self) -> None:
        self.assertEqual((ROWS, COLS, EXTRA_COUNT), (10, 6, 60))
        self.assertEqual(extra_cell(0), (0, 0))
        self.assertEqual(extra_cell(5), (0, 5))
        self.assertEqual(extra_cell(6), (1, 0))
        self.assertEqual(extra_cell(59), (9, 5))
        self.assertEqual([extra_cell(i)[0] for i in range(60)], [i // 6 for i in range(60)])
        self.assertEqual([extra_cell(i)[1] for i in range(60)], [i % 6 for i in range(60)])
        for bad in (-1, 60, 1.5):
            with self.assertRaises(ValueError):
                extra_cell(bad)  # type: ignore[arg-type]

    def test_canvas_points_and_inverse_cover_all_sixty_cells(self) -> None:
        expected = {
            0: (644, 166),
            5: (862, 166),
            6: (644, 209),
            59: (862, 559),
        }
        for index, point in expected.items():
            self.assertEqual(extra_point(index), point)
        for index in range(EXTRA_COUNT):
            x, y = extra_point(index)
            self.assertEqual(extra_index(x, y), index)
            # 允许 1px 舍入抖动仍落在同一格。
            self.assertEqual(extra_index(x + 1, y - 1), index)
        self.assertIsNone(extra_index(-1000, 0))
        self.assertIsNone(extra_index(1000, 0))
        self.assertIsNone(extra_index(0, 1000))
        self.assertIsNone(extra_index(extra_point(59)[0] + 100, extra_point(59)[1] + 100))

    def test_route_never_adds_one_after_main_100(self) -> None:
        self.assertEqual(next_route("MAIN001"), ("main", 2))
        self.assertEqual(next_route("MAIN099"), ("main", 100))
        self.assertEqual(next_route("MAIN100"), ("extra", 0))
        # 即使调用方误把 idx=59 传进来，MAIN100 也只能去 0。
        self.assertEqual(next_route("MAIN100", 59), ("extra", 0))
        self.assertEqual(next_route("X1", 5), ("extra", 6))
        self.assertEqual(next_route("X1", 6), ("extra", 7))
        self.assertIsNone(next_route("X1", 59))
        self.assertIsNone(next_route("X1", None))
        self.assertEqual(level_kind("MAIN100"), "main")
        self.assertEqual(level_kind("X1GIRIH"), "extra")

    def test_state_walks_from_main_99_to_extra_59_exactly_once(self) -> None:
        state = AdvanceState()
        session = _session("MAIN099")
        state.attach(session)
        targets: list[tuple[str, int | None]] = []
        guard = 0
        while True:
            route = state.plan(session)
            if route is None:
                break
            targets.append(route)
            state.begin(route)
            if route[0] == "main":
                session = _session(f"MAIN{route[1]:03d}")
            else:
                session = _session(f"EXTRA{route[1]}")
            state.commit(session)
            guard += 1
            self.assertLess(guard, 70)
        # 99 → 100 一次，然后 Extra 0…59 共 60 次；没有 101，也没有 60。
        self.assertEqual(targets[0], ("main", 100))
        self.assertEqual(targets[1], ("extra", 0))
        self.assertEqual([item[1] for item in targets[1:]], list(range(60)))
        self.assertEqual(len(targets), 61)
        self.assertEqual(state.current_idx, 59)
        self.assertIsNone(state.pending_idx)

    def test_committing_the_same_target_twice_does_not_increment_twice(self) -> None:
        state = AdvanceState()
        session = _session("EXTRA4")
        state.attach(session, index=4)
        route = state.plan(session)
        self.assertEqual(route, ("extra", 5))
        state.begin(route)
        state.commit(_session("EXTRA5"))
        self.assertEqual(state.current_idx, 5)
        # 重试/重复提交同一个目标不会把 5 加成 6。
        state.begin(("extra", 5))
        state.commit(_session("EXTRA5"))
        self.assertEqual(state.current_idx, 5)

    def test_reset_and_window_change_invalidate_the_index(self) -> None:
        state = AdvanceState()
        state.attach(_session("EXTRA9"), index=9)
        self.assertTrue(state.matches(_session("EXTRA9")))
        self.assertFalse(state.matches(_session("EXTRA9", hwnd=99)))
        self.assertIsNone(state.plan(_session("EXTRA9", hwnd=99)))
        state.reset()
        self.assertIsNone(state.plan(_session("EXTRA9")))

    def test_candidate_problem_rejects_reliable_title_conflicts(self) -> None:
        self.assertIsNone(candidate_problem(_ok_event()))
        conflict = _ok_event()
        conflict["verification"]["title"] = {
            "reliable": True, "match": False, "top_id": "OTHER", "top_label": "别的"
        }
        self.assertIn("可靠标题", candidate_problem(conflict) or "")
        no_structure = _ok_event()
        no_structure["identity"] = {"clue_values": 0, "opened_ids": 0}
        self.assertIn("结构", candidate_problem(no_structure) or "")
        broken = _ok_event()
        broken["verification"] = {"ok": False, "checks": ["线索位置不符"]}
        self.assertIn("线索位置不符", candidate_problem(broken) or "")


class ExtraAdvanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original_session = _session("MAIN100")
        self.geometry = SimpleNamespace(
            point=lambda x, y: (round(x) + 100, round(y) + 50)
        )
        self.window = _window()
        self.frame = object()
        self.clicks: list[tuple[int, int]] = []
        self.scorer: _Scorer | None = None
        self.catalog = SimpleNamespace(entries=[_entry(i) for i in range(10)])

        for name, value in (("RETURN_WAIT", 0.0), ("SELECT_WAIT", 0.0),
                            ("TITLE_INTERVAL", 0.0)):
            patcher = patch.object(advance, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self._patch("find_window", side_effect=lambda hwnd=None: self.window)
        self._patch("foreground_hwnd", return_value=self.window.hwnd)
        self._patch("capture_canvas",
                    side_effect=lambda *a, **k: (self.frame, self.geometry))
        self._patch("require_press_target")
        self._patch("send_click", side_effect=self._send_click)
        self._victory = [True, False, False, False, False, False, False, False,
                         False, False, False, False]
        self._patch("victory_visible", side_effect=self._victory_visible)
        _FakeSession.events = {}
        _FakeSession.bound_calls = []
        self._patch("LiveSession", _FakeSession)

    def _patch(self, target, new=None, **kwargs):
        patcher = (
            patch.object(advance, target, new) if new is not None
            else patch.object(advance, target, **kwargs)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return patcher

    def _victory_visible(self, frame):
        return self._victory.pop(0) if self._victory else False

    def _send_click(self, x, y, *, guard=None):
        if guard is not None:
            guard()
        # 选关页不做视觉判断：两次点击发生时都还没跑标题识别。
        if self.scorer is not None:
            self.assertLessEqual(self.scorer.calls, 0)
        self.clicks.append((int(x), int(y)))

    def _task(self, target=7, **kwargs):
        task = ExtraAdvance(target, source_id=self.original_session.puzzle.id, **kwargs)
        return task

    def _run(self, task, scorer, *, victory=None, notify=None):
        self.scorer = scorer
        self._victory = list(victory if victory is not None else [False] * 20)
        return task.run(self.original_session, catalog=self.catalog, scorer=scorer,
                        notify=notify)

    def test_full_flow_presses_return_then_target_and_binds(self) -> None:
        scorer = _Scorer([{"reliable": True, "candidates": [_candidate(1, 0.9)]}])
        _FakeSession.events = {"extra:E1": _ok_event()}
        task = self._task(7)
        messages: list[str] = []
        result = self._run(task, scorer, victory=[True], notify=messages.append)
        # 返回点 (20,20) 与 idx=7 的格子中心 (687,209)，都经几何换到屏幕（+100,+50）。
        self.assertEqual(self.clicks, [(120, 70), (787, 259)])
        self.assertEqual(result.puzzle.id, "E1")
        # 界面能依次看到返回、选中、读标题、试绑四个阶段。
        joined = " | ".join(messages)
        for text in ("返回选关页", "选中第 2 行第 2 列", "读取棋盘标题", "试绑候选"):
            self.assertIn(text, joined)
        self.assertEqual(task.phase, "bound")
        self.assertTrue(task.return_sent and task.select_sent)
        self.assertEqual(task.attempts, 1)
        # 试绑必须用同一张冻结帧、只读标定。
        spec, capture, frame, save = _FakeSession.bound_calls[0]
        self.assertEqual(spec, "extra:E1")
        self.assertFalse(capture)
        self.assertIs(frame, self.frame)
        self.assertFalse(save)

    def test_starting_at_row_one_last_cell_continues_to_row_two_first_cell(self) -> None:
        state = AdvanceState()
        session = _session("EXTRA5")
        state.attach(session, index=5)
        self.assertEqual(state.plan(session), ("extra", 6))
        self.assertEqual(extra_cell(6), (1, 0))
        scorer = _Scorer([{"reliable": True, "candidates": [_candidate(6, 0.8)]}])
        _FakeSession.events = {"extra:E6": _ok_event()}
        task = self._task(6)
        result = self._run(task, scorer, victory=[True])
        self.assertEqual(result.puzzle.id, "E6")
        # 返回一次，然后只点击第 2 行第 1 列（idx=6），不会把第 1 行最后一格再点一遍。
        self.assertEqual(self.clicks, [(120, 70), (100 + 644, 50 + 209)])

    def test_confirmed_board_returns_without_arrow_at_row_end(self) -> None:
        from ..live.test_run import _victory_frame, _calibration
        self.frame = _victory_frame(button=False)
        self.original_session = _session("X500TMI3")
        self.original_session.puzzle = _puzzle()
        self.original_session.calibration = _calibration(self.original_session.puzzle)
        _FakeSession.events = {"extra:E6": _ok_event()}
        scorer = _Scorer([{"reliable": True, "candidates": [_candidate(6, 0.9)]}])
        task = self._task(6, board_confirmed=True)
        result = self._run(task, scorer, victory=[False])
        self.assertEqual(result.puzzle.id, "E6")
        self.assertEqual(self.clicks, [(120, 70), (744, 259)])

    def test_first_candidate_failure_falls_through_to_the_next(self) -> None:
        scorer = _Scorer([{
            "reliable": True,
            "candidates": [_candidate(1, 0.9), _candidate(2, 0.5)],
        }])
        _FakeSession.events = {
            "extra:E1": LiveError("标定失败"),
            "extra:E2": _ok_event(),
        }
        result = self._run(self._task(phase="title", return_sent=True, select_sent=True), scorer)
        self.assertEqual(result.puzzle.id, "E2")
        self.assertEqual(len(_FakeSession.bound_calls), 2)

    def test_fifth_candidate_can_succeed(self) -> None:
        cands = [_candidate(i, 0.9 - i * 0.02) for i in range(5)]
        scorer = _Scorer([{"reliable": True, "candidates": cands}])
        _FakeSession.events = {
            **{f"extra:E{i}": LiveError("结构不符") for i in range(4)},
            "extra:E4": _ok_event(),
        }
        result = self._run(self._task(phase="title", return_sent=True, select_sent=True), scorer)
        self.assertEqual(result.puzzle.id, "E4")
        self.assertEqual(len(_FakeSession.bound_calls), 5)

    def test_full_catalog_fallback_requires_unique_structure(self) -> None:
        self.catalog.entries = [_entry(i) for i in range(60)]
        scorer = _Scorer([{"reliable": False, "candidates": [_candidate(1, 0.38)]}])
        _FakeSession.events = {"extra:E55": _ok_event()}
        task = self._task(phase="title", return_sent=True, select_sent=True)
        self.assertEqual(self._run(task, scorer).puzzle.id, "E55")
        self.assertEqual(task.attempts, 60)
        self.assertEqual(len({call[0] for call in _FakeSession.bound_calls}), 60)
        _FakeSession.events["extra:E59"] = _ok_event()
        with self.assertRaisesRegex(LiveError, "结构相近"):
            self._run(self._task(phase="title", return_sent=True, select_sent=True), scorer)

    def test_two_close_candidates_are_reported_as_ambiguous(self) -> None:
        scorer = _Scorer([{
            "reliable": True,
            "candidates": [_candidate(1, 0.9), _candidate(2, 0.88)],
        }])
        _FakeSession.events = {"extra:E1": _ok_event(), "extra:E2": _ok_event()}
        with self.assertRaises(LiveError) as ctx:
            self._run(self._task(phase="title", return_sent=True, select_sent=True), scorer)
        self.assertIn("结构相近", str(ctx.exception))

    def test_all_candidates_failing_stops_with_diagnostics(self) -> None:
        scorer = _Scorer([{
            "reliable": True,
            "candidates": [_candidate(1, 0.9), _candidate(2, 0.8)],
        }])
        _FakeSession.events = {
            "extra:E1": LiveError("标定失败"),
            "extra:E2": {"verification": {"ok": False, "checks": ["线索不符"]},
                         "identity": {}},
        }
        with self.assertRaises(LiveError) as ctx:
            self._run(self._task(phase="title", return_sent=True, select_sent=True), scorer)
        self.assertIn("所有额外关候选", str(ctx.exception))

    def test_blank_frames_are_retried_before_binding(self) -> None:
        scorer = _Scorer([
            {"reliable": False, "reason_code": "no-text", "candidates": []},
            {"reliable": False, "reason_code": "ambiguous", "candidates": []},
            {"reliable": False, "candidates": [_candidate(3, 0.35)]},
        ])
        _FakeSession.events = {"extra:E3": _ok_event()}
        result = self._run(self._task(phase="title", return_sent=True, select_sent=True), scorer)
        self.assertEqual(result.puzzle.id, "E3")
        # 前两帧没有候选；第三帧有候选但还要再取一帧确认稳定排名。
        self.assertEqual(scorer.calls, 4)

    def test_low_confidence_title_can_bind_when_structure_is_unique(self) -> None:
        scorer = _Scorer([{
            "reliable": False,
            "candidates": [_candidate(4, 0.35)],
        }])
        _FakeSession.events = {"extra:E4": _ok_event()}
        result = self._run(self._task(phase="title", return_sent=True, select_sent=True), scorer)
        self.assertEqual(result.puzzle.id, "E4")

    def test_cancel_after_return_click_resumes_only_the_select_click(self) -> None:
        task = self._task(7)
        scorer = _Scorer([{"reliable": True, "candidates": [_candidate(1, 0.9)]}])
        _FakeSession.events = {"extra:E1": _ok_event()}

        def cancel_after_first(x, y, *, guard=None):
            if guard is not None:
                guard()
            self.clicks.append((int(x), int(y)))
            if len(self.clicks) == 1:
                task.cancelled.set()

        with patch.object(advance, "send_click", side_effect=cancel_after_first):
            self.assertIsNone(task.run(self.original_session, catalog=self.catalog,
                                       scorer=scorer))
        self.assertTrue(task.return_sent)
        self.assertFalse(task.select_sent)
        self.assertEqual(self.clicks, [(120, 70)])

        task.cancelled.clear()
        with patch.object(advance, "send_click", side_effect=self._send_click):
            self.scorer = scorer
            result = task.run(self.original_session, catalog=self.catalog, scorer=scorer)
        self.assertEqual(result.puzzle.id, "E1")
        self.assertEqual(self.clicks, [(120, 70), (787, 259)])
        self.assertEqual(task.phase, "bound")

    def test_cancel_before_any_click_sends_nothing(self) -> None:
        task = self._task(7)
        task.cancelled.set()
        self.assertIsNone(task.run(self.original_session, catalog=self.catalog,
                                   scorer=_Scorer([{"candidates": []}])))
        self.assertEqual(self.clicks, [])
        self.assertFalse(task.started)
        self.assertEqual(task.phase, "victory")

    def test_window_change_stops_without_a_second_click(self) -> None:
        with patch.object(advance, "find_window", side_effect=[
            self.window, SimpleNamespace(hwnd=11, pid=999)
        ]):
            with self.assertRaises(LiveError) as ctx:
                self._run(self._task(7), _Scorer([{"candidates": []}]))
        self.assertIn("窗口", str(ctx.exception))
        self.assertEqual(self.clicks, [])

    def test_lost_foreground_stops_before_any_click(self) -> None:
        with patch.object(advance, "foreground_hwnd", return_value=999):
            with self.assertRaises(LiveError):
                self._run(self._task(7), _Scorer([{"candidates": []}]))
        self.assertEqual(self.clicks, [])

    def test_out_of_range_target_never_clicks(self) -> None:
        task = self._task(60)
        with self.assertRaises(LiveError):
            self._run(task, _Scorer([{"candidates": []}]))
        self.assertEqual(self.clicks, [])


class BindingFrameTests(unittest.TestCase):
    def test_frozen_frame_is_used_without_capture_or_saving_calibration(self) -> None:
        from .live import LiveOptions, LiveSession

        session = LiveSession()
        session.connected = True
        session.options = LiveOptions()
        session.window = SimpleNamespace(
            hwnd=1, pid=2, client_size=(1024, 768),
            to_json=lambda: {"hwnd": 1, "pid": 2},
        )
        session._canvas_size = lambda window: (1024, 768)
        frame = object()
        geometry = SimpleNamespace(canvas_size=(1024, 768), to_json=lambda: {})
        calibration = SimpleNamespace(
            validation={}, client_size=(1024, 768), method="manual"
        )
        puzzle = SimpleNamespace(
            id="E1", title="E", source="extra:E1",
            tiles=[], clue_lines=[], color_groups=[],
        )
        recognition = SimpleNamespace(
            stats={},
            observation=SimpleNamespace(open_clues={}, clue_counts={},
                                        confirmed_mines=()),
            counts={},
        )
        snapshot = SimpleNamespace(analysis=SimpleNamespace(recognition=recognition))
        backend = Mock()
        backend.snapshot_from_frame.return_value = snapshot
        seen = {}

        def verify(target, target_puzzle, target_calibration, *, snapshot=None):
            seen["snapshot"] = snapshot
            return (
                {"ok": True, "checks": [],
                 "title": {"match": True, "reliable": True}, "stats": {}},
                snapshot,
            )

        session._verify_binding = verify
        identity = SimpleNamespace(
            puzzle_id="E1", clue_values={}, opened_ids={}, title_confirmed=True
        )
        level_identity = Mock()
        level_identity.from_snapshot.return_value = identity
        calibration_mock = Mock(return_value=calibration)
        with patch.multiple(
            "tametsi.gui.live",
            resolve_layout=Mock(return_value=puzzle),
            resolve_calibration=calibration_mock,
            LiveBackend=Mock(return_value=backend),
            GlyphStore=Mock(),
            CountCache=Mock(),
            StepController=Mock(),
            LevelIdentity=level_identity,
            capture_canvas=Mock(side_effect=AssertionError("不应抓新图")),
            canvas_geometry=Mock(return_value=geometry),
        ):
            event = session.bind_layout(
                "extra:E1", capture=True, frame=frame, save_calibration=False
            )
        self.assertIs(seen["snapshot"], snapshot)
        backend.snapshot_from_frame.assert_called_once_with(frame, geometry=geometry)
        calibration_mock.assert_called_once()
        self.assertFalse(calibration_mock.call_args.kwargs["save"])
        self.assertEqual(event["level_id"], "E1")
        self.assertEqual(event["identity"]["puzzle_id"], "E1")


class AdvanceAppStateTests(unittest.TestCase):
    def test_puzzle_fixture_is_extra_kind_for_synthetic_runs(self) -> None:
        self.assertEqual(level_kind(_puzzle().id), "extra")


if __name__ == "__main__":
    unittest.main()
