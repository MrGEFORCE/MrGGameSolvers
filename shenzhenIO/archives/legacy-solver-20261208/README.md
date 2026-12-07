# 旧版求解器算法代码归档（2026-12-08 迁移前）

本目录保留生产版 DLL 迁移至 POD + 容许下界 + `(f, g)` 分层同步 A* 引擎之前的完整求解器源码快照，供历史复现、算法对照与排查参考：

- `solver.cpp`：原生产版 C ABI 入口（首解走 `compact_search`，≥ 25 步触发 625 ms 自适应 `RefinementBudget` 加时走 `refine_short_route`）及基于 `vector<vector<string>>` 的规则实现。
- `compact_search.inc`：原首解自适应并行搜索（10 ms 切换工作窃取多队列 + 64 分片 `std::unordered_set<PackedBoard>`）。
- `short_route_search.inc`：原短路线加时搜索（单把全局 `mutex queue_lock` 保护的 `priority_queue` + 64 分片 `std::unordered_map<PackedBoard, int>` + `blocked_without_buffer` + `RefinementBudget`）。
- `route_scoring.inc`：原短路线启发式排序特征与拟合权重。

对应的基线性能与新引擎配对结果见：
- [离线 1,434 局全量配对回测](../experiments/20261208-004100-fast-optimal-prover/README.md)
- [新版求解器设计说明](../../docs/solver.md)
