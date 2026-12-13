"""阶段 10/11：执行期的关卡身份核对（标题 + 公开结构）。

绑定关卡时记下当时已验证的身份信息：关卡 ID、标题、棋盘格数、线索范围、绑定时读到
的绝对线索计数、已翻格，以及**已翻格上可靠读出的数字**。之后在三个边界各核对一次：

- 预览（``StepController.prepare()`` 抓到的整帧）；
- 单步点击前的新帧（GUI、CLI ``step --execute``、``session`` 共用）；
- 批次派发前的新帧。

核对分三层：

1. **标题**：调用方提供的探针（GUI/CLI 都是 :func:`tametsi.live.titlematch.scan_title`）
   读出画面标题。可靠读出且不是所绑定的关卡 → ``title-conflict``。
2. **结构**：从同一帧的整帧识别里比对线索计数与已翻格。画面不再有棋盘内容
   （退出到菜单）→ ``left-board``；已确认的线索被改写或已翻格消失 → ``structure-mismatch``。
3. **数字**：标题读不到时，用绑定时已翻格上可靠读出的数字做指纹。同一格 ID 的数字
   被改写 → ``tile-conflict``。瞬态（动画期的无法识别/低置信）不参与比对，只在
   ``structure.transient_tiles`` 里留档。

标题始终读不到、且结构与数字都无法区分身份时返回 ``identity-unverifiable``，由控制器
暂停并要求重新绑定。返回值是可序列化字典，``ok`` 为真表示这张整帧仍然属于所绑定的关卡。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..pos_det import Puzzle
from .recognize import LOW_CONFIDENCE_TEXT, TileState

#: 身份核对不通过时的停止代码。
IDENTITY_CODES = (
    "title-conflict",
    "left-board",
    "structure-mismatch",
    "tile-conflict",
    "identity-unverifiable",
)

_CLEARED_STATES = (TileState.UNOPENED, TileState.FLAGGED)


def _ok(detail: str, title: dict, structure: dict) -> dict:
    return {
        "ok": True,
        "code": None,
        "status": "ok",
        "detail": detail,
        "title": title,
        "structure": structure,
    }


def _fail(code: str, detail: str, title: dict, structure: dict) -> dict:
    return {
        "ok": False,
        "code": code,
        "status": code,
        "detail": detail,
        "title": title,
        "structure": structure,
    }


def _recognition(target):
    """接受 ``LiveSnapshot``、``AnalysisResult`` 或 ``Recognition`` 本身。"""
    analysis = getattr(target, "analysis", None)
    if analysis is not None and hasattr(analysis, "recognition"):
        return analysis.recognition
    if hasattr(target, "recognition"):
        return target.recognition
    return target


def _reliable_value(reading) -> int | None:
    """只接受已翻开、带数字、且置信度达标的读数；其余都算瞬态。"""
    if reading is None or reading.state is not TileState.OPENED:
        return None
    if reading.value is None or reading.text == "?":
        return None
    if reading.confidence < reading.minimum_confidence:
        return None
    return int(reading.value)


def title_summary(probe: dict | None, puzzle_id: str) -> dict:
    """把标题探针的结果压成身份核对需要的几项。"""
    probe = probe or {}
    candidates = list(probe.get("candidates") or ())
    reliable = bool(probe.get("reliable")) and bool(candidates)
    top = candidates[0] if candidates else None
    top_id = None if top is None else top.get("id")
    return {
        "reliable": reliable,
        "top_id": top_id,
        "top_label": None if top is None else top.get("label"),
        "score": None if top is None else top.get("score"),
        "match": bool(reliable and top_id == puzzle_id),
        "conflict": bool(reliable and top_id != puzzle_id),
        "reason": probe.get("reason"),
    }


def probe_frame(probe, frame) -> dict | None:
    """调用标题探针并把异常压成“读不到标题”。"""
    if probe is None:
        return None
    try:
        return probe(frame)
    except Exception as exc:  # noqa: BLE001 - 标题识别失败按“读不到”处理
        return {"reliable": False, "candidates": [], "reason": f"{exc}"}


def check_title_only(puzzle_id: str, puzzle_title: str, probe: dict | None) -> dict | None:
    """没有结构基线时只核对标题：可靠读出其他关卡就返回失败结论。"""
    title = title_summary(probe, puzzle_id)
    if not title["conflict"]:
        return None
    return _fail(
        "title-conflict",
        f"画面标题更像「{title['top_label']}」（{title['top_id']}），"
        f"与已绑定的「{puzzle_title} [{puzzle_id}]」不一致；"
        "未发送任何输入，请重新绑定或复核",
        title,
        {},
    )


def _observed_values(recognition) -> dict[str, int]:
    """这一帧真正读到的线索/计数。

    只在读数置信度达标时采用；低置信时观察层会沿用本关此前确认过的缓存值
    （``confidence=0.0`` 且注明“沿用”），那不能当作这一帧仍在同一关的证据 ——
    否则退回菜单后，缓存会让身份核对误判为“结构命中”。
    """
    values: dict[str, int] = {}
    clues = recognition.clues or {}
    counts = recognition.counts or {}
    for key, value in (recognition.observation.clue_counts or {}).items():
        if value is None:
            continue
        reading = clues.get(key) or counts.get(key)
        if reading is not None and getattr(reading, "source", "hud") not in ("hud", "hud+flags"):
            # 布局公开值与本关缓存都不是这一帧的画面证据，不能用来判断“还在同一关”。
            continue
        # 插旗后 HUD 显示剩余量。仅接受本帧可信、能还原到绝对值的读数。
        if getattr(reading, "source", None) == "hud+flags" and (
            not reading.trusted or reading.hud_value is None
            or reading.hud_value + reading.flags_in_scope != value
        ):
            continue
        if reading is not None and reading.confidence < LOW_CONFIDENCE_TEXT:
            continue
        values[str(key)] = int(value)
    return values


@dataclass(frozen=True)
class LevelIdentity:
    """绑定后不再变化的关卡身份信息（只描述公开可见内容）。"""

    puzzle_id: str
    title: str
    tile_count: int
    clue_lines: int
    color_groups: int
    clue_values: dict[str, int] = field(default_factory=dict)
    opened_ids: frozenset[str] = frozenset()
    opened_values: dict[str, int] = field(default_factory=dict)
    title_confirmed: bool = False

    @classmethod
    def from_snapshot(cls, puzzle: Puzzle, snapshot, *, title_confirmed: bool = False) -> "LevelIdentity":
        """用绑定时那一帧的可信识别结果构造身份。"""
        recognition = _recognition(snapshot)
        clue_values = _observed_values(recognition)
        opened = frozenset(recognition.observation.open_clues or {})
        opened_values = {}
        for tile_id, reading in (recognition.tiles or {}).items():
            value = _reliable_value(reading)
            if value is not None:
                opened_values[str(tile_id)] = value
        return cls(
            puzzle_id=puzzle.id,
            title=puzzle.title,
            tile_count=len(puzzle.tiles),
            clue_lines=len(puzzle.clue_lines),
            color_groups=len(puzzle.color_groups),
            clue_values=clue_values,
            opened_ids=opened,
            opened_values=opened_values,
            title_confirmed=title_confirmed,
        )

    # -- 分层核对 -----------------------------------------------------

    def _title(self, title_probe: dict | None) -> dict:
        """标题探针结果；``conflict`` 只在可靠读出且不是本关时为真。"""
        return title_summary(title_probe, self.puzzle_id)

    def _structure(self, snapshot) -> dict:
        """结构核对：棋盘内容是否还在、已确认的线索/已翻格/已翻数字是否被改写。"""
        recognition = _recognition(snapshot)
        observation = recognition.observation
        trusted = bool(recognition.trusted)
        current_clues = _observed_values(recognition)
        opened = set(observation.open_clues or {})
        left_board = not (
            recognition.tiles
            and (current_clues or opened or recognition.clues or recognition.counts)
        )
        changed_clues = [
            {
                "key": key,
                "bound": value,
                "current": current_clues.get(key),
            }
            for key, value in sorted(self.clue_values.items())
            if key in current_clues and current_clues[key] != value
        ]
        # 已翻格消失只按“画面明确回到未翻/旗”判断；动画期的无法识别属于瞬态。
        readings = recognition.tiles or {}
        lost_opened: list[str] = []
        transient: list[str] = []
        for tile_id in sorted(self.opened_ids):
            reading = readings.get(tile_id)
            if reading is None or reading.state is TileState.UNREADABLE:
                transient.append(tile_id)
                continue
            if reading.state in _CLEARED_STATES:
                lost_opened.append(tile_id)
            elif reading.state is not TileState.OPENED:
                transient.append(tile_id)
        # 数字指纹只在整帧可信时比对：低置信/待复核读数不参与，避免瞬态误报。
        changed_tiles: list[dict] = []
        compared = 0
        if trusted:
            for tile_id, value in sorted(self.opened_values.items()):
                current = _reliable_value(readings.get(tile_id))
                if current is None:
                    reading = readings.get(tile_id)
                    if tile_id in opened or (
                        reading is not None and reading.state is TileState.OPENED
                    ):
                        transient.append(tile_id)
                    continue
                compared += 1
                if current != value:
                    changed_tiles.append(
                        {"tile_id": tile_id, "bound": value, "current": current}
                    )
        matched_clues = sorted(key for key in self.clue_values if key in current_clues)
        distinctive = bool(
            matched_clues
            or (self.opened_ids and not lost_opened)
            or compared
        )
        return {
            "left_board": left_board,
            "clue_values": len(current_clues),
            "matched_clues": matched_clues,
            "changed_clues": changed_clues,
            "lost_opened": lost_opened,
            "changed_tiles": changed_tiles,
            "compared_tiles": compared,
            "transient_tiles": sorted(set(transient)),
            "distinctive": distinctive,
            "trusted": trusted,
        }

    def check(self, snapshot, *, title_probe: dict | None = None) -> dict:
        """核对一张整帧是否仍是所绑定的关卡；返回可序列化的结论。"""
        title = self._title(title_probe)
        structure = self._structure(snapshot)
        if title["conflict"]:
            return _fail(
                "title-conflict",
                f"画面标题更像「{title['top_label']}」（{title['top_id']}），"
                f"与已绑定的「{self.title} [{self.puzzle_id}]」不一致；"
                "未发送任何输入，请重新绑定或复核",
                title,
                structure,
            )
        if structure["left_board"]:
            return _fail(
                "left-board",
                "当前画面没有可识别的棋盘内容（可能已退回菜单或切到其他界面）；"
                "未发送任何输入，请回到关卡后重新绑定",
                title,
                structure,
            )
        if structure["changed_clues"] or structure["lost_opened"]:
            return _fail(
                "structure-mismatch",
                "当前画面改写了绑定时的棋盘结构"
                f"（线索变化 {len(structure['changed_clues'])} 项，"
                f"已翻格消失 {len(structure['lost_opened'])} 格）；"
                "未发送任何输入，请重新绑定",
                title,
                structure,
            )
        if structure["changed_tiles"]:
            changes = "，".join(
                f"格 {item['tile_id']} 绑定 {item['bound']} → 现在 {item['current']}"
                for item in structure["changed_tiles"][:4]
            )
            return _fail(
                "tile-conflict",
                f"标题不可用，但已确认的格内数字与绑定不一致（{changes}）；"
                "未发送任何输入，请复核是否切到了同形关卡",
                title,
                structure,
            )
        if title["match"] or structure["distinctive"]:
            if title["match"]:
                detail = f"标题匹配「{title['top_label']}」"
            elif structure["compared_tiles"]:
                detail = (
                    f"标题不可用，结构核对命中 {len(structure['matched_clues'])} 条线索"
                    f"、{structure['compared_tiles']} 个已翻格数字"
                )
            else:
                detail = f"标题不可用，结构核对命中 {len(structure['matched_clues'])} 条线索"
            return _ok(detail, title, structure)
        return _fail(
            "identity-unverifiable",
            "标题读不到，且这一帧无法与绑定时的线索/已翻格对上；"
            "无法区分身份，暂停并请复核或按名称重新绑定",
            title,
            structure,
        )


__all__ = [
    "IDENTITY_CODES",
    "LevelIdentity",
    "check_title_only",
    "probe_frame",
    "title_summary",
]
