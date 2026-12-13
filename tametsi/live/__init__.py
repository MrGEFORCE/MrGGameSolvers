"""Tametsi 实机定位、观察、单步执行、批量执行与逐动作依据（阶段 6）。

观察部分只读：抓取客户区、标定、识别、输出叠加图与可重放 JSON。

公开接口::

    from tametsi.live import (
        WindowInfo, find_window, capture_client, load_frame, foreground_hwnd,
        Calibration, calibrate_auto, calibrate_from_pairs, load_calibration,
        TileState, analyze, write_report,
        plan_step, plan_batch, execute_step, write_step_report,  # 单步/批量计划
        StepController, TimingConfig,                 # 逐步事件（计划/确认/暂停/终局）
        LiveBackend, run_continuous, audit_trajectory, # 连续（execute=True 才输入）
        evidence_for_step, evidence_for_plan, verify_with_puzzle,  # 逐动作依据
        detect_victory,                               # 胜利画面识别
    )

    info = find_window(title="Tametsi")
    frame = capture_client(info)                 # 客户区 RGB 数组
    result = analyze(puzzle, frame, info=info)   # 标定 + 识别 + Observation
    plan = plan_step(puzzle, result, info=info)  # 只读：本轮动作计划
    report = execute_step(puzzle, info=info, calibration=result.calibration,
                          execute=False)         # 预览；execute=True 才发一次点击

    backend = LiveBackend(puzzle, info, result.calibration)
    report = run_continuous(puzzle, backend, execute=True)  # 连续跑到胜利/停止
    audit = audit_trajectory(report.to_json(), puzzle)       # 轨迹证明复核
    evidence = evidence_for_step(report.to_json()["steps"][0], puzzle)

除 ``execute_step(..., execute=True)`` / ``run_continuous(..., execute=True)`` /
``StepController(..., execute=True).execute()`` 之外，本模块不发送键盘或鼠标事件；
鼠标只在奔赴实际点击目标时移动，点击后光标留在目标格上。按下前还会核对落点处的
接收窗口，失焦时该次输入不发出。
"""

from .binding import bind_live_backend, make_title_probe
from .calibration import (
    Calibration,
    CalibrationError,
    calibration_path,
    calibrate_auto,
    calibrate_from_pairs,
    detect_tile_centers,
    fit_similarity,
    load_calibration,
    save_calibration,
    validate_calibration,
)
from .counts import CountCache, CountNormalization, counts_path, normalize
from .evidence import (
    EvidenceLookupError,
    build_locations,
    evidence_for_plan,
    evidence_for_step,
    verify_with_puzzle,
    write_evidence,
)
from .glyphs import GlyphStore, GlyphTemplate
from .identity import LevelIdentity, check_title_only
from .input import InputError, send_click
from .recognize import (
    ClueReading,
    CountReading,
    Recognition,
    RecognitionError,
    ReviewItem,
    TileReading,
    TileState,
    learn_glyphs,
    read_tile,
    recognize,
    tile_visuals,
)
from .report import AnalysisResult, analyze, build_observation, write_report
from .run import (
    LiveAdapter,
    LiveBackend,
    LiveSnapshot,
    RunReport,
    SessionStop,
    audit_trajectory,
    run_continuous,
    write_run_report,
)
from .session import PreparedPlan, StepController
from .step import (
    BatchProbe,
    PreflightCheck,
    StepError,
    StepPlan,
    StepReport,
    execute_step,
    plan_actions,
    plan_batch,
    plan_step,
    preflight,
    solve_snapshot,
    write_step_report,
)
from .theme import DEFAULT_THEME, Theme
from .timing import PRESETS, TimingConfig
from .victory import VictoryDetection, detect_victory
from .window import (
    PressTargetError,
    WindowError,
    WindowInfo,
    capture_client,
    find_window,
    foreground_hwnd,
    list_windows,
    load_frame,
    require_press_target,
    window_from_point,
)

__all__ = [
    "AnalysisResult",
    "BatchProbe",
    "Calibration",
    "CalibrationError",
    "ClueReading",
    "CountCache",
    "CountNormalization",
    "CountReading",
    "DEFAULT_THEME",
    "EvidenceLookupError",
    "GlyphStore",
    "GlyphTemplate",
    "InputError",
    "LevelIdentity",
    "LiveAdapter",
    "LiveBackend",
    "LiveSnapshot",
    "PRESETS",
    "PreflightCheck",
    "PreparedPlan",
    "PressTargetError",
    "Recognition",
    "RecognitionError",
    "ReviewItem",
    "RunReport",
    "SessionStop",
    "StepController",
    "StepError",
    "StepPlan",
    "StepReport",
    "Theme",
    "TileReading",
    "TileState",
    "TimingConfig",
    "VictoryDetection",
    "WindowError",
    "WindowInfo",
    "analyze",
    "audit_trajectory",
    "bind_live_backend",
    "build_locations",
    "build_observation",
    "calibrate_auto",
    "calibrate_from_pairs",
    "calibration_path",
    "capture_client",
    "check_title_only",
    "counts_path",
    "detect_tile_centers",
    "detect_victory",
    "evidence_for_plan",
    "evidence_for_step",
    "execute_step",
    "find_window",
    "fit_similarity",
    "foreground_hwnd",
    "learn_glyphs",
    "list_windows",
    "load_calibration",
    "load_frame",
    "make_title_probe",
    "normalize",
    "plan_actions",
    "plan_batch",
    "plan_step",
    "preflight",
    "read_tile",
    "recognize",
    "require_press_target",
    "run_continuous",
    "save_calibration",
    "send_click",
    "solve_snapshot",
    "tile_visuals",
    "validate_calibration",
    "verify_with_puzzle",
    "window_from_point",
    "write_evidence",
    "write_report",
    "write_run_report",
    "write_step_report",
]
