# 单局混合 CUDA 求解器性能优化与全库复测方案（v2 Tuning）

本文档汇总上一轮生产版混合 CUDA 求解器验收中发现的性能瓶颈，以及配套的显存上限调整、实测口径与全库 5,600+ 局复测验收标准。

---

## 1. 背景与已定位的性能回归根因

在上一轮归档实验 [20261211-232612-hybrid-cuda-production](../archives/experiments/20261211-232612-hybrid-cuda-production/README.md) 中，混合求解器在正确性（0 mismatch）、伴随 DLL 隔离与回退逻辑上全部通过，但性能出现明显倒挂：

- **1,434 历史局（60 s）**：纯 CPU 高性能 `165.34 s`（中位数 `30.28 ms`） vs 混合 CUDA 高性能 `187.50 s`（中位数 `48.50 ms`，慢 `13.4%`）；其中 851 / 1,385（`61.4%`）局触发了 GPU 交接。
- **Top-30 难局（60 s）**：纯 CPU 高性能 `189.85 s` vs 混合 CUDA 高性能 `201.52 s`（慢 `6.1%`）；其中 v2 GPU 引擎单槽仅需 `3.76 s` / `3.16 s` 即可纯 GPU 证完的 `hard-88` 与 `hard-2516`，在混合单局版中均触及页池上限回退 CPU（耗时飙至 `32.44 s` 与 `29.26 s`）。

对比 v2 批处理引擎（[20261211-011500-cuda-v2-gpu-resident](../archives/experiments/20261211-011500-cuda-v2-gpu-resident/README.md)，单槽在 Top-10 难局上比 10 核 CPU 快 `4.13×`），已精确定位以下根因：

1. **GPU 占用率严重不足（SM 饥饿）** — `cppSolver/cuda/single_prover.cu`：
   - `max_parent_slice = 8192`（原 L29）、初始 `parent_limit = 2048`（原 L212），且 `gpu_expand_dedup` 以 `<<<spans.size(), 128>>>` 启动（原 L395）。
   - 由于 `PAGE_SIZE = 512`，初始 `parent_limit = 2048` 时 `spans.size()` 仅 **4 个 block**；即使爬满 `8192` 也仅 **16 个 block**。在 36 SM 的 RTX 5060 Ti 上超过一半至近九成的 SM 处于空闲状态，完全无法隐藏全局显存访问延迟，同时放大了主机-设备往返次数。
2. **每切片同步停顿与可分页拷贝开销过高** — `cppSolver/cuda/single_prover.cu`：
   - `upload` / `download` 使用默认流可分页同步 `cudaMemcpy`（原 L183–L190）。
   - 每个极小切片内串联了 `expand` + `finish_lb_hist` + `scatter_pages` 三次独立 `cudaEventSynchronize` 测时停顿（`pool.measure`），外加多次小包 `upload`（`stage_used`、`spans`、`offsets`、`list_start`、`scatter`）与 `cudaMemset`。
3. **交接阈值过低，把 CPU L3 快的局过早推给 GPU** — `cppSolver/fast_optimal_search.inc`（L689–L696）：
   - 默认 `handoff_frontier = 4096`、`handoff_expanded = 40000`，导致大量 `40k–150k` 节点、纯 CPU 只需 10–30 ms 即可在 L3 缓存内完成的对局付出数毫秒的哈希导入与 PCIe 交接成本，拖慢了全库中位数与总耗时。
4. **页池上限过低导致难局回退 CPU** — `cppSolver/cuda/single_prover.cu`（**已前置调整，见第 2 节**）：
   - 原版 `pool_cap = 4608 MiB` 且 `page_count` 硬上限 `48000`（`24.57M` 节点），刚好低于 `hard-88`（`27.25M`）与 `hard-2516`（`24.64M`）的峰值前沿，导致难局被迫回退 CPU。
5. **Windows WDDM 显存提交污染主机内存统计与预算上限** — `cppSolver/solver.cpp`（L588–L616、L815–L856）：
   - 实测在 `warmup_cuda()` 分配 5.5 GiB 常驻显存池后，进程物理内存 `WorkingSetSize` 仅 `142.6 MiB`，但 Windows WDDM 会将整个 `cudaMalloc` 池计入进程虚拟提交 `PrivateUsage` / `PeakPagefileUsage`（瞬间暴涨至 `5,814.8 MiB`）。
   - 由于 `solver.cpp` 直接用 `PeakPagefileUsage` 上报 `first_peak_memory_bytes` / `refinement_peak_memory_bytes`，导致当前全库 5,629 局的「首轮峰值内存」「加时后峰值内存」全被污染成 `4.96–5.82 GiB`，且在常驻 worker 进程中永远不随新局复位；更严重的是 `memory_exceeded()` 用 `PrivateUsage >= memory_budget` 判定，相当于被显存池白白吃掉了 ~5.8 GiB 的 CPU 内存保护预算！

---

## 2. 已落地的前置改动（本轮请保留，勿回退）

以下改动已直接合入工作区并验证通过，请在此基础上继续优化：

1. **显存预算上限 +1 GiB（`cppSolver/cuda/single_prover.cu`）**：
   - `pool_cap` 已由 `4608 * MiB` 提升至 `5632 * MiB`（`5.5 GiB`），预留保护 `vram_reserve = 384 * MiB`。
   - `page_count` 硬上限已由 `48000` 放宽至 `96000`，`flex` 切分调整为 `7/10` 归页池、`3/10` 归追踪表（8 GiB 显卡下约 `78,489` 页 = `40.18M` 并发前沿节点 + `134.2M` 追踪条目）。
   - 如因增大 `stage_capacity`（见下节）需要微调 `80 * MiB` 固定缓冲扣除额，请确保不触发 `cudaMalloc` 失败且维持总池在 `5.5 GiB` 预算内、尽量避免难局回退 CPU。
2. **实际峰值显存统计（`stats.gpu_vram_bytes`）**：
   - `SingleSearch` 已改为统计本局实际峰值工作集显存（`peak_pages_used * PAGE_SIZE * sizeof(DevNode) + trace_used * sizeof(DevTrace) + inserted * sizeof(DepthEntry) + peak_stage_used * ...`），与 GUI 新增的「加时峰值显存」字段对应。请继续保持准确统计，不要改回恒定输出 `pool.bytes`。
3. **GUI 与看板改动（已完结，无需修改）**：
   - GUI 已将「求解结果」升级为紧凑单行流式「求解流程」，修复了下拉框宽度与系统深浅主题样式，并拆分了「加时后峰值内存」与「加时峰值显存」。
   - 看板已修复 `pythonw.exe` 无 `stderr` 崩溃问题，并严格限定仅统计 `solver_backend = 'cuda_hybrid' AND solver_memory_preset = 'perf'`。

---

## 3. 本轮性能优化改造任务（核心范围）

### 3.1 拉满单局 GPU 并行度与吞吐（`single_prover.cu` / `single_prover_kernels.cuh`）

1. **提升切片吞吐与 Block 并行度**：
   - 取消 `max_parent_slice = 8192` 的小上限，提升至 **`65536`**（或更高，受单核时间与 `stage_capacity` 约束）；起始 `parent_limit` 提高至 **`16384`**（避免前几轮白白浪费在 4–16 个 block 的小切片上）。
   - 改进 `gpu_expand_dedup` 启动粒度：将每个 512 节点的页拆分为更细粒度的 span（例如每 span 128 节点，或直接让 grid 按 `ceil(total_parents / 128)` / `128` 线程并行处理，每个线程负责 1 个父节点而非 1 个 block 独占 512 节点），确保哪怕只有 `4k–16k` 个父节点也能立刻起满 `36–128+` 个 block，打满 RTX 5060 Ti 全部 36 个 SM。
   - 相应扩大 `stage_capacity`（例如 `1u << 20` 或 `1u << 21`，约 1M–2M 暂存子节点，按需更新 `flex` 中的固定缓冲预留），避免大切片触发 `stage_used > stage_capacity` 假回退。
   - 保持 WDDM 安全红线：自适应调节 `parent_limit` 使单核保持在 `< 55 ms`（目标甜点 `8–25 ms`），避免触发 TDR。
2. **消除主机-设备同步开销与可分页拷贝**：
   - 在 `Pool` 中引入专用非阻塞 `cudaStream_t` 与 **pinned host staging buffer**（`cudaMallocHost`），用于 `spans`、小元数据、`imports`、直方图与 scatter 控制表的异步传输。
   - 合并小控制包传输（例如把 `offsets`、`list_start`、`scatter` 打包或复用 pinned buffer 连续 `cudaMemcpyAsync`），把 `cudaMemsetAsync` 放到同一 stream 上。
   - 不要在 `gpu_expand_dedup`、`gpu_finish_lb_hist`、`gpu_scatter_pages` 之间做多余的 `cudaEventSynchronize` 停顿：在同一 stream 上流水排入 kernel，只在真正需要读回 `stage_used` / `histogram` 时同步一次；仍准确记录 `gpu_max_kernel_ms`（可在同步后批量调用 `cudaEventElapsedTime`，零额外停顿！）。
   - **哈希导入加速**：`import()` 时用 pinned buffer 双缓冲或批量 `cudaMemcpyAsync` 分块导入 CPU 已有哈希表，压低 `handoff_transfer_ms`。

### 3.2 校准 CPU → CUDA 交接阈值（`fast_optimal_search.inc`）

1. 当前 `handoff_frontier = 4096`、`handoff_expanded = 40000` 明显过低。
2. 保持 `options->handoff_frontier` / `options->handoff_expanded` 为 0 时采用生产默认阈值（单测可继续显式传 `handoff_frontier = 1` 强制走 GPU）。
3. 在 **1,434 历史局** 与 **Top-30 难局** 上做受控阈值扫描（建议候选点如 `(16384, 120000)`、`(24576, 160000)`、`(32768, 200000)`、`(49152, 250000)` 等），依据实测配对数据选定唯一生产默认阈值：
   - 既让 `<100k` 节点的快局留在 CPU L3 内零开销秒解（中位数与纯 CPU 持平甚至无明显回退）；
   - 又让所有中难局与怪兽局及时切换至 GPU，在总耗时与长尾（P95 / P99 / Max）上大幅领先 10 核纯 CPU！

### 3.3 剥离 WDDM 显存提交对主机内存统计与预算的污染（`solver.cpp` / `fast_optimal_search.inc`）

1. **隔离 CUDA 常驻池的 WDDM 提交基线**：
   - 在 `process_memory()` 中补采 `memory.WorkingSetSize`（物理常驻内存，WDDM 不会把独立显存算进去）。
   - 在 `shenzhen_cuda_warmup()` 及首次创建常驻显存池（`prove`）前后记录 `PrivateUsage` 增量作为 `cuda_wddm_commit_bytes`（在 `shenzhen_cuda_shutdown()` 时清零），得到纯主机提交内存 `cpu_committed = committed > cuda_wddm_commit ? committed - cuda_wddm_commit : working_set`。
2. **修复 `memory_exceeded()` 主机内存保护**：
   - 改用 `cpu_committed >= memory_budget` 判断是否触及主机内存上限，避免 5.5 GiB 显存池挤占 8 GiB 主机内存预算导致难局 CPU 续证误报 `MEMORY_LIMIT`。
3. **修复逐局独立的主机峰值内存统计（`first_peak_memory_bytes` / `refinement_peak_memory_bytes`）**：
   - 不再读取进程终身单调不减且包含 WDDM 显存提交的 `PeakPagefileUsage`。
   - 改为在每局内部独立追踪本局 Phase 1（首轮搜索表释放前）与 Phase 2（展开循环及 `release_cpu` / 哈希表释放前）的纯主机内存峰值（`max(working_set, cpu_committed)` 或 `cpu_committed`），使：
     - 常驻 worker 连续跑 5,600+ 局时，每局内存峰值彼此独立，不被上一局高水位污染；
     - 主机 RAM（几十至几百 MiB）与 GPU 显存（`stats.gpu_vram_bytes`）彻底分离，GUI 与看板的「加时前/后峰值内存」直方图恢复真实分布。
   - 补充单元测试验证：`warmup_cuda()` 后求解简单局，`first_peak_memory_bytes` 与 `refinement_peak_memory_bytes` 均不得包含 5+ GiB 的 WDDM 显存池提交（应 `< 512 MiB`）。

### 3.4 严格编译与产物部署

- 重新编译并部署 `shenzhen_solver.dll`（Release，MinGW `x86-64-v3` 或与现有生产一致的最高性能配置）与 `shenzhen_cuda_prover.dll`（CUDA Release `sm_120`，静态链接 cudart）到 `shenzhenIO/cppSolver/build/`。
- 验证 PE 导入表：`shenzhen_solver.dll` 仍无任何 CUDA 依赖，`shenzhen_cuda_prover.dll` 无动态 `cudart64_*.dll` 依赖。

---

## 4. 性能验收标准与强制全库 5,600+ 局复测

严格遵守 [benchmarking.md](benchmarking.md) 规范（单调时钟仅计单局求解内部耗时、逐局隔离不并行、保留逐局 JSONL 原始数据、同机同批同条件配对比较）。

### 4.1 基准集配对验收门槛

1. **Top-30 难局（60 s 预算，单局串行）**：
   - `CUDA 混合 + 高性能版` 总耗时须**显著优于** `纯 CPU + 高性能版`（目标至少快 **`2.5×` 以上**，向 v2 单槽的 `3×–4×` 看齐）。
   - `hard-88`、`hard-2516` 及绝大部分 Top-30 难局须 **纯 GPU 完成（`gpu_fallback = 0`）**，单局耗时预期降至 **3–8 s** 量级。
   - **0 mismatch**，全部路线经独立规则校验器复核，最大单核耗时 `< 55 ms`。
2. **1,434 历史局（20 s 与 60 s 预算，单局串行）**：
   - `CUDA 混合 + 高性能版` 总耗时须**明确快于** `纯 CPU + 高性能版`（消除此前的 `+13.4%` 倒挂，并追求整体明显提速）。
   - 中位数耗时与纯 CPU 接近（无明显倒挂），P95 / P99 / Max 显著缩短。
   - `低内存版`（`CPU 省内存` 与 `CUDA 混合省内存`）同样完成配对验证，确认 **0 mismatch**。
3. **全套单元测试**：
   - `python -m unittest discover -s tests -v` 全绿（含移除 `shenzhen_cuda_prover.dll` 后的纯 CPU 降级测试）。

### 4.2 全量数据库（5,600+ 局）备份与覆写

因求解器性能与交接策略发生变化，本轮**必须**对正式历史数据库执行全量复测并更新：

1. 先完整备份 `shenzhenIO/.local-data/stats.sqlite3` 至 `shenzhenIO/.local-data/archives/<timestamp>-before-hybrid-v2-tuning/stats.sqlite3`。
2. 使用最新编好的 `shenzhen_solver.dll` + `shenzhen_cuda_prover.dll`，以 **`cuda_hybrid + perf`（20 s 生产预算）** 对数据库中全部 5,629 个（含当前全量活跃）牌局逐局串行复测，独立校验每条路线。
3. 使用 `apply_replay_to_deals.py` 覆写 `deals` 表的计时与元数据字段（`solver_backend='cuda_hybrid'`、`solver_memory_preset='perf'`、`used_gpu`），确认与前一版数据库及历史最优步数 **0 冲突**。
4. 将本轮所有逐局原始数据存入 `.local-data/experiments/<timestamp>-hybrid-cuda-v2-tuning/`，并将完整配对对比报告归档至 `shenzhenIO/archives/experiments/<timestamp>-hybrid-cuda-v2-tuning/README.md`（不覆盖旧实验报告）。
