# 游戏自动求解器

**简体中文** · [English](README.en.md)

> 有的游戏靠搜索，有的靠建模，有的答案直接写在内存里。

如果一局游戏有唯一解，那它就不该只靠手速。这个仓库把不同游戏的求解器放在一起：从屏幕识别到建立模型，再到搜索、回放和验证，尽量把“怎么把游戏玩明白”的过程完整留下来。

## Projects / 项目入口

- **[SHENZHEN I/O Solitaire Solver / 深圳 I/O 纸牌求解器](shenzhenIO/README.md)**: Windows game-window recognition, automatic replay, and a C++ A* search with a separate shortest-solution proof phase. The [Lean 4 model](shenzhenIO/lean/ShenzhenRules.lean) verifies key pruning rules and lower bounds.
- **[Hexologic Solver / 六边形逻辑谜题求解器](hexologicSolver/README.md)**: screenshot recognition and integer programming for Hexologic puzzles.
- **[Minesweeper Solver / 扫雷求解器](superMinesweeper/README.md)**: screenshot-based deduction, probability analysis, and automatic play on Windows.

## 不同游戏，不同解法

| 游戏 | 做的事 | 广义复杂度 | 技术栈 |
| --- | --- | --- | --- |
| **[SHENZHEN I/O](shenzhenIO/README.md)** | 从游戏窗口识别纸牌牌面，用纯 POD 分层同步 A* 求解并证明全局最优，再回放验证；附带 GUI、本地看板、**Lean 4 形式化最优化证明**与 [IEEE Letters 论文](shenzhenIO/docs/tex/main.pdf)。 | 最优求解 `OPT` / `Promise-OPT` **NP-hard**；一元 `PLANLEN` **NP-complete**；`PLANEX` **NP-hard**（$\in \text{PSPACE}$） | Python · C++ · CMake · Lean 4 |
| **[Hexologic](hexologicSolver/README.md)** | 从截图识别六边形谜题，翻译成整数线性约束，交给 HIGHS 求解并渲染答案。 | 可行性 **NP-complete** / 求解 **NP-hard**（三方向离散层析 + ILP） | Python · OpenCV · cvxpy |
| **[扫雷](superMinesweeper/README.md)** | 两条自动路线：CV 版像人一样看图，内存版直接读进程；另有反汇编补丁把棋盘从 30×24 扩到 62×62。 | 一致性 **NP-complete**，推安全格 **co-NP-complete**，精确算概率 **#P-complete**（内存版 $O(1)$ 掀桌子） | Python · Win32 · 反汇编 |

> **别被“全员 NP-hard”吓到**：计算复杂度说的是任意大输入规模 $n \to \infty$ 下的最坏对抗实例，而不是现实里的固定规模牌局。在真实游戏里，盘面规模有限、约束高度稀疏，只要选对建模与算法——强下界 + 保最优剪枝（SHENZHEN I/O 中位 **30.8 ms** 证出全局最优）、直接交给现代 MILP 求解器（Hexologic 瞬时出解）、按局部边界解耦推理（扫雷 CV，或者内存版直接读雷位）——所谓的指数壁垒在现实规模下完全可以被打穿。证明 NP-hard 不是宣判“解不了”，而是帮我们早点放弃幻想“纯贪心一步到位”，直接走上**建模 + 下界 + 剪枝 + 工程压榨**的正道。

<img src="docs/images/complexity_landscape.png" width="760" alt="三个子项目的计算复杂度版图（PSPACE 至 L）">

几个小细节：

- **深圳 IO 求解器已完成 Lean 4 形式化最优化证明与广义 NP-hard 定调**：21 个模块零 `sorry`/零自定义公理机检认证了自动归约汇合性、4 条对称剪枝、精确列不交死锁环打包（含纯字牌环）一致性下界、0-Buffer 封闭屏障死局判据、B1 强版最优性支配与图搜索安全偏序规约，并完成三套广义 NP-hard 规约证明（详见 [Lean 源码](shenzhenIO/lean/ShenzhenRules.lean)、[复杂度证明](shenzhenIO/docs/generalized_complexity.md) 与 [IEEE Letters 论文](shenzhenIO/docs/tex/main.pdf)）。在 1,434 局历史全量配对回测中，相比旧版提速 **322.8×**（14.78 小时 → 164.80 秒原生内部耗时 / 175.8 秒墙钟，100% 穷尽证明最优且 0 偏差，生产 2 秒预算内证明最优率达 **99.57%**），在求解速度与严格最优证明的权衡上已处于目前全网 SHENZHEN I/O 纸牌求解器的**帕累托前沿**。
- 深圳 IO 的求解器在首解 10 ms 后才考虑开多线程，GUI 给每局 20 秒总预算（其中阶段 2 最优证明硬上限 2 秒）。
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
| SHENZHEN I/O | 自动识别游戏窗口 | C++ 分层 A* + Lean 4 认证剪枝 | 自动回放并验证 | 支持无尽模式或指定局数，可整天挂着 |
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
├─ shenzhenIO/          # SHENZHEN I/O 纸牌助手（Python + C++/CMake + Lean 4 + IEEE Letters）
├─ hexologicSolver/     # Hexologic 截图识别与整数规划求解（Python）
└─ superMinesweeper/    # XP 扫雷自动化与 winmine 补丁（Python + 反汇编）
```

## 环境

| 项目 | 平台 | 主要依赖 |
| --- | --- | --- |
| ShenzhenIO | Windows | Python 3.12、CMake 3.21+、C++17、PySide6、OpenCV、mss、pywin32（形式化验证可选 Lean 4.36.0） |
| Hexologic | 跨平台 | Python 3.12、numpy、opencv-python、pillow、cvxpy（推荐 highspy） |
| 扫雷 | Windows | Python 3、numpy；补丁脚本需要 capstone、pefile |

## 几点说明

- 仓库不附带商业游戏本体或系统二进制。扫雷需要自行下载 `winmine.exe`，来源与 MD5 见 [winmine 补丁说明](superMinesweeper/winmine_patch/反汇编与补丁注意事项.md)。
- `games/` 等目录下的截图是游戏画面，只用于识别测试与回归。
- 本地数据、构建产物和识别输出都由各子项目的 `.gitignore` 排除，不会进入仓库。
