# 游戏自动求解器

> 有的游戏靠搜索，有的靠建模，有的答案直接写在内存里。

如果一局游戏有唯一解，那它就不该只靠手速。这个仓库把不同游戏的求解器放在一起：从屏幕识别到建立模型，再到搜索、回放和验证，尽量把“怎么把游戏玩明白”的过程完整留下来。

## 不同游戏，不同解法

| 游戏 | 做的事 | 技术栈 |
| --- | --- | --- |
| **[SHENZHEN I/O](shenzhenIO/README.md)** | 从游戏窗口识别纸牌牌面，用 C++ 搜索解，再回到游戏里一步步验证路线；附带 GUI、本地看板和最短路线证明。 | Python · C++ · CMake |
| **[Hexologic](hexologicSolver/README.md)** | 从截图识别六边形谜题，翻译成整数线性约束，交给 HIGHS 求解并渲染答案。 | Python · OpenCV · cvxpy |
| **[扫雷](superMinesweeper/README.md)** | 两条自动路线：CV 版像人一样看图，内存版直接读进程；另有反汇编补丁把棋盘从 30×24 扩到 62×62。 | Python · Win32 · 反汇编 |

几个小细节：

- 深圳 IO 的求解器在首解 10 ms 后才考虑开多线程，GUI 给每局 20 秒总预算。
- 扫雷内存版在第一次点击前就拿到了全部雷位，所以它从不踩雷。
- 62×62 补丁棋盘在压力测试里，一次点击翻开了 3834 个非雷格。

## 先看效果

### SHENZHEN I/O

<img src="docs/images/shenzhenSolver.png" width="560" alt="SHENZHEN I/O 求解器 GUI 与游戏">
<img src="docs/images/shenzhenDashboard.png" width="680" alt="SHENZHEN I/O 本地看板">

### Hexologic

<img src="docs/images/hexologic.png" width="680" alt="Hexologic 求解结果">

### 扫雷

<img src="docs/images/minesweeper.png" width="420" alt="62×62 扫雷棋盘">

## 实现进度

| 项目 | 识别 / 输入 | 求解 | 自动操作 | 连续运行 |
| --- | --- | --- | --- | --- |
| SHENZHEN I/O | 自动识别游戏窗口 | C++ 搜索 | 自动回放并验证 | 支持无尽模式或指定局数，可整天挂着 |
| Hexologic | 读取一张截图 | cvxpy 整数规划 | 不操作游戏 | 单张截图，跑完即止 |
| 扫雷 | 截图识别或读内存 | 规则 + 概率，或直接读雷位 | 后台自动点击 | CV 版可 `--games N` 连打（默认 1 局），内存版单局；没有无尽模式 |

深圳 IO 从识别、计算到操作全部承包；Hexologic 停在给出答案，不碰游戏；扫雷全程自动，但目前只支持固定局数。

## 想自己跑一下

各子项目互相独立，可以单独安装和运行，完整步骤在各自的 README 里。

- **SHENZHEN I/O**：先按 [README](shenzhenIO/README.md) 构建 DLL，再运行 `python gui.py`。
- **Hexologic**：`python hexologic.py games/h81.png`，识别、求解、渲染一条命令完成。
- **扫雷**：内存版 `python memory_autosweeper/memory_autosweeper.py --launch winmine_patch/winmine.exe`；CV 版 `python cv_autosweeper/cv_autosweeper.py --launch winmine_patch/winmine.exe --games 3`。

## 仓库结构

```text
MrGGameSolvers/
├─ docs/images/         # README 截图
├─ shenzhenIO/          # SHENZHEN I/O 纸牌助手（Python + C++/CMake）
├─ hexologicSolver/     # Hexologic 截图识别与整数规划求解（Python）
└─ superMinesweeper/    # XP 扫雷自动化与 winmine 补丁（Python + 反汇编）
```

## 环境

| 项目 | 平台 | 主要依赖 |
| --- | --- | --- |
| ShenzhenIO | Windows | Python 3.12、CMake 3.21+、C++17、PySide6、OpenCV、mss、pywin32 |
| Hexologic | 跨平台 | Python 3.12、numpy、opencv-python、pillow、cvxpy（推荐 highspy） |
| 扫雷 | Windows | Python 3、numpy；补丁脚本需要 capstone、pefile |

## 几点说明

- 仓库不附带商业游戏本体或系统二进制。扫雷需要自行下载 `winmine.exe`，来源与 MD5 见 [winmine 补丁说明](superMinesweeper/winmine_patch/反汇编与补丁注意事项.md)。
- `games/` 等目录下的截图是游戏画面，只用于识别测试与回归。
- 本地数据、构建产物和识别输出都由各子项目的 `.gitignore` 排除，不会进入仓库。
