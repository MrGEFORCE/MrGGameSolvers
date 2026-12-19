# SHENZHEN I/O Solitaire Solver

[简体中文](README.md) · **English** · [All projects](../README.en.md)

A Windows assistant for the solitaire minigame in SHENZHEN I/O. It recognizes the board, searches for a winning route with a layered C++ A* engine, then runs a separate phase to prove the minimum number of manual moves. The assistant can replay and verify the route in the game. You can also check solvability without clicking, run offline benchmarks, or browse past results in the local dashboard.

The [Lean 4.36.0 model](lean/ShenzhenRules.lean) checks key lower bounds and pruning rules across 25 game modules with no `sorry`, `admit`, or custom axioms. See the [solver notes](docs/solver.md), [benchmarking protocol](docs/benchmarking.md), [experiment history](docs/experiments.md), [archive index](archives/README.md), and [paper (PDF)](docs/tex/main.pdf). Many of the supporting docs are in Chinese.

## Requirements and build

Run these commands from `shenzhenIO/`. The tested setup is Windows x64, CPython 3.12, CMake 4.2, Ninja, and MinGW-w64 GCC 13.1. The minimum is CMake 3.21 and a C++17 toolchain. Put `python`, `cmake`, `ninja`, and `g++` on PATH, or pass the full path to your MinGW compiler.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
New-Item -ItemType Directory -Force .local-data | Out-Null

cmake -S cppSolver -B cppSolver/build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++
cmake --build cppSolver/build --target shenzhen_solver cppSolver parallel_bench
python -m unittest discover
```

If PowerShell blocks activation, invoke `.\.venv\Scripts\python.exe` directly. The dashboard and offline Python tools use the standard library; native solving requires the corresponding DLL or EXE. The full test suite needs the recognition dependencies and a built DLL.

The default build uses the CPU. For optional GPU acceleration, see the [hybrid engine design](docs/hybrid_solver_design.md) and [tuning guide](docs/hybrid_solver_v2_tuning.md) in Chinese. When the CUDA companion library and a compatible GPU are available, the GUI selects hybrid mode with the high-performance preset. A memory-saving preset is also available.

## Run the tools

Run these commands from the same directory. Output paths are examples.

| Tool | Command and behavior |
| --- | --- |
| Desktop GUI | `python gui.py`. The default DLL is `cppSolver/build/shenzhen_solver.dll`; override it with `--dll PATH`. Keep the solitaire screen in the foreground and use Start or F9. The default is endless play; a fixed number of deals is also supported. The solvability-only option stops before the first game action. |
| Native text solver | `.\cppSolver\build\cppSolver.exe cppSolver\input.txt .local-data\solver-output.txt`. Takes a board in text format. The first output line is `FOUND <moves>` or `NO_SOLUTION`; for a solution, each remaining line describes one move. This entry point calls the C ABI with a zero timeout value. |
| Recognition and replay CLI | `python autoplay.py --solver cppSolver/build/cppSolver.exe`. Reads the foreground board and prints the board and route. Add `--play` to interact with the game, and use `--limit 100` to cap the number of verified actions. Use the GUI to play consecutive deals. |
| Live dashboard | Double-click `open_dashboard.pyw` or run `python open_dashboard.pyw`. It starts or reuses the service at `http://127.0.0.1:8766/` and opens a browser. With the service running, you can also open `dashboard/report.html`. Opening or refreshing the page rereads SQLite. |
| Dashboard server or export | `python -m dashboard --port 8766` starts the server; `--db PATH` selects a different database. `python -m dashboard --output dashboard/snapshot.html` exports an offline snapshot. Run the GUI once to create the history database if the data directory is empty. |
| Benchmark inventory and replay | `python -m cppSolver.benchmarks.backtest_history replay --inventory-only` scans SQLite, current logs, and archived evidence. Replace `--inventory-only` with `--output .local-data/backtest-output` to run the current DLL and save per-deal results. The output directory must not already contain `replay.jsonl`. |
| Compare search strategies | `python bench_parallel.py --modes compact-adaptive --limit 20 --repeats 1 --output .local-data/bench-output`. By default reads local `logs/`; override with `--logs`, or tune `--switch-ms`, `--cores`, and `--memory-mib`. |
| Overnight shortest-route research | `python run_route_research.py`. Reads deals from SQLite, shares a ten-minute budget per deal between finding the first route and proving it shortest, and caps memory at one quarter of physical RAM. Progress and ETA update per deal, with results in SQLite and JSONL. |

Live recognition and replay require the game window in the foreground. The recognition layout currently expects an actual **1368 × 795 pixel** window capture and reports the detected width and height on mismatch. Offline commands take text boards or database inputs instead.

### Replay timing

```powershell
python gui.py --min-release-gap-ms 280
python gui.py --min-release-gap-ms 280 --confirm-stable-ms 40
```

- `--min-release-gap-ms` is the minimum time from releasing the mouse to the next press. Time spent capturing and recognizing the board counts toward the gap.
- `--confirm-stable-ms` sets the delay before recapturing a board that matches the prediction. With `0`, the first exact match usually suffices. After collecting dragons, if the first frame matches and the game continues, the assistant waits at least **100 ms** and captures again. The log records that wait as `collect_recheck_ms`.

Both options take nonnegative integers in milliseconds; defaults are `260` and `0` respectively. Restart to apply new values. Both the GUI and the replay CLI support them. The GUI logs settings in `session_start.replay_timing` and measurements in `step_verified.timing.release_to_press_ms`.

### Shortest-route research

Build `parallel_bench` first. Solver versions are recorded as the EXE's SHA-256 hash.

```powershell
python -m cppSolver.benchmarks.route_research status
python -m cppSolver.benchmarks.route_research sync
python run_route_research.py --limit 5
python run_route_research.py --hours 8
python -m cppSolver.benchmarks.route_research rank --output .local-data/ranks.jsonl
python -m cppSolver.benchmarks.backtest_history space --replay .local-data/backtest-output/replay.jsonl --output .local-data/deep-samples --seconds 60
```

- `status` lists synchronized samples; `sync` imports deals from the history database and logs.
- The overnight runner synchronizes `deals` by default and works through pending entries in `route_boards`. Use `--database PATH` to select a database or `--root DATA_DIR` to import both database and logs from a data directory. A rerun with the same solver version and budget resumes outstanding cases. ETA uses per-deal wall times from the current batch and prior matching runs.
- Use `--case HASH_PREFIX` to select a deal, `--recompute` to rerun the current version, or increase `--seconds` to retry deals not exhausted under the previous budget.
- `rank` replays proven routes and exports legal candidates, heuristic scores, and ranks for both phases. `space` picks difficult deals from a standard replay and records proof status and improvements over time.
- Import existing DLL replay results with `python -m cppSolver.benchmarks.route_research seed-replay .local-data/backtest-output/replay.jsonl`. It reads the DLL version from `run.json` in the same directory. To reproduce the earlier fixed-seed comparison, run `python -m cppSolver.benchmarks.bench_short_paths --output .local-data/short-paths.jsonl`.

## Formal results and complexity

The formal model covers confluence of automatic reductions, symmetry pruning, a consistent lower bound based on packing column-disjoint deadlock rings, closed-barrier certificates for zero-buffer deadlocks, B1 optimality dominance, and a sufficient condition for graph-search-safe partial-order reduction. These theorems do not claim end-to-end verification of the native solver. To check the Lean project, run `lake build` from `lean/` with the repository's Lean toolchain.

The [generalized complexity proofs](docs/generalized_complexity.md) show that deciding solvability (`PLANEX`) and finding a shortest route (`OPT`) are NP-hard, including for full-deck, equal-height fresh deals with all three free cells empty. Finding a shortest route remains NP-hard even when the input is promised solvable (`Promise-OPT`). The move-budget decision problem (`PLANLEN`) is NP-complete when the budget is in unary. General `PLANEX` is in PSPACE; membership in NP is not established.

## Layout and data

| Path | Purpose |
| --- | --- |
| [`cv/`](cv/) | Windows capture and mouse input, template recognition, and board transition and settling models. Keep `assets/ref.png` and `assets/tiles/` with the application. |
| [`gui_app/`](gui_app/) | PySide6 GUI, F9 control, fixed-count and endless play, solvability-only checks, replay retries, and starting new deals. |
| [`cppSolver/`](cppSolver/) | Native game rules, search, C ABI, ctypes bindings, text solver, and benchmarks. Rebuild the DLL, EXE, and benchmark tools under `build/` as needed. |
| [`storage/`](storage/) | Play statistics (`timing_history.py`), deal corpus and versioned routes (`route_history.py`), and logs and failure evidence (`run_log.py`). |
| [`dashboard/`](dashboard/) | Read-only local HTTP dashboard. Restart its server after updating the Python code. |
| [`tests/`](tests/) | Replay, foundation detection, statistics, and route-storage regression tests. |
| [`lean/`](lean/ShenzhenRules.lean) | Lean source and machine-checked statements. |
| [`docs/`](docs/solver.md) | Algorithms, benchmark protocol, [research notes](docs/math_research.md), [proof status](docs/lean_tasks.md), and [roadmap](docs/roadmap.md). |
| `.local-data/` | Local `stats.sqlite3`, logs, raw experiments, old records, and backups. Ignored by Git. |
| [`archives/`](archives/README.md) | Public experiment reports, supporting scripts, and test-image index. |

Each checkout uses its own `.local-data/` by default. Set `SHENZHEN_DATA_DIR` to an absolute path outside the repository to share data between checkouts or keep it in a separate location. Keep raw results local, including when setting `--output`. Version only the reviewed reports and sources needed to reproduce experiments.

## Moving a checkout

1. Stop the GUI, research runner, and dashboard. Move or back up `.local-data/` privately, or keep it in place via `SHENZHEN_DATA_DIR`. Keep `cv/assets/` with the source. Use SQLite's `Connection.backup()` for a consistent copy of a database that is still open.
2. Choose an ASCII-only path. Spaces were tested successfully, but the current OpenCV loading path can fail to read `ref.png` from directories with Chinese names.
3. Recreate the virtual environment and regenerate `cppSolver/build/`. CMake's cache contains absolute source and compiler paths.
4. Git transfers tracked files, not local history data. When publishing a separate repository, review the commit history: adding ignore rules does not remove screenshots from past commits.
5. Run `python -m unittest discover`, the benchmark inventory, and a dashboard export. Confirm the inventory finds your existing deals, then try the GUI's solvability-only mode with the game in the foreground.
