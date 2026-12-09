# 性能回测与计时口径规范

> [!IMPORTANT]
> 本规范是 `shenzhenIO` 求解器项目的**默认性能回测开发规范**，适用于**今后每一次**性能回测、算法改造、热点优化与参数对照（不仅限于单次实验）。任何写入实验报告、文档或对外结论的性能数据，都必须先通过文末的发布前检查项。

---

## 1. 单局求解器内部计时边界

1. **单调时钟**：统一使用单调递增时钟（C++ 侧为 `using Clock = std::chrono::steady_clock`，定义见 [solver.cpp](../cppSolver/solver.cpp#L561)；Python 侧若记录外部墙钟，使用 `time.perf_counter()`）。
2. **起止点**：
   - **起点**：在输入读取、牌面解析、合法性校验与进程/线程亲和性设置全部完成之后，紧贴调用核心求解算法之前开始计时；
   - **终点**：在核心求解算法返回时立即停止计时。
3. **返回路径同口径**：无论本局结果为**证明最优（`optimal`）**、**穷尽无解（`no_solution`）**、**超时（`timeout`）**还是**内存受限（`memory_limit`）**，都必须经过同一计时终点，统一产出单局内部耗时（`search_ms` / `elapsed_ms`）。
4. **必须排除在计时区间外的开销**：
   - 进程启动与退出、CLI 参数解析、CPU 亲和性设置；
   - 文件读写、标准输入读取、文本解析（`read_input`）与牌面校验（`validate_cards`）；
   - 解路径合法性回放校验（`verify_solution`）、日志/JSON 序列化与输出（`cout`）、批次统计汇总。

### 现行代码参考锚点

| 入口 | 输入准备（计时外） | 计时起点 / 终点 | 后处理校验与输出（计时外） |
| --- | --- | --- | --- |
| 离线基准 `parallel_bench shortest-route` | [parallel_bench.cpp:322-324](../cppSolver/benchmarks/parallel_bench.cpp#L322-L324)（`limit_cpu`、`read_input`、`validate_cards`） | [parallel_bench.cpp:218](../cppSolver/benchmarks/parallel_bench.cpp#L218) → [L251](../cppSolver/benchmarks/parallel_bench.cpp#L251)（`measure_fast_optimal_space`） | [parallel_bench.cpp:252-277](../cppSolver/benchmarks/parallel_bench.cpp#L252-L277)（`process_memory`、`verify_solution`、`cout`） |
| 生产 DLL `shenzhen_solve_with_trace` | [solver.cpp:752-756](../cppSolver/solver.cpp#L752-L756)（`read_input`、`validate_cards`） | [solver.cpp:761](../cppSolver/solver.cpp#L761) → [L799](../cppSolver/solver.cpp#L799) | [solver.cpp:800-845](../cppSolver/solver.cpp#L800-L845)（统计回填、文本输出） |

> [!NOTE]
> 新增或重构求解入口时，不要把非求解 I/O、校验或重型遥测放进 `[start, stop]` 计时区间内。现行 `parallel_bench.cpp:230`（及 `solver.cpp:769,794`）在两阶段之间有一次 `process_memory()` 峰值采样（约 2 µs/局，且基线与优化版对称存在）；后续新增计时路径应避免在计时区间内引入额外系统调用。

---

## 2. 逐局独立运行与并发隔离

1. **完全重置状态**：每局必须独立运行并重置该局全部搜索状态（去重哈希表、前沿桶、路径追踪、启发式缓存等），严禁跨局复用前一局的搜索结果或缓存。推荐每局启动独立子进程（如 `route_research.py` / `backtest_history.py::measure_space` 逐局调用 `parallel_bench.exe`），或在进程内确保每次求解构造全新局部状态对象。
2. **禁止跨局并行**：不同牌局必须**串行逐局执行**，禁止多局并行跑满核而互相争抢 CPU 缓存、内存带宽与睿频预算。
3. **保留单局内部多线程**：单局内部按求解器原定配置使用多线程（例如 `cores=0` 自动 `max(1, 逻辑核数 − 2)`、10 ms 并行切换阈值），以反映真实单局延迟。
4. **独立打点**：必须对每一局单独记录内部耗时，**禁止**只测整批几百/上千局的一个总时间，也**禁止**拿整批总耗时除以局数当作单局均值或中位数。

---

## 3. 逐局原始数据留存与同条件配对比较

1. **先落盘原始数据，再做统计汇总**：
   - 回测过程中必须将每一局的原始结果实时写入逐局 JSONL（保存在 `.local-data/experiments/<YYYYMMDD-HHMMSS-主题>/`）；
   - 每条逐局记录至少包含：**牌局 ID（`case_id`）**、**求解器内部耗时（`search_ms` / `elapsed_ms`）**和**结果状态（`optimal` / `no_solution` / `partial` / `timeout` / `memory_limit`）**，建议一并保留步数、展开数、哈希条目数和峰值提交内存。
2. **同条件按 `case_id` 配对比较**：
   - 基线与优化版必须在**同一台机器**、**同一批牌局**和**相同配置**（相同线程数、超时预算、并行切换阈值、内存上限）下测试，并严格按 `case_id` 一一配对汇总；
   - 新一轮实验单独新建时间戳目录归档报告（`archives/experiments/<YYYYMMDD-HHMMSS-主题>/README.md`），**不得覆盖历史实验报告与原始数据**。
3. **按结果状态分桶，严禁混算超时**：
   - 汇总时必须明确区分**已证最优（`optimal`）**、**穷尽无解（`no_solution`）**与**超时/内存受限（`timeout` / `partial` / `memory_limit`）**；
   - **绝不把超时或内存受限中止的耗时当作已完成的求解时间**参与“已证最优耗时”均值/总和计算。
4. **内部耗时与端到端耗时严格区分**：
   - 若同时报告端到端耗时（如包含子进程启动、读盘、Python 调度的 `batch_wall_s` 或 `wall_ms`），必须在表头和正文中明确标注为「端到端 / 批次墙钟耗时」，**不得**与求解器内部耗时（`search_ms` / `elapsed_ms`）混用或互相替代。

---

## 4. 发布性能结论前必查清单

在写入任何实验报告、文档或提交性能对比结论之前，必须逐项核对以下 4 条：

- [ ] **核对计时边界**：已定位并复核本次所测二进制/入口的计时起止文件、函数与行号；确认使用单调时钟，起止点仅包裹核心求解算法且覆盖最优/无解/超时全部路径，进程启动、I/O、输入解析、结果校验与汇总均在计时外。
- [ ] **逐局隔离**：确认每局独立重置状态且串行逐局运行（无跨局并行争抢、无跨局缓存复用），单局内部多线程配置与基线一致，每局均有独立打点。
- [ ] **保存原始数据**：确认已落盘包含 `case_id`、内部耗时与结果状态的逐局原始 JSONL，所有汇总数字均由该原始文件派生；新报告独立归档，未覆盖旧报告。
- [ ] **同条件配对比较**：确认基线与优化版为同机器、同牌局、同配置且按 `case_id` 配对；结果已按最优 / 无解 / 超时分桶（未将超时混作完成时间），内部耗时与端到端墙钟耗时已明确区分标注。
