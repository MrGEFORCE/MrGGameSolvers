"""可调的等待参数：鼠标定位、按键持续、点击后首次观察、反馈轮询与整帧等待。

阶段 3 用到的固定等待都集中到这里，默认值（``baseline()``）与阶段 3 完全一致；
阶段 4 实测出的快配置放在 ``fast()``。所有时间单位都是秒。

分项含义：

- ``initial_settle``：开局抓帧 / 置前后的整屏等待。
- ``locate_settle``：``SetCursorPos`` 之后、按下之前的落点核对等待（鼠标定位等待）。
- ``hold``：按键按下到抬起的持续时间。
- ``after_settle``：点击后第一张整帧的等待（整帧等待）。
- ``after_retry_settle`` / ``after_retry_delay``：动画期重试整帧时的等待与间隔。
- ``feedback_interval`` / ``feedback_budget``：目标格反馈轮询间隔与预算。
- ``victory_settle`` / ``victory_interval``：等待胜利画面时的整帧等待与轮询间隔。
- ``focus_wait`` / ``focus_poll``：失焦暂停后等待用户把窗口切回前台的时限与轮询间隔。
- ``batch_size``：同一份证明快照最多连续派发多少个动作（1 = 阶段 4 的单步语义）。
- ``batch_interval``：批内相邻两次“实际按下”之间至少间隔多久（秒）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace


@dataclass(frozen=True)
class TimingConfig:
    initial_settle: float = 0.25
    locate_settle: float = 0.02
    hold: float = 0.04
    move_attempts: int = 3
    move_tolerance: float = 2.0
    after_settle: float = 0.35
    after_retry_settle: float = 0.25
    after_retry_delay: float = 0.30
    after_attempts: int = 3
    feedback_interval: float = 0.15
    feedback_budget: float = 5.0
    victory_settle: float = 0.35
    victory_interval: float = 0.20
    focus_wait: float = 60.0
    focus_poll: float = 0.10
    max_focus_resumes: int = 20
    batch_size: int = 1
    batch_interval: float = 0.0

    def to_json(self) -> dict:
        return asdict(self)

    def with_changes(self, **changes) -> "TimingConfig":
        return replace(self, **changes)

    @classmethod
    def baseline(cls) -> "TimingConfig":
        """阶段 3 的固定等待，作为提速对照的基准。"""
        return cls()

    @classmethod
    def fast(cls) -> "TimingConfig":
        """阶段 4 实测得到的候选快配置 + 阶段 5 的批内派发（以实际验收结果为准）。"""
        return cls(
            initial_settle=0.05,
            locate_settle=0.005,
            hold=0.01,
            after_settle=0.05,
            after_retry_settle=0.05,
            after_retry_delay=0.08,
            feedback_interval=0.01,
            feedback_budget=2.0,
            victory_settle=0.15,
            victory_interval=0.08,
            batch_size=9,
            batch_interval=0.01,
        )


PRESETS = {
    "baseline": TimingConfig.baseline,
    "fast": TimingConfig.fast,
}


__all__ = ["PRESETS", "TimingConfig"]
