"""Durable per-run events and failure snapshots."""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import json
import tempfile

import cv2

from cv.autoplay import Board

from .data_paths import LOG_ROOT


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass
class DealTrace:
    number: int
    stage: str = "recognition"
    initial: Board | None = None
    observed: Board | None = None
    model: Board | None = None
    step: int | None = None
    action: str | None = None
    retries: int = 0
    opening_ms: float | None = None
    selected_steps: int | None = None
    opening_solution: tuple[str, ...] | None = None
    opening_solution_search: str | None = None
    opening_optimal_found: bool | None = None
    solver_backend: str | None = None
    solver_memory_preset: str | None = None
    used_gpu: bool | None = None
    elapsed_ms: float = 0.0
    wall_ms: float = 0.0
    plan: tuple = ()
    reason: str = ""
    no_solution_reason: str | None = None
    search_metrics: dict = field(default_factory=dict)


class RunLog:
    def __init__(self, root=LOG_ROOT, on_relocate=None):
        self._fallback = Path(tempfile.gettempdir()) / "shenzhen-logs"
        self._using_fallback = False
        self._on_relocate = on_relocate
        self._failure_count = 0
        try:
            self._open(Path(root))
        except OSError as exc:
            self._relocate(exc, Path(root))
        self.run_id = self.path.name

    def _open(self, root):
        root.mkdir(parents=True, exist_ok=True)
        self.path = Path(tempfile.mkdtemp(
            prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=root
        ))
        self.events = self.path / "events.jsonl"

    def _append(self, name, **fields):
        record = {"time": timestamp(), "event": name,
                  "run_id": getattr(self, "run_id", self.path.name), **fields}
        with self.events.open("a", encoding="utf-8") as output:
            output.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _relocate(self, error, previous):
        if self._using_fallback:
            raise error
        self._using_fallback = True
        self._open(self._fallback)
        self._append("log_relocated", previous=str(previous), message=str(error))
        if self._on_relocate is not None:
            self._on_relocate(self.path)

    def _write(self, operation):
        try:
            return operation()
        except OSError as exc:
            self._relocate(exc, self.path)
            return operation()

    def event(self, name, **fields):
        self._write(lambda: self._append(name, **fields))

    def failure(self, trace, outcome, message, *, game=None, stack=None):
        self._failure_count += 1
        name = f"deal-{trace.number:05d}-{self._failure_count:04d}-{outcome}"
        return self._write(lambda: self._save_failure(name, trace, outcome, message, game, stack))

    def _save_failure(self, name, trace, outcome, message, game, stack):
        folder = self.path / name
        folder.mkdir()
        frame = getattr(game, "last_frame", None)
        record = {
            "time": timestamp(), "deal": trace.number, "outcome": outcome,
            "message": message, "stage": trace.stage, "step": trace.step,
            "action": trace.action, "retries": trace.retries,
            "opening_ms": trace.opening_ms,
            "no_solution_reason": trace.no_solution_reason,
            "search_metrics": trace.search_metrics,
            "solver_backend": trace.solver_backend,
            "solver_memory_preset": trace.solver_memory_preset,
            "used_gpu": None if trace.used_gpu is None else int(trace.used_gpu),
            "elapsed_ms": trace.elapsed_ms, "folder": name,
            "frame_time": getattr(game, "last_frame_at", None),
        }
        # Write the summary before ancillary files so partial evidence remains findable.
        self._append("failure", **record)
        (folder / "context.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        for filename, board in (("input.txt", trace.initial), ("observed.txt", trace.observed),
                                ("expected.txt", trace.model)):
            if board is not None:
                (folder / filename).write_text(board.solver_input(), encoding="utf-8")
        if trace.plan:
            (folder / "plan.txt").write_text("\n".join(trace.plan) + "\n", encoding="utf-8")
        if stack:
            (folder / "traceback.txt").write_text(stack, encoding="utf-8")
        if frame is not None:
            try:
                ok, encoded = cv2.imencode(".png", frame)
                if not ok:
                    raise ValueError("PNG encoder rejected the game frame.")
                (folder / "last-game-frame.png").write_bytes(encoded.tobytes())
            except (cv2.error, ValueError) as exc:
                self._append("frame_save_error", folder=name, message=str(exc))
        return folder
