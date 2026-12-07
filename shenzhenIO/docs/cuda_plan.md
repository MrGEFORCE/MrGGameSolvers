# CUDA 并行加速设计方案（预研与远期路线图）

本文记录 SHENZHEN I/O 纸牌最优解搜索的 CUDA 并行化可行性分析与架构设计。**当前暂不实施 CUDA 版本**——在完成 CPU 端 POD 状态机与 `(f, g)` 分层同步 A* 重构后（见 [solver.md](solver.md)），12 逻辑核 CPU 单局平均证明耗时已降至 **0.20 秒**（1,434 局全库仅需 4.77 分钟）。本方案作为技术储备保留，待未来转向**大规模生成式发牌数据集**时再行落地。

---

## 1. 何时值得启动 CUDA？

| 语料规模 | 当前 12 核 CPU 估算耗时 | 是否需要 CUDA |
| --- | --- | --- |
| 1,434 局（现有历史库） | ~4.8 分钟 | 不需要 |
| 10,000 局（中等训练语料） | ~33 分钟 | 不需要 |
| 50,000 局（单夜离线生成） | ~2.8 小时 | 不需要 |
| **500,000 ~ 1,000,000+ 局**（大规模神经网络/RL 数据集） | 28 ~ 55+ 小时 | **值得考虑** |
| **更高分支因子 / 更深步数的规则变体** | 单局可能重回分钟级 | **值得考虑** |

结论：在数万局量级内，维护 Windows NVCC 构建链、GPU 去重表与显存溢出回退机制的工程成本大于收益；但一旦进入十万至百万级生成式牌局规模，GPU 的显存带宽优势（500~1,000 GB/s 对比 CPU 内存 50~100 GB/s）与海量并发核数就能带来约 **5×~15×** 于极致优化 CPU 的额外吞吐。

---

## 2. 已就绪的前置资产（可直接复用）

当前 CPU 重构已经专门按照 CUDA 友好的范式完成了算法与数据层解耦：
1. **无堆分配 POD 状态与查表**（[fast_state.inc](../cppSolver/fast_state.inc)）：`FastState`、`FastAction`、4 张编译期查表、`fast_auto_reduce`、`fast_generate_moves`、`fast_apply_move`、`fast_blocked_without_buffer`、`fast_lower_bound` 全部不含 `std::string`/`std::vector`/虚函数/动态分配，可直接加 `__host__ __device__` 迁入设备端（查表放入 `__constant__` 内存）。
2. **分层同步 A* 框架**（[fast_optimal_search.inc](../cppSolver/fast_optimal_search.inc)）：已将搜索从“全局锁优先队列”改造为按 `(f, g)` 逐层展开扁平数组 Frontier 的数据并行模型，天然消除优先队列与重复展开。

---

## 3. GPU 端架构设计要点

### 3.1 8-Lane Sub-Warp 协同展开（与 8 列牌面天然对齐）

若按“1 线程 = 1 局面”展开，单线程寄存器需要承载整个工作局面 + 子局面 + 排序临时区，容易溢出至 Local Memory 拖累 Occupancy。

利用牌面固定为 **8 列**（恰好是 32 线程 Warp 的 $1/4$）的特性，采用 **8-Lane Sub-Warp 协同模型**：
- **1 个 Warp 同时处理 4 个局面，每 8 条连续 Lane 协同处理 1 个局面，每条 Lane 只保管 1 列**（一列通常 ≤ 16 张牌，仅占 4 个 32-bit 寄存器）。
- **列间通信零共享内存冲突**：
  - `next_ranks`（3 花色最小牌）、`exposed_word_count`（露出字牌计数）、`first_empty_col`、`fast_auto_reduce` 级联均通过 Warp 内 `__shfl_sync` / `__ballot_sync` 在寄存器级完成。
  - **规范化排序**：`fast_canonical_hash` 所需的 8 列排序直接映射为 8 条 Lane 上固定 **6 级比较交换的 Bitonic Sort 网络**，完全无分支。

### 3.2 分层同步 A* 的 GPU 流水线

对当前层 `Frontier[f][g]`（大小为 $N$）：

1. **Two-Pass 展开（或 Warp 聚合原子写）**：
   - Pass 1：各 Sub-Warp 统计合法子节点数（同时做对称消除、目标判定、`next_f >= U` 下界裁切），通过 CUB `DeviceScan::ExclusiveSum` 求输出偏移；
   - Pass 2：无冲突写入紧凑子节点缓冲 `CandKeys[]`（128-bit 规范化指纹）与 `CandBoards[]`（位压缩 40~48 字节原始列序局面）。
   - 或者在单 Pass 中用 Warp-Aggregated `atomicAdd` 批量申请写入槽位，减少二次计算。
2. **两阶段去重（Layered Dedup）**：
   - **层内去重**：使用 CUB `DeviceRadixSort` 按 128-bit 指纹排序并 `DeviceRunLengthEncode` / `Unique`，单次即可合并同层重复子节点（RTX 40 系 RadixSort 吞吐可达数十亿 key/s）。
   - **跨层去重**：对照常驻显存的 GPU 开放寻址哈希表（例如 NVIDIA `cuCollections` `cuco::static_map` 或定制线性探测表，16 字节/槽存 121-bit 指纹 + 7-bit 深度）。
3. **死局松弛的流压实（缓解 Warp 分化）**：
   - 绝大多数带空列或空暂存格的状态在 `fast_blocked_without_buffer` 首行即返回 `false`，仅少数无缓冲状态需要跑不动点循环。
   - 不要在主展开 Kernel 中直接调用不动点循环，而是用 `DeviceSelect::If`（Stream Compaction）把无缓冲的新增候选状态压实到连续数组，单独启一个专用 Kernel 批量跑 `fast_blocked_without_buffer`，彻底消除分化空转。
4. **多局合批（Multi-Board Batching）**：
   - 浅层（$g \le 6$）单局 Frontier 只有几十到几千个状态，不足以打满 GPU。
   - 离线批处理生成海量牌局时，在状态编码中附加 `uint16_t board_id`，一次把 **64 ~ 512 局**的当前层拼成一个大 Frontier 同批送入 GPU，确保全生命周期满占用。

---

## 4. 显存容量账与边界约束

图搜索本质上是**显存带宽受限**与**显存容量受限**问题：

| 存储项 | 单状态开销 | 说明 |
| --- | ---: | --- |
| 跨层去重表（70% 负载） | ~23 B | 16 B 槽位（121-bit 指纹 + 7-bit 深度） |
| 活跃未展开 Frontier（仅未展开层） | 40~56 B | 已展开层立即释放，峰值通常仅为总去重数的 15%~30% |
| 父链回溯 `SearchTrace` | **0 B 显存** | 搜索期只写不读，每层结束经 `cudaMemcpyAsync` 异步流式写回 Host RAM |

- 换算容量：**12 GB 显存**单卡即可稳定容纳 **3 亿+ 唯一状态**（现有 1,434 局中最难单局也仅 2,259 万状态，约占 0.6 GB 显存）。
- **极端难局兜底**：若多局合批中个别超难局接近显存阈值，将该局移出 GPU 批次并回退至 CPU 端 `fast_prove_optimal`（或单局独占显存重跑），避免因单局拖垮整批。

---

## 5. 未来落地步骤（备忘）

1. 将 [fast_state.inc](../cppSolver/fast_state.inc) 的公共规则函数加上 `SHENZHEN_HD`（`__host__ __device__`）宏，保持 CPU/GPU 单一事实来源。
2. 在 CMake 中增加可选 `ENABLE_CUDA` 开关，引入独立目标 `cuda_route_prover`（支持一次从 stdin 批量读入多局开局、输出每局 JSONL）。
3. 先用现有 1,434 局全库做黄金回归测试（要求 1,385 最优步数与 49 无解 100% 零偏差且全过 `verify_solution`），再对接随机发牌生成器开展百万级语料生产。
