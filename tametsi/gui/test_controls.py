"""离屏检查实机工具栏，不注册全局热键、不向游戏发送输入。"""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from .app import MainWindow
from .live import LiveSession
from ..live.test_run import _puzzle


class ControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = w = MainWindow()
        self.addCleanup(w.deleteLater)
        w.live = s = LiveSession()
        s.connected = True
        s.window = Mock()
        s.controller = Mock(stop_requested=False)
        s.backend = Mock()
        s.puzzle = _puzzle()
        w.runner = Mock()
        w._paint = Mock()
        w._update_screenshot = Mock()
        w._update_actions()

    def test_worker_closes_capture_on_success_and_error(self):
        from .worker import _Job
        from ..live.window import region_grabber

        for fail in (False, True):
            signals = Mock()
            screen = Mock()

            def job():
                region_grabber()._handle()
                if fail:
                    raise RuntimeError("模拟任务失败")

            with patch("tametsi.live.window._mss_screen", return_value=screen):
                _Job("capture", job, signals).run()
            screen.close.assert_called_once_with()
            self.assertEqual(signals.failed.emit.called, fail)

    def test_confirmed_victory_zeroes_only_hud(self):
        w = self.window
        w.scene = Mock(labels={"total": Mock(kind="total"), "color:0": Mock(kind="color"),
                               "line:0": Mock(kind="line")})
        w._finish_victory()
        self.assertEqual(w.scene.hud_counts, {"total": 0, "color:0": 0})
        self.assertFalse(w.auto_running)

    def test_preview_enables_one_step_and_reuses_id(self):
        w = self.window
        s = w.live
        event = dict(type="plan", action_id="act-1", action=dict(kind="reveal", tile_id="a"),
                     observation=dict(open_clues={}, clue_counts={}, confirmed_mines=[]))
        self.assertFalse(w.act_step.isEnabled())
        self.assertFalse(w.act_prev.isVisible())
        with patch("tametsi.gui.live.bring_to_front", return_value=True) as focus, \
                patch("tametsi.gui.live.time.sleep"), patch.object(s, "prepare", return_value=event) as prepare:
            w.act_prepare.trigger()
            token, job = w.runner.submit.call_args.args
            w._on_job_done(token, job())
            # 手动单步预览同时请求本轮来源记录（阶段 2C）。
            prepare.assert_called_once_with(limit=1, explain=True)
            self.assertTrue(w.act_step.isEnabled())
            s.controller.execute.assert_not_called()
            with patch.object(s, "execute") as execute:
                w.act_step.trigger()
                self.assertFalse(w.act_step.isEnabled())
                w.runner.submit.call_args.args[1]()
                execute.assert_called_once_with("act-1")
            self.assertEqual(focus.call_count, 2)

    def test_extra_f9_asks_position_and_runs_continuously(self):
        w = self.window
        w._ask_extra_index = Mock(return_value=None)
        w.act_continuous.trigger()
        self.assertFalse(w.auto_running)
        w.live.controller.request_stop.assert_not_called()

        w._ask_extra_index = Mock(return_value=7)
        with patch.object(w.live, "resume"), patch.object(w.live, "begin_perf"):
            w.act_continuous.trigger()
        self.assertTrue(w.auto_running)
        # 额外关也连续推进；索引由跨会话状态持有，停止后恢复沿用。
        self.assertTrue(w._continuous)
        self.assertEqual(w._advance_state.current_idx, 7)
        self.assertTrue(w._advance_state.matches(w.live))
        w.act_continuous.trigger()
        self.assertFalse(w.auto_running)
        self.assertEqual(w._advance_state.current_idx, 7)
        w.live.controller.request_stop.assert_called_once()

    def test_extra_second_row_first_cell_continues_from_stored_index(self):
        w = self.window
        # 直接绑定第 2 行第 1 列（idx=6），胜利后应进入 idx=7，而不是重新询问。
        w._ask_extra_index = Mock(return_value=6)
        with patch.object(w.live, "resume"), patch.object(w.live, "begin_perf"):
            w.act_continuous.trigger()
        self.assertEqual(w._advance_state.current_idx, 6)
        task = w._advance_state.plan(w.live)
        self.assertEqual(task, ("extra", 7))
        w._ask_extra_index.assert_called_once()

    def test_main_level_does_not_ask_extra_position(self):
        w = self.window
        w.live.puzzle = SimpleNamespace(id="MAIN020")
        w._ask_extra_index = Mock()
        with patch.object(w.live, "resume"), patch.object(w.live, "begin_perf"):
            w.act_continuous.trigger()
        self.assertTrue(w.auto_running)
        w._ask_extra_index.assert_not_called()
        self.assertEqual(w._advance_state.mode, "main")

    def test_main_100_victory_routes_to_extra_first_cell(self):
        from .advance import ExtraAdvance

        w = self.window
        w.live.puzzle = SimpleNamespace(id="MAIN100")
        w._advance_state.attach(w.live)
        w.auto_running = True
        w._continuous = True
        with patch.object(w, "_start_live_job") as submit:
            w._begin_advance()
        self.assertIsInstance(w._advance, ExtraAdvance)
        self.assertEqual(w._advance.target_idx, 0)
        self.assertEqual(w._advance_state.pending_idx, 0)
        # 主线 100 之后不能先加到 101，也不能停在菜单外。
        self.assertEqual(self.window.auto_running, True)
        submit.assert_called_once()

    def test_extra_last_cell_stops_without_another_click(self):
        w = self.window
        w.live.puzzle = SimpleNamespace(id="XLAST")
        w._advance_state.attach(w.live, index=59)
        w.auto_running = True
        w._continuous = True
        with patch.object(w, "_start_live_job") as submit:
            w._begin_advance()
        submit.assert_not_called()
        self.assertFalse(w.auto_running)
        self.assertFalse(w._continuous)
        self.assertIsNone(w._advance_state.pending_idx)
        self.assertEqual(w._advance_state.current_idx, 59)

    def test_stale_advance_callback_does_not_replace_or_commit(self):
        from .advance import ExtraAdvance

        w = self.window
        w.live.puzzle = SimpleNamespace(id="X3")
        w._advance_state.attach(w.live, index=2)
        w._advance_state.begin(("extra", 3))
        w._advance = ExtraAdvance(3, source_id="X3")
        w.auto_running = True
        w._continuous = True
        old = w.live
        result = Mock()
        w._on_job_done(("live-advance", w.generation - 1), result)
        self.assertIs(w.live, old)
        self.assertEqual(w._advance_state.current_idx, 2)
        w.runner.submit.assert_not_called()

    def test_first_f9_plan_does_not_record_explanations(self):
        w = self.window
        w._ask_extra_index = Mock(return_value=0)
        with patch.object(w.live, "_focus_for_manual_request", return_value=None), \
                patch.object(w.live, "prepare") as prepare:
            w.act_continuous.trigger()
            _, job = w.runner.submit.call_args.args
            job()
            prepare.assert_called_once_with(limit=None, explain=False)

    def test_browsing_other_candidate_keeps_pending_click(self):
        from ..live.test_explain import _topology
        from ..solver import Observation, solve_round
        w = self.window
        w.scene = None
        counts = {"line:0": 0, "line:1": 0, "line:2": 1}
        record = solve_round(_topology(), Observation({}, counts), explain=True).explain
        event = dict(type="plan", action_id="act-1", action=record["actions"][0],
                     candidates=record["actions"], recorded=record,
                     observation=dict(open_clues={}, clue_counts=counts, confirmed_mines=[]))
        with patch.object(w, "_fill_counts"), patch.object(w, "_live_counts"):
            w._handle_plan(event)
        self.assertEqual([c["id"] for c in w.current_evidence["constraints"]], ["line:0"])
        w._on_tile_clicked("d")
        self.assertEqual(w.current_evidence["action"]["tile_id"], "d")
        self.assertEqual(w.current_action, "act-1")
        w.runner.submit.assert_not_called()
        with patch.object(w.live, "execute_manual") as execute:
            w.execute_live()
            _, job = w.runner.submit.call_args.args
            job()
            execute.assert_called_once_with("act-1")

    def test_failed_focus_cannot_execute(self):
        session = self.window.live
        with patch("tametsi.gui.live.bring_to_front", return_value=False):
            session.execute_manual("act-1")
        session.controller.pause.assert_called_once()
        session.controller.execute.assert_not_called()

    def test_auto_tick_allows_tail_reuse_but_manual_preview_does_not(self):
        w = self.window
        s = w.live
        event = dict(type="plan", action_id="act-1", action=dict(kind="reveal", tile_id="a"),
                     observation=dict(open_clues={}, clue_counts={}, confirmed_mines=[]))
        w.auto_running = True
        with patch.object(s, "prepare", return_value=event) as prepare:
            w._auto_tick()
            token, job = w.runner.submit.call_args.args
            job()
            # 连续自动的轮次之间允许复用上一批批尾帧（能否复用由适配器判定）。
            prepare.assert_called_once_with(limit=None, carry=True)
        w.auto_running = False
        # 后台任务结束才会解掉 busy（这里直接跑了 job，手动恢复一下状态与可用性）。
        w._live_busy = False
        w._update_actions()
        with patch("tametsi.gui.live.bring_to_front", return_value=True), \
                patch("tametsi.gui.live.time.sleep"), \
                patch.object(s, "prepare", return_value=event) as prepare:
            w.act_prepare.trigger()
            _token, job = w.runner.submit.call_args.args
            job()
            # 手动预览必须是全新观察。
            prepare.assert_called_once_with(limit=1, explain=True)

    def test_reuse_switch_is_an_environment_flag(self):
        session = self.window.live
        with patch.dict("os.environ", {"TAMETSI_REUSE": "0"}):
            self.assertFalse(session.reuse_enabled())
            self.assertFalse(session.timings.carry_tail)
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(session.reuse_enabled())
            self.assertTrue(session.timings.carry_tail)

    def test_incremental_switch_is_an_environment_flag(self):
        session = self.window.live
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(session.incremental_mode(), "on")
            self.assertEqual(session.timings.incremental_mode, "on")
        with patch.dict("os.environ", {"TAMETSI_INCREMENTAL": "0"}):
            self.assertEqual(session.incremental_mode(), "off")
            self.assertEqual(session.timings.incremental_mode, "off")
        with patch.dict("os.environ", {"TAMETSI_INCREMENTAL": "compare"}):
            self.assertEqual(session.incremental_mode(), "compare")
            self.assertEqual(session.timings.incremental_mode, "compare")

    def test_advance_switch_is_an_environment_flag(self):
        session = self.window.live
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(session.advance_enabled())
            self.assertEqual(session.timings.advance_mode, "off")
        with patch.dict("os.environ", {"TAMETSI_ADVANCE": "1"}):
            self.assertTrue(session.advance_enabled())
            self.assertEqual(session.timings.advance_mode, "on")
        with patch.dict("os.environ", {"TAMETSI_ADVANCE": "0"}):
            self.assertFalse(session.advance_enabled())
            self.assertEqual(session.timings.advance_mode, "off")
