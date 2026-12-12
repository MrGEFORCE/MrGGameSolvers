"""Serial, paired production-ABI benchmark for the single-board hybrid prover."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from csv import DictReader
from dataclasses import asdict
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import median
from time import perf_counter

from cppSolver.benchmarks.backtest_history import read_jsonl, write_line
from cppSolver.benchmarks.replay_validation import verify_route
from cppSolver.solver_dll import Backend, DEFAULT_DLL, ExhaustedPhase, MemoryPreset, Status, WatchedSolver, probe_cuda


def run_case(solver, case, backend, preset, budget, frontier, expanded, cpu_worker=None):
    wall_start = perf_counter()
    timeout = 60_000 if budget == "exact" else 20_000
    cap = 0xFFFFFFFF if budget == "exact" else 0
    if cpu_worker is not None:
        result = cpu_worker.solve(case["board"], timeout, refinement_cap_ms=cap)
    else:
        result = solver.solve(case["board"], timeout, memory_preset=preset,
                              handoff_frontier=frontier, handoff_expanded=expanded, refinement_cap_ms=cap)
    wall_ms = (perf_counter() - wall_start) * 1000
    steps = None
    path_error = None
    if result.status == Status.SOLVED:
        try:
            steps = verify_route(result.text, case["board"])
        except ValueError as exc:
            path_error = str(exc)
    state = {
        Status.SOLVED: "optimal" if result.exhausted_phase == ExhaustedPhase.REFINEMENT else "partial",
        Status.NO_SOLUTION: "no_solution",
        Status.TIMED_OUT: "timeout",
        Status.MEMORY_LIMIT: "memory_limit",
    }.get(result.status, result.status.name.lower())
    return dict(case_id=case["case_id"], corpus=case["corpus"], budget=budget, status=state, steps=steps,
                elapsed_ms=result.elapsed_ms, wall_ms=wall_ms, path_verified=steps is not None, path_error=path_error,
                result=result.text, metrics=asdict(result.metrics), hybrid=asdict(result.hybrid),
                frontier=frontier, expanded=expanded, **result.solver_metadata())


def read_cases(history, hard, limit=30):
    cases = [dict(row, corpus="history") for row in read_jsonl(history)]
    cases += [dict(row, corpus="top30", case_id=f"hard-{row['idx']}")
              for row in list(read_jsonl(hard))[:limit]]
    return cases


def scan(solver, cpu, cases, golden, output, *, pilot=False):
    if pilot:
        history = sorted((c for c in cases if c["corpus"] == "history"),
                         key=lambda c: golden.get(c["case_id"], {}).get("new_search_ms") or 0, reverse=True)
        cases = [history[i] for i in (0, 3, 10, 25, 50, 90, 160, 260, 400, 550, 720, 900, 1100, 1300)
                 if i < len(history)] + [c for c in cases if c["corpus"] == "top30"][:3]
    conditions = [(0, 0), (16384, 120000), (24576, 160000), (32768, 200000), (49152, 250000)]
    timings = defaultdict(list)
    with (output / "scan.jsonl").open("x", encoding="utf-8") as out:
        for i, case in enumerate(cases):
            for j in range(len(conditions)):
                f, e = conditions[(i + j) % len(conditions)]
                backend = Backend.CUDA_HYBRID if f else Backend.CPU
                row = run_case(solver, case, backend, MemoryPreset.PERF, "exact", f, e, None if f else cpu)
                reference = golden.get(case["case_id"])
                if (row["status"] not in ("optimal", "no_solution") or
                        (reference and (row["status"], row["steps"]) != (reference["status"], reference["steps"]))):
                    row["scan_problem"] = "exact proof differs or is missing"
                if row["status"] == "optimal" and not row["path_verified"]:
                    row["scan_problem"] = "route failed independent replay"
                timings[case["corpus"], f, e].append(row)
                write_line(out, row)
            if (i + 1) % 25 == 0 or pilot or i + 1 == len(cases):
                print(f"Scan {i + 1}/{len(cases)}", flush=True)
    return [
        dict(corpus=corpus, frontier=f, expanded=e, cases=len(rows),
             proved_ms=sum(r["elapsed_ms"] for r in rows if r["status"] in ("optimal", "no_solution")),
             median_ms=median(r["elapsed_ms"] for r in rows if r["status"] in ("optimal", "no_solution")),
             proofs=sum(r["status"] in ("optimal", "no_solution") for r in rows),
             handoffs=sum(r["used_gpu"] for r in rows), fallbacks=sum(r["hybrid"]["gpu_fallback"] for r in rows),
             max_kernel_ms=max(r["hybrid"]["gpu_max_kernel_ms"] for r in rows),
             failures=sum("scan_problem" in r for r in rows))
        for (corpus, f, e), rows in timings.items()
    ]


def paired(solver, cpu_workers, cases, golden, output, frontier, expanded, budgets, *, resume=False):
    combinations = [(backend, preset) for backend in Backend for preset in MemoryPreset]
    log = output / "paired.jsonl"
    append = resume and log.exists()
    previous = list(read_jsonl(log)) if append else ()
    planned_cases = {case["case_id"] for case in cases}
    if any(row["case_id"] not in planned_cases or (row["frontier"], row["expanded"]) != (frontier, expanded)
           for row in previous):
        raise ValueError("Existing results have a different dataset or thresholds")
    done = {(row["case_id"], row["budget"], row["solver_backend"], row["solver_memory_preset"])
            for row in previous}
    if len(done) != len(previous):
        raise ValueError("Duplicate rows in paired run")
    with log.open("a" if append else "x", encoding="utf-8") as out:
        for index, case in enumerate(cases):
            for budget in budgets:
                for j in range(len(combinations)):
                    backend, preset = combinations[(index + j) % len(combinations)]
                    if (case["case_id"], budget, backend.storage_name, preset.storage_name) in done:
                        continue
                    worker = cpu_workers[preset] if backend == Backend.CPU else None
                    row = run_case(solver, case, backend, preset, budget, frontier, expanded, worker)
                    write_line(out, row)
            if (index + 1) % 25 == 0 or index == len(cases) - 1:
                print(f"Paired {index + 1}/{len(cases)}", flush=True)
    rows = list(read_jsonl(log))
    return summarize(rows, golden, budgets)


def summarize(rows, golden, budgets=("exact", "prod")):
    groups = defaultdict(list)
    by_case = defaultdict(list)
    for row in rows:
        groups[row["corpus"], row["budget"], row["solver_backend"], row["solver_memory_preset"]].append(row)
        by_case[row["case_id"]].append(row)
    failures = []
    expected = {(budget, backend.storage_name, preset.storage_name)
                for budget in budgets for backend in Backend for preset in MemoryPreset}
    for case_id, pair in by_case.items():
        actual = {(row["budget"], row["solver_backend"], row["solver_memory_preset"]) for row in pair}
        if actual != expected or len(pair) != len(expected):
            failures.append(dict(case_id=case_id, reason="incomplete or duplicate case pair"))
            continue
        exact = [row for row in pair if row["budget"] == "exact"]
        exact_proofs = {(row["status"], row["steps"]) for row in exact}
        reference = golden.get(case_id)
        if len(exact) != 4 or len(exact_proofs) != 1 or exact[0]["status"] not in ("optimal", "no_solution"):
            failures.append(dict(case_id=case_id, reason="missing or differing exact proofs", outcomes=sorted(exact_proofs)))
            continue
        proof = exact[0]["status"], exact[0]["steps"]
        if reference and proof != (reference["status"], reference.get("steps")):
            failures.append(dict(case_id=case_id, reason="historical reference mismatch", actual=proof))
        for row in pair:
            state, steps = row["status"], row["steps"]
            if state in ("optimal", "no_solution") and (state, steps) != proof:
                failures.append(dict(case_id=case_id, reason="production proof differs", row=row))
            if state == "partial" and (proof[0] != "optimal" or steps < proof[1]):
                failures.append(dict(case_id=case_id, reason="candidate contradicts proof", row=row))
            if state in ("optimal", "partial") and not row["path_verified"]:
                failures.append(dict(case_id=case_id, reason="missing path verification", row=row))
            if state in ("error", "invalid_input", "cancelled"):
                failures.append(dict(case_id=case_id, reason="unexpected status", row=row))
            if row["hybrid"]["gpu_max_kernel_ms"] >= 55 or row["hybrid"]["gpu_vram_bytes"] > 5632 * 2**20:
                failures.append(dict(case_id=case_id, reason="CUDA resource limit exceeded", row=row))
    summary = []
    for key, group in groups.items():
        proofs = sorted(r["elapsed_ms"] for r in group if r["status"] in ("optimal", "no_solution"))
        transfers = [r["hybrid"]["handoff_transfer_ms"] for r in group if r["used_gpu"]]
        summary.append(dict(corpus=key[0], budget=key[1], backend=key[2], memory_preset=key[3],
                            counts=Counter(r["status"] for r in group), rows=len(group),
                            path_verified=sum(r["path_verified"] for r in group),
                            total_proved_ms=sum(proofs), median_proved_ms=median(proofs) if proofs else None,
                            p95_proved_ms=proofs[math.ceil(len(proofs)*.95)-1] if proofs else None,
                            p99_proved_ms=proofs[math.ceil(len(proofs)*.99)-1] if proofs else None,
                            max_proved_ms=max(proofs, default=None),
                            gpu_handoffs=len(transfers), gpu_fallbacks=sum(r["hybrid"]["gpu_fallback"] for r in group),
                            mean_transfer_ms=sum(transfers)/len(transfers) if transfers else None,
                            max_vram_bytes=max(r["hybrid"]["gpu_vram_bytes"] for r in group),
                            max_host_commit_bytes=max(r["metrics"]["peak_memory_bytes"] for r in group),
                            max_kernel_ms=max(r["hybrid"]["gpu_max_kernel_ms"] for r in group)))
    return dict(cases=len(by_case), failures=failures, groups=summary)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--dll", type=Path, default=DEFAULT_DLL)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--hard", type=Path, required=True)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument("--census", type=Path, help="Optional independent reference for the random Top-30 deals")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scan", action="store_true")
    parser.add_argument("--scan-pilot", action="store_true", help="Use a stratified subset to validate changes before a full scan")
    parser.add_argument("--exact-only", action="store_true", help="Run only the 60-second paired pass")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--frontier", type=int, default=0)
    parser.add_argument("--expanded", type=int, default=0)
    parser.add_argument("--history-limit", type=int)
    parser.add_argument("--hard-limit", type=int, default=30)
    args = parser.parse_args()
    if args.scan and args.resume:
        parser.error("--resume applies to paired runs")
    args.output.mkdir(parents=True, exist_ok=True)
    golden = {case["case_id"]: case for case in read_jsonl(args.golden)}
    if args.census:
        with args.census.open(encoding="utf-8-sig", newline="") as source:
            for row in DictReader(source):
                if row["status"] == "0":
                    golden[f"hard-{row['idx']}"] = dict(status="optimal", steps=int(row["best_steps"]))
                elif row["status"] == "1":
                    golden[f"hard-{row['idx']}"] = dict(status="no_solution", steps=None)
    cases = read_cases(args.history, args.hard, args.hard_limit)
    if args.history_limit is not None:
        cases = [c for c in cases if c["corpus"] == "history"][:args.history_limit] + [
            c for c in cases if c["corpus"] != "history"]
    with ExitStack() as stack:
        probe = probe_cuda(args.dll)
        if not probe.available:
            raise RuntimeError(f"CUDA probe failed: {probe}")
        solver = stack.enter_context(closing(WatchedSolver(args.dll, backend=Backend.CUDA_HYBRID, low_priority=False)))
        setup_ms = solver.wait_cuda_warmup()
        metadata = dict(cuda_setup_ms=setup_ms, device=asdict(probe),
                        isolated_cpu=not args.scan,
                        dll_sha256=sha256(args.dll.read_bytes()).hexdigest(),
                        companion_sha256=sha256(args.dll.with_name("shenzhen_cuda_prover.dll").read_bytes()).hexdigest())
        environment = args.output / "environment.json"
        if args.resume and environment.exists():
            original = json.loads(environment.read_text(encoding="utf-8"))
            if any(original[key] != metadata[key] for key in ("dll_sha256", "companion_sha256")):
                raise ValueError("Native binaries differ from those used by the existing run")
        else:
            environment.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        if args.scan:
            cpu = stack.enter_context(closing(WatchedSolver(args.dll, low_priority=False)))
            cpu.start()
            result = scan(solver, cpu, cases, golden, args.output, pilot=args.scan_pilot)
        else:
            # WDDM charges mapped resident VRAM to the process commit. Keep CPU-only quotas
            # independent of the GPU pool while retaining serial, case-by-case execution.
            cpu_workers = {preset: stack.enter_context(closing(WatchedSolver(
                args.dll, memory_preset=preset, low_priority=False))) for preset in MemoryPreset}
            for worker in cpu_workers.values():
                worker.start()
            budgets = ("exact",) if args.exact_only else ("exact", "prod")
            result = paired(solver, cpu_workers, cases, golden, args.output, args.frontier, args.expanded, budgets,
                            resume=args.resume)
    (args.output / "summary.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    if not args.scan and result["failures"]:
        raise SystemExit(f"{len(result['failures'])} correctness failures")


if __name__ == "__main__":
    main()
