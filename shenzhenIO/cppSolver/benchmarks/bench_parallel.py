"""Replay saved deals against production and experimental C++ search modes."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))

from cppSolver.solver_dll import DEFAULT_BENCHMARK
from storage.data_paths import LOG_ROOT

DEFAULT_EXE = DEFAULT_BENCHMARK
MODES = ("serial", "independent", "shared", "adaptive")
EXPERIMENTS = (
    "compact", "dependency", "closure", "combined",
    "compact-adaptive", "closure-adaptive", "combined-adaptive",
)
OUTCOMES = ("won", "timeout", "no_solution")
STATUS = {
    0: "solved", 1: "no_solution", 2: "timeout", 3: "cancelled",
    4: "invalid", 5: "error", 6: "memory_limit",
}
DECIDED = ("solved", "no_solution")


@dataclass(frozen=True)
class Case:
    name: str
    outcome: str
    opening_ms: float | None
    board: str
    fingerprint: str


def logs_corpus(root):
    for event_log in sorted(root.glob("*/events.jsonl")):
        outcomes = {}
        first_solve = {}
        for line in event_log.open(encoding="utf-8", errors="replace"):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") == "solve_result":
                first_solve.setdefault(event["deal"], event["elapsed_ms"])
            if event.get("event") == "deal_end":
                outcomes[event["deal"]] = event
        for evidence in sorted(event_log.parent.glob("*/context.json")):
            context = json.loads(evidence.read_text(encoding="utf-8"))
            board_file = evidence.with_name("input.txt")
            end = outcomes.get(context["deal"], {})
            outcome = end.get("outcome")
            if outcome not in OUTCOMES or not board_file.is_file():
                continue
            board = "\n".join(" ".join(row.split()) for row in
                              board_file.read_text(encoding="utf-8").splitlines() if row.strip()) + "\n"
            fingerprint = hashlib.sha256(board.encode()).hexdigest()
            name = str(board_file.relative_to(ROOT)) if board_file.is_relative_to(ROOT) else str(board_file)
            yield Case(name, outcome, end.get("opening_ms") or first_solve.get(context["deal"]), board, fingerprint)


def unique_cases(roots):
    unique = {}
    for root in roots:
        for case in logs_corpus(root):
            previous = unique.get(case.fingerprint)
            if previous is None or (case.outcome == "won" and previous.outcome != "won"):
                unique[case.fingerprint] = case
    return sorted(unique.values(), key=lambda case: (case.outcome, case.opening_ms or 0, case.name))


def run_one(exe, case, mode, cores, timeout, switch, repeat, memory_mib=None):
    started = time.perf_counter()
    command = [str(exe), mode, str(cores), str(timeout), "default" if switch is None else str(switch)]
    if memory_mib is not None:
        command.append(str(memory_mib))
    try:
        proc = subprocess.run(
            command, input=case.board,
            text=True, encoding="utf-8", capture_output=True, timeout=timeout / 1000 + 8,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if proc.returncode:
            result = {"status": "process_error", "error": proc.stderr.strip(), "exit": proc.returncode}
        else:
            header, *actions = proc.stdout.splitlines()
            result = json.loads(header)
            result["status"] = STATUS[result["status"]]
            result["path_hash"] = hashlib.sha256("\n".join(actions).encode()).hexdigest()
            budget = result.get("cpu_budget", cores)
            if (cores and result["affinity"].bit_count() != cores) or result["workers"] > budget:
                raise RuntimeError("Benchmark process did not honor the CPU limit.")
    except subprocess.TimeoutExpired:
        result = {"status": "watchdog"}
    return dict(case=case.name, fingerprint=case.fingerprint, observed_outcome=case.outcome,
                recorded_opening_ms=case.opening_ms, mode=mode, repeat=repeat,
                total_ms=(time.perf_counter() - started) * 1000, **result)


def percentile(values, percent):
    return sorted(values)[max(0, math.ceil(percent / 100 * len(values)) - 1)]


def show_summary(results, timeout):
    groups = defaultdict(list)
    for row in results:
        groups[row["mode"], row["observed_outcome"]].append(row)
    outputs = {}
    for (mode, outcome), rows in sorted(groups.items()):
        by_case = defaultdict(list)
        for row in rows:
            by_case[row["fingerprint"]].append(row)
        # Use the common deadline for runs without a conclusive result, even when memory ran out early.
        accepted = ("solved",) if outcome == "won" else DECIDED
        times = [median(row["search_ms"] if row["status"] in accepted else timeout for row in case)
                 for case in by_case.values()]
        solved = [r for r in rows if r["status"] == "solved"]
        decided = [r["search_ms"] for r in rows if r["status"] in accepted]
        committed = [r["peak_commit_bytes"] / 2**20 for r in rows if "peak_commit_bytes" in r]
        work = sum(row.get("generated", 0) for row in rows)
        summary = {
            "cases": len(by_case), "runs": len(rows),
            "statuses": dict(Counter(r["status"] for r in rows)),
            "median_ms": round(median(times), 3),
            "p95_ms": round(percentile(times, 95), 3),
            "p99_ms": round(percentile(times, 99), 3),
            "max_ms": round(max(times), 3),
            "decided_median_ms": round(median(decided), 3) if decided else None,
            "decided_p95_ms": round(percentile(decided, 95), 3) if decided else None,
            "parallel_runs": sum(row.get("workers", 1) > 1 for row in rows),
            "median_moves_when_solved": median(r["moves"] for r in solved) if solved else None,
            "peak_rss_mib": round(max(r.get("peak_rss_bytes", 0) for r in rows) / 2**20, 1),
            "max_commit_mib": round(max(r.get("peak_commit_bytes", 0) for r in rows) / 2**20, 1),
            "median_commit_mib": round(median(committed), 1) if committed else None,
            "p95_commit_mib": round(percentile(committed, 95), 1) if committed else None,
            "expanded": sum(r.get("expanded", 0) for r in rows),
            "pruned": sum(r.get("pruned", 0) for r in rows),
            "max_hash_entries": max(r.get("hash_entries", 0) for r in rows),
            "hits_pct": round(100 * sum(r.get("hits", 0) for r in rows) / work, 1) if work else 0,
        }
        outputs.setdefault(outcome, {})[mode] = summary
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, default=DEFAULT_EXE)
    parser.add_argument("--logs", type=Path, action="append")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cores", type=int, default=0, help="0 uses the solver's logical CPU count minus two.")
    parser.add_argument("--timeout-ms", type=int, default=20_000)
    parser.add_argument("--switch-ms", type=int, help="Override the solver's default first-search threshold.")
    parser.add_argument("--memory-mib", type=int, help="Override the quarter-of-RAM process budget.")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--repeat-difficult", action="store_true", help="Also repeat archived timeout and no-solution cases.")
    parser.add_argument("--modes", nargs="+", choices=MODES + EXPERIMENTS, default=MODES)
    parser.add_argument("--cases", choices=("all",) + OUTCOMES, default="all")
    parser.add_argument("--tail-from", type=Path, help="Retest deals that were slow or undecided in this run.")
    parser.add_argument("--tail-ms", type=float, default=200)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if (args.cores < 0 or args.timeout_ms <= 0 or args.repeats <= 0
            or (args.switch_ms is not None and args.switch_ms < 0)):
        parser.error("Invalid CPU, timeout, switch or repeat count.")
    if args.memory_mib is not None and args.memory_mib <= 0:
        parser.error("Memory limit must be positive.")
    exe = args.exe.resolve(strict=True)
    roots = [path.resolve(strict=True) for path in args.logs or [LOG_ROOT]]
    cases = [case for case in unique_cases(roots) if args.cases == "all" or case.outcome == args.cases]
    if args.tail_from:
        with args.tail_from.open(encoding="utf-8") as stream:
            previous = [json.loads(line) for line in stream]
        tail = {row["fingerprint"] for row in previous
                if row["status"] not in DECIDED or row["search_ms"] >= args.tail_ms}
        cases = [case for case in cases if case.fingerprint in tail]
    modes = tuple(dict.fromkeys(args.modes))
    if args.limit is not None:
        cases = cases[:args.limit]
    if not cases:
        parser.error("No matching saved boards.")
    raw = args.output
    raw.parent.mkdir(parents=True, exist_ok=True)
    results = []
    cpu_limit = f"{args.cores} pinned logical CPUs" if args.cores else "automatic N−2 worker budget"
    print(f"{len(cases)} unique cases {dict(Counter(case.outcome for case in cases))}, "
          f"{cpu_limit}, {args.repeats} repeats", flush=True)
    with raw.open("x", encoding="utf-8") as dst:
        for i, case in enumerate(cases):
            repeats = args.repeats if case.outcome == "won" or args.repeat_difficult else 1
            for repeat in range(repeats):
                offset = (i + repeat * 2) % len(modes)
                order = modes[offset:] + modes[:offset]
                if repeat % 2:
                    order = order[::-1]
                for mode in order:
                    row = run_one(exe, case, mode, args.cores, args.timeout_ms, args.switch_ms, repeat, args.memory_mib)
                    results.append(row)
                    dst.write(json.dumps(row, ensure_ascii=False) + "\n")
                    dst.flush()
            if i == 0 or (i + 1) % 10 == 0 or case.outcome != "won" or i + 1 == len(cases):
                recent = results[-len(modes):]
                print(f"{i + 1}/{len(cases)} {case.outcome} {case.name}: "
                      + ", ".join(f"{r['mode']}={r['status']}/{r.get('search_ms', 0):.1f}ms"
                                  for r in recent), flush=True)
    summary = show_summary(results, args.timeout_ms)
    summary_path = raw.with_suffix(".summary.json")
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
