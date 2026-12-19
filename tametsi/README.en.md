# Tametsi Solver

[简体中文](README.md) · **English** · [All projects](../README.en.md)

A Windows desktop assistant for Tametsi. It combines tile geometry with visible clues to find safe reveals and mines. Preview the reasoning, execute one move, or use F9 to play through the main campaign and Extra levels.

## Getting started

Install Tametsi locally and use Python 3.10 or later. Run these commands from the repository root.

```powershell
python -m pip install -r tametsi/requirements.txt
python -m tametsi.gui
```

1. Open a puzzle in the game. In the assistant, select **连接窗口** (Connect). On a fresh checkout, rebuild the main layouts with **从游戏重建主线布局**. Extra layouts come from the game's puzzle files.
2. Prepare digit templates using the [live recognition guide](live/README.md) (Chinese). Run `python -m tametsi.live learn --help` for the available options. Use a clean opening screenshot and the matching puzzle.
3. Select the current level, click **绑定关卡** (Bind), then **预览计划** (Preview). Check the board and counters. Green outlines indicate safe reveals and red outlines indicate mines. Select **执行一步** to execute one move.
4. Press **F9** to start or stop continuous play. Keep the game in the foreground. After level 100 the assistant enters the first Extra level. When starting in Extra, enter the current row and column, both counted from 1. The assistant traverses the 10 × 6 menu row by row and stops after the last level. Menu clicks assume a 1024 × 768 game canvas.

![Solver preview for Solomon's Knot](docs/tex/figures/software.png)

## How it works

The [English paper](docs/tex/main.pdf) follows a move on level 100 from the tile adjacency list to a proof of safety. The solver propagates exact counts, then uses integer programming to find which remaining tiles have the same value in every feasible layout. It can stop with unresolved tiles when the current clues do not force another move.

Run `python -m tametsi.docs.tex.verify` from the repository root for a self-contained ten-tile example. The [paper sources and reproduction guide](docs/tex/README.md) also cover the screenshot and offline replay checks.

## Modules

The detailed module guides are in Chinese.

- [GUI](gui/README.md) covers controls, reasoning highlights and history.
- [Live adapter](live/README.md) covers window capture, calibration, recognition and click verification.
- [Geometry](pos_det/README.md) explains layout parsing, adjacency and independent rendering.
- [Solver](solver/README.md) documents the observation model, deduction and offline replay.
- [Development notes](docs/README.md) collect roadmaps, validation records and archived prompts.

Local screenshots, templates, calibrations, layout caches and replay data stay in the modules' `.local-data/` or `output/` directories. The optional reference checkout in `cmp/` is also excluded from Git.
