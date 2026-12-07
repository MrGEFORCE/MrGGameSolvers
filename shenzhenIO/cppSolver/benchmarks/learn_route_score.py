"""Fit and benchmark short-route ordering on separate subsets of one certified batch."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from statistics import median
import subprocess
import time

from .backtest_history import BENCHMARK, read_jsonl, write_line
from storage.data_paths import HISTORY_PATH


FEATURES = (
    "tableau_cards", "occupied_cells", "locked_cells", "exposed_dragons", "ready_dragons",
    "exposed_global_min", "buried_global_min", "global_min_blockers", "top_run_links",
    "relocations", "empty_columns", "tableau_runs", "suit_min_blockers", "exposed_suit_min", "dragon_pairs",
)
LEGACY = (2, 3, -20, -3, -2, -15, 5, 4, -2, 4, 0, 0, 0, 0, 0)
CURRENT = (1, 8, -14, 0, -9, -3, -1, 3, -1, 5, 0, 3, 1, -1, -1)
PROGRESS_FEATURES = (
    "foundation_total", "foundation_spread", "advanced_suit_blockers", "following_rank_blockers",
    "occupied_locked", "no_buffer", "run_progress", "dragon_progress",
)
GATE_FEATURES = ("gate_runs", "waiting_above_gate", "gate_runs_delta", "gate_wait_pressure")
PROGRESS_DIVISOR = 8


def load_cases(batch, database):
    reference = {row["case_id"]: row for row in read_jsonl(batch) if row["status"] == "optimal"}
    if not reference:
        raise ValueError("The batch contains no certified routes.")
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        boards = dict(db.execute("SELECT case_id, opening_board FROM route_boards"))
    cases = defaultdict(list)
    for case_id, row in sorted(reference.items()):
        bucket = int(case_id[:8], 16) % 5
        split = {0: "holdout", 1: "tune"}.get(bucket, "train")
        cases[split].append({**row, "board": boards[case_id]})
    return cases


def native(benchmark, mode, data, timeout_ms, cores=0):
    command = [str(benchmark.resolve()), mode, str(cores), str(timeout_ms), "default"]
    done = subprocess.run(command, input=data, encoding="utf-8", capture_output=True,
                          timeout=timeout_ms / 1000 + 10)
    if done.returncode:
        raise RuntimeError(f"{mode}: {done.stderr.strip()}")
    return json.loads(done.stdout)


def replay(cases, benchmark, output, mode="route-features"):
    with output.open("x", encoding="utf-8") as file:
        for index, case in enumerate(cases, 1):
            data = case["board"] + "\n".join(case["path"]) + "\n"
            steps = native(benchmark, mode, data, 1000, cores=1)["steps"]
            if [step["chosen"] for step in steps] != case["path"]:
                raise ValueError(f"Replay changed route {case['case_id']}")
            write_line(file, {"case_id": case["case_id"], "steps": steps})
            if index % 100 == 0:
                print(f"Replayed {index}/{len(cases)}", flush=True)


def fit_weights(replayed, dynamic=False):
    # Imports are only needed to fit a model. Running benchmark comparisons needs the stdlib.
    import numpy as np
    from scipy.optimize import minimize

    deltas, lengths, offsets = [], [], []
    for row in replayed:
        for step in row["steps"]:
            actions = step["candidates"]
            if len(actions) <= 1:
                continue
            chosen = next(action for action in actions if action["move"] == step["chosen"])
            field = "progress" if dynamic else "features"
            deltas.extend(np.asarray([action[field] for action in actions]) - chosen[field])
            if dynamic:
                offsets.extend((np.asarray([action["features"] for action in actions]) - chosen["features"])
                               @ np.asarray(CURRENT) / 8)
            lengths.append(len(actions))
    scale = np.maximum(np.std(deltas, axis=0), 0.1)
    matrix = np.asarray(deltas) / scale
    starts = np.r_[0, np.cumsum(lengths)[:-1]]

    def loss(weights):
        logits = -(matrix @ weights) - offset
        maxima = np.maximum.reduceat(logits, starts)
        terms = np.exp(logits - np.repeat(maxima, lengths))
        totals = np.add.reduceat(terms, starts)
        probability = terms / np.repeat(totals, lengths)
        return (np.mean(np.log(totals) + maxima) + 0.01 * (weights @ weights),
                -(matrix.T @ probability) / len(lengths) + 0.02 * weights)

    offset = np.asarray(offsets) if dynamic else 0
    result = minimize(loss, np.zeros(matrix.shape[1]), jac=True, method="L-BFGS-B")
    if not result.success:
        raise RuntimeError(result.message)
    learned = result.x / scale
    return [float(weight) for weight in learned]


def rank_metrics(replayed, weights, progress_weights=None):
    groups = defaultdict(Counter)
    for row in replayed:
        for step in row["steps"]:
            chosen = step["chosen"]
            actions = step["candidates"]
            if len(actions) <= 1:
                continue
            scores = {action["move"]: sum(x * w for x, w in zip(action["features"], weights))
                      for action in actions}
            if progress_weights is not None:
                for action in actions:
                    delta = sum(x * w for x, w in zip(action["progress"], progress_weights))
                    rounded = (abs(delta) + PROGRESS_DIVISOR // 2) // PROGRESS_DIVISOR
                    scores[action["move"]] += -rounded if delta < 0 else rounded
            better = sum(score < scores[chosen] for score in scores.values())
            equal = sum(score == scores[chosen] for score in scores.values())
            kind = "collect" if chosen.startswith("collect") else chosen.split(" -> ")[1].split()[0][:-1]
            if chosen.startswith("move free") and kind == "col":
                kind = "free-to-column"
            elif kind == "col":
                kind = "stack" if " x" in chosen else "column"
            groups_to_update = ["all", kind]
            if progress_weights is not None:
                advance = sum(step["foundations"])
                groups_to_update.extend((f"dragons_{step['locked']}", f"foundation_{(advance >= 6) + (advance >= 15)}"))
            for key in groups_to_update:
                groups[key].update({"steps": 1, "top": better == 0, "unique_top": better == 0 and equal == 1,
                                    "rank_sum": better + (equal + 1) / 2})
    return groups


def model_candidates(coefficient):
    learned = tuple(round(weight * 24) for weight in coefficient)
    blend = tuple(round((old + new) / 2) for old, new in zip(LEGACY, learned))
    gentle = tuple(round((3 * old + new) / 4) for old, new in zip(LEGACY, learned))
    buffer = list(gentle)
    buffer[FEATURES.index("occupied_cells")] //= 2
    return {"learned": learned, "blend": blend, "gentle": gentle, "buffer": buffer,
            "learned-shallow": tuple(round(weight * 8) for weight in coefficient),
            "blend-shallow": tuple(round(weight / 3) for weight in blend)}


def train(args, splits):
    args.output.mkdir(parents=True, exist_ok=True)
    context_features = GATE_FEATURES if args.gate else PROGRESS_FEATURES if args.dynamic else ()
    mode = "route-gates" if args.gate else "route-progress" if args.dynamic else "route-features"
    records = {}
    for split in ("train", "tune"):
        path = args.output / f"{split}-replay.jsonl"
        if not path.is_file():
            replay(splits[split], args.benchmark, path, mode)
        records[split] = list(read_jsonl(path))
        if {row["case_id"] for row in records[split]} != {case["case_id"] for case in splits[split]}:
            raise ValueError(f"Incomplete or mismatched {split} replay")
        if context_features and any(len(step["candidates"][0].get("progress", ())) != len(context_features)
                                    for row in records[split] for step in row["steps"]):
            raise ValueError(f"Use a separate output directory for {mode}: {path}")
    coefficient = fit_weights(records["train"], bool(context_features))
    if context_features:
        light = [round(weight * 4 * PROGRESS_DIVISOR) for weight in coefficient]
        if args.gate:
            candidates = {
                "replace": (0, 0, 24, 0),
                "waiting": (0, -12, 12, 3),
                "learned": light,
            }
        else:
            candidates = {
                "light": light,
                "full": [round(weight * 8 * PROGRESS_DIVISOR) for weight in coefficient],
                "buffer": (0, 0, 0, 0, 16, 32, 0, 0),
                "foundation-only": (round(coefficient[0] * 8 * PROGRESS_DIVISOR), 0, 0, 0, 0, 0, 0, 0),
                # Favor freeing the following rank while discounting blockers in an ahead suit.
                "cascade": (0, 0, -4, 12, 4, 8, -2, 0),
            }
        ranks = {name: rank_metrics(records["tune"], CURRENT, weights)
                 for name, weights in {"current": [0] * len(context_features), **candidates}.items()}
    else:
        candidates = model_candidates(coefficient)
        ranks = {name: rank_metrics(records["tune"], weights)
                 for name, weights in {"legacy": LEGACY, **candidates}.items()}
    result = {"features": FEATURES, "legacy": LEGACY, "coefficients": coefficient,
              "candidates": candidates, "boards": {name: len(rows) for name, rows in records.items()},
              "benchmark_sha256": sha256(args.benchmark.read_bytes()).hexdigest(),
              "tune_rank": ranks}
    if context_features:
        result.update(progress_features=context_features, progress_divisor=PROGRESS_DIVISOR, current=CURRENT)
    (args.output / "model.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result), flush=True)


def choose_cases(cases, count, max_reference_ms):
    strata = defaultdict(list)
    for case in cases:
        elapsed = case["search_ms"]
        if max_reference_ms is not None and elapsed > max_reference_ms:
            continue
        band = sum(elapsed > edge for edge in (250, 1_000, 4_000, 15_000, 60_000))
        strata[band].append(case)
    # Draw evenly across historical difficulty instead of filling with quick deals.
    selected = []
    while len(selected) < count and any(strata.values()):
        for band in sorted(strata):
            if strata[band] and len(selected) < count:
                selected.append(strata[band].pop(0))
    if len(selected) != count:
        raise ValueError(f"Requested {count} cases but only {len(selected)} were eligible.")
    return selected


def reached_ms(row, target):
    if row["first_status"] != 0 or row["best_steps"] != target:
        return None
    if row["first_steps"] == target:
        return row["first_solution_ms"]
    return next(item["elapsed_ms"] for item in row["improvements"] if item["steps"] == target)


def summarize(rows, baseline_name="legacy"):
    variants = sorted({row["variant"] for row in rows})
    baseline = {row["case_id"]: row for row in rows if row["variant"] == baseline_name}
    for name in variants:
        variant = [row for row in rows if row["variant"] == name]
        reached = [row["optimum_ms"] for row in variant if row["optimum_ms"] is not None]
        matched = [row for row in variant if row["optimum_ms"] is not None
                   and baseline[row["case_id"]]["optimum_ms"] is not None]
        proofs = [row for row in variant if row["refinement_status"] == 0]
        paired_proofs = [row for row in proofs if baseline[row["case_id"]]["refinement_status"] == 0]
        print(json.dumps({
            "variant": name, "boards": len(variant), "reached": len(reached), "proved": len(proofs),
            "median_steps_over_optimum": median(row["best_steps"] - row["target_steps"] for row in variant),
            "total_steps_over_optimum": sum(row["best_steps"] - row["target_steps"] for row in variant),
            "median_reached_ms": median(reached) if reached else None,
            "mean_capped_optimum_ms": sum(row["budget_ms"] if row["optimum_ms"] is None else row["optimum_ms"]
                                         for row in variant) / len(variant),
            "paired_reached": len(matched),
            "paired_reached_ratio_median": median(row["optimum_ms"] / baseline[row["case_id"]]["optimum_ms"]
                                                 for row in matched) if matched else None,
            "paired_proved": len(paired_proofs),
            "paired_proof_ratio_total": (sum(row["search_ms"] for row in paired_proofs)
                                         / sum(baseline[row["case_id"]]["search_ms"] for row in paired_proofs)
                                         if paired_proofs else None),
            "search_seconds": sum(row["search_ms"] for row in variant) / 1_000,
        }), flush=True)


def compare(args, splits):
    cases = choose_cases(splits[args.split], args.limit, args.max_reference_ms)
    model = json.loads(args.model.read_text(encoding="utf-8"))
    if tuple(model["features"]) != FEATURES:
        raise ValueError("The model uses a different route feature layout.")
    weights = model["candidates"]
    context_features = tuple(model.get("progress_features", ()))
    dynamic = bool(context_features)
    if dynamic and (context_features not in (PROGRESS_FEATURES, GATE_FEATURES)
                    or model.get("progress_divisor") != PROGRESS_DIVISOR
                    or tuple(model.get("current", ())) != CURRENT):
        raise ValueError("The model uses a different progress feature layout.")
    baseline = "current" if dynamic else "legacy"
    variants = [baseline, *args.variant]
    valid_variants = set(weights) if dynamic else set(weights) | {"fast-legacy"}
    if len(set(variants)) != len(variants) or set(args.variant) - valid_variants:
        raise ValueError("Specify distinct variants available in this model.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    digest = sha256(args.benchmark.read_bytes()).hexdigest()
    rows = []
    with args.output.open("x", encoding="utf-8") as file:
        for index, case in enumerate(cases):
            offset = index % len(variants)
            for variant in variants[offset:] + variants[:offset]:
                data = case["board"]
                mode = "shortest-route-refinement" if dynamic else "shortest-route-legacy"
                if variant == "fast-legacy":
                    mode = "shortest-route-fast-legacy"
                elif variant != baseline:
                    mode = ("shortest-route-gate" if context_features == GATE_FEATURES
                            else "shortest-route-dynamic" if dynamic else "shortest-route-weights")
                    data += " ".join(map(str, weights[variant])) + "\n"
                start = time.perf_counter()
                result = native(args.benchmark, mode, data, args.timeout_ms, cores=args.cores)
                row = {**result, "case_id": case["case_id"], "variant": variant,
                       "target_steps": case["best_steps"], "optimum_ms": reached_ms(result, case["best_steps"]),
                       "wall_ms": (time.perf_counter() - start) * 1_000, "budget_ms": args.timeout_ms,
                       "benchmark_sha256": digest, "split": args.split}
                if (row["first_status"] != 0 or row["best_steps"] < row["target_steps"]
                        or row["refinement_status"] not in (0, 2, 6)
                        or (row["refinement_status"] == 0 and row["optimum_ms"] is None)):
                    raise ValueError(f"Contradictory result: {row}")
                rows.append(row)
                write_line(file, row)
            if (index + 1) % 10 == 0:
                print(f"Compared {index + 1}/{len(cases)}", flush=True)
    summarize(rows, baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True, help="Certified batch routes.jsonl")
    parser.add_argument("--database", type=Path, default=HISTORY_PATH)
    parser.add_argument("--benchmark", type=Path, default=BENCHMARK)
    commands = parser.add_subparsers(dest="command", required=True)
    fit = commands.add_parser("train")
    fit.add_argument("--output", type=Path, required=True)
    fit_mode = fit.add_mutually_exclusive_group()
    fit_mode.add_argument("--dynamic", action="store_true", help="Fit progress interactions on top of the current score")
    fit_mode.add_argument("--gate", action="store_true", help="Fit automatic-foundation threshold features")
    bench = commands.add_parser("compare")
    bench.add_argument("--model", type=Path, required=True)
    bench.add_argument("--variant", action="append", required=True)
    bench.add_argument("--split", choices=("tune", "holdout"), required=True)
    bench.add_argument("--limit", type=int, required=True)
    bench.add_argument("--timeout-ms", type=int, required=True)
    bench.add_argument("--cores", type=int, default=0, help="0 uses the normal worker count")
    bench.add_argument("--max-reference-ms", type=int)
    bench.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "compare" and (args.limit < 1 or args.timeout_ms < 1 or args.cores < 0):
        parser.error("The case count and timeout must be positive, and cores cannot be negative.")
    splits = load_cases(args.batch, args.database)
    if args.command == "train":
        train(args, splits)
    else:
        compare(args, splits)


if __name__ == "__main__":
    main()
