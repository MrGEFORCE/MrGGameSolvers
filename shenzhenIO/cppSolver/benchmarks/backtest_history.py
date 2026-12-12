"""Replay preserved opening boards and measure the shorter-route search frontier."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import time

from cppSolver.solver_dll import Backend, DEFAULT_BENCHMARK, DEFAULT_DLL, MemoryPreset, Status, WatchedSolver
from cppSolver.benchmarks.replay_validation import verify_route
from storage.data_paths import DATA_ROOT, evidence_log_roots
from storage.route_history import normalize_opening_board


BENCHMARK = DEFAULT_BENCHMARK


def read_jsonl(path):
    with path.open(encoding="utf-8-sig") as file:
        for line in file:
            if line.strip():
                yield json.loads(line)


def completed_outcomes(path):
    outcomes = {}
    if path.is_file():
        with path.open(encoding="utf-8-sig", errors="replace") as file:
            for line in file:
                try:
                    event = json.loads(line)
                    if event.get("event") == "deal_end":
                        outcomes[event["deal"]] = event["outcome"]
                except (ValueError, KeyError, AttributeError):
                    # A running session may have written only part of the last line.
                    continue
    return outcomes


def write_line(file, row):
    file.write(json.dumps(row, ensure_ascii=False) + "\n")
    file.flush()


def inventory(root, *, database=None, include_logs=True):
    database = (database or root / "stats.sqlite3").resolve()
    active = {}
    if database.is_file():
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
            columns = {column[1] for column in conn.execute("PRAGMA table_info(deals)")}
            if columns:
                board_column = "opening_board" if "opening_board" in columns else "NULL"
                active = {(run_id, deal): (outcome, board) for run_id, deal, outcome, board in
                          conn.execute(f"SELECT run_id, deal, outcome, {board_column} FROM deals")}

    cases = {}
    by_deal = defaultdict(set)
    missing = []

    def add(key, outcome, raw_board, source):
        try:
            board = normalize_opening_board(raw_board)
        except ValueError as error:
            missing.append({"source": source, "error": str(error)})
            return
        case_id = sha256(board.encode()).hexdigest()
        by_deal[key].add(case_id)
        case = cases.setdefault(case_id, {"case_id": case_id, "board": board, "sources": []})
        case["sources"].append({"run_id": key[0], "deal": key[1], "outcome": outcome,
                                "source": source, "active_history": key in active})

    for key, (outcome, board) in sorted(active.items()):
        if board:
            add(key, outcome, board, database.name)

    for logs in evidence_log_roots(root) if include_logs else ():
        for run in sorted(folder for folder in logs.glob("*") if folder.is_dir()):
            outcomes = completed_outcomes(run / "events.jsonl")
            for snapshot in sorted(run.glob("deal-*/input.txt")):
                source = snapshot.relative_to(root).as_posix()
                try:
                    context = json.loads(snapshot.with_name("context.json").read_text(encoding="utf-8-sig"))
                    deal = context["deal"]
                    key = (context.get("run_id") or run.name, deal)
                    outcome = active[key][0] if key in active else outcomes.get(deal)
                    add(key, outcome, snapshot.read_text(encoding="utf-8-sig"), source)
                except (OSError, ValueError, KeyError) as error:
                    missing.append({"source": source, "error": str(error)})

    summary = {"active_total": len(active), "active_with_stored_board": sum(bool(b) for _, b in active.values()),
               "active_recoverable": len(active.keys() & by_deal.keys()), "deals_recovered": len(by_deal),
               "unique_boards": len(cases), "conflicting_deals": [key for key, ids in by_deal.items() if len(ids) > 1],
               "invalid_evidence": missing}
    return summary, list(cases.values())


def replay(args):
    summary, cases = inventory(args.root.resolve(), include_logs=not args.active_only)
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    if args.inventory_only:
        return
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "inventory.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    dll_digest = sha256(args.dll.read_bytes()).hexdigest()
    backend = Backend[args.backend.upper()]
    memory = MemoryPreset[args.memory_preset.upper()]
    counts = Counter()
    start = time.perf_counter()
    worker = WatchedSolver(args.dll, backend=backend, memory_preset=memory, low_priority=False)
    with (args.output / "replay.jsonl").open("x", encoding="utf-8") as file, closing(worker) as solver:
        solver.start()
        setup_ms = solver.wait_cuda_warmup() if backend == Backend.CUDA_HYBRID else 0
        for index, case in enumerate(cases, 1):
            case_start = time.perf_counter()
            try:
                result = solver.solve(case["board"], args.timeout_ms, refinement_cap_ms=args.refinement_cap_ms)
                case.update(status=result.status.name, elapsed_ms=result.elapsed_ms, metrics=asdict(result.metrics),
                            exhausted_phase=result.exhausted_phase.name, solutions=[asdict(s) for s in result.solutions],
                            result=result.text, hybrid=asdict(result.hybrid), **result.solver_metadata())
                if result.status == Status.SOLVED:
                    case.update(steps=verify_route(result.text, case["board"]), path_verified=True)
            except (OSError, RuntimeError, ValueError) as error:
                case.update(status="HARNESS_ERROR", error=str(error))
            case["wall_ms"] = (time.perf_counter() - case_start) * 1_000
            write_line(file, case)
            counts[case["status"]] += 1
            if index % 25 == 0 or index == len(cases):
                print(f"{index}/{len(cases)}, {time.perf_counter() - start:.1f}s, {dict(counts)}", flush=True)
    (args.output / "run.json").write_text(json.dumps({"wall_seconds": time.perf_counter() - start,
        "status_counts": counts, "dll": str(args.dll), "dll_sha256": dll_digest, "cuda_setup_ms": setup_ms},
        indent=2) + "\n", encoding="utf-8")


def select_cases(cases, prefixes):
    chosen = {}
    for prefix in prefixes:
        matches = [case for case in cases if case["case_id"].startswith(prefix)]
        if len(matches) != 1:
            raise SystemExit(f"Case prefix {prefix!r} matches {len(matches)} boards")
        chosen[matches[0]["case_id"]] = matches[0]
    return list(chosen.values())


def measure_space(board, benchmark, seconds, memory_mib=0, process_timeout=None, *, total_budget=False):
    mode = "shortest-route" if total_budget else "refinement-space"
    command = [str(benchmark.resolve()), mode, "0", str(seconds * 1_000), "default"]
    if memory_mib:
        command.append(str(memory_mib))
    try:
        result = subprocess.run(command, input=board, text=True, capture_output=True, check=True,
                                timeout=process_timeout if process_timeout is not None else seconds + 45)
        row = json.loads(result.stdout)
        if row["first_status"] == Status.SOLVED:
            row["termination"] = {Status.SOLVED: "exhausted", Status.TIMED_OUT: "timeout",
                                  Status.MEMORY_LIMIT: "memory_limit"}.get(row["refinement_status"], "error")
        else:
            row["termination"] = "first_" + Status(row["first_status"]).name.lower()
        return row
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as error:
        detail = getattr(error, "stderr", None)
        return {"termination": "harness_error", "error": detail if isinstance(detail, str) else str(error)}


def space(args):
    replay_rows = list(read_jsonl(args.replay))
    if args.case:
        chosen = select_cases(replay_rows, args.case)
    else:
        candidates = sorted((case for case in replay_rows if case["status"] == "SOLVED"
                             and case["exhausted_phase"] != "REFINEMENT"
                             and (case["metrics"]["refinement_ms"] or 0) >= 490),
                            key=lambda case: case["metrics"]["refinement_hash_entries"])
        count = min(args.samples, len(candidates))
        chosen = [candidates[index * (len(candidates) - 1) // max(1, count - 1)] for index in range(count)]
        print(f"{len(candidates)} eligible boards; {count} selected by baseline hash count", flush=True)

    if not chosen:
        raise SystemExit("No boards selected for the deep search")
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / "space.jsonl").open("x", encoding="utf-8") as file:
        for case in chosen:
            print(f"{case['case_id'][:12]}: searching for up to {args.seconds} s", flush=True)
            row = {"case_id": case["case_id"], "sources": case["sources"], "budget_seconds": args.seconds,
                   "baseline_hash_entries": case["metrics"]["refinement_hash_entries"],
                   "baseline_best_steps": case["solutions"][-1]["steps"] if case["solutions"] else None}
            row.update(measure_space(case["board"], args.benchmark, args.seconds, args.memory_mib))
            write_line(file, row)
            print(f"{case['case_id'][:12]}: {row['termination']}, {row.get('hash_entries', 0):,} hashes, "
                  f"{row.get('refinement_ms', 0) / 1_000:.2f} s", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    replay_command = commands.add_parser("replay")
    replay_command.add_argument("--root", type=Path, default=DATA_ROOT, help="Local data directory with the database and logs.")
    replay_command.add_argument("--dll", type=Path, default=DEFAULT_DLL)
    replay_command.add_argument("--active-only", action="store_true")
    replay_command.add_argument("--backend", choices=[item.storage_name for item in Backend], default="cpu")
    replay_command.add_argument("--memory-preset", choices=[item.storage_name for item in MemoryPreset], default="perf")
    replay_command.add_argument("--timeout-ms", type=int, default=20_000)
    replay_command.add_argument("--refinement-cap-ms", type=int, default=0)
    output = replay_command.add_mutually_exclusive_group(required=True)
    output.add_argument("--inventory-only", action="store_true")
    output.add_argument("--output", type=Path)
    replay_command.set_defaults(run=replay)

    space_command = commands.add_parser("space")
    space_command.add_argument("--replay", type=Path, required=True)
    space_command.add_argument("--output", type=Path, required=True)
    space_command.add_argument("--benchmark", type=Path, default=BENCHMARK)
    space_command.add_argument("--seconds", type=int, default=60)
    space_command.add_argument("--samples", type=int, default=3)
    space_command.add_argument("--memory-mib", type=int)
    space_command.add_argument("--case", action="append", help="Replay case ID or its unique prefix")
    space_command.set_defaults(run=space)
    args = parser.parse_args()
    if args.run == space and (args.seconds <= 0 or args.samples <= 0 or (args.memory_mib is not None and args.memory_mib <= 0)):
        parser.error("seconds, samples and memory limit must be positive")
    args.run(args)


if __name__ == "__main__":
    main()
