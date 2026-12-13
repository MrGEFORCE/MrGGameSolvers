"""阶段 1 回归：轻量性能日志的落盘、关闭开关、写失败降级与汇总口径。

这些用例全部用临时目录，不写仓库内的 ``.local-data/``，也不需要游戏窗口：

- ``PerfLog``：每局一份、头行立即落盘、缓冲刷盘、换局补 ``end``、等级名净化。
- 关闭开关：构造参数、``TAMETSI_PERF=0``、``DISABLE`` 文件三条路径。
- 写失败：目录不可建、写入时被同名目录占位，都必须自我降级且不向调用方抛出。
- 汇总：``load_events`` 跳过损坏行、``summarize`` 的局/批/阶段口径、``percentiles``
  的取值规则、没有 ``end`` 行时用最后事件计时长、``format_summary`` 与 ``main``。
- 控制器接入：GUI 按 F9 走同一条 ``StepController`` 路径时自动开日志、批次口径
  （``batch_size == 0`` 一轮发完）、单步与批次事件、停止/终局落盘。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tametsi.live import perf as perf_module
from tametsi.live.perf import (
    DISABLE_FILE,
    ENV_FLAG,
    PERF_VERSION,
    PerfLog,
    format_summary,
    load_events,
    percentiles,
    summarize,
)
from tametsi.live.run import SessionStop
from tametsi.live.test_run import (
    ScriptedBackend,
    _calibration,
    _puzzle,
    _snapshot,
    _victory_frame,
    TEST_TIMING,
)


def _read(path: Path) -> list[dict]:
    """读一份 JSONL，返回事件列表（顺序与文件一致）。"""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


class PerfLogTests(unittest.TestCase):
    """一局一份 JSONL 的写盘行为。"""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="perf-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        # 默认打开采样；不同用例按需覆盖环境变量。
        env = mock.patch.dict(os.environ, {ENV_FLAG: "1"})
        env.start()
        self.addCleanup(env.stop)
        # 仓库里的 DISABLE 文件不应影响测试。
        disable = mock.patch.object(perf_module, "DISABLE_FILE", self.root / "DISABLED")
        disable.start()
        self.addCleanup(disable.stop)

    def _log(self, **kwargs) -> PerfLog:
        kwargs.setdefault("root", self.root)
        return PerfLog(**kwargs)

    def test_run_header_and_end_line_are_written(self) -> None:
        log = self._log()
        path = log.begin_run("synthetic", mode="auto", execute=True)
        self.assertIsNotNone(path)
        self.assertTrue(path.exists())
        self.assertEqual(path.parent, self.root / "synthetic")

        header = _read(path)[0]
        self.assertEqual(header["event"], "run")
        self.assertEqual(header["level"], "synthetic")
        self.assertEqual(header["mode"], "auto")
        self.assertTrue(header["execute"])
        self.assertEqual(header["perf_version"], PERF_VERSION)
        self.assertEqual(header["t_ms"], 0.0)

        log.event("round", n=1, candidates=2)
        # 未到刷盘阈值：事件只在缓冲里，文件仍只有头行。
        self.assertEqual(len(_read(path)), 1)

        log.close("victory")
        events = _read(path)
        self.assertEqual([item["event"] for item in events], ["run", "round", "end"])
        self.assertEqual(events[-1]["code"], "victory")
        self.assertIsNone(log.path)
        self.assertEqual(log.written, 3)

    def test_events_flush_at_the_buffered_threshold(self) -> None:
        log = self._log(flush_events=4, flush_seconds=0.0)
        path = log.begin_run("buffered")
        for index in range(3):
            log.event("round", n=index)
        self.assertEqual(len(_read(path)), 1)
        log.event("round", n=3)
        self.assertEqual(len(_read(path)), 5)
        log.flush(force=True)  # 空缓冲不重复写
        self.assertEqual(len(_read(path)), 5)

    def test_begin_a_new_run_closes_the_previous_one(self) -> None:
        log = self._log()
        first = log.begin_run("synthetic")
        log.event("round", n=1)
        second = log.begin_run("synthetic")
        self.assertNotEqual(first, second)
        self.assertEqual(_read(first)[-1]["event"], "end")
        self.assertEqual(_read(first)[-1]["code"], "rotated")
        self.assertEqual(_read(second)[0]["event"], "run")
        self.assertEqual(len(list((self.root / "synthetic").glob("*.jsonl"))), 2)

    def test_level_name_becomes_a_safe_directory(self) -> None:
        log = self._log()
        path = log.begin_run("extra:X853 / 3")
        self.assertEqual(path.parent.parent, self.root)
        name = path.parent.name
        self.assertTrue(name.startswith("extra_X853"))
        self.assertNotIn(":", name)
        self.assertNotIn("/", name)
        self.assertNotIn(" ", name)

    def test_reserved_fields_cannot_be_overwritten(self) -> None:
        log = self._log()
        path = log.begin_run("synthetic")
        log.event("round", event="evil", t_ms=999.0, kind="reveal")
        log.close("stopped")
        record = _read(path)[1]
        self.assertEqual(record["event"], "round")
        self.assertNotEqual(record["t_ms"], 999.0)
        self.assertEqual(record["kind"], "reveal")

    def test_disabled_log_writes_nothing(self) -> None:
        log = self._log(enabled=False)
        self.assertIsNone(log.begin_run("synthetic"))
        self.assertFalse(log.recording)
        log.event("round", n=1)
        log.flush(force=True)
        log.close("victory")
        self.assertEqual(list(self.root.rglob("*.jsonl")), [])

    def test_environment_flag_disables_logging(self) -> None:
        with mock.patch.dict(os.environ, {ENV_FLAG: "0"}):
            log = self._log()
            self.assertFalse(log.enabled)
            self.assertIsNone(log.begin_run("synthetic"))

    def test_disable_file_stops_logging_even_when_forced_on(self) -> None:
        marker = self.root / "DISABLED"
        marker.write_text("stop", encoding="utf-8")
        with mock.patch.object(perf_module, "DISABLE_FILE", marker):
            log = self._log(enabled=True)
        self.assertFalse(log.enabled)
        self.assertIsNone(log.begin_run("synthetic"))

    def test_unwritable_root_degrades_without_raising(self) -> None:
        blocker = self.root / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")
        log = PerfLog(root=blocker / "perf", enabled=True)
        self.assertIsNone(log.begin_run("synthetic"))
        self.assertFalse(log.enabled)
        self.assertFalse(log.recording)
        self.assertEqual(log.failures, 1)
        # 降级之后所有调用仍然安全：不影响停止与点击前核对。
        log.event("round", n=1)
        log.flush(force=True)
        log.close("victory")
        self.assertFalse(log.enabled)

    def test_flush_failure_degrades_without_raising(self) -> None:
        log = self._log()
        path = log.begin_run("synthetic")
        path.unlink()
        path.mkdir()  # 同名目录占位：open("a") 会失败
        log.event("round", n=1)
        log.flush(force=True)
        self.assertFalse(log.enabled)
        self.assertFalse(log.recording)
        self.assertEqual(log.failures, 1)
        log.event("round", n=2)
        log.close("victory")

    def test_context_manager_closes_the_run(self) -> None:
        with self._log() as log:
            path = log.begin_run("synthetic")
            log.event("round", n=1)
        self.assertEqual([item["event"] for item in _read(path)], ["run", "round", "end"])
        self.assertEqual(_read(path)[-1]["code"], "closed")


class SummaryTests(unittest.TestCase):
    """汇总口径：按关卡的总时长、批次数、每百动作耗时、阶段分位与瓶颈。"""

    EVENTS = [
        {"event": "run", "t_ms": 0.0, "level": "doughnut", "mode": "auto"},
        {
            "event": "round",
            "t_ms": 100.0,
            "status": "progress",
            "candidates": 3,
            "planned": 3,
            "ms": {
                "capture": 10.0,
                "wait": 4.0,
                "recognize": 20.0,
                "solve": 40.0,
                "plan": 2.0,
                "preflight": 1.0,
            },
            "recognize_ms": {"classify": 15.0, "clues": 3.0},
            "solve_ms": {"propagate": 5.0, "feasibility": 25.0},
            "counts": {"propagation": 2, "exact": 1},
        },
        {
            "event": "action",
            "t_ms": 150.0,
            "batch": 1,
            "kind": "reveal",
            "tile": "a",
            "disposition": "confirmed",
        },
        {
            "event": "batch",
            "t_ms": 200.0,
            "n": 1,
            "mode": "batch",
            "size": 3,
            "sent": 3,
            "confirmed": 2,
            "skipped": 1,
            "unsent": 0,
            "dispositions": {"confirmed": 2, "skipped": 1},
            "ms": {"confirm": 30.0, "span": 12.0},
        },
        {"event": "end", "t_ms": 1000.0, "code": "victory"},
        # 第二局没有 end 行（进程被杀或日志未收尾）：用最后一条事件计时长。
        {"event": "run", "t_ms": 0.0, "level": "doughnut", "mode": "continuous"},
        {
            "event": "round",
            "t_ms": 500.0,
            "status": "complete",
            "candidates": 0,
            "planned": 0,
            "ms": {
                "capture": 8.0,
                "recognize": 12.0,
                "solve": 30.0,
                "plan": 0.0,
                "preflight": 0.0,
            },
        },
    ]

    def test_action_probe_breakdown_is_aggregated(self) -> None:
        # 阶段 2B-4：逐目标探测的行事件带 probe_ms/probe_region/probe_fast，
        # 汇总要给出每个分段的分位、请求区域计数与背景快路命中/回落。
        events = [
            {"event": "run", "t_ms": 0.0, "level": "probe", "mode": "auto"},
            {
                "event": "action",
                "t_ms": 10.0,
                "batch": 1,
                "probe_ms": {"grab": 12.0, "convert": 4.0, "total": 20.0},
                "probe_region": "1024x768",
                "probe_fast": 1,
            },
            {
                "event": "action",
                "t_ms": 40.0,
                "batch": 1,
                "probe_ms": {"grab": 16.0, "convert": 5.0, "total": 26.0},
                "probe_region": "1024x768",
                "probe_fast": 0,
            },
            {"event": "end", "t_ms": 100.0, "code": "victory"},
        ]
        summary = summarize(events)
        entry = summary["levels"][0]
        self.assertEqual(entry["probe"]["samples"], 2)
        self.assertEqual(entry["probe"]["regions"], {"1024x768": 2})
        self.assertEqual(entry["probe"]["fast"], 1)
        self.assertEqual(entry["probe"]["slow"], 1)
        self.assertEqual(entry["stages"]["probe.grab"]["n"], 2)
        self.assertEqual(entry["stages"]["probe.grab"]["p50"], 12.0)
        self.assertEqual(entry["stages"]["probe.total"]["p50"], 20.0)
        text = format_summary(summary)
        self.assertIn("逐目标探测：2 次", text)
        self.assertIn("背景快路命中 1 / 回落 1", text)
        # 旧日志没有 background_mode/background_probe：仍然能汇总，模式为空、计数为 0。
        self.assertEqual(entry["probe"]["modes"], {})
        self.assertEqual(entry["probe"]["probe_hits"], 0)
        self.assertEqual(entry["probe"]["probe_fallbacks"], 0)
        self.assertNotIn("背景统计模式", text)

    def test_probe_modes_and_fallbacks_are_aggregated(self) -> None:
        # 阶段 4A：新增背景候选统计的实际开关/模式/回退计数，旧行缺字段仍按 0 处理。
        events = [
            {"event": "run", "t_ms": 0.0, "level": "probe", "mode": "auto",
             "background_probe": True},
            {
                "event": "action",
                "t_ms": 10.0,
                "batch": 1,
                "probe_ms": {"grab": 10.0, "total": 18.0,
                             "background_mode": "majority", "background_probe": 1},
                "probe_region": "1024x768",
                "probe_fast": 1,
            },
            {
                "event": "action",
                "t_ms": 30.0,
                "batch": 1,
                "probe_ms": {"grab": 11.0, "total": 19.0,
                             "background_mode": "probe-fallback", "background_probe": 0},
                "probe_region": "1024x768",
                "probe_fast": 0,
            },
            {"event": "end", "t_ms": 50.0, "code": "victory"},
        ]
        entry = summarize(events)["levels"][0]
        self.assertEqual(entry["probe"]["modes"], {"majority": 1, "probe-fallback": 1})
        self.assertEqual(entry["probe"]["probe_hits"], 1)
        self.assertEqual(entry["probe"]["probe_fallbacks"], 1)
        text = format_summary(summarize(events))
        self.assertIn("背景统计模式：majority=1，probe-fallback=1", text)
        self.assertIn("候选命中 1 / 回退 1", text)

    def test_percentiles_use_the_same_index_rule_as_the_runner(self) -> None:
        self.assertEqual(percentiles([]), [0.0, 0.0])
        self.assertEqual(percentiles([7.0]), [7.0, 7.0])
        # 无插值：索引 = round(ratio * (n - 1))，正好落在 .5 时按 round() 取偶。
        self.assertEqual(percentiles([1.0, 2.0, 3.0, 4.0]), [3.0, 4.0])
        self.assertEqual(percentiles([4.0, 3.0, 2.0, 1.0], ratios=(0.0, 0.25)), [1.0, 2.0])
        self.assertEqual(percentiles([5.0, 1.0], ratios=(1.0,)), [5.0])

    def test_summary_aggregates_by_level(self) -> None:
        summary = summarize(list(self.EVENTS))
        self.assertEqual(summary["events"], len(self.EVENTS))
        self.assertEqual(len(summary["levels"]), 1)
        entry = summary["levels"][0]
        self.assertEqual(entry["level"], "doughnut")
        self.assertEqual(entry["runs"], 2)
        self.assertEqual(entry["modes"], {"auto": 1, "continuous": 1})
        self.assertEqual(entry["rounds"], 2)
        self.assertEqual(entry["batches"], 1)
        self.assertEqual(entry["candidates"], 3)
        self.assertEqual(entry["planned"], 3)
        self.assertEqual(entry["sent"], 3)
        self.assertEqual(entry["confirmed"], 2)
        self.assertEqual(entry["skipped"], 1)
        self.assertEqual(entry["unsent"], 0)
        self.assertEqual(entry["statuses"], {"progress": 1, "complete": 1})
        self.assertEqual(entry["stops"], {"victory": 1})
        self.assertEqual(entry["dispositions"], {"confirmed": 2, "skipped": 1})
        self.assertEqual(entry["counters"]["round.counts.propagation"], 2)
        self.assertEqual(entry["counters"]["round.counts.exact"], 1)
        # 1000ms（有 end）+ 500ms（无 end，取最后事件）= 1.5s
        self.assertEqual(entry["game_s"], 1.5)
        self.assertEqual(entry["per100_s"], 75.0)

    def test_summary_reports_stage_percentiles_and_bottleneck(self) -> None:
        entry = summarize(list(self.EVENTS))["levels"][0]
        stages = entry["stages"]
        self.assertEqual(stages["round.wait"]["n"], 1)
        self.assertEqual(stages["round.wait"]["p50"], 4.0)
        self.assertEqual(stages["round.capture"]["n"], 2)
        self.assertEqual(stages["round.capture"]["max"], 10.0)
        # 嵌套阶段单独列出，不并入主阶段瓶颈比较。
        self.assertEqual(stages["round.solve.feasibility"]["p50"], 25.0)
        self.assertEqual(stages["round.recognize.classify"]["p50"], 15.0)
        self.assertEqual(entry["bottleneck"]["stage"], "round.solve")
        self.assertEqual(entry["bottleneck"]["share"], 0.6)

    def test_format_summary_marks_nested_stages_and_totals(self) -> None:
        text = format_summary(summarize(list(self.EVENTS)))
        self.assertIn("关卡 doughnut（2 局", text)
        self.assertIn("每 100 个已确认动作 75.0s", text)
        self.assertIn("主要瓶颈：round.solve", text)
        self.assertIn("（嵌套）", text)
        self.assertIn("合计：1.5s", text)
        self.assertEqual(
            format_summary({"levels": [], "events": 0}),
            "没有找到性能日志（.local-data/perf/**/*.jsonl）。",
        )

    def test_load_events_skips_broken_lines(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="perf-load-"))
        self.addCleanup(shutil.rmtree, root, True)
        good = root / "a" / "1.jsonl"
        good.parent.mkdir(parents=True)
        good.write_text(
            '{"event": "run", "level": "x", "t_ms": 0}\n'
            "这不是 JSON\n"
            '{"event": "end", "t_ms": 5.0}\n',
            encoding="utf-8",
        )
        other = root / "b" / "2.jsonl"
        other.parent.mkdir(parents=True)
        other.write_text('{"event": "run", "level": "y", "t_ms": 0}\n', encoding="utf-8")

        events = load_events([root])
        self.assertEqual(len(events), 3)
        self.assertEqual([item["event"] for item in events], ["run", "end", "run"])
        self.assertEqual(len(load_events([good])), 2)

    def test_main_prints_json_summary(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="perf-main-"))
        self.addCleanup(shutil.rmtree, root, True)
        path = root / "x" / "1.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(
            "\n".join(
                json.dumps(item)
                for item in (
                    {"event": "run", "level": "x", "mode": "auto", "t_ms": 0.0},
                    {"event": "end", "code": "victory", "t_ms": 10.0},
                )
            )
            + "\n",
            encoding="utf-8",
        )
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            self.assertEqual(perf_module.main([str(root), "--json"]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["levels"][0]["level"], "x")
        self.assertEqual(data["levels"][0]["game_s"], 0.01)
        self.assertIsNone(data["levels"][0]["per100_s"])

        text = io.StringIO()
        with mock.patch("sys.stdout", text):
            self.assertEqual(perf_module.main([str(root)]), 0)
        self.assertIn("关卡 x（1 局", text.getvalue())


class ControllerPerfTests(unittest.TestCase):
    """GUI 按 F9 走同一条控制器路径时的日志接入（不发送任何真实点击）。"""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="perf-controller-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        env = mock.patch.dict(os.environ, {ENV_FLAG: "1"})
        env.start()
        self.addCleanup(env.stop)
        disable = mock.patch.object(perf_module, "DISABLE_FILE", self.root / "DISABLED")
        disable.start()
        self.addCleanup(disable.stop)
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def _controller(self, backend, timings=TEST_TIMING, *, execute: bool = True):
        from tametsi.live.session import StepController

        controller = StepController(self.puzzle, backend, execute=execute, timings=timings)
        # 换成临时目录，避免测试写进仓库里的 .local-data/perf。
        controller.perf = PerfLog(root=self.root, enabled=True)
        self.addCleanup(controller.close)
        return controller

    def _events(self, controller) -> list[dict]:
        self.assertIsNotNone(controller.perf.path)
        controller.perf.flush(force=True)  # 日志是缓冲写盘，读文件前先落盘
        return _read(controller.perf.path)

    def test_first_plan_opens_a_run_file_without_extra_code(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        backend = ScriptedBackend([opening])
        controller = self._controller(backend)

        plan = controller.prepare()
        self.assertEqual(plan["type"], "plan")
        events = self._events(controller)
        self.assertEqual(events[0]["event"], "run")
        self.assertEqual(events[0]["level"], self.puzzle.id)
        self.assertEqual(events[0]["mode"], "auto")
        self.assertEqual(events[0]["batch_size"], 1)

        rounds = [item for item in events if item["event"] == "round"]
        self.assertEqual(len(rounds), 1)
        self.assertEqual(rounds[0]["batch_cap"], 1)
        self.assertEqual(rounds[0]["batch_size"], 1)
        self.assertEqual(rounds[0]["planned"], 1)
        self.assertEqual(rounds[0]["status"], "progress")
        for key in ("capture", "wait", "recognize", "solve", "plan", "preflight"):
            self.assertIn(key, rounds[0]["ms"])
        self.assertEqual(backend.clicks, 0)

    def test_explicit_limit_labels_the_run_as_manual(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(ScriptedBackend([opening]))
        controller.prepare(limit=1)
        self.assertEqual(self._events(controller)[0]["mode"], "manual")

    def test_batch_size_zero_plans_every_candidate_in_one_round(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        backend = ScriptedBackend([opening])
        controller = self._controller(backend, TEST_TIMING.with_changes(batch_size=0))

        plan = controller.prepare()
        self.assertEqual(plan["batch"]["size"], 2)
        rounds = [item for item in self._events(controller) if item["event"] == "round"]
        self.assertEqual(rounds[0]["batch_cap"], 0)
        self.assertEqual(rounds[0]["candidates"], 2)
        self.assertEqual(rounds[0]["batch_size"], 2)
        self.assertEqual(backend.clicks, 0)

    def test_explicit_batch_size_still_caps_the_round(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(ScriptedBackend([opening]), TEST_TIMING.with_changes(batch_size=1))

        plan = controller.prepare()
        self.assertIsNone(plan["batch"])
        self.assertEqual(plan["action"], {"kind": "reveal", "tile_id": "a"})
        rounds = [item for item in self._events(controller) if item["event"] == "round"]
        self.assertEqual(rounds[0]["batch_cap"], 1)
        self.assertEqual(rounds[0]["planned"], 1)

    def test_single_execution_is_logged_as_one_confirmed_action(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        verify = _snapshot(self.puzzle, self.calibration)
        after = _snapshot(self.puzzle, self.calibration, opened={"a": 0})
        backend = ScriptedBackend([opening, verify, after])
        controller = self._controller(backend)

        plan = controller.prepare()
        controller.execute(plan["action_id"])
        self.assertEqual(backend.clicks, 1)

        events = self._events(controller)
        actions = [item for item in events if item["event"] == "action"]
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["kind"], "reveal")
        self.assertEqual(actions[0]["tile"], "a")
        self.assertEqual(actions[0]["disposition"], "confirmed")
        batches = [item for item in events if item["event"] == "batch"]
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["mode"], "single")
        self.assertEqual(batches[0]["sent"], 1)
        self.assertEqual(batches[0]["confirmed"], 1)
        self.assertEqual(batches[0]["dispositions"], {"confirmed": 1})

    def test_end_run_appends_the_end_line_and_releases_the_file(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(ScriptedBackend([opening]))

        controller.begin_run("continuous")
        controller.prepare()
        path = controller.perf.path
        controller.end_run("victory")

        events = _read(path)
        self.assertEqual(events[0]["mode"], "continuous")
        self.assertEqual(events[-1]["event"], "end")
        self.assertEqual(events[-1]["code"], "victory")
        self.assertIsNone(controller.perf.path)

    def test_stop_request_and_stop_reason_are_logged(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(ScriptedBackend([opening]))

        controller.begin_run("auto")
        controller.prepare()
        path = controller.perf.path
        controller.request_stop()
        controller.end_run("stopped")

        events = _read(path)
        codes = [item.get("code") for item in events if item["event"] in ("pause", "end")]
        self.assertEqual(codes, ["stop-requested", "stopped"])

    def test_preview_mode_is_recorded_in_the_header(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(ScriptedBackend([opening]), execute=False)
        controller.prepare()
        self.assertFalse(self._events(controller)[0]["execute"])


class Stage2ALogTests(unittest.TestCase):
    """阶段 2A 的日志纠偏：稳定 ID、首击链路、胜利口径、冲突诊断、延后收尾。"""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="perf-2a-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        env = mock.patch.dict(os.environ, {ENV_FLAG: "1"})
        env.start()
        self.addCleanup(env.stop)
        disable = mock.patch.object(perf_module, "DISABLE_FILE", self.root / "DISABLED")
        disable.start()
        self.addCleanup(disable.stop)
        self.puzzle = _puzzle()
        self.calibration = _calibration(self.puzzle)

    def _controller(self, backend, timings=TEST_TIMING, *, execute: bool = True, root=None):
        from tametsi.live.session import StepController

        controller = StepController(self.puzzle, backend, execute=execute, timings=timings)
        controller.perf = PerfLog(root=root or self.root, enabled=True)
        self.addCleanup(controller.close)
        return controller

    def _events(self, controller) -> list[dict]:
        self.assertIsNotNone(controller.perf.path)
        controller.perf.flush(force=True)
        return _read(controller.perf.path)

    def test_log_sequence_never_consumes_business_batch_ids(self) -> None:
        # 两个多动作批次：日志开着与关着时，业务 batch_id 必须完全一样。
        def run(enabled: bool) -> list[str]:
            root = self.root / ("on" if enabled else "off")
            root.mkdir(parents=True, exist_ok=True)
            backend = ScriptedBackend(
                [
                    _snapshot(self.puzzle, self.calibration),
                    _snapshot(self.puzzle, self.calibration),
                    _snapshot(self.puzzle, self.calibration),
                    _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),
                ]
            )
            controller = self._controller(
                backend, TEST_TIMING.with_changes(batch_size=2), root=root
            )
            controller.perf = PerfLog(root=root, enabled=enabled)
            ids = []
            first = controller.prepare()
            ids.append(first["batch"]["batch_id"])
            controller.pending = None
            second = controller.prepare()
            ids.append(second["batch"]["batch_id"] if second.get("batch") else second["type"])
            return ids

        self.assertEqual(run(True), ["batch-0001", "batch-0002"])
        self.assertEqual(run(False), ["batch-0001", "batch-0002"])

    def test_batch_and_action_events_carry_stable_business_ids(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),
            ]
        )
        controller = self._controller(backend, TEST_TIMING.with_changes(batch_size=2))
        plan = controller.prepare()
        controller.execute_batch(plan["batch"]["batch_id"])

        events = self._events(controller)
        batches = [item for item in events if item["event"] == "batch"]
        actions = [item for item in events if item["event"] == "action"]
        rounds = [item for item in events if item["event"] == "round"]
        self.assertEqual(batches[0]["batch_id"], "batch-0001")
        self.assertEqual(batches[0]["round_id"], rounds[0]["round_id"])
        self.assertEqual(batches[0]["proof_id"], rounds[0]["snapshot_id"])
        self.assertEqual(
            [item["action_id"] for item in actions], ["act-0001", "act-0002"]
        )
        self.assertEqual({item["batch_id"] for item in actions}, {"batch-0001"})
        # 日志自编号从 1 起，且与业务 batch 号相互独立。
        self.assertEqual([item["n"] for item in batches], [1])

    def test_first_press_latency_is_recorded_from_marks(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),
            ]
        )
        controller = self._controller(backend, TEST_TIMING.with_changes(batch_size=2))
        plan = controller.prepare()
        # GUI 侧三段标记（真实路径由 app.py 补；这里模拟同一线程顺序）。
        controller.mark("gui")
        controller.mark("paint")
        controller.mark("dispatch")  # GUI 提交线程池（app._run_auto_step）
        controller.execute_batch(plan["batch"]["batch_id"])

        batches = [item for item in self._events(controller) if item["event"] == "batch"]
        latency = batches[0].get("latency") or {}
        self.assertIn("plan_to_first_press", latency)
        self.assertIn("plan_to_gui", latency)
        self.assertIn("gui_to_paint", latency)
        self.assertIn("paint_to_dispatch", latency)
        self.assertIn("dispatch_to_apply", latency)
        self.assertIn("dispatch_to_first_press", latency)
        self.assertIn("press_to_last", latency)
        self.assertGreaterEqual(latency["plan_to_first_press"], 0.0)
        # 相邻段之和必须回到 plan → 首击，逐段取整只允许极小误差。
        segments = (
            "plan_to_gui",
            "gui_to_paint",
            "paint_to_dispatch",
            "dispatch_to_apply",
            "apply_to_verify",
            "verify_to_identity",
            "identity_to_solve",
            "solve_to_planned",
            "planned_to_preflight",
            "preflight_to_probe",
            "probe_to_press",
        )
        self.assertAlmostEqual(
            sum(latency[name] for name in segments),
            latency["plan_to_first_press"],
            places=2,
        )
        self.assertEqual(batches[0]["end_reason"], "confirmed")
        self.assertNotIn("marks_missing", batches[0])

    def test_victory_batch_counts_sent_and_per_action_confirmed_separately(self) -> None:
        # 实机 X894/X895 的现象：末批整帧就是胜利画面，逐动作确认不会发生。
        opening = _snapshot(self.puzzle, self.calibration)
        victory = _snapshot(self.puzzle, self.calibration, frame=_victory_frame())
        backend = ScriptedBackend(
            [
                opening,  # 开局观察
                opening,  # 批次开始前的完整验证
                opening,  # 第 1 个动作的轻量核对
                opening,  # 第 2 个动作的轻量核对
                victory,  # 批尾整帧：胜利
            ]
        )
        controller = self._controller(backend, TEST_TIMING.with_changes(batch_size=2))

        plan = controller.prepare()
        event = controller.execute_batch(plan["batch"]["batch_id"])
        # 胜利在批尾整帧里确认：终结事件由 GUI 侧收尾（end_perf("victory")）。
        self.assertEqual(event["type"], "batch_confirm")
        self.assertTrue((event.get("victory") or {}).get("confirmed"))
        self.assertEqual(controller.ended["status"], "victory")
        self.assertEqual(backend.clicks, 2)

        batches = [item for item in self._events(controller) if item["event"] == "batch"]
        self.assertEqual(batches[0]["sent"], 2)
        self.assertEqual(batches[0]["confirmed"], 0, "胜利整批不等于逐动作已核对")
        self.assertEqual(batches[0]["end_reason"], "victory")
        self.assertIsNone(batches[0].get("stop"))

    def test_stop_does_not_close_the_log_while_a_batch_is_in_flight(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(ScriptedBackend([opening]))
        controller.begin_run("auto")
        controller.prepare()
        path = controller.perf.path

        controller._begin_inflight()
        controller.end_run("stopped")
        self.assertTrue(controller.perf.recording, "在途批次未结束前不得关闭日志")
        self.assertEqual(controller._pending_close, "stopped")
        controller._end_inflight()

        events = _read(path)
        self.assertEqual(events[-1]["event"], "end")
        self.assertEqual(events[-1]["code"], "stopped")
        self.assertIsNone(controller.perf.path)

    def test_end_line_records_explain_calls(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(ScriptedBackend([opening]))
        controller.begin_run("auto")
        controller.prepare()
        path = controller.perf.path
        controller.end_run("stopped")
        self.assertEqual(_read(path)[-1]["explain_calls"], 0)

    def test_automatic_dispatch_never_asks_for_evidence(self) -> None:
        backend = ScriptedBackend(
            [
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration),
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),
            ]
        )
        controller = self._controller(backend, TEST_TIMING.with_changes(batch_size=2))
        plan = controller.prepare()
        controller.execute_batch(plan["batch"]["batch_id"])
        self.assertEqual(controller.explain_calls, 0)

    def test_conflict_is_logged_with_the_two_frame_differences(self) -> None:
        counts = {"total": 2, "line:0": 2}
        opening = _snapshot(self.puzzle, self.calibration, counts=counts)
        bad = _snapshot(self.puzzle, self.calibration, flags=("a", "b"), counts={"total": 2})
        backend = ScriptedBackend([opening] * 4 + [bad, bad])
        backend.clear_batch_hover = mock.Mock(return_value=False)
        controller = self._controller(backend, TEST_TIMING.with_changes(batch_size=2))
        plan = controller.prepare()
        event = controller.execute_batch(plan["batch"]["batch_id"])
        self.assertEqual(event["type"], "pause")
        conflict = (event.get("batch") or {}).get("proof_id")
        self.assertIsNotNone(conflict)

        events = self._events(controller)
        conflicts = [item for item in events if item["event"] == "conflict"]
        self.assertEqual(len(conflicts), 1)
        report = conflicts[0]
        self.assertEqual(report["stage"], "tail-hover-retry")
        self.assertTrue(report["retried"])
        self.assertFalse(report["hover_moved"])
        self.assertIn("line:0", report["clues"])
        first = report["first_frame"]["delta"]
        self.assertEqual(first["removed_counts"], ["line:0"])
        self.assertEqual(report["retry_frame"]["delta"]["removed_counts"], ["line:0"])
        self.assertFalse(report["retry_frame"]["retry_cleared"])
        self.assertFalse(report["victory"]["confirmed"])
        self.assertEqual(len(report["sent_actions"]), 2)
        # 不写截图与雷位。
        self.assertNotIn("frame", report)
        self.assertNotIn("confirmed_mines", report)

    def test_logging_switch_does_not_change_what_gets_executed(self) -> None:
        def run(enabled: bool) -> tuple[int, list[tuple]]:
            backend = ScriptedBackend(
                [
                    _snapshot(self.puzzle, self.calibration),
                    _snapshot(self.puzzle, self.calibration),
                    _snapshot(self.puzzle, self.calibration),
                    _snapshot(self.puzzle, self.calibration),
                    _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),
                ]
            )
            root = self.root / ("enabled" if enabled else "disabled")
            root.mkdir(parents=True, exist_ok=True)
            controller = self._controller(
                backend, TEST_TIMING.with_changes(batch_size=2), root=root
            )
            controller.perf = PerfLog(root=root, enabled=enabled)
            plan = controller.prepare()
            controller.execute_batch(plan["batch"]["batch_id"])
            shape = [
                (item.get("type"), item.get("action_id"), item.get("code"),
                 item.get("batch_id"), item.get("sent"))
                for item in controller.events
            ]
            return backend.clicks, shape

        clicks_on, shape_on = run(True)
        clicks_off, shape_off = run(False)
        self.assertEqual(clicks_on, 2)
        self.assertEqual(clicks_on, clicks_off)
        self.assertEqual(shape_on, shape_off)

    def test_lost_focus_pause_survives_with_logging_disabled(self) -> None:
        class _LoseFocusOnce(ScriptedBackend):
            def __init__(self, snapshots):
                super().__init__(snapshots)
                self.lost = False

            def probe(self, plan):
                if not self.lost:
                    self.lost = True
                    raise SessionStop("lost-focus", "模拟批内失焦")
                return super().probe(plan)

        backend = _LoseFocusOnce(
            [
                _snapshot(self.puzzle, self.calibration),  # 开局观察
                _snapshot(self.puzzle, self.calibration),  # 第一次批次验证
                _snapshot(self.puzzle, self.calibration),  # 第 1 个动作前失焦
                _snapshot(self.puzzle, self.calibration),  # 恢复后的批次验证
                _snapshot(self.puzzle, self.calibration),  # 第 1 个动作的轻量核对
                _snapshot(self.puzzle, self.calibration),  # 第 2 个动作的轻量核对
                _snapshot(self.puzzle, self.calibration, opened={"a": 0, "b": 0}),  # 批尾
            ]
        )
        controller = self._controller(backend, TEST_TIMING.with_changes(batch_size=2))
        controller.perf = PerfLog(root=self.root, enabled=False)
        plan = controller.prepare()
        self.assertIsNone(controller.perf.path)
        controller.execute_batch(plan["batch"]["batch_id"])
        codes = [item.get("code") for item in controller.events if item.get("type") == "pause"]
        self.assertIn("lost-focus", codes)
        self.assertEqual(backend.wait_focus_calls, 1)
        # 失焦后按 focus_wait 恢复并重试：整批仍然只点两次。
        self.assertEqual(backend.clicks, 2)

    def test_round_event_carries_the_same_round_id_as_the_plan_event(self) -> None:
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(ScriptedBackend([opening]))
        plan = controller.prepare()
        rounds = [item for item in self._events(controller) if item["event"] == "round"]
        self.assertEqual(plan["round_id"], rounds[0]["round_id"])
        self.assertEqual(plan["snapshot_id"], rounds[0]["snapshot_id"])

    def test_pause_and_rebind_produce_separately_summarizable_runs(self) -> None:
        # 暂停收尾（code=paused）→ 重新开始一局（换关/重绑）必须另起文件，
        # 两局的汇总各自独立，不把暂停前那局的轮次算到新一局上。
        opening = _snapshot(self.puzzle, self.calibration)
        controller = self._controller(
            ScriptedBackend([opening, opening, opening]), execute=False
        )
        controller.begin_run("auto")
        controller.prepare()
        paused_path = controller.perf.path
        controller.end_run("paused")
        first = _read(paused_path)
        self.assertEqual(first[-1]["event"], "end")
        self.assertEqual(first[-1]["code"], "paused")

        controller.begin_run("auto")
        controller.pending = None
        controller.prepare()
        second_path = controller.perf.path
        self.assertNotEqual(second_path, paused_path)
        controller.end_run("rebind")
        second = _read(second_path)

        # 每个文件都是一条完整、可独立汇总的局：run 开头、end 收尾。
        for events in (first, second):
            self.assertEqual(events[0]["event"], "run")
            self.assertEqual(events[-1]["event"], "end")
            self.assertEqual(summarize(events)["levels"][0]["rounds"], 1)
        self.assertEqual(first[-1]["code"], "paused")
        self.assertEqual(second[-1]["code"], "rebind")


class FirstPressSummaryTests(unittest.TestCase):
    """首击延迟汇总：实测标记优先，旧日志（v1）退回估算并标明来源。"""

    def test_explicit_marks_are_summarized(self) -> None:
        events = [
            {"event": "run", "t_ms": 0.0, "level": "x", "mode": "auto", "perf_version": 2},
            {"event": "round", "t_ms": 10.0, "status": "progress", "candidates": 2},
            {
                "event": "batch",
                "t_ms": 900.0,
                "n": 1,
                "batch_id": "batch-0001",
                "sent": 2,
                "confirmed": 2,
                "latency": {"plan_to_first_press": 620.0},
                "end_reason": "confirmed",
            },
            {"event": "end", "t_ms": 1000.0, "code": "victory", "explain_calls": 0},
        ]
        summary = summarize(events)
        item = summary["levels"][0]
        self.assertEqual(item["first_press"]["explicit"]["n"], 1)
        self.assertEqual(item["first_press"]["explicit"]["p50"], 620.0)
        self.assertNotIn("estimated", item["first_press"])
        self.assertEqual(item["end_reasons"], {"confirmed": 1})
        self.assertEqual(item["explain_calls"], 0)

    def test_legacy_logs_fall_back_to_the_estimate(self) -> None:
        events = [
            {"event": "run", "t_ms": 0.0, "level": "X896", "mode": "auto", "perf_version": 1},
            {"event": "round", "t_ms": 100.0, "status": "progress", "candidates": 3},
            {
                "event": "batch",
                "t_ms": 1000.0,
                "n": 1,
                "sent": 3,
                "confirmed": 3,
                "ms": {"span": 200.0, "tail_confirm": 100.0},
            },
            {"event": "end", "t_ms": 1200.0, "code": "inconsistent"},
        ]
        summary = summarize(events)
        item = summary["levels"][0]
        self.assertEqual(item["versions"], [1])
        self.assertEqual(item["first_press"]["estimated"]["p50"], 600.0)
        self.assertNotIn("explicit", item["first_press"])

    def test_single_action_batches_are_not_counted_as_first_press(self) -> None:
        events = [
            {"event": "run", "t_ms": 0.0, "level": "x", "mode": "auto", "perf_version": 1},
            {"event": "round", "t_ms": 0.0, "status": "progress"},
            {"event": "batch", "t_ms": 500.0, "n": 1, "sent": 1, "confirmed": 1, "ms": {}},
        ]
        self.assertEqual(summarize(events)["levels"][0]["first_press"], {})

    def test_format_summary_mentions_both_sources(self) -> None:
        events = [
            {"event": "run", "t_ms": 0.0, "level": "x", "mode": "auto", "perf_version": 2},
            {
                "event": "batch",
                "t_ms": 100.0,
                "n": 1,
                "sent": 2,
                "confirmed": 2,
                "end_reason": "inconsistent",
                "latency": {"plan_to_first_press": 400.0},
            },
            {"event": "conflict", "t_ms": 110.0, "stage": "tail-first-frame"},
            {"event": "end", "t_ms": 200.0, "code": "inconsistent"},
        ]
        text = format_summary(summarize(events))
        self.assertIn("计划到首击（实测", text)
        self.assertIn("整帧冲突", text)
        self.assertIn("批次结束原因", text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
