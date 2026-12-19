# 深圳纸牌助手

**简体中文** · [English](README.en.md) · [全部项目](../README.md)

Windows 上的 SHENZHEN I/O 纸牌助手。它从游戏窗口识别牌面，用纯 POD + 分层同步 A* 与可选单局 **CPU/CUDA 混合求解器**（支持高性能版与 PEA* 省内存版）求解并严格证明全局最优，再按需在游戏里执行并验证路线；核心下界、静态 +1 兜底、原生 0-Buffer 死局循环与支配剪枝均已完成 **Lean 4.36.0 形式化验证**（25 模块、0 `sorry`/0 自定义公理），并附广义游戏 NP-hard 严格证明与 10 万/1 万局随机性/可解率普查。也可以只判断有解、离线回测、寻找最短路线，或在本地看板查看历史数据。

开发指南见 [AGENTS.md](AGENTS.md)。算法与数据口径见 [求解器说明](docs/solver.md)，性能回测默认要求见 [性能回测规范](docs/benchmarking.md)，数学调研、形式化进度与后续规划见 [数学结构调研](docs/math_research.md)、[Lean 攻关任务书](docs/lean_tasks.md)、[后续路线图](docs/roadmap.md) 与 [IEEE Letters 论文](docs/tex/main.pdf)，选型依据见 [实验沿革](docs/experiments.md) 和 [原始归档索引](archives/README.md)。

## 环境与构建

在 `shenzhenIO` 根目录运行。已验证的环境是 Windows x64、CPython 3.12、CMake 4.2、Ninja 和 MinGW-w64 GCC 13.1。项目要求 CMake 3.21+ 和支持 C++17 的工具链。下面的命令需要 `python`、`cmake`、`ninja` 和 `g++` 在 PATH 上。用其他位置的 MinGW 时，将 `g++` 换成当地的编译器路径即可。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
New-Item -ItemType Directory -Force .local-data | Out-Null

cmake -S cppSolver -B cppSolver/build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++
cmake --build cppSolver/build --target shenzhen_solver cppSolver parallel_bench
python -m unittest discover
```

PowerShell 无法运行激活脚本时，可以直接用 `.\.venv\Scripts\python.exe`。看板和离线 Python 工具只依赖标准库，原生求解仍需要相应 DLL 或 EXE。完整测试会用到识别依赖和已构建的 DLL。

## 运行入口

在项目根目录执行下列命令。示例中的输出目录和文件名可按需替换。

| 入口 | 命令与用途 |
| --- | --- |
| 桌面 GUI | `python gui.py`。默认载入 `cppSolver/build/shenzhen_solver.dll`，也可传 `--dll 路径`。探测到同目录的 CUDA 伴随库和可用显卡时，默认选择「CUDA 混合」和「高性能版」。其余情况下引擎固定为「纯 CPU」。打开游戏的纸牌界面后，使用「开始」或 `F9` 启停，默认无尽模式，也支持指定局数。「仅判有解」识别和求解后停在第一步操作之前。实际识别和回放需要游戏窗口处于前台。 |
| 原生文本求解 | `.\cppSolver\build\cppSolver.exe cppSolver\input.txt .local-data\solver-output.txt`。输入是文本牌面，输出首行为 `FOUND <步数>` 或 `NO_SOLUTION`，有解时后续每行一条动作。这个入口调用 C ABI 并传入零超时。 |
| 识别与回放 CLI | `python autoplay.py --solver cppSolver/build/cppSolver.exe`。读取前台窗口并打印牌面和路线。加 `--play` 会实际操作游戏，可用 `--limit 100` 设置最多验证的动作数。连续开局和续跑用 GUI。 |
| 实时看板 | 双击 `open_dashboard.pyw` 或运行 `python open_dashboard.pyw`。入口会启动或复用 `http://127.0.0.1:8766/`，并打开浏览器。服务运行时也可直接打开 `dashboard/report.html`。每次打开或刷新都会重读 SQLite。 |
| 手动启动或导出 | `python -m dashboard --port 8766` 手动启动实时看板，`--db 路径` 可换数据库。`python -m dashboard --output dashboard/snapshot.html` 导出离线快照。空目录第一次使用时，先启动一次 GUI 创建历史数据库。 |
| 回测盘点 | `python -m cppSolver.benchmarks.backtest_history replay --inventory-only`，扫描 SQLite、当前日志和旧留证。换成 `--output .local-data/backtest-output` 会用当前 DLL 回测并记录逐局结果，需要一个还没有 `replay.jsonl` 的目录。 |
| 比较求解策略 | `python bench_parallel.py --modes compact-adaptive --limit 20 --repeats 1 --output .local-data/bench-output`。默认从本地 `logs/` 取留证，`--logs` 可指定其他日志根目录，`--switch-ms`、`--cores` 和 `--memory-mib` 可覆盖实验参数。 |
| 夜间最短路线 | `python run_route_research.py`。从本地 SQLite 读取开局，每局首解与最短性证明共用 10 分钟，内存保护阈值为物理内存的四分之一。每处理一局就更新进度条和 ETA，并写入 SQLite 和 JSONL。 |

GUI 和识别 CLI 当前按 **1368 × 795 像素**的实际窗口截图布局识别，尺寸不符合时会报告实际测得的宽高。离线入口直接读取牌面文本或数据库。

### 回放间隔调参

```powershell
python gui.py --min-release-gap-ms 280
python gui.py --min-release-gap-ms 280 --confirm-stable-ms 40
```

- `--min-release-gap-ms` 设置松开鼠标到下一次按下的最短间隔。截图和识别已经用掉的时间计入间隔，只等待不足的部分。
- `--confirm-stable-ms` 设置实际牌面首次完全符合预测后，等待多久再截图复核。填 `0` 时通常在首次完全匹配后确认。收字牌后若第一帧就完全匹配且本局仍需继续，至少等 **100 ms** 再截图复核。回放日志以 `collect_recheck_ms` 记录这次复核的等待值。

两个参数均为非负整数，单位为毫秒，默认分别为 `260` 和 `0`。换参数时退出并用新命令启动助手。识别与回放 CLI 也支持这两个参数。GUI 日志里的 `session_start.replay_timing` 保存本轮参数，`step_verified.timing.release_to_press_ms` 保存相邻操作间的实测值。

### 最短路线研究

```powershell
python -m cppSolver.benchmarks.route_research status
python -m cppSolver.benchmarks.route_research sync
python run_route_research.py --limit 5
python run_route_research.py --hours 8
python -m cppSolver.benchmarks.route_research rank --output .local-data/ranks.jsonl
python -m cppSolver.benchmarks.backtest_history space --replay .local-data/backtest-output/replay.jsonl --output .local-data/deep-samples --seconds 60
```

`status` 看研究表里已同步的样本，`sync` 可从历史库和日志导入开局。夜间脚本默认同步所选数据库的 `deals`，再从 `route_boards` 取待跑牌面，运行到队列结束。加 `--database 路径` 可换库，加 `--root 数据目录` 可同时从指定目录导入历史库和日志。重跑同一求解器版本和预算会从剩余牌局继续。ETA 使用当前批次和同版本、同预算往次运行的逐局墙钟耗时均值。可用 `--case 牌面哈希前缀` 选牌面，`--recompute` 可重测当前版本，增大 `--seconds` 可重试此前未穷尽的牌局。

使用夜间脚本前构建 `parallel_bench`，求解器版本以 EXE 的 SHA-256 记录。`rank` 把已证明的路线逐步回放，导出合法候选、两阶段启发式得分和名次。`space` 从一次标准回测里挑选少量难局深搜，逐局写出证明状态和改善时间线。

将已有的生产 DLL 回测结果入库可用 `python -m cppSolver.benchmarks.route_research seed-replay .local-data/backtest-output/replay.jsonl`，脚本会读取同目录 `run.json` 里的 DLL 版本。复跑早期固定种子的路线对照可用 `python -m cppSolver.benchmarks.bench_short_paths --output .local-data/short-paths.jsonl`，它沿用该实验的参数。

## 形式化验证与复杂度

在 `lean/` 运行 `lake build` 可检查规则模型的证明。证明覆盖规则、下界和剪枝性质，原生求解器另做回测。广义游戏的可解性和最短路线问题均为 NP 难问题，步数预算使用一元编码时的判定问题为 NP 完全问题。详见[复杂度证明](docs/generalized_complexity.md)。

## 目录与数据

| 路径 | 职责 |
| --- | --- |
| [`cv/`](cv/) | Windows 窗口与鼠标、截图和模板识别、牌面转移和稳态模型。`assets/ref.png` 与 `assets/tiles/` 是运行资产，搬迁时一起带走。 |
| [`gui_app/`](gui_app/) | PySide6 窗口、F9、固定局数与无尽模式、只判有解、回放重试和自动开新局。 |
| [`cppSolver/`](cppSolver/) | 规则、搜索、C ABI 头文件、ctypes 绑定、文本求解器。`benchmarks/` 包含原生对照工具和离线 Python 脚本。DLL、文本求解器和 benchmark 共用 `build/`，可随时重建。 |
| [`storage/`](storage/) | `timing_history.py` 管实际游玩统计，`route_history.py` 管开局语料和版本化路线，`run_log.py` 留运行事件和失败证据。 |
| [`dashboard/`](dashboard/) | 本地只读 HTTP 看板和模板。运行中切换到新版 Python 代码时，重启看板服务再刷新。 |
| [`tests/`](tests/) | 自动回放、完成区定位、统计与路线存储、CUDA 混合降级与 GUI/看板回归测试（41 项单测）。 |
| [`lean/`](lean/ShenzhenRules.lean) | Lean 4.36.0 形式化验证工程（25 模块，0 `sorry`/0 `admit`/0 自定义公理），验证规则汇合性、对称消除、精确环打包（含纯字牌环与静态 +1 兜底）一致性下界、0-Buffer 原生循环死局证书、B1 强版最优性与图搜索安全偏序规约。 |
| [`docs/`](docs/solver.md) | 算法与数据口径、[性能回测规范](docs/benchmarking.md)、[广义复杂度证明](docs/generalized_complexity.md)、[混合 CUDA 架构设计](docs/hybrid_solver_design.md)、[v2 调优方案](docs/hybrid_solver_v2_tuning.md)、`cuda_plan.md`、`math_research.md`、`lean_tasks.md`、`roadmap.md`、参考文献 [`docs/ref/`](docs/ref/) 与 IEEE Transactions Letters 论文 [`docs/tex/main.pdf`](docs/tex/main.pdf)。 |
| `.local-data/` | 本地历史库 `stats.sqlite3`、`logs/` 留证、`experiments/` 原始结果、`archives/` 旧记录和回滚包。整个目录由 Git 忽略。 |
| [`archives/`](archives/README.md) | 可分享的实验报告、必要的对照脚本和测试图索引。 |

每个检出的项目默认使用自己的 `.local-data/`。也可以设置 `SHENZHEN_DATA_DIR` 为仓库外的绝对路径，再启动 GUI、看板或研究工具。显式指定 `--output` 时，建议仍将原始结果放在本地数据目录。准备公开仓库时，只把审阅后的结论和复现实验所需的源码提交到 `archives/`。

## 搬迁清单

1. 在旧位置停止 GUI、夜间批处理和本地看板。私人搬迁时连同 `.local-data/` 一起移走，使用 `SHENZHEN_DATA_DIR` 时可保留数据目录原址。公开新仓库时使用源码和公开报告即可。`cv/assets/` 随程序安装和搬迁。对于仍打开的 SQLite 数据库，可以用 `Connection.backup()` 制作一致性副本。
2. 新位置请选用全 ASCII 路径。实测带空格的路径可用，当前 OpenCV 读图接口在含中文目录名时无法读取 `ref.png`。
3. `cppSolver/build/` 的 `CMakeCache.txt` 记录了绝对源码路径和编译器路径。搬迁时在新位置用干净的 `cppSolver/build/` 重新配置和编译，Python 虚拟环境也在新位置重建。
4. Git 只会搬迁提交的内容。自己的历史通过私下复制数据目录接续。若建立独立公开仓库，以搬迁后的公开文件初始化独立 Git 历史，发布前检查提交列表。单独设置忽略规则无法清除旧历史里已提交的截图。
5. 从新目录跑 `python -m unittest discover`、回测盘点和看板静态导出。确认盘点看到了原有样本以后，再把游戏窗口切到前台测试「仅判有解」。
