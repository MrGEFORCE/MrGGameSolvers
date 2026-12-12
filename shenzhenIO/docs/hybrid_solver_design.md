# 生产版单局混合求解器（CPU / CUDA 融合 + 内存双预设 + GUI 集成）设计规范

本文档定义实时生产环境（GUI / `shenzhen_solver.dll`）的**单局 CPU→CUDA 混合求解器融合方案**、**高性能 / 省内存双预设**、**启动期 CUDA 自动检测与 GUI 交互**，以及**严格单局回测与数据库备份覆盖验收规范**。

> **为什么不复用批处理 `cuda_batch_prover.cu`？**
> 离线批处理工具（[cuda_batch_prover.cu](../cppSolver/cuda/cuda_batch_prover.cu)）面向多局吞吐，包含多槽轮转、跨局分桶与离线 CPU 尾局队列；而实时生产环境**一次只解一局**，核心目标是**零非 NVIDIA 机器依赖、简单局零 GPU 启动延迟、难局无缝切卡并吃满整张显卡、随时响应 F9 取消与 2,000 ms 生产预算**。因此必须将可复用 GPU 基础原语抽离共用，并为单局生产求解器单独编写独立模块。

---

## 1. 模块拆分与伴随 DLL 架构（保障无 CUDA 电脑零崩溃）

为了既保留现有纯 CPU 生产库（MinGW `-march=x86-64-v3`）的极致单核延迟，又确保在**没有安装 CUDA Toolkit 或没有 NVIDIA 显卡的电脑上也能正常启动和运行**，采用**主 DLL + 可选 CUDA 伴随 DLL 动态加载**架构：

```
shenzhenIO/cppSolver/
├── solver_api.h                   # 扩展向后兼容 C ABI（选项结构体、CUDA 探测/预热/释放）
├── solver.cpp                     # 主生产 DLL（纯 CPU，零 CUDA 静态依赖；动态 LoadLibrary 加载伴随 DLL）
├── fast_state.inc                 # CPU/GPU 单一事实来源 POD 状态与非递归环打包（已就绪）
├── fast_optimal_search.inc        # CPU Phase 1 + Phase 2（支持 Perf / LowMem PEA* 及向 GPU 无损交接）
├── CMakeLists.txt                 # 增加可选目标 shenzhen_cuda_prover（SHARED）
└── cuda/
    ├── gpu_core.cuh               # 【新增共用】从 batch_kernels.inc 抽出的公共 GPU 原语
    ├── cuda_batch_prover.cu       # 【保留】离线多局批处理工具，改 include gpu_core.cuh
    ├── single_prover_api.h        # 【新增】主 DLL 与 CUDA 伴随 DLL 的纯 C ABI 交接契约
    ├── single_prover_kernels.cuh  # 【新增】单局专用 Kernel（无 slot 维度；支持 Perf 与 Base-LB PEA*）
    └── single_prover.cu           # 【新增】单局常驻显存控制器，编译为 shenzhen_cuda_prover.dll
```

### 关键构建与链接约束
1. **`shenzhen_solver.dll` 严禁静态链接 `cudart`**：继续保持现有纯 CPU 构建与导出兼容，所有旧 `shenzhen_solve*` 函数行为不变。
2. **`shenzhen_cuda_prover.dll` 静态链接 `cudart_static.lib`**：使用 MSVC + CUDA 12.8（`nvcc`，`-arch=sm_120` 并保留 PTX `compute_120`），只需本机有 NVIDIA 驱动即可加载，不强制要求用户 PATH 里带 `cudart64_12.dll`；编译产物自动复制到 `shenzhen_solver.dll` 同目录（`cppSolver/build/`）。
3. **安全动态探测流程（`shenzhen_cuda_probe`）**：
   - 主 DLL 通过 `GetModuleHandleExW` 定位自身目录，尝试 `LoadLibraryW(L"<same_dir>\\shenzhen_cuda_prover.dll")`；
   - 解析 4 个 C 函数：`scuda_probe`、`scuda_warmup`、`scuda_prove_from_handoff`、`scuda_shutdown`；
   - `scuda_probe` 检查是否有 CUDA 设备、是否支持伴随库中的 `sm_120` SASS 或 `compute_120` PTX，以及当前可用显存是否至少为 1.5 GiB。
   - 任一步失败均静默返回 `available = 0` 并填充可读 `reason` 字段（如 `"未找到 shenzhen_cuda_prover.dll"` / `"未检测到支持 CUDA 的显卡"` / `"可用显存不足"`），绝不抛出致命异常。

---

## 2. 单局 CPU → CUDA 混合切换阈值与无损状态转移设计

### 2.1 切换阈值的实证依据与精确规则

根据 [CUDA v2 分层验收实验](../archives/experiments/20261211-011500-cuda-v2-gpu-resident/README.md) 的实测数据：
- 展开量 `< 10 万` 节点（约占全部牌局的 **60%–65%**）：CPU 全程命中 L3 缓存（6–45 ms），GPU 因窄层启动开销反而慢（25–120 ms）；
- 展开量 `~18–20 万` 节点：GPU 反超；
- 展开量 `100 万–3,156 万` 节点：GPU 稳态提速 **`4.0×–5.6×`**。

因此采用**「CPU 过窄层 → 树宽爆发瞬间无缝交接 GPU」**策略：
- **Phase 1（可解性判别与首解搜索）**：保持在 CPU 上执行（中位 `< 1 ms`，49 局无解总计仅 1.45 s，无需碰 GPU）。
- **Phase 2（最优性证明）的动态切换点**：CPU 端按 `(f_cur, g_cur)` 正常起步展开；**每次进入一个新层 `(f_cur, g_cur)` 前**检查是否同时满足以下全部条件：
  1. 用户选择 `SHENZHEN_BACKEND_CUDA_HYBRID` 且 CUDA 可用；
  2. 当前剩余预算时间 `>= 120 ms`（避免还剩 20 ms 超时时白做交接）；
  3. **树宽 / 工作量触发条件（任一满足即切换）**：
     - 当前待展开层宽度 **`frontier.size() >= handoff_frontier`**（默认 **`4,096`**，相当于 8 个满载 512 节点 Block，足以立刻喂饱 SM）；**或**
     - 累计展开 **`total_expanded >= handoff_expanded`**（默认 **`40,000`**）且当前层 **`frontier.size() >= 1,024`**。
- **效果**：
  - 65% 的简单局在到达阈值前就已经在 CPU 上 **5–30 ms 证完退出，0 次 CUDA 调用**；
  - 35% 的中高难局由 CPU 在 ~10–25 ms 内剥掉顶部窄层，在层宽刚好突破 4,096 的瞬间切入 GPU，把全部宽层（几十万～三千万节点）交给 RTX 5060 Ti 以 4×–5.6× 速度清扫。
- **阈值可配与实证微调**：`handoff_frontier` 与 `handoff_expanded` 通过 `ShenzhenSolveOptions` 暴露（传 `0` 取默认值），实施后应在历史库抽取的代表性子集上对 `{2048, 4096, 8192}` 与 `{20000, 40000, 80000}` 做快速扫描，锁定端到端总耗时最低的实测甜点。

### 2.2 CPU → GPU 无损内存与状态转移协议（交接开销 `< 0.5 ms`，零重复计算）

切换发生在 `(f_cur, g_cur)` 层边界（上一层已完全归并、本层尚未展开），此时 CPU 状态体量极小（哈希表通常仅 `4万–10万` 条 ≈ `1–1.6 MiB`，活跃桶仅 `1万–4万` 节点 ≈ `0.6–2.2 MiB`），一次性无损移交 GPU，**不丢弃 CPU 已展开的任何一层工作**：

1. **哈希表无损移交（`FlatDepthTable` → GPU `d_table`）**：
   - CPU 遍历 1,024 个分片，将所有非空 `(h1, h2_depth)` 压平到连续数组 `HandoffHashEntry[]`（16 B/条，约 `1.2 MiB`）；
   - 上传至 GPU 临时缓冲后，由 1 趟 `gpu_import_hashes` Kernel（`< 0.05 ms`）写入带当前 `gen` 版本号的 GPU 哈希表 `d_table`（将 `h2` 低 16 位替换为 `(gen << 7) | depth_plus_1`，保持 112-bit 哈希安全且无需 `cudaMemset` 清表）。
2. **活跃 Frontier 桶无损移交（`global_buckets` → GPU `d_pages`）**：
   - CPU 仅打包 `f ∈ [f_cur, known_upper - 1]` 范围内所有非空 `(f, g)` 桶（从当前 `(f_cur, g_cur)` 开始），转成扁平 `DevNode[]` 数组及对应的 `(f, g, offset, count)` 桶描述符上传至 GPU 分页池 `d_pages`（约 `1.5 MiB`，`< 0.15 ms`）。
3. **父链零上传拼接（`CPU_TRACE_BIT = 0x80000000u`）**：
   - **CPU 端已产生的 `traces` 留在主机内存，完全不上传 GPU**；
   - 打包移交节点时，将每个节点的 `DevNode.trace` 设为 `cpu_flat_trace_id | 0x80000000u`（先将多 worker 的 CPU `traces` 按需要仅保留有效索引或压平成 31-bit 扁平 `uint32_t`）；
   - GPU 后续新生成的 `DevTrace` 索引为 `1 .. traces_cap`（最高位为 `0`），其 `parent` 可自然指向另一个 GPU Trace（最高位 `0`）或交接前的 CPU Trace（最高位 `1`）；
   - 一旦 GPU 找到更短最优解，`gpu_extract_path` 沿 `DevTrace` 回溯直到 `cur == 0` 或 `(cur & 0x80000000u) != 0`，回传这十几步 GPU 后缀动作（`< 100 B`），主机端再从 `cur & ~0x80000000u` 接上 CPU 前缀动作，**零额外显存、100% 完整路径可独立回放校验**！
4. **主机内存即时释放与显存复用**：
   - 上传完成后、启动 GPU 主循环前，CPU **立即释放 `FlatDepthTable` 与 `global_buckets`**（仅留几 MiB 的 `traces`），避免主机内存与显存双份驻留；
   - GPU 端使用**进程级常驻显存池和 9-bit Generation Tag**。首次 `warmup` 或首次切换时，按可用显存选择 `2^27`、`2^26` 或 `2^25` 条目的哈希表，显存池总量不超过 4.5 GiB 和可用显存减 512 MiB 中的较小值。普通换局只递增版本号。首次分配和 511 代回绕时按 64 MiB 分块清表。
5. **随时取消、TDR 防护与异常兜底**：
   - GPU 按 `≤ 65,536` 父节点/切片循环推进，每次切片（`~10–25 ms`，远低于 2,000 ms WDDM TDR）结束后在主机端检查 `cancel(context)` 与 `deadline`；
   - 若单局触及显存、表、页或探测上限，或者遇到 CUDA 运行时错误，先保留 GPU 已找到的更优路线。返回 `SHENZHEN_CUDA_FALLBACK` 前释放常驻显存池，使 CPU 兜底阶段重新获得 WDDM 计入进程提交内存的额度。CPU 使用剩余预算继续证明。

---

## 3. 双内存预设定义（高性能版 vs. 省内存版）

两种预设在**任意牌局上保证 100% 相同的全局最优步数与严格无解判定**，区别仅在时间/内存权衡：

| 内存预设 | 枚举值 | CPU 端算法 | GPU 端算法（单局） | 适用场景与实测特征 |
| --- | --- | --- | --- | --- |
| **高性能版（默认）** | `SHENZHEN_MEM_PERF = 0` | 现行全展开 `fast_prove_optimal`（去重优先两阶段下界） | 全展开三段式全显存常驻（Kernel 1 展开+去重 → Kernel 2 压实 0-buffer+环打包 → Kernel 3 散射） | 速度最快；8 GB 显存下已可装下万局最难局（5,585 万哈希仅占 ~1.6 GiB） |
| **省内存版** | `SHENZHEN_MEM_LOW = 1` | **Full PEA\***（按需部分展开：仅发射 `f_child == f_cur`，高 `f` 父节点延迟唤醒） | **Base-LB PEA\***（仅在 Kernel 1 寄存器内按 `g + h_base > f_cur` 推迟父节点，不写入显存暂存区与哈希表，保持 Kernel 2 环打包严格在去重之后、零 Warp 分化） | CPU 实测砍掉 **38%–49% 哈希内存**与 **34%–45% 活跃桶**；GPU 显著降低显存峰值与 GDDR7 写入带宽，适合低显存（4–6 GB）或小内存笔记本 |

> **GPU 省内存版（Base-LB PEA\*）单局特化说明**：在 `single_prover_kernels.cuh` 中，仅当 `low_memory == true` 时在 Kernel 1 追踪每父节点的 `min_deferred_f`：遇到 `g + h_base > f_cur` 直接更新 `min_deferred_f` 并 `continue`（不写 `d_stage`、不插 `d_table`）；循环结束后若 `min_deferred_f < cur_cap`，把父节点自身写入 `deferred_self` 暂存区并散射回 `(min_deferred_f, g_cur)` 页。数学正确性与 CPU PEA\* 完全等价（依赖已 Lean 机检的 `h` 一致性与 `h_base <= h`）。

---

## 4. C ABI 扩展规范（[solver_api.h](../cppSolver/solver_api.h)）

全部旧接口保持原样（默认等价于 `CPU + 高性能` 或由新接口接管，**建议旧接口默认保持纯 CPU 以确保历史基准脚本零行为漂移**，新功能统一走 `shenzhen_solve_with_options`）：

```c
enum ShenzhenBackend {
    SHENZHEN_BACKEND_CPU = 0,
    SHENZHEN_BACKEND_CUDA_HYBRID = 1
};

enum ShenzhenMemoryPreset {
    SHENZHEN_MEM_PERF = 0,
    SHENZHEN_MEM_LOW = 1
};

typedef struct ShenzhenSolveOptions {
    uint32_t struct_size;       /* 必须设为 sizeof(ShenzhenSolveOptions) */
    uint32_t backend;           /* ShenzhenBackend */
    uint32_t memory_preset;     /* ShenzhenMemoryPreset */
    uint32_t handoff_frontier;  /* 0 = 默认 4096 */
    uint32_t handoff_expanded;  /* 0 = 默认 40000 */
    uint32_t refinement_cap_ms; /* 0 = 默认生产上限 2000 ms；0xFFFFFFFF = 不限加时（受总 timeout_ms 约束） */
} ShenzhenSolveOptions;

typedef struct ShenzhenCudaInfo {
    uint32_t available;         /* 1 = 可用，0 = 不可用 */
    uint32_t compute_major;
    uint32_t compute_minor;
    uint64_t total_vram_bytes;
    uint64_t free_vram_bytes;
    char device_name[128];
    char reason[128];
} ShenzhenCudaInfo;

typedef struct ShenzhenHybridStats {
    uint32_t used_gpu;          /* 1 = 本局触发了 GPU 交接，0 = 纯 CPU 完成 */
    uint32_t gpu_fallback;      /* 1 = GPU 触发上限后回退 CPU */
    double cpu_pre_handoff_ms;  /* 交接前 CPU 展开耗时 */
    double handoff_transfer_ms; /* CPU -> GPU 上传与导表耗时 */
    double gpu_search_ms;       /* GPU 阶段搜索耗时 */
    uint64_t gpu_hash_entries;  /* GPU 表最终唯一状态数 */
    uint64_t gpu_vram_bytes;    /* GPU 显存池分配量 */
    double gpu_max_kernel_ms;   /* 单个 Kernel 的最大 CUDA event 耗时 */
} ShenzhenHybridStats;

SHENZHEN_API int SHENZHEN_CALL shenzhen_cuda_probe(ShenzhenCudaInfo* info);
SHENZHEN_API int SHENZHEN_CALL shenzhen_cuda_warmup(void);
SHENZHEN_API void SHENZHEN_CALL shenzhen_cuda_shutdown(void);

SHENZHEN_API int SHENZHEN_CALL shenzhen_solve_with_options(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, const ShenzhenSolveOptions* options,
    ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details,
    uint64_t* refinement_hash_entries, ShenzhenSearchTrace* trace,
    ShenzhenHybridStats* hybrid_stats);
```

---

## 5. Python 绑定、常驻隔离 Worker 与 GUI 改造

### 5.1 `cppSolver/solver_dll.py`
1. **新增枚举与数据类**：`Backend(IntEnum)`（`CPU = 0`, `CUDA_HYBRID = 1`）、`MemoryPreset(IntEnum)`（`PERF = 0`, `LOW = 1`）、`CudaInfo`、`HybridStats`（挂到 `SearchMetrics` 或 `Result.hybrid`）。
2. **`probe_cuda(dll_path)`**：在独立短命子进程中调用 `shenzhen_cuda_probe` 并返回 `CudaInfo`（防止异常显卡驱动在启动阶段拖垮 GUI 主进程）。
3. **`WatchedSolver` 升级为「可常驻隔离 Worker」**：
   - **关键痛点修复**：当前 `WatchedSolver.solve` 每解 1 局就重启一次 `python.exe` 子进程。如果启用 CUDA，每局重开进程会反复付出 `~100 ms` CUDA 上下文初始化与显存分配开销！
   - **改进方案**：`WatchedSolver(path, backend=..., memory_preset=..., persistent=None)` 在 `CUDA_HYBRID` 下默认启用**会话级常驻监督子进程**（stdin/stdout 按行收发 JSONL 请求/响应）：
     - 会话开始时启动一次子进程并自动调用 `shenzhen_cuda_warmup()`（耗时 ~100 ms，整场会话只付一次）；
     - 每局结束后子进程保持常驻，下一局 **0 ms** 冷启动；
     - 遇到 `stop` 取消、看门狗超时或子进程异常退出时，立即 `kill()` 并在需要时自动拉起新子进程，**100% 保持原版进程隔离安全性**；
     - 提供 `close()` 方法（由 `Worker` 在 `finally` 块调用，退出时触发 `shenzhen_cuda_shutdown()` 优雅释放显存）。

### 5.2 `gui_app/window.py` 与 `gui_app/play_session.py`
1. **启动期自动检测 CUDA**：
   - `Window.__init__` 在启动 `HistoryLoader` 的同时，启动轻量后台线程 `CudaProbeLoader(QThread)` 调用 `probe_cuda(self.dll)`，避免阻塞界面打开。
2. **新增两个下拉选择框（`QComboBox`）**，放置在顶部控制面板（`controls` 栏，位于「固定局数 / 无尽模式」与「仅判有解 / 开始 / 停止」按钮之间，样式统一遵循现有绿色系圆角风格）：
   - **求解引擎下拉框（`self.backend_combo`）**：
     - 选项：`CUDA 混合`（数据值 `Backend.CUDA_HYBRID`）、`纯 CPU`（数据值 `Backend.CPU`）；
     - 探测结果显示 **支持 CUDA**：启用下拉框，**默认选中 `CUDA 混合`**，ToolTip 显示显卡型号与可用显存（如 `NVIDIA GeForce RTX 5060 Ti · 8.0 GiB`）；
     - 探测结果显示 **不支持 CUDA**：强制选中 `纯 CPU` 并**禁用该下拉框**（`setEnabled(False)`），ToolTip 显示不可用原因。
   - **内存预设下拉框（`self.memory_combo`）**：
     - 选项：`高性能版`（`MemoryPreset.PERF`）、`省内存版`（`MemoryPreset.LOW`）；
     - 始终可用，**默认选中 `高性能版`**，ToolTip 简述两种预设的时间/内存权衡。
   - **默认组合**：支持 CUDA 时为 **`CUDA 混合 + 高性能版`**；不支持 CUDA 时为 **`纯 CPU + 高性能版`**。
   - 会话运行期间（`self.worker is not None`）锁定两个下拉框禁止中途误切；停止后恢复可用状态（仍尊重 CUDA 可用性）。
3. **日志与界面反馈**：
   - `Worker` 将选定的 `(backend, memory_preset)` 传入 `WatchedSolver` 并写入 `RunLog` 的 `session_start` 与每局 `solve_result` 事件（含 `solver_backend`、`solver_memory_preset`、`used_gpu`、`gpu_search_ms`、`handoff_transfer_ms`）；
   - `DealStatistics` 的 ToolTip 与状态栏可顺带展示本局实际执行路径（如 `纯 CPU` 或 `CPU → CUDA 混合`）。

### 5.3 数据库字段扩展（支持多配置混装时的同档筛选与对比）

为支持未来 `stats.sqlite3` 长期混装不同后端与内存预设的对局记录并随时按同档快速抽样对比，在 [storage/timing_history.py](../storage/timing_history.py) 的 `deals` 表中通过现有幂等 `ALTER TABLE` 机制新增以下字段：

| 字段名 | SQLite 类型 | 取值规范 | 语义 |
| --- | --- | --- | --- |
| `solver_backend` | `TEXT` | `'cpu'` / `'cuda_hybrid'`（历史旧记录回填或留空时视为 `'cpu'`） | 用户/批次**所选择的求解后端**（是否启用 CUDA 混合求解器） |
| `solver_memory_preset` | `TEXT` | `'perf'` / `'low_memory'`（历史旧记录回填或留空时视为 `'perf'`） | 用户/批次**所选择的性能/内存档位**（高性能版 vs. 省内存版） |
| `used_gpu` | `INTEGER` | `0` / `1` / `NULL`（补充观测列） | 本局在执行期**是否实际触发了 CPU→GPU 交接**（区分“选了混合但简单局纯 CPU 结束”与“真正切卡”） |

同步落点：
1. **`storage/timing_history.py`**：
   - `History.__init__` 幂等补列 `solver_backend TEXT`、`solver_memory_preset TEXT`、`used_gpu INTEGER`；
   - `History.record` 与 `import_logs`（从 `events.jsonl` 导入 `deal_end` / `solve_result` / `session_start`）自动写入这三个字段；旧日志缺失时保持兼容（`NULL` 或在显式覆盖时写入明确值）。
2. **`storage/run_log.py` & `gui_app/play_session.py`**：
   - `DealTrace` 记录 `solver_backend`、`solver_memory_preset`、`used_gpu`，随 `deal_end` 与入库同步落盘。
3. **`cppSolver/benchmarks/backtest_history.py` & `apply_replay_to_deals.py`**：
   - 回放产出的 `replay.jsonl` 每行明确带上 `solver_backend`、`solver_memory_preset`、`used_gpu`；
   - `apply_replay_to_deals.py` 覆盖 `deals` 表时同步更新这三个字段（含 `SOLVED` 与 `NO_SOLUTION` 两条分支），确保覆盖后的活跃库每一局都有清晰的配置标签，后续只需 `WHERE solver_backend = 'cuda_hybrid' AND solver_memory_preset = 'perf'` 即可秒级切出同档数据做对比。

---

## 6. 严格单局回测、数据库备份覆盖与性能比对验收规范

所有性能数据严格遵循 **[性能回测与计时口径规范](benchmarking.md)**：

### 6.1 第一关：正确性与单局 4 组合严格配对回测（1,434 真实历史库 + Top-30 极难局）
1. **单局隔离与计时口径**：
   - CUDA 进程在循环外执行一次 `shenzhen_cuda_warmup()`，单独记录 `cuda_setup_ms`。纯 CPU 组合使用从未加载 CUDA 的监督进程。WDDM 会将常驻显存部分计入进程提交内存，隔离进程可使 CPU 组获得完整的独立内存额度。
   - 串行逐局调用 `shenzhen_solve_with_options`，单调时钟 `steady_clock` 仅包裹核心求解（含可能的 CPU→GPU 交接），每局独立重置状态与生成版本号、不复用任何跨局缓存、不做局间并行；
   - 分别在 **生产 2,000 ms 加时上限** 与 **无限制精确证明（60 s）** 两种预算下，对 1,434 真实历史库（及 `hard_benchmark_100.jsonl` 前 30 局）跑完 4 组配对：
     1. `CPU + 高性能`（旧生产基线）
     2. `CPU + 省内存 (Full PEA*)`
     3. `CUDA 混合 + 高性能`（新默认生产组合）
     4. `CUDA 混合 + 省内存 (Base-LB PEA*)`
2. **硬性验收红线**：
   - 全部 1,434 局（1,385 有解 + 49 无解）与 Top-30 极难局在 4 种组合间 **0 偏差（最优步数与无解判定 100% 一致）**；
   - 100% 获胜路径通过独立规则回放校验；
   - 无 CUDA 环境模拟测试（移除/重命名 `shenzhen_cuda_prover.dll` 后运行全部 30+ 项单元测试与 GUI 探测）确认 0 崩溃且自动回落纯 CPU；
   - 补充覆盖新 C ABI、`WatchedSolver` 常驻/异常重启、GUI 控件默认态与降级态的单元测试。

### 6.2 第二关：全量活跃数据库备份、生产回测与覆盖
1. 扩展 [backtest_history.py](../cppSolver/benchmarks/backtest_history.py) 支持 `--backend` 与 `--memory-preset` 参数，使用新默认组合 **`CUDA 混合 + 高性能版`**（生产 2,000 ms 加时上限）对活跃库 `stats.sqlite3` 中全部有开局牌面（`5,601+` 局）执行串行单局生产回放，逐局原始结果落盘至 `.local-data/experiments/<时间戳>-hybrid-cuda-production/replay.jsonl`。
2. 调用 [apply_replay_to_deals.py](../cppSolver/benchmarks/apply_replay_to_deals.py) 自动将原 `stats.sqlite3` 备份至 `.local-data/archives/` 后覆盖 `deals` 表求解指标（并同步写入 `solver_backend = 'cuda_hybrid'`、`solver_memory_preset = 'perf'` 与每局实测 `used_gpu`），重新验证看板与历史统计加载无误。
3. 新建独立归档报告 `shenzhenIO/archives/experiments/<时间戳>-hybrid-cuda-production/README.md`（不覆盖旧报告），完整呈现：
   - 4 组预设在 1,434 局与 Top-30 极难局上的配对耗时（总耗时、中位、P95、P99、最难单局、2,000 ms 最优证明率）、GPU 交接率、平均交接延迟与峰值内存/显存对比；
   - 活跃数据库覆盖前后的对比摘要与备份路径；
   - 同步更新 `archives/README.md` 与 `docs/experiments.md`。
