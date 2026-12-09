# 深圳纸牌助手交接

这是 Windows 上的 SHENZHEN I/O 纸牌求解器和桌面助手。把本目录作为独立项目根目录运行，避免与并列项目同名的 `cv`、`storage`、`dashboard` 模块混用。阅读 [运行与搬迁指南](README.md)、[求解器与数据口径](docs/solver.md)、[性能回测规范](docs/benchmarking.md) 和 [带证据的实验沿革](docs/experiments.md) 就能继续工作。

## 代码入口

- `gui.py` → `gui_app/window.py` → `gui_app/play_session.py` 是实际游玩入口。`cv/autoplay.py` 管识别、鼠标输入与状态转移。
- `cppSolver/solver.cpp` 是规则、动作和 C ABI 入口。生产版与离线最短路线引擎现已统一走 `fast_state.inc` + `fast_optimal_search.inc`（纯 POD 状态机 + Lean 4 认证的精确环打包下界与 B1 宏步长提交 + `(f, g)` 分层同步 A\*）；旧版 `compact_search.inc`、`short_route_search.inc` 与 `route_scoring.inc` 仍供 `parallel_bench` 对照模式使用，并已归档至 `archives/legacy-solver-20261208/`。`solver_dll.py` 是 ctypes 与进程隔离层。默认 Release 产物统一在 `cppSolver/build/`。
- `lean/` 是 Lean 4.36.0 形式化验证工程（21 模块，0 `sorry`/0 `admit`/0 自定义公理），覆盖规则汇合性、4 条对称消除、精确环打包（含纯字牌环）一致性下界、0-Buffer 死局证书、B1 强版最优性与图搜索安全偏序规约；`docs/generalized_complexity.md` 为广义深圳纸牌 NP-hard 严格证明，`docs/tex/` 存放配套 IEEE Transactions Letters 论文源码与 `main.pdf`，`docs/ref/` 存放参考文献 PDF。
- `storage/timing_history.py` 和 `storage/route_history.py` 读写本地历史库。数据路径由 `storage/data_paths.py` 统一定义，默认 `.local-data/`，可用 `SHENZHEN_DATA_DIR` 指向外部目录。`dashboard/__main__.py` 和 `template.html` 展示数据。Python 后端变更后需要重启看板服务，刷新可读取新的数据库写入。
- `cppSolver/benchmarks/backtest_history.py` 盘点和回测，`route_research.py` 做可续跑的深搜和逐步评分。根目录的 `python run_route_research.py` 是夜间入口。

## 现行口径

- 优化求解时间与发布性能结论时，**默认遵循 [性能回测规范](docs/benchmarking.md)**（核对计时边界、逐局隔离、保存逐局原始数据、同条件按 `case_id` 配对比较、区分内部耗时与端到端耗时及最优/无解/超时状态），单独记录 Python 启动和操作回放时间。常规任务可以在离线完成。实际鼠标输入只在当次用户要求时运行。
- 首解默认单线程（POD `fast_first_search`），达到 10 ms 且队列足够大时使用 `max(1, 逻辑 CPU 数 − 2)` 个线程。任何有解局均直接进入 `(f, g)` 分层同步 A*（`fast_prove_optimal`），生产版加时硬上限为 **2,000 ms**（超时保留首解候选）。GUI 每局总搜索预算 20 秒，Windows 内存保护为物理内存的四分之一。
- 用当前已知路线长度剪枝的短路线搜索只有穷尽后才给出最短证明。超时和内存停止下找到的路线仍是候选。首解耗时统计只计有首解时间的胜局。无解、超时和内存上限仍保留原始记录及原因。
- 修复自动回放时区分两种情况。牌面未变时沿用原路线，确认实际牌面变了才重新求解并计入异常重试。开下一局失败有独立恢复和证据留存。

## 接续研究

- 后续三大攻关方向（数学理论封口与 NP-hard、计算机硬件/工程加速、实玩发牌分布检验与大样本可解率统计）统一记录在 [docs/roadmap.md](docs/roadmap.md)。
- 当前研究方向是扩充已证明的最短路线语料，用 `route_research rank` 看合法候选的排序，再做独立牌局配对。暂存格动作在最初小样本里值得进一步检查。`status` 只看已同步的研究表，看板还会合并 GUI 留存的开局和路线。
- 改算法后重建 DLL 和 benchmark，用同一批牌面以新求解器版本回测。按时间戳把原始 JSONL、日志和证明留在本地数据目录。需要分享时在 `archives/experiments/` 提交审阅后的报告和对照脚本，更新 [归档索引](archives/README.md)。
- 最小验证是 `python -m unittest discover`（当前 30 项单测）。改规则或搜索时再跑原生文本求解、C++ 路线合法性验证和历史回测；涉及阶段 2 新剪枝/下界时，先在 `lean/` 完成机检证明再合入 C++。改看板时用同一数据库检查样本和分桶。搬迁后重建 CMake 与虚拟环境，运行数据和档案的迁移见 [搬迁清单](README.md#搬迁清单)。
