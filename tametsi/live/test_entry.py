"""阶段 11 回归：统一的实机执行入口（CLI step/session/run 与 GUI 共用）。

覆盖三件事：

- :func:`tametsi.live.binding.bind_live_backend` 的绑定身份：标题冲突不建立身份、
  标题不可读时记录已翻格数字、首帧待复核时不拿它当基线；
- CLI ``session`` / ``run`` 在绑定冲突时返回 3，且没有控制器、零点击；
- CLI ``step --execute`` 的点击前新帧身份核对：冲突时在按下前停下。
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

from tametsi.live import cli
from tametsi.live.binding import bind_live_backend
from tametsi.live.calibration import Calibration
from tametsi.live.identity import LevelIdentity
from tametsi.live.report import AnalysisResult
from tametsi.live.step import PreflightCheck
from tametsi.live.window import CanvasGeometry, WindowInfo

from .test_identity import (
    FRAME_SIZE,
    TEST_TIMING,
    IdentityBackend,
    _calibration,
    _puzzle,
    _snapshot,
    _title,
)

INFO = WindowInfo(
    hwnd=4242,
    pid=99,
    title="Tametsi",
    class_name="SunAwtFrame",
    window_rect=(0, 0, FRAME_SIZE[0], FRAME_SIZE[1]),
    client_size=FRAME_SIZE,
    client_origin=(100, 100),
)

#: 阶段 13：``execute_step`` 按画布抓帧，测试里给一条固定的画布几何。
GEOMETRY = CanvasGeometry(
    hwnd=INFO.hwnd,
    client_origin=INFO.client_origin,
    client_size=INFO.client_size,
    canvas_size=FRAME_SIZE,
    canvas_offset=(0, 0),
    screen_bounds=(0, 0, 3840, 2160),
    dpi=96,
)


def _canvas_frames(*frames):
    """按顺序返回 ``(画面, 画布几何)``，替代真实的 ``capture_canvas``。"""
    pending = list(frames)

    def capture(*_args, **_kwargs):
        return pending.pop(0), GEOMETRY

    return capture


def _probe_for(mapping: dict[int, dict]):
    """按帧首像素决定标题探针结果，模拟“同一几何、不同标题”。"""

    def probe(frame) -> dict:
        marker = int(frame[0, 0, 0])
        return mapping.get(marker, {"reliable": False, "candidates": []})

    return probe


class BindEntryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def _frame(self, marker: int) -> np.ndarray:
        frame = np.zeros((FRAME_SIZE[1], FRAME_SIZE[0], 3), dtype=np.uint8)
        frame[0, 0, 0] = marker
        return frame

    def test_title_conflict_stops_before_any_input(self) -> None:
        snapshot = _snapshot(self.puzzle, self.calibration)
        snapshot.frame[0, 0, 0] = 7
        backend = IdentityBackend([snapshot])
        _, binding = bind_live_backend(
            self.puzzle,
            INFO,
            self.calibration,
            title_probe=_probe_for({7: _title("OTHER1", "Other")}),
            backend=backend,
        )
        self.assertFalse(binding["ok"])
        self.assertEqual(binding["code"], "title-conflict")
        self.assertIsNone(binding["identity"])
        self.assertIsNone(backend.identity)
        self.assertEqual(backend.clicks, 0)

    def test_unreadable_title_records_opened_digits(self) -> None:
        snapshot = _snapshot(self.puzzle, self.calibration, opened={"a": 2})
        snapshot.frame[0, 0, 0] = 3
        backend = IdentityBackend([snapshot])
        _, binding = bind_live_backend(
            self.puzzle,
            INFO,
            self.calibration,
            title_probe=_probe_for({}),
            backend=backend,
        )
        self.assertTrue(binding["ok"])
        identity = backend.identity
        self.assertIsInstance(identity, LevelIdentity)
        self.assertEqual(identity.opened_values, {"a": 2})
        self.assertFalse(identity.title_confirmed)
        # 绑定帧直接交给适配器复用。
        self.assertIsNotNone(backend.take_seed())

    def test_untrusted_binding_frame_does_not_become_the_baseline(self) -> None:
        snapshot = _snapshot(self.puzzle, self.calibration, empty=True)
        snapshot.analysis.recognition.status = "needs-review"
        backend = IdentityBackend([snapshot])
        _, binding = bind_live_backend(
            self.puzzle,
            INFO,
            self.calibration,
            title_probe=_probe_for({}),
            backend=backend,
        )
        self.assertTrue(binding["ok"])
        self.assertIsNone(backend.identity)
        self.assertIn("暂未建立身份基线", binding["detail"])

    def test_without_title_probe_still_builds_a_structure_baseline(self) -> None:
        # 阶段 12：没有标题层时不能“什么都不核对”就开跑，要用可信帧建立结构基线。
        snapshot = _snapshot(
            self.puzzle, self.calibration, opened={"a": 2}, counts={"total": 1}
        )
        backend = IdentityBackend([snapshot])
        _, binding = bind_live_backend(
            self.puzzle, INFO, self.calibration, title_probe=None, backend=backend
        )
        self.assertTrue(binding["ok"])
        self.assertIsNone(binding["title"])
        identity = backend.identity
        self.assertIsInstance(identity, LevelIdentity)
        self.assertFalse(identity.title_confirmed)
        self.assertEqual(identity.opened_values, {"a": 2})
        self.assertEqual(identity.clue_values, {"total": 1})
        self.assertIsNotNone(backend.take_seed())
        # 之后的边界核对按结构进行：同一帧通过，线索被改写即判结构不符。
        self.assertTrue(identity.check(snapshot)["ok"])
        changed = _snapshot(
            self.puzzle, self.calibration, opened={"a": 2}, counts={"total": 0}
        )
        self.assertEqual(identity.check(changed)["code"], "structure-mismatch")

    def test_without_title_probe_pauses_when_the_frame_is_untrusted(self) -> None:
        snapshot = _snapshot(self.puzzle, self.calibration, empty=True)
        snapshot.analysis.recognition.status = "needs-review"
        backend = IdentityBackend([snapshot])
        _, binding = bind_live_backend(
            self.puzzle, INFO, self.calibration, title_probe=None, backend=backend
        )
        self.assertFalse(binding["ok"])
        self.assertEqual(binding["code"], "identity-unverifiable")
        self.assertIsNone(backend.identity)
        self.assertEqual(backend.clicks, 0)


class CliEntryTests(unittest.TestCase):
    """CLI ``session`` / ``run`` 在绑定冲突时零派发。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.snapshot = _snapshot(self.puzzle, self.calibration)
        self.snapshot.frame[0, 0, 0] = 9

    def _patched(self, binding_ok: bool):
        backend = IdentityBackend([self.snapshot])
        binding = {
            "ok": binding_ok,
            "code": None if binding_ok else "title-conflict",
            "detail": "" if binding_ok else "画面标题更像「Other」",
            "title": _title("OTHER1", "Other"),
            "identity": None,
            "snapshot": self.snapshot,
        }
        return backend, binding

    def test_session_returns_before_creating_a_controller(self) -> None:
        backend, binding = self._patched(False)
        out = tempfile.mkdtemp()
        with mock.patch.object(cli, "_load_puzzle", return_value=self.puzzle), \
                mock.patch.object(cli, "_canvas_frame", return_value=(self.snapshot.frame, FRAME_SIZE)), \
                mock.patch.object(cli, "find_window", return_value=INFO), \
                mock.patch.object(cli, "resolve_calibration", return_value=self.calibration), \
                mock.patch.object(cli, "make_title_probe", return_value=lambda frame: {}), \
                mock.patch.object(cli, "bind_live_backend", return_value=(backend, binding)), \
                redirect_stdout(io.StringIO()):
            code = cli.main(
                [
                    "session",
                    "--puzzle",
                    "synthetic",
                    "--execute",
                    "--out",
                    out,
                ]
            )
        self.assertEqual(code, 3)
        self.assertEqual(backend.clicks, 0)
        self.assertFalse((Path(out) / "session.json").exists())
        self.assertTrue((Path(out) / "binding_frame.png").is_file())

    def test_run_returns_before_any_plan(self) -> None:
        backend, binding = self._patched(False)
        out = tempfile.mkdtemp()
        with mock.patch.object(cli, "_load_puzzle", return_value=self.puzzle), \
                mock.patch.object(cli, "_canvas_frame", return_value=(self.snapshot.frame, FRAME_SIZE)), \
                mock.patch.object(cli, "find_window", return_value=INFO), \
                mock.patch.object(cli, "resolve_calibration", return_value=self.calibration), \
                mock.patch.object(cli, "make_title_probe", return_value=lambda frame: {}), \
                mock.patch.object(cli, "bind_live_backend", return_value=(backend, binding)), \
                mock.patch.object(cli, "run_continuous") as run:
            code = cli.main(
                ["run", "--puzzle", "synthetic", "--execute", "--out", out]
            )
        self.assertEqual(code, 3)
        run.assert_not_called()
        self.assertEqual(backend.clicks, 0)


class StepEntryTests(unittest.TestCase):
    """CLI ``step --execute``：点击前新帧标题冲突时，一次点击都不发。"""

    def setUp(self) -> None:
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)
        self.first = _snapshot(self.puzzle, self.calibration)
        self.first.frame[0, 0, 0] = 1
        self.second = _snapshot(self.puzzle, self.calibration)
        self.second.frame[0, 0, 0] = 2

    def test_conflict_on_the_pre_click_frame_blocks_the_click(self) -> None:
        from tametsi.live import step as step_module

        out = tempfile.mkdtemp()
        calls = {"click": 0}

        def fake_click(*args, **kwargs):
            calls["click"] += 1
            return (args[0], args[1])

        with mock.patch.object(step_module, "capture_canvas", side_effect=_canvas_frames(self.first.frame, self.second.frame)), \
                mock.patch.object(step_module, "find_window", return_value=INFO), \
                mock.patch.object(step_module, "analyze", side_effect=[self.first.analysis, self.second.analysis]), \
                mock.patch.object(step_module, "preflight", return_value=([PreflightCheck("stub", True, "ok")], None, None)), \
                mock.patch.object(step_module, "send_click", side_effect=fake_click):
            report = step_module.execute_step(
                self.puzzle,
                info=INFO,
                calibration=self.calibration,
                execute=True,
                time_limit=2.0,
                out_dir=out,
                title_probe=_probe_for({2: _title("OTHER1", "Other")}),
            )
        self.assertEqual(report.stop, "title-conflict")
        self.assertFalse(report.executed)
        self.assertEqual(calls["click"], 0)
        self.assertIsNotNone(report.snapshot_after)
        saved = json.loads((Path(out) / "step.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["stop"], "title-conflict")
        self.assertFalse(saved["executed"])

    def test_digit_conflict_on_the_pre_click_frame_blocks_the_click(self) -> None:
        from tametsi.live import step as step_module

        out = tempfile.mkdtemp()
        first = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        first.frame[0, 0, 0] = 1
        second = _snapshot(self.puzzle, self.calibration, opened={"a": 1})
        second.frame[0, 0, 0] = 2
        with mock.patch.object(step_module, "capture_canvas", side_effect=_canvas_frames(first.frame, second.frame)), \
                mock.patch.object(step_module, "find_window", return_value=INFO), \
                mock.patch.object(step_module, "analyze", side_effect=[first.analysis, second.analysis]), \
                mock.patch.object(step_module, "preflight", return_value=([PreflightCheck("stub", True, "ok")], None, None)), \
                mock.patch.object(step_module, "send_click") as click:
            report = step_module.execute_step(
                self.puzzle,
                info=INFO,
                calibration=self.calibration,
                execute=True,
                time_limit=2.0,
                out_dir=out,
                title_probe=_probe_for({}),
            )
        self.assertEqual(report.stop, "tile-conflict")
        self.assertFalse(report.executed)
        click.assert_not_called()

    def test_back_to_menu_on_the_pre_click_frame_blocks_the_click(self) -> None:
        from tametsi.live import step as step_module

        out = tempfile.mkdtemp()
        empty = _snapshot(self.puzzle, self.calibration, empty=True)
        empty.frame[0, 0, 0] = 2
        with mock.patch.object(step_module, "capture_canvas", side_effect=_canvas_frames(self.first.frame, empty.frame)), \
                mock.patch.object(step_module, "find_window", return_value=INFO), \
                mock.patch.object(step_module, "analyze", side_effect=[self.first.analysis, empty.analysis]), \
                mock.patch.object(step_module, "preflight", return_value=([PreflightCheck("stub", True, "ok")], None, None)), \
                mock.patch.object(step_module, "send_click") as click:
            report = step_module.execute_step(
                self.puzzle,
                info=INFO,
                calibration=self.calibration,
                execute=True,
                time_limit=2.0,
                out_dir=out,
                title_probe=_probe_for({}),
            )
        self.assertEqual(report.stop, "left-board")
        self.assertFalse(report.executed)
        click.assert_not_called()

    def test_same_level_proceeds_past_the_identity_check(self) -> None:
        from tametsi.live import step as step_module

        out = tempfile.mkdtemp()
        feedback = step_module.Feedback(
            "timeout", 1, None, None, "模拟：身份核对后停在反馈阶段", 0.0
        )
        frames = [
            self.first.frame,
            self.second.frame,
            self.second.frame,
        ]
        analyses = [self.first.analysis, self.second.analysis, self.second.analysis]

        with mock.patch.object(step_module, "capture_canvas", side_effect=_canvas_frames(*frames)), \
                mock.patch.object(step_module, "find_window", return_value=INFO), \
                mock.patch.object(step_module, "analyze", side_effect=analyses), \
                mock.patch.object(step_module, "preflight", return_value=([PreflightCheck("stub", True, "ok")], None, None)), \
                mock.patch.object(step_module, "send_click", return_value=(10, 10)) as click, \
                mock.patch.object(step_module, "await_feedback", return_value=feedback):
            report = step_module.execute_step(
                self.puzzle,
                info=INFO,
                calibration=self.calibration,
                execute=True,
                time_limit=2.0,
                out_dir=out,
                title_probe=_probe_for({2: _title("synthetic", "Synthetic")}),
            )
        self.assertTrue(report.executed)
        click.assert_called_once()
        self.assertNotEqual(report.stop, "tile-conflict")

    def test_step_presses_only_after_the_canvas_target_guard_passes(self) -> None:
        """阶段 14：CLI 单步也把 guard 交给 ``send_click``，按下前再核对一次。"""
        from tametsi.live import step as step_module
        from tametsi.live.window import PressTargetError

        out = tempfile.mkdtemp()
        feedback = step_module.Feedback("timeout", 1, None, None, "模拟：守卫放行后超时", 0.0)
        calls: dict = {}

        def fake_click(x, y, *, button, hold, settle, guard=None):
            calls["guard"] = guard
            guard()
            return (int(x), int(y))

        with mock.patch.object(
            step_module, "capture_canvas", side_effect=_canvas_frames(self.first.frame, self.second.frame, self.second.frame)
        ), mock.patch.object(step_module, "find_window", return_value=INFO), \
                mock.patch.object(step_module, "analyze", side_effect=[self.first.analysis, self.second.analysis, self.second.analysis]), \
                mock.patch.object(step_module, "preflight", return_value=([PreflightCheck("stub", True, "ok")], None, None)), \
                mock.patch.object(step_module, "send_click", side_effect=fake_click), \
                mock.patch.object(
                    step_module,
                    "require_press_target",
                    return_value={"ok": True, "drift": [0.0, 0.0]},
                ) as target, \
                mock.patch.object(step_module, "await_feedback", return_value=feedback):
            report = step_module.execute_step(
                self.puzzle,
                info=INFO,
                calibration=self.calibration,
                execute=True,
                time_limit=2.0,
                out_dir=out,
                title_probe=_probe_for({}),
            )
        self.assertTrue(report.executed)
        self.assertIsNotNone(calls["guard"])
        self.assertEqual(target.call_args.kwargs["expect_canvas"], report.plan.client_point)
        self.assertEqual(report.verification["press_target"]["drift"], [0.0, 0.0])

    def test_step_stops_when_the_window_moved_after_preflight(self) -> None:
        """预检后窗口又移动：旧屏幕点即使仍在同一 HWND 内也不按下。"""
        from tametsi.live import step as step_module
        from tametsi.live.window import PressTargetError

        out = tempfile.mkdtemp()
        events: list[int] = []

        def fake_click(x, y, *, button, hold, settle, guard=None):
            guard()
            events.append(1)
            return (int(x), int(y))

        with mock.patch.object(
            step_module, "capture_canvas", side_effect=_canvas_frames(self.first.frame, self.second.frame, self.second.frame)
        ), mock.patch.object(step_module, "find_window", return_value=INFO), \
                mock.patch.object(step_module, "analyze", side_effect=[self.first.analysis, self.second.analysis, self.second.analysis]), \
                mock.patch.object(step_module, "preflight", return_value=([PreflightCheck("stub", True, "ok")], None, None)), \
                mock.patch.object(step_module, "send_click", side_effect=fake_click), \
                mock.patch.object(
                    step_module,
                    "require_press_target",
                    side_effect=PressTargetError(
                        "window-changed",
                        "落点已偏离计划目标",
                        {"ok": False, "client_point": [448.0, 300.0]},
                    ),
                ):
            report = step_module.execute_step(
                self.puzzle,
                info=INFO,
                calibration=self.calibration,
                execute=True,
                time_limit=2.0,
                out_dir=out,
                title_probe=_probe_for({}),
            )
        self.assertFalse(report.executed)
        self.assertEqual(report.stop, "window-changed")
        self.assertIn("偏离计划目标", report.stop_detail)
        self.assertEqual(events, [])
        self.assertEqual(report.verification["press_target"]["client_point"], [448.0, 300.0])

    def test_step_without_title_probe_builds_a_structure_baseline(self) -> None:
        """阶段 13：``step --execute`` 没有标题探针时与 run/session 共用结构核对。"""
        from tametsi.live import step as step_module

        out = tempfile.mkdtemp()
        first = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        second = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        feedback = step_module.Feedback(
            "timeout", 1, None, None, "模拟：结构核对后停在反馈阶段", 0.0
        )
        with mock.patch.object(
            step_module, "capture_canvas", side_effect=_canvas_frames(first.frame, second.frame, second.frame)
        ), mock.patch.object(step_module, "find_window", return_value=INFO), \
                mock.patch.object(step_module, "analyze", side_effect=[first.analysis, second.analysis, second.analysis]), \
                mock.patch.object(step_module, "preflight", return_value=([PreflightCheck("stub", True, "ok")], None, None)), \
                mock.patch.object(step_module, "send_click", return_value=(10, 10)), \
                mock.patch.object(step_module, "await_feedback", return_value=feedback):
            report = step_module.execute_step(
                self.puzzle,
                info=INFO,
                calibration=self.calibration,
                execute=True,
                time_limit=2.0,
                out_dir=out,
                title_probe=None,
            )
        self.assertIsNotNone(report.identity)
        self.assertTrue(report.identity["ok"])
        self.assertIn("结构核对", report.identity["detail"])
        self.assertIsNone(report.binding)
        self.assertTrue(report.executed)
        self.assertEqual(report.stop, "timeout")
        self.assertNotEqual(report.stop, "identity-unverifiable")

    def test_step_without_title_probe_pauses_when_frame_has_no_structure(self) -> None:
        """没有标题、这一帧也没有线索/已翻格时无法核对身份：不发送任何输入。"""
        from tametsi.live import step as step_module

        out = tempfile.mkdtemp()
        empty = _snapshot(self.puzzle, self.calibration, empty=True)
        with mock.patch.object(step_module, "capture_canvas", side_effect=_canvas_frames(empty.frame)), \
                mock.patch.object(step_module, "find_window", return_value=INFO), \
                mock.patch.object(step_module, "analyze", side_effect=[empty.analysis]), \
                mock.patch.object(step_module, "send_click") as click:
            report = step_module.execute_step(
                self.puzzle,
                info=INFO,
                calibration=self.calibration,
                execute=True,
                time_limit=2.0,
                out_dir=out,
                title_probe=None,
            )
        self.assertEqual(report.stop, "identity-unverifiable")
        self.assertFalse(report.executed)
        click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
