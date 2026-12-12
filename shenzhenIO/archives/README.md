# 归档索引

公开的 `experiments/` 按 `YYYYMMDD-HHMMSS-主题` 分目录，保留实验方法、结论和需要共享的脚本；所有性能回测与归档均默认遵循 [性能回测规范](../docs/benchmarking.md) 且不得覆盖旧报告。各人的原始 JSONL、截图、数据库和回滚文件保存在各自的数据目录，默认是项目下由 Git 忽略的 `.local-data/`。可通过 `SHENZHEN_DATA_DIR` 选择外部目录，详见 [运行说明](../README.md)。

| 时间 | 实验 |
| --- | --- |
| 2026-04-13 23:16:32 | [CV 与 Python 求解原型](experiments/20260413-231632-cv-prototype/README.md) |
| 2026-12-02 00:47:41 | [后台窗口探测](experiments/20261202-004741-background-probe/README.md) |
| 2026-12-04 00:07:00 | [10 逻辑核策略与切换阈值](experiments/20261204-000700-parallel-strategies/README.md) |
| 2026-12-04 00:51:24 | [紧凑存储与剪枝筛查](experiments/20261204-005124-screening/README.md) |
| 2026-12-04 00:53:09 | [20 秒并行回放](experiments/20261204-005309-adaptive-20s/README.md) |
| 2026-12-04 00:54:27 | [192 MiB 压测](experiments/20261204-005427-memory-192mib/README.md) |
| 2026-12-04 00:55:44 | [困难牌局复测](experiments/20261204-005544-hard-replay/README.md) |
| 2026-12-04 01:12:00 | [限时找更短路线](experiments/20261204-011200-short-path-search/README.md) |
| 2026-12-04 17:47:04 | [全天运行](experiments/20261204-174704-overnight/README.md) |
| 2026-12-04 17:54:22 | [150 ms 与 500 ms 对照](experiments/20261204-175422-refinement-budget/README.md) |
| 2026-12-04 18:01:32 | [共享哈希并行加时](experiments/20261204-180132-parallel-refinement/README.md) |
| 2026-12-05 20:15:31 | [历史牌面回测](experiments/20261205-201531-historical-backtest/README.md) |
| 2026-12-05 20:22:05 | [60 秒短路线搜索空间抽查](experiments/20261205-202205-refinement-space/README.md) |
| 2026-12-05 20:23:54 | [90 秒长路线搜索抽查](experiments/20261205-202354-long-route-stress/README.md) |
| 2026-12-05 20:34:17 | [最短路线入库与启发式回放](experiments/20261205-203417-optimal-routes/README.md) |
| 2026-12-05 20:42:54 | [首解并行阈值 50 ms 与 10 ms 对照](experiments/20261205-204254-first-switch-10ms/README.md) |
| 2026-12-08 00:41:00 | [离线最优解引擎重构与 1,434 局全量配对回测](experiments/20261208-004100-fast-optimal-prover/README.md) |
| 2026-12-08 00:59:30 | [生产版 DLL 迁移至 POD + 分层 A* 的 1,566 局全量回测](experiments/20261208-005930-production-replay-fast-dll/README.md) |
| 2026-12-09 02:05:00 | [Lean 4 形式化认证优化（P1-B 环打包 + B1 强制收集 + Phase-1 安全提交）1,434 局全量配对回测](experiments/20261209-020500-lean-certified-optimizations/README.md) |
| 2026-12-09 14:55:00 | [CPU 热路径无损工程加速（增量哈希 + 增量下界 + 1024 分片自旋锁）1,434 局全量配对实验](experiments/20261209-145500-hotpath-incremental-spinlock/README.md) |
| 2026-12-09 20:55:00 | [终版数学下界与 CPU 热路径收官优化（纯字牌环 + 去重优先下界 + x86-64-v3）1,434 局全量配对实验](experiments/20261209-205500-final-math-perf/README.md) |
| 2026-12-10 22:50:00 | [真实发牌随机性审计（5,601 局）、100,000 局精确可解率与 10,000 局精确最优步数普查](experiments/20261210-225000-deal-randomness-and-census/README.md) |
| 2026-12-11 00:10:00 | [CUDA 阶段一：1,434 局历史正确性回归](experiments/20261211-001000-cuda-stage1/README.md) |
| 2026-12-11 00:55:00 | [CUDA 阶段一：按展开量抽测](experiments/20261211-005500-cuda-stage1-stratified/README.md) |
| 2026-12-11 01:15:00 | [CUDA v2 全显存常驻重构与分层性能验收（1,434 局 64.86 s / 千万级难局 4.1×–5.6×）](experiments/20261211-011500-cuda-v2-gpu-resident/README.md) |
| 2026-12-11 23:26:12 | [生产单局 CPU/CUDA 混合求解器、双内存预设与数据库回放](experiments/20261211-232612-hybrid-cuda-production/README.md) |
| 2026-12-12 02:05:52 | [单局混合 CUDA v2 调优、WDDM 内存口径与 5,631 局回放](experiments/20261212-020552-hybrid-cuda-v2-tuning/README.md) |
| 2026-12-12 10:43:50 | [当前生产 DLL 单局 CPU/CUDA 混合分档配对](experiments/20261212-104350-single-cuda-stratified/README.md) |

- [测试用图索引](test-images/README.md) 记录历史截图命名。本地图像保存在数据目录的 `test-images/`。
- [旧版求解器算法源码归档（2026-12-08）](legacy-solver-20261208/README.md) 保留生产版迁移至 POD + 分层同步 A* 引擎之前的完整 C++ 求解器代码快照。
- 逐局数据位于数据目录的 `experiments/<实验目录名>/`，与本索引里的实验目录名相同。夜间批处理默认在该目录下新建各自的运行目录。
- 已拆分的旧数据库和日志位于本地数据目录的 `archives/`。旧 DLL、数据库备份和废弃 CMake 构建已合并至一个回滚压缩包。
