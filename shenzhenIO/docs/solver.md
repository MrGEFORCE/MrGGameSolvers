# 求解器原理、数据结构与数据口径

本文系统说明 SHENZHEN I/O 纸牌求解器的规则建模、核心数据结构、最优解证明算法以及生产版与离线研究版的口径差异。若关注未来百万级牌局的 GPU 加速方案，见 [CUDA 并行加速设计方案](cuda_plan.md)；若关注复杂度文献、死锁与支配剪枝理论及 Lean 4 形式化证明，见 [数学结构调研](math_research.md)、[Lean 攻关任务书](lean_tasks.md)、[Lean 4 源码](../lean/ShenzhenRules.lean) 与 [IEEE Letters 论文](tex/main.pdf)。

---

## 1. 整体流程：从游戏窗口到路线执行

1. **识别与输入格式**：`cv/autoplay.py` 通过 Windows 前台窗口接口与 MSS 截图，使用 `cv/assets/` 下的模板识别牌面。`Board.solver_input()` 输出 8 列、若干行的牌和末尾的 `free` 行。列内按从底到顶排列，`--` 是空位，`USED` 是收集字牌后锁定的暂存格。实际游玩与研究均使用带 `free` 行的输入以启用实时规则（`live = true`）。
2. **进程隔离与 C ABI**：`gui_app/play_session.py` 通过 `cppSolver/solver_dll.py` 的 `WatchedSolver` 在低优先级、无控制台窗口的子进程中加载 `cppSolver/build/shenzhen_solver.dll`。父进程可随时取消或终止超时/卡死的子进程。
   - [solver_api.h](../cppSolver/solver_api.h) 定义 C ABI、结构体、状态码和内存释放方式。Python 优先调用 `shenzhen_solve_with_trace`，结果文本与解序列由 `shenzhen_free` 释放。
   - 路线文本形如 `move col2 -> col4 x3`、`collect zh -> free1` 或 `move col3 -> homeg`。
3. **执行与验牌**：GUI 根据 `planned_effect` 和 `model_auto` 计算预计稳态，再用实测识别验证。牌面未变时沿用原路线重试操作；确认牌面偏离预期时重新求解剩余牌面（最多 5 次异常重试）。

---

## 2. 游戏状态建模与自动归约

[solver.cpp](../cppSolver/solver.cpp) 定义了规则与权威验证逻辑（`verify_solution`）：

- **牌组构成**：共 40 张牌——3 种花色（`r`/`g`/`b`）各 `1..9` 共 27 张数字牌、3 种字牌（`bai`/`fa`/`zh`）各 4 张共 12 张、花牌（`hua`）1 张。
- **状态构成**：8 列牌（每列从底到顶有序）+ 3 个暂存格（可为空、任意单张牌或 `USED` 锁定状态）。数字牌完成区（`home`）进度可由场上剩余牌唯一推导，无需显式存储。
- **合法手工动作**（均计为 1 步，单位步长）：
  1. **字牌收集（`Collect`）**：某类字牌 4 张全部暴露在列顶或暂存格中，且存在空闲或存放同类字牌的暂存格时，一键收走 4 张并将该暂存格永久置为 `USED`。
  2. **手工送完成区**：实时规则下，暴露在列顶或暂存格、且为该花色当前最小剩余点数的数字牌可直接送往 `home`。
  3. **列间搬运**：列顶单张，或列顶一段连续「点数严格递减且相邻异色」的数字牌组（`movable_run`），可整段（或截断后半段）移至空列或满足「底牌点数大 1 且异色」的目标列顶。
  4. **暂存格进出**：列顶单张移入空暂存格，或暂存格单张移至合法目标列。
- **自动归约（`auto_reduce`）**：开局及每次手工动作后执行，将暴露的花牌与满足条件的数字牌自动送至完成区，直到稳态。这些自动动作**不计入路线步数**。
  - 实时规则（`live = true`）下，令 $m_s$ 为花色 $s \in \{r,g,b\}$ 在场上剩余的最小点数（全归位记为 10），自动归位上限为：
    $$\text{limit} = \max\left(2, \min(m_r, m_g, m_b)\right)$$
    任何暴露在列顶或暂存格、满足 $\text{rank} = m_s$ 且 $\text{rank} \le \text{limit}$ 的数字牌以及暴露的 `hua` 都会自动离场。
  - **汇合性（Confluence）**：移除任意就绪牌只会增大对应花色的 $m_s$（单调非降）并暴露下方新牌，不会让其他已就绪牌失效，因此任意弹出顺序均收敛到唯一稳态。

---

## 3. 核心数据结构设计（纯整型 POD 引擎）

早期求解器在搜索热路径上使用 `std::vector<std::vector<std::string>>` 表示状态、用 `std::string` 构造动作，并用单锁 `std::priority_queue` + 链式 `std::unordered_map` 搜索（旧代码已归档至 [legacy-solver-20261208](../archives/legacy-solver-20261208/README.md)）。新版引擎（[fast_state.inc](../cppSolver/fast_state.inc) 与 [fast_optimal_search.inc](../cppSolver/fast_optimal_search.inc)）彻底消除了热路径的动态内存分配与字符串操作。

### 3.1 牌面编码与编译期查表

每张牌编码为单字节 `uint8_t`（`0..32`）：

| 编码 | 含义 |
| --- | --- |
| `0` | 空位 / 列结束分隔符 |
| `1..9` / `10..18` / `19..27` | `r1..r9` / `g1..g9` / `b1..b9` |
| `28..30` | `bai`、`fa`、`zh` |
| `31` | `hua`（花牌） |
| `32` | `USED`（字牌收集后锁定的暂存格） |

配套 4 张 `constexpr` 静态查表（总计不到 300 字节，常驻 L1 Cache，无除法与分支）：
- `CARD_SUIT[33]`（花色 `0/1/2`，非数字牌为 `3`）
- `CARD_RANK[33]`（点数 `1..9`，非数字牌为 `0`）
- `CARD_RANK_BIT[33]`（点数位掩码 `1 << (rank - 1)`）
- `CAN_STACK_ON_MASK[33]`（32-bit 位掩码，`can_stack(a, b)` 化为 1 条位移与按位与指令）

### 3.2 工作状态 `FastState` 与紧凑状态 `PackedBoard`

```cpp
struct FastState {
    uint8_t cols[8][40]; // 8 列牌，每列自底向上
    uint8_t len[8];      // 每列当前高度
    uint8_t free[3];     // 3 个暂存格
    uint8_t live;        // 1 = 实时规则，0 = 历史截图旧规则
};
```

- **搜索期展开使用 `FastState`**：分配在线程栈上（332 字节），深拷贝仅几纳秒，零 `malloc`/`free`。
- **队列/层缓冲存储使用 `PackedBoard`（51 字节）**：8 列依次写入牌码并以 `0` 结尾，末尾接 3 个暂存格。由于列顺序用于还原可实际拖动的路线，前沿队列里保存**原始列序**。
- **增量位掩码 `fast_auto_reduce`**：用 3 个 `uint16_t suit_mask[3]` 表示各花色剩余点数集合，各花色最小点数通过硬件指令 `__builtin_ctz(suit_mask[s]) + 1` 在 $O(1)$ 内求得，每弹出 1 张牌直接清位更新，无需重复扫描全场。

### 3.3 严格对称动作消除（不损失最优性）

`fast_generate_moves` 在生成子节点前直接剔除 4 类**规范化后与其它分支完全等价**的冗余动作：
1. 存在多个空列时，只允许移入**首个空列**（`first_empty_col`）。
2. 禁止将**整列**完整搬入空列（与父状态规范化等价，纯原地空转）。
3. 存在多个空暂存格时，只允许移入**首个空暂存格**（`first_empty_free`）。
4. 多个暂存格放着相同字牌时，仅从编号最小的那个格尝试移回列中。

> [!NOTE]
> **Lean 4 认证的严格最优性支配边界（B1 vs. B2）**：
> - **B1（暂存格已占同类字牌时的安全收集）**：当某类字牌 4 张全暴露且**至少已有 1 张在暂存格中**时，收集不会减少空暂存格数；该规则已由 [SafeCollection.lean](../lean/Shenzhen/SafeCollection.lean) 中的 `b1_optimal`（强版）通过动态缓冲位耦合严格证明保最短路长度（$d^*(s) = 1 + d^*(t)$），并已通过 `fast_reduce_optimal` 接入阶段 2 最优证明器。
> - **全列顶字牌收集与手工送 `home`（B2）**：在阶段 2 中**不做**强制提交——全列顶收集会永久锁死一个空暂存格，而安全送 `home` 已由 [Examples.lean](../lean/Shenzhen/Examples.lean) 中的 3 牌最小反例 `HomeCounterexample`（`[r3] | [b3, g2]`）证伪保最优性，仅在阶段 1 可解性判定器中使用。

### 3.4 16 字节/槽分片开放寻址去重表 `FlatDepthTable`

去重时先对局面做**规范化（Canonicalization）**：将 8 列按 `(len, memcmp)` 插入排序、将 3 个暂存格按 3 次比较交换排序，写入 56 字节零填充缓冲区，经 128-bit 乘法混合哈希（`wy_mix`）生成 `(h1, h2)`。

去重表划分为 **512 个缓存行对齐（`alignas(64)`）的分片**，每分片内部是一个 2 的幂次容量的扁平开放寻址线性探测数组（负载因子上限 70%）：

```
Slot（共 16 字节，一条 64B 缓存行可放 4 个槽位）：
┌────────────────────────────────┬──────────────────────────┬──────────────┐
│           h1 (64 bit)          │     h2 高位 (57 bit)     │ depth+1 (7b) │
└────────────────────────────────┴──────────────────────────┴──────────────┘
```

- `depth + 1 == 0` 表示空槽；`1..127` 表示已记录的最浅深度 `0..126`。
- 有效指纹宽度为 **121 bit**：即便单局探索 $10^8$ 个状态，生日碰撞概率也仅为 $\approx 10^{-21}$，远低于硬件内存位翻转率；而相比 `std::unordered_map<PackedBoard, int>`（实测约 150~190 字节/条目），单状态内存开销压缩到约 **23 字节/条目（下降约 8 倍）**，且几乎无指针追踪。
- 分片索引取 `h1 & 511`，分片内探测起始位置取 `(h1 >> 9) & mask`，两者比特独立；10 线程并发下锁冲突概率极低。

---

## 4. Lean 4 认证的严格容许且一致下界 `fast_lower_bound`

最优性证明能提速近两个数量级，除数据结构外，最核心的算法突破是构造了**既严格容许（Admissible，绝不高估）又严格一致（Consistent，单步最多降 1）**且已由 Lean 4 机检认证（[LowerBound.lean](../lean/Shenzhen/LowerBound.lean) 与 [DeadlockBound.lean](../lean/Shenzhen/DeadlockBound.lean)）的组合下界 $h_{\text{full}}(s)$。

### 4.1 计算规则（基础项 + 精确死锁环打包 + 静态 `+1` 兜底）

令 $\text{floor} = 2$（`live = true`）或 $0$（`live = false`），对每个非终局状态 $s$：

1. **基础下界 $h_{\text{base}}(s) = D(s) + \sum_{c=0}^{7} \text{colBound}(s, c)$**：
   - **未收集字牌组数 $D(s) \in \{0, 1, 2, 3\}$**：只要场上（列中或暂存格中）仍存在某类字牌，至少需要 1 次 `Collect` 动作。
   - **列内强制搬运牌组数 $\text{colBound}(s, c)$**：对每列自底向上扫描，按「相邻两张是否满足 `can_stack`」将列切分为若干极大连续可叠放牌组（maximal stackable runs）。扫描过程中维护当前位置**下方**已见到的同花色最小点数 `lowest_suit[su]`、全花色最小点数 `lowest_any` 与已出现字牌集合 `dragon_below`。若牌 $x$ 满足以下三条之一，则标记 $x$ 所在 run 为「必须手动离开本列」：
     - **(a) 同花色逆序**：$x$ 是数字牌，且 $\text{rank}(x) > \text{lowest\_suit}[\text{suit}(x)]$；
     - **(b) 跨花色阻挡自动归位**：$x$ 是数字牌，且 $\text{rank}(x) > \max(\text{floor}, \text{lowest\_any})$；
     - **(c) 同类字牌自压**：$x$ 是字牌，且 `dragon_below` 已含同类字牌。
     每个被标记的 run **至多计 1 次**。
2. **精确列不交死锁环打包 `fast_extra_ring_pack_bound`（P1-B）**：
   - 覆盖两类单列扫描遗漏的相邻压制跨列死锁环：(i) **低点数 2/3 列环**（点数 2 压点数 1 的异色循环）；(ii) **含字牌 2 列混合环**（数字牌压字牌 `d` 与字牌 `d` 压更低点数数字牌互锁）。
   - 利用无标记列精确等价命题：任何触及 `colBound(s, c) >= 1` 列的环净收益 $1 - \sum \text{colBound}(s, c) \le 0$，因此 Lean 证明一致性的全局最大打包值 $h_{\text{ring}}(s)$ **严格等于** $h_{\text{base}}(s)$ 加上「仅使用 $\text{colBound}(s, c) = 0$ 列的最大列不交环数」。
   - C++ 侧先做 12 字节寄存器级预筛（若无潜在环立即 0 分配返回），再在至多 8 个无标记列上用 8-bit 位掩码求精确最大匹配 / 3 元环打包；46,228 个随机局面 / 272,157 条转移与 Lean 暴力镜像比对 **0 偏差、0 一致性违例**。
3. **静态 `+1` 无降界动作兜底（`fastLowerBound_with_fallback`）**：
   - 若环打包增益为 0，则以 $O(1)$ 静态检测是否存在任一合法手工动作能使 $h_{\text{base}}$ 下降（即就绪字牌收集，或任一被标记顶段底牌可合法离列）；若不存在，则必多花至少 1 步（同时自动覆盖 $h_{\text{base}} = 0$ 的非终局情形）。
   - 阶段 2 调用时传入剪枝阈值 `cutoff = f_cap - child_g`：一旦 $h_{\text{base}} \ge \text{cutoff}$，立即无损早退跳过环打包与兜底扫描。

$$h_{\text{full}}(s) = \begin{cases} 0, & s \text{ 为终局} \\ \max\big(h_{\text{ring}}(s),\; h_{\text{base}}(s) + \mathbb{I}[\text{no base-reducing move}]\big), & \text{否则} \end{cases}$$

### 4.2 为什么严格容许（绝不剪掉最优解）？

- **为什么条件 (a)(b)(c) 下的牌必须经过一次手工 `Transfer` 离开当前列？**
  - 在 (a) 下，下方存在同花色更小牌 $y$，$y$ 未离列前 $x$ 根本不具备送完成区资格。
  - 在 (b) 下，下方存在数字牌 $y$，在 $y$ 离列前全场最小点数 $\le \text{rank}(y)$，故 `auto_reduce` 的上限 $\text{limit} \le \max(\text{floor}, \text{rank}(y)) < \text{rank}(x)$，$x$ **不可能**通过 `auto_reduce` 免费归位，哪怕后续手工送完成区也仍需 1 次 `Transfer`。
  - 在 (c) 下，收集字牌要求 4 张同时暴露；下方压着同类字牌时，上方这张既不能参与 `Collect` 又不能与其他牌叠放，必须先通过 `Transfer` 移出本列。
  - 注意为何条件 (b) 对 `live = true` 必须带 $\max(2, \cdot)$：例如 `[r1, g2]` 中，一旦他列的 `g1` 归位，`g2` 因 $\text{rank}=2 \le \text{limit}=2$ 可以免费 `auto_reduce`，故不可标记 `g2`。
- **为什么不同被标记 run 的首次离列 `Transfer` 不能合并成一步？**
  - 不同列：单次 `Transfer` 只能从一个源列取牌。
  - 同一列中上方 run $R_2$ 与下方 run $R_1$：两 run 之间存在不可叠放断点，且合法 run 内点数自底向上严格递减，故触发标记的低牌必在 $R_2$ 之下；在 $R_2$ 离开前其下方任何牌都无法离列，断点不可能提前消失，因此 $R_2$ 与 $R_1$ 不可能合并离列。
- **为什么与 $D(s)$ 互斥？** `Collect` 不移动任何数字牌，且只要列中仍有同字牌自压（条件 c），该字牌尚不可收集。

### 4.3 为什么严格一致（$h_{\text{lb}}(s) \le 1 + h_{\text{lb}}(s')$）？

- 单次 `Collect` 使 $D(s)$ 减 1，且所有被收集字牌必在列顶/暂存格，不可能满足自压条件 (c)；后续 `auto_reduce` 绝不可能弹出任何被标记的数字牌（与条件 a/b 定义矛盾），故 $\Delta h \ge -1$。
- 单次 `Transfer` 最多从 1 个源列移走一段连续合法后缀，该后缀至多与 1 个极大 stackable run 相交，因此源列标记数最多减 1；落入目标列只会增加或保持标记数；后续 `auto_reduce` 同样不会消除标记牌，故 $\Delta h \ge -1$。

---

## 5. 死局松弛剪枝 `fast_blocked_without_buffer`

当牌面处于**无空列且无空暂存格**（无任何缓冲位）状态时，调用 `fast_blocked_without_buffer` 判定是否必然死局：
- 该松弛过程只追踪各列原始前缀：离开前缀的牌不再覆盖任何牌，且永久保留为可用支撑（`support` 位掩码），忽略支撑位占用冲突；
- 不断反复执行可归位、可收集字牌、可整体移到历史暴露支撑上的整段移除；
- 若在到达不动点前都未能打开哪怕一个空列或空暂存格，则真实对局中也不可能打开首个缓冲位，从而严格判定该状态**不可到达终局**，直接剪枝（既可用于最优证明，也可安全用于无解判定）。

---

## 6. 两阶段搜索与 `(f, g)` 分层同步 A*

新版求解器统一采用两阶段架构（[fast_optimal_search.inc](../cppSolver/fast_optimal_search.inc)）：

### 阶段 1：快速可解性判定与上界求解（`fast_first_search`）
- 面向**快速判有无解**（仅保可解性、不要求最短），在 `fast_reduce_winnable` 单趟归约中融合了两项严格保可解的 Type-1 静默提交（源自 Blake & Gent 2026 Theorem 1）：
  1. 实时规则且 `min_low >= 2` 时，暴露且 `rank == lowest[suit] && rank <= min_low + 1` 的数字牌直接静默送 `home`（因异色 `rank - 1` 露出即会被 `auto_reduce` 吸走，永不可能叠在其上）；
  2. 4 张同类字牌全暴露且至少 1 张已在暂存格中时，直接静默 `Collect`（可用空暂存格数不减反增）。
- 入口及子状态入队前立即调用 `fast_blocked_without_buffer` 裁掉 0-buffer 死局；单线程启动，超过 **10 ms** 且队列足够分支时切换至 `max(1, 逻辑 CPU 数 − 2)` 线程工作窃取并行。
- 作用：
  1. 无解局直接穷尽并返回 `NO_SOLUTION`（绝不进入阶段 2）；
  2. 有解局通常在 **< 1 ms** 内确认可解，并产出 100% 合法的兜底路线与初始上界 $U$ 交给阶段 2（阶段 2 在原始无非最优提交的规则下从零证明严格最短路）。

### 阶段 2：`(f, g)` 分层同步 A* 最优证明（`fast_prove_optimal`）
- 入口先执行 `fast_reduce_optimal`（`auto_reduce` + Lean 认证的 B1 强版强制收集，至多连收 3 组），若 `init_commits + h_full(initial) >= U`，首解当即完成最优性证明，阶段 2 零展开返回。
- 否则维护二维扁平桶 `buckets[f][g]`（$f = g + h_{\text{full}}(s)$），按外层 `f` 从 `init_f` 递增至 $U - 1$、内层 `g` 从 $0$ 递增至 `f` 逐层展开：
  - **宏步长 B1 压缩（`fast_apply_move_optimal`）**：每条手工动作落子后执行 `fast_reduce_optimal`；若连续触发 $k \in \{0, 1, 2, 3\}$ 次 B1 安全收集（统一采用与 `generate_moves` 对齐的规范槽位 `fast_collection_slot`，经 `collect_slots_reindex` 证同构），直接记录全部动作并将终态按 `child_g = g_cur + 1 + k` 写入线程私有桶 `out_by_dg[k][next_f]`，中间状态完全不入哈希表。
  - **为什么零锁竞争且适合多核/GPU？** 当前层 `buckets[f][g]` 是只读扁平数组。节点数 `< 128` 时主线程直接跑（零线程唤醒开销）；`≥ 128` 时由**持久化线程池（`LayerThreadPool`）**以 64 节点为单位动态分块无锁展开，层末按 `target_g = g_cur + 1 + k` 归并后立即 `swap` 释放已展开层内存。
  - **为什么零重复展开且首次见终局即完成证明？** 因为 $h_{\text{full}}$ 对单步严格一致，沿 $1 + k$ 步宏转移同样满足 $f_{\text{cur}} \le \text{next\_f}$ 且 $g_{\text{child}} > g_{\text{cur}}$：
    1. 绝不会向已展开的更小 `f` 或当前层的更小 `g` 回灌；
    2. 只要在 `f_cur` 层中生成任一终局满足 `child_g <= f_cur`，当即严格证明 $L^* = f_{\text{cur}}$ 并立刻中止整层，完全不展开任何 $f > L^*$ 的节点；
    3. 任何满足 `child_g + h_full(child) >= U` 的子节点在入哈希表前直接丢弃（并触发 `cutoff` 早退）；若 `U` 收紧，立即释放所有 $f \ge U$ 的未展开桶。

> [!NOTE]
> 在全量 1,434 局历史牌面配对回测中（[20261209-020500 回测报告](../archives/experiments/20261209-020500-lean-certified-optimizations/README.md)），接入全套 Lean 认证优化后：全部 1,385 局最优步数与 49 局无解 0 冲突，99.86% 有解局展开节点下降（总展开 `4.287 亿 → 3.312 亿`，**1.294× 缩减**；简单局达 **1.356×**），哈希条目缩减 **1.148×**，最大峰值内存降低 **12.0%**（`2,547.2 → 2,240.7 MiB`），原生总耗时 `286.22 s → 275.71 s`（对比旧版引擎总提速达 **193×**）。

---

## 7. 生产版 DLL 与离线研究的口径对比

两套入口现已**共用同一套 POD + 分层 A* 引擎**，仅时间预算和停机策略不同：

| 维度 | 生产版 DLL（`shenzhen_solver.dll`） | 离线研究（`parallel_bench shortest-route`） |
| --- | --- | --- |
| 入口 | GUI / `autoplay.py` / `cppSolver.exe` / `backtest_history replay` | `run_route_research.py` / `route_research.py` |
| 阶段 1（首解） | `fast_first_search`（10 ms 自适应并行，受总超时 20 s 约束） | 同左（共用每局 600 s 总预算） |
| 阶段 2（最优证明） | 任意有解局直接进入 `fast_prove_optimal`，单局加时硬上限 **2,000 ms**（超时保留首解候选，不阻塞游玩） | 同左，用满本局剩余预算直至穷尽证明 |
| 内存保护 | 物理内存的 1/4（进程私有提交内存），触发时保留已有最好路线 | 同左 |
| 启发式权重对照 | — | 保留 `parallel_bench shortest-route-refinement` / `shortest-route-legacy` 等旧模式供 `learn_route_score.py` 配对研究 |

> [!TIP]
> **为何生产版加时硬上限设为 2,000 ms？**
> 实玩中单步拖牌与验牌耗时约 **850 ms**。基于 1,385 局已证语料的耗时分布，新引擎中位证明时间仅 **51.5 ms**（66.9% ≤ 100 ms、91.2% ≤ 500 ms、98.6% ≤ 2,000 ms）。将硬上限设为 2,000 ms 时，全体平均搜索时间仅约 **182 ms**（比旧版 625 ms 自适应加时的 463 ms 反而快 2.5 倍），而实玩拿到全局最优解的比例从 3.8% 跃升至 **98.6%**，平均每局节省约 2.73 步（净省 ~2.6 秒/局）。

---

## 8. 存储、统计与回放口径

- 本地数据目录 `.local-data/stats.sqlite3` 中，`deals` 记录实际游玩；`route_boards` 收录归一化开局，`route_results` 按 `(case_id, solver_id, budget_ms, memory_mib)` 记录版本化求解结果与证明状态。
  - `optimal`：阶段 2 穷尽（`SHENZHEN_EXHAUSTED_REFINEMENT`），完成最短性证明。
  - `no_solution`：阶段 1 穷尽无解（`SHENZHEN_EXHAUSTED_FIRST`）。
  - `partial`：已找到合法路线，但阶段 2 因超时或内存保护提前中止，最短性待证。
- 看板合并 `deals` 与 `route_results`，并区分候选路线与已证明最优路线。
- 拖牌、验牌、恢复重试及日志落盘细节见 [AGENTS.md](../AGENTS.md) 与 [实验沿革](experiments.md)；旧版求解器代码存档见 [archives/legacy-solver-20261208](../archives/legacy-solver-20261208/README.md)。
