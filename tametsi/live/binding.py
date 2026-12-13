"""阶段 11：GUI 与 CLI 共用的实机执行入口。

把“定位窗口 → 解析布局 → 标定 → 建立绑定身份 → 构造后端”收成一个入口，CLI 的
``step``、``session``、``run`` 与 GUI 的绑定走同一套身份准备：

1. 用统一的关卡目录（主线预设 + 安装目录 ``puzzles/*.puz``）和游戏自带字体构造标题探针；
   目录或字体不可用时返回 ``None``：此时仍按名称手选，只是没有标题层，绑定改用可信帧
   建立结构基线，若这一帧不可信则暂停（不发送输入）。
2. 绑定后立刻抓一帧：标题可靠读出但不是所选关卡 → 不建立身份、不执行任何输入，把
   冲突帧交回调用方保存。
3. 其余情况按 :class:`tametsi.live.identity.LevelIdentity` 记录线索计数、已翻格与已翻
   格上的可靠数字，并把这一帧交给适配器复用（不再多抓一张）。
"""

from __future__ import annotations

import os
from typing import Callable

import numpy as np

from ..pos_det import Puzzle
from .catalog import LayoutCatalog
from .counts import CountCache
from .glyphs import GlyphStore
from .identity import LevelIdentity, probe_frame, title_summary
from .install import game_font
from .run import LiveBackend, LiveSnapshot
from .titlematch import TitleScorer


def title_reuse_enabled() -> bool:
    """标题评分复用（阶段 3A）默认开启；``TAMETSI_TITLE_REUSE=0`` 可整段关掉。"""
    value = os.environ.get("TAMETSI_TITLE_REUSE", "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def make_title_probe(
    *,
    game_dir=None,
    catalog: LayoutCatalog | None = None,
    limit: int = 5,
    reuse: bool | None = None,
    cache_size: int = 4,
    kind: str | None = None,
    lenient: bool = False,
) -> Callable[[np.ndarray], dict] | None:
    """按当前关卡目录构造标题探针；目录为空或没有游戏字体时返回 ``None``。

    ``reuse`` 默认读 ``TAMETSI_TITLE_REUSE``（默认开）：开启后每帧仍重新提取标题图案，
    只有图案、字体文件、目录顺序与匹配参数都没变时才复用上一次的评分。``reuse=False``
    与 :func:`tametsi.live.titlematch.scan_title` 一样每帧全量评分（对照基准）。

    ``kind="extra"`` 只让额外关参与排名；``lenient=True`` 保留低分但达门槛的有序候选。
    两者只用于阶段 4A 进入额外关后的试绑排序，**不改变**主线和运行中身份校验的阈值。
    """
    try:
        catalog = catalog or LayoutCatalog(game_dir=game_dir)
    except Exception:  # noqa: BLE001 - 目录不可用只影响标题层
        return None
    entries = tuple(entry for entry in catalog.entries if kind is None or entry.kind == kind)
    if not entries:
        return None
    font = game_font(catalog.game_dir)
    if font is None:
        return None
    if reuse is None:
        reuse = title_reuse_enabled()

    probe = TitleScorer(
        entries,
        font_path=str(font),
        limit=limit,
        size=cache_size,
        reuse=reuse,
        lenient=lenient,
    )
    probe.catalog = catalog  # 供调用方打印目录信息（测试里可替换）
    return probe


def bind_live_backend(
    puzzle: Puzzle,
    info,
    calibration,
    *,
    glyphs: GlyphStore | None = None,
    timings=None,
    on_pause=None,
    title_probe=None,
    count_cache: CountCache | None = None,
    focus: bool = True,
    backend: LiveBackend | None = None,
) -> tuple[LiveBackend, dict]:
    """建立后端与身份基线；返回 ``(backend, binding)``。

    ``binding["ok"]`` 为假表示画面标题明确指向另一关，调用方必须停止且不发送输入。
    ``binding["snapshot"]`` 是这次绑定用的那张整帧（已交给后端复用）；冲突时调用方
    可以把它保存下来作为证据。``backend`` 只在回归里注入脚本后端。
    """
    if backend is None:
        backend = LiveBackend(
            puzzle,
            info,
            calibration,
            glyphs=glyphs if glyphs is not None else GlyphStore.load(),
            count_cache=count_cache
            if count_cache is not None
            else CountCache.load(puzzle.id, info.client_size),
            timings=timings,
            on_pause=on_pause,
            title_probe=title_probe,
        )
    if title_probe is not None:
        backend.title_probe = title_probe
    binding: dict = {
        "ok": True,
        "code": None,
        "detail": "",
        "title": None,
        "identity": None,
        "snapshot": None,
        "tiles": len(puzzle.tiles),
        "clue_lines": len(puzzle.clue_lines),
        "color_groups": len(puzzle.color_groups),
    }
    if title_probe is None:
        # 没有标题层时仍要从可信帧建立结构基线：线索读数、已翻格与已翻格数字都是
        # 关卡常量/公开结构，后续每个边界都用它们核对“还是这一关”。绑定帧不可信
        # （或完全没有可比对的结构）时无法核对身份，此时按暂停处理，不发送任何输入。
        snapshot = backend.capture(focus=focus, settle=0.0)
        if not snapshot.trusted:
            snapshot = backend.capture(focus=focus, settle=0.25)
        binding["snapshot"] = snapshot
        binding["title"] = None
        if not snapshot.trusted:
            binding.update(
                ok=False,
                code="identity-unverifiable",
                detail=(
                    f"没有标题探针，绑定帧状态 {snapshot.status}；"
                    "无法建立可信结构基线，暂停并要求复核或按名称重新选择"
                ),
            )
            return backend, binding
        identity = LevelIdentity.from_snapshot(puzzle, snapshot, title_confirmed=False)
        if not (identity.clue_values or identity.opened_ids):
            binding.update(
                ok=False,
                code="identity-unverifiable",
                detail=(
                    "没有标题探针，且这一帧既无线索读数也无已翻格；"
                    "无法核对关卡身份，暂停并要求复核或按名称重新选择"
                ),
            )
            return backend, binding
        backend.identity = identity
        binding["identity"] = {
            "puzzle_id": identity.puzzle_id,
            "title_confirmed": identity.title_confirmed,
            "clue_values": len(identity.clue_values),
            "opened_ids": len(identity.opened_ids),
            "opened_values": len(identity.opened_values),
        }
        binding["detail"] = (
            "没有标题探针：用可信帧建立结构基线"
            f"（线索 {len(identity.clue_values)} 条、已翻格 {len(identity.opened_ids)} 个、"
            f"可靠数字 {len(identity.opened_values)} 个；标题未确认，后续按结构核对）"
        )
        backend.seed(snapshot)
        return backend, binding
    snapshot: LiveSnapshot | None = None
    probe = None
    title = None
    for attempt in range(2):
        snapshot = backend.capture(focus=focus, settle=0.0 if attempt == 0 else 0.25)
        probe = probe_frame(title_probe, snapshot.frame)
        title = title_summary(probe, puzzle.id)
        if title["conflict"] or snapshot.trusted:
            break
    binding["snapshot"] = snapshot
    binding["title"] = title
    if title is not None and title["conflict"]:
        binding.update(
            ok=False,
            code="title-conflict",
            detail=(
                f"画面标题更像「{title['top_label']}」（{title['top_id']}），"
                f"与所选「{puzzle.title} [{puzzle.id}]」不一致；"
                "未发送任何输入，请复核关卡或按名称重新选择"
            ),
        )
        return backend, binding
    if not snapshot.trusted:
        # 首帧待复核：不拿它当身份基线，后续边界仍会用新帧核对标题。
        binding["detail"] = (
            f"绑定帧状态 {snapshot.status}，暂未建立身份基线；"
            "下一次预览/点击前会用新帧核对"
        )
        backend.seed(snapshot)
        return backend, binding
    identity = LevelIdentity.from_snapshot(
        puzzle, snapshot, title_confirmed=bool(title["match"])
    )
    backend.identity = identity
    binding["identity"] = {
        "puzzle_id": identity.puzzle_id,
        "title_confirmed": identity.title_confirmed,
        "clue_values": len(identity.clue_values),
        "opened_ids": len(identity.opened_ids),
        "opened_values": len(identity.opened_values),
    }
    binding["detail"] = (
        f"身份基线：标题{'已匹配' if title['match'] else '不可用'}，"
        f"线索 {len(identity.clue_values)} 条，已翻格 {len(identity.opened_ids)} 个"
        f"（可靠数字 {len(identity.opened_values)} 个）"
    )
    backend.seed(snapshot)
    return backend, binding


def save_binding_frame(snapshot: LiveSnapshot | None, path) -> str | None:
    """把冲突/绑定帧写成 PNG；没有帧时返回 ``None``。"""
    if snapshot is None:
        return None
    from pathlib import Path

    from PIL import Image

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(snapshot.frame).save(target)
    return str(target)


__all__ = [
    "bind_live_backend",
    "make_title_probe",
    "probe_frame",
    "save_binding_frame",
    "title_reuse_enabled",
]
