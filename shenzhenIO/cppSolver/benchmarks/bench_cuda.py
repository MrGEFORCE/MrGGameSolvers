"""Run CUDA throughput and isolated CPU latency against the same JSONL corpus."""

import argparse
import bisect
from collections import Counter
import json
import os
from pathlib import Path
from statistics import median
import subprocess
from time import perf_counter


BUCKETS = ("<10k", "10k–100k", "100k–1M", "1M–10M", "10M+")
BOUNDARIES = (10_000, 100_000, 1_000_000, 10_000_000)
PROVEN = {"optimal", "no_solution"}


def records(path):
    rows = {}
    with path.open(encoding="utf-8-sig") as source:
        for line in source:
            row = json.loads(line)
            case_id = row["case_id"]
            if case_id in rows:
                raise ValueError(f"Duplicate case_id {case_id} in {path}")
            rows[case_id] = row
    return rows


def invoke(executable, inputs, output, mode, args):
    log = output / f"{mode}.stderr"
    raw = output / f"{mode}.jsonl"
    command = [str(executable), "--cores", str(args.cores), "--timeout-ms", str(args.timeout_ms)]
    if mode == "cpu":
        command.append("--cpu")
    else:
        command += ["--slots", str(args.slots), "--slice", str(args.slice),
                    "--table-bits", str(args.table_bits), "--tail-entries", str(args.tail_entries),
                    "--vram-mib", str(args.vram_mib)]
    env = os.environ.copy()
    if args.cuda_bin is not None:
        env["PATH"] = str(args.cuda_bin) + os.pathsep + env.get("PATH", "")
    print(f"Starting {mode}: {raw}", flush=True)
    start = perf_counter()
    with inputs.open("rb") as source, raw.open("xb") as destination, log.open("xb") as errors:
        completed = subprocess.run(command, stdin=source, stdout=destination, stderr=errors, env=env, check=False)
    external_s = perf_counter() - start
    if completed.returncode:
        raise RuntimeError(f"{mode} exited {completed.returncode}. Results so far: {raw}. Log: {log}")
    telemetry = json.loads(log.read_text(encoding="utf-8").strip().splitlines()[-1])
    return records(raw), {"command": command, "process_wall_s": external_s, **telemetry}


def outcome(row):
    return row["status"], row["steps"] if row["status"] == "optimal" else None


def backend(row):
    if row["engine"] == "gpu" and row["device_share_ms"] == 0:
        return "cpu_root"
    return row["engine"]


def summarize(inputs, cpu, gpu, oracle):
    expected = set(inputs)
    for label, rows in (("cpu", cpu), ("gpu", gpu), ("oracle", oracle)):
        if rows is not None and set(rows) != expected:
            raise ValueError(f"{label} coverage: missing {len(expected - rows.keys())}, extra {len(rows.keys() - expected)}")
    mismatches = [key for key in inputs if outcome(cpu[key]) != outcome(gpu[key])]
    oracle_mismatches = [] if oracle is None else [
        {"case_id": key, "cpu": outcome(cpu[key]), "gpu": outcome(gpu[key]), "oracle": outcome(oracle[key])}
        for key in inputs if any(outcome(rows[key]) != outcome(oracle[key]) for rows in (cpu, gpu))
    ]
    unproved = [key for key in inputs if cpu[key]["status"] not in PROVEN or gpu[key]["status"] not in PROVEN]
    bad_paths = [key for key in inputs if any(
        rows[key]["status"] == "optimal" and rows[key].get("path_ok") is not True for rows in (cpu, gpu)
    )]
    buckets = {label: [] for label in BUCKETS}
    for key in inputs:
        if cpu[key]["status"] != "optimal" or outcome(cpu[key]) != outcome(gpu[key]):
            continue
        buckets[BUCKETS[bisect.bisect_right(BOUNDARIES, cpu[key]["expanded"])]].append((cpu[key], gpu[key]))
    summary = {}
    for label, pairs in buckets.items():
        if not pairs:
            continue
        summary[label] = {
            "cases": len(pairs),
            "gpu_only": sum(backend(b) == "gpu" for _, b in pairs),
            "cpu_root": sum(backend(b) == "cpu_root" for _, b in pairs),
            "migrated": sum(bool(b["migration"]) for _, b in pairs),
            "cpu_isolated_p50_ms": median(a["search_ms"] for a, _ in pairs),
            "gpu_stream_residence_p50_ms": median(b["search_ms"] for _, b in pairs),
            "cpu_internal_s": sum(a["search_ms"] for a, _ in pairs) / 1000,
            "gpu_kernel_allocated_s": sum(b["device_share_ms"] for _, b in pairs) / 1000,
            "cpu_expanded": sum(a["expanded"] for a, _ in pairs),
            "gpu_expanded": sum(b["expanded"] for _, b in pairs),
            "fallback_expanded": sum(b["fallback_expanded"] for _, b in pairs),
        }
    return {
        "cases": len(inputs), "cpu_status": Counter(a["status"] for a in cpu.values()),
        "gpu_status": Counter(a["status"] for a in gpu.values()), "engines": Counter(backend(a) for a in gpu.values()),
        "mismatches": mismatches, "oracle_mismatches": oracle_mismatches, "unproved": unproved,
        "bad_paths": bad_paths, "optimal_by_cpu_expansion": summary,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cpu-jsonl", type=Path, help="Reuse a separately measured isolated CPU baseline")
    parser.add_argument("--gpu-jsonl", type=Path, help="Summarize an already measured GPU batch")
    parser.add_argument("--gpu-first", action="store_true", help="Run the GPU batch before the serial CPU baseline")
    parser.add_argument("--oracle", type=Path, help="Golden exact results for this same corpus")
    default_cuda_bin = Path(os.environ["CUDA_PATH"]) / "bin" if os.environ.get("CUDA_PATH") else None
    parser.add_argument("--cuda-bin", type=Path, default=default_cuda_bin)
    parser.add_argument("--cores", type=int, default=max(1, (os.cpu_count() or 1) - 2))
    parser.add_argument("--timeout-ms", type=int, default=120000)
    parser.add_argument("--slots", type=int, default=64)
    parser.add_argument("--slice", type=int, default=1024)
    parser.add_argument("--table-bits", type=int, default=22)
    parser.add_argument("--tail-entries", type=int, default=2000000)
    parser.add_argument("--vram-mib", type=int, default=4608)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    inputs = records(args.inputs)
    supplied = {"cpu": args.cpu_jsonl, "gpu": args.gpu_jsonl}
    order = ("gpu", "cpu") if args.gpu_first else ("cpu", "gpu")
    runs = {}
    for mode in order:
        raw = supplied[mode]
        runs[mode] = (records(raw), None) if raw else invoke(args.exe.resolve(), args.inputs, args.output, mode, args)
    cpu, cpu_stats = runs["cpu"]
    gpu, gpu_stats = runs["gpu"]
    oracle = records(args.oracle) if args.oracle else None
    result = summarize(inputs, cpu, gpu, oracle)
    result.update(cpu_run=cpu_stats, gpu_run=gpu_stats)
    with (args.output / "summary.json").open("x", encoding="utf-8") as destination:
        json.dump(result, destination, indent=2, ensure_ascii=False)
        destination.write("\n")
    for key in ("mismatches", "oracle_mismatches", "unproved", "bad_paths"):
        print(f"{key}: {len(result[key])}")
    return int(any(result[key] for key in ("mismatches", "oracle_mismatches", "unproved", "bad_paths")))


if __name__ == "__main__":
    raise SystemExit(main())
