# Game Solvers

[简体中文](README.md) · **English**

Some games call for search, others for a mathematical model. This repository brings together four independent solvers and documents how they recognize game states, find solutions, and, where supported, replay and verify them.

## Projects

| Project | What it does | Tools |
| --- | --- | --- |
| **[SHENZHEN I/O Solitaire Solver](shenzhenIO/README.en.md)** | Recognizes a Windows game board, finds a winning route, and runs a separate phase to prove the minimum number of manual moves. Includes automatic replay, a local dashboard, and Lean 4 proofs for key search rules. | Python, C++17, CMake, Lean 4 |
| **[Hexologic Solver](hexologicSolver/README.en.md)** | Reads a puzzle screenshot, encodes the rules as integer linear constraints, and renders a solution. It does not interact with the game. | Python, OpenCV, CVXPY, HiGHS |
| **[Minesweeper Solver](superMinesweeper/README.en.md)** | Automates the classic Windows XP game. The vision solver uses deductions and probabilities; the separate memory-based variant reads mine locations. A separate patch supports boards up to 62 × 62. | Python, Win32 |
| **[Tametsi](tametsi/README.md)** | Combines puzzle geometry with live screenshots to find all forced moves. Supports single steps and automatic play with F9. | Python, SciPy / HiGHS, PySide6, Win32 |

## Quick start

Use each project directory unless the instructions specify the repository root. See the linked README for prerequisites and setup.

- **SHENZHEN I/O:** [Build the solver DLL](shenzhenIO/README.en.md#requirements-and-build), open the in-game solitaire screen, then run `python gui.py`. Use F9 to start or stop.
- **Hexologic:** Install the dependencies, then run `python hexologic.py games/h81.png` to recognize and solve a sample screenshot.
- **Minesweeper:** Supply your own compatible `winmine.exe`. Run `python cv_autosweeper/cv_autosweeper.py --launch winmine_patch/winmine.exe --games 3` for three vision-based games, or see the [Minesweeper README](superMinesweeper/README.en.md) for the single-game memory variant.
- **Tametsi** From the repository root, run `python -m pip install -r tametsi/requirements.txt`. Follow the [setup guide](tametsi/README.md) for layouts and glyph templates, then run `python -m tametsi.gui`.

## Search, proofs, and performance

The [SHENZHEN I/O Lean 4 model](shenzhenIO/lean/ShenzhenRules.lean) contains 21 game modules with no `sorry`, `admit`, or custom axioms. It covers confluence of automatic reductions, symmetry pruning, deadlock-ring lower bounds (including dragon-only cycles), zero-buffer deadlock certificates, and a sufficient condition for graph-search-safe partial-order reduction. These are results about the formal model, not an end-to-end verification of the C++ implementation. See the [paper](shenzhenIO/docs/tex/main.pdf) and [complexity proofs](shenzhenIO/docs/generalized_complexity.md).

In the [1,434-deal paired benchmark](shenzhenIO/archives/experiments/20261209-205500-final-math-perf/README.md), the native solver proved a shortest route for 1,385 deals and reported 49 unsolvable, with no timeouts in that run. Median internal solve time across all deals was **30.83 ms**; total internal solve time was **164.80 s**, versus **175.8 s** batch wall time. It proved 1,379 of the 1,385 solvable deals optimal within two seconds. This is a comparison against earlier versions of this solver on the same historical deals, not a benchmark against other projects.

The complexity results concern generalized games, not the fixed-size boards above:

| Game | Generalized problem |
| --- | --- |
| SHENZHEN I/O | `OPT` and `Promise-OPT` are NP-hard; unary-budget `PLANLEN` is NP-complete. `PLANEX` is NP-hard and in PSPACE; membership in NP is not established. |
| Hexologic | Feasibility is NP-complete; finding a solution is NP-hard. The solver uses integer linear programming. |
| Minesweeper | Consistency is NP-complete; inferring whether a cell is safe is co-NP-complete; exact probability computation is #P-complete. The memory-based variant works from information unavailable to a player. |
| Tametsi | With arbitrary clue scopes, consistency is NP-complete. Deciding whether a given tile is forced safe or forced mined is co-NP-complete in either case. |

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

## Platforms and repository layout

| Directory | Platform and requirements |
| --- | --- |
| [`shenzhenIO/`](shenzhenIO/README.en.md) | Windows; Python 3.12, CMake 3.21+, C++17, PySide6, OpenCV, mss, and pywin32. Lean 4.36.0 is optional for checking the proofs. |
| [`hexologicSolver/`](hexologicSolver/README.en.md) | Cross-platform; Python 3.12, NumPy, OpenCV, Pillow, and CVXPY. HiGHS via `highspy` is recommended. |
| [`superMinesweeper/`](superMinesweeper/README.en.md) | Windows; Python 3 and NumPy for the vision solver. The patching tools use Capstone and pefile. |
| [`tametsi/`](tametsi/README.md) | Windows, Python 3.10+, NumPy, SciPy, Pillow, mss, PySide6 and a local Tametsi installation. |
| `docs/images/` | Screenshots and figures used in these READMEs. |

The repository does not bundle commercial games or system binaries. For Minesweeper, see the [patch notes (Chinese)](superMinesweeper/winmine_patch/反汇编与补丁注意事项.md) for the expected executable and MD5 checksum. Sample screenshots are for recognition and regression testing; generated outputs, build artifacts, and local data are ignored by Git.
