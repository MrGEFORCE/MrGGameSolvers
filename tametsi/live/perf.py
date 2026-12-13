"""轻量性能日志（阶段 1）：每局一份 JSONL，只记毫秒与计数。

设计约束（PHASE_1_PROMPT.md）：

- **默认就在采**：GUI 正常按 F9 走同一套 ``StepController``，不需要改代码或另起 CLI。
  关闭方式：环境变量 ``TAMETSI_PERF=0``，或在 ``.local-data/perf/DISABLED`` 放任意文件。
- **每局唯一文件**：``.local-data/perf/<关卡>/<开始时间>_<序号>.jsonl``；换关/停止/胜利都会
  换一个新文件，并写下 ``end`` 行。
- **不逐点击刷盘**：先缓冲，满 8 条或隔 2 秒写一次；停止、终局、切关强制落盘。
- **只记耗时与计数**：不写截图、雷位（已证实雷坐标）、完整路径、窗口标题或进程信息。
- **写入失败不影响安全**：任何 ``OSError`` 都只让本对象自我降级为“不记录”，
  绝不向调用方抛出，停止与点击前核对照常执行。

事件类型（``event`` 字段）：

- ``run``：一局开始，带关卡 ID、模式、计时预设；``t_ms`` 从这一行起算。
- ``round``：一次求解轮次（抓帧 → 识别 → 求解 → 计划 → 预检）。
- ``batch``：一次派发批次（或单步派发）与其批尾确认。
- ``action``：批次里的一个动作（处置、探测、按压缩放）。
- ``pause`` / ``end``：暂停原因、停止或终局原因。

汇总入口：``python -m tametsi.live.perf``（见 :func:`main`）。
"""

from __future__ import annotations

import json
import os
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

PERF_VERSION = 2
DEFAULT_PERF_ROOT = Path(__file__).resolve().parent / ".local-data" / "perf"
#: 放这个文件即整机停止采集（内容无关）。
DISABLE_FILE = DEFAULT_PERF_ROOT / "DISABLED"
ENV_FLAG = "TAMETSI_PERF"
FLUSH_EVENTS = 8
FLUSH_SECONDS = 2.0

#: 汇总时按这个顺序报告阶段；嵌套阶段跟在父阶段后面。
STAGE_ORDER = (
    "round.capture",
    "round.wait",
    "round.recognize",
    "round.recognize.background",
    "round.recognize.sample",
    "round.recognize.classify",
    "round.recognize.clues",
    "round.recognize.counts",
    "round.title",
    "round.solve",
    "round.solve.constraints",
    "round.solve.propagate",
    "round.solve.model_build",
    "round.solve.feasibility",
    "round.solve.forced",
    "round.plan",
    "round.preflight",
    "batch.verify_capture",
    "batch.verify_recognize",
    "batch.verify_solve",
    "batch.preflight",
    "batch.probe_capture",
    "batch.probe_read",
    # 阶段 2B-4：批内逐目标探测（每次探测一行 action 事件，这里是逐次样本的分位）。
    # 各分段互不重叠，合起来等于 ``probe.total``；``probe.total`` 标为嵌套，不能与它们相加。
    "probe.check",
    "probe.settle",
    "probe.geometry",
    "probe.grab",
    "probe.convert",
    "probe.recheck",
    "probe.victory",
    "probe.background",
    "probe.sample",
    "probe.classify",
    "probe.ocr",
    "probe.total",
    "batch.span",
    "batch.interval_median",
    "batch.interval_p95",
    "batch.tail_confirm",
    "batch.after_capture",
    "batch.after_recognize",
    "batch.confirm",
    # 阶段 2B-3：提前识别在后台跑掉的耗时与批尾取候选的等待（两者都与 batch.* 重叠）。
    "batch.advance.thread_ms",
    "batch.advance.waited_ms",
    "batch.advance.sample_ms",
    "batch.advance.classify_ms",
    "batch.latency.plan_to_gui",
    "batch.latency.gui_to_paint",
    "batch.latency.paint_to_dispatch",
    "batch.latency.dispatch_to_apply",
    "batch.latency.apply_to_verify",
    "batch.latency.verify_to_identity",
    "batch.latency.identity_to_solve",
    "batch.latency.solve_to_planned",
    "batch.latency.planned_to_preflight",
    "batch.latency.preflight_to_probe",
    "batch.latency.probe_to_press",
    "batch.latency.press_to_last",
    "batch.latency.last_to_tail",
    "batch.latency.plan_to_first_probe",
    "batch.latency.preflight_to_first_press",
    "batch.latency.dispatch_to_first_press",
    "batch.latency.plan_to_first_press",
)

#: “整轮”这一层的阶段：瓶颈只在它们之间比较，避免嵌套重复计入。
#: ``round.wait`` 不在此列（它含在 ``round.capture`` 内）。
TOP_LEVEL_STAGES = (
    "round.capture",
    "round.recognize",
    "round.title",
    "round.solve",
    "round.plan",
    "round.preflight",
)

#: 与别的阶段重叠、**不能相加**的阶段：``round.wait`` 含在 ``round.capture`` 内，
#: 批内按压缩放含在 ``batch.span`` 内，``batch.interval_*`` 是它们的分位摘要；
#: ``batch.latency.*`` 是跨线程链路的段，与 ``batch.*`` 的耗时有重叠。
NESTED_STAGES = frozenset(
    {
        "round.wait",
        "batch.span",
        "batch.interval_median",
        "batch.interval_p95",
        # 提前识别在后台线程里跑，和批内点击/批尾识别同时发生：绝不能相加。
        "batch.advance.thread_ms",
        "batch.advance.sample_ms",
        "batch.advance.classify_ms",
        "batch.advance.waited_ms",
        # 单次探测的合计等于它自己那几个分段之和：它与子段重叠，不能重复计入。
        "probe.total",
    }
) | frozenset(name for name in STAGE_ORDER if name.startswith("batch.latency."))


def percentiles(values: list[float], ratios=(0.5, 0.95)) -> list[float]:
    """无插值的分位（与 :mod:`tametsi.live.run` 的 P95 口径一致）。"""
    ordered = sorted(values)
    if not ordered:
        return [0.0 for _ in ratios]
    result = []
    for ratio in ratios:
        index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
        result.append(ordered[index])
    return result


def _safe_name(value: str) -> str:
    """关卡 ID 用作目录名：只保留字母数字与 ``_.-``（``extra:X853`` → ``extra_X853``）。"""
    cleaned = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(value)).strip("._")
    return cleaned or "level"


def _env_enabled() -> bool:
    flag = os.environ.get(ENV_FLAG)
    if flag is None:
        return True
    return str(flag).strip().lower() not in ("0", "off", "false", "no", "")


class PerfLog:
    """一局一份 JSONL 的轻量记录器；所有写盘失败都被吞掉并自动停用。"""

    def __init__(
        self,
        *,
        root: str | Path | None = None,
        enabled: bool | None = None,
        flush_events: int = FLUSH_EVENTS,
        flush_seconds: float = FLUSH_SECONDS,
    ) -> None:
        self.root = Path(root) if root is not None else DEFAULT_PERF_ROOT
        self.enabled = _env_enabled() if enabled is None else bool(enabled)
        if self.enabled and DISABLE_FILE.exists():
            self.enabled = False
        self.flush_events = max(1, int(flush_events))
        self.flush_seconds = max(0.0, float(flush_seconds))
        self.level_id: str | None = None
        self.path: Path | None = None
        self.written = 0
        self.failures = 0
        self._buffer: list[str] = []
        self._started = 0.0
        self._last_flush = 0.0
        self._seq = 0

    # -- 状态 ---------------------------------------------------------

    @property
    def recording(self) -> bool:
        return self.enabled and self.path is not None

    def _now_ms(self) -> float:
        return (time.perf_counter() - self._started) * 1000.0

    # -- 一局 ---------------------------------------------------------

    def begin_run(self, level_id: str, **meta) -> Path | None:
        """开始一局：换一个新文件，写下 ``run`` 头；关闭过一局时先补 ``end``。"""
        if not self.enabled:
            return None
        if self.path is not None:
            self.close("rotated")
        self.level_id = str(level_id)
        self._started = time.perf_counter()
        self._last_flush = self._started
        self._buffer = []
        directory = self.root / _safe_name(self.level_id)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            while True:
                self._seq += 1
                candidate = directory / f"{stamp}_{self._seq:03d}.jsonl"
                if not candidate.exists():
                    break
            self.path = candidate
            header = {
                "event": "run",
                "t_ms": 0.0,
                "perf_version": PERF_VERSION,
                "level": self.level_id,
            }
            header.update(meta)
            # 头一行立即落盘：即使这一局中途崩掉，文件也能被汇总命令识别。
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(header, ensure_ascii=False, sort_keys=True) + "\n")
            self.written += 1
        except OSError:
            self._degrade()
            return None
        return self.path

    def close(self, code: str | None = None, **extra) -> None:
        """结束当前一局：写 ``end`` 行并强制落盘（没有开过局时无动作）。

        ``code`` 缺省记 ``closed``：即使调用方只是释放对象，文件也留下明确的收尾行，
        汇总命令不必依赖「最后一条事件的 t_ms」猜时长。``extra`` 只接受可 JSON 化的
        标量（例如 ``explain_calls``），用来给这一局留下交付时要核对的计数。
        """
        if self.path is None:
            return
        self.event("end", code=code if code is not None else "closed", **extra)
        self.flush(force=True)
        self.path = None
        self._buffer = []

    # -- 事件 ---------------------------------------------------------

    def event(self, name: str, **fields) -> None:
        """追加一条事件（缓冲）；写盘失败只停用自己，不抛异常。

        ``name`` 是事件类型；其余关键字字段里可以出现 ``kind`` 之类的业务键，
        但 ``event`` / ``t_ms`` 由本方法决定，外部不可覆盖。
        """
        if not self.recording:
            return
        payload = {"event": str(name), "t_ms": round(self._now_ms(), 3)}
        payload.update(
            {
                key: value
                for key, value in fields.items()
                if value is not None and key not in ("event", "t_ms")
            }
        )
        try:
            self._buffer.append(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        except (TypeError, ValueError):
            return
        now = time.perf_counter()
        if len(self._buffer) >= self.flush_events or (
            self.flush_seconds and now - self._last_flush >= self.flush_seconds
        ):
            self.flush()

    def flush(self, *, force: bool = False) -> None:
        if not self.recording or not self._buffer:
            return
        pending, self._buffer = self._buffer, []
        try:
            with self.path.open("a", encoding="utf-8") as handle:  # type: ignore[union-attr]
                handle.write("\n".join(pending) + "\n")
            self.written += len(pending)
            self._last_flush = time.perf_counter()
        except OSError:
            # 写不进去就不再记录：绝不因为日志影响点击前核对与停止。
            self._degrade()
        except AttributeError:  # pragma: no cover - path 被外部清掉
            self._buffer = []

    def _degrade(self) -> None:
        self.failures += 1
        self.enabled = False
        self.path = None
        self._buffer = []

    def __enter__(self) -> "PerfLog":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


# ---- 汇总 ------------------------------------------------------------------


def load_events(paths) -> list[dict]:
    """读一个或多个 JSONL 文件（损坏行跳过），返回事件列表。"""
    events: list[dict] = []
    for path in paths:
        path = Path(path)
        files = [path] if path.is_file() else sorted(path.rglob("*.jsonl"))
        for item in files:
            try:
                with item.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            record = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(record, dict):
                            events.append(record)
            except OSError:
                continue
    return events


def _flatten(prefix: str, values: dict | None, sink: dict[str, list[float]]) -> None:
    for key, value in (values or {}).items():
        if isinstance(value, (int, float)):
            sink.setdefault(f"{prefix}.{key}", []).append(float(value))


def _add_incremental(sink: dict, block: dict | None) -> None:
    """把一帧（或一批的两帧）的逐格增量判定累加进整局统计（阶段 2B-2）。"""
    if not isinstance(block, dict) or not block:
        return
    sink["with_incremental"] += 1
    reused = int(block.get("reused") or 0)
    sink["tiles_reused"] += reused
    sink["tiles"] += int(block.get("read") or 0) + reused
    if block.get("full"):
        sink["full_frames"] += 1
    audit = block.get("audit")
    if block.get("reason") == "audit":
        sink["audit_frames"] += 1
    if isinstance(audit, dict):
        sink["audit_diffs"] += int(audit.get("diff_tiles") or 0)
    for key, value in (block.get("read_reasons") or {}).items():
        if isinstance(value, (int, float)):
            target = sink["read_reasons"]
            target[str(key)] = target.get(str(key), 0) + int(value)


def _add_advance(sink: dict, block: dict | None) -> None:
    """累加一批「标雷期间提前识别」的结果（阶段 2B-3）。"""
    if not isinstance(block, dict) or not block:
        return
    sink["batches"] += 1
    if block.get("submitted"):
        sink["submitted"] += 1
    sink["used"] += int(block.get("used") or 0)
    sink["candidates"] += int(block.get("candidates") or 0)
    sink["matched"] += int(block.get("matched") or 0)
    sink["mismatched"] += int(block.get("mismatched") or 0)
    sink["extra_captures"] += int(block.get("extra_captures") or 0)
    ready = block.get("source_ready")
    if ready is True:
        sink["source_ready"] += 1
    elif ready is False:
        sink["source_late"] += 1
    detail = str(block.get("detail") or "")
    if detail and detail != "submitted":
        sink["details"][detail] = sink["details"].get(detail, 0) + 1
    declined = block.get("declined")
    if declined:
        sink["declined"][str(declined)] = sink["declined"].get(str(declined), 0) + 1


def legacy_first_press(batch: dict, round_event: dict | None) -> float | None:
    """旧日志（``perf_version == 1``）的首击延迟**估算**（毫秒）。

    口径：``batch.t_ms - round.t_ms - span - tail_confirm`` —— 计划帧识别完成到本批
    最后一次按下之间的那一段。它包含 GUI 调度与日志自身的开销，**不是**屏幕呈现到
    首击的实测值；旧日志里 ``action.t_ms`` 是事后集中写入的时间，不能当按下时刻。
    """
    if round_event is None:
        return None
    if (batch.get("sent") or 0) < 2:
        return None
    ms = batch.get("ms") or {}
    span = float(ms.get("span") or 0.0)
    tail = float(ms.get("tail_confirm") or 0.0)
    started = batch.get("t_ms")
    origin = round_event.get("t_ms")
    if not isinstance(started, (int, float)) or not isinstance(origin, (int, float)):
        return None
    return float(started) - float(origin) - span - tail


def summarize(events: list[dict]) -> dict:
    """把事件汇总成「按关卡」的统计：总时长、批次、点击、每百动作耗时、阶段分位。

    没有 ``end`` 行的局（进程被杀、日志未收尾）用最后一条事件的 ``t_ms`` 计时长，
    不会因此丢掉已记录的数据。旧格式（``perf_version == 1``）没有首击链路标记，
    用 :func:`legacy_first_press` 估算并在结果里标明来源。
    """
    levels: dict[str, dict] = {}
    current: dict | None = None
    last_ms = 0.0
    last_round: dict | None = None

    def finish_run() -> None:
        nonlocal current, last_round
        if current is not None:
            current["run_ms"].append(last_ms)
            current = None
        last_round = None

    for record in events:
        kind = record.get("event")
        if isinstance(record.get("t_ms"), (int, float)):
            last_ms = float(record["t_ms"])
        if kind == "run":
            finish_run()
            level = str(record.get("level") or "unknown")
            entry = levels.setdefault(
                level,
                {
                    "level": level,
                    "runs": 0,
                    "modes": {},
                    "rounds": 0,
                    "batches": 0,
                    "candidates": 0,
                    "planned": 0,
                    "sent": 0,
                    "confirmed": 0,
                    "skipped": 0,
                    "unsent": 0,
                    "statuses": {},
                    "dispositions": {},
                    "stops": {},
                    "end_reasons": {},
                    "conflicts": {},
                    "run_ms": [],
                    "stages": {},
                    "counters": {},
                    "latency": {"explicit": [], "estimated": []},
                    "explain_calls": 0,
                    "versions": set(),
                    # 阶段 2B-1：按用途分开的真实抓图次数、复用命中/失效原因。
                    "captures": {},
                    # 阶段 2B-4：批内逐目标探测的样本数、请求区域与背景快路命中。
                    # 阶段 3A/4A：再记背景候选统计的实际模式（majority/probe/probe-fallback/
                    # unique）与命中/回退次数；旧日志没有这些键时按 0 汇总。
                    "probe": {
                        "samples": 0,
                        "regions": {},
                        "fast": 0,
                        "slow": 0,
                        "modes": {},
                        "probe_hits": 0,
                        "probe_fallbacks": 0,
                    },
                    "reuse": {"hits": 0, "misses": 0, "reasons": {}, "invalidations": {}},
                    "reused_rounds": 0,
                    # 阶段 3A：标题评分复用的请求/命中/失效原因（按轮累加）。
                    "title_cache": {"hits": 0, "misses": 0, "reasons": {}},
                    # 阶段 2B-2：逐格增量识别的整局统计（按帧累加，end 行补全）。
                    "incremental": {
                        "frames": 0,
                        "full_frames": 0,
                        "audit_frames": 0,
                        "audit_diffs": 0,
                        "tiles": 0,
                        "tiles_reused": 0,
                        "modes": {},
                        "read_reasons": {},
                        "invalidations": {},
                        "with_incremental": 0,
                    },
                    # 阶段 2B-3：标雷期间提前识别的整局统计（按批累加，end 行补全）。
                    "advance": {
                        "mode": None,
                        "batches": 0,
                        "submitted": 0,
                        "completed": 0,
                        "cancelled": 0,
                        "late": 0,
                        "errors": 0,
                        "dropped": {},
                        "candidates": 0,
                        "matched": 0,
                        "mismatched": 0,
                        "used": 0,
                        "extra_captures": 0,
                        "source_ready": 0,
                        "source_late": 0,
                        "details": {},
                        "declined": {},
                        "thread_ms": 0.0,
                        "snapshot_mb": 0.0,
                    },
                },
            )
            entry["runs"] += 1
            entry["versions"].add(record.get("perf_version"))
            mode = str(record.get("mode") or "unlabeled")
            entry["modes"][mode] = entry["modes"].get(mode, 0) + 1
            current = entry
            last_ms = 0.0
            continue
        if current is None:
            continue
        if kind == "round":
            current["rounds"] += 1
            current["candidates"] += int(record.get("candidates") or 0)
            current["planned"] += int(record.get("planned") or 0)
            status = str(record.get("status") or "unknown")
            current["statuses"][status] = current["statuses"].get(status, 0) + 1
            _flatten("round", record.get("ms"), current["stages"])
            _flatten("round.recognize", record.get("recognize_ms"), current["stages"])
            _flatten("round.solve", record.get("solve_ms"), current["stages"])
            _flatten("round.counts", record.get("counts"), current["counters"])
            if record.get("reused") is True:
                current["reused_rounds"] += 1
            _add_incremental(current["incremental"], record.get("incremental"))
            cache = record.get("title_cache")
            if isinstance(cache, dict):
                status = cache.get("status")
                if status == "hit":
                    current["title_cache"]["hits"] += 1
                elif status == "miss":
                    current["title_cache"]["misses"] += 1
                    reason = str(cache.get("reason") or "unknown")
                    current["title_cache"]["reasons"][reason] = (
                        current["title_cache"]["reasons"].get(reason, 0) + 1
                    )
            last_round = record
        elif kind == "batch":
            current["batches"] += 1
            current["sent"] += int(record.get("sent") or 0)
            current["skipped"] += int(record.get("skipped") or 0)
            current["unsent"] += int(record.get("unsent") or 0)
            current["confirmed"] += int(record.get("confirmed") or 0)
            for key, value in (record.get("dispositions") or {}).items():
                current["dispositions"][key] = current["dispositions"].get(key, 0) + int(value)
            _flatten("batch", record.get("ms"), current["stages"])
            _flatten("batch.latency", record.get("latency"), current["stages"])
            # 阶段 2B-2：执行前与批尾两帧的识别分项分开记（旧日志没有这两项）。
            _flatten("batch.verify_recognize", record.get("verify_recognize_ms"), current["stages"])
            _flatten("batch.after_recognize", record.get("after_recognize_ms"), current["stages"])
            _add_incremental(current["incremental"], record.get("verify_incremental"))
            _add_incremental(current["incremental"], record.get("after_incremental"))
            advance = record.get("advance")
            _add_advance(current["advance"], advance)
            if isinstance(advance, dict):
                # 只把"耗时"类字段当阶段统计；提交与否、格数这些是计数，不是分位样本。
                _flatten(
                    "batch.advance",
                    {
                        key: advance.get(key)
                        for key in ("thread_ms", "waited_ms", "sample_ms", "classify_ms")
                    },
                    current["stages"],
                )
            reason = record.get("end_reason")
            if reason:
                current["end_reasons"][str(reason)] = (
                    current["end_reasons"].get(str(reason), 0) + 1
                )
            # 首击延迟：有实测标记就用实测值；旧日志退回估算并对未按下的批次不计。
            explicit = None
            if isinstance(record.get("latency"), dict):
                explicit = record["latency"].get("plan_to_first_press")
            if isinstance(explicit, (int, float)):
                current["latency"]["explicit"].append(float(explicit))
            else:
                estimate = legacy_first_press(record, last_round)
                if estimate is not None:
                    current["latency"]["estimated"].append(estimate)
        elif kind == "action":
            # 阶段 2B-4：每次逐目标探测一行 action 事件，``probe_ms`` 是互不重叠的分段。
            probe = record.get("probe_ms")
            if isinstance(probe, dict) and probe:
                _flatten("probe", probe, current["stages"])
                bucket = current["probe"]
                bucket["samples"] += 1
                region = record.get("probe_region")
                if region:
                    bucket["regions"][str(region)] = bucket["regions"].get(str(region), 0) + 1
                fast = record.get("probe_fast")
                if fast == 1:
                    bucket["fast"] += 1
                elif fast == 0:
                    bucket["slow"] += 1
                mode = probe.get("background_mode")
                if mode:
                    bucket["modes"][str(mode)] = bucket["modes"].get(str(mode), 0) + 1
                probe_flag = probe.get("background_probe")
                if probe_flag == 1:
                    bucket["probe_hits"] += 1
                elif probe_flag == 0:
                    bucket["probe_fallbacks"] += 1
        elif kind == "conflict":
            stage = str(record.get("stage") or "unknown")
            current["conflicts"][stage] = current["conflicts"].get(stage, 0) + 1
        elif kind == "end":
            current["stops"][str(record.get("code") or "unknown")] = (
                current["stops"].get(str(record.get("code") or "unknown"), 0) + 1
            )
            if isinstance(record.get("explain_calls"), int):
                current["explain_calls"] += int(record["explain_calls"])
            for key, value in (record.get("captures") or {}).items():
                if isinstance(value, (int, float)):
                    current["captures"][str(key)] = (
                        current["captures"].get(str(key), 0) + int(value)
                    )
            reuse = record.get("reuse") or {}
            for key in ("hits", "misses"):
                if isinstance(reuse.get(key), (int, float)):
                    current["reuse"][key] += int(reuse[key])
            for bucket in ("reasons", "invalidations"):
                for key, value in (reuse.get(bucket) or {}).items():
                    if isinstance(value, (int, float)):
                        target = current["reuse"][bucket]
                        target[str(key)] = target.get(str(key), 0) + int(value)
            incremental = record.get("incremental") or {}
            for key in ("frames", "full_frames", "audit_frames", "audit_diffs", "tiles",
                        "tiles_reused"):
                if isinstance(incremental.get(key), (int, float)):
                    current["incremental"][key] = int(incremental[key])
            for bucket in ("read_reasons", "invalidations"):
                for key, value in (incremental.get(bucket) or {}).items():
                    if isinstance(value, (int, float)):
                        target = current["incremental"][bucket]
                        target[str(key)] = target.get(str(key), 0) + int(value)
            for key, value in (incremental.get("skip_reasons") or {}).items():
                # ``reused`` 是"跳过"的总计，已经体现在 tiles_reused 里，这里只留形成原因。
                if str(key) == "reused" or not isinstance(value, (int, float)):
                    continue
                target = current["incremental"]["read_reasons"]
                target[str(key)] = target.get(str(key), 0) + int(value)
            mode = incremental.get("mode")
            if mode:
                current["incremental"]["modes"][str(mode)] = (
                    current["incremental"]["modes"].get(str(mode), 0) + 1
                )
            advance = record.get("advance") or {}
            if advance:
                bucket = current["advance"]
                bucket["mode"] = advance.get("mode") or bucket["mode"]
                for key in ("submitted", "completed", "cancelled", "late", "errors",
                            "harvested", "matched", "mismatched"):
                    if isinstance(advance.get(key), (int, float)):
                        bucket[key] = int(advance[key])
                for key in ("thread_ms", "snapshot_mb"):
                    if isinstance(advance.get(key), (int, float)):
                        bucket[key] = round(float(advance[key]), 3)
                for name in ("dropped",):
                    for key, value in (advance.get(name) or {}).items():
                        if isinstance(value, (int, float)):
                            bucket[name][str(key)] = int(value)
            finish_run()
    finish_run()
    summary = []
    for entry in levels.values():
        stages = {}
        for name, values in entry["stages"].items():
            p50, p95 = percentiles(values)
            stages[name] = {
                "n": len(values),
                "p50": round(p50, 3),
                "p95": round(p95, 3),
                "max": round(max(values), 3),
            }
        counters = {
            name: int(round(statistics.mean(values))) if values else 0
            for name, values in entry["counters"].items()
        }
        game_ms = sum(entry["run_ms"]) / 1000.0 if entry["run_ms"] else 0.0
        per100 = (game_ms / entry["confirmed"] * 100.0) if entry["confirmed"] else None
        bottleneck = None
        for name in TOP_LEVEL_STAGES:
            item = stages.get(name)
            if item is None:
                continue
            if bottleneck is None or item["p50"] > stages[bottleneck]["p50"]:
                bottleneck = name
        shared = 0.0
        if bottleneck is not None:
            total = sum(stages[name]["p50"] for name in TOP_LEVEL_STAGES if name in stages)
            shared = stages[bottleneck]["p50"] / total if total else 0.0
        first_press: dict = {}
        for source, values in (
            ("explicit", entry["latency"]["explicit"]),
            ("estimated", entry["latency"]["estimated"]),
        ):
            if not values:
                continue
            p50, p95 = percentiles(values)
            first_press[source] = {
                "n": len(values),
                "p50": round(p50, 3),
                "p95": round(p95, 3),
                "max": round(max(values), 3),
            }
        summary.append(
            {
                "level": entry["level"],
                "runs": entry["runs"],
                "modes": entry["modes"],
                "versions": sorted(v for v in entry["versions"] if v is not None),
                "rounds": entry["rounds"],
                "batches": entry["batches"],
                "candidates": entry["candidates"],
                "planned": entry["planned"],
                "sent": entry["sent"],
                "confirmed": entry["confirmed"],
                "skipped": entry["skipped"],
                "unsent": entry["unsent"],
                "game_s": round(game_ms, 3),
                "per100_s": None if per100 is None else round(per100, 3),
                "statuses": entry["statuses"],
                "dispositions": entry["dispositions"],
                "stops": entry["stops"],
                "end_reasons": entry["end_reasons"],
                "conflicts": entry["conflicts"],
                "explain_calls": entry["explain_calls"],
                "captures": entry["captures"],
                "probe": {
                    "samples": entry["probe"]["samples"],
                    "regions": dict(entry["probe"]["regions"]),
                    "fast": entry["probe"]["fast"],
                    "slow": entry["probe"]["slow"],
                    "modes": dict(entry["probe"].get("modes") or {}),
                    "probe_hits": int(entry["probe"].get("probe_hits") or 0),
                    "probe_fallbacks": int(entry["probe"].get("probe_fallbacks") or 0),
                },
                "reuse": {
                    "hits": entry["reuse"]["hits"],
                    "misses": entry["reuse"]["misses"],
                    "reasons": entry["reuse"]["reasons"],
                    "invalidations": entry["reuse"]["invalidations"],
                },
                "title_cache": {
                    "hits": entry["title_cache"]["hits"],
                    "misses": entry["title_cache"]["misses"],
                    "reasons": dict(entry["title_cache"]["reasons"]),
                },
                "reused_rounds": entry["reused_rounds"],
                "incremental": {
                    key: (dict(value) if isinstance(value, dict) else value)
                    for key, value in entry["incremental"].items()
                },
                "advance": {
                    key: (dict(value) if isinstance(value, dict) else value)
                    for key, value in entry["advance"].items()
                },
                "first_press": first_press,
                "stages": stages,
                "counters": counters,
                "bottleneck": None
                if bottleneck is None
                else {
                    "stage": bottleneck,
                    "p50": stages[bottleneck]["p50"],
                    "share": round(shared, 3),
                },
            }
        )
    summary.sort(key=lambda item: item["level"])
    return {"levels": summary, "events": len(events)}


def format_summary(summary: dict) -> str:
    """人类可读的汇总表（每关卡一段）。"""
    lines: list[str] = []
    totals = {"game_s": 0.0, "confirmed": 0, "sent": 0, "batches": 0}
    for item in summary.get("levels", []):
        lines.append(f"关卡 {item['level']}（{item['runs']} 局，模式 {item['modes']}）")
        lines.append(
            f"  总时长 {item['game_s']:.1f}s"
            f" | 轮次 {item['rounds']}"
            f" | 批次 {item['batches']}"
            f" | 有效点击 {item['sent']}"
            f" | 已确认 {item['confirmed']}"
            f" | 跳过 {item['skipped']}"
            f" | 未发 {item['unsent']}"
        )
        if item["per100_s"] is not None:
            lines.append(
                f"  每 100 个已确认动作 {item['per100_s']:.1f}s"
                f"（候选 {item['candidates']} / 计划 {item['planned']}）"
            )
        first_press = item.get("first_press") or {}
        if first_press:
            for source, label in (
                ("explicit", "实测"),
                ("estimated", "旧日志估算"),
            ):
                data = first_press.get(source)
                if not data:
                    continue
                lines.append(
                    f"  计划到首击（{label}，n={data['n']}）："
                    f"P50 {data['p50']:.0f}ms / P95 {data['p95']:.0f}ms"
                    f"（最大 {data['max']:.0f}ms）"
                    + (
                        "；旧日志没有链路标记，口径为 batch.t_ms − round.t_ms − span − tail"
                        if source == "estimated"
                        else ""
                    )
                )
        if first_press.get("explicit"):
            data = first_press["explicit"]
            lines.append(
                f"  首击分布按实测标记统计：{data['n']} 个批次按下过；"
                "未按下的批次不计入"
            )
        counters = item.get("counters") or {}
        if counters:
            lines.append(
                "  求解计数（均值）："
                + "，".join(f"{key}={value}" for key, value in sorted(counters.items()))
            )
        stages = item.get("stages") or {}
        if stages:
            lines.append("  阶段 P50/P95（毫秒，n=样本数；标注“嵌套”的重叠，不能相加）")
            name_width = max(len(name) for name in stages) + 2
            for name in [*STAGE_ORDER, *sorted(set(stages) - set(STAGE_ORDER))]:
                if name not in stages:
                    continue
                data = stages[name]
                nested = "（嵌套）" if name in NESTED_STAGES or name.count(".") >= 2 else ""
                lines.append(
                    f"    {name.ljust(name_width)}{data['p50']:>9.1f} / {data['p95']:>9.1f}"
                    f"   n={data['n']}{nested}"
                )
        bottleneck = item.get("bottleneck")
        if bottleneck:
            lines.append(
                f"  主要瓶颈：{bottleneck['stage']}"
                f"（P50 {bottleneck['p50']:.1f}ms，占整轮主阶段 {bottleneck['share'] * 100:.0f}%）"
            )
        if item.get("stops"):
            lines.append(f"  停止原因：{item['stops']}")
        if item.get("end_reasons"):
            lines.append(f"  批次结束原因：{item['end_reasons']}")
        if item.get("conflicts"):
            lines.append(f"  整帧冲突：{item['conflicts']}（细节见 conflict 事件）")
        if item.get("explain_calls"):
            lines.append(
                f"  解释/复证调用：{item['explain_calls']}（自动流程应为 0）"
            )
        captures = item.get("captures") or {}
        if captures:
            lines.append(
                "  整帧抓图（按用途）："
                + "，".join(f"{key}={value}" for key, value in sorted(captures.items()))
            )
        probe = item.get("probe") or {}
        samples = int(probe.get("samples") or 0)
        if samples:
            regions = probe.get("regions") or {}
            region_text = "，".join(f"{key}×{value}" for key, value in sorted(regions.items()))
            lines.append(
                f"  逐目标探测：{samples} 次（请求区域 {region_text or '未知'}），"
                f"背景快路命中 {int(probe.get('fast') or 0)} / 回落 "
                f"{int(probe.get('slow') or 0)}"
            )
            modes = probe.get("modes") or {}
            if modes:
                mode_text = "，".join(f"{key}={value}" for key, value in sorted(modes.items()))
                lines.append(
                    f"  背景统计模式：{mode_text}；候选命中 "
                    f"{int(probe.get('probe_hits') or 0)} / 回退 "
                    f"{int(probe.get('probe_fallbacks') or 0)}"
                )
        reuse = item.get("reuse") or {}
        hits, misses = int(reuse.get("hits") or 0), int(reuse.get("misses") or 0)
        if hits or misses:
            total = hits + misses
            rate = (hits / total * 100.0) if total else 0.0
            lines.append(
                f"  复用批尾快照：命中 {hits} / 失效 {misses}"
                f"（复用率 {rate:.0f}%，复用轮次 {item.get('reused_rounds', 0)}）"
            )
            for bucket, label in (
                ("reasons", "失效原因"),
                ("invalidations", "被作废"),
            ):
                values = reuse.get(bucket) or {}
                if values:
                    lines.append(
                        f"    {label}："
                        + "，".join(f"{key}={value}" for key, value in sorted(values.items()))
                    )
        title_cache = item.get("title_cache") or {}
        title_hits = int(title_cache.get("hits") or 0)
        title_misses = int(title_cache.get("misses") or 0)
        if title_hits or title_misses:
            total = title_hits + title_misses
            lines.append(
                f"  标题评分复用：命中 {title_hits} / 请求 {total}"
                f"（{title_hits / total * 100.0:.0f}%）"
            )
            reasons = title_cache.get("reasons") or {}
            if reasons:
                lines.append(
                    "    失效原因："
                    + "，".join(f"{key}={value}" for key, value in sorted(reasons.items()))
                )
        if item.get("dispositions"):
            lines.append(f"  动作处置：{item['dispositions']}")
        inc = item.get("incremental") or {}
        if inc.get("tiles"):
            tiles = max(1, int(inc["tiles"]))
            rate = int(inc.get("tiles_reused") or 0) / tiles * 100.0
            frames = max(1, int(inc.get("frames") or 0))
            fallback = int(inc.get("full_frames") or 0) / frames * 100.0
            modes = "，".join(f"{key}={value}" for key, value in sorted((inc.get("modes") or {}).items()))
            lines.append(
                f"  逐格增量识别：沿用 {int(inc.get('tiles_reused') or 0)} / {tiles} 格"
                f"（{rate:.0f}%），整帧全读 {int(inc.get('full_frames') or 0)} / {frames} 帧"
                f"（回退率 {fallback:.0f}%）"
                + (f"，模式 {modes}" if modes else "")
            )
            if inc.get("audit_frames") or inc.get("audit_diffs"):
                lines.append(
                    f"    抽检 {int(inc.get('audit_frames') or 0)} 次，"
                    f"沿用与全读不一致 {int(inc.get('audit_diffs') or 0)} 格"
                )
            reasons = inc.get("read_reasons") or {}
            if reasons:
                lines.append(
                    "    重读原因："
                    + "，".join(f"{key}={value}" for key, value in sorted(reasons.items()))
                )
            invalid = inc.get("invalidations") or {}
            if invalid:
                lines.append(
                    "    缓存作废："
                    + "，".join(f"{key}={value}" for key, value in sorted(invalid.items()))
                )
        adv = item.get("advance") or {}
        if adv.get("batches") or adv.get("submitted"):
            lines.append(
                f"  标雷期间提前识别：{int(adv.get('batches') or 0)} 批参与，"
                f"提交 {int(adv.get('submitted') or 0)} / 完成 {int(adv.get('completed') or 0)}"
                f" / 取消 {int(adv.get('cancelled') or 0)} / 迟到 {int(adv.get('late') or 0)}"
                f"，沿用 {int(adv.get('used') or 0)} 格"
                f"（候选 {int(adv.get('candidates') or 0)}，核对不符 "
                f"{int(adv.get('mismatched') or 0)}），额外抓图 "
                f"{int(adv.get('extra_captures') or 0)}"
            )
            ready, late = int(adv.get("source_ready") or 0), int(adv.get("source_late") or 0)
            if ready or late:
                lines.append(
                    f"    源帧里最后一次翻开已生效 {ready} 批 / 尚未生效 {late} 批"
                    "（后者那一格末击后按像素重读，不影响正确性）"
                )
            for bucket, label in (("details", "未提交与放弃"), ("declined", "候选被拒"), ("dropped", "丢弃")):
                values = adv.get(bucket) or {}
                if values:
                    lines.append(
                        f"    {label}："
                        + "，".join(f"{key}={value}" for key, value in sorted(values.items()))
                    )
        lines.append("")
        totals["game_s"] += item["game_s"]
        totals["confirmed"] += item["confirmed"]
        totals["sent"] += item["sent"]
        totals["batches"] += item["batches"]
    if not lines:
        return "没有找到性能日志（.local-data/perf/**/*.jsonl）。"
    overall = (totals["game_s"] / totals["confirmed"] * 100.0) if totals["confirmed"] else None
    lines.append(
        f"合计：{totals['game_s']:.1f}s / {totals['batches']} 批次 / "
        f"{totals['sent']} 次点击（已确认 {totals['confirmed']}）"
        + (f"，每 100 个已确认动作 {overall:.1f}s" if overall is not None else "")
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """``python -m tametsi.live.perf [路径...] [--json]``：按关卡汇总性能日志。"""
    import argparse

    parser = argparse.ArgumentParser(
        description="汇总 Tametsi 性能日志（默认读 .local-data/perf/）"
    )
    parser.add_argument("paths", nargs="*", help="JSONL 文件或目录；默认 .local-data/perf/")
    parser.add_argument("--json", action="store_true", help="输出原始 JSON 汇总")
    args = parser.parse_args(argv)
    targets = [Path(item) for item in args.paths] or [DEFAULT_PERF_ROOT]
    events = load_events(targets)
    summary = summarize(events)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_summary(summary))
    return 0


__all__ = [
    "DEFAULT_PERF_ROOT",
    "DISABLE_FILE",
    "ENV_FLAG",
    "PERF_VERSION",
    "PerfLog",
    "format_summary",
    "load_events",
    "main",
    "percentiles",
    "summarize",
]


if __name__ == "__main__":
    raise SystemExit(main())
