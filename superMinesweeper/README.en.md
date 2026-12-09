# Windows XP Minesweeper Automation

[简体中文](README.md) · **English** · [All projects](../README.en.md)

Two independent Windows tools for playing the classic `winmine.exe`, plus a separate large-board patch. Neither tool needs the game window in the foreground or moves your physical mouse.

| Directory | Approach | Dependencies |
| --- | --- | --- |
| [`cv_autosweeper/`](cv_autosweeper/) | Recognizes the board from screenshots; uses deductions and probability. | NumPy |
| [`memory_autosweeper/`](memory_autosweeper/) | Reads mine locations from the local game process. | Python standard library (`ctypes`) |
| [`winmine_patch/`](winmine_patch/) | An in-place binary patch raises the maximum board size from 30 × 24 to 62 × 62. | Capstone, pefile |
| [`ref/`](ref/) | Original scripts retained for comparison. | NumPy, pywin32, Pillow |

Run the examples from `superMinesweeper/`. Install the optional dependencies with:

```powershell
python -m pip install -r requirements.txt
```

## Vision-based solver

The solver captures the window's client area with `PrintWindow` and classifies each 16 × 16 tile by its color histogram. It applies single-cell and subset rules, accounts for the remaining mine count, and enumerates candidate assignments in connected frontier components. When no move is certain, it picks the cell with the lowest estimated risk. Use `--no-guess` to disable guessing.

```powershell
python cv_autosweeper/cv_autosweeper.py --dry-run
python cv_autosweeper/cv_autosweeper.py --launch winmine_patch/winmine.exe --games 3
python cv_autosweeper/cv_autosweeper.py --no-guess
```

See the [algorithm notes (Chinese)](cv_autosweeper/算法文档.md).

## Memory-based automation

The memory variant reads the board dimensions, mine count, and tile data from the game process. Mine locations are available at the start, so it can open only safe cells without recognizing the screen. It plays one game per run. The separate `easter_egg_win.py` script is a novelty that sets the current board to a win.

```powershell
python memory_autosweeper/memory_autosweeper.py --dry-run
python memory_autosweeper/memory_autosweeper.py --launch winmine_patch/winmine.exe
python memory_autosweeper/memory_autosweeper.py --launch winmine_patch/winmine_bigbrd.exe
```

## Large-board patch

The repository does not include Microsoft's `winmine.exe`. Obtain your own copy and compare its MD5 checksum with the value in the [patch notes (Chinese)](winmine_patch/反汇编与补丁注意事项.md). The patch tool refuses an unrecognized executable. The patch preserves instruction lengths and needs no relocation.

```powershell
python winmine_patch/patch_winmine_bigboard.py
python winmine_patch/verify_runtime.py
```

The first command generates `winmine_bigbrd.exe`. The second checks the board dimensions, mine count, and flood-fill behavior at runtime.
