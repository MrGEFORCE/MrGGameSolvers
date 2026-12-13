"""阶段 7：PySide6 桌面界面。

- :mod:`tametsi.gui.model`：与 Qt 解耦的数据视图（棋盘布局、格子状态、依据高亮、
  计数口径、历史回放模型），可在无界面环境下单元测试；
- :mod:`tametsi.gui.board`：用 ``pos_det`` 的真实多边形与线索位置绘制的 Qt 场景；
- :mod:`tametsi.gui.worker`：后台任务池，按「关卡 + 快照 + 动作」丢弃过期结果；
- :mod:`tametsi.gui.live`：实机单步/自动的会话封装，复用阶段 4–6 的控制器与证据；
- :mod:`tametsi.gui.app`：主窗口与 ``python -m tametsi.gui`` 入口。
"""

from __future__ import annotations

APP_NAME = "Tametsi 推理界面"

__all__ = ["APP_NAME"]
