# 游戏自动求解器

**简体中文** · [English](README.en.md)

> 有的游戏靠搜索，有的靠建模，有的答案直接写在内存里。

如果一局游戏有唯一解，那它就不该只靠手速。这个仓库把不同游戏的求解器放在一起：从屏幕识别到建立模型，再到搜索、回放和验证，尽量把“怎么把游戏玩明白”的过程完整留下来。

## Projects / 项目入口

- **[SHENZHEN I/O Solitaire Solver / 深圳 I/O 纸牌求解器](shenzhenIO/README.md)**: Windows game-window recognition, automatic replay, and a C++/CUDA hybrid A* solver with an exact shortest-solution proof phase. The [Lean 4 model](shenzhenIO/lean/ShenzhenRules.lean) certifies key pruning rules, dead-end barriers, and lower bounds.
- **[Hexologic Solver / 六边形逻辑谜题求解器](hexologicSolver/README.md)**: screenshot recognition and integer programming for Hexologic puzzles.
- **[Minesweeper Solver / 扫雷求解器](superMinesweeper/README.md)**: screenshot-based deduction, probability analysis, and automatic play on Windows.
- **[Tametsi Solver / 异形扫雷求解器](tametsi/README.md)** — 从可见线索推导当前所有确定动作，支持单步预览以及主线和 Extra 连续推进。

## 不同游戏，不同解法

| 游戏 | 做的事 | 广义复杂度 | 技术栈 |
| --- | --- | --- | --- |
| **[SHENZHEN I/O](shenzhenIO/README.md)** | 从游戏窗口识别纸牌牌面，用纯 POD 分层同步 A* + 可选单局 CUDA 混合引擎求解并证明全局最优，再回放验证；附带 GUI、本地看板、**Lean 4 全栈形式化证明**、10 万局随机性/可解率普查与 [IEEE Letters 论文](shenzhenIO/docs/tex/main.pdf)。 | 最优求解 `OPT` / `Promise-OPT` **NP-hard**；一元 `PLANLEN` **NP-complete**；`PLANEX` **NP-hard**（$\in \text{PSPACE}$） | Python · C++ · CUDA · CMake · Lean 4 |
| **[Hexologic](hexologicSolver/README.md)** | 从截图识别六边形谜题，翻译成整数线性约束，交给 HIGHS 求解并渲染答案。 | 可行性 **NP-complete** / 求解 **NP-hard**（三方向离散层析 + ILP） | Python · OpenCV · cvxpy |
| **[扫雷](superMinesweeper/README.md)** | 两条自动路线：CV 版像人一样看图，内存版直接读进程；另有反汇编补丁把棋盘从 30×24 扩到 62×62。 | 一致性 **NP-complete**，推安全格 **co-NP-complete**，精确算概率 **#P-complete**（内存版 $O(1)$ 掀桌子） | Python · Win32 · 反汇编 |
| **[Tametsi](tametsi/README.md)** | 读取关卡几何，识别棋盘和计数，用约束传播与 0–1 整数规划找出必然安全格和必然雷格，再批量操作并复核。 | 任意覆盖集合模型下，一致性 **NP-complete**，指定格必然安全或必然为雷的判定各为 **co-NP-complete** | Python · SciPy / HiGHS · PySide6 · Win32 |

> **别被“全员 NP-hard”吓到**：计算复杂度说的是任意大输入规模 $n \to \infty$ 下的最坏对抗实例，而不是现实里的固定规模牌局。在真实游戏里，盘面规模有限、约束高度稀疏，只要选对建模与算法——强下界 + 保最优剪枝 + CPU/CUDA 混合求解（SHENZHEN I/O 中位 **25.7 ms** 证出全局最优，千万级难局 GPU 加速 **5.8×**）、直接交给现代 MILP 求解器（Hexologic 瞬时出解）、按局部边界解耦推理（扫雷 CV，或者内存版直接读雷位）——所谓的指数壁垒在现实规模下完全可以被打穿。证明 NP-hard 不是宣判“解不了”，而是帮我们早点放弃幻想“纯贪心一步到位”，直接走上**建模 + 下界 + 剪枝 + 工程压榨**的正道。

<img src="docs/images/complexity_landscape.png" width="760" alt="原有三个子项目的计算复杂度版图（PSPACE 至 L）">

### Tametsi 一轮能推到哪里？

把未知格写作 $x_i \in \{0,1\}$，1 表示雷。邻域数字、黄色线索、颜色组和总雷数都可以写成 $\sum_{i \in S} x_i = b$。同一盘面可能有多种合法雷图。只要某格在所有合法雷图中取值相同，就可以确定下一步怎么操作。

[当前算法](tametsi/solver/deduction.py)先反复消元，直到没有新结论。若某条约束剩余雷数为零，就能翻开它覆盖的所有未知格。剩余雷数等于未知格数量时，这些格子都可以标雷。已满足的空约束会被删除。

设消元后还有 $k$ 个受约束的未知格。求解器先找一张可行雷图，再尝试同时改变尽可能多的待判定格。每找到一张不同的雷图，就能排除至少一个取值不确定的格子。找不到任何不同取值时，剩下的格子就都确定了。**一次完整的 `solve_round` 最多调用 $k+1$ 次整数规划**，单次调用在最坏情况下仍可能耗费指数时间。翻开新数字后，下一轮再利用新增信息。整局耗时还包括截图、识别、执行前复核和点击。

<details>
<summary>广义复杂度的简短推导</summary>

允许线索覆盖任意格子集合时，可以编码 [三元集精确覆盖问题（X3C）](https://people.cs.umass.edu/~miklau/assets/pubs/markets/Li14Theory_TODS.pdf#page=17)。每个候选三元集对应一个变量，每个元素要求包含它的变量之和恰好为 1。给定一张雷图可以在多项式时间内核对，因此一致性是 NP 完全问题。

在每条等式左边加上同一个开关变量 $z$。取 $z=1$、其余变量全为 0 总能得到一张合法雷图。只有原问题存在精确覆盖时，才可能取 $z=0$。因此判断 $z$ 是否必为雷等价于判断原问题无解。再加 $z+y=1$，判断 $y$ 是否必然安全也一样。两种判定都能用一张反例雷图否定，因而都是 co-NP 完全问题。

这个推导允许任意覆盖集合。官方关卡的几何、颜色和线索排布还有额外限制，这里没有证明受限版本也同样困难。

</details>

几个小细节：

- **深圳 IO 求解器已完成 Lean 4 全栈形式化证明、10 万局统计普查与 CPU/CUDA 单局混合加速**：25 个 Lean 4.36.0 模块零 `sorry`/零自定义公理机检认证了自动归约汇合性、4 条对称剪枝、精确列不交死锁环打包（含纯字牌环与静态 +1 兜底）一致性下界、0-Buffer 原生循环死局判据、B1 强版最优性与图搜索安全偏序规约，并完成三套广义 NP-hard 规约证明（[Lean 源码](shenzhenIO/lean/ShenzhenRules.lean) · [复杂度证明](shenzhenIO/docs/generalized_complexity.md) · [IEEE Letters 论文](shenzhenIO/docs/tex/main.pdf)）。统计方向在 5,601 局无偏实玩开局验证与纯均匀发牌一致（$p = 0.371$）后，完成 **100,000 局精确可解率（98.779%）** 与 **10,000 局 100% 精确最优步数普查**（均值 21.80 步，[归档报告](shenzhenIO/archives/experiments/20261210-225000-deal-randomness-and-census/README.md)）。工程方向新增可选伴随库 **CPU/CUDA 单局混合求解器**与双内存预设（高性能 / PEA\* 省内存）：快局（`<100k` 展开）零损耗留 CPU L3，难局动态交接 GPU，在 1,434 局历史库上再提速 **2.13×**（60 s 档 `67.65 s`，20 s 生产档 **100.0% 证最优**），Top-30 千万级难局提速 **5.87×**（[调优报告](shenzhenIO/archives/experiments/20261212-020552-hybrid-cuda-v2-tuning/README.md) · [分档配对](shenzhenIO/archives/experiments/20261212-104350-single-cuda-stratified/README.md)），活跃库 5,600+ 局生产预算内证最优率达 **99.98%**。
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
| SHENZHEN I/O | 自动识别游戏窗口 | C++ 分层 A* + 可选 CUDA 混合加速 + Lean 4 认证剪枝 | 自动回放并验证 | 支持无尽模式或指定局数，可整天挂着 |
| Hexologic | 读取一张截图 | cvxpy 整数规划 | 不操作游戏 | 单张截图，跑完即止 |
| 扫雷 | 截图识别或读内存 | 规则 + 概率，或直接读雷位 | 后台自动点击 | CV 版可 `--games N` 连打（默认 1 局），内存版单局；没有无尽模式 |
| Tametsi | 关卡文件与窗口截图 | 不动点传播 + HiGHS 精确推理 | 单步或 F9 自动启停 | 主线按编号推进，额外关完成当前局后停止 |

深圳 IO 从识别、计算到操作全部承包；Hexologic 停在给出答案，不碰游戏；扫雷全程自动，但目前只支持固定局数。

## 想自己跑一下

各子项目互相独立，可以单独安装和运行，完整步骤在各自的 README 里。

- **SHENZHEN I/O**：先按 [README](shenzhenIO/README.md) 构建 DLL，再运行 `python gui.py`。
- **Hexologic**：`python hexologic.py games/h81.png`，识别、求解、渲染一条命令完成。
- **扫雷**：内存版 `python memory_autosweeper/memory_autosweeper.py --launch winmine_patch/winmine.exe`；CV 版 `python cv_autosweeper/cv_autosweeper.py --launch winmine_patch/winmine.exe --games 3`。
- **Tametsi** 在仓库根目录运行 `python -m pip install -r tametsi/requirements.txt`，按[启动说明](tametsi/README.md)准备布局和字符模板，再运行 `python -m tametsi.gui`。

## 仓库结构

```text
MrGGameSolvers/
├─ docs/images/         # README 截图
├─ shenzhenIO/          # SHENZHEN I/O 纸牌助手（Python + C++/CMake + Lean 4 + IEEE Letters）
├─ hexologicSolver/     # Hexologic 截图识别与整数规划求解（Python）
├─ superMinesweeper/    # XP 扫雷自动化与 winmine 补丁（Python + 反汇编）
└─ tametsi/             # 异形扫雷识别、推理和自动操作（Python + HiGHS + PySide6）
```

## 环境

| 项目 | 平台 | 主要依赖 |
| --- | --- | --- |
| ShenzhenIO | Windows | Python 3.12、CMake 3.21+、C++17、PySide6、OpenCV、mss、pywin32（可选 CUDA 12.8 混合加速与 Lean 4.36.0 形式化验证） |
| Hexologic | 跨平台 | Python 3.12、numpy、opencv-python、pillow、cvxpy（推荐 highspy） |
| 扫雷 | Windows | Python 3、numpy；补丁脚本需要 capstone、pefile |
| Tametsi | Windows | Python 3.10+、NumPy、SciPy、Pillow、mss、PySide6，本机安装 Tametsi |

## 几点说明

- 仓库不附带商业游戏本体或系统二进制。扫雷需要自行下载 `winmine.exe`，来源与 MD5 见 [winmine 补丁说明](superMinesweeper/winmine_patch/反汇编与补丁注意事项.md)。
- `games/` 等目录下的截图是游戏画面，只用于识别测试与回归。
- 本地数据、构建产物和识别输出都由各子项目的 `.gitignore` 排除，不会进入仓库。
