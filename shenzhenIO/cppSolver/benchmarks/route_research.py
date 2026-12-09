"""Collect openings, resume shortest-route searches, and replay certified routes."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from itertools import islice
import json
from math import ceil
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp
import time

from cppSolver.solver_dll import Status
from storage.route_history import RouteHistory
from storage.data_paths import DATA_ROOT, EXPERIMENT_ROOT, HISTORY_PATH

from .backtest_history import BENCHMARK, inventory, measure_space, read_jsonl, select_cases, write_line


def engine_id(path):
    return "bench:" + sha256(path.read_bytes()).hexdigest()


def sync_boards(history, root, *, database=None, include_logs=True):
    _, cases = inventory(root.resolve(), database=database, include_logs=include_logs)
    history.remember_boards(cases)


def save_search(history, case_id, solver_id, seconds, memory_mib, result):
    metrics = result.copy()
    path = metrics.pop("path", None)
    termination = metrics["termination"]
    if metrics.get("first_status") == Status.SOLVED:
        if not isinstance(path, list) or len(path) != metrics["best_steps"]:
            raise ValueError("Benchmark did not return the route; rebuild parallel_bench.")
        status = "optimal" if termination == "exhausted" else "partial"
    else:
        path = None
        status = "no_solution" if termination == "first_no_solution" else "inconclusive"
    history.save(case_id, solver_id, seconds * 1_000, memory_mib, status, path, metrics)
    return status


def sync(args, history):
    sync_boards(history, args.root)
    print(json.dumps(history.summary()), flush=True)


def seed_replay(args, history):
    rows = list(read_jsonl(args.replay))
    provenance = json.loads(args.replay.with_name("run.json").read_text(encoding="utf-8"))
    solver_id = "dll:" + provenance["dll_sha256"]
    batch_id = args.replay.resolve().parent.name
    batch_total = len(rows)
    history.remember_boards(rows)
    seeded = Counter()
    for row in rows:
        path = None
        if row["status"] == "SOLVED":
            header, *path = row["result"].splitlines()
            if header != f"FOUND {len(path)}":
                raise ValueError(f"Malformed certified route in {row['case_id']}")
            if row["exhausted_phase"] == "REFINEMENT":
                status, termination = "optimal", "exhausted"
            else:
                status = "partial"
                termination = "refinement_unproven" if row["metrics"]["refinement_ms"] is not None else "not_started"
        elif row["status"] == "NO_SOLUTION" and row["exhausted_phase"] == "FIRST":
            status, termination = "no_solution", "first_no_solution"
        else:
            continue
        metrics = {
            **row["metrics"],
            "source": "production_replay",
            "batch_id": batch_id,
            "batch_total": batch_total,
            "elapsed_ms": row["elapsed_ms"],
            "termination": termination,
            "improvements": row.get("solutions", []),
        }
        history.save(row["case_id"], solver_id, metrics.get("refinement_cap_ms") or 2000, 0, status, path, metrics)
        seeded[status] += 1
    print(json.dumps({"solver_id": solver_id, "seeded": seeded, **history.summary()}), flush=True)


RETRYABLE_TERMINATIONS = {"harness_error", "error", "first_error"}


def show_progress(done, total, samples, wall_ms, detail=""):
    width = 20
    filled = width * done // total
    eta = "--"
    if samples or done == total:
        seconds = ceil((total - done) * wall_ms / max(1, samples) / 1_000)
        hours, remainder = divmod(seconds, 3_600)
        minutes, seconds = divmod(remainder, 60)
        eta = f"{hours:02}:{minutes:02}:{seconds:02}"
    bar = "#" * filled + "-" * (width - filled)
    line = f"[{bar}] {done}/{total} ETA {eta} {detail}"
    if sys.stdout.isatty():
        print(f"\r{line:<78}", end="", flush=True)
    else:
        print(line.rstrip(), flush=True)


def run(args, history):
    if not args.known_only:
        if args.root is None:
            sync_boards(history, DATA_ROOT, database=args.database, include_logs=False)
        else:
            sync_boards(history, args.root)
    solver_id = engine_id(args.benchmark)
    cases = history.boards()
    if args.case:
        cases = select_cases(cases, args.case)
    if not args.recompute:
        finished = history.completed(solver_id, args.seconds * 1_000, args.memory_mib)
        cases = [case for case in cases if case["case_id"] not in finished]
    if args.limit is not None:
        cases = cases[:args.limit]
    print(json.dumps({"solver_id": solver_id, "queued": len(cases), **history.summary()}), flush=True)
    if not cases:
        return

    if args.output:
        output = args.output
        output.mkdir(parents=True, exist_ok=True)
    else:
        EXPERIMENT_ROOT.mkdir(parents=True, exist_ok=True)
        output = Path(mkdtemp(prefix=datetime.now().strftime("%Y%m%d-%H%M%S-route-research-"), dir=EXPERIMENT_ROOT))
    started = time.monotonic()
    deadline = started + args.hours * 3_600 if args.hours is not None else float("inf")
    samples, wall_ms = history.batch_timings(solver_id, args.seconds * 1_000, args.memory_mib)
    results = Counter()
    total = len(cases)
    with (output / "routes.jsonl").open("x", encoding="utf-8") as log:
        show_progress(0, total, samples, wall_ms)
        try:
            for index, case in enumerate(cases, 1):
                case_start = time.monotonic()
                remaining = deadline - case_start
                if remaining < 6:
                    break
                seconds = args.seconds if remaining >= args.seconds + 5 else int(remaining - 5)
                case_id = case["case_id"]
                row = measure_space(case["board"], args.benchmark, seconds, args.memory_mib, seconds + 5,
                                    total_budget=True)
                if "Unknown benchmark mode: shortest-route" in row.get("error", ""):
                    raise RuntimeError("Rebuild parallel_bench before running shortest-route searches.")
                row["wall_ms"] = (time.monotonic() - case_start) * 1_000
                status = save_search(history, case_id, solver_id, seconds, args.memory_mib, row)
                results[status] += 1
                write_line(log, {"case_id": case_id, "solver_id": solver_id, "status": status,
                                 "budget_ms": seconds * 1_000, **row})
                if row["termination"] not in RETRYABLE_TERMINATIONS:
                    samples += 1
                    wall_ms += row["wall_ms"]
                show_progress(index, total, samples, wall_ms, f"{case_id[:8]} {row['termination']}")
        finally:
            if sys.stdout.isatty():
                print()
            duration = time.monotonic() - started
            batch_limit = f"批次上限 {args.hours:g} 小时" if args.hours is not None else "批次运行到队列结束"
            (output / "README.md").write_text(
                "# 最短路线批处理\n\n"
                f"求解器 `{solver_id}`。每局总搜索预算 {args.seconds} 秒，{batch_limit}。"
                f"处理 {sum(results.values())} / {total} 局，实际用时 {duration:.1f} 秒。\n\n"
                f"按求解状态计数 `{json.dumps(results)}`。逐局证据见 [routes.jsonl](routes.jsonl)。\n",
                encoding="utf-8")
    print(json.dumps({"results": results, "seconds": duration, "archive": str(output)}), flush=True)


def rank(args, history):
    command = [str(args.benchmark.resolve()), "route-ranks", "1", "1000", "0"]
    report = Counter()
    routes = history.optimal_routes(args.solver_id)
    with args.output.open("x", encoding="utf-8") as out:
        for route in islice(routes, args.limit):
            case_id = route["case_id"]
            path = json.loads(route["path_json"])
            try:
                done = subprocess.run(command, input=route["opening_board"] + "\n".join(path) + "\n",
                                      text=True, capture_output=True, check=True, timeout=15)
                steps = json.loads(done.stdout)["steps"]
                if len(steps) != len(path) or any(step["chosen"] != action for step, action in zip(steps, path)):
                    raise ValueError("Native replay returned a different route")
            except (subprocess.SubprocessError, ValueError, KeyError) as error:
                report["errors"] += 1
                write_line(out, {"case_id": case_id, "error": getattr(error, "stderr", None) or str(error)})
                continue
            report["boards"] += 1
            for i, step in enumerate(steps):
                step["remaining_steps"] = len(steps) - i
                actions = step["candidates"]
                selected = next(action for action in actions if action["move"] == step["chosen"])
                for field in ("first_score", "refinement_score"):
                    better = sum(action[field] < selected[field] for action in actions)
                    equal = sum(action[field] == selected[field] for action in actions)
                    step[field + "_rank"] = [better + 1, better + equal]
                    report[field + "_top_including_ties"] += better == 0
                    report[field + "_unique_top"] += better == 0 and equal == 1
                report["steps"] += 1
            write_line(out, {"case_id": case_id, "solver_id": route["solver_id"], "board": route["opening_board"],
                             "steps": steps})
    print(json.dumps(report), flush=True)


def add_run_arguments(search):
    search.add_argument("--root", type=Path, help="Also import evidence from this data directory")
    search.add_argument("--benchmark", type=Path, default=BENCHMARK)
    search.add_argument("--hours", type=float, help="Optional wall-clock limit for the batch")
    search.add_argument("--seconds", type=int, default=600, help="Total search seconds per board (default: 600)")
    search.add_argument("--memory-mib", type=int, default=0, help="Memory limit (default: 1/4 of physical RAM)")
    search.add_argument("--limit", type=int)
    search.add_argument("--case", action="append")
    search.add_argument("--output", type=Path)
    search.add_argument("--recompute", action="store_true")
    search.add_argument("--known-only", action="store_true", help="Use only openings already synced to route_boards")


def main(*, run_only=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=HISTORY_PATH)
    if run_only:
        parser.set_defaults(command="run")
        add_run_arguments(parser)
    else:
        commands = parser.add_subparsers(dest="command", required=True)
        collect = commands.add_parser("sync", help="Copy known openings into the SQLite corpus")
        collect.add_argument("--root", type=Path, default=DATA_ROOT)
        commands.add_parser("status", help="Show corpus coverage")
        seed = commands.add_parser("seed-replay", help="Import routes and certificates from a production-DLL replay")
        seed.add_argument("replay", type=Path)
        add_run_arguments(commands.add_parser("run", help="Run a bounded, resumable batch"))
        ranks = commands.add_parser("rank", help="Export per-step heuristic ranks for proven shortest paths")
        ranks.add_argument("--benchmark", type=Path, default=BENCHMARK)
        ranks.add_argument("--solver-id")
        ranks.add_argument("--limit", type=int)
        ranks.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "run" and ((args.hours is not None and not 0 < args.hours < float("inf"))
                                  or not 0 < args.seconds <= 2_147_483 or not 0 <= args.memory_mib <= 2**31 - 1):
        parser.error("Invalid search budget")
    if getattr(args, "limit", None) is not None and args.limit < 1:
        parser.error("Limit must be positive")
    with closing(RouteHistory(args.database)) as history:
        if args.command == "status":
            print(json.dumps(history.summary()), flush=True)
        else:
            {"sync": sync, "seed-replay": seed_replay, "run": run, "rank": rank}[args.command](args, history)


if __name__ == "__main__":
    main()
