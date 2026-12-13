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
- ``batch_size``：同一份证明快照最多连续派发多少个动作。``0`` = 不设上限（本轮全部可执行
  动作；自动模式的默认口径），``1`` = 单步，``≥2`` = 显式批上限。
- ``batch_interval``：批内相邻两次“实际按下”之间至少间隔多久（秒）。
- ``carry_tail``：连续自动运行是否允许把上一批的批尾整帧一次性复用给下一轮规划（阶段 2B-1）。
  关掉它就是完整回退：每一轮都重新抓帧识别，其余安全检查完全不变。
- ``carry_max_age``：复用批尾整帧的**帧龄**上限（秒，从抓帧那一刻算起）。超过就当作陈旧帧，
  重新抓一张。默认值要覆盖“批尾识别 + 求解 + GUI 绘制 + 线程派发”的正常开销，否则复用会
  因为识别本身耗时太长而永远不命中。
- ``incremental_mode`` / ``audit_every``：逐格增量识别（阶段 2B-2）。``off`` 是完整回退；
  ``on`` 每隔 ``audit_every`` 帧整帧全读一次做抽检；``compare`` 只比对不省时。
- ``advance_mode`` / ``advance_min_flags`` / ``advance_wait``：标雷期间提前识别（阶段 2B-3）。
  ``off`` 是完整回退；``min_flags`` 决定「够不够长时间把一次预读塞进标雷期」；``wait`` 是
  批尾取候选的上限，只等在所有点击之后。
- ``background_fast``：背景统计快路（阶段 2B-4）。区域抓图始终启用，没有开关；这里只
  决定整帧主色是否先用「上一帧背景」做严格过半核对（等价，只影响耗时）。
- ``background_probe``：背景候选精确统计（阶段 3A-B）。严格过半没命中时，用上一帧背景
  加抽样高频色做少量候选，逐色精确计数；能证明众数才采用，否则回落整帧 ``np.unique``。
  与 ``background_fast`` 独立，默认值由离线基准决定（见 ROADMAP_V2 的 3A 记录）。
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
    batch_size: int = 0
    batch_interval: float = 0.0
    carry_tail: bool = True
    carry_max_age: float = 2.0
    #: 阶段 2B-2：逐格增量识别。``"off"`` 每帧全读（完整回退），``"on"`` 增量 + 周期抽检，
    #: ``"compare"`` 每帧全读但仍按增量规则算出「本来会跳过谁」并比对（诊断用，不省时间）。
    incremental_mode: str = "on"
    #: 每多少帧做一次整帧全读抽检（``"on"`` 模式）。0 或负数表示不抽检。
    audit_every: int = 5
    #: 阶段 2B-3：标雷期间提前识别。``off`` 完整回退（末击后整帧识别），``on`` 在首个
    #: 标雷动作的 probe 帧上启动一次后台只读扫描，末击后按像素逐格核对再沿用。
    advance_mode: str = "off"
    #: 本批至少还剩多少面旗才值得提前识别：少于这个数，标雷期间的重叠窗口还不够一次预读。
    advance_min_flags: int = 5
    #: 批尾取提前识别候选时最多等多久（秒）。它发生在**所有点击完成之后**，不阻塞点击。
    advance_wait: float = 0.02
    #: 阶段 2B-4：背景统计快路。``True`` 时用上一帧背景色做候选，严格过半就走快路；
    #: ``False`` 时每次仍整帧打包 + ``np.unique``（等价但更慢，只用于同版对照）。
    #: 区域抓图本身没有开关：所有实机入口只按目标矩形 BitBlt。
    background_fast: bool = True
    #: 阶段 3A-B：严格过半没命中时，用少量候选做精确计数并尝试证明众数；证明不了就
    #: 回落原始整帧统计。默认值由离线基准测量后确定，可与 ``background_fast`` 独立开关。
    background_probe: bool = False

    def to_json(self) -> dict:
        return asdict(self)

    def with_changes(self, **changes) -> "TimingConfig":
        return replace(self, **changes)

    @classmethod
    def baseline(cls) -> "TimingConfig":
        """阶段 3 的固定等待 + 单步派发（``batch_size=1``），作为提速对照的基准。"""
        return cls(batch_size=1)

    @classmethod
    def fast(cls) -> "TimingConfig":
        """阶段 4 实测得到的候选快配置 + 阶段 5 的批内派发（以实际验收结果为准）。

        ``batch_size=0``：自动模式一轮派发本轮全部已证明动作（显式 ``--batch-size`` 仍生效）。
        """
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
            batch_size=0,
            batch_interval=0.01,
        )


PRESETS = {
    "baseline": TimingConfig.baseline,
    "fast": TimingConfig.fast,
}


__all__ = ["PRESETS", "TimingConfig"]
