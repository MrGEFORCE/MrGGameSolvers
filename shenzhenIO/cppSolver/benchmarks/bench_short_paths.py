"""Compare the current first solution with a time-limited alternate search."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import random
from statistics import median
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from cppSolver.benchmarks.bench_parallel import Case, DEFAULT_EXE, percentile, run_one, unique_cases
from storage.data_paths import DATA_ROOT, evidence_log_roots


BUDGETS_MS = (25, 75)
BASE_MODE = "compact-adaptive"
ALT_MODE = "combined"


def shuffled_deals(count, seed):
    rng = random.Random(seed)
    deck = [f"{suit}{rank}" for suit in "rgb" for rank in range(1, 10)]
    deck += ["hua", *(["bai", "fa", "zh"] * 4)]
    for index in range(count):
        rng.shuffle(deck)
        rows = [" ".join(deck[i:i + 8]) for i in range(0, len(deck), 8)]
        board = "\n".join(["8 5", *rows, "free -- -- --", ""])
        fingerprint = hashlib.sha256(board.encode()).hexdigest()
        yield Case(f"shuffle-{seed}-{index + 1:03d}", "shuffled", None, board, fingerprint)


def summarize(rows):
    summary = {"cases": len(rows), "baseline_statuses": dict(Counter(row["base"]["status"] for row in rows))}
    solved = [row for row in rows if row["base"]["status"] == "solved"]
    if not solved:
        return summary
    results = {}
    for budget in BUDGETS_MS:
        key = str(budget)
        for threshold in (0, 30, 35):
            eligible = [row for row in solved if row["base"]["moves"] >= threshold]
            if not eligible:
                continue
            saved = [row["alternates"][key]["saved_moves"] for row in eligible]
            elapsed = [row["alternates"][key]["search_ms"] for row in eligible]
            wall = [row["alternates"][key]["total_ms"] for row in eligible]
            gains = [delta for delta in saved if delta]
            results[f"{budget}ms_min_{threshold}_moves"] = {
                "tried": len(eligible), "improved": len(gains),
                "improved_at_least_three": sum(x >= 3 for x in gains),
                "saved_total": sum(saved), "saved_mean_when_tried": round(sum(saved) / len(saved), 3),
                "saved_median_when_improved": median(gains) if gains else 0,
                "saved_max": max(saved),
                "extra_search_p50_ms": round(median(elapsed), 2),
                "extra_search_p95_ms": round(percentile(elapsed, 95), 2),
                "extra_wall_p50_ms": round(median(wall), 2),
                "extra_wall_p95_ms": round(percentile(wall, 95), 2),
                "alternate_statuses": dict(Counter(row["alternates"][key]["status"] for row in eligible)),
            }
    summary["policies"] = results
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--random-count", type=int, default=128)
    parser.add_argument("--seed", type=int, default=20261204)
    args = parser.parse_args()
    archive_roots = evidence_log_roots(DATA_ROOT)
    cohorts = {
        "saved": (unique_cases(archive_roots), 20_000),
        "shuffled": (list(shuffled_deals(args.random_count, args.seed)), 3000),
    }
    exe = DEFAULT_EXE.resolve(strict=True)
    stats = {}
    with args.output.open("x", encoding="utf-8") as stream:
        for cohort, (cases, base_budget) in cohorts.items():
            rows = []
            print(f"{cohort}: {len(cases)} cases", flush=True)
            for index, case in enumerate(cases):
                base = run_one(exe, case, BASE_MODE, 0, base_budget, 50, 0)
                assert base["status"] in ("solved", "no_solution", "timeout", "memory_limit"), base
                alternates = {}
                if base["status"] == "solved":
                    order = BUDGETS_MS if index % 2 == 0 else BUDGETS_MS[::-1]
                    for budget in order:
                        result = run_one(exe, case, ALT_MODE, 0, budget, 50, 0)
                        assert result["status"] in ("solved", "timeout", "memory_limit"), result
                        saving = max(0, base["moves"] - result["moves"]) if result["status"] == "solved" else 0
                        alternates[str(budget)] = dict(result, saved_moves=saving)
                row = {"cohort": cohort, "base": base, "alternates": alternates}
                if cohort == "shuffled":
                    row["board"] = case.board
                rows.append(row)
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                stream.flush()
                if (index + 1) % 25 == 0 or index + 1 == len(cases):
                    print(f"{cohort}: {index + 1}/{len(cases)}", flush=True)
            stats[cohort] = summarize(rows)
    args.output.with_suffix(".summary.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
