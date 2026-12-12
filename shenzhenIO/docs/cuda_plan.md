# CUDA 并行加速设计方案（实证驱动的两阶段落地规范 · RTX 5060 Ti 8 GB）

本文记录 SHENZHEN I/O 纸牌最优解搜索的 CUDA 并行化研发原则、硬件约束、与最新 CPU 引擎的数学等价性要求及两阶段实证路线。

> **生产版单局融合落地规范**：已完成阶段一/阶段二核心性能验证（见 [CUDA v2 全显存常驻验收](../archives/experiments/20261211-011500-cuda-v2-gpu-resident/README.md)，1,434 局 64.86 s / 千万级难局 4.1×–5.6×），面向实时 GUI 与 `shenzhen_solver.dll` 的单局 CPU→CUDA 动态切换、伴随 DLL 隔离、高性能/省内存双预设与数据库回测覆盖方案详见 **[hybrid_solver_design.md](hybrid_solver_design.md)**。

---

## 1. 核心指导原则：拿数据说话，先高并发吞吐、再分层单局优化

CPU 与 GPU 在核心数、缓存层级、分支预测与显存带宽上的机制差异极大，难以仅靠纸面模型准确预测真实牌局上的加速比与临界点。因此本项目**不急于直接打造面向单牌局的通用 CUDA 生产库**，而是坚持**实证驱动、分两阶段推进**：

| 阶段 | 核心目标 | 资源分配思路 | 关键产出 |
| --- | --- | --- | --- |
| **阶段一：高并发流式吞吐引擎** | 用大样本真实/合成牌局把 GPU 端到端跑通，验证 100% 最优性零偏差，并**测绘不同难度档位下 GPU vs. CPU 的真实吞吐曲线** | **流式多局合批（Continuous Stream）**：64–256 局常驻活跃槽位，做完一局即刻补入新局，天然填满全部 SM；极端长尾局按阈值迁出，避免单局拖垮整批 | 端到端零偏差验证报告、分难度档位（按展开节点 / $f$ 层宽）的 CPU vs. GPU 实测对比数据、10 万级精确最优解语料 |
| **阶段二：按难度分层的单局专精架构** | 基于阶段一测出的真实数据边界，**仅针对展开树够宽的中高难单局**设计独立的单局资源分配策略，而非复刻高并发版配置 | **单局独占全卡核心**：树窄/浅层由 CPU 或小 Block 快速跳过，一旦单局 Frontier 展开变宽（例如 $\ge 10^4\text{–}10^5$ 节点），将全卡 SM、显存带宽与独占去重表倾泻到该单局的宽层展开中 | 面向 `hard_benchmark_100.jsonl` 千万级难局的实测单局加速比、CPU/GPU 动态路由切换阈值 |

### 当前 CPU 实测基线（对照标尺）

经过 POD 状态机、Lean 4 机检数学优化（B1 强制收集 + P1-B 精确环打包 + 纯字牌跨列环 + 静态 `+1` 兜底）与 CPU 热路径收官优化（见 [终版数学+热路径实验](../archives/experiments/20261209-205500-final-math-perf/README.md) 与 [10 万/1 万局统计普查](../archives/experiments/20261210-225000-deal-randomness-and-census/README.md)），当前 10 逻辑核 CPU 基线如下：

- **1,434 局历史库精确最优证明**：**164.80 秒（2.75 分钟）**，均值 115 ms，中位 30.83 ms；
- **100,000 局纯均匀可解率普查（10 路局级并行）**：**136.98 秒（2.28 分钟）**，0 超时；
- **10,000 局纯均匀 100% 精确最优证明（含 31 局 10 核补证）**：**~21 分钟**，0 未证；
- **Top 0.3% 极难单局（1,000 万～3,156 万展开节点）**：单局 **5 ~ 17 秒**（如 `idx=3284` 14.3 s、`idx=88` 16.7 s）。

---

## 2. 本机目标硬件与 Windows WDDM 硬约束

实施前必须严格针对当前开发机实测环境设计：

- **GPU**：NVIDIA GeForce **RTX 5060 Ti（8 GB GDDR7，Blackwell `sm_120`）**，驱动 CUDA UMD 13.4。
- **编译器**：CUDA 12.8 `nvcc`（`$env:CUDA_PATH\bin\nvcc.exe`，原生支持 `-arch=sm_120`）。
- **显存硬预算（不是 12 GB）**：总显存 **8,151 MiB**，Windows WDDM 接显示器（`Disp.A = On`）下桌面常驻占用约 2.0–2.6 GiB，**安全可用显存预算上限默认控制在 4.5 ~ 5.0 GiB**（支持参数覆盖并实时检测 `cudaMemGetInfo`，逼近上限时安全迁出/回退 CPU `fast_prove_optimal`）。
- **Windows WDDM TDR 2 秒内核超时红线**：接显示器的 WDDM GPU 上，**单次 Kernel 执行超过 ~2 秒会触发 Windows TDR 重置显卡驱动**。
  - **强制要求**：所有大层展开、排序、去重必须按块切片（单批处理 `≤ 1M ~ 2M` Frontier 节点后返回 Host 检查），确保任意单次 Kernel 耗时严格控制在 **< 200 ms**。

---

## 3. 与现行 C++ 引擎的算法等价性与搜索树瘦身要点

GPU 端必须与当前 `HEAD` 保持**数学与搜索树级等价**，禁止退回早期简化下界；同时优先吸收 10,000 局统计普查与「科赫雪花式选择性前沿」思路带来的显存瘦身机制：

1. **单一事实来源 POD 规则**（[fast_state.inc](../cppSolver/fast_state.inc)）：
   - `FastState`、`FastAction`、编译期查表、`fast_auto_reduce`、`fast_generate_moves`（含 4 条对称消除）、`fast_apply_move`、`fast_blocked_without_buffer` 加 `SHENZHEN_HD`（`__host__ __device__`）宏共用，查表进 `__constant__`。
2. **必须同步的最新 Lean 认证优化**：
   - **Phase 2 B1 宏步强制提交（`fast_reduce_optimal`）**：每条宏边代价为 `1 + n_b1_commits`（`k ∈ {0, 1, 2, 3}`），写入 `(f_next, g + 1 + k)` 桶。
   - **完整容许下界（`fast_lower_bound`）**：基础项 $D(s) + R(s)$ + **精确环打包（含低点数环、字牌-数字环与纯字牌 2/3 列跨列环）** + **静态 `+1` 兜底**。
   - **两阶段去重优先求值（Dedup-Before-LB）**：先做增量列多重集 128-bit 指纹与去重，**仅对真正新入表的状态**计算完整环打包下界，避免对 ~75%–80% 重复子节点浪费算力。
3. **Phase 1.5 上界收紧（多前沿 / 科赫雪花式试探）**：
   - 10,000 局普查显示 Phase 1 首解均值 31.86 步、精确最优均值 21.80 步（平均虚高 **+10.06 步**，极难局如 `idx=88` 虚高 **+19 步**）。过宽的初始上界 $U$ 会把大量无用的高 $f$ 桶塞满 8 GB 显存。
   - 进入精确证明前，在 CPU 上花 **2–5 ms** 运行轻量多前沿择优试探（如小宽度 Beam / 科赫式多尖端 Top-1 择优推进），将初始 $U$ 从 32–44 压缩至 23–27，可显著削减无效高 $f$ 桶存储。
4. **Partial Expansion A\*（PEA\* / 按需选择性前沿展开，8 GB 显存杀手锏）**：
   - 标准 `(f, g)` 分层 A\* 展开父节点 $s$ 时会把所有后继（含 $f_{\text{child}} > f_{\text{cur}}$ 的劣步）一并生成并写入高 $f$ 桶，占用了 70%–80% 永不展开的显存。
   - 在保持 100% 严格最优性的前提下，探索 **PEA\* 机制**：在当前层 $f_{\text{cur}}$ 展开 $s$ 时，**只生成并发射满足 $f_{\text{child}} = f_{\text{cur}}$ 的零松弛最优边**（即在当前前沿只迈出最优一步），将 $s$ 连同剩余最小后继阈值 `next_f(s)` 挂回延迟队列；仅当搜索推进到 `next_f(s)` 时再唤醒 $s$ 发射次优边。该机制在理论上是「科赫雪花选择性前沿」在严格最优 A\* 中的精确对应，预计可削减 3×–5× 活跃桶显存占用。

---

## 4. GPU 端架构设计要点

### 4.1 8-Lane Sub-Warp 协同展开（与 8 列天然对齐）
- **1 个 Warp（32 线程）同时处理 4 个局面，每 8 条连续 Lane 协同处理 1 个局面，每条 Lane 保管 1 列**（避免寄存器溢出至 Local Memory）。
- `next_ranks`、露出字牌计数、空列探测与 `fast_auto_reduce` 通过 `__shfl_sync` / `__ballot_sync` 在寄存器级完成；规范化哈希所需的 8 列排序映射为 8 条 Lane 上固定 **6 级无分支 Bitonic Sort 网络**。

### 4.2 分层同步 A\* 的 GPU 流水线（切片防 TDR）
对当前层 `Frontier[f][g]`（按 `≤ 1M–2M` 节点切片）：
1. **展开与输出**：Pass 1 统计合法子节点数 + `CUB::DeviceScan::ExclusiveSum` 算偏移 + Pass 2 写紧凑 `CandKeys[]`（128-bit 指纹）与 `CandBoards[]`（40–48 B 位压缩盘面）；或 Warp-Aggregated `atomicAdd` 单 Pass 写入。
2. **两阶段去重**：
   - **层内去重**：`CUB::DeviceRadixSort` 按 128-bit 键排序 + `Unique`；
   - **跨层去重**：GPU 开放寻址哈希表（16 B/槽：121-bit 指纹 + 7-bit 深度，采用 `uint64_t` 原子 CAS 线性探测或 `cuCollections` `cuco::static_map`）。
3. **死局松弛流压实（Stream Compaction）**：
   - 用 `CUB::DeviceSelect::If` 将无缓冲新增唯一状态压实到连续数组，单独启专用 Kernel 批量跑 `fast_blocked_without_buffer`，消除主展开 Kernel 内 Warp 分化空转。
4. **父链回溯零显存占用**：
   - `SearchTrace` 搜索期只写不读，每层结束经 `cudaMemcpyAsync` 异步写回 Host pinned memory。

### 4.3 阶段一 vs. 阶段二的资源分配差异
- **阶段一（高并发流式合批）**：
  - 10,000 局普查显示展开量服从幂律重尾（中位 5.8 万、P99 342 万、最大 3,156 万），**禁止静态整批等最慢局**。
  - 状态键附带 `uint16_t board_id`，维护 64–256 个活跃槽位动态补槽；任一局累计唯一状态超过阈值（如 `2M ~ 4M`）时优雅迁出合批池，转交独立队列或 CPU 兜底。
- **阶段二（单局宽树独占架构）**：
  - 针对阶段一筛出的中高难局（宽层可达数十万～数百万节点），取消 `board_id` 合批开销，将整张 4.5 GiB 哈希表与全部 SM 资源独占分配给单局；
  - 浅层/窄层（如 Frontier `< 4,096`）直接在 CPU 端执行，待某层宽过阈值后再一次迁入 GPU 接管宽层展开，最大化核心利用率。

---

## 5. 显存容量账（RTX 5060 Ti 8 GB）

| 存储项 | 单状态开销 | 4.5 GiB 预算下的安全容量 |
| --- | ---: | --- |
| 跨层去重表（70% 负载） | ~23 B | ~1.2 亿～1.5 亿唯一状态（预留排序与活跃桶缓冲） |
| 活跃未展开 Frontier 桶 | 40 ~ 56 B | 已展开层立即回收；引入 PEA\* 后可再降 3×–5× |
| CUB 临时缓冲 + 层内候选缓冲 | 切片可控 | 单批 `≤ 2M` 节点切片将临时显存锁定在 `< 300 MiB` |
| 父链 `SearchTrace` | **0 B 显存** | 流式异步回写 Host RAM |

> **对照实测极值**：1,434 真实局最难单局 2,259 万哈希条目（~0.65 GiB）；10,000 随机局最难单局 `idx=88` 为 5,585 万哈希条目（~1.6 GiB），均在 8 GB 单卡安全预算内。

---

## 6. 两阶段实施与实证验收标准（严格遵循 [benchmarking.md](benchmarking.md)）

### 阶段一：高并发流式吞吐引擎与全难度测绘（先跑通、拿数据）
1. 在 [cppSolver/CMakeLists.txt](../cppSolver/CMakeLists.txt) 增加可选 `ENABLE_CUDA` 开关（默认 `OFF`，不污染常规 CPU DLL 构建），编译独立目标 `cuda_batch_prover.exe`（`-arch=sm_120`，使用 CUDA 12.8 `nvcc`）。
2. 先实现流式多局合批（动态补槽 + 长尾迁出 + 切片防 TDR），支持批量读入 JSONL 开局并输出逐局结果与完整可回放路径。
3. **黄金正确性回归**：
   - 在 **1,434 局历史库**上做到 `1,385` 最优步数与 `49` 无解 **100% 零偏差（0 mismatch）**，全部路径通过独立规则校验器；
   - 在 **10,000 局确定性流**（`seed=20261210`）上与 CPU 普查结果逐局核对（9,878 最优 + 122 无解 0 偏差），记录总墙钟吞吐以及**按展开节点分档（`<10k`, `10k–100k`, `100k–1M`, `1M–10M`, `>10M`）的 GPU 效率画像**。

### 阶段二：基于实证数据的单局宽树专精优化（再攻单局）
1. 根据阶段一产出的分档数据，确认单局树宽达到多少时 GPU 相对 10 核 CPU 具备真实优势，确定 CPU→GPU 接管阈值。
2. 构建单局独占资源模式（独占哈希表 + 宽层全卡满载 + 可选 PEA\* 按需展开）。
3. **严格配对回测**：遵循 [性能回测与计时口径规范](benchmarking.md)，在 **Top-100 高难/最长步数标准测试集**（`.local-data/experiments/20261210-225000-deal-randomness-and-census/hard_benchmark_100.jsonl`）上与 10 核 CPU 基线按 `case_id` 串行隔离配对，单调时钟仅包单局内部耗时（首次 CUDA 上下文初始化单独列示，不混入单局耗时），保留逐局 JSONL 并归档独立实验报告。

## 阶段一实现与复现

`cuda_batch_prover` 目前由主机维护每局的 `(f,g)` 桶和父链，GPU 驻留每个活跃槽的最小深度表。每组八条 lane 共享一份父盘面，由一条 lane 生成合法动作，八条 lane 并行展开后继。后继只有通过基础下界和增量哈希去重才进入死局检查及完整下界。输出通过有上限的紧凑缓冲异步下载。填满输出缓冲或超过槽位的探测、条目阈值时，将该局迁至 CPU，从原局面用已知最短候选作上界重新证明。主机提交内存接近进程预算时暂停补槽，并优先迁出入表状态最多的活跃局，为 CPU 首解和补证预留空间。日志分别记录 CPU 首解穷尽无解、GPU 独立证明和 GPU 后迁出的 CPU 补证。

本版将有界原子写表和定长池作为阶段一的实现。分列协作求值、CUB 层内排序、Phase 1.5 上界试探和 PEA* 延迟高层出边仍是后续优化项。逐局 GPU `search_ms` 是进入活跃槽后的搜索驻留时间，含首解及实际 CPU 补证，且不同盘面的驻留时间可能重叠。`device_share_ms` 按一次切片中每局的父节点数分摊 CUDA event 时间，用于描述混合负载中的设备时间分布。批吞吐量以批次墙钟时间独立计算。逐局 CPU 对照串行运行，保留单局内部线程配置。

在 MSVC x64 开发者终端中建立独立的 Release 目录。`Ninja` 需在 PATH 中，或通过 `CMAKE_MAKE_PROGRAM` 指定路径。以下命令从 `shenzhenIO` 目录执行。

```powershell
cmake -S cppSolver -B .local-data/cuda-build-release -G Ninja `
  -DENABLE_CUDA=ON -DCMAKE_BUILD_TYPE=Release -DCMAKE_TRY_COMPILE_CONFIGURATION=Release `
  -DCMAKE_CUDA_COMPILER="$env:CUDA_PATH\bin\nvcc.exe"
cmake --build .local-data/cuda-build-release --target cuda_batch_prover
$env:Path = "$env:CUDA_PATH\bin;" + $env:Path
```

先将验证用的 `case_id` 和文本 `board` 作为逐行 JSON 写入本地实验目录。可执行文件的 `--generate 10000 --seed 20261210` 生成独立的 `uniform-v1` 语料，完整保存开局即可复跑。此流与仅保存结果表的早期普查分开归档。用 `python -m cppSolver.benchmarks.bench_cuda EXE INPUTS OUTPUT --cores 8 --timeout-ms 120000` 运行隔离 CPU 对照和 GPU 流式测量。原始结果先落盘，按相同 `case_id` 匹配后再生成分档报告。
