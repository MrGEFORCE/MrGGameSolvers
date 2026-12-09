# 深圳纸牌数学结构调研、文献综述与理论路线图

本文汇总四篇单人纸牌与经典规划核心文献的精读结论，结合深圳 I/O 纸牌的规则特征，系统梳理**计算复杂度、熵/势能函数与神经网络视角、死锁图下界、支配剪枝**以及下一步数学/算法攻关方向。面向 Lean 4 形式化证明的具体可执行任务清单见独立文件 [lean_tasks.md](lean_tasks.md)。

---

## 1. 四篇核心文献精读与可复用结论

本地 PDF 均保存在 `shenzhenIO/docs/ref/` 目录下：

### 1.1 Helmert (2003) — 广义 FreeCell 的 NP-完全性
- **文献**：Malte Helmert, *Complexity results for standard benchmark domains in planning*, AIJ 143(2):219–262（[PDF](ref/Complexity%20results%20for%20standard%20benchmark%20domains%20in%20planning.pdf)，Sec. 4.3, Theorem 46, pp. 253–258）。
- **精确结论**：**固定 4 花色、固定任意常数个暂存格（含 0 个）**，仅允许牌点数上限 $n$ 与列数 $w$ 随输入规模增长，广义 FreeCell 的**可解性判定（`PLANEX`）与有界步数判定（`PLANLEN`）均为 NP-complete**。
- **证明要点**：从 3-SAT 构造多项式规约——用 2 组交替叠放柱做变量赋值选通器、用 6 列子句组件控制通往大列顶牌的唯一钥匙；且论文明确指出除有限牌副（固定 $n$ 下的平凡 $O(1)$）外，没有已知的非平凡多项式可解子类。
- **对深圳纸牌的直接含义**：
  - 广义深圳纸牌（3 花色、常数暂存格、加字牌锁格机制）的**可解性判定本身也是 NP-complete**，并非存在“不搜索就能多项式时间直接算出有无解的解析公式”。
  - 所谓“可解性判定是可计算的（decidable）”是因为标准局固定 40 张牌状态空间有限；在实际工程上，**判定有无解仍须依靠搜索，但可以用比求最优解更激进的「仅保可解性支配剪枝」大幅提速**（见第 1.4 节与第 4 节）。

### 1.2 Gupta & Nau (1992) — 积木世界最优解的 NP-难性与死锁本质
- **文献**：Naresh Gupta & Dana S. Nau, *On the Complexity of Blocks-World Planning*, AIJ 56(2–3):223–254（[PDF](ref/On%20the%20Complexity%20of%20Blocks-World%20Planning.pdf)）。
- **精确结论**：即使在“永远可解、桌面空间无限、任意可行解可 $O(n)$ 构造”的积木世界里，**求最短步数（`EBW PLAN`）仍是 NP-complete / NP-hard**（从有向图**最小反馈弧集 `FEEDBACK ARC SET`** 规约，Lemma 2–3, Theorems 2–3）。
- **核心洞察**：困难性的根源不是经典的 Sussman 异常（删除条件干扰），而是**环状死锁（Deadlock）**——一组对象在初态与目标态之间形成循环压制。**只要局面无死锁，最优解可在 $O(n^3)$ 多项式时间内求得**；一旦存在重叠死锁环，选择最少临时挪动打破所有环等价于最小反馈弧集。

### 1.3 Paul & Helmert (2016) — 有向死锁图与 A* 严格最优求解
- **文献**：Gerald Paul & Malte Helmert, *Optimal Solitaire Game Solutions using A\* Search and Deadlock Analysis*, SoCS 2016（[PDF](ref/Optimal%20Solitaire%20Game%20Solutions%20using%20A%E2%88%97%20Search%20and%20Deadlock%20Analysis.pdf)）。
- **核心工具**：将纸牌局面映射为有向图——**依赖边（Dependency Edges）**表示同花色高点依赖低点归位，**阻塞边（Blocking Edges）**表示列内上方牌依赖下方遮挡牌先离列；图中的每个有向环即为一个死锁，打破全部非冗余 $q$-suit 环所需的最少阻塞边移除数构成极紧的容许下界 $h_q(n)$（论文实测 FreeCell 上 $q=2$ 的性价比最高，同时指出 A* 桶队列在整数代价下可做到 $O(1)$ 存取）。
- **对深圳纸牌的关键新发现（精读后的推论）**：
  - 与 FreeCell（每张归位都要 1 步、无跨花色自动归位上限）不同，深圳纸牌的 `auto_reduce` 通过 $\text{limit} = \max(2, \min(m_r, m_g, m_b))$ 将三花色耦合在了一起。
  - 设跨列 $q$-suit 数字环中第 $i$ 列的遮挡牌点数为 $T_i$、被压牌点数为 $B_i$，因环上首尾相接必有 $\sum T_i > \sum B_i$，从而**必然至少存在某一列满足 $T_i > B_i$**。只要不是 $T_i = 2, B_i = 1$（受 `max(2, ·)` 保护），我们现有的单列跨花色规则 `rank(x) > max(2, lowest_any)` **其实已经自动覆盖了绝大多数点数 $\ge 3$ 的多花色纯数字死锁环**！
  - 因此，深圳纸牌在当前 `fast_lower_bound` 之外真正尚未覆盖的死锁环主要有两类：
    1. **低点数（1/2）跨列环**：例如 `[r1, g2]` 与 `[g1, r2]`；
    2. **含字牌的跨列死锁环**：例如列 A 为 `[bai, r3]`、列 B 为 `[r2, bai]`——单列扫描在两列上都记 0，但 `r3` 等 `r2`、`bai` 等另一张 `bai`，形成跨列死锁，至少需额外 1 次手工 `Transfer` 破环！

### 1.4 Blake & Gent (2026) — `Solvitaire` 的支配剪枝与快速可解性判定
- **文献**：Charlie Blake & Ian P. Gent, *The Winnability of Klondike Solitaire and Many Other Patience Games*, JAIR Vol. 85, Article 21, 2026（[PDF](ref/The%20Winnability%20of%20Klondike%20Solitaire%20and%20Many%20Other%20Patience%20Games.pdf)）。
- **核心定理**：
  - **两类支配剪枝（Sec. 5.4, App. B）**：Type 1（强制提交 Commit，不回溯）与 Type 2（禁止尝试 Prune）；二者**仅保可解性（Winnability），不保最短路**。
  - **Theorem 1 + Corollary 3（安全入 Foundation 定理）**：单副牌、无暗牌/无回取（`WB = ×`）时，若某张暴露且可合法入 Foundation 的牌 $c$（花色 $s$、点数 $r$）满足：所有能叠在 $c$ 上的牌都已 *potentially safely buildable*，则强制立即将 $c$ 送入 Foundation 是 **100% 严格的 Type 1 Commit Dominance**，且连续执行所有安全步后只需将稳态存入去重表（TT），显著压缩状态空间。
  - **映射到深圳纸牌（`different-suit` + `WB = ×`）**：当暴露数字牌 $c$ 满足
    $$\text{rank}(c) = \text{lowest}[s] \quad \land \quad \text{rank}(c) \le \min(m_r, m_g, m_b) + 1$$
    时，能叠在 $c$ 上的异色 $r-1$ 牌均已满足 `rank <= limit` 且其下方 $r-2$ 均已归位，因此一旦露出就会立刻被 `auto_reduce` 吸走，**永远不可能叠在 $c$ 上**。故将 $c$ 立即送 `home` 在**可解性判定阶段（阶段 1）**是 100% 严格安全的强制提交步（但在求最短路的阶段 2 中**不可**强制，因为多等一步可能让 $c$ 免费 `auto_reduce` 省下 1 步）。
  - **论文明确警示的陷阱与短板**：
    - 人类直觉写的“安全步”极易藏反例（如“能送 home 就送”在 10,000 局 Klondike 中造成 120 局假阴性；含 Free Cell 的游戏不适用 Theorem 4 的不完整列移动剪枝）；
    - Solvitaire 最大的短板是**缺乏静态死局/死锁检测**（Sec. 9），而我们的 `fast_blocked_without_buffer` 正好补齐了这一点。

---

## 2. 熵（势能函数）视角与神经网络（NN）的结合

### 2.1 理论边界：为什么不存在多项式时间的“纯熵减解析解”？
- 若把牌局混乱度定义为势能函数（熵）$\Phi: \text{State} \to \mathbb{R}_{\ge 0}$，希望每步只走 $\Phi(s') < \Phi(s)$ 就必达最优解，这要求 $\Phi$ **既无局部极小值（活化能势垒），又不把状态引入不可逆死胡同**。
- 满足这一性质的 $\Phi$ 本质上就是精确最优剩余步数 $h^*(s)$（Bellman 最优价值函数）。但在 NP-hard 问题上，精确计算 $h^*(s)$ 本身是 NP-hard 的；因此不存在通用的多项式时间“纯熵减导航函数”。
- 纸牌中的死锁解耦动作（拆散有序串、临时占 `free` 格）在局部上天然表现为**“支付活化能（熵增）”**，跨过势垒后才进入 `auto_reduce` 级联的大幅熵减。

### 2.2 实践价值：熵作为 NN 训练目标与平均态软导航
- NP-hard 描述的是最坏情况的 3-SAT 构造；**真实随机发牌服从特定平均分布**，绝大多数局面的有效势垒很低。
- 这正是用已证明最优解语料训练神经网络（NN）的理论切入点：
  1. **价值网络（Value Net / 软熵函数）**：以最优解路径上每一步的真实剩余最优步数 $d^*(s)$ 为监督标签，训练 $V_\theta(s) \approx d^*(s)$——它直接学到的是“包含平均态死锁活化能在内的有效熵”；
  2. **策略网络（Policy Net）**：以最优解在合法候选中选中的动作分布为标签，训练 $P_\theta(a \mid s)$，用于指导非完备快速搜索（Neural-Guided Best-First / MCTS）或在生产超难局（>2 s）里做 anytime 改善；
  3. **残差学习（Residual over $h_{\text{lb}}$）**：由于我们已有精确、免费的数学下界 $h_{\text{lb}}(s)$，NN 不必从零学基础计数，只需学习**残差** $\Delta_\theta(s) \approx d^*(s) - h_{\text{lb}}(s) \ge 0$（即“除单列明显逆序外，隐藏的跨列死锁与缓冲争用还要多花几步”），拟合难度将大幅降低。

---

## 3. 面向深圳纸牌结构的 4 个新数学攻关方向（与 Lean 4 进度对照）

除文献既有结论外，针对深圳纸牌的独有规则，以下 4 个核心数学切口的攻关进展如下（完整证明见 [lean/ShenzhenRules.lean](../lean/ShenzhenRules.lean) 与 [IEEE Letters 论文](tex/main.pdf)）：

1. **✅ 已封口 · 字牌「带暂存格占用时」的安全收集支配定理（B1）**
   - 一般情形下立即 `Collect(w)` 不保最优（会永久锁死 1 个空 `free` 格）；
   - 当 4 张同类字牌 `w` 全暴露且**至少已有 1 张在 `free` 格中**时，收集后 `USED` 复用原有格子，可用空暂存格数不降反增。
   - **最新结论**：已在 Lean 4（[SafeCollection.lean](../lean/Shenzhen/SafeCollection.lean) + `Collection/*.lean` 6 个模块）通过**动态缓冲位耦合（`CollectionBuffer` / `Sim`）**同时封口强版 `b1_optimal`（$d^*(s) = 1 + d^*(t)$）与弱版 `b1_winnable`，并已落地至阶段 1 与阶段 2 C++ 求解器。
2. **✅ 已证伪 · 「安全送 `home`」的保最优边界（B2）**
   - 在可解性阶段，条件 `rank(c) == lowest[s] && rank(c) <= min(lowest) + 1` 是严格安全提交；
   - **最新结论**：已在 [Examples.lean](../lean/Shenzhen/Examples.lean) 机检构造 3 牌最小反例 `HomeCounterexample`（`[r3] | [b3, g2]`，全部暂存格锁定），严格证明该条件**不保最优性**（送 `r3` 需 2 步，送 `b3` 仅 1 步），因此在工程上严格限定其只进入阶段 1，不进阶段 2。
3. **✅ 环打包已封口 / ⏳ 死局松弛待续 · 含字牌跨列死锁环下界 & $k$-Buffer 死局松弛**
   - **已完成**：[DeadlockBound.lean](../lean/Shenzhen/DeadlockBound.lean) 已证明涵盖低点数 2/3 列环与含字牌 2 列混合环的精确列不交环打包下界 `maxRingPackBound_consistent`（及与静态 `+1` 兜底取 `max` 的 `fastLowerBound_with_fallback_consistent`），并利用无标记列精确等价命题落地至 C++ 8-bit 掩码求值器；
   - **后续方向**：补齐纯字牌跨列环（`dragonOverDragon`）、将现有 0-buffer 死局松弛 `fast_blocked_without_buffer` 形式化进 Lean 4，并探索结合暂存格容量守恒的 1-buffer 死局判据。
4. **⏳ 下一阶段 · 偏序规约（Partial-Order Reduction / 动作交换律）**
   - 对作用于互不相交列/暂存格且不互相影响 `auto_reduce` 条件的连续独立动作，证明在最优解中总可重排为固定规范次序（Canonical Action Order），直接消除多步独立操作的 $k!$ 排列冗余。

---

## 4. 对生产版求解器（DLL）的直接架构落地

基于上述理论与 Lean 4 机检证明，生产版 `shenzhen_solver.dll` 与离线研究版共享同一套两阶段引擎（实测全量 1,434 局配对见 [20261209-020500 回测报告](../archives/experiments/20261209-020500-lean-certified-optimizations/README.md)）：
- **阶段 1（极速可解性判定器 `fast_first_search`）**：只保可解性、不要求最短，启用 **0-buffer 入口即判死局** + **单遍融合 `fast_reduce_winnable`（Blake & Gent Theorem 1 安全送 `home` + B1 安全收集）**，最快速度剔除无解局（49 局提速 **1.163×**）并给有解局产出合法上界 $U$（首解耗时提速 **1.238×**）。
- **阶段 2（严格最优证明器 `fast_prove_optimal`）**：仅对阶段 1 确认有解的局面启动，在 100% Lean 4 认证的保最优规则下运行 `(f, g)` 分层同步 A\*——融合 **P1-B 精确列不交环打包下界 + 静态 `+1` 兜底 + 无损 `cutoff` 早退 + B1 宏步长强制收集**（生产硬上限 2,000 ms），在全量 1,434 局上实现 **0 偏差**、展开节点缩减 **1.294×（−22.74%）**、哈希条目缩减 **1.148×**、最大峰值内存降低 **12.0%**。
