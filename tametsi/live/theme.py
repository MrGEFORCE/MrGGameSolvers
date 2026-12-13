"""固定主题下的颜色判据。

阶段 1 只支持窗口模式 + 固定主题（默认深色主题）。判据只用亮度与色度离散度，
不依赖某一个关卡的绝对颜色值，因此同一主题下的方格、六边形、异形拼贴都适用。

实测（本机 1024x768 客户区、默认主题）：

- 背景：``(20, 0, 35)``
- 未翻格：中性灰，亮度约 120~135
- 已翻格：深灰 ``(51, 51, 51)``，亮度约 51
- 旗标：浅灰 ``(230, 230, 230)``，亮度约 230
- 问号（未翻）：填充仍是未翻灰，但格子描边变成亮白
- 颜色组提示格：高饱和填充（例如紫 ``(92, 0, 156)``）
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Theme:
    """状态分类阈值。亮度按 Rec.601 计算。"""

    name: str = "tametsi-default"
    background: tuple[int, int, int] = (20, 0, 35)
    opened_max_luma: float = 105.0
    unopened_max_luma: float = 178.0
    chromatic_spread: float = 42.0
    text_luma_delta: float = 55.0
    ring_luma: float = 230.0
    ring_question_fraction: float = 0.45
    flag_white_fraction: float = 0.25
    fill_inset_px: int = 3

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "Theme":
        fields = {key: value for key, value in data.items() if key in cls.__dataclass_fields__}
        return cls(**fields)


DEFAULT_THEME = Theme()


def luma(color) -> float:
    """Rec.601 亮度。"""
    return 0.299 * float(color[0]) + 0.587 * float(color[1]) + 0.114 * float(color[2])


def chroma_spread(color) -> float:
    values = [float(v) for v in color]
    return max(values) - min(values)


__all__ = ["DEFAULT_THEME", "Theme", "chroma_spread", "luma"]
