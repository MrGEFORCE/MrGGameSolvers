# 游戏自动求解器

**简体中文** · [English](README.en.md)

这里收录四个独立的游戏求解器。下表链接到各项目的安装与使用说明，点击[快速启动](#想自己跑一下)可以直接查看运行命令。

## 项目入口

| 游戏 | 做的事 | 广义复杂度 | 技术栈 |
| --- | --- | --- | --- |
| **[SHENZHEN I/O](shenzhenIO/README.md)** | 识别深圳纸牌，用分层 A* 搜索通关路线，验证最少操作步数并自动回放。支持可选的 CUDA 加速。 | 最优求解 `OPT` / `Promise-OPT` **NP 难**；一元 `PLANLEN` **NP 完全**；`PLANEX` **NP 难**（$\in \text{PSPACE}$） | Python · C++ · CUDA · CMake · Lean 4 |
| **[Hexologic](hexologicSolver/README.md)** | 从截图识别六边形谜题，翻译成整数线性约束，交给 HiGHS 求解并渲染答案。 | 可行性 **NP 完全** / 求解 **NP 难**（三方向离散层析 + ILP） | Python · OpenCV · CVXPY |
| **[扫雷](superMinesweeper/README.md)** | 截图版根据可见数字推理并估算概率，内存版直接读取雷位。另附 62×62 棋盘补丁。 | 一致性 **NP 完全**，推安全格 **co-NP 完全**，精确算概率 **#P 完全** | Python · Win32 · 反汇编 |
| **[Tametsi](tametsi/README.md)** | 读取关卡几何，识别棋盘和计数，用约束传播与 0–1 整数规划找出必然安全格和必然雷格，再批量操作并复核。 | 任意覆盖集合模型下，一致性 **NP 完全**，指定格必然安全或必然为雷的判定各为 **co-NP 完全** | Python · SciPy / HiGHS · PySide6 · Win32 |

广义复杂度描述输入规模可变时的最坏情况。实际关卡的耗时还取决于棋盘结构、可用线索和剪枝效果。下图涵盖深圳纸牌、Hexologic 和扫雷，Tametsi 的模型见后文。

<img src="docs/images/complexity_landscape.png" width="760" alt="原有三个子项目的计算复杂度版图（PSPACE 至 L）">

## Tametsi 一轮能推到哪里？

[中文导读与复现步骤](tametsi/docs/tex/README.md) · [英文论文](tametsi/docs/tex/main.pdf) · [求解器接口](tametsi/solver/README.md)

把未知格写作 $x_i \in \{0,1\}$，1 表示雷。邻域数字、黄色线索、颜色组和总雷数都可以写成 $\sum_{i \in S} x_i = b$。同一盘面可能有多种合法雷图。只要某格在所有合法雷图中取值相同，就可以确定下一步怎么操作。

[当前算法](tametsi/solver/deduction.py)先反复消元，直到没有新结论。若某条约束剩余雷数为零，就能翻开它覆盖的所有未知格。剩余雷数等于未知格数量时，这些格子都可以标雷。已满足的空约束会被删除。

设消元后还有 $k$ 个受约束的未知格。求解器先找一张可行雷图，再尝试同时改变尽可能多的待判定格。每找到一张不同的雷图，就能排除至少一个取值不确定的格子。找不到任何不同取值时，剩下的格子就都确定了。**一次完整的 `solve_round` 最多调用 $k+1$ 次整数规划**，单次调用在最坏情况下仍可能耗费指数时间。翻开新数字后，下一轮再利用新增信息。整局耗时还包括截图、识别、执行前复核和点击。

<details>
<summary>广义复杂度的简短推导</summary>

允许线索覆盖任意格子集合时，可以编码 [三元集精确覆盖问题（X3C）](https://people.cs.umass.edu/~miklau/assets/pubs/markets/Li14Theory_TODS.pdf#page=17)。每个候选三元集对应一个变量，每个元素要求包含它的变量之和恰好为 1。给定一张雷图可以在多项式时间内核对，因此一致性是 NP 完全问题。

在每条等式左边加上同一个开关变量 $z$。取 $z=1$、其余变量全为 0 总能得到一张合法雷图。只有原问题存在精确覆盖时，才可能取 $z=0$。因此判断 $z$ 是否必为雷等价于判断原问题无解。再加 $z+y=1$，判断 $y$ 是否必然安全也一样。两种判定都能用一张反例雷图否定，因而都是 co-NP 完全问题。

这个推导允许任意覆盖集合。官方关卡的几何、颜色和线索排布还有额外限制，这里没有证明受限版本也同样困难。

</details>

## 深圳纸牌的证明与实验

- **形式化验证**　[Lean 4 工程](shenzhenIO/lean/ShenzhenRules.lean)的 25 个游戏模块覆盖自动归约的汇合性、对称剪枝、死锁环下界和偏序规约等性质。证明范围限于数学模型，原生求解器另做回测。详见[复杂度证明](shenzhenIO/docs/generalized_complexity.md)和[论文](shenzhenIO/docs/tex/main.pdf)。
- **历史回测**　[1,434 局配对实验](shenzhenIO/archives/experiments/20261209-205500-final-math-perf/README.md)中，1,385 局证得最短路线，49 局判定无解。求解耗时中位数为 30.83 毫秒，其中 1,379 局在两秒内证得最优。
- **随机发牌**　[统计报告](shenzhenIO/archives/experiments/20261210-225000-deal-randomness-and-census/README.md)记录了 5,601 局实玩开局的随机性检验。10 万局均匀随机发牌中有 98.779% 可解，另对 1 万局求最短路线，可解局平均需要 21.80 步。
- **混合加速**　CPU 与 CUDA 混合引擎提供高性能和省内存两种预设。[调优实验](shenzhenIO/archives/experiments/20261212-020552-hybrid-cuda-v2-tuning/README.md)在 60 秒预算下测得 1,434 局历史样本加速 2.13 倍，最难的 30 局加速 5.87 倍。另见[按难度分档的对照实验](shenzhenIO/archives/experiments/20261212-104350-single-cuda-stratified/README.md)。

## 先看效果

### SHENZHEN I/O

<img src="docs/images/shenzhenSolver.png" width="560" alt="SHENZHEN I/O 求解器 GUI 与游戏">
<img src="docs/images/shenzhenDashboard.png" width="680" alt="SHENZHEN I/O 本地看板">

### Hexologic

<img src="docs/images/hexologic.png" width="680" alt="Hexologic 求解结果">

### 扫雷

<img src="docs/images/minesweeper.png" width="420" alt="62×62 扫雷棋盘">

### Tametsi

<img src="tametsi/docs/tex/figures/software.png" width="760" alt="Tametsi 第 100 关的安全格、雷格和推理依据">

## 实现进度

| 项目 | 识别 / 输入 | 求解 | 自动操作 | 连续运行 |
| --- | --- | --- | --- | --- |
| SHENZHEN I/O | 自动识别游戏窗口 | C++ 分层 A* + 可选 CUDA 混合加速 + Lean 4 认证剪枝 | 自动回放并验证 | 支持无尽模式或指定局数，可用 F9 启停 |
| Hexologic | 读取一张截图 | CVXPY 整数规划 | 不操作游戏 | 单张截图，跑完即止 |
| 扫雷 | 截图识别或读内存 | 规则 + 概率，或直接读雷位 | 后台自动点击 | CV 版可 `--games N` 连打（默认 1 局），内存版单局；没有无尽模式 |
| Tametsi | 关卡文件与窗口截图 | 不动点传播 + HiGHS 精确推理 | 单步或 F9 自动启停 | 主线第 100 关后进入额外关，按行推进至第 60 关 |

## 想自己跑一下

前三个项目在各自的子目录中运行。Tametsi 的命令在仓库根目录运行。请先按各项目说明安装依赖。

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
| SHENZHEN I/O | Windows | Python 3.12、CMake 3.21+、C++17、PySide6、OpenCV、mss、pywin32（可选 CUDA 12.8 混合加速与 Lean 4.36.0 形式化验证） |
| Hexologic | 跨平台 | Python 3.12、numpy、opencv-python、pillow、CVXPY（推荐 highspy） |
| 扫雷 | Windows | Python 3、numpy；补丁脚本需要 capstone、pefile |
| Tametsi | Windows | Python 3.10+、NumPy、SciPy、Pillow、mss、PySide6，本机安装 Tametsi |

## 几点说明

- 仓库不附带商业游戏本体或系统二进制。扫雷需要自行下载 `winmine.exe`，来源与 MD5 见 [winmine 补丁说明](superMinesweeper/winmine_patch/反汇编与补丁注意事项.md)。
- `games/` 等目录下的截图是游戏画面，只用于识别测试与回归。
- 本地数据、构建产物和识别输出都由各子项目的 `.gitignore` 排除，不会进入仓库。
