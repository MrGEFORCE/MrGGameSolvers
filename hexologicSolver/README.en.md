# Hexologic Solver

[简体中文](README.md) · **English** · [All projects](../README.en.md)

Give the solver a Hexologic screenshot. It detects cells, colored links, fixed dots, comparison signs, and target numbers, then uses CVXPY to solve the resulting integer linear constraints. It can save an annotated screenshot, a rendered solution, and the recognition results as JSON.

## Features

| Stage | What it does |
| --- | --- |
| Cell detection | Uses connected components to estimate hex centers and spacing, for both pointy-top and flat-top grids. |
| Linked cells | Cells with the same outline color must take the same value, so they share one variable. |
| Fixed cells | Counts white dots and uses that value as a constant. |
| Comparisons | Handles `=`, `<`, `>` and rotated `V` / `∧` symbols between consecutive cell segments on a line. |
| Target labels | Uses template-based OCR, including multi-digit numbers. |
| Optimization | Tries the available backends in this order: HiGHS, MOSEK, ECOS_BB. |

## Setup and usage

Use Python 3.12. Run these commands from `hexologicSolver/`:

```powershell
python -m pip install -r requirements.txt
```

Install `highspy` to use the recommended open-source HiGHS mixed-integer solver with CVXPY. A licensed MOSEK installation is also supported.

```powershell
python hexologic.py games/h81.png
python hexologic.py games/h81.png --json out/h81.json --overlay out/h81_solved.png
python hexologic.py games/h81.png --annotate
python hexologic.py games/h81.png --no-solve
```

- `--annotate` saves the recognition overlay to `out/<image-name>_annotated.png` next to the input image by default.
- `--overlay` renders the solution; if no destination is supplied, it uses the input image's `out/` directory.
- `--no-solve` stops after recognition and constraint generation.
- `--objective zero|sum` chooses the objective when several solutions are possible. The default checks feasibility only.

## Files

| Path | Purpose |
| --- | --- |
| [`hexologic.py`](hexologic.py) | Recognition entry point `extract(path)`, constraint generation, and rendering. |
| [`solver.py`](solver.py) | CVXPY integer linear programming model. |
| [`digit_templates.npz`](digit_templates.npz) | OCR templates. |
| [Recognition notes (Chinese)](识别.md) | Recognition pipeline and implementation details. |
| `games/` | 28 game screenshots used for recognition and regression tests. |

Generated recognition and solution files go in `out/`, which Git ignores.
