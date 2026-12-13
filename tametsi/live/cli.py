"""命令行入口：抓取客户区、标定、识别、模板自举、单步、逐步事件与连续通关。

示例（仓库根目录）::

    python -m tametsi.live capture --puzzle "...\\2018_01_15_A.puz" --window Tametsi
    python -m tametsi.live calibrate --puzzle "...\\2018_01_15_A.puz" --frame frame.png --ids 0,4,80 --interactive
    python -m tametsi.live learn --puzzle "...\\2018_01_15_A.puz" --frame frame.png
    python -m tametsi.live analyze --puzzle "...\\2018_01_15_A.puz" --frame frame.png
    python -m tametsi.live compare a/reading.json b/reading.json
    python -m tametsi.live step --puzzle "...\\2018_01_30_A.puz" --window Tametsi
    python -m tametsi.live step --puzzle "...\\2018_01_30_A.puz" --window Tametsi --execute
    python -m tametsi.live run --puzzle "...\\2018_01_15_A.puz" --window Tametsi --preset fast
    python -m tametsi.live session --puzzle "...\\2018_01_15_A.puz" --window Tametsi --execute
    python -m tametsi.live audit --puzzle "...\\2018_01_15_A.puz" --trajectory trajectory.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from ..pos_det import PuzParseError, Puzzle
from . import catalog
from ..solver.evidence import EvidenceError
from .binding import bind_live_backend, make_title_probe, save_binding_frame
from .calibration import (
    CalibrationError,
    CountAnchor,
    calibrate_auto,
    calibrate_from_pairs,
    calibration_path,
    detect_tile_centers,
    interactive_pick,
    save_calibration,
)
from .evidence import (
    EvidenceLookupError,
    calibration_for,
    evidence_for_plan,
    evidence_for_step,
    select_plan_actions,
    select_steps,
    verify_with_puzzle,
    write_evidence,
)
from .glyphs import GlyphStore, default_directory as default_glyph_directory
from .recognize import RecognitionError, learn_glyphs
from .report import (
    AnalysisResult,
    DEFAULT_OUTPUT_ROOT,
    analyze,
    compare_readings,
    resolve_calibration,
    write_report,
)
from .run import (
    RunReport,
    SessionStop,
    audit_trajectory,
    run_continuous,
)
from .session import StepController
from .step import (
    StepError,
    StepReport,
    execute_step,
    plan_step,
    write_step_report,
)
from .timing import PRESETS, TimingConfig
from .window import WindowError, WindowInfo, capture_canvas, capture_client, close_region_grabber, find_window, load_frame


def _load_puzzle(path: str, *, include_answers: bool = False) -> Puzzle:
    """加载关卡：``.puz`` 文件、主线 ``preset:``/编号/标题，或额外关标题。

    CLI、GUI 与历史回放共用 :func:`tametsi.live.catalog.resolve_layout`：名称会在主线
    预设和安装目录 ``puzzles/*.puz`` 里一起搜索，重名时列出编号与来源。``include_answers``
    只在自举字符模板时使用（学习需要真实雷位贴标签），实机识别与求解一律不带雷位。
    """
    return catalog.resolve_layout(path, include_answers=include_answers)


def _window_from_args(args: argparse.Namespace) -> WindowInfo:
    return find_window(title=args.window, hwnd=args.hwnd, pid=args.pid)


def _parse_pairs(raw: str) -> list[tuple[str, float, float]]:
    """``"0:248,132;80:775,660"`` → [(id, x, y), ...]"""
    pairs = []
    for chunk in raw.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            tile_id, rest = chunk.split(":", 1)
            x_text, y_text = rest.split(",")
            pairs.append((tile_id.strip(), float(x_text), float(y_text)))
        except ValueError as exc:
            raise CalibrationError(f"无法解析标定点 {chunk!r}，应为 ID:x,y") from exc
    return pairs


def _parse_counts(raw: list[str] | None, label_height: float) -> list[CountAnchor]:
    anchors = []
    for item in raw or []:
        try:
            key, rest = item.split("=", 1)
            parts = [float(part) for part in rest.split(",")]
        except ValueError as exc:
            raise CalibrationError(f"无法解析计数锚点 {item!r}，应为 key=x,y[,w,h]") from exc
        if len(parts) == 2:
            width = label_height * 2.2
            height = label_height * 1.5
            parts = [parts[0], parts[1], width, height]
        if len(parts) != 4:
            raise CalibrationError(f"计数锚点 {item!r} 需要 x,y 或 x,y,w,h")
        anchors.append(CountAnchor(key.strip(), (parts[0], parts[1], parts[2], parts[3])))
    return anchors


def _print_calibration(calibration) -> None:
    validation = calibration.validation or {}
    print(
        f"标定: scale={calibration.scale:.6f} offset=({calibration.offset[0]:.3f}, "
        f"{calibration.offset[1]:.3f}) method={calibration.method} "
        f"客户区={calibration.client_size[0]}x{calibration.client_size[1]}"
    )
    if "interior_fill_mean" in validation:
        print(
            f"  格内填充覆盖: 均值 {validation['interior_fill_mean']:.4f}, "
            f"最小 {validation['interior_fill_min']:.4f}, "
            f"低于 0.9 的格子 {validation.get('tiles_below_fill_count', 0)}"
        )
    if "residual_max_px" in validation:
        print(
            f"  核对: 检测 {validation['detected_tiles']} 格, 残差均值 {validation['residual_mean_px']}px, "
            f"最大 {validation['residual_max_px']}px, ≤{validation.get('tolerance_px', 2.0)}px "
            f"{validation['within_tolerance']}/{validation['puzzle_tiles']}, "
            f"越界格 {validation.get('tiles_outside_count', 0)}, ok={validation.get('ok')}"
        )
        worst = validation.get("worst_tiles") or []
        if worst:
            detail = ", ".join(f"{item['tile_id']}:{item['residual_px']}px" for item in worst[:3])
            print(f"  最大残差格: {detail}")
    elif "holdout_max_px" in validation:
        print(
            f"  留一核对: {validation['holdout_pairs']} 点, 最大 {validation['holdout_max_px']}px, "
            f"均值 {validation['holdout_mean_px']}px, ok={validation.get('ok')}"
        )
    else:
        print(f"  核对: 越界格 {validation.get('tiles_outside_count', 0)}, ok={validation.get('ok')}")


def _cmd_capture(args: argparse.Namespace) -> int:
    puzzle = _load_puzzle(args.puzzle)
    info = _window_from_args(args)
    try:
        frame = capture_client(info)
    except WindowError as exc:
        print(f"抓取失败: {exc}", file=sys.stderr)
        return 1
    out_dir = Path(args.out) if args.out else (
        DEFAULT_OUTPUT_ROOT / puzzle.id / _timestamp()
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    frame_path = out_dir / "frame.png"
    from PIL import Image

    Image.fromarray(frame).save(frame_path)
    info_path = out_dir / "window.json"
    info_path.write_text(json.dumps(info.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"窗口: {info.title} hwnd={info.hwnd} pid={info.pid} 客户区={info.client_size[0]}x{info.client_size[1]}")
    print(f"已保存客户区: {frame_path}")
    print(f"窗口信息: {info_path}")
    return 0


def _timestamp() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _cmd_calibrate(args: argparse.Namespace) -> int:
    puzzle = _load_puzzle(args.puzzle)
    try:
        image = load_frame(args.frame)
    except WindowError as exc:
        print(f"载入画面失败: {exc}", file=sys.stderr)
        return 1
    label_height = args.label_height
    count_anchors = _parse_counts(args.counts, label_height or 20.0)
    try:
        if args.pairs:
            pairs = _parse_pairs(args.pairs)
            calibration = calibrate_from_pairs(
                puzzle, image, pairs, count_anchors=count_anchors, label_height=label_height
            )
        elif args.ids:
            ids = [part.strip() for part in args.ids.split(",") if part.strip()]
            if not args.interactive:
                print("--ids 需要配合 --interactive 使用（手工点选）", file=sys.stderr)
                return 1
            picks = interactive_pick(image, ids)
            if len(picks) < 2:
                print(f"只点了 {len(picks)} 个格子，至少需要 2 个", file=sys.stderr)
                return 1
            calibration = calibrate_from_pairs(
                puzzle, image, picks, count_anchors=count_anchors, label_height=label_height
            )
        else:
            calibration = calibrate_auto(
                puzzle, image, count_anchors=count_anchors, label_height=label_height
            )
    except CalibrationError as exc:
        print(f"标定失败: {exc}", file=sys.stderr)
        return 1
    if count_anchors:
        calibration = calibration.with_count_anchors(count_anchors)
    target = Path(args.save) if args.save else calibration_path(puzzle.id, calibration.client_size)
    written = save_calibration(calibration, target)
    _print_calibration(calibration)
    print(f"已写入标定: {written}")
    detected = detect_tile_centers(image)
    print(f"独立检测到的格子候选: {len(detected)}（用于核对，不参与拟合）")
    return 0


def _resolve_frame(args: argparse.Namespace) -> tuple[np.ndarray, WindowInfo | None, str]:
    if args.frame.lower() == "window":
        info = _window_from_args(args)
        return capture_client(info), info, f"window:{info.title}"
    return load_frame(args.frame), None, str(Path(args.frame).resolve())


def _cmd_analyze(args: argparse.Namespace) -> int:
    puzzle = _load_puzzle(args.puzzle)
    try:
        image, info, source = _resolve_frame(args)
    except (WindowError, OSError) as exc:
        print(f"获取画面失败: {exc}", file=sys.stderr)
        return 1
    try:
        calibration = resolve_calibration(
            puzzle, image, path=args.calibration, auto=not args.no_auto
        )
    except (CalibrationError, ValueError) as exc:
        print(f"需要重新校准: {exc}", file=sys.stderr)
        return 3
    try:
        result = analyze(
            puzzle,
            image,
            info=info,
            calibration=calibration,
            glyphs=GlyphStore.load(args.glyphs) if args.glyphs else GlyphStore.load(),
            frame_source=source,
        )
    except RecognitionError as exc:
        print(f"识别中止: {exc}", file=sys.stderr)
        return 3
    out_dir = Path(args.out) if args.out else None
    written = write_report(result, out_dir)
    _print_analysis(result)
    print("输出:")
    for kind, path in written.items():
        print(f"  {kind}: {path}")
    if result.status == "recalibrate":
        print("结论: 画面与标定/关卡不匹配，需要重新校准或确认关卡；本次读数不可直接使用。", file=sys.stderr)
        return 3
    return 0


def _print_analysis(result: AnalysisResult) -> None:
    recognition = result.recognition
    _print_calibration(result.calibration)
    stats = recognition.stats
    print(
        f"关卡: {result.puzzle.title} [{result.puzzle.id}] 状态: {recognition.status}\n"
        f"格子: 共 {stats['tiles']}，已翻 {stats['opened']}，未翻 {stats['unopened']}，"
        f"旗 {stats['flagged']}，问号 {stats['question']}，不可读 {stats['unreadable']}"
    )
    print(
        f"线索: 读到 {stats['clue_read']}/{stats['clue_lines']}，"
        f"颜色计数读到 {stats['counts_read']}/{len(recognition.counts)}"
    )
    counts = []
    for key, reading in recognition.counts.items():
        if reading.hud_value is None:
            counts.append(f"{key}=?")
        elif reading.flags_in_scope:
            counts.append(f"{key}={reading.hud_value}->{reading.value}（旗 {reading.flags_in_scope}）")
        else:
            counts.append(f"{key}={reading.value}")
    if counts:
        print("计数（界面读数→绝对雷数）: " + ", ".join(counts))
    opened = []
    for tile_id, reading in recognition.tiles.items():
        if reading.state.value != "opened":
            continue
        shown = reading.text if reading.text else str(reading.value)
        opened.append(f"{tile_id}={shown}")
    if opened:
        print("已翻开读数: " + ", ".join(opened))
    clue_values = [f"{key}={reading.text}" for key, reading in recognition.clues.items() if reading.value is not None]
    if clue_values:
        print("线索读数: " + ", ".join(clue_values))
    if recognition.review:
        print(f"待复核 {len(recognition.review)} 项:")
        for item in recognition.review[:10]:
            print(f"  [{item.kind}] {item.id}: {item.reason}")
        if len(recognition.review) > 10:
            print(f"  …共 {len(recognition.review)} 项，见 JSON 的 review")
    if recognition.excluded:
        print(f"未写入 Observation 的读数 {len(recognition.excluded)} 项:")
        for item in recognition.excluded[:10]:
            print(f"  [{item.kind}] {item.id}: {item.reason}")


def _print_step(report: StepReport) -> None:
    plan = report.plan
    snapshot = report.snapshot_before
    print(f"关卡: {report.puzzle.title} [{report.puzzle.id}]  模式: {report.mode}")
    if report.info is not None:
        print(
            f"窗口: hwnd={report.info.hwnd} pid={report.info.pid} "
            f"客户区={report.info.client_size[0]}x{report.info.client_size[1]} "
            f"原点={report.info.client_origin}"
        )
    if snapshot is not None:
        stats = snapshot.recognition.stats
        print(
            f"快照: 状态 {snapshot.status}，已翻 {stats['opened']}，旗 {stats['flagged']}，"
            f"问号 {stats['question']}，扣下读数 {stats['excluded']}"
        )
    if plan is not None:
        print(
            f"计划: {plan.kind.value} 格子 {plan.tile_id}  "
            f"客户区像素 ({plan.client_point[0]:.1f}, {plan.client_point[1]:.1f})  "
            f"屏幕像素 {plan.screen_point}  "
            f"反投影 ({plan.source_point[0]:.2f}, {plan.source_point[1]:.2f})"
        )
        print(f"  求解: {plan.round_status}，本轮候选 {len(plan.candidates)} 个动作")
    for check in report.checks:
        mark = "ok" if check.ok else "失败"
        print(f"  预检 [{mark}] {check.name}: {check.detail}")
    if report.feedback:
        feedback = report.feedback
        print(
            f"反馈: {feedback['result']}，轮询 {feedback['attempts']} 次，"
            f"用时 {feedback['elapsed_s']}s"
        )
        if feedback.get("reading"):
            reading = feedback["reading"]
            print(
                f"  目标格读数: {reading['state']} value={reading['value']} "
                f"text={reading['text']!r} 置信度 {reading['confidence']}"
            )
        if feedback.get("detail"):
            print(f"  {feedback['detail']}")
    if report.confirmed:
        confirmed = report.confirmed
        print(
            f"确认: 格子 {confirmed['tile_id']} → {confirmed['state']} "
            f"value={confirmed['value']} text={confirmed.get('text')!r}"
        )
    if report.observation_after:
        observation = report.observation_after
        print(
            f"新观察: 已翻 {len(observation['open_clues'])}，"
            f"线索/计数 {len(observation['clue_counts'])}，"
            f"confirmed_mines {observation['confirmed_mines']}"
        )
    if report.next_round:
        next_round = report.next_round
        print(
            f"下一轮: {next_round['status']}"
            + (f"（快照 {next_round['snapshot_status']}）" if next_round.get("snapshot_status") else "")
            + (f"，{next_round['detail']}" if next_round.get("detail") else "")
        )
        for action in next_round.get("actions", [])[:6]:
            print(f"  {action['kind']} {action['tile_id']}")
        if len(next_round.get("actions", [])) > 6:
            print(f"  …共 {len(next_round['actions'])} 个动作")
    if report.stop:
        print(f"停止: {report.stop} — {report.stop_detail}")
    elif report.mode in ("preview", "preview-frame"):
        print(f"提示: {report.stop_detail}")
    if report.artifacts:
        print("输出:")
        for kind, path in report.artifacts.items():
            print(f"  {kind}: {path}")


def _cmd_step(args: argparse.Namespace) -> int:
    puzzle = _load_puzzle(args.puzzle)
    glyphs = GlyphStore.load(args.glyphs) if args.glyphs else GlyphStore.load()
    offline_frame = args.frame and args.frame.lower() != "window"
    if offline_frame and args.execute:
        print("载入 PNG 只能预览计划；要执行点击请用 --frame window", file=sys.stderr)
        return 1
    try:
        if offline_frame:
            image = load_frame(args.frame)
            source = str(Path(args.frame).resolve())
        else:
            info = _window_from_args(args)
            image, _size = _canvas_frame(args, info, settle=0.25)
            info = find_window(hwnd=info.hwnd)
            source = f"window:{info.title}"
    except (WindowError, OSError) as exc:
        print(f"获取画面失败: {exc}", file=sys.stderr)
        return 1
    try:
        calibration = resolve_calibration(puzzle, image, path=args.calibration, auto=not args.no_auto)
    except (CalibrationError, ValueError) as exc:
        print(f"需要重新校准: {exc}", file=sys.stderr)
        return 3
    if offline_frame:
        result = analyze(
            puzzle, image, calibration=calibration, glyphs=glyphs, frame_source=source
        )
        report = StepReport(
            puzzle=puzzle,
            calibration=calibration,
            snapshot_before=result,
            mode="preview-frame",
            generated_at=result.generated_at,
        )
        try:
            report.plan = plan_step(puzzle, result, time_limit=args.time_limit)
        except StepError as exc:
            report.stop = "untrusted-snapshot" if not result.recognition.trusted else "solver"
            report.stop_detail = str(exc)
            write_step_report(report, args.out)
            _print_step(report)
            return 3
        report.stop_detail = "预览模式（载入 PNG）：只输出计划，未发送点击"
        write_step_report(report, args.out)
        _print_step(report)
        return 0

    report = execute_step(
        puzzle,
        info=info,
        calibration=calibration,
        glyphs=glyphs,
        execute=args.execute,
        time_limit=args.time_limit,
        poll_interval=args.interval,
        poll_budget=args.budget,
        hold=args.hold,
        locate_settle=args.locate_settle,
        after_settle=args.after_settle,
        out_dir=args.out,
        title_probe=make_title_probe(
            game_dir=getattr(args, "game_dir", None),
            reuse=False if getattr(args, "no_title_reuse", False) else None,
        ),
    )
    _print_step(report)
    if report.ok:
        return 0
    if report.stop in (
        "untrusted-snapshot",
        "solver",
        "unclear-reading",
        "title-conflict",
        "left-board",
        "structure-mismatch",
        "tile-conflict",
        "identity-unverifiable",
    ):
        return 3
    return 2


def _canvas_frame(args: argparse.Namespace, info, *, settle: float = 0.25):
    """按游戏 ``config.txt`` 声明的画布尺寸抓帧（阶段 13）。

    窗口放大只会露出桌面，所以抓帧只取画布子矩形；读不到声明或客户区小于画布时
    退回整块客户区，让随后的标定/预检给出明确结论。
    """
    from .install import declared_canvas, find_game_dir

    try:
        game_dir = find_game_dir(explicit=getattr(args, "game_dir", None), pid=info.pid)
        declared = declared_canvas(game_dir)
    except Exception:  # noqa: BLE001 - 找不到安装目录只影响画布裁剪
        declared = None
    if declared is None:
        return capture_client(info, settle=settle), info.client_size
    size = (min(declared[0], info.client_size[0]), min(declared[1], info.client_size[1]))
    image, geometry = capture_canvas(info, size, settle=settle)
    return image, geometry.canvas_size


def _cmd_learn(args: argparse.Namespace) -> int:
    # 学习模板需要真实雷位贴标签；主线关卡用导出文件里的雷位，实机求解不带。
    puzzle = _load_puzzle(args.puzzle, include_answers=bool(getattr(args, "answers", False)))
    try:
        image, info, _source = _resolve_frame(args)
        calibration = resolve_calibration(puzzle, image, path=args.calibration, auto=not args.no_auto)
    except (WindowError, CalibrationError, ValueError) as exc:
        print(f"准备失败: {exc}", file=sys.stderr)
        return 1
    expectations: dict[str, int] = {}
    for item in args.expect_count or []:
        try:
            key, raw = item.split("=", 1)
            expectations[key.strip()] = int(raw)
        except ValueError:
            print(f"无法解析 --expect-count {item!r}，应为 key=数值", file=sys.stderr)
            return 1
    directory = Path(args.glyphs) if args.glyphs else default_glyph_directory()
    store = GlyphStore.load(directory)
    before = len(store)
    store, report = learn_glyphs(
        puzzle, image, calibration, store=store, count_expectations=expectations
    )
    written = store.save(directory)
    print(f"模板: {report['added']}  跳过样本 {report['skipped']}  模板数 {before}->{len(store)}")
    print(f"已写入: {written}")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    left = json.loads(Path(args.a).read_text(encoding="utf-8"))
    right = json.loads(Path(args.b).read_text(encoding="utf-8"))
    differences = compare_readings(left, right)
    if not differences:
        print(f"读数一致: {args.a} == {args.b}")
        return 0
    print(f"发现 {len(differences)} 处差异:")
    for line in differences:
        print(f"  {line}")
    return 1


def _print_run(report: RunReport) -> None:
    print(f"关卡: {report.puzzle.title} [{report.puzzle.id}]  模式: {report.mode}")
    if report.window is not None:
        print(
            f"窗口: hwnd={report.window.hwnd} pid={report.window.pid} "
            f"客户区={report.window.client_size[0]}x{report.window.client_size[1]} "
            f"原点={report.window.client_origin}"
        )
    if report.preview is not None:
        plan = report.preview["plan"]
        print(
            f"首轮计划: {plan['action']['kind']} 格子 {plan['action']['tile_id']} "
            f"屏幕像素 {plan['screen_point']}（快照 {report.preview['snapshot_status']}）"
        )
    for step in report.steps:
        action = step.action
        line = f"  [{step.index}] {action.get('kind')} {action.get('tile_id')}"
        if step.click is not None:
            line += f"  屏幕 {step.click.get('screen_point')}"
        if step.confirmed:
            line += (
                f"  → {step.confirmed.get('state')} value={step.confirmed.get('value')}"
                f" text={step.confirmed.get('text')!r}"
            )
        if step.new_clues:
            opened = step.new_clues.get("open_clues", {})
            if opened:
                line += "  新增 " + ", ".join(f"{key}={value}" for key, value in opened.items())
        if step.stop:
            line += f"  [停止 {step.stop}]"
        print(line)
    for batch in report.batches:
        print(
            f"批次 {batch['batch_id']}（证明快照 {batch['proof_id']}）: "
            f"{batch['size']} 个动作，已发送 {batch['sent']}，跳过 {batch['skipped']}，"
            f"未发送 {batch['unsent']}"
        )
        if batch.get("sent"):
            print(
                f"  首击→末击 {batch['span_s']}s，按下间隔中位 {batch['interval_median_s']}s "
                f"P95 {batch['interval_p95_s']}s，批尾确认 {batch['tail_confirm_s']}s"
            )
        if batch.get("stop"):
            print(f"  [停止 {batch['stop']}] {batch.get('stop_detail') or ''}")
    if report.victory is not None:
        print(f"胜利检测: {report.victory.confirmed} — {report.victory.detail}")
    timings = report.totals
    if timings:
        print(
            "耗时: 捕获 {capture_s}s，识别 {recognize_s}s，求解 {solve_s}s，确认 {confirm_s}s，"
            "总 {total_s}s（{captures} 帧，{actions} 个动作）".format(**timings)
        )
        if timings.get("confirm_median_s") is not None:
            print(
                f"确认延迟: 中位数 {timings['confirm_median_s']}s，"
                f"P95 {timings['confirm_p95_s']}s，最大 {timings['confirm_max_s']}s"
                f"（{timings.get('confirm_samples', 0)} 次动作）；"
                f"失焦暂停 {timings.get('focus_pauses', 0)} 次"
            )
        if timings.get("click_span_s") is not None:
            print(
                f"整段点击: 首击→末击 {timings['click_span_s']}s"
                f"（{timings['actions']} 个动作）"
            )
        if timings.get("feedback_capture_s"):
            print(
                f"轮询内部: 抓帧 {timings.get('feedback_capture_s', 0)}s，"
                f"单格识别 {timings.get('feedback_read_s', 0)}s，"
                f"等待 {timings.get('feedback_sleep_s', 0)}s"
            )
        if timings.get("batch_count"):
            print(
                f"批量: {timings['batch_count']} 批 / {timings['batch_actions']} 个动作，"
                f"发送 {timings.get('batch_sent', 0)}，跳过 {timings.get('batch_skipped', 0)}，"
                f"未发送 {timings.get('batch_unsent', 0)}；"
                f"整帧识别 {timings.get('full_frame_recognitions', 0)} 次，"
                f"求解 {timings.get('solve_calls', 0)} 次，"
                f"单格核对 {timings.get('probes', 0)} 次"
            )
        if timings.get("press_interval_median_s") is not None:
            print(
                f"批内按下间隔: 中位数 {timings['press_interval_median_s']}s，"
                f"P95 {timings['press_interval_p95_s']}s；"
                f"首击→末击中位 {timings.get('batch_span_median_s', 0)}s，"
                f"批尾确认中位 {timings.get('batch_tail_median_s', 0)}s"
            )
    print(f"结束: {report.status}/{report.stop} — {report.stop_detail}")
    if report.artifacts:
        print("输出:")
        for kind, path in report.artifacts.items():
            print(f"  {kind}: {path}")


def _timing_from_args(args: argparse.Namespace) -> TimingConfig:
    """``--preset`` 为底，显式给出的时间参数逐项覆盖。"""
    preset = PRESETS[args.preset]()
    # 字段名与命令行 dest 不完全一致（--interval/--budget）。
    fields = (
        ("initial_settle", "initial_settle"),
        ("locate_settle", "locate_settle"),
        ("hold", "hold"),
        ("after_settle", "after_settle"),
        ("after_retry_settle", "after_retry_settle"),
        ("after_retry_delay", "after_retry_delay"),
        ("after_attempts", "after_attempts"),
        ("feedback_interval", "interval"),
        ("feedback_budget", "budget"),
        ("victory_settle", "victory_settle"),
        ("victory_interval", "victory_interval"),
        ("focus_wait", "focus_wait"),
        ("focus_poll", "focus_poll"),
        ("max_focus_resumes", "max_focus_resumes"),
        ("batch_size", "batch_size"),
        ("batch_interval", "batch_interval"),
    )
    overrides = {}
    for field, dest in fields:
        value = getattr(args, dest, None)
        if value is not None:
            overrides[field] = value
    if getattr(args, "no_batch", False):
        overrides["batch_size"] = 1
        overrides["batch_interval"] = 0.0
    if getattr(args, "no_reuse", False):
        # 阶段 2B-1 的独立回退开关：关掉"复用上一批批尾快照"，其余流程不变。
        overrides["carry_tail"] = False
    if getattr(args, "no_incremental", False):
        # 阶段 2B-2 的独立回退开关：每帧整帧全读，逐格缓存不再参与判定。
        overrides["incremental_mode"] = "off"
    elif getattr(args, "incremental_compare", False):
        # 比对模式：照样全读，但把「本来会跳过的读数」与全读结果逐个比，差异进日志。
        overrides["incremental_mode"] = "compare"
    if getattr(args, "advance", False):
        overrides["advance_mode"] = "on"
    if getattr(args, "no_advance", False):
        # 阶段 2B-3 的独立回退开关：不在标雷期间预读，末击后按原流程整帧识别。
        overrides["advance_mode"] = "off"
    if getattr(args, "advance_min_flags", None) is not None:
        overrides["advance_min_flags"] = max(1, int(args.advance_min_flags))
    if getattr(args, "no_background_fast", False):
        # 阶段 2B-4：只关背景统计快路（区域截图始终启用），用于同版对照。
        overrides["background_fast"] = False
    if getattr(args, "background_probe", None) is not None:
        # 阶段 3A-B：精确背景候选统计的独立开关（默认取 TimingConfig）。
        overrides["background_probe"] = bool(args.background_probe)
    return preset.with_changes(**overrides)


def _print_binding(binding: dict) -> None:
    """打印绑定身份基线；CLI 与 GUI 共用同一份核对结果。"""
    title = binding.get("title") or {}
    if title:
        state = "匹配" if title.get("match") else ("冲突" if title.get("conflict") else "不可用")
        print(f"标题: {state}" + (f"（{title.get('top_label')}）" if title.get("top_label") else ""))
    identity = binding.get("identity") or {}
    if identity:
        print(
            f"身份基线: 线索 {identity.get('clue_values', 0)} 条，"
            f"已翻格 {identity.get('opened_ids', 0)} 个，"
            f"可靠数字 {identity.get('opened_values', 0)} 个，"
            f"标题{'已确认' if identity.get('title_confirmed') else '未确认'}"
        )
    if binding.get("detail"):
        print(f"绑定: {binding['detail']}")


def _save_binding_frame(puzzle: Puzzle, binding: dict, out: str | None) -> None:
    """把冲突帧写到输出目录，便于事后核对标题与数字。"""
    snapshot = binding.get("snapshot")
    if snapshot is None:
        return
    target = (
        Path(out)
        if out
        else DEFAULT_OUTPUT_ROOT / puzzle.id / f"binding_{_timestamp()}"
    )
    path = save_binding_frame(snapshot, target / "binding_frame.png")
    if path:
        print(f"冲突帧: {path}")


def _cmd_run(args: argparse.Namespace) -> int:
    puzzle = _load_puzzle(args.puzzle)
    glyphs = GlyphStore.load(args.glyphs) if args.glyphs else GlyphStore.load()
    timings = _timing_from_args(args)
    info = _window_from_args(args)
    try:
        image, _size = _canvas_frame(args, info, settle=timings.initial_settle)
        info = find_window(hwnd=info.hwnd)
    except WindowError as exc:
        print(f"获取画面失败: {exc}", file=sys.stderr)
        return 1
    try:
        calibration = resolve_calibration(
            puzzle, image, path=args.calibration, auto=not args.no_auto
        )
    except (CalibrationError, ValueError) as exc:
        print(f"需要重新校准: {exc}", file=sys.stderr)
        return 3
    title_probe = make_title_probe(
        game_dir=getattr(args, "game_dir", None),
        reuse=False if getattr(args, "no_title_reuse", False) else None,
    )
    try:
        backend, binding = bind_live_backend(
            puzzle,
            info,
            calibration,
            glyphs=glyphs,
            timings=timings,
            title_probe=title_probe,
        )
    except SessionStop as exc:
        print(f"绑定失败: {exc.detail}", file=sys.stderr)
        return 2
    _print_binding(binding)
    if not binding["ok"]:
        _save_binding_frame(puzzle, binding, args.out)
        return 3
    report = run_continuous(
        puzzle,
        backend,
        execute=args.execute,
        max_actions=args.max_actions,
        time_limit=args.time_limit,
        victory_budget=args.victory_budget,
        timings=timings,
        out_dir=args.out,
    )
    _print_run(report)
    if report.status == "complete" or report.stop == "preview":
        return 0
    if report.stop in (
        "verify-untrusted",
        "after-review",
        "untrusted-snapshot",
        "needs-review",
        "recalibrate",
        "complete-unconfirmed",
        "no-action",
        "action-unproven",
        "stale-plan",
        "no-plan",
    ) or (report.stop or "").startswith("solver-"):
        return 3
    return 2


def _print_event(event: dict) -> None:
    kind = event["type"]
    head = f"[{event['sequence']}] {kind}  关卡 {event['level_id']}"
    if event.get("snapshot_id"):
        head += f"  快照 {event['snapshot_id']}"
    if event.get("action_id"):
        head += f"  动作 {event['action_id']}"
    print(head)
    if kind == "plan":
        action = event["action"]
        click = event.get("click") or {}
        print(
            f"  计划: {action['kind']} {action['tile_id']}  屏幕 {click.get('screen_point')}  "
            f"客户区 {click.get('client_point')}"
        )
        print(
            f"  求解: {event['round']['status']}，候选 {len(event['candidates'])}；"
            f"已翻格 {len(event['tiles']['opened'])}，线索/计数 {len(event['clues'])}"
        )
        for check in event["checks"]:
            mark = "ok" if check["ok"] else "失败"
            print(f"  预检 [{mark}] {check['name']}: {check['detail']}")
        batch = event.get("batch")
        if batch:
            print(
                f"  批次 {batch['batch_id']}（证明快照 {batch['proof_id']}）："
                f"{batch['size']} 个动作 " + ", ".join(batch["action_ids"])
            )
            for item in batch["actions"]:
                print(
                    f"    {item['action_id']} {item['action']['kind']} {item['action']['tile_id']}"
                    f"  屏幕 {item['click']['screen_point'] if item.get('click') else None}"
                )
        print("  状态: 已暂停，未发送输入；执行一次需要明确的 execute(action_id)")
    elif kind == "batch_confirm":
        print(
            f"  批次 {event.get('batch_id')}（证明快照 {event.get('proof_id')}）："
            f"发送 {event.get('sent')}，跳过 {event.get('skipped')}，未发送 {event.get('unsent')}"
        )
        for item in event.get("actions", []):
            confirmed = item.get("confirmed") or {}
            line = (
                f"    {item.get('action_id')} {item['action']['kind']} {item['action']['tile_id']}"
                f"  [{item.get('disposition')}]"
            )
            if confirmed:
                line += f" → {confirmed.get('state')} value={confirmed.get('value')}"
            if item.get("press_interval_s") is not None:
                line += f"  间隔 {item['press_interval_s']}s"
            print(line)
        if event.get("auto_opened"):
            print(f"  自动展开: {', '.join(event['auto_opened'])}")
        if event.get("sent", 0) > 1:
            print(
                f"  首击→末击 {event.get('span_s')}s，间隔中位 {event.get('interval_median_s')}s "
                f"P95 {event.get('interval_p95_s')}s，批尾确认 {event.get('tail_confirm_s')}s"
            )
        observation = event.get("observation_after") or {}
        print(
            f"  新观察: 已翻 {len(observation.get('open_clues', {}))}，"
            f"confirmed_mines {len(observation.get('confirmed_mines', []))}"
        )
    elif kind == "confirm":
        confirmed = event.get("confirmed") or {}
        print(
            f"  确认: {confirmed.get('tile_id')} → {confirmed.get('state')} "
            f"value={confirmed.get('value')} text={confirmed.get('text')!r}"
        )
        if event.get("auto_opened"):
            print(f"  自动展开: {', '.join(event['auto_opened'])}")
        observation = event.get("observation_after") or {}
        print(
            f"  新观察: 已翻 {len(observation.get('open_clues', {}))}，"
            f"confirmed_mines {len(observation.get('confirmed_mines', []))}"
        )
        feedback = event.get("feedback") or {}
        if feedback:
            print(
                f"  反馈: {feedback.get('result')}，轮询 {feedback.get('attempts')} 次，"
                f"确认 {feedback.get('elapsed_s')}s"
            )
        victory = event.get("victory")
        if victory and victory.get("confirmed"):
            print(f"  胜利: {victory.get('detail')}")
    elif kind == "pause":
        print(f"  暂停: {event.get('code')} — {event.get('detail')}")
        if event.get("click"):
            print(f"  已发出的点击: {event['click'].get('screen_point')}（不追加）")
    elif kind == "end":
        print(f"  终局: {event.get('status')} — {event.get('detail')}")
        victory = event.get("victory")
        if victory:
            print(f"  胜利: {victory.get('confirmed')} — {victory.get('detail')}")


def _session_exit_code(event: dict) -> int:
    if event["type"] in ("confirm", "batch_confirm", "plan"):
        return 0
    if event["type"] == "end":
        return 0 if event.get("status") == "board-complete" else 2
    return 3 if event.get("code") in (
        "untrusted-snapshot",
        "needs-review",
        "recalibrate",
        "solver",
        "no-action",
        "stale-plan",
        "no-plan",
    ) or (event.get("code") or "").startswith("solver-") else 2


def _cmd_session(args: argparse.Namespace) -> int:
    """计划 → 暂停 → （可选）执行一次 → 确认；事件写进 events.jsonl。"""
    puzzle = _load_puzzle(args.puzzle)
    glyphs = GlyphStore.load(args.glyphs) if args.glyphs else GlyphStore.load()
    timings = _timing_from_args(args)
    info = _window_from_args(args)
    try:
        image, _size = _canvas_frame(args, info, settle=timings.initial_settle)
        info = find_window(hwnd=info.hwnd)
    except WindowError as exc:
        print(f"获取画面失败: {exc}", file=sys.stderr)
        return 1
    try:
        calibration = resolve_calibration(
            puzzle, image, path=args.calibration, auto=not args.no_auto
        )
    except (CalibrationError, ValueError) as exc:
        print(f"需要重新校准: {exc}", file=sys.stderr)
        return 3
    title_probe = make_title_probe(
        game_dir=getattr(args, "game_dir", None),
        reuse=False if getattr(args, "no_title_reuse", False) else None,
    )
    try:
        backend, binding = bind_live_backend(
            puzzle,
            info,
            calibration,
            glyphs=glyphs,
            timings=timings,
            title_probe=title_probe,
        )
    except SessionStop as exc:
        print(f"绑定失败: {exc.detail}", file=sys.stderr)
        return 2
    _print_binding(binding)
    if not binding["ok"]:
        _save_binding_frame(puzzle, binding, args.out)
        return 3
    controller = StepController(
        puzzle,
        backend,
        execute=args.execute or args.confirm,
        time_limit=args.time_limit,
        timings=timings,
    )
    plan_event = controller.prepare()
    _print_event(plan_event)
    result_event = plan_event
    if plan_event["type"] == "plan" and (args.execute or args.confirm):
        if args.confirm:
            try:
                input("计划已就绪。核对后按回车执行一次（Ctrl+C 取消）…")
            except (KeyboardInterrupt, EOFError):
                result_event = controller.pause("cancelled", "用户取消，未发送输入")
                _print_event(result_event)
        if result_event is plan_event:
            result_event = controller.execute(plan_event["action_id"])
            _print_event(result_event)
            if result_event["type"] == "confirm":
                next_event = controller.prepare()
                _print_event(next_event)

    out_dir = (
        Path(args.out)
        if args.out
        else DEFAULT_OUTPUT_ROOT / puzzle.id / f"session_{_timestamp()}"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    events_path = out_dir / "events.jsonl"
    events_path.write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in controller.events) + "\n",
        encoding="utf-8",
    )
    session_path = out_dir / "session.json"
    session_path.write_text(
        json.dumps(controller.to_json(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"已写入: {events_path}")
    print(f"已写入: {session_path}")
    return _session_exit_code(result_event)


def _cmd_audit(args: argparse.Namespace) -> int:
    puzzle = _load_puzzle(args.puzzle)
    try:
        trajectory = json.loads(Path(args.trajectory).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"读取轨迹失败: {exc}", file=sys.stderr)
        return 1
    audit = audit_trajectory(trajectory, puzzle, time_limit=args.time_limit)
    print(f"轨迹: {args.trajectory}  关卡: {puzzle.title} [{puzzle.id}]")
    for item in audit["steps"]:
        recorded = item["recorded_action"]
        mark = "已证明" if item["proven"] else "未证明"
        batch = f"  批次 {item['batch_id']}" if item.get("batch_id") else ""
        print(
            f"  [{item['index']}] {recorded.get('kind')} {recorded.get('tile_id')}  "
            f"{mark}（重解 {item['status']}，候选 {item['proven_count']} 个；"
            f"{item.get('disposition')}）{batch}"
        )
        if item["unflag"]:
            proof = item["safety_proof"]
            execution = item["execution"]
            print(
                f"      安全证明: {'通过' if proof['ok'] else '拒绝'}"
                f"（目标由 reveal 背书={proof['target_proven']}）"
                + (f"；{'；'.join(proof['problems'])}" if proof["problems"] else "")
            )
            if not execution["applicable"]:
                print(f"      执行确认: 不适用（{execution['detail']}）")
            else:
                print(
                    f"      执行确认: {'通过' if execution['confirmed'] else '拒绝'}"
                    f"（{execution['state_before']} → {execution['state_after']}）"
                    + (f"；{'；'.join(execution['problems'])}" if execution["problems"] else "")
                )
    for batch in audit.get("batches", []):
        shared = "一致" if batch["shared_consistent"] else "不一致"
        print(
            f"  批次 {batch['batch_id']}（证明快照 {batch['proof_id']}）: "
            f"{batch['proven']}/{batch['actions']} 个动作从同一份快照复证，"
            f"共享证明与冻结观察{shared}"
            f"（proof_id {batch['proof_ids']}，观察指纹 {batch['observation_ids']}），"
            f"处置 {batch['dispositions']}"
        )
    offline = audit["offline"]
    if offline.get("available"):
        print(
            f"离线对照: {offline['status']}，{offline['rounds']} 轮"
            + (f"（{offline['detail']}）" if offline.get("detail") else "")
        )
    else:
        print(
            "离线对照: 不可用"
            + (f"（{offline['detail']}）" if offline.get("detail") else "")
        )
    unflag = audit.get("unflag") or {}
    if unflag.get("total"):
        print(
            f"去旗: {unflag['total']} 个动作，安全证明通过 {unflag['safety_proven']}，"
            f"执行确认通过 {unflag['executed_confirmed']}/{audit.get('execution_checked', 0)}"
            + (
                f"（{unflag['not_applicable']} 个未发生点击）"
                if unflag.get("not_applicable")
                else ""
            )
        )
    if audit.get("execution_rejected"):
        for item in audit["execution_rejected"]:
            print(f"  执行确认被拒绝 [{item['index']}] {item.get('action_id')}: "
                  + "；".join(item["problems"]))
    if audit.get("execution_contradicted"):
        for item in audit["execution_contradicted"]:
            print(
                f"  处置与实际动作矛盾 [{item['index']}] {item.get('action_id')}"
                f"（处置 {item['disposition']}）: " + "；".join(item["problems"])
            )
    print(f"执行核对口径: {'严格（轨迹格式 ≥ 4）' if audit.get('execution_strict') else '旧轨迹（仅核对前后状态）'}")
    if audit.get("execution_unconfirmed"):
        indexes = ", ".join(str(item["index"]) for item in audit["execution_unconfirmed"])
        print(
            f"已发但缺乏确认: {len(audit['execution_unconfirmed'])} 个动作"
            f"（索引 {indexes}）；不计入拒绝，按未确认报告"
        )
    print(
        f"结论: {'全部动作在点击前均已证明' if audit['all_proven'] else '存在未证明动作'}"
        + (
            "，同批共享证明与冻结观察一致"
            if audit["shared_consistent"]
            else "，同批 proof_id 或冻结观察不一致"
        )
        + (
            "，动作执行核对全部通过"
            if audit.get("execution_ok")
            else "，存在未通过物理执行核对的动作"
        )
    )
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"已写入: {target}")
    return 0 if audit["ok"] else 1


def _format_state_target(evidence: dict) -> str:
    action = evidence["action"]
    return f"{action['kind']} {action['tile_id']} → {evidence['target_state']}"


def _print_evidence(evidence: dict) -> None:
    label = evidence.get("action_id") or f"step {evidence.get('step_index')}"
    print(f"  [{label}] {_format_state_target(evidence)}  模式 {evidence['mode']}")
    if evidence["mode"] == "propagation":
        propagation = evidence["propagation"]
        print(
            f"    传播链 {len(propagation['chain'])} 步"
            f"（不动点共 {propagation['steps_total']} 步，目标步骤 {propagation['target_step_id']}）"
        )
        for step in propagation["chain"]:
            assigned = ", ".join(
                f"{item['tile_id']}:{item['state']}" for item in step["assigned"][:6]
            )
            if len(step["assigned"]) > 6:
                assigned += f" 等 {len(step['assigned'])} 格"
            print(
                f"      {step['step_id']} {step['rule']} "
                f"[{', '.join(step['constraint_ids'])}] → {assigned}"
            )
    else:
        exact = evidence["exact"]
        print(
            f"    精确求解：分量 {exact['component_size']} 条 → 充分集 {exact['sufficient_size']} 条"
            f"（移除 {exact['removed']}，超时 {exact['timeout']}），"
            f"{exact['assumption']['label']} 后无解"
        )
        print(f"    充分约束: {', '.join(item['id'] for item in evidence['constraints'])}")
    highlight = evidence["highlight"]
    print(
        f"    高亮: 目标 {highlight['target']['tile_id']}，"
        f"数字格 {len(highlight['number_tiles'])}，线索 {len(highlight['clues'])}，"
        f"参与推理 {len(highlight['inference'])} 格，浏览邻域 {len(highlight['reference'])} 格，"
        f"点位 {'有' if evidence.get('locations', {}).get('tiles') else '无'}"
    )


def _cmd_evidence(args: argparse.Namespace) -> int:
    puzzle = _load_puzzle(args.puzzle)
    source = args.trajectory or args.session
    try:
        document = json.loads(Path(source).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"读取{('轨迹' if args.trajectory else '会话')}失败: {exc}", file=sys.stderr)
        return 1
    data = document.get("calibration")
    try:
        calibration = calibration_for(puzzle, data, path=args.calibration)
    except (OSError, ValueError) as exc:
        print(f"标定不可用: {exc}", file=sys.stderr)
        return 1
    try:
        if args.trajectory:
            steps = select_steps(
                document, index=args.index, action_id=args.action, batch_id=args.batch
            )
            evidences = [
                evidence_for_step(
                    step,
                    puzzle,
                    calibration=calibration,
                    time_limit=args.time_limit,
                    minimize=not args.no_minimize,
                )
                for step in steps
            ]
        else:
            entries = select_plan_actions(
                document, action_id=args.action, batch_id=args.batch
            )
            evidences = [
                evidence_for_plan(
                    entry,
                    puzzle,
                    calibration=calibration,
                    time_limit=args.time_limit,
                    minimize=not args.no_minimize,
                )
                for entry in entries
            ]
    except (EvidenceLookupError, EvidenceError, ValueError) as exc:
        print(f"无法生成依据: {exc}", file=sys.stderr)
        return 1

    print(f"来源: {source}  关卡: {puzzle.title} [{puzzle.id}]")
    failures = 0
    for evidence in evidences:
        _print_evidence(evidence)
        if not args.no_verify:
            result = verify_with_puzzle(evidence, puzzle, time_limit=args.verify_time_limit)
            evidence["verification"] = result
            status = "通过" if result["ok"] else "失败"
            print(f"    独立复证: {status}；" + "；".join(result["checks"]))
            for error in result["errors"]:
                print(f"      错误: {error}")
            failures += 0 if result["ok"] else 1
        if args.out:
            target = write_evidence(evidence, args.out)
            print(f"    已写入: {target}")
    if failures:
        print(f"复证失败 {failures}/{len(evidences)} 份", file=sys.stderr)
        return 1
    return 0


def _add_window_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--window", default="Tametsi", help="窗口标题子串（默认 Tametsi）")
    parser.add_argument("--hwnd", type=int, help="窗口句柄")
    parser.add_argument("--pid", type=int, help="进程 ID")


def _add_timing_args(parser: argparse.ArgumentParser) -> None:
    """阶段 4 的可调等待参数；未显式给出时用 ``--preset`` 的值。"""
    parser.add_argument(
        "--preset",
        choices=sorted(PRESETS),
        default="baseline",
        help="等待参数预设：baseline=阶段 3 固定值，fast=阶段 4 快配置",
    )
    parser.add_argument("--initial-settle", type=float, help="开局抓帧整屏等待（秒）")
    parser.add_argument("--locate-settle", type=float, help="鼠标定位后、按下前的等待（秒）")
    parser.add_argument("--hold", type=float, help="按键按下持续时间（秒）")
    parser.add_argument("--after-settle", type=float, help="点击后第一张整帧等待（秒）")
    parser.add_argument(
        "--retry-settle", dest="after_retry_settle", type=float, help="动画期重试整帧等待（秒）"
    )
    parser.add_argument(
        "--retry-delay", dest="after_retry_delay", type=float, help="动画期重试间隔（秒）"
    )
    parser.add_argument(
        "--after-attempts", dest="after_attempts", type=int, help="点击后整帧最多尝试次数"
    )
    parser.add_argument("--interval", type=float, help="反馈轮询间隔（秒）")
    parser.add_argument("--budget", type=float, help="反馈轮询预算（秒）")
    parser.add_argument("--victory-settle", type=float, help="等待胜利画面的整帧等待（秒）")
    parser.add_argument("--victory-interval", type=float, help="等待胜利画面的轮询间隔（秒）")
    parser.add_argument(
        "--wait-focus",
        dest="focus_wait",
        type=float,
        help="失焦暂停后等待用户切回前台的时限（秒，0=立即停止）",
    )
    parser.add_argument("--focus-poll", type=float, help="失焦等待的轮询间隔（秒）")
    parser.add_argument("--max-focus-resumes", type=int, help="失焦暂停恢复次数上限")
    parser.add_argument(
        "--batch-size",
        dest="batch_size",
        type=int,
        help="同一份证明快照最多连续派发多少个动作（0=本轮全部，1=单步；默认取 --preset）",
    )
    parser.add_argument(
        "--batch-interval",
        dest="batch_interval",
        type=float,
        help="批内相邻两次按下的最小间隔（秒）",
    )
    parser.add_argument(
        "--no-batch", action="store_true", help="关闭批量派发，退回一次一个动作"
    )
    parser.add_argument(
        "--no-reuse",
        action="store_true",
        help="不复用上一批的批尾整帧（阶段 2B-1 回退开关；每轮重新抓帧识别）",
    )
    parser.add_argument(
        "--no-incremental",
        dest="no_incremental",
        action="store_true",
        help="关闭逐格增量识别（阶段 2B-2 回退开关；每帧整帧全读）",
    )
    parser.add_argument(
        "--incremental-compare",
        dest="incremental_compare",
        action="store_true",
        help="逐格增量比对模式：每帧仍全读，但算出「本来会跳过谁」并记录差异（诊断用）",
    )
    advance_group = parser.add_mutually_exclusive_group()
    advance_group.add_argument(
        "--advance", action="store_true", help="开启实验性标雷预读（默认关闭）"
    )
    advance_group.add_argument(
        "--no-advance",
        dest="no_advance",
        action="store_true",
        help="关闭标雷期间提前识别（阶段 2B-3 回退开关；末击后按原流程整帧识别）",
    )
    parser.add_argument(
        "--advance-min-flags",
        dest="advance_min_flags",
        type=int,
        default=None,
        help="本批至少还剩多少面旗才启动提前识别（默认 5）",
    )
    parser.add_argument(
        "--no-background-fast",
        dest="no_background_fast",
        action="store_true",
        help="只关背景统计快路（阶段 2B-4 对照开关；区域抓图始终启用）",
    )
    parser.add_argument(
        "--no-title-reuse",
        dest="no_title_reuse",
        action="store_true",
        help="关闭标题评分复用（阶段 3A 对照开关；每帧仍完整提取并评分）",
    )
    parser.add_argument(
        "--background-probe",
        dest="background_probe",
        action="store_true",
        default=None,
        help="开启精确背景候选统计（阶段 3A-B；默认见 TimingConfig）",
    )
    parser.add_argument(
        "--no-background-probe",
        dest="background_probe",
        action="store_false",
        default=None,
        help="关闭精确背景候选统计（阶段 3A-B 对照开关）",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tametsi.live",
        description="Tametsi 实机定位、观察、单步、逐步事件与连续通关（阶段 4）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    capture = sub.add_parser("capture", help="抓取指定 Tametsi 窗口的客户区")
    capture.add_argument("--puzzle", required=True, help="与当前画面一致的手动打开关卡 .puz")
    _add_window_args(capture)
    capture.add_argument("-o", "--out", help="输出目录（默认 live/.local-data/output/<关卡>/<时间>）")
    capture.set_defaults(func=_cmd_capture)

    calibrate = sub.add_parser("calibrate", help="标定源坐标到客户区像素的变换")
    calibrate.add_argument("--puzzle", required=True)
    calibrate.add_argument("--frame", required=True, help="客户区 PNG；也接受 window 表示现场抓取")
    _add_window_args(calibrate)
    calibrate.add_argument("--auto", action="store_true", help="用连通域中心自动标定（默认）")
    calibrate.add_argument("--ids", help="手工点选的格子 ID 列表，如 0,4,80（配合 --interactive）")
    calibrate.add_argument("--interactive", action="store_true", help="打开窗口按 --ids 顺序点选")
    calibrate.add_argument("--pairs", help="直接给点对，如 \"0:248,132;80:775,660\"")
    calibrate.add_argument("--counts", nargs="*", help="颜色计数锚点 key=x,y[,w,h]")
    calibrate.add_argument("--label-height", type=float, help="线索标签的字高（像素）")
    calibrate.add_argument("--save", help="标定 JSON 路径")
    calibrate.set_defaults(func=_cmd_calibrate)

    analyze_cmd = sub.add_parser("analyze", help="识别一帧画面并输出叠加图与 JSON")
    analyze_cmd.add_argument("--puzzle", required=True)
    analyze_cmd.add_argument("--frame", required=True, help="客户区 PNG；也接受 window 表示现场抓取")
    _add_window_args(analyze_cmd)
    analyze_cmd.add_argument("--calibration", help="标定 JSON；缺省用默认路径或自动标定")
    analyze_cmd.add_argument("--no-auto", action="store_true", help="禁止自动标定")
    analyze_cmd.add_argument("--glyphs", help="字符模板目录")
    analyze_cmd.add_argument("-o", "--out", help="输出目录")
    analyze_cmd.set_defaults(func=_cmd_analyze)

    learn = sub.add_parser("learn", help="用一帧真实画面自举数字/问号模板")
    learn.add_argument("--puzzle", required=True)
    learn.add_argument("--frame", required=True, help="客户区 PNG；也接受 window 表示现场抓取")
    _add_window_args(learn)
    learn.add_argument("--calibration", help="标定 JSON")
    learn.add_argument("--no-auto", action="store_true")
    learn.add_argument("--expect-count", nargs="*", help="颜色计数期望值 key=数值，用于给计数样本贴标签")
    learn.add_argument("--answers", action="store_true", help="主线关卡：用导出文件里的雷位贴标签（只用于学习模板）")
    learn.add_argument("--glyphs", help="模板目录（默认 live/.local-data/glyphs）")
    learn.set_defaults(func=_cmd_learn)

    compare = sub.add_parser("compare", help="比较两份 reading.json 的读数是否一致")
    compare.add_argument("a")
    compare.add_argument("b")
    compare.set_defaults(func=_cmd_compare)

    step = sub.add_parser("step", help="单步：从可信快照求一个动作，可选执行一次真实点击")
    step.add_argument("--puzzle", required=True, help="与当前画面一致的手动打开关卡 .puz")
    step.add_argument(
        "--frame", default="window", help="默认 window 现场抓取；给 PNG 则只预览计划"
    )
    _add_window_args(step)
    step.add_argument("--calibration", help="标定 JSON；缺省用默认路径或自动标定")
    step.add_argument("--no-auto", action="store_true", help="禁止自动标定")
    step.add_argument("--glyphs", help="字符模板目录")
    step.add_argument(
        "--game-dir", dest="game_dir", help="Tametsi 安装目录（标题识别与额外关卡目录）"
    )
    step.add_argument(
        "--no-title-reuse",
        dest="no_title_reuse",
        action="store_true",
        help="关闭标题评分复用（阶段 3A 对照开关）",
    )
    step.add_argument(
        "--execute", action="store_true", help="真正发送一次点击（默认只输出计划）"
    )
    step.add_argument("--time-limit", type=float, default=15.0, help="每轮求解证明时限（秒）")
    step.add_argument("--interval", type=float, default=0.15, help="点击后轮询间隔（秒）")
    step.add_argument("--budget", type=float, default=5.0, help="点击后等待预算（秒）")
    step.add_argument("--hold", type=float, default=0.04, help="按键按下持续时间（秒）")
    step.add_argument(
        "--locate-settle", type=float, default=0.02, help="鼠标定位后、按下前的等待（秒）"
    )
    step.add_argument(
        "--after-settle", type=float, default=0.15, help="点击后整帧重识别的等待（秒）"
    )
    step.add_argument("-o", "--out", help="输出目录（默认 live/.local-data/output/<关卡>/step_<时间>）")
    step.set_defaults(func=_cmd_step)

    run = sub.add_parser(
        "run",
        help="连续运行：从最新可信观察一次一个动作，直到胜利画面或明确停止（默认只预览）",
    )
    run.add_argument("--puzzle", required=True, help="与当前画面一致的手动打开关卡 .puz")
    _add_window_args(run)
    run.add_argument("--calibration", help="标定 JSON；缺省用默认路径或自动标定")
    run.add_argument("--no-auto", action="store_true", help="禁止自动标定")
    run.add_argument("--glyphs", help="字符模板目录")
    run.add_argument(
        "--game-dir", dest="game_dir", help="Tametsi 安装目录（标题识别与额外关卡目录）"
    )
    run.add_argument(
        "--execute", action="store_true", help="真正向游戏窗口发送输入（默认只输出首轮计划）"
    )
    run.add_argument("--max-actions", type=int, default=400, help="动作上限（防止意外循环）")
    run.add_argument("--time-limit", type=float, default=15.0, help="每轮求解证明时限（秒）")
    run.add_argument("--victory-budget", type=float, default=4.0, help="等待胜利画面的预算（秒）")
    _add_timing_args(run)
    run.add_argument("-o", "--out", help="输出目录（默认 live/.local-data/output/<关卡>/run_<时间>）")
    run.set_defaults(func=_cmd_run)

    session = sub.add_parser(
        "session",
        help="逐步事件：准备计划并暂停，显式执行一次，输出 plan/confirm/pause/end 事件",
    )
    session.add_argument("--puzzle", required=True, help="与当前画面一致的手动打开关卡 .puz")
    _add_window_args(session)
    session.add_argument("--calibration", help="标定 JSON；缺省用默认路径或自动标定")
    session.add_argument("--no-auto", action="store_true", help="禁止自动标定")
    session.add_argument("--glyphs", help="字符模板目录")
    session.add_argument(
        "--game-dir", dest="game_dir", help="Tametsi 安装目录（标题识别与额外关卡目录）"
    )
    session.add_argument(
        "--execute", action="store_true", help="执行一次计划中的动作（默认停在计划）"
    )
    session.add_argument(
        "--confirm", action="store_true", help="执行前等待按回车确认（隐含 --execute）"
    )
    session.add_argument("--time-limit", type=float, default=15.0, help="每轮求解证明时限（秒）")
    _add_timing_args(session)
    session.add_argument("-o", "--out", help="输出目录（默认 live/.local-data/output/<关卡>/session_<时间>）")
    session.set_defaults(func=_cmd_session)

    audit = sub.add_parser(
        "audit", help="从保存的轨迹复跑推理，并用离线回放做独立对照"
    )
    audit.add_argument("--puzzle", required=True)
    audit.add_argument("--trajectory", required=True, help="run 输出的 trajectory.json")
    audit.add_argument("--time-limit", type=float, default=15.0)
    audit.add_argument("-o", "--out", help="审计结果 JSON 路径")
    audit.set_defaults(func=_cmd_audit)

    evidence = sub.add_parser(
        "evidence",
        help="按动作生成并复证推理依据（轨迹或暂停中的计划）",
    )
    evidence.add_argument("--puzzle", required=True, help="与轨迹/会话一致的 .puz")
    source = evidence.add_mutually_exclusive_group(required=True)
    source.add_argument("--trajectory", help="run 输出的 trajectory.json")
    source.add_argument("--session", help="session 输出的 session.json（含暂停计划）")
    evidence.add_argument("--index", type=int, help="轨迹步骤序号（从 1 开始）")
    evidence.add_argument("--action", help="动作 ID，如 act-0010")
    evidence.add_argument("--batch", help="批次 ID，如 batch-0002")
    evidence.add_argument("--calibration", help="标定 JSON；缺省用产物/默认标定")
    evidence.add_argument(
        "--time-limit", type=float, default=2.0, help="精确求解最小化时限（秒）"
    )
    evidence.add_argument("--verify-time-limit", type=float, default=5.0, help="复证时限（秒）")
    evidence.add_argument("--no-minimize", action="store_true", help="不做逐条缩小")
    evidence.add_argument("--no-verify", action="store_true", help="只输出依据，不独立复证")
    evidence.add_argument("-o", "--out", help="输出目录（每个动作一个 evidence_*.json）")
    evidence.set_defaults(func=_cmd_evidence)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except PuzParseError as exc:
        print(f".puz 解析失败: {exc}", file=sys.stderr)
        return 1
    finally:
        close_region_grabber()


if __name__ == "__main__":
    raise SystemExit(main())
