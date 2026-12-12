"""ctypes binding for the SHENZHEN solver C ABI."""

import ctypes as ct
from dataclasses import asdict, dataclass
from enum import IntEnum
import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Event, Thread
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


class Backend(IntEnum):
    CPU = 0
    CUDA_HYBRID = 1

    @property
    def storage_name(self):
        return self.name.lower()


class MemoryPreset(IntEnum):
    PERF = 0
    LOW_MEMORY = 1

    @property
    def storage_name(self):
        return self.name.lower()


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


class NativeSolveOptions(ct.Structure):
    _fields_ = [(field, ct.c_uint32) for field in (
        "struct_size", "backend", "memory_preset", "handoff_frontier", "handoff_expanded", "refinement_cap_ms")]


class NativeCudaInfo(ct.Structure):
    _fields_ = [("available", ct.c_uint32), ("compute_major", ct.c_uint32), ("compute_minor", ct.c_uint32),
                ("total_vram_bytes", ct.c_uint64), ("free_vram_bytes", ct.c_uint64),
                ("device_name", ct.c_char * 128), ("reason", ct.c_char * 128)]


class NativeHybridStats(ct.Structure):
    _fields_ = [("used_gpu", ct.c_uint32), ("gpu_fallback", ct.c_uint32),
                ("cpu_pre_handoff_ms", ct.c_double), ("handoff_transfer_ms", ct.c_double),
                ("gpu_search_ms", ct.c_double), ("gpu_hash_entries", ct.c_uint64),
                ("gpu_vram_bytes", ct.c_uint64), ("gpu_max_kernel_ms", ct.c_double)]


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
class CudaInfo:
    available: bool = False
    compute_major: int = 0
    compute_minor: int = 0
    total_vram_bytes: int = 0
    free_vram_bytes: int = 0
    device_name: str = ""
    reason: str = ""


@dataclass(frozen=True)
class HybridStats:
    used_gpu: bool = False
    gpu_fallback: bool = False
    cpu_pre_handoff_ms: float = 0
    handoff_transfer_ms: float = 0
    gpu_search_ms: float = 0
    gpu_hash_entries: int = 0
    gpu_vram_bytes: int = 0
    gpu_max_kernel_ms: float = 0


@dataclass(frozen=True)
class Result:
    status: Status
    text: str
    elapsed_ms: float
    metrics: SearchMetrics = SearchMetrics()
    solutions: tuple[FoundSolution, ...] = ()
    exhausted_phase: ExhaustedPhase = ExhaustedPhase.NONE
    hybrid: HybridStats = HybridStats()
    backend: Backend = Backend.CPU
    memory_preset: MemoryPreset = MemoryPreset.PERF

    def solver_metadata(self):
        return dict(solver_backend=self.backend.storage_name,
                    solver_memory_preset=self.memory_preset.storage_name,
                    used_gpu=int(self.hybrid.used_gpu))


class Solver:
    def __init__(self, path=DEFAULT_DLL):
        self._dll = ct.CDLL(str(Path(path).resolve(strict=True)))
        self._cuda_started = False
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
        self._solve_with_options = getattr(self._dll, "shenzhen_solve_with_options", None)
        if self._solve_with_options is not None:
            self._solve_with_options.argtypes = (
                *arguments[:4], ct.POINTER(NativeSolveOptions), arguments[-1], ct.POINTER(NativeMetrics),
                ct.POINTER(NativePlanMetrics), ct.POINTER(NativeSearchDetails), ct.POINTER(ct.c_uint64),
                ct.POINTER(NativeSearchTrace), ct.POINTER(NativeHybridStats),
            )
            self._solve_with_options.restype = ct.c_int
        native_cap = getattr(self._dll, "shenzhen_refinement_cap_ms", None)
        if native_cap is not None:
            native_cap.argtypes = ()
            native_cap.restype = ct.c_uint32
            self.refinement_cap_ms = native_cap()
        else:
            self.refinement_cap_ms = 500 if self._solve_with_plan_metrics is not None else None
        self._dll.shenzhen_free.argtypes = (ct.c_void_p,)
        self._dll.shenzhen_free.restype = None

    def cuda_info(self) -> CudaInfo:
        probe = getattr(self._dll, "shenzhen_cuda_probe", None)
        if probe is None:
            return CudaInfo(reason="The solver DLL has no CUDA backend.")
        probe.argtypes = (ct.POINTER(NativeCudaInfo),)
        probe.restype = ct.c_int
        info = NativeCudaInfo()
        probe(ct.byref(info))
        values = {field: getattr(info, field) for field, _ in info._fields_}
        for field in ("device_name", "reason"):
            values[field] = values[field].decode("utf-8", errors="replace")
        values["available"] = bool(values["available"])
        return CudaInfo(**values)

    def warmup_cuda(self) -> bool:
        warmup = getattr(self._dll, "shenzhen_cuda_warmup", None)
        if warmup is None:
            return False
        warmup.argtypes, warmup.restype = (), ct.c_int
        self._cuda_started = True
        return warmup() == Status.SOLVED

    def close(self):
        if not self._cuda_started:
            return
        self._cuda_started = False
        shutdown = getattr(self._dll, "shenzhen_cuda_shutdown", None)
        if shutdown:
            shutdown.argtypes, shutdown.restype = (), None
            shutdown()

    def solve(self, board: str, timeout_ms: int = 20_000, stop: Event | None = None, *,
              backend=Backend.CPU, memory_preset=MemoryPreset.PERF, handoff_frontier=0, handoff_expanded=0,
              refinement_cap_ms=0) -> Result:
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
        hybrid = NativeHybridStats()
        backend, memory_preset = Backend(backend), MemoryPreset(memory_preset)
        settings = handoff_frontier, handoff_expanded, refinement_cap_ms
        if any(not 0 <= value <= 2**32 - 1 for value in settings):
            raise ValueError("Solve settings must fit in a uint32.")
        if self._solve_with_options is None:
            if memory_preset != MemoryPreset.PERF or refinement_cap_ms:
                raise ValueError("This solver DLL does not support the requested solve settings.")
            backend = Backend.CPU
        detailed = self._solve_with_search_details is not None
        if not detailed:
            # Older DLLs only recognize the original three-hyphen token.
            board = "\n".join(" ".join("---" if token == "--" else token for token in row.split())
                              for row in board.splitlines())
        try:
            args = (board.encode("utf-8"), timeout_ms, cancel, None, ct.byref(native))
            if self._solve_with_options is not None:
                options = NativeSolveOptions(ct.sizeof(NativeSolveOptions), backend, memory_preset, *settings)
                if backend == Backend.CUDA_HYBRID:
                    self._cuda_started = True
                code = self._solve_with_options(
                    *args[:4], ct.byref(options), args[-1], ct.byref(metrics), ct.byref(plan), ct.byref(details),
                    ct.byref(refinement_hash), ct.byref(trace), ct.byref(hybrid))
            elif self._solve_with_trace is not None:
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
                refinement_cap_ms=refinement_cap_ms or self.refinement_cap_ms,
            ), solutions, exhausted, HybridStats(**{
                field: bool(getattr(hybrid, field)) if field in ("used_gpu", "gpu_fallback") else getattr(hybrid, field)
                for field, _ in hybrid._fields_
            }), backend, memory_preset)
        finally:
            self._dll.shenzhen_free(native.text)
            self._dll.shenzhen_free(trace.solutions)


def _worker_command(path, *args):
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        exe = exe.with_name("python.exe")
    return [str(exe), "-B", str(Path(__file__).resolve()), str(Path(path).resolve()), *args]


def _windows_flags(*, low_priority=True):
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) | (
        getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if low_priority else 0)


def probe_cuda(path=DEFAULT_DLL, *, timeout=5) -> CudaInfo:
    try:
        result = subprocess.run(_worker_command(path, "--probe"), check=True, text=True, encoding="utf-8",
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                                creationflags=_windows_flags())
        return CudaInfo(**json.loads(result.stdout))
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        return CudaInfo(reason=f"CUDA probe failed: {exc}")


def _decode_result(response):
    metrics = response["metrics"]
    metrics.setdefault("refinement_cap_ms", response.get("refinement_cap_ms"))
    return Result(Status(response["status"]), response["text"], response["elapsed_ms"],
                  SearchMetrics(**metrics), tuple(FoundSolution(**item) for item in response.get("solutions", ())),
                  ExhaustedPhase(response.get("exhausted_phase", 0)), HybridStats(**response.get("hybrid", {})),
                  Backend(response.get("backend", 0)), MemoryPreset(response.get("memory_preset", 0)))


class WatchedSolver:
    """One isolated native process and persistent CUDA pool per playing session."""

    def __init__(self, path=DEFAULT_DLL, *, backend=Backend.CPU, memory_preset=MemoryPreset.PERF,
                 low_priority=True, **options):
        self.path = Path(path).resolve(strict=True)
        self.backend = Backend(backend)
        self.memory_preset = MemoryPreset(memory_preset)
        self.options = dict(backend=self.backend, memory_preset=self.memory_preset, **options)
        self.low_priority = low_priority
        self._process = None

    def solver_metadata(self):
        return dict(solver_backend=self.backend.storage_name, solver_memory_preset=self.memory_preset.storage_name)

    def start(self):
        if self._process is not None:
            if self._process.poll() is None:
                return
            self.close(force=True)
        process = subprocess.Popen(
            _worker_command(self.path, "--worker", str(int(self.backend))),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", creationflags=_windows_flags(low_priority=self.low_priority), bufsize=1,
        )
        self._process = process
        self._responses = responses = Queue()

        def read():
            try:
                for line in process.stdout:
                    responses.put(line)
            finally:
                responses.put(None)

        self._reader = Thread(target=read, daemon=True)
        self._reader.start()

    def close(self, *, force=False):
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if not force:
                process.stdin.close()
                process.wait(timeout=2)
        except (subprocess.TimeoutExpired, OSError):
            force = True
        finally:
            if force and process.poll() is None:
                process.kill()
            process.wait()
            self._reader.join()
            if not process.stdin.closed:
                process.stdin.close()
            process.stdout.close()

    def wait_cuda_warmup(self, timeout=10):
        """Return native CUDA setup time once the isolated worker is ready."""
        self.start()
        try:
            self._process.stdin.write('{"warmup_status":true}\n')
            self._process.stdin.flush()
            line = self._responses.get(timeout=timeout)
            if line is None:
                raise RuntimeError("Solver worker exited during CUDA warmup.")
            status = json.loads(line)
            if status.get("cuda_setup_ms") is None:
                raise RuntimeError("Requested CUDA worker could not warm up.")
            return status["cuda_setup_ms"]
        except (Empty, OSError, RuntimeError, ValueError) as exc:
            self.close(force=True)
            raise RuntimeError("CUDA worker warmup failed.") from exc

    def solve(self, board: str, timeout_ms: int = 20_000, stop: Event | None = None, *,
              refinement_cap_ms=None, memory_preset=None, handoff_frontier=None, handoff_expanded=None) -> Result:
        started = time.monotonic()
        hard_deadline = started + timeout_ms / 1000 + 5 if timeout_ms else float("inf")
        preset = self.memory_preset if memory_preset is None else MemoryPreset(memory_preset)

        def cancelled():
            return Result(Status.CANCELLED, "CANCELLED\n", (time.monotonic() - started) * 1000,
                          backend=self.backend, memory_preset=preset)

        if stop is not None and stop.is_set():
            return cancelled()
        self.start()
        pipe = self._process.stdin
        cancel_deadline = float("inf")
        try:
            request = {"board": board, "timeout_ms": timeout_ms, "cooperative_cancel": stop is not None, **self.options}
            request["memory_preset"] = preset
            for name, value in (("refinement_cap_ms", refinement_cap_ms), ("handoff_frontier", handoff_frontier),
                                ("handoff_expanded", handoff_expanded)):
                if value is not None:
                    request[name] = value
            pipe.write(json.dumps(request) + "\n")
            pipe.flush()
            while True:
                now = time.monotonic()
                if stop is not None and stop.is_set() and cancel_deadline == float("inf"):
                    pipe.write('{"cancel":true}\n')
                    pipe.flush()
                    cancel_deadline = now + 0.4
                deadline = min(hard_deadline, cancel_deadline)
                if now >= deadline:
                    self.close(force=True)
                    if cancel_deadline <= hard_deadline:
                        return cancelled()
                    return Result(Status.TIMED_OUT, "Solver watchdog terminated the worker.\n",
                                  (now - started) * 1000, backend=self.backend, memory_preset=preset)
                try:
                    response = self._responses.get(timeout=min(0.08, deadline - now))
                except Empty:
                    continue
                if response is None:
                    raise RuntimeError("Solver worker exited before sending a result.")
                if stop is not None and stop.is_set():
                    return cancelled()
                row = json.loads(response)
                if "error" in row:
                    raise RuntimeError(row["error"])
                return _decode_result(row)
        except BaseException:
            self.close(force=True)
            if stop is not None and stop.is_set():
                return cancelled()
            raise


def _response(result):
    response = asdict(result)
    response["refinement_cap_ms"] = response["metrics"].pop("refinement_cap_ms")
    return response


def _serve(solver, backend):
    tasks = Queue()

    def read():
        current = None
        try:
            for line in sys.stdin:
                request = json.loads(line)
                if request.pop("cancel", False):
                    if current is not None:
                        current.set()
                else:
                    current = Event()
                    tasks.put((request, current))
        finally:
            tasks.put(None)

    Thread(target=read, daemon=True).start()
    try:
        start = time.perf_counter()
        warmed = backend == Backend.CUDA_HYBRID and solver.warmup_cuda()
        setup_ms = (time.perf_counter() - start) * 1000 if warmed else None
        while task := tasks.get():
            request, stop = task
            try:
                if request.pop("warmup_status", False):
                    message = {"cuda_setup_ms": setup_ms}
                else:
                    active_stop = stop if request.pop("cooperative_cancel", True) else None
                    message = _response(solver.solve(**request, stop=active_stop))
            except Exception as exc:
                message = {"error": str(exc)}
            print(json.dumps(message), flush=True)
    finally:
        solver.close()


def main():
    solver = Solver(sys.argv[1])
    if len(sys.argv) == 2:
        request = json.loads(sys.stdin.read())
        print(json.dumps(_response(solver.solve(**request))), flush=True)
    elif sys.argv[2] == "--probe":
        print(json.dumps(asdict(solver.cuda_info())), flush=True)
    elif sys.argv[2] == "--worker":
        _serve(solver, Backend(int(sys.argv[3])))


if __name__ == "__main__":
    main()
