"""``python -m tametsi.gui`` 入口。

常用方式::

    # 交互界面：直接打开保存的轨迹回放
    python -m tametsi.gui --trajectory <trajectory.json>

    # 交互界面：连接实机（先手动打开同一关）
    python -m tametsi.gui --live-puzzle <puzzle.puz>

    # 无界面验收：把某个动作的界面渲染成 PNG
    python -m tametsi.gui --trajectory <trajectory.json> --action act-0010 \
        --shot out/act-0010.png

``--shot`` 模式用 ``WA_DontShowOnScreen`` 完成布局但不弹窗；它仍使用本机字体数据库，
因此中文能正常渲染（纯 offscreen 平台在本机没有可用字体）。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tametsi.gui", description="Tametsi 推理界面")
    parser.add_argument("--trajectory", help="打开保存的轨迹 trajectory.json")
    parser.add_argument("--puzzle", help="轨迹里没有关卡路径时的后备布局（名称、编号或 .puz）")
    parser.add_argument("--action", help="选中某个动作（act-XXXX）")
    parser.add_argument("--phase", choices=("before", "after"), default="before")
    parser.add_argument("--reference", action="store_true", help="展开仅供浏览的邻域")
    parser.add_argument("--ids", action="store_true", help="显示格子 ID")
    parser.add_argument(
        "--select-row", type=int, default=None, help="选中依据树里第 N 条（从 0 开始）"
    )
    parser.add_argument("--shot", help="不进入事件循环，把界面保存成 PNG 后退出")
    parser.add_argument("--connect", action="store_true", help="启动后直接连接 Tametsi 窗口")
    parser.add_argument(
        "--layout",
        "--live-puzzle",
        dest="layout",
        help="连接后绑定这个布局（名称、编号、preset: 或 .puz）；日常连接不需要",
    )
    parser.add_argument("--window-title", default="Tametsi", help="实机窗口标题子串")
    parser.add_argument("--hwnd", type=int, help="实机窗口句柄")
    parser.add_argument("--game-dir", help="Tametsi 安装目录；默认按进程/缓存/Steam 查找")
    parser.add_argument("--no-execute", action="store_true", help="实机只预览，禁止发送输入")
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="自动模式的批大小（0=本轮全部已证明动作，1=单步，N=上限）",
    )
    parser.add_argument("--list-windows", action="store_true", help="列出可见窗口后退出")
    return parser


def _wait_idle(app, window, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if not window._live_busy and not window.runner.busy():
            app.processEvents()
            return
        time.sleep(0.01)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list_windows:
        from ..live.window import list_windows

        for info in list_windows():
            print(f"{info.hwnd}\t{info.pid}\t{info.title}")
        return 0

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from .app import MainWindow
    from .live import LiveOptions

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Tametsi GUI")
    window = MainWindow(puzzle_path=args.puzzle, live_layout=args.layout)
    if args.trajectory:
        window.load_trajectory(args.trajectory, puzzle_path=args.puzzle)
        if args.action:
            window.select_action(args.action, phase=args.phase)
    if args.reference:
        window.act_reference.setChecked(True)
    if args.ids:
        window.act_ids.setChecked(True)
    if args.connect or args.layout or args.batch_size is not None:
        window.live_options = LiveOptions(
            title=args.window_title,
            hwnd=args.hwnd,
            game_dir=args.game_dir,
            execute=not args.no_execute,
            batch_size=args.batch_size,
        )
    if args.shot:
        window.raise_errors = True
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.show()
        app.processEvents()
        if args.connect or args.layout:
            window.connect_live()
            _wait_idle(app, window)
            if window.last_error:
                raise RuntimeError(window.last_error)
        if window.history is not None and window.current_action:
            window.wait_evidence(window.current_action)
        if args.select_row is not None:
            window.select_evidence_row(args.select_row)
            app.processEvents()
        window.save_screenshot(args.shot)
        print(f"已保存界面截图: {Path(args.shot).resolve()}")
        return 0
    window.show()
    if args.connect or args.layout:
        window.connect_live()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
