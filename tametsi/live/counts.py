"""界面计数语义：HUD 显示的是剩余雷数，求解器要求绝对雷数。

实测规则（本机 1024x768、窗口模式、倒计数关闭）：

- 画面上的总数与颜色组计数是 **绝对雷数 − 该线索覆盖范围内已插旗的格数**。
- 问号（未翻开的手动标记）不减少计数。
- 因此 ``绝对 = 界面读数 + 覆盖范围内画面上的旗数``。组合锁 IV 插旗前后
  ``total`` 都应是 31；Girih I 的 ``total`` 与 ``color:1`` 应保持 38 和 17。

诊断保留界面原始读数，换算结果单独给出。为了让换算不依赖“旗都认得对”这一条链，
额外缓存同一关干净开局（画面上没有旗）时读到的绝对计数：干净开局时界面读数就是
绝对值，可直接入库；有旗时再用缓存交叉核对，不一致就标为待复核。

缓存写在 ``tametsi/live/.local-data/counts/<关卡 ID>_<宽>x<高>.json``，被 ``.gitignore`` 排除。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

DEFAULT_CACHE_ROOT = Path(__file__).resolve().parent / ".local-data" / "counts"


def counts_path(puzzle_id: str, client_size: tuple[int, int], root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else DEFAULT_CACHE_ROOT
    return base / f"{puzzle_id}_{client_size[0]}x{client_size[1]}.json"


@dataclass(frozen=True)
class CountNormalization:
    """一次计数换算的完整记录：界面读数、范围内的旗数、绝对雷数。"""

    key: str
    hud: int
    flags_in_scope: int
    absolute: int
    source: str
    trusted: bool = True
    note: str = ""

    def to_json(self) -> dict:
        data = {
            "hud": self.hud,
            "flags_in_scope": self.flags_in_scope,
            "absolute": self.absolute,
            "source": self.source,
            "trusted": self.trusted,
        }
        if self.note:
            data["note"] = self.note
        return data


def flags_in_scope(scope, flagged) -> int:
    """线索覆盖范围内当前画面上的旗数。``scope=None`` 表示范围未知。"""
    if scope is None:
        return 0
    return len(set(scope) & set(flagged))


def normalize(
    key: str,
    hud_value: int,
    *,
    scope=None,
    flagged=(),
    cached: dict[str, int] | None = None,
) -> CountNormalization:
    """把界面读数换算成绝对雷数，并与干净开局缓存交叉核对。"""
    if scope is None:
        return CountNormalization(
            key=key,
            hud=int(hud_value),
            flags_in_scope=0,
            absolute=int(hud_value),
            source="hud",
            trusted=False,
            note="线索范围未登记，按界面读数原样使用（未做旗标归一化）",
        )
    flags = flags_in_scope(scope, flagged)
    absolute = int(hud_value) + flags
    source = "hud+flags" if flags else "hud"
    if cached and key in cached and int(cached[key]) != absolute:
        return CountNormalization(
            key=key,
            hud=int(hud_value),
            flags_in_scope=flags,
            absolute=absolute,
            source=source,
            trusted=False,
            note=f"HUD 换算得到 {absolute}，与干净开局缓存 {cached[key]} 不一致",
        )
    return CountNormalization(key, int(hud_value), flags, absolute, source)


@dataclass
class CountCache:
    """同一关卡 + 客户区尺寸下，干净开局确认过的绝对计数。"""

    puzzle_id: str
    client_size: tuple[int, int]
    counts: dict[str, int] = field(default_factory=dict)
    updated_at: str = ""
    clean_frames: int = 0

    def to_json(self) -> dict:
        return {
            "version": 1,
            "puzzle_id": self.puzzle_id,
            "client_size": list(self.client_size),
            "counts": dict(sorted(self.counts.items())),
            "clean_frames": self.clean_frames,
            "updated_at": self.updated_at,
        }

    @classmethod
    def load(
        cls, puzzle_id: str, client_size: tuple[int, int], root: str | Path | None = None
    ) -> "CountCache":
        path = counts_path(puzzle_id, client_size, root)
        empty = cls(puzzle_id, tuple(client_size))
        if not path.is_file():
            return empty
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return empty
        if data.get("puzzle_id") != puzzle_id or list(data.get("client_size", [])) != list(client_size):
            return empty
        return cls(
            puzzle_id,
            tuple(client_size),
            {str(key): int(value) for key, value in data.get("counts", {}).items()},
            str(data.get("updated_at", "")),
            int(data.get("clean_frames", 0)),
        )

    def save(self, root: str | Path | None = None) -> Path:
        path = counts_path(self.puzzle_id, self.client_size, root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def record_clean(self, values: dict[str, int]) -> bool:
        """记录一帧没有旗的画面读数；返回缓存是否发生变化。"""
        changed = {key: value for key, value in values.items() if self.counts.get(key) != value}
        if not changed:
            return False
        self.counts.update(changed)
        self.updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
        self.clean_frames += 1
        return True


__all__ = [
    "DEFAULT_CACHE_ROOT",
    "CountCache",
    "CountNormalization",
    "counts_path",
    "flags_in_scope",
    "normalize",
]
