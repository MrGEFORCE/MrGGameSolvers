# 深圳纸牌数学与 Lean 4 形式化攻关任务清单

本文档为数学/Lean 4 形式化研究提供**精确的规则规范**与按投入产出比排序的 **P0–P3 任务清单**。背景文献综述与理论动机见 [math_research.md](math_research.md)，C++ 现行实现见 [fast_state.inc](../cppSolver/fast_state.inc) 与 [solver.cpp](../cppSolver/solver.cpp)。

> [!IMPORTANT]
> **范围约束（避免重复造轮子）**：
> `RouteOptimality.lean` 已证明抽象迁移系统上的三角不等式引理（`lowerBound_le_length` / `optimal_of_tight_lowerBound`）与 2 步玩具示例。后续工作**不要**停留在抽象 `State/Action` 或重复证明 BFS/A* 教科书结论，必须直接针对**深圳纸牌的真实离散结构**展开证明或构造最小反例。

---

## 一、精确形式化规则规范（与 C++ `solver.cpp` / `fast_state.inc` 逐条对齐）

请在 Lean 4 中按以下定义建立**唯一事实来源模型**（重点关注实时规则 `live = true`，旧截图规则 `live = false` 可作为布尔参数保留）：

### 1.1 牌与状态
- **花色**：`inductive Suit | r | g | b`（3 种花色）。
- **点数**：`Rank := Fin 9`（对应 `1..9`，为便于书写下文记为 $1 \dots 9$）。
- **字牌**：`inductive Dragon | bai | fa | zh`（3 种，每种初始 4 张）。
- **牌面**：`inductive Card | num (s : Suit) (rk : Nat) | dragon (d : Dragon) | flower`（数字牌 $1 \le rk \le 9$）。
- **暂存格**：`inductive FreeCell | empty | hold (c : Card) | locked`（其中 `hold flower` 不允许出现）。
- **状态 `State`**：
  - `cols : Fin 8 → List Card`（约定列表头或尾为**列顶/暴露端**，请全篇统一，例如 `head` 为列顶可简化模式匹配；下述规则均用“列顶 / 暴露端”表述）；
  - `free : Fin 3 → FreeCell`；
  - `live : Bool`（实玩恒为 `true`）。
- **有效牌局不变量 `ValidState`**：每种数字牌至多出现 1 次，花牌至多 1 次，每种字牌至多 4 次，且无 `hold flower`。
- **稳态不变量 `Reduced st`**：`autoReduce st = st`（实玩与搜索中，初始状态及每次 `step` 后恒满足 `Reduced st`；在 `live = true` 下 `Reduced st` 自动推出列顶与暂存格均不含 `flower`）。

### 1.2 叠放、自动归约与终局
- **叠放关系 `canStack (top below : Card) : Bool`**：
  当且仅当 `top = num s1 r1`、`below = num s2 r2` 且 `s1 ≠ s2` 且 `r1 + 1 = r2`。
- **可搬运连续后缀（run）**：列顶起连续 $k \ge 1$ 张牌，相邻两张满足 `canStack`。
- **各花色当前最小剩余点数 `lowest (st : State) (s : Suit) : Nat`**：
  场上（8 列 + 3 暂存格）所有花色为 $s$ 的数字牌的最小点数；若该花色已无剩余牌，则为 `10`。
- **自动归约阈值**：
  - `live = true`：$\text{limit}(st) = \max\big(2,\; \min(\text{lowest}_r, \text{lowest}_g, \text{lowest}_b)\big)$；
  - `live = false`：$\text{limit}(st) = \min(\text{lowest}_r, \text{lowest}_g, \text{lowest}_b)$。
- **单步自动归约就绪条件 `autoReady (st : State) (c : Card)`**：
  - `live = true`：`c = flower` 或（`c = num s rk` 且 `rk = lowest st s` 且 `rk ≤ limit st`）；
  - `live = false`：`c = num s rk` 且 `rk = limit st`。
- **`autoReduce : State → State`**：反复移除列顶或暂存格中满足 `autoReady` 的牌直到不动点（总牌数严格递减故必然终止）。
- **终局 `isGoal (st : State)`**：8 列全空，且 3 个暂存格均为 `empty` 或 `locked`。

### 1.3 合法手工动作（每步代价恒为 1）
1. **`Collect (d : Dragon) (slot : Fin 3)`**：
   - 条件：8 列列顶与 3 暂存格中**恰好有 4 个位置**是 `dragon d`，且 `free slot` 为 `empty` 或 `hold (dragon d)`（代码取满足条件的最小下标 `slot`，在抽象规则中任选合法 `slot` 等价）。
   - 效果：仅从每个列顶为 `dragon d` 的列弹出顶牌 1 张（不是过滤整列；在 `ValidState` 的 `count(d) ≤ 4` 下二者等价），清空所有存放 `dragon d` 的暂存格，并将 `free slot` 置为 `locked`。
2. **`ToHomeCol (c : Fin 8)` / `ToHomeFree (j : Fin 3)`**（仅 `live = true`）：
   - 条件：对应列顶或暂存格为 `num s rk` 且 `rk = lowest st s`。
   - 效果：移除该牌。
3. **`ColToCol (from to : Fin 8) (k : Nat)`**（`from ≠ to`, `k ≥ 1`）：
   - 条件：`cols from` 顶部 $k$ 张构成合法连续 `canStack` 牌组，令该段最底层一张为 `bottom`；目标列 `cols to` 为空，或 `canStack bottom (top (cols to))`。
   - 效果：将该段按原顺序整体移至 `cols to` 顶部。
4. **`ColToFree (from : Fin 8) (j : Fin 3)`**：
   - 条件：`cols from` 非空、顶牌不为 `flower`（在 `Reduced st` 下自动满足），且 `free j = empty`。
   - 效果：列顶 1 张移入 `free j`。
5. **`FreeToCol (j : Fin 3) (to : Fin 8)`**：
   - 条件：`free j = hold card`；`cols to` 为空或 `canStack card (top (cols to))`。
   - 效果：`card` 移至 `cols to` 顶部，`free j` 变 `empty`。

- **完整单步转移 `step (st : State) (act : Action) : Option State`**：先校验并执行 `applyAction`，随后立即执行 `autoReduce`。

---

## 二、攻关进度总览与任务清单

### 已完成里程碑（P0 + P1 全部机检封口，0 `sorry` / 0 `admit` / 0 自定义 `axiom`）

所有源码已模块化拆分为 15 个单文件 ≤ 500 行的 Lake 项目模块（[lean/ShenzhenRules.lean](../lean/ShenzhenRules.lean)），核心成果均已同步落地至 C++ 生产求解器：

| 任务 | 状态 | Lean 关键定理与模块 | C++ 落地情况 |
| --- | --- | --- | --- |
| **P0.1** `autoReduce` 终止性与汇合性 | ✅ 已封口 | `autoReduce_spec` / 汇合与置换交换（[AutoReduce.lean](../lean/Shenzhen/AutoReduce.lean)） | 与 `fast_auto_reduce` 逐条对齐 |
| **P0.2** 基础下界一致性与容许性 | ✅ 已封口 | `baseLowerBound_applyAction`、`fastLowerBound_step_consistent`、`fastLowerBound_admissible`（[LowerBound.lean](../lean/Shenzhen/LowerBound.lean)） | `fast_lower_bound` 基础项 $D(s)+R(s)$ |
| **P0.3** 4 条规范化对称动作消除 | ✅ 已封口 | `step_equivalent_*`、`step_whole_column_to_empty`、`winsIn_reindex_iff`（[Symmetry.lean](../lean/Shenzhen/Symmetry.lean)） | `fast_generate_moves` 4 条对称剪枝 |
| **P1-A (B1)** 暂存格含字牌安全收集 | ✅ 强弱版双封口 | `b1_optimal`、`b1_winnable`（[SafeCollection.lean](../lean/Shenzhen/SafeCollection.lean) + `Collection/*.lean` 6 模块） | Phase 1 `fast_reduce_winnable` + Phase 2 `fast_reduce_optimal` 宏步长强制提交 |
| **P1-A (B2)** 安全送 `home` 保最优边界 | ✅ 反例证伪 | `HomeCounterexample` 最小反例 `[r3] \| [b3, g2]`（[Examples.lean](../lean/Shenzhen/Examples.lean)） | 严格限定在 Phase 1（保可解），不进 Phase 2 |
| **P1-B** 跨列死锁环精确打包下界 | ✅ 一致性+容许性双封口 | `maxRingPackBound_consistent`、`fastLowerBound_with_fallback_consistent`（[DeadlockBound.lean](../lean/Shenzhen/DeadlockBound.lean)） | `fast_extra_ring_pack_bound` + 静态 `+1` 兜底（46,228 局面与暴力镜像 0 偏差） |

---

### 原始 P0 / P1 规范归档（已完成）

### P0（立即启动 · 最高优先级）：真实模型与现有下界的 Lean 4 机检证明

**目标**：建立上述真实 `State` / `step` 模型，并用 Lean 4 证明我们 C++ 引擎（`fast_state.inc`）已经上线运行的三条核心基础定理：

1. **P0.1 `autoReduce` 终止性与汇合性（Confluence）**
   - 证明无论以何种顺序弹出满足 `autoReady` 的牌，最终都收敛到**唯一不动点** `autoReduce st`；且 `autoReduce` 幂等、保持 `ValidState`、与列置换/暂存格置换可交换。
2. **P0.2 `fast_lower_bound` 的严格一致性与容许性**
   - 按 [fast_state.inc](../cppSolver/fast_state.inc) 定义 `fastLowerBound (st : State) : Nat`：
     - `D(st)` = 场上仍存在的不同字牌种数（`0..3`）；
     - `R(st)` = 对每列自底向上按 `!canStack` 划分极大连续牌组，若牌组内存在任一牌满足：
       (a) 数字牌且点数严格大于下方同花色最小点数；
       (b) 数字牌且点数严格大于 `max(floor, 下方全花色最小点数)`（`live=true` 时 `floor=2`，否则 `0`）；
       (c) 字牌且下方同列已出现同类字牌；
       则该牌组计 `1`（同一牌组至多计 `1`）；
     - 若 `D(st) + R(st) = 0` 且 `¬ isGoal st`，取 `1`，否则取 `D(st) + R(st)`。
   - **需证定理**：
     - `goal_zero : isGoal st → fastLowerBound st = 0`
     - `step_consistent : ValidState st → Reduced st → step st act = some next → fastLowerBound st ≤ fastLowerBound next + 1`（提示：`ValidState` 的 `count(d) ≤ 4` 保证了 `Collect d` 触发时列内不可能存在同字牌自压，从而 `R` 不减、`D` 仅减 1）
     - 结合已有 `lowerBound_le_length`，即得**机器认证的严格容许下界**。
3. **P0.3 规范化与对称动作消除的完备性**
   - 证明以下 4 条对称消除不改变最短路长度：仅目标首个空列、禁止整列迁入空列、仅目标首个空暂存格、跳过暂存格内重复同类字牌。

**验收标准**：无 `sorry` 编译通过，全部定理直接建立在真实 `State` / `step` 之上。

---

### P1（核心突破 · 直接反哺求解器提速）

#### P1-A：证明或证伪 2 条「保最优性支配规则（Optimality-Preserving Dominance）」
对每条猜想，要求给出**无 `sorry` 的 Lean 证明**，或者构造**可运行的最小反例**（反例同样极有价值！）：

1. **猜想 B1（带暂存格占用时的字牌安全收集）**：
   - **前提**：在 `st` 中（已 `autoReduce`），字牌 `d` 有 4 张暴露，且**至少 1 张 `dragon d` 位于 `free` 格中**（`∃ j, st.free j = hold (dragon d)`）。
   - **命题（先证保可解性，再攻保最优性）**：
     - *弱版（Winnability）*：若 `st` 有解，则先执行 `Collect d` 后的状态仍有解。
     - *强版（Optimality）*：若 `st` 有解，则**存在一条全局最短路线以 `Collect d` 为第一步**。
   - *提示*：弱版直觉几乎显然；强版需重点检查“是否可能先借其他操作触发某种 `auto_reduce` 或利用暂存格顺序省 1 步”。
2. **猜想 B2（暴露数字牌安全送 `home` 的保最优边界）**：
   - **已知事实**：仅满足 `rk = lowest st s ∧ rk ≤ min_lowest + 1` 时，在 **Winnability** 下是安全提交（Blake & Gent Theorem 1），但在 **Optimality** 下**不成立**（因等待另一花色归位可能让该牌免费 `auto_reduce` 省 1 步）。
   - **问题**：是否存在一个**简单可判定**的附加条件，使得手工 `ToHome` 既保可解又**保最优**？（例如：某列仅剩这一张牌且该牌上方/同花色结构注定无法等免费归位？或者干脆证明“任何手工 `ToHome` 在一般局部条件下都不保最优”并给出反例边界。）

#### P1-B：Paul-Helmert 跨列死锁环下界推广（重点攻「含字牌跨列环」与「1/2 点数环」）
根据 [math_research.md](math_research.md) 第 1.3 节的新发现，单列 `fastLowerBound` 已经覆盖绝大多数点数 $\ge 3$ 的多花色纯数字环，真正的下界空洞在：
1. **低点数（1/2）跨列环**：如列 $c_1$ 中 `r1` 被 `g2` 压住、列 $c_2$ 中 `g1` 被 `r2` 压住（2-cycle 或 3-cycle）；
2. **含字牌跨列死锁环**：如列 $c_1$ 中 `dragon d` 被数字牌 `num s rk`（其所在 run 未被单列规则标记）压住，而列 $c_2$ 中同花色更小牌 `num s rk'`（$rk' < rk$）被另一张 `dragon d` 压住（或跨 2/3 列经字牌闭合的环）。
- **需证定理**：构造包含上述跨列依赖边的有向图，证明**任意一组与单列已标记 run 顶点不相交的死锁环集合**，每个环至少额外贡献 `+1` 次必须执行的 `Transfer`，且增量后的下界**依然保持容许性（最好同时保持一致性）**。

---

### P2（理论定调 · 纸面严谨证明即可，不强制进 Lean）

1. **已证下界**：[广义深圳纸牌的复杂度](generalized_complexity.md) 给出三花色 3-SAT 直接规约。`PLANEX` 与 `OPT` 在三格全空、完整牌副、各列等高的新发牌上为 NP-hard。给保底支撑加护牌后，等高完整新发牌且承诺有解的 `Promise-OPT` 亦为 NP-hard。一元预算的 `PLANLEN` 为 NP-complete。
2. **上界与后续目标**：一般 `PLANEX` 属于 PSPACE。无缓冲可逆区段的直径至多 $63N$，暂存格固定而允许空列时，列置换意义下至多 $441N$。一般 `PLANEX ∈ NP` 仍需控制暂存格和空列同时参与时的区段长度。
3. **势能函数推论**：若能从任意可解输入用多项式时间选取保可解性的降势动作，且下降路径长度有多项式上界，则沿途重放并验证终局即可多项式时间判定 `PLANEX`，从而推出 $\text{P}=\text{NP}$。

---

### P3（下一阶段优先推进方向）

按工程收益与形式化完整度排序，后续 3 个高价值方向如下：

1. **P3-A：全栈形式化收口 + 补齐纯字牌跨列环（最推荐优先）**
   - **静态 +1 已机检**：[StaticFallback.lean](../lean/Shenzhen/StaticFallback.lean) 证明原始动作若降低基础界，其源顶段必须是可移动的整段标记串，或者它是合法收字。静态判据为假则 `extraLookaheadBound = 1`，与精确环打包取 `max` 的版本有一致性和容许性。
   - **0-buffer 原生镜像已机检**：[ZeroBufferNativeTop.lean](../lean/Shenzhen/ZeroBufferNativeTop.lean) 证明 `keepHeight` 等于原高度减去 `trimCount`，结果为零恰好对应参考列裁空。[ZeroBufferNativeRound.lean](../lean/Shenzhen/ZeroBufferNativeRound.lean) 的 `round_refines` 覆盖八列支撑位累加、字牌暴露及暂存计数、判逃、锁格和八列顺序裁剪。`blocked_sound` 只要求原生镜像返回 `true` 和 `ValidState`；无燃料的 `do/while` 成功返回也有独立的不可解性定理。
   - **纯字牌跨列环已机检**：[DeadlockBound.lean](../lean/Shenzhen/DeadlockBound.lean) 纳入字牌压字牌的两列和三列闭环，候选保留定理、一致性与容许性均通过。[Examples.lean](../lean/Shenzhen/Examples.lean) 机检两列互压、三色循环及各自最短路线。原生实现待同步。
   - **1-buffer 边界**：[Examples.lean](../lean/Shenzhen/Examples.lean) 机检了唯一空格可以循环使用并在三步获胜的盘面。同一牌面锁上该格则通过 0-buffer 死局检查。安全扩展必须跟踪空位释放，仍无已验证的 1-buffer 剪枝。
2. **P3-B：动作交换律与偏序规约（Partial-Order Reduction，Phase 2 提速潜力最大）**
   - [PartialOrder.lean](../lean/Shenzhen/PartialOrder.lean) 的 `canSwapDrags_sound` 证明三类拖动在操作端点互不相交、各自自动归约不删除对方端点牌时可交换。`ordered_winning_route` 是树搜索结论，不可直接用来证明盘面去重下的父动作剪枝。
   - **两类误用已机检**：[Examples.lean](../lean/Shenzhen/Examples.lean) 的 `ParentPriorityExample` 中，两次不同首拖动在自动归约后得到同一盘面、同一 `g`；仅按父动作优先级剪枝时，保留错误代表会漏掉所有两步解。两步是这种合并后误剪所需的最小步数，不主张牌数全局最少。`B1DiamondExample` 则证明普通拖动可换序不代表 B1 宏图亦可换序：某个顺序首步后立即收字，另一拖动随即非法。
   - **图搜索判据已机检**：[GraphSearchPOR.lean](../lean/Shenzhen/GraphSearchPOR.lean) 的 `canonical_shortest` 将 B1 宏图接到真实最短手工步数；[GraphSearchTT.lean](../lean/Shenzhen/GraphSearchTT.lean) 证明同一规范化盘面的同价到达可任取代表，但被剪的出边必须有一条从实际前驱出发的可生成两步宏路径，终点相同、总代价不增、末边优先级严格更高。证明先归纳总代价，再沿有限的末边优先级递增；无需把历史加进键，但必须用实际被保留的前驱验证剪枝。优先级仅取动作类型和移动牌面，不用列号或槽号。
   - **两种可执行检查**：`certified_suppression` 对通过普通拖动交换检查、且两个换序方向的中间节点均无额外 B1 提交的候选给出快速证书。`checkedAlternate_superior` 可核对实际发出的两条替代宏边（含自动归约和 B1）、结构化终点及真实代价，未通过就保留原出边。以根部 B1 收集数计入初始 `g`，随后每条宏边代价为 `1 + n_comm`。
   - **C++ 接入边界**：不能仅凭普通拖动的菱形越过 B1；未能确认 B1 后的替代宏路径时保留原边。根节点无前驱，不做此剪枝。两条替代边必须属于原生成器的规范化宏图。`covers_goal` 和 `relevant_not_cut` 将有目标的预算闭包与可容许的 `g + h` 截断分开：只需覆盖预算内仍可接获胜后缀的边。`FlatDepthTable` 目前用散列判等且会把 `g ≥ 126` 合并编码；无条件精确性要求核对结构键并确保相关代价不截断。超时、内存退出也不算完成最优性证明。
3. **P2：广义深圳纸牌复杂度定调**
   - 等高完整牌副与可解承诺的合取已证。一般 `PLANEX` 的剩余问题是跨两种缓冲容量的多项式区段界、其它多项式见证，或更强的复杂度下界。
