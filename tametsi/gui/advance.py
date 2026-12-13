"""主线胜利后的切关与 Extra 连续推进（阶段 4A）。

主线 1–99：胜利后点右侧下一关按钮，按 ``preset:<编号>`` 绑定。
主线 100：胜利后点左上返回三角形一次，等待菜单过场，再点右侧 Extra 首格（idx=0）。
Extra：第 i 局胜利后同样返回再点 i+1；idx=59 胜利后停 F9，保留终局，不再点击。

导航只用整数 ``idx`` 作为事实来源：固定 10 行 × 6 列、行优先，坐标全部由纯函数算出。
选关页**不做任何视觉判断**：不识别菜单文字、颜色、完成状态或按钮，只做可取消的固定
等待；进入棋盘后才读左下角标题并逐个候选试绑。

所有点击都经过窗口身份、前台、画布与坐标 guard；取消后不再派发、不再替换会话。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from threading import Event
from typing import Iterable

from ..live.binding import make_title_probe
from ..live.calibration import CalibrationError, calibrate_auto
from ..live.catalog import resolve_layout
from ..live.input import send_click
from ..live.victory import background_victory, victory_visible
from ..live.window import capture_canvas, find_window, foreground_hwnd, require_press_target
from .live import LiveError, LiveSession

#: Extra 选关网格：10 行 × 6 列，行优先。内部 idx 为 0–59。
ROWS, COLS = 10, 6
EXTRA_COUNT = ROWS * COLS
#: 画布内坐标（1024×768，已扣截图边框与标题栏）；运行时经 ``CanvasGeometry.point`` 转到屏幕。
RETURN_POINT = (20, 20)
_EXTRA_X0, _EXTRA_Y0, _EXTRA_STEP = 643.5, 165.5, 43.75
#: 返回后与选中目标后各等待多久（秒）；选关页不做视觉判断，只用固定等待。
RETURN_WAIT = 1.0
SELECT_WAIT = 1.0
#: 进入棋盘后的标题识别：最多几帧、帧间隔、连续多少帧同第一名才算稳定。
MAX_TITLE_FRAMES = 8
TITLE_INTERVAL = 0.35
STABLE_FRAMES = 2
#: 日志只列前五名，试绑可以继续到目录末尾。
DISPLAY_LIMIT = 5
#: 分数差在这个范围内视为“结构相近”，同时通过时要停，不能只凭菜单位置放行。
AMBIGUITY_GAP = 0.05


def extra_cell(idx: int) -> tuple[int, int]:
    """``idx`` → ``(行, 列)``（都从 0 开始）；越界抛 ``ValueError``。"""
    if not isinstance(idx, int) or not 0 <= idx < EXTRA_COUNT:
        raise ValueError(f"Extra 索引必须在 0–{EXTRA_COUNT - 1}，收到 {idx!r}")
    return divmod(idx, COLS)


def extra_point(idx: int) -> tuple[int, int]:
    """``idx`` 的格子中心（画布内坐标，四舍五入到整数像素）。"""
    row, col = extra_cell(idx)
    return (
        round(_EXTRA_X0 + _EXTRA_STEP * col),
        round(_EXTRA_Y0 + _EXTRA_STEP * row),
    )


def extra_index(x: float, y: float) -> int | None:
    """画布内坐标逆映射到 ``idx``；不在网格范围内返回 ``None``。"""
    col = round((float(x) - _EXTRA_X0) / _EXTRA_STEP)
    row = round((float(y) - _EXTRA_Y0) / _EXTRA_STEP)
    if not (0 <= row < ROWS and 0 <= col < COLS):
        return None
    return row * COLS + col


def next_level(puzzle_id: str) -> int | None:
    """主线 1–99 的下一关编号；100、额外关或无法解析时为 ``None``。"""
    digits = puzzle_id.removeprefix("MAIN")
    if digits == puzzle_id or not digits.isdigit() or not 1 <= int(digits) < 100:
        return None
    return int(digits) + 1


def level_kind(puzzle_id: str) -> str:
    """主线条目按 ``MAIN`` 前缀区分；其余都按额外关处理。"""
    return "main" if puzzle_id.startswith("MAIN") else "extra"


def next_route(puzzle_id: str, current_idx: int | None = None) -> tuple[str, int | None] | None:
    """一局胜利后该去哪：``("main", 编号)`` / ``("extra", idx)`` / ``None`` 表示结束。

    纯函数，不读文件也不发输入。``MAIN100`` 固定去 Extra 首格，绝不先加 1。
    """
    number = next_level(puzzle_id)
    if number is not None:
        return ("main", number)
    if puzzle_id == "MAIN100":
        return ("extra", 0)
    if current_idx is not None and 0 <= current_idx < EXTRA_COUNT - 1:
        return ("extra", current_idx + 1)
    return None


@dataclass
class AdvanceState:
    """跨 ``LiveSession`` 的导航状态：当前索引、待进入索引、阶段、来源绑定与窗口身份。

    只在目标绑定通过、且被当前 GUI generation 接受后提交 ``current_idx``。手动换关、
    重绑或断开由界面调用 :meth:`reset` 清掉不再可信的索引。
    """

    mode: str | None = None
    current_idx: int | None = None
    pending_idx: int | None = None
    phase: str | None = None
    source_id: str | None = None
    hwnd: int | None = None
    pid: int | None = None

    def reset(self) -> None:
        self.mode = None
        self.current_idx = None
        self.pending_idx = None
        self.phase = None
        self.source_id = None
        self.hwnd = None
        self.pid = None

    def attach(self, session: LiveSession, *, index: int | None = None) -> None:
        """记录“这一段连续推进从哪一关开始”；额外关同时记录当前 idx。"""
        self.mode = level_kind(session.puzzle.id)
        self.current_idx = index if index is not None else None
        self.pending_idx = None
        self.phase = "idle"
        self.source_id = session.puzzle.id
        window = session.window
        self.hwnd = None if window is None else window.hwnd
        self.pid = None if window is None else window.pid

    def matches(self, session: LiveSession | None) -> bool:
        """会话是否仍是最初绑定、且窗口身份未变（索引仍可信）。"""
        if session is None or session.puzzle is None or session.window is None:
            return False
        return (
            self.source_id == session.puzzle.id
            and self.hwnd == session.window.hwnd
            and self.pid == session.window.pid
        )

    def plan(self, session: LiveSession) -> tuple[str, int | None] | None:
        """按当前会话与索引给出下一跳；额外关必须来源与窗口都匹配才沿用它。"""
        kind = level_kind(session.puzzle.id)
        if kind == "extra":
            if not self.matches(session) or self.current_idx is None:
                return None
            return next_route(session.puzzle.id, self.current_idx)
        return next_route(session.puzzle.id, None)

    def begin(self, route: tuple[str, int | None]) -> None:
        """记下待进入的索引（不提交）；重试同一个目标不会累加。"""
        self.pending_idx = route[1] if route[0] == "extra" else None
        self.phase = "advancing"

    def commit(self, session: LiveSession) -> None:
        """目标绑定通过并被界面接受后提交：``current_idx`` 只在这里前进一步。"""
        if session.puzzle is None:
            return
        if self.pending_idx is not None:
            self.current_idx = self.pending_idx
            self.pending_idx = None
            self.mode = "extra"
        self.phase = "bound"
        self.source_id = session.puzzle.id
        window = session.window
        self.hwnd = None if window is None else window.hwnd
        self.pid = None if window is None else window.pid

    def pause(self) -> None:
        """F9 在过场中停止：保留索引与待进入目标，允许只补未发送的部分。"""
        if self.phase == "advancing":
            self.phase = "paused"

    def stop(self) -> None:
        """连续推进结束（例如最后一格已通过）：不再有待进入目标。"""
        self.phase = "stopped"


def _wait_cancelled(event: Event, delay: float) -> bool:
    """可取消等待；返回 ``True`` 表示已取消。"""
    return event.wait(delay) or event.is_set()


def _say(notify, text: str) -> None:
    """把导航阶段送回界面线程（``notify`` 由 GUI 提供，测试可省略）。"""
    if notify is not None:
        try:
            notify(text)
        except Exception:  # noqa: BLE001 - 界面提示失败不能影响导航
            pass


# ---- 评分累计（纯函数）----------------------------------------------------


def accumulate_extra_scores(accum: dict[str, dict], candidates: Iterable[dict]) -> None:
    """把一帧的候选并入累计表：次数、总分、最高分。"""
    for candidate in candidates:
        key = str(candidate.get("id"))
        item = accum.get(key)
        if item is None:
            item = {
                "id": key,
                "title": candidate.get("title"),
                "kind": candidate.get("kind"),
                "spec": candidate.get("spec"),
                "label": candidate.get("label"),
                "count": 0,
                "sum": 0.0,
                "best": 0.0,
            }
            accum[key] = item
        score = float(candidate.get("score") or 0.0)
        item["count"] += 1
        item["sum"] += score
        item["best"] = max(float(item["best"]), score)


def rank_extra_candidates(accum: dict[str, dict]) -> list[dict]:
    """按平均分、出现次数与最高分排序；相同则按 ID，保证确定性。"""
    ranked = []
    for item in accum.values():
        count = max(1, int(item["count"]))
        ranked.append(
            {
                **item,
                "score": round(float(item["sum"]) / count, 6),
            }
        )
    ranked.sort(key=lambda item: (-item["score"], -int(item["count"]), -item["best"], item["id"]))
    return ranked


def candidate_problem(event: dict) -> str | None:
    """试绑结果的拒绝原因；``None`` 表示通过。

    只接受：结构核对 ``ok``、可靠标题不与候选冲突、且这一帧有可核对的结构基线。
    低置信标题本身不是拒绝理由（候选召回与可靠身份结论分开）。
    """
    verification = event.get("verification") or {}
    if not verification.get("ok"):
        checks = "；".join(verification.get("checks") or ()) or "结构核对未通过"
        return checks
    title = verification.get("title") or {}
    if title.get("reliable") and not title.get("match"):
        return f"可靠标题指向「{title.get('top_label')}」（{title.get('top_id')}）"
    identity = event.get("identity") or {}
    if not (identity.get("clue_values") or identity.get("opened_ids")):
        return "没有可核对的结构（线索与已翻格都为空）"
    return None


@dataclass
class Advance:
    """主线 1–99 的单次切关：点右侧下一关并按主线编号绑定。"""

    number: int
    cancelled: Event = field(default_factory=Event)
    clicked: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def started(self) -> bool:
        return self.clicked

    @property
    def route(self) -> tuple[str, int]:
        return ("main", self.number)

    def run(self, session: LiveSession, *, notify=None) -> LiveSession | None:
        if not session.options.execute or not session.bound or not session.window:
            raise LiveError("需要先绑定可执行的主线关卡")
        if next_level(session.puzzle.id) != self.number:
            raise LiveError("当前绑定已变化，停止推进")
        spec = f"preset:{self.number}"
        puzzle = resolve_layout(spec, game_dir=session.game_dir)
        window = session.window
        size = session.backend.canvas_size
        offset = session.backend.canvas_offset

        def capture():
            current = find_window(hwnd=window.hwnd)
            if current.pid != window.pid or foreground_hwnd() != window.hwnd:
                raise LiveError("游戏窗口变化或失去前台，停止推进")
            frame, geometry = capture_canvas(current, size, offset=offset, focus=False, settle=0)
            return current, frame, geometry

        if not self.clicked:
            _say(notify, f"等待第 {self.number - 1} 关胜利画面")
            # 棋盘刚刚解完时，等待胜利背景和右侧按钮都出现。
            for _ in range(20):
                if _wait_cancelled(self.cancelled, 0.2):
                    return None
                _, frame, _ = capture()
                if victory_visible(frame):
                    break
            else:
                raise LiveError("未确认胜利和下一关按钮，未点击")
            _say(notify, f"点击下一关，等待第 {self.number} 关")
            # Drawer.drawWonButton 三角形的重心。
            point = (size[0] - 200 / 3, size[1] / 2)
            _, _, geometry = capture()
            screen = geometry.point(*point)

            def guard():
                require_press_target(window, *screen, canvas_size=size, canvas_offset=offset,
                                     expect_canvas=point)
                if self.cancelled.is_set():
                    raise LiveError("已停止推进，未点击下一关")

            send_click(*screen, guard=guard)
            self.clicked = True
            self.notes.append(f"主线 {self.number}：下一关按钮 画布 {point} → 屏幕 {screen}")

        # 过场只重试截图和匹配。即使中途停止再恢复也不重复按下一关。
        reason = "仍停留在胜利页"
        _say(notify, f"等待第 {self.number} 关棋盘")
        for attempt in range(8):
            if _wait_cancelled(self.cancelled, 1.0 if attempt == 0 else 0.35):
                return None
            current, frame, geometry = capture()
            if victory_visible(frame):
                continue
            probe = session.title_probe(frame) if session.title_probe else {}
            candidates = probe.get("candidates") or []
            if probe.get("reliable") and candidates and candidates[0]["id"] != puzzle.id:
                reason = f"当前标题为 {candidates[0]['label']}"
                continue
            # 不能以旧标定缓存是否存在判断新棋盘是否已加载。
            try:
                fit = calibrate_auto(puzzle, frame)
            except CalibrationError as exc:
                reason = str(exc)
                continue
            if not fit.validation.get("ok"):
                reason = "新棋盘几何尚未对齐"
                continue
            if self.cancelled.is_set():
                return None
            _say(notify, f"绑定主线第 {self.number} 关")
            new = LiveSession(replace(session.options, calibration=None, puzzle_path=None))
            new.connected = True
            new.game_dir, new.window = session.game_dir, current
            new.frame_image, new.canvas_geometry = frame, geometry
            new.title_probe = session.title_probe
            event = new.bind_layout(spec, capture=False)
            check = event["verification"]
            title = check.get("title") or {}
            if title.get("reliable") and not title.get("match"):
                raise LiveError(f"目标第 {self.number} 关与当前标题冲突，停止推进")
            if check["ok"] and new.identity is not None and not self.cancelled.is_set():
                self.notes.append(f"主线第 {self.number} 关已绑定")
                return new
            reason = "；".join(check["checks"]) or "未能核对棋盘"
        raise LiveError(f"未匹配到第 {self.number} 关，已停止推进。{reason}")


@dataclass
class ExtraAdvance:
    """一次 Extra 切换：返回选关 → 点目标格 → 读标题 → 同帧逐候选试绑。

    阶段串成 ``victory → return → select → title → bound``；返回与选关两次点击各最多
    发送一次。停止后再按 F9 复用同一任务，只继续尚未发送的部分。
    """

    target_idx: int
    source_id: str | None = None
    board_confirmed: bool = False
    cancelled: Event = field(default_factory=Event)
    phase: str = "victory"
    return_sent: bool = False
    select_sent: bool = False
    notes: list[str] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    attempts: int = 0

    @property
    def started(self) -> bool:
        return self.return_sent or self.select_sent

    @property
    def route(self) -> tuple[str, int]:
        return ("extra", self.target_idx)

    # -- 主流程 ---------------------------------------------------------

    def run(self, session: LiveSession, *, catalog=None, scorer=None, notify=None) -> LiveSession | None:
        if not 0 <= self.target_idx < EXTRA_COUNT:
            raise LiveError(f"Extra 目标索引越界：{self.target_idx}")
        if not session.options.execute or not session.bound or not session.window:
            raise LiveError("需要先绑定可执行的关卡")
        if self.source_id is not None and session.puzzle.id != self.source_id:
            raise LiveError("当前绑定已变化，停止推进")
        window = session.window
        size = session.backend.canvas_size
        offset = session.backend.canvas_offset

        def capture():
            current = find_window(hwnd=window.hwnd)
            if current.pid != window.pid or foreground_hwnd() != window.hwnd:
                raise LiveError("游戏窗口变化或失去前台，停止推进")
            frame, geometry = capture_canvas(current, size, offset=offset, focus=False, settle=0)
            return current, frame, geometry

        def press(point: tuple[int, int], why: str) -> None:
            _current, _frame, geometry = capture()
            screen = geometry.point(*point)

            def guard():
                require_press_target(window, *screen, canvas_size=size, canvas_offset=offset,
                                     expect_canvas=point)
                if self.cancelled.is_set():
                    raise LiveError("已停止推进，未点击")

            send_click(*screen, guard=guard)
            row, col = extra_cell(self.target_idx) if why != "返回选关" else (None, None)
            detail = (
                f"{why}：画布 {point} → 屏幕 {screen}"
                if row is None
                else f"{why}：第 {row + 1} 行第 {col + 1} 列，画布 {point} → 屏幕 {screen}"
            )
            self.notes.append(detail)

        if self.phase == "victory":
            _say(notify, "Extra：等待胜利画面")
            for _ in range(20):
                if _wait_cancelled(self.cancelled, 0.2):
                    return None
                _, frame, _ = capture()
                # 返回选关无需右侧箭头。只有上轮已经判胜，才允许用新帧的胜利背景复核。
                if victory_visible(frame) or (
                    self.board_confirmed and background_victory(frame, session.puzzle, session.calibration)
                ):
                    break
            else:
                raise LiveError("未确认胜利和选关入口，未点击")
            self.phase = "return"

        if self.phase == "return":
            if not self.return_sent:
                _say(notify, "Extra：返回选关页")
                press(RETURN_POINT, "返回选关")
                self.return_sent = True
            self.phase = "select"
            if _wait_cancelled(self.cancelled, RETURN_WAIT):
                return None

        if self.phase == "select":
            if not self.select_sent:
                row, col = extra_cell(self.target_idx)
                _say(notify, f"Extra：选中第 {row + 1} 行第 {col + 1} 列")
                press(extra_point(self.target_idx), "选中 Extra")
                self.select_sent = True
            self.phase = "title"
            if _wait_cancelled(self.cancelled, SELECT_WAIT):
                return None

        return self._identify_and_bind(session, capture, catalog, scorer, notify)

    # -- 进关后的标题识别与试绑 -----------------------------------------

    def _identify_and_bind(self, session, capture, catalog, scorer, notify=None) -> LiveSession | None:
        entries = [
            entry for entry in (catalog.entries if catalog is not None else ())
            if entry.kind == "extra"
        ]
        if not entries:
            raise LiveError("关卡目录里没有额外关，停止推进")
        if scorer is None:
            scorer = make_title_probe(catalog=catalog, kind="extra", limit=len(entries),
                                      lenient=True)
        if scorer is None:
            raise LiveError("没有可用的标题识别（目录或字体不可用），停止推进")

        accum: dict[str, dict] = {}
        frozen = None
        tops: list[str | None] = []
        frames = 0
        _say(notify, "Extra：读取棋盘标题")
        while frames < MAX_TITLE_FRAMES:
            if self.cancelled.is_set():
                return None
            current, frame, geometry = capture()
            frames += 1
            if victory_visible(frame):
                self.notes.append("进入棋盘前仍是胜利过场，等待下一帧")
                if _wait_cancelled(self.cancelled, TITLE_INTERVAL):
                    return None
                continue
            probe = scorer(frame)
            candidates = list(probe.get("candidates") or ())
            if not candidates:
                reason = probe.get("reason_code") or probe.get("reason") or "未读到标题"
                if reason == "no-candidate" and probe.get("region") == "left" and not accum:
                    # 有左侧文字但分数全部过低。重试耗尽后可以用这一帧做结构核验。
                    frozen = (current, frame, geometry)
                self.notes.append(f"第 {frames} 帧没有额外关标题候选（{reason}），继续等待")
                if _wait_cancelled(self.cancelled, TITLE_INTERVAL):
                    return None
                continue
            accumulate_extra_scores(accum, candidates)
            frozen = (current, frame, geometry)
            ranked = rank_extra_candidates(accum)
            top = None if not ranked else ranked[0]["id"]
            tops.append(top)
            if probe.get("reliable") and ranked:
                break
            if len(tops) >= STABLE_FRAMES and len(set(tops[-STABLE_FRAMES:])) == 1:
                break
            if _wait_cancelled(self.cancelled, TITLE_INTERVAL):
                return None

        if frozen is None:
            raise LiveError("进入棋盘后没有读到额外关标题，已停止推进")
        self.candidates = rank_extra_candidates(accum)
        self.notes.append(
            "标题候选：" + "、".join(
                f"{item['id']}={item['score']:.3f}（{item['count']} 帧）"
                for item in self.candidates[:DISPLAY_LIMIT]
            )
        )
        if self.cancelled.is_set():
            return None
        result = self._trial_bind(session, frozen, catalog, notify)
        if result is not None:
            self.notes.append(
                f"导航完成：共读 {frames} 帧标题，试绑 {self.attempts} 个候选"
            )
        return result

    def _trial_bind(self, session, frozen, catalog, notify=None) -> LiveSession | None:
        current, frame, geometry = frozen
        ranked = self.candidates
        # 未过标题召回门槛的关卡同分，只有唯一通过结构核验才可接管。
        seen = {item["id"] for item in ranked}
        group = ranked + [
            {"id": entry.id, "label": entry.label, "score": 0.0}
            for entry in catalog.entries if entry.kind == "extra" and entry.id not in seen
        ]
        best = None
        best_score = 0.0
        failures: list[str] = []
        for index, candidate in enumerate(group):
            if self.cancelled.is_set():
                return None
            if best is not None and best_score - float(candidate["score"]) > AMBIGUITY_GAP:
                break
            if index == len(ranked):
                self.notes.append(f"标题候选未通过，继续核验剩余 {len(group) - index} 个额外关")
            # 试绑前重新核对窗口身份；窗口变了就不再继续，也不盲点。
            now = find_window(hwnd=session.window.hwnd)
            if now.pid != session.window.pid or foreground_hwnd() != session.window.hwnd:
                raise LiveError("试绑期间游戏窗口变化或失去前台，停止推进")
            entry = next(
                (item for item in catalog.entries if item.id == candidate["id"]), None
            )
            if entry is None:
                failures.append(f"{candidate['id']}：目录里已找不到")
                continue
            self.attempts += 1
            _say(notify, f"Extra：试绑候选 {candidate.get('label') or candidate['id']}")
            try:
                new = LiveSession(replace(session.options, calibration=None, puzzle_path=None))
                new.connected = True
                new.game_dir, new.window = session.game_dir, current
                new.frame_image, new.canvas_geometry = frame, geometry
                new.title_probe = session.title_probe
                event = new.bind_layout(
                    entry.spec, capture=False, frame=frame, save_calibration=False
                )
            except LiveError as exc:
                failures.append(f"{candidate['id']}：{type(exc).__name__}: {exc}")
                self.notes.append(f"试绑 {candidate['id']} 失败：{type(exc).__name__}: {exc}")
                continue
            problem = candidate_problem(event)
            if problem is not None:
                failures.append(f"{candidate['id']}：{problem}")
                self.notes.append(f"试绑 {candidate['id']} 被拒：{problem}")
                continue
            self.notes.append(
                f"试绑 {candidate['id']}（{candidate.get('label')}）通过，"
                f"分数 {candidate['score']:.3f}"
            )
            if best is None:
                best = (candidate, new, event)
                best_score = float(candidate["score"])
            else:
                # 与已通过候选分数接近的另一关也通过：结构无法区分，不能凭菜单位置放行。
                other = candidate
                raise LiveError(
                    "多个额外关候选结构相近，无法区分："
                    f"{best[0]['id']} 与 {other['id']}；请手动绑定或核对标题"
                )
        if best is None:
            detail = "；".join(failures[:5]) or "没有可试绑的候选"
            raise LiveError(f"所有额外关候选都未通过，停止推进。{detail}")
        self.phase = "bound"
        self.notes.append(f"已绑定 {best[1].puzzle.id}（{best[1].puzzle.title}）")
        return best[1]
