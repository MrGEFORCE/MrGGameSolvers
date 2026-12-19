# Game Solvers

[简体中文](README.md) · **English**

Some games call for search, others for a mathematical model. This repository brings together four independent solvers and documents how they recognize game states, find solutions, and, where supported, replay and verify them.

## Projects

| Project | What it does | Tools |
| --- | --- | --- |
| **[SHENZHEN I/O Solitaire Solver](shenzhenIO/README.en.md)** | Recognizes a Windows game board, finds a winning route, and runs a separate phase to prove the minimum number of manual moves. Includes automatic replay, a local dashboard, and Lean 4 proofs for key search rules. | Python, C++17, CMake, optional CUDA, Lean 4 |
| **[Hexologic Solver](hexologicSolver/README.en.md)** | Reads a puzzle screenshot, encodes the rules as integer linear constraints, and renders a solution. It does not interact with the game. | Python, OpenCV, CVXPY, HiGHS |
| **[Minesweeper Solver](superMinesweeper/README.en.md)** | Automates the classic Windows XP game. The vision solver uses deductions and probabilities; the separate memory-based variant reads mine locations. A separate patch supports boards up to 62 × 62. | Python, Win32 |
| **[Tametsi](tametsi/README.en.md)** | Combines puzzle geometry with live screenshots to find all forced moves. Supports single steps and F9 playback through the main campaign and all 60 Extra levels. | Python, SciPy / HiGHS, PySide6, Win32 |

## Quick start

Use each project directory unless the instructions specify the repository root. See the linked README for prerequisites and setup.

- **SHENZHEN I/O:** [Build the solver DLL](shenzhenIO/README.en.md#requirements-and-build), open the in-game solitaire screen, then run `python gui.py`. Use F9 to start or stop.
- **Hexologic:** Install the dependencies, then run `python hexologic.py games/h81.png` to recognize and solve a sample screenshot.
- **Minesweeper:** Supply your own compatible `winmine.exe`. Run `python cv_autosweeper/cv_autosweeper.py --launch winmine_patch/winmine.exe --games 3` for three vision-based games, or see the [Minesweeper README](superMinesweeper/README.en.md) for the single-game memory variant.
- For **Tametsi**, start at the repository root and run `python -m pip install -r tametsi/requirements.txt`. Follow the [setup guide](tametsi/README.en.md) for layouts and glyph templates, then run `python -m tametsi.gui`.

## Search, proofs, and performance

The [SHENZHEN I/O Lean 4 model](shenzhenIO/lean/ShenzhenRules.lean) contains 25 game modules with no `sorry`, `admit`, or custom axioms. It covers confluence of automatic reductions, symmetry pruning, deadlock-ring lower bounds (including dragon-only cycles), zero-buffer deadlock certificates, and a sufficient condition for graph-search-safe partial-order reduction. These are results about the formal model, not an end-to-end verification of the C++ implementation. See the [paper](shenzhenIO/docs/tex/main.pdf) and [complexity proofs](shenzhenIO/docs/generalized_complexity.md).

In the [1,434-deal paired benchmark](shenzhenIO/archives/experiments/20261209-205500-final-math-perf/README.md), the native solver proved a shortest route for 1,385 deals and reported 49 unsolvable, with no timeouts in that run. Median internal solve time across all deals was **30.83 ms**; total internal solve time was **164.80 s**, versus **175.8 s** batch wall time. It proved 1,379 of the 1,385 solvable deals optimal within two seconds. This is a comparison against earlier versions of this solver on the same historical deals, not a benchmark against other projects.

The [random-deal study](shenzhenIO/archives/experiments/20261210-225000-deal-randomness-and-census/README.md) tested 5,601 recorded openings and found 98.779% of 100,000 uniformly sampled deals solvable. Among solvable cases in the 10,000-deal shortest-route study, the mean optimum was 21.80 moves.

With a 60-second budget, the [CPU/CUDA experiment](shenzhenIO/archives/experiments/20261212-020552-hybrid-cuda-v2-tuning/README.md) measured a 2.13× speedup across the 1,434 historical deals and 5.87× on the 30 hardest deals. See the [breakdown by difficulty](shenzhenIO/archives/experiments/20261212-104350-single-cuda-stratified/README.md) for a separate comparison.

## Complexity of generalized games

The following classifications describe worst-case behavior as input size grows. Individual game levels have fixed dimensions and constraints.

| Game | Generalized problem |
| --- | --- |
| SHENZHEN I/O | `OPT` and `Promise-OPT` are NP-hard; unary-budget `PLANLEN` is NP-complete. `PLANEX` is NP-hard and in PSPACE; membership in NP is not established. |
| Hexologic | Feasibility is NP-complete; finding a solution is NP-hard. The solver uses integer linear programming. |
| Minesweeper | Consistency is NP-complete; inferring whether a cell is safe is co-NP-complete; exact probability computation is #P-complete. The memory-based variant works from information unavailable to a player. |
| Tametsi | With arbitrary clue scopes, consistency is NP-complete. Deciding whether a given tile is forced safe or forced mined is co-NP-complete in either case. |

### How far can one Tametsi observation take us?

The [Tametsi paper](tametsi/docs/tex/main.pdf) traces a forced reveal on level 100. Neighborhoods, lines, color groups and the whole board all give equations of the form $\sum_{i \in S} x_i = b$, where $x_i=1$ denotes a mine. A move is forced when its value is the same in every feasible layout.

The [Tametsi solver](tametsi/solver/deduction.py) propagates constraints to a fixed point. For $k$ remaining constrained tiles, it finds a feasible assignment and searches for alternatives that disagree on as many undecided tiles as possible. Each alternative shows that at least one more tile can take either value. One complete `solve_round` uses at most $k+1$ integer programming calls. Each call can still take exponential time. New clues and pre-click checks can trigger further solves.

The classification assumes arbitrary subsets of tiles. Each [exact cover by 3-sets](https://people.cs.umass.edu/~miklau/assets/pubs/markets/Li14Theory_TODS.pdf#page=17) instance gives one binary variable per set and one sum-to-one constraint per element. Adding a shared binary variable $z$ to each sum guarantees feasibility. Then $z$ is forced to 1 exactly when no exact cover exists. Adding $y+z=1$ gives the corresponding forced-safe test. A single counterexample assignment refutes either claim. The argument leaves the complexity of restricted in-game geometries open.

<img src="docs/images/complexity_landscape.png" width="760" alt="Complexity landscape across the original three projects">

## Screenshots

### SHENZHEN I/O
<img src="docs/images/shenzhenSolver.png" width="560" alt="SHENZHEN I/O solver GUI beside the game">
<img src="docs/images/shenzhenDashboard.png" width="680" alt="Local SHENZHEN I/O dashboard">

### Hexologic
<img src="docs/images/hexologic.png" width="680" alt="Rendered Hexologic solution">

### Minesweeper
<img src="docs/images/minesweeper.png" width="420" alt="A 62 × 62 Minesweeper board">

### Tametsi

<img src="tametsi/docs/tex/figures/software.png" width="760" alt="Tametsi level 100 with safe reveals, mines and supporting clues">

## Automation

| Project | Input and execution | Continuous play |
| --- | --- | --- |
| SHENZHEN I/O | Recognize the foreground window, replay a route and verify each move | F9 toggles endless play or a fixed number of deals |
| Hexologic | Read a screenshot and render the solution | One screenshot per run |
| Minesweeper | Use vision or read memory, then click in the background | Vision supports `--games N` and defaults to one game. The memory variant plays one game. |
| Tametsi | Read layout files and the game window, then preview or execute moves | F9 advances through level 100, then across the Extra menu row by row |

## Platforms and repository layout

| Directory | Platform and requirements |
| --- | --- |
| [`shenzhenIO/`](shenzhenIO/README.en.md) | Windows; Python 3.12, CMake 3.21+, C++17, PySide6, OpenCV, mss, and pywin32. Optional CUDA acceleration and Lean 4.36.0 proof checking. |
| [`hexologicSolver/`](hexologicSolver/README.en.md) | Cross-platform; Python 3.12, NumPy, OpenCV, Pillow, and CVXPY. HiGHS via `highspy` is recommended. |
| [`superMinesweeper/`](superMinesweeper/README.en.md) | Windows; Python 3 and NumPy for the vision solver. The patching tools use Capstone and pefile. |
| [`tametsi/`](tametsi/README.en.md) | Windows, Python 3.10+, NumPy, SciPy, Pillow, mss, PySide6 and a local Tametsi installation. |
| `docs/images/` | Screenshots and figures used in these READMEs. |

The repository does not bundle commercial games or system binaries. For Minesweeper, see the [patch notes (Chinese)](superMinesweeper/winmine_patch/反汇编与补丁注意事项.md) for the expected executable and MD5 checksum. Sample screenshots are for recognition and regression testing; generated outputs, build artifacts, and local data are ignored by Git.
