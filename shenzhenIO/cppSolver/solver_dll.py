"""ctypes binding for the SHENZHEN solver C ABI."""

import ctypes as ct
from dataclasses import asdict, dataclass
from enum import IntEnum
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
import time


BUILD_DIR = Path(__file__).resolve().parent / "build"
DEFAULT_DLL = BUILD_DIR / "shenzhen_solver.dll"
DEFAULT_BENCHMARK = BUILD_DIR / "parallel_bench.exe"


class Status(IntEnum):
    SOLVED = 0
    NO_SOLUTION = 1
    TIMED_OUT = 2
    CANCELLED = 3
    INVALID_INPUT = 4
    ERROR = 5
    MEMORY_LIMIT = 6


class ExhaustedPhase(IntEnum):
    NONE = 0
    FIRST = 1
    REFINEMENT = 2


NO_SOLUTION_REASONS = {
    Status.NO_SOLUTION: "exhausted",
    Status.TIMED_OUT: "timeout",
    Status.MEMORY_LIMIT: "memory_limit",
}


class NativeResult(ct.Structure):
    _fields_ = [("text", ct.c_void_p), ("elapsed_ms", ct.c_double)]

class NativeMetrics(ct.Structure):
    _fields_ = [
        ("hash_entries", ct.c_uint64), ("peak_memory_bytes", ct.c_uint64),
        ("memory_budget_bytes", ct.c_uint64), ("max_depth", ct.c_uint32),
        ("workers", ct.c_uint32),
    ]


class NativePlanMetrics(ct.Structure):
    _fields_ = [("first_solution_ms", ct.c_double), ("refinement_ms", ct.c_double),
                ("saved_moves", ct.c_uint32)]


class NativeSearchDetails(ct.Structure):
    _fields_ = [("first_peak_memory_bytes", ct.c_uint64), ("refinement_peak_memory_bytes", ct.c_uint64),
                ("refinement_max_depth", ct.c_uint32), ("refinement_solutions", ct.c_uint32)]


class NativeFoundSolution(ct.Structure):
    _fields_ = [("hash_entries", ct.c_uint64), ("peak_memory_bytes", ct.c_uint64),
                ("elapsed_ms", ct.c_double), ("steps", ct.c_uint32)]


class NativeSearchTrace(ct.Structure):
    _fields_ = [("solutions", ct.POINTER(NativeFoundSolution)), ("count", ct.c_uint32),
                ("exhausted_phase", ct.c_uint32)]


CancelCallback = ct.CFUNCTYPE(ct.c_int, ct.c_void_p)


@dataclass(frozen=True)
class SearchMetrics:
    hash_entries: int = 0
    peak_memory_bytes: int = 0
    memory_budget_bytes: int = 0
    max_depth: int = 0
    workers: int = 0
    first_solution_ms: float | None = None
    refinement_ms: float | None = None
    saved_moves: int | None = None
    first_peak_memory_bytes: int | None = None
    refinement_peak_memory_bytes: int | None = None
    refinement_max_depth: int | None = None
    refinement_solutions: int | None = None
    refinement_hash_entries: int | None = None
    refinement_cap_ms: int | None = None


@dataclass(frozen=True)
class FoundSolution:
    steps: int
    hash_entries: int
    peak_memory_bytes: int
    elapsed_ms: float


@dataclass(frozen=True)
class Result:
    status: Status
    text: str
    elapsed_ms: float
    metrics: SearchMetrics = SearchMetrics()
    solutions: tuple[FoundSolution, ...] = ()
    exhausted_phase: ExhaustedPhase = ExhaustedPhase.NONE


class Solver:
    def __init__(self, path=DEFAULT_DLL):
        self._dll = ct.CDLL(str(Path(path).resolve(strict=True)))
        arguments = (
            ct.c_char_p, ct.c_uint32, CancelCallback, ct.c_void_p, ct.POINTER(NativeResult)
        )
        self._dll.shenzhen_solve.argtypes = arguments
        self._dll.shenzhen_solve.restype = ct.c_int
        self._solve_with_metrics = getattr(self._dll, "shenzhen_solve_with_metrics", None)
        if self._solve_with_metrics is not None:
            self._solve_with_metrics.argtypes = (*arguments, ct.POINTER(NativeMetrics))
            self._solve_with_metrics.restype = ct.c_int
        self._solve_with_plan_metrics = getattr(self._dll, "shenzhen_solve_with_plan_metrics", None)
        if self._solve_with_plan_metrics is not None:
            self._solve_with_plan_metrics.argtypes = (*arguments, ct.POINTER(NativeMetrics),
                                                      ct.POINTER(NativePlanMetrics))
            self._solve_with_plan_metrics.restype = ct.c_int
        self._solve_with_search_details = getattr(self._dll, "shenzhen_solve_with_search_details", None)
        if self._solve_with_search_details is not None:
            self._solve_with_search_details.argtypes = (*arguments, ct.POINTER(NativeMetrics),
                                                       ct.POINTER(NativePlanMetrics), ct.POINTER(NativeSearchDetails))
            self._solve_with_search_details.restype = ct.c_int
        self._solve_with_refinement_hash = getattr(self._dll, "shenzhen_solve_with_refinement_hash", None)
        if self._solve_with_refinement_hash is not None:
            self._solve_with_refinement_hash.argtypes = (*arguments, ct.POINTER(NativeMetrics),
                ct.POINTER(NativePlanMetrics), ct.POINTER(NativeSearchDetails), ct.POINTER(ct.c_uint64))
            self._solve_with_refinement_hash.restype = ct.c_int
        self._solve_with_trace = getattr(self._dll, "shenzhen_solve_with_trace", None)
        if self._solve_with_trace is not None:
            self._solve_with_trace.argtypes = (*self._solve_with_refinement_hash.argtypes, ct.POINTER(NativeSearchTrace))
            self._solve_with_trace.restype = ct.c_int
        native_cap = getattr(self._dll, "shenzhen_refinement_cap_ms", None)
        if native_cap is not None:
            native_cap.argtypes = ()
            native_cap.restype = ct.c_uint32
            self.refinement_cap_ms = native_cap()
        else:
            self.refinement_cap_ms = 500 if self._solve_with_plan_metrics is not None else None
        self._dll.shenzhen_free.argtypes = (ct.c_void_p,)
        self._dll.shenzhen_free.restype = None

    def solve(self, board: str, timeout_ms: int = 20_000, stop: Event | None = None) -> Result:
        if not 0 <= timeout_ms <= 2**32 - 1:
            raise ValueError("Timeout must fit in a uint32.")
        if "\0" in board:
            raise ValueError("Board text cannot contain NUL characters.")
        cancel = CancelCallback() if stop is None else CancelCallback(lambda _: stop.is_set())
        native = NativeResult()
        metrics = NativeMetrics()
        plan = NativePlanMetrics(-1, -1, 0)
        details = NativeSearchDetails()
        refinement_hash = ct.c_uint64()
        trace = NativeSearchTrace()
        detailed = self._solve_with_search_details is not None
        if not detailed:
            # Older DLLs only recognize the original three-hyphen token.
            board = "\n".join(" ".join("---" if token == "--" else token for token in row.split())
                              for row in board.splitlines())
        try:
            args = (board.encode("utf-8"), timeout_ms, cancel, None, ct.byref(native))
            if self._solve_with_trace is not None:
                code = self._solve_with_trace(*args, ct.byref(metrics), ct.byref(plan), ct.byref(details),
                                               ct.byref(refinement_hash), ct.byref(trace))
            elif self._solve_with_refinement_hash is not None:
                code = self._solve_with_refinement_hash(*args, ct.byref(metrics), ct.byref(plan), ct.byref(details),
                                                        ct.byref(refinement_hash))
            elif detailed:
                code = self._solve_with_search_details(*args, ct.byref(metrics), ct.byref(plan), ct.byref(details))
            elif self._solve_with_plan_metrics is not None:
                code = self._solve_with_plan_metrics(*args, ct.byref(metrics), ct.byref(plan))
            elif self._solve_with_metrics is not None:
                code = self._solve_with_metrics(*args, ct.byref(metrics))
            else:
                code = self._dll.shenzhen_solve(*args)
            text = ct.string_at(native.text).decode("utf-8", errors="replace") if native.text else ""
            first = plan.first_solution_ms if plan.first_solution_ms >= 0 else None
            refinement = plan.refinement_ms if plan.refinement_ms >= 0 else None
            has_refinement_details = detailed and refinement is not None
            status = Status(code)
            exhausted = ExhaustedPhase(trace.exhausted_phase)
            if status == Status.NO_SOLUTION:
                exhausted = ExhaustedPhase.FIRST
            solutions = tuple(FoundSolution(item.steps, item.hash_entries, item.peak_memory_bytes, item.elapsed_ms)
                              for item in trace.solutions[:trace.count]) if trace.count else ()
            return Result(status, text, native.elapsed_ms, SearchMetrics(
                metrics.hash_entries, metrics.peak_memory_bytes, metrics.memory_budget_bytes,
                metrics.max_depth, metrics.workers, first, refinement, plan.saved_moves if first is not None else None,
                first_peak_memory_bytes=details.first_peak_memory_bytes or None,
                refinement_peak_memory_bytes=(details.refinement_peak_memory_bytes or None) if has_refinement_details else None,
                refinement_max_depth=details.refinement_max_depth if has_refinement_details else None,
                refinement_solutions=details.refinement_solutions if has_refinement_details else None,
                refinement_hash_entries=(refinement_hash.value if has_refinement_details
                                         and self._solve_with_refinement_hash is not None else None),
                refinement_cap_ms=self.refinement_cap_ms,
            ), solutions, exhausted)
        finally:
            self._dll.shenzhen_free(native.text)
            self._dll.shenzhen_free(trace.solutions)


class WatchedSolver:
    """Keep native faults and a stuck DLL outside the GUI process."""

    def __init__(self, path=DEFAULT_DLL):
        self.path = Path(path).resolve(strict=True)

    def solve(self, board: str, timeout_ms: int = 20_000, stop: Event | None = None) -> Result:
        if stop is not None and stop.is_set():
            return Result(Status.CANCELLED, "CANCELLED\n", 0.0)
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe":
            exe = exe.with_name("python.exe")
        request = json.dumps({"board": board, "timeout_ms": timeout_ms})
        started = time.monotonic()
        hard_deadline = started + timeout_ms / 1000 + 5 if timeout_ms else float("inf")
        with subprocess.Popen(
            [str(exe), "-B", str(Path(__file__).resolve()), str(self.path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8",
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS,
        ) as process:
            try:
                while True:
                    if stop is not None and stop.is_set():
                        return Result(Status.CANCELLED, "CANCELLED\n", 0.0)
                    remaining = hard_deadline - time.monotonic()
                    if remaining <= 0:
                        return Result(Status.TIMED_OUT, "Solver watchdog terminated the worker.\n",
                                      (time.monotonic() - started) * 1000)
                    try:
                        stdout, stderr = process.communicate(request, timeout=min(0.15, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        request = None
                if stop is not None and stop.is_set():
                    return Result(Status.CANCELLED, "CANCELLED\n", 0.0)
                if process.returncode:
                    detail = stderr.strip()[-4000:]
                    raise RuntimeError(f"Solver worker exited with code {process.returncode}. {detail}")
                response = json.loads(stdout)
                metrics = response["metrics"]
                metrics.setdefault("refinement_cap_ms", response.get("refinement_cap_ms"))
                return Result(Status(response["status"]), response["text"], response["elapsed_ms"],
                              SearchMetrics(**metrics),
                              tuple(FoundSolution(**item) for item in response.get("solutions", ())),
                              ExhaustedPhase(response.get("exhausted_phase", 0)))
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()


def main():
    request = json.loads(sys.stdin.read())
    result = Solver(sys.argv[1]).solve(request["board"], request["timeout_ms"])
    metrics = asdict(result.metrics)
    # A GUI already running can receive new worker output after an update.
    refinement_cap = metrics.pop("refinement_cap_ms")
    print(json.dumps({
        "status": int(result.status), "text": result.text, "elapsed_ms": result.elapsed_ms,
        "metrics": metrics, "refinement_cap_ms": refinement_cap,
        "solutions": [asdict(item) for item in result.solutions],
        "exhausted_phase": int(result.exhausted_phase),
    }), flush=True)


if __name__ == "__main__":
    main()
