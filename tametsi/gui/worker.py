"""后台任务池：抓帧、识别、求解与取证都放到界面线程之外。

每个任务带一个 token；回调在界面线程执行，调用方用当前的 generation / action_id
比对 token，凡是不属于当前快照与动作的结果一律丢弃（切换关卡或步骤后的旧结果）。
"""

from __future__ import annotations

import traceback
from typing import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from ..live.window import close_region_grabber


class _Signals(QObject):
    finished = Signal(object, object)
    failed = Signal(object, str)


class _Job(QRunnable):
    def __init__(self, token: object, fn: Callable[[], object], signals: _Signals) -> None:
        super().__init__()
        self.token = token
        self.fn = fn
        self.signals = signals

    def run(self) -> None:  # noqa: D401 - QRunnable 接口
        try:
            try:
                value = self.fn()
            finally:
                # 在 QRunnable 所属线程释放，批内的所有 probe 仍复用同一句柄。
                close_region_grabber()
        except Exception as exc:  # noqa: BLE001 - 后台任务统一上报给界面
            detail = f"{type(exc).__name__}: {exc}"
            # 保留调用栈，便于在日志面板里定位真正的失败点。
            detail = detail + "\n" + traceback.format_exc(limit=6)
            self.signals.failed.emit(self.token, detail)
            return
        self.signals.finished.emit(self.token, value)


class JobRunner(QObject):
    """极简 QThreadPool 包装；同一时刻可以并行多个只读任务。"""

    finished = Signal(object, object)
    failed = Signal(object, str)

    def __init__(self, parent=None, *, max_threads: int = 2) -> None:
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(max(1, int(max_threads)))
        self._signals = _Signals(self)
        self._signals.finished.connect(self.finished)
        self._signals.failed.connect(self.failed)

    def submit(self, token: object, fn: Callable[[], object]) -> None:
        self.pool.start(_Job(token, fn, self._signals))

    def busy(self) -> bool:
        return self.pool.activeThreadCount() > 0

    def shutdown(self, msec: int = 2000) -> None:
        self.pool.waitForDone(msec)


__all__ = ["JobRunner"]
