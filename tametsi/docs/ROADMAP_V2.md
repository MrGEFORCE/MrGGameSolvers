# Tametsi 第二轮路线图

基线为 `c3da2da` 加当前工作区的 GUI 修复。上一轮记录保留在 [ROADMAP.md](ROADMAP.md)。按阶段独立交付和验收。第一阶段的可复制任务见 [PHASE_1_PROMPT.md](prompts/PHASE_1_PROMPT.md)。

## 已处理的界面问题

- 自动控制合并成一个 F9 开关，工具栏保留同一开关作为热键被占用时的入口。主线连续推进，额外关单关运行。再次按 F9 取消未派发动作。
- 连接时不再自动推荐关卡。保留手输补全、绑定时的标题冲突提示、执行前身份检查、连续推进时的下一关校验。
- 手动预览和执行都会切到游戏并等待一秒。预览只生成一个可执行动作，展示同轮候选。原来按钮刷新早于计划写入，现在收到计划后立即刷新。执行复用同一动作 ID，不能静默改点别处。
- 轨迹前后导航只在打开轨迹时显示。颜色计数逐组分行，推理依据和历史区改为可拖动分隔。
- 已做模拟及离屏测试。实机应检查 F9 启停、预览后单击、前台切换失败、窗口缩放和多颜色棋盘。

## 现有行为和初测

`solver/deduction.py` 的传播会迭代到没有新增结果。剩余约束会做一次整数可行性检查，有传播结果时跳过 `_forced_variables`，因此可能漏掉同一帧能证明的其他动作。该函数通过寻找与基准解不同的可行解排除不确定变量，不需要枚举所有雷图。默认 15 秒是每次求解的时间预算，无固定搜索深度。`live/step.py` 另有最多 20 次可见旗重证循环。候选数量、计划批大小、最终发送数要分别看。

本机单次离线抽样。载入已有标定、模板和计数缓存，预热一次，再取 5 次中位数。整帧 CV 计时覆盖 recognize，求解计时覆盖 solve_round。完整推理列仅为内存中移除提前分支后的单次对照，限时 3 秒，不代表正式版本或实机整轮耗时。对照使用同一观察，将画面旗作为已知雷，仅用于耗时实验。生产路径必须先证明旗。

| 保存帧 | CV 毫秒 | 原求解毫秒 | 完整求解毫秒 | 动作数变化 |
| --- | ---: | ---: | ---: | ---: |
| UFO | 158.7 | 1.2 | 8.7 | 12 → 12 |
| Doughnut | 243.1 | 0.7 | 1.7 | 10 → 10 |
| Menger Sponge | 312.3 | 1.8 | 25.6 | 3 → 22 |

Doughnut 帧处于 needs-review，只作为诊断样本。全部样本均未发送输入，未计入截图、等待、标题识别、点击前复核、鼠标和 GUI。Menger Sponge 的单次 cProfile 中，243 次 tile_visual 累计约 197 ms，114 次 GlyphStore.match 累计约 190 ms，包含 5472 次模板相关性计算。剖析自身有额外开销，累计耗时不能和表中数字直接相加。

## 第一阶段　完整推理和实机计时

1. 先加计时再改策略。为原策略和完整策略保留同帧离线对照入口。正式运行默认完整策略。冻结一次公开观察，传播后对残余变量做完整强制性证明，合并去重并保持稳定顺序。保留全局雷数、跨区线索和颜色耦合。新翻开的数字只能在下一帧参与。
2. 核查从 solve_round、solve_snapshot、plan_batch 到实际派发的每次过滤。单步 limit=1 只限制发送，手动批上限仍生效。自动默认发完本轮可执行动作，已自动展开、已有旗、纠错、取消、失焦、胜利等需分类记录。不可把未证实的旗当成已知雷。
3. 复用 LiveAdapter.timings_totals、事件 timings、批次条目，在本机输出按局与按批次的 JSONL 和摘要。区分捕获、主动等待、CV、标题、求解、计划预检、点击前复核、每格探测、输入、批尾、界面等待。记录重试、样本数、时间中位数及 P95。嵌套计时明确标注，不能重复累加。日志无截图、雷位、完整路径或窗口标题。
4. 不可行或超时按现有策略安全停止，不能把未证明变量当成已确定。完整性与点击正确性分开验收。详见第一阶段任务。

验收时先用模拟脚本和小盘穷举，再由用户选同一窗口尺寸的稀疏、密集、异形棋盘各一局。建议 UFO、Cyclone、Menger Sponge。只需正常用 F9，停止或胜利后交付摘要。以每局耗时、每局批次、每百个有效动作耗时和误停次数比较，不能只看单次求解。

### 第一阶段验收记录

状态：代码、离线基准、实机链路、回归测试与文档已完成，**未提交、未推送、未启动任何真实点击/按键**。仍在等待人工实机复核（见下「未通过 / 未做 / 仍需人工验证」）。

改动（`c3da2da` + 本轮开始时的 GUI 修改之上，仅列本阶段触碰的文件）：

| 文件 | 改动 |
| --- | --- |
| `solver/deduction.py` | 传播后不再提前返回：默认 `strategy="complete"` 对残余变量做强制性证明并与传播结果合并去重；保留 `strategy="legacy"` 作离线对照；分段计时（`constraints/propagate/model_build/feasibility/forced`）与诊断计数 |
| `solver/model.py` | `RoundResult` 增加 `stages` / `propagation_actions` / `exact_actions` / `frontier_tiles` / `model_calls`，全部 `compare=False`，既有等值断言不受计时抖动影响 |
| `solver/__init__.py` | 导出 `STRATEGIES, STRATEGY_COMPLETE, STRATEGY_LEGACY` |
| `solver/test_complete.py` | 新增 13 个用例：混合推理合成盘、legacy 对照、未知策略、无约束格、不可行、超时、可见旗不被当已知雷、依据可复证、固定种子 120 例穷举逐格核对 |
| `solver/README.md` | 补完整策略、诊断字段与同帧对照入口 |
| `live/perf.py` | 新增：每局一份 JSONL、四条关闭/降级路径、`summarize`/`format_summary`/`python -m tametsi.live.perf` |
| `live/test_perf.py` | 新增 25 个用例：落盘、缓冲、换局、等级名净化、三条关闭开关、两类写失败降级、汇总口径、控制器自动开日志与批次口径 |
| `live/bench.py` | 新增同帧离线对照 CLI（预热 1 + 重复 5，输出动作集合差异、状态、分段耗时；`--flags-as-mines` 复现路线图口径） |
| `live/recognize.py` | 整帧识别分段：`background/sample/classify/counts/clues/total`（切到 `perf_counter`） |
| `live/window.py` | `capture_canvas` 回填 `settle/geometry/grab/total`（切到 `perf_counter`） |
| `live/run.py` | `LiveSnapshot.wait_s`/`capture_timings`、标题校验计时、求解诊断透传、`begin_run/end_run` 与 `report.totals["perf"]`、审计放宽为「记录动作 ⊆ 证明集合」并另记 `candidates_maximal` |
| `live/session.py` | `begin_run/end_run/close`、`round`/`action`/`batch`/`pause` 事件、`batch_size=0` 一轮发完、`PerfLog` 延迟导入 |
| `live/step.py` | 可见旗重证界改为 `len(可见旗)+1`，未收敛报 `ERROR` 不发输入；`trace` 回填轮数/上界/可见旗/已确认雷 |
| `live/timing.py` | `batch_size` 默认 `0`（本轮全部），`baseline()` 保持 1，`fast()` 用 0 |
| `live/test_absorb.py` | 新增 7 个用例：25 面旗必须收敛（旧硬编码 20 轮不够）、累计雷缩短循环、无旗只解一次、非 PROGRESS 不重证、未证明的旗不入 `confirmed_mines` |
| `live/test_run.py` | 新增 1 个用例：连续运行给出可交回的日志路径与 `end` 行；`TEST_TIMING` 显式 `batch_size=1` 保持旧断言 |
| `live/test_identity.py` | `TEST_TIMING` 显式 `batch_size=1` |
| `gui/live.py` | `begin_perf/end_perf`，`unbind()` 先收尾；去掉「fast 预设时把批大小改成整盘格数」的特判 |
| `gui/app.py` | F9 启动、停止、胜利、失败四处收尾日志（原有 GUI 修改保持不变） |
| `live/README.md` | 新增「第二轮阶段 1」：完整策略、基准命令与数据、日志位置/关闭/事件/汇总示例、批次口径、限制 |

复现命令（仓库根目录；本机 `python` 缺 numpy/scipy，实际用 `D:/app/programming/python312/python.exe`，以下 `python` 等价替换即可）：

```bash
python -B -X utf8 -m unittest discover -s tametsi/solver -t .    # Ran 38 tests ... OK
python -B -X utf8 -m unittest discover -s tametsi/live -t .      # Ran 185 tests ... OK
QT_QPA_PLATFORM=offscreen python -B -X utf8 -m unittest discover -s tametsi/gui -t .  # Ran 36 tests ... OK
python -m tametsi.live.bench                                     # 三帧同帧对照
python -m tametsi.live.bench --flags-as-mines                    # 复现路线图数字
python -m tametsi.live.perf                                      # 汇总本机日志
```

共 259 个用例，**跳过 0、失败 0**。

数据（本机 Python 3.12，numpy 1.26.4 / scipy 1.13.1；预热 1 次 + 重复 5 次，取中位）：

| 保存帧 | 旧策略毫秒 | 完整策略毫秒（P95） | 动作数（生产口径） | 动作数（`--flags-as-mines`） |
| --- | ---: | ---: | ---: | ---: |
| Menger Sponge `extra:X853` | 2.4 | 26.9（30.7） | 26 → 45 | 3 → 22 |
| UFO `preset:31` | 0.9 | 8.2（8.8） | 12 → 12 | 12 → 12 |
| Doughnut `preset:29`（needs-review） | 1.0 | 2.5（2.7） | 58 → 62 | 10 → 10 |

- `--flags-as-mines` 三行与路线图初测（3→22、12→12、10→10）一致；生产口径 Menger 由 26 增至 45，原因是 23 面可见旗在正式路径上必须先证明，不是额外的推理口径。
- 完整策略分段（Menger，毫秒）：`constraints 0.09 / propagate 0.30 / model_build 0.51 / feasibility 1.66 / forced 24.22`（17 次 HiGHS 调用）。耗时几乎全在强制性证明，故本阶段不做原生加速，留给第二阶段按实测热点处理。
- 合成盘（`x=0, a+b=1, b+c=1, a+c+d=1, e+f=1`）一轮输出 `reveal:x,a,c` + `flag:b,d`，`e,f` 不动；`propagation_actions=1`、`exact_actions=4`、`frontier_tiles=6`。固定种子 `20260513` 的 120 例随机小盘与穷举可行解逐格核对动作集合与方向全部一致。
- 时钟：Windows 的 `time.monotonic()` 是 `GetTickCount64`（1/64 秒），实测把 10 ms 级分段量化成 0/15.6 ms；本阶段新增与改写的计时统一改用 `time.perf_counter()`（`QueryPerformanceCounter`）。`batch.tail_confirm` 与按压缩放间隔仍与 `on_press` 的 `monotonic` 时间戳同源，保持原时钟（分辨率 1/64 秒）。

未通过 / 未做 / 仍需人工验证：

- 未写 C++、未进第二阶段（按约定）。
- **未做任何实机输入**：F9 启停、真实窗口下的整轮耗时、连续过关、失焦暂停均未由我触发。需要用户在同一窗口尺寸下各跑一局稀疏（UFO）、密集（Menger Sponge）、异形（建议 Cyclone），交回 `tametsi/live/.local-data/perf/<关卡>/` 下的 `*.jsonl`。
- 实机需重点核对：日志里 `round.capture` 与 `round.recognize` 的 P50 是否符合预期、`batch.tail_confirm` 是否明显偏大、`round.solve.forced` 在长尾局是否占主导、每百个确认动作耗时是否随批次下降、误停（`end` 的 `code`）是否只出现在真实异常。
- Doughnut 那一帧仍是 `needs-review`，只作异常样本，未作为成绩口径。
- 「可见旗 > 20 面」的收敛界只在合成盘（25 面旗）上回归，真实关卡尚未遇到该规模。
- 跑 `tametsi/live` 单元测试会往 `tametsi/live/.local-data/perf/synthetic/` 写模拟局日志（已忽略，可整目录删除），与真实关卡目录分开。

回退方式：

- 只回退推理口径：把 `solve_round` 的默认 `strategy` 改回 `legacy`（一行），或调用处显式传入；界面、预检、审计逻辑不变。
- 回退批次：`TimingConfig(batch_size=1)` / `--batch-size 1` / `--no-batch`。
- 关闭日志（不删代码）：`TAMETSI_PERF=0`，或放 `tametsi/live/.local-data/perf/DISABLED` 文件；写盘失败时日志本身会自动停用。
- 整体回退：本轮**未提交**，`git checkout -- tametsi/` 可丢弃全部改动（新增文件用 `git clean` 只会影响未跟踪文件，`.local-data/` 已忽略）。

## 第一阶段复验与实机基线

完整推理和默认批次行为通过。计时与异常诊断有缺口，列入 2A。复跑 solver 38、live 185、gui 36 项全部通过。默认离线基准中 Menger Sponge 同一观察从 26 个动作增至 45 个，其中 23 面画面旗没有预先当作已证实雷，与上文 3 → 22 的口径不同。两者都多证明 19 个动作。

2026-12-13 实机日志仅取 perf 中下列三个目录，排除 synthetic。耗时截至最后 batch 事件，含启动等待。

| 关卡 | 轮数 | 候选与计划 | 发送 | 逐项确认 | 耗时 | 结束情况 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| X894 Satellite | 14 | 179 | 178 | 172 | 38.79 s | 胜利，末批 6 项只记 sent |
| X895 Mandala | 8 | 291 | 290 | 288 | 47.32 s | 胜利，末批 2 项只记 sent |
| X896 Weave | 16 | 246 | 245 | 245 | 55.54 s | 末批 2 项确认后 inconsistent，随后解绑 |

三局合计 716 个候选、713 次发送、3 次跳过、0 个未发送。精确推理贡献 435 个候选。胜利时整批结束不能当作每项均已核对，也不能据此断言漏点。Weave 缺少差异明细，原因未定。

| 38 轮指标 | 中位数 ms | P95 ms |
| --- | ---: | ---: |
| 计划帧识别 | 457 | 567 |
| 求解 | 16 | 72 |
| 计划预检 | 215 | 816 |
| 执行前识别 | 461 | 574 |
| 执行前重解 | 16 | 71 |
| 执行后识别 | 474 | 597 |

37 个多动作批次的首击前等待估算为 batch.t_ms − round.t_ms − span − tail_confirm，中位 846 ms，P95 1592 ms。它含 GUI 调度和日志开销，不能当作屏幕实际呈现到首击的精确测量。action 事件是事后集中写入的。计划预检发生在 round 记录之前，执行时另有一遍逐目标预检，后者没有独立计时。三次识别合计约 50.5 s，两次求解合计 2.21 s。批内探测抓帧和读格各累计 25.0 s 和 11.3 s，和批次跨度重叠。

## 第二阶段　按实测热点优化 Python 路径

分三次交付，每步单独对比，不同时改求解策略。先执行 [2A 任务](prompts/PHASE_2A_PROMPT.md)。

### 2A　首击延迟、重复预检与日志纠偏

- live/step.py 的 preflight 和 live/run.py 的 probe 都调用 read_tile，默认会重新执行全图 frame_background 和 np.unique。对同一帧优先复用已识别的目标读数或背景色。不同帧继续检查游戏身份、目标状态、窗口和焦点。对 Menger Sponge 开局前 30 格，预热后 3 次中位数从 462 ms 降至 46 ms，读数相同（2A 复测 458.9 → 30.5 ms，见下）。这只测了单帧读格，不是整局加速比。
- 补齐从 GUI 接收计划到实际首次按下的阶段计时和 Weave 异常差异，修正日志编号、背景计时和胜利口径。自动运行不触发解释或复证 UI 任务。验收使用相同输入、相同动作集合和安全拦截结果，报告每目标预检和首击延迟。

#### 2A 验收记录

代码改动（均未提交）：

| 文件 | 改动 |
| --- | --- |
| `live/latency.py`（新增） | 首击链路 14 个标记的纯函数：`CHAIN`、`mark`、`chain`、`missing`；统一用 `time.perf_counter()`（`monotonic()` 在 Windows 只有 1/64 s 分辨率）。 |
| `live/recognize.py` | `Recognition.background` 记下本帧主色；`same_frame_reading()` 只在同帧、同标定、同主题时返回已算读数；识别计时器移到 `frame_background` 之前；新增 `background` 分段。 |
| `live/step.py` | `preflight` 拆成窗口级核对与目标级核对，新增 `recognition` 参数；新增 `preflight_many()`，同一帧上整批计划共用一次窗口核对；新帧不复用旧读数。 |
| `live/run.py` | `ApplyOutcome.marks`；`apply()` 支持传入标记；单步与批次都记录 verify / identity / solve / planned / preflight / probe / press / last / tail；批次预检走 `preflight_many`；新增 `conflict_report()`。 |
| `live/session.py` | 业务 ID 与日志序号分离（`_perf_batch_seq` 不再递增 `_batch_seq`）；round / snapshot / batch / action 稳定 ID；在途批次未收尾时延后关闭日志；`mark()` 转发标记；解释调用计数。 |
| `live/perf.py` | `PERF_VERSION = 2`；新增 `legacy_first_press()`、首击链路全部阶段、`end_reasons`、`conflicts`、`explain_calls`；汇总同时输出实测与旧日志估算两种口径。 |
| `live/input.py` | `send_click` 的按下时间改用 `latency.now()`。 |
| `live/report.py` | 背景色分析优先用 `recognition.background`。 |
| `gui/app.py`、`gui/live.py` | 计划到达、画板提交绘制、派发开始三处打点（`gui` / `paint` / `dispatch`）；自动运行时拒绝解释与复证请求；暂停时先收尾日志。 |
| `live/bench_read.py`（新增） | 同帧读格微基准：逐格重算背景 / 复用同帧背景 / 复用识别读数三档对照，并校验三档读数逐格相同。 |

复现命令（仓库根目录，`python` 指本机 3.12）：

```
python -B -X utf8 -m unittest discover -s tametsi/solver -t .
python -B -X utf8 -m unittest discover -s tametsi/live -t .
QT_QPA_PLATFORM=offscreen python -B -X utf8 -m unittest discover -s tametsi/gui -t .
python -m tametsi.live.bench_read --repeats 5 --warmup 1
python -m tametsi.live.perf tametsi/live/.local-data/perf/X894 \
    tametsi/live/.local-data/perf/X895 tametsi/live/.local-data/perf/X896
```

测试数：solver 38、live 219、gui 36，全部 OK。新增 `test_preflight.py`（12 项：同帧复用、新帧失效、RESET、读格基准冒烟）、`test_latency.py`（6 项）、`test_perf.py` 增至 41 项（含暂停/重绑独立汇总、冲突诊断、日志开关不影响执行、旧 JSONL 兼容）；`compileall` 通过。

旧日志基线（同一口径复算，排除 synthetic）：38 轮、38 批、37 个多动作批次，首击 P50 846.2 ms、P95 1578.2 ms、最大 2049.3 ms、最小 610.3 ms。分关 P50/P95：X894 13 批 729 / 860，X895 8 批 1503 / 2049，X896 16 批 892 / 1006。P95 与上文 1592 ms 的差是取整与分位算法差异，不是新数据。

同帧读格（Menger Sponge 开局前 30 格，预热 1 次、重复 5 次）：

| 读法 | 合计中位 ms | 单格中位 ms | 单格 P95 ms |
| --- | ---: | ---: | ---: |
| 逐格重算背景（阶段 1） | 458.9 | 15.20 | 20.46 |
| 复用同帧背景 | 30.5 | 0.71 | 2.65 |
| 复用识别读数 | 0.1 | 0.00 | 0.00 |

三档逐格读数（状态、数值、文本、置信度、填充色、备注）完全一致。本帧背景色单独计算 13.3 ms。与上文 462 → 46 ms 的差异来自预热次数和机器负载，倍率一致（约 15×）。

日志口径变更（读新日志时必须知道）：

- 旧日志 `round.recognize.background` 恒为 0.006 ms，是阶段 1 计时器在 `frame_background` 之后才启动导致的漏计；那一次全图 `np.unique` 约 10–20 ms 既没进 `background` 也没进 `total`。新日志把它计入，所以 `recognize.total` 会比旧日志天然大约 10–20 ms，不能直接相减当回归。
- 旧日志只有 `batch.t_ms − round.t_ms − span − tail_confirm` 估算，新日志有 `plan/gui/paint/dispatch/apply/verify/identity/solve/planned/preflight/probe/press/last/tail` 实测标记，汇总里两种口径分行显示。
- `action` 事件的按下时间戳键名由 `press_monotonic` 改为 `press_t`（值是 `perf_counter`，旧名会诱使别人去减 `time.monotonic()`）；读取路径对旧键仍兼容。
- `paint` 只代表画板提交绘制，不代表屏幕真正呈现；屏幕呈现到首击之间还有 Qt 重绘与合成延迟，日志测不到。

未覆盖与未验证：

- 没有任何新实机数据，因此离线省时**不能**折算成整局提速；首击延迟的实测 P50/P95 要等用户复测后才成立。
- `preflight_many` 省下的窗口查询次数只在单元测试里按调用次数验证（`find_window` 1 次 vs N 次），没有离线耗时数字：它依赖真实窗口句柄。
- 屏幕呈现延迟、DWM 合成、目标机负载差异均未测量。
- Weave 末批 inconsistent 的差异诊断只在合成场景验证过，真实触发还有待复测复现。

回退方式：

- 只回退读格复用：`read_tile` / `preflight` / `preflight_many` 不传 `background` 与 `recognition`，即回到逐目标重读。
- 只回退批量预检：`LiveBackend.preflight_many` 委托逐个 `preflight`（session 侧已按「有则用」处理）。
- 只回退日志：`TAMETSI_PERF=0`。
- 整体回退：本轮**未提交**，`git checkout -- tametsi/` 丢弃改动；新增文件（`latency.py`、`perf.py`、`bench*.py`、`test_*.py`）用 `git clean -n` 先看再删，`.local-data/` 已忽略。

#### 2A 实机复验（2026-12-13）

性能优化通过，冲突诊断部分通过。复跑 GUI 36、solver 38、live 219 项均通过。对比 perf v1 与 v2 同三关，从会话开始到最后一批记录为止，排除暂停后的空等和另一次零轮的 X894 身份不符会话。每关每版只有一次样本。

| 关卡 | 轮数 | 旧版秒 | 新版秒 | 两版终态 |
| --- | ---: | ---: | ---: | --- |
| X894 Satellite | 14 | 38.79 | 33.36 | 胜利 |
| X895 Mandala | 8 | 47.32 | 38.44 | 胜利 |
| X896 Weave | 16 | 55.54 | 48.80 | inconsistent |

- 合计 141.65 → 120.60 秒，减少 14.9%。两版 716 条动作的类型、格号、处置和顺序完全一致。各有 3 个连开跳过，713 个已发，705 个逐项确认，8 个在胜利批次结束时仅记已发。新版三个会话 explain_calls 均为 0。
- 38 轮预检合计 10.60 秒 → 12.4 毫秒。37 个多动作批次按旧口径估算的首击 P50/P95 从 846/1592 降为 655/858 毫秒。新版直接测得 653/856 毫秒，GUI 提交绘制 P50 约 8 毫秒。预检降幅不能解释全部墙钟差异。
- 新版三段整帧识别累计约 50.27 秒，批内抓图与读格合计 36.42 秒，两次求解累计 2.21 秒。分项用于排序，不把计时相加当作整局耗时。优先优化 CV。
- Weave 第 16 批翻 431、标 430 均确认。离线核对 393 格、109 雷，已开 284 格，末两步正确。首帧与移开光标后的复读均新增 431=2，没有旧数字被改写或丢失。total 和三个颜色计数全部退出观察，胜利检测未通过（score 0.662）。日志缺少消失前的计数值、排除原因与胜利分项，尚不能区分过渡帧与稳定胜利画面漏检。[终局复核](prompts/PHASE_2A_FOLLOWUP.md) 已暂搁。

### 2B　跨帧增量识别

先做 [2B-1 连续自动运行复用批尾快照](prompts/PHASE_2B1_PROMPT.md)，独立验收后再做下述逐格增量识别。snap 是计划和确认事件编号。GUI 连续运行当前有计划、执行前重验、批尾三次整帧识别，另有逐目标探测。三局 35 个非首轮的计划抓图与识别共 16.62 秒，作为潜在优化量，不能直接折算成实测收益。

- 每个绑定会话有独立缓存。首帧全识别。布局、线索覆盖、已确认的绝对线值和几何掩膜只构建一次。公开线值与画面倒计数分开，HUD 和可变计数仍要更新。公开值不可充当新帧身份证据。
- 对上一帧已翻格和已标雷格先做低成本像素变化检测。未变则跳过 OCR 和复杂取样，变化、可疑、上批目标、邻域连开或撤旗时重读。未知格先做轻量分类，避免对未翻格做字符识别。局部探测优先测小区域抓取和坐标换算，不盲用历史状态。
- RESET、撤旗、回到菜单、窗口或布局变化、手动接管、身份冲突、计数不符时废弃相应缓存并全读。沿用悬停异常移开后补读一次且不重发。周期抽检，对比完整识别，发现差异先停止派发。记录跳过格数、重读原因、全读回退率、整轮 P50/P95。
- 验收按时间顺序重放真实或合成帧，比较全读和增量模式每一步的可用观察、已证明雷、动作和暂停原因。尤其覆盖从中局 RESET、未变数字被改写、已插旗变回未知、零线索、胜利与换关。单张静态图不能验收跨帧正确性。

#### 2B-1 验收记录：连续自动运行复用批尾快照

做法：批尾确认本来就要抓一张整帧（`_confirm_batch` 的 `after`），但下一轮 `prepare` 又调
`adapter.refresh()` 把它清掉、重新抓一张。2B-1 只打通这一处：`gui/app._auto_tick` 调
`live.prepare(limit=None, carry=True)`，`session._prepare_once` 把 `carry=True` 传给
`adapter.observe(carry=True)`，由 `LiveAdapter.carry_decision()` 判定上一批批尾帧能否直接用于本轮
规划。命中时只复用**像素与识别结果**，`solution` 置空后照原流程重解，因此计划、预检、执行前重验、
逐目标 probe、批尾确认、胜利判断全部保留。首轮（`prepare_auto`）、手动预览（`act_prepare`）、单步、
暂停恢复、重试一律不带 carry，仍抓新帧。

复用条件（`carry_decision` 按序判定，任一不成立即抓新帧并记原因）：
`no-tail`（没有批尾帧）→ `replaced`（当前快照已不是那张批尾帧）→ `level-changed`（换关）→
`disabled`（开关关闭）→ `stop:<code>`（该批有停止/未确认）→ `untrusted:<status>`（批尾不可信）→
`conflict`（批尾整帧冲突）→ `victory`（已到终局）→ `cancelled`（已请求取消）→
`unknown-age`（帧没有抓帧时刻）→ `stale`（帧龄超上限）。命中后一次性消费（同一张帧不得连续规划两轮），
且必须先过 `identity_stop()`：身份不成立就退回新抓帧、由原流程按同样规则停机，不新增停机路径；
胜利帧照常走终局事件。

帧龄口径：`LiveSnapshot.captured_at` 记的是**像素真正到手**的时刻，`carry_max_age`（默认 2.0 秒）
从那一刻算起，不用「现在减识别耗时」——否则识别越慢反而越显新鲜。

| 文件 | 改动 |
| --- | --- |
| `live/run.py` | `LiveSnapshot` 增 `captured_at` / `source`；`capture()` 记抓帧时刻；新增 `_tail_carry`、`record_snapshot(purpose=)`、`_count_capture`、`_note_tail`、`invalidate_carry`、`carry_decision`、`_note_reuse`、`_observe_carried`；`observe(carry=)` 命不中即等价 `refresh()`；抓图调用点全部标用途（`plan/verify/tail/retry/final/bind`），每动作 probe 单独计数；`press_monotonic` 改名 `press_t`（旧键仍兼容）。 |
| `live/session.py` | `prepare(limit, *, carry=False)`；`request_stop` / `pause` / `_end` 各自作废复用资格；`_perf_round` 写 `reused` 与 `reuse`，复用时 `ms.capture/recognize` 写 `null`；`end` 行带 `captures` / `reuse`。 |
| `live/timing.py` | 新增 `carry_tail`（独立回退开关，默认开）与 `carry_max_age`。 |
| `live/perf.py` | 汇总新增按用途的整帧抓图、复用命中/失效/失效原因/被作废、复用轮次，并分行输出。 |
| `live/cli.py` | 新增 `--no-reuse`（等价 `carry_tail=False`）。 |
| `gui/app.py`、`gui/live.py` | 连续运行走 `carry=True`，手动预览与首轮不带；`TAMETSI_REUSE=0` 时 `timings` 强制 `carry_tail=False`。 |
| `live/test_reuse.py`（新增） | 15 项：抓图账目、开关两侧动作/处置/终态一致、失效原因、RESET/失焦/取消/身份失败/胜利、日志字段。 |
| `gui/test_controls.py` | 3 → 5 项：自动 tick 带 carry 而手动预览不带；`TAMETSI_REUSE` 开关语义。 |

复现命令（仓库根目录，`python` 指本机 3.12）：

```
python -B -X utf8 -m unittest discover -s tametsi/solver -t .
python -B -X utf8 -m unittest discover -s tametsi/live -t .
QT_QPA_PLATFORM=offscreen python -B -X utf8 -m unittest discover -s tametsi/gui -t .
python -m tametsi.live.perf tametsi/live/.local-data/perf/X894 \
    tametsi/live/.local-data/perf/X895 tametsi/live/.local-data/perf/X896
```

测试数：solver 38、live 234（2A 为 219）、gui 38（2A 为 36），全部 OK，`compileall` 通过。

抓图账目（假后端走 `session` 同一条连续调用路径，按 `capture_purposes` 与 `backend.capture` 调用数核对）：

- 单动作 4 轮：整帧 3×4 = 12 → 9（2N+1），`plan=1`、`verify=4`、`tail=4`、无 probe；复用命中 3 次。
- 多动作 3 轮（每轮 2 个动作）：整帧 9 → 7，`probe=6` 单列；后端总抓图 13 = 7 整帧 + 6 probe。
- 关掉 `carry_tail`：整帧回到 3N，`hits` / `misses` 均为 0，动作、处置、终态与开启时逐项相同。

三局旧日志对照（`perf_version=2` 的同一批文件；整帧抓图按「每轮 plan/verify/tail 各一」计，
probe 按 2A 的「每动作一次裸抓」由动作数推算，旧日志没有用途拆分）：

| 关卡 | 轮数 | 动作 | 整帧抓图（现状） | 整帧抓图（复用后） | probe（不变） | 计划抓图+识别 P50/P95 ms | 非首轮计划阶段合计 | 到末批确认 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| X894 Satellite | 14 | 179 | 42 | 29 | 179 | 342 / 415 | 4.50 s | 33.36 s |
| X895 Mandala | 8 | 291 | 24 | 17 | 291 | 572 / 629 | 3.99 s | 38.44 s |
| X896 Weave | 16 | 246 | 48 | 33 | 246 | 543 / 634 | 8.13 s | 48.80 s |
| 合计 | 38 | 716 | 114 | 79 | 716 | — | 16.62 s | 120.60 s |

- 「复用后」一列是**离线账目**：每局 2N+1（首轮三张，其后每轮 verify + tail 两张），114 → 79，少 35 张（−30.7%）。
- 复用率的上限是 35/38 = 92%（首轮必然不复用）。真实命中率取决于每局批尾是否 `trusted`、帧龄是否落在
  `carry_max_age` 内、期间有没有暂停/失焦/RESET，这些只有实机日志能给出。
- 16.62 秒是非首轮**计划阶段抓图+识别**的实测合计，也就是本阶段最多能省掉的那部分；复用仍要重解、
  重做预检与身份核对，且原来的 120.60 秒里还含等待与派发，所以**不能**把它当成整局提速比例。
- 轮间间隔（上一批批尾确认结束 → 下一轮计划开始，P50/P95）：X894 496 / 553 ms、X895 749 / 777 ms、
  X896 637 / 737 ms。复用后这一段理论上少掉抓图与识别，实测值待复测。
- 动作序列未受影响：三局旧日志的 `(kind, tile, disposition, sent)` 序列 sha1 分别为
  `894fc8325361` / `311dddca157f` / `af4a6efa9839`，复测后用同一口径重算即可对比。

未覆盖与未验证：

- 上面为开发期估算，后续实测见下。
- 复用帧的识别结果与「同一时刻新抓一张」在像素层面是否等价的实机验证没有做：单元测试只能证明
  同一张合成帧的两条路径给出同一份观察，证明不了现实里画面在批尾之后确实没有再动。
- 复用带来的收益全部落在计划阶段之前；批内 probe 与批尾确认的整帧数量不变，这部分未优化。
- 逐格增量识别未做（属 2B 后半），条带/掩膜缓存也未动。

回退方式：

- 只回退复用：`TimingConfig(carry_tail=False)`、CLI 加 `--no-reuse`、或环境变量 `TAMETSI_REUSE=0`
  （GUI 侧 `reuse_enabled()` 读它并在 `timings` 里强制关闭）。其余安全检查一律不变。
- 只回退日志新字段：`TAMETSI_PERF=0` 关日志；新字段是追加的，旧 JSONL 读取路径未改。
- 整体回退：本轮**未提交**，`git checkout -- tametsi/`；新增文件 `live/test_reuse.py` 单独删；
  `.local-data/` 已忽略。

#### 2B-1 实机复验（2026-12-13）

通过。对比 12:43 至 12:45 与 13:13 至 13:15 开始的同三关会话，截止各自最后一批。每版每关一次。

| 关卡 | 2A 秒 | 2B-1 秒 | 复用 | 终态 |
| --- | ---: | ---: | ---: | --- |
| X894 | 33.36 | 29.17 | 13/13 | 胜利 |
| X895 | 38.44 | 34.71 | 7/7 | 胜利 |
| X896 | 48.80 | 40.84 | 15/15 | inconsistent |

共 120.60 → 104.72 秒，耗时下降 13.2%。716 条动作的类型、格号、处置及顺序完全相同。35 次机会全部命中，最大帧龄 674 ms。常规整帧识别从旧流程预计 114 次降到实测 79 次（计划 3、执行前 38、批尾 38），另有重试 1 次、逐目标 probe 715 次。批尾日志到下一轮计划日志 P50/P95 从 612/761 降到 137/209 ms，37 个多动作批次计划至首击从 653/856 变为 652/849 ms。

实测后补上复用无动作时新抓一帧复核、重试尾帧不复用、避免重复记录识别分项，以及确认胜利后右上总数与颜色显示归零。离屏回归 GUI 39、solver 38、live 235 全通过。补修后未重跑实机。按用户意见暂搁 2A 终局专项，Weave 记录未确认胜利，不能仅凭 HUD 缺失判胜。下一步执行 [2B-2 增量识别](prompts/PHASE_2B2_PROMPT.md)。

#### 2B-2 验收记录：逐格增量识别

只动整帧识别。批尾复用、执行前新抓图、身份校验、重解、按下前检查、逐目标 probe 与批尾确认
全部保留；求解策略、C++ 与 Weave 终局专项都没碰。

做法三件：

1. **几何取样按会话缓存**。多边形栅格化、内缩区、描边环只依赖标定与主题，第一次算完就存，
   每帧仍然读实际像素（`TileGeometry` + `FrameCache.geometry`）。
2. **逐格变化检测**。上一帧整图留在缓存里；某格可沿用的条件是「取样窗口内的像素逐字节相同
   + 帧背景相同 + 标定/主题/字库/阈值未变 + 不是上批目标」。满足就沿用上一帧的取样与读数，
   不重算栅格、不做字符匹配；任何一项不满足就重读。**只沿用已翻开与已标雷格**，未翻格
   （下一步动作的候选）、问号格与读不出的格逐帧重读。
3. **抽检与比对**。`on` 模式每 5 帧整帧全读一次，把「本来会跳过的读数」与全读结果逐格比；
   出现影响动作的差异就整帧转待复核（暂停派发）、作废缓存并记录。`compare` 模式每帧都全读，
   但仍算出「本来会跳过谁」并比对，用于诊断而不省时间。

失效清单：暂停/失焦/恢复、停止、终局、换关、重标定、客户区尺寸或 DPI 变化、手动预览
（`refresh`）、撤旗（单步与批次）、批尾冲突、整帧待复核（`needs-review`/`recalibrate`）、
同关 RESET。上批点过的格登记为「下一帧必须重读」。

| 文件 | 改动 |
| --- | --- |
| `live/incremental.py`（新增） | `FrameCache`：签名（关卡/尺寸/标定/主题/字库/阈值）、逐格判定与原因、一次性强制重读、抽检比对、作废计数、内存估算、`perf_summary`。 |
| `live/recognize.py` | 取样拆成 `TileGeometry`（几何）+ `visual_from_geometry`（像素）；`tile_visuals(geometry=, only=)`；`recognize(cache=)` 接线；`Recognition.incremental`；分段新增 `change`。 |
| `live/run.py` | `LiveBackend.frame_cache`；`invalidate_frames` / `force_frames`（后端与适配器两层）；几何/尺寸/DPI 变化、撤旗、冲突、`refresh`、RESET 处作废；验证帧与批尾帧记录识别分项与增量判定；批尾后强制重读本批目标。 |
| `live/session.py` | `_invalidate_frames` 随暂停/停止/终局一起调用；`round.incremental`、`batch.verify_recognize_ms` / `after_recognize_ms` / `verify_incremental` / `after_incremental`；`end.incremental`。 |
| `live/perf.py` | 汇总新增「逐格增量识别」行（沿用格数/比例、整帧全读帧数、抽检次与不一致格数、重读原因、缓存作废）；旧日志没有这些字段照常读。 |
| `live/timing.py` | `incremental_mode`（`off`/`on`/`compare`，默认 `on`）、`audit_every`（默认 5，0 表示不抽检）。 |
| `live/cli.py` | `--no-incremental`（`off`）、`--incremental-compare`（`compare`）。 |
| `gui/live.py` | `TAMETSI_INCREMENTAL=0` 关闭、`compare` 进入比对模式，`timings` 据此下发。 |
| `live/glyphs.py` | `GlyphStore.revision`：补学模板会让逐格缓存失效。 |
| `live/bench_incremental.py`（新增） | 真实有序帧序列回放：同一帧全读 vs 增量，逐格/观察/求解动作三项对照 + 耗时。 |
| `live/test_incremental.py`（新增） | 22 项：判定与原因、抽检、开关、作废、几何缓存、日志字段、旧日志兼容、后端钩子。 |
| `gui/test_controls.py` | 40 项（新增 `TAMETSI_INCREMENTAL` 语义用例）。 |

复现命令：

```
python -B -X utf8 -m unittest discover -s tametsi/solver -t .
python -B -X utf8 -m unittest discover -s tametsi/live -t .
QT_QPA_PLATFORM=offscreen python -B -X utf8 -m unittest discover -s tametsi/gui -t .
python -m tametsi.live.bench_incremental
python -m tametsi.live.perf tametsi/live/.local-data/perf/X894 \
    tametsi/live/.local-data/perf/X895 tametsi/live/.local-data/perf/X896
```

测试数：solver 38、live 257（2B-1 为 235）、gui 40（2B-1 为 39），全部 OK，`compileall` 通过。

基线（13:13 至 13:15 开始的三份日志，按用途分开；复用轮不重复计费）：

| 用途 | 帧数 | 识别耗时合计 | P50 / P95（X894 · X895 · X896） |
| --- | ---: | ---: | --- |
| 计划（首轮，整帧识别） | 3 | 1.07 s | 单帧值 235 / 414 / 419 ms |
| 执行前（verify） | 38 | 16.69 s | 313 / 552 / 503 · 390 / 616 / 578 ms |
| 批尾（tail） | 38 | 17.97 s | 331 / 569 / 535 · 373 / 597 / 734 ms |
| 逐目标 probe 读格 | 715 | 11.23 s | 197 / 679 / 215 ms |

- 整帧识别 79 帧合计 35.73 s，三局墙钟 111.13 s，占 32.1%。抓图合计 30.1 s（执行前 1.42、批尾 3.71、probe 25.0）。
- **这份日志只有计划帧有分段明细**（`background/sample/classify/counts/clues`），执行前与批尾只记了总量；
  从本次起 `batch.verify_recognize_ms` / `after_recognize_ms` 会带上分段，下一次实机就能补齐。
  另外这批日志把复用帧的分段也写进了 `round`，所以「轮 14 条」不等于「计划识别 14 次」——
  实际计划识别 3 次（每局首轮），其余 35 轮用的是批尾帧。
- 计划帧都是首轮空盘，分段为：X894 背景 13.5 / 取样 146.3 / 分类 43.0 / 计数 20.3 / 线索 11.4；
  X895 16.2 / 187.9 / 125.8 / 19.0 / 63.6；X896 13.2 / 189.5 / 194.9 / 20.0 / 0.0。
  取样与字符匹配是两段大头；首轮已开格少，所以 classify 比中局低（X896 首轮就有 194.9 ms 是因为
  线索样式复杂、读格多）。

离线回放基准（真实有序帧序列 `stage12_acceptance/menger_run`，38 帧，X853 243 格，同一份字库）：

| 指标 | 全读 | 增量 | 变化 |
| --- | ---: | ---: | ---: |
| 整帧 P50 | 382.7 ms | 105.2 ms | −72.5% |
| 整帧 P95 | 439.3 ms | 363.3 ms | −17.3% |
| 背景 | 16.3 | 15.3 | — |
| 变化检测 | — | 1.6 | 新增 |
| 取样 | 160.1 | 41.7 | −74.0% |
| 字符匹配（分类） | 173.1 | 23.3 | −86.5% |
| 计数 / 线索 | 6.6 / 26.8 | 6.8 / 28.1 | 不变（始终读当前帧） |
| 整帧合计 | 386.5 | 115.8 | −70.0% |

- 沿用 6144 / 9234 格（67%）；抽检 6 次，沿用与全读**0 格不一致**；38 帧的逐格读数、
  `Observation`、求解动作（含格号与动作类型）全部一致。
- 重读原因：`changed` 319、`unknown`/`state:*` 2290（未翻格与首次遇到）、`background` 238
  （末两帧胜利白底，整帧背景变了就全读）。P95 偏高是因为抽检帧本来就是全读帧。
- 缓存内存：243 格棋盘实测 7.6 MB（上一帧整图 2.3 MB + 每格取样/掩膜约 33 KB）。
- 这只说明「同一序列、同一字库下增量与全读等价且更快」，**不是** X894/X895/X896 的实测收益。

未覆盖与未验证：

- 下列限制针对开发期离线基准。离线序列是中局到通关的 Menger 盘，复用率取决于已开格比例；
  X894 首轮 0 个已开格、X896 后段已开格多，真实降幅只能按 F9 复测结果判读。
- 按离线 70% 的整帧降幅做**上限估算**：35.73 s × 0.70 ≈ 25 s，占 111.13 s 的 22%，
  再去掉抽检帧（每 5 帧一次全读）与首轮全读，实际会明显低于此数。**估算不能写成实测。**
- 逐目标 probe（715 次、11.23 s）没有优化：每次 probe 是独立裸抓的新帧，`read_tile` 仍会
  做一次全图主色统计（约 16 ms/次），这是它耗时的主要来源，属后续阶段。
- 悬停、连开、颜色归零、撤旗、RESET、切关、失焦在单测里都覆盖了判定与作废，但**没有用真实
  连续帧**逐个验证「这些情形下沿用结果与全读一致」；离线序列只覆盖了正常推进与胜利前后。
- `compare` 模式每帧全读，只用于诊断，不能拿它测速度。

回退方式：

- 只回退增量：`TimingConfig(incremental_mode="off")`、CLI `--no-incremental`、或 GUI 里
  `TAMETSI_INCREMENTAL=0`。关掉后每帧整帧全读，其余流程与 2B-1 完全一致。
- 只要诊断不省时：`--incremental-compare` / `TAMETSI_INCREMENTAL=compare`。
- 只回退抽检：`audit_every=0`。
- 整体回退：本轮**未提交**，`git checkout -- tametsi/`；新增文件
  `live/incremental.py`、`live/bench_incremental.py`、`live/test_incremental.py` 单独删。

F9 复测步骤：照常跑原来三关，然后看 `python -m tametsi.live.perf` 的
「逐格增量识别」行（沿用比例、整帧全读帧数与回退率、抽检不一致格数）与
`batch.verify_recognize_ms` / `after_recognize_ms` 的分段，和上面基线对照
`round.recognize`/`verify_recognize`/`after_recognize` 的 P50/P95 以及整局秒数。
抽检不一致格数只要不是 0，就先按日志里的 `incremental-audit` 暂停原因停下排查，不要继续跑。

#### 2B-2 实机复验（2026-12-13）

通过。对比 13:13 和 13:44 开始的两组三关会话，各关各版一次，计时截至最后一批。X894 29.17 → 23.88 秒，X895 34.71 → 29.82 秒，均胜利。X896 40.84 → 29.24 秒，仍在第 16 批 inconsistent。合计 104.72 → 82.94 秒，耗时下降 20.8%。716 条计划的动作类型、格号和顺序相同。Weave 第 93 条翻开 7 号格由连开跳过变为点击后确认，实际多发一次。日志不能判断当时动画时序。

- 多动作计划至首击 P50/P95 从 652/849 降到 304/545 ms。执行前识别合计 16.70 → 4.24 秒，批尾识别 17.97 → 9.44 秒。715 次 probe 的抓图和读格合计 36.30 秒。
- 缓存统计含绑定等帧，83 帧中 19 帧全读，沿用 14794/27531 格（53.7%），13 次抽检差异 0 格。Menger 38 帧离线回放读数、观察和动作一致，识别 P50 从 381 降至 112 ms。
- 复验补修了自动模式抽检冲突会被普通悬停补读掩盖的问题。合成冲突修复前多点一次，修复后停机且零点击。GUI 40、solver 38、live 258 项通过。补修后未重跑实机。

### 2B-3　标雷期间提前识别

按 [2B-3 任务](prompts/PHASE_2B3_PROMPT.md) 做可回退实验。37 个混合批次均先翻后标，26 批至少标 5 面旗，其中 25 批首旗到末旗的按压间隔超过该批尾识别耗时。按每批两者取小再相加约 6.24 秒，仅作重叠窗口估计。实际仍要核对旗、HUD 和胜利，并计入并发开销。若无收益，优先优化 probe。

#### 2B-3 验收记录：标雷期间提前识别（离线）

只动「批尾那一帧怎么识别」。批尾复用、执行前新抓图、身份校验、重解、按下前检查、
逐目标 probe、批尾确认、抽检全读与求解策略全部保留；没有并发调用求解器（实测执行前
重解合计仅 1.06 秒）。

做法三件：

1. **借批内已经抓过的那一帧**。批次严格「先翻开、再标雷」（`plan_batch` 的排序），
   所以首个标雷动作按下前的 probe 画面里，本批的翻开都已按下，之后要变的只有旗子。
   这一帧**不再额外抓图**，只把它包成只读视图交给后台。
2. **后台只读非红格**。`read_tiles_only` 复用 `scan_tile`（与整帧识别同一份解释逻辑），
   只取样+分类+数字识别，**不读 HUD、界面剩余数、线索与胜利**；本批的红格（标雷目标）
   直接排除。字库用 `GlyphStore.snapshot()` 的只读副本，几何用后台私有一份，不碰正式
   `FrameCache`、计数缓存、证明、历史、GUI 与业务日志。最多一个在途任务，忙就拒。
3. **末击后逐格核对再沿用**。批尾帧到手后先按窗口逐字节比较（`np.array_equal`），
   通过的格直接采用候选的取样与读数，其余重读；整帧背景变了、抽检/比对帧、批次键
   不符、取消、迟到、出错一律整批拒绝。所有点击此时都已完成，`advance_wait` 最多等 20 ms。

失败方向：候选没就绪或被拒 → 末击后按原流程整帧识别，不换任何一格读数。目标格永远
重读，因此漏标、漏翻、颜色归零、悬停、早胜利都不会被候选掩盖。

| 文件 | 改动 |
| --- | --- |
| `live/advance.py`（新增） | `AdvancePrefetcher`（单在途任务、提交/取消/取候选、私有几何、统计）、`AdvanceRequest` / `AdvanceResult` / `Harvest`、`freeze`（只读快照）。 |
| `live/recognize.py` | `scan_tile`（整帧识别与预读共用）、`read_tiles_only`（只读格）、`TileHint`、`Recognition.advance`、`recognize(advance=)` 采用候选（抽检帧/背景变化一律拒绝）。 |
| `live/run.py` | `LiveBackend.prefetcher` / `advance_submit` / `cancel_advance`；`capture(advance_key=)` 在抓帧后、识别前取候选；`BatchProbe.frame`；`LiveAdapter._advance_begin/_try/_cancel/_merge` 与提前中止点；`invalidate_frames` 同时作废在途任务。 |
| `live/step.py` | `BatchProbe.frame`（不进 `to_json`：它是像素，不该进事件或历史）。 |
| `live/glyphs.py` | `GlyphStore.snapshot()`：字库只读副本，后台线程不与主线程共用可变字库。 |
| `live/session.py` | `batch.advance` 事件字段；`end.advance` 整局统计。 |
| `live/perf.py` | 汇总新增「标雷期间提前识别」行（参与批次、提交/完成/取消/迟到、沿用格数、核对不符、额外抓图、源帧是否已生效、未提交与放弃原因）；`batch.advance.*` 标为嵌套（并行耗时不能相加）；旧日志照常读。 |
| `live/timing.py` | `advance_mode`（`off`/`on`）、`advance_min_flags`（默认 5）、`advance_wait`（默认 0.02 秒）。 |
| `live/cli.py` | `--no-advance`、`--advance-min-flags`。 |
| `gui/live.py` | `TAMETSI_ADVANCE=0` 关闭。 |
| `live/test_advance.py`（新增） | 36 项：提交/忙/取消/迟到/出错/形状、只读格、等价性 11 组（含延迟连开、漏标、悬停、抽检拒绝、早胜利）、门槛与接线、日志与旧日志兼容。 |
| `live/bench_advance.py`（新增） | 真实帧序列切成 `(verify, source, tail)` 三元组，两侧同一起点，逐格/观察/求解动作对照 + 耗时。 |
| `gui/test_controls.py` | 41 项（新增 `TAMETSI_ADVANCE` 语义用例）。 |

复现命令：

```
python -B -X utf8 -m unittest discover -s tametsi/solver -t .
python -B -X utf8 -m unittest discover -s tametsi/live -t .
QT_QPA_PLATFORM=offscreen python -B -X utf8 -m unittest discover -s tametsi/gui -t .
python -m tametsi.live.bench_incremental
python -m tametsi.live.bench_advance
```

测试数：solver 38、live 294（2B-2 为 258）、gui 41（2B-2 为 40），全部 OK，`compileall` 通过。

离线回放基准（真实有序帧序列 `stage12_acceptance/menger_run`，切成 36 个
`(verify, source, tail)` 三元组，同一份字库，两侧从同一份 verify 缓存状态出发）：

| 指标 | 不提前 | 提前识别 | 变化 |
| --- | ---: | ---: | ---: |
| 批尾整帧识别 P50 | 124.5 ms | 108.8 ms | −12.6% |
| 批尾整帧识别 P95 | 218.1 ms | 171.4 ms | −21.4% |
| 后台预读本身 P50 / P95 | — | 361.6 / 419.4 ms | 与标雷期点击重叠 |

（三次重复测量的中位数；单次抖动约 ±5 ms。）

- 候选 8382 格，采用 7699 格（92%）；36 个三元组的逐格读数、`Observation` 与求解动作
  **全部一致**。
- 后台预读中位 362 ms，和真实批次「5 面旗 × 60~90 ms」的标雷窗口同量级——这就是把
  `advance_min_flags` 默认设成 5 的原因：旗太少时窗口塞不下一次预读。
- **这只说明同一序列下提前识别与不提前识别等价且更快，不是 X894/X895/X896 的实测收益。**

13:44 那组三关日志的重叠窗口（实测批次数据，只作估算依据，不是结果）：

| 项 | 数值 |
| --- | ---: |
| 混合批次 / 其中至少 5 面旗 | 38 / **26** |
| 首旗到末旗超过该批尾识别耗时的批次 | **25** |
| 这 26 批的首旗→末旗按压间隔合计 | 19.36 s |
| 这 26 批的批尾识别合计 | 6.37 s（三局合计 9.44 s） |
| 每批两者取小再相加（重叠窗口上限） | **6.24 s** |
| 这 26 批批尾「取样 + 分类」合计 | 4.91 s |
| 批尾重读格里非红格占比（均值） | 85% |

- 按「非红格占比 × 取样+分类」推一个**上限**：4.91 s × 0.85 ≈ **4.35 s**，占 82.94 s 的 5.2%。
- 按离线 P50 的 12.6% 降幅推一个**下限**：6.37 s × 0.126 ≈ **0.80 s**，约占 1%。再扣掉
  `audit_every=5` 的抽检帧（26 批里约 5 批必须全读、用不上候选），落点大约在 **0.8~3.5 s**。
- **这两个数都是推算，不能写成实测。** 真实降幅只能由 F9 复测判定。

未覆盖与未验证：

- 没有实机数据。离线序列的每个三元组只跨「一步」，真实批次一次派发 5~70 个动作，
  标雷窗口更长（对提前识别更有利），但并发争用也更明显。
- `advance_wait` 的 20 ms 是否会削掉一部分收益、线程争用会不会拉长 probe 间隔，
  都要看实测的 `batch.advance.waited_ms`、`batch.interval_median` 与 `batch.probe_capture`。
- 悬停、连开、颜色归零、撤旗、RESET、切关、失焦在单测里覆盖了判定与作废，但没有用
  真实连续帧逐个验证；HUD 与计数「不参与候选」是由结构保证（预读不读它们），
  离线序列没有真实 HUD 变化可比。
- 单步派发永远不启动提前识别（没有标雷期可借）。

回退方式：

- 只回退提前识别：`TimingConfig(advance_mode="off")`、CLI `--no-advance`、或 GUI 里
  `TAMETSI_ADVANCE=0`。关掉后批尾就是原来的整帧识别，其余流程与 2B-2 完全一致。
- 只调门槛：`--advance-min-flags N`（调大 = 只在更长的标雷窗口里启动）。
- 只调等待：`advance_wait`（0 = 完全不等待，没就绪就直接回退）。
- 整体回退：本轮**未提交**，`git checkout -- tametsi/`；新增文件
  `live/advance.py`、`live/test_advance.py`、`live/bench_advance.py` 单独删。

如果实测收益被点击变慢抵消（`interval_median` / `probe_capture` 明显上升，或整局秒数
没有下降），按任务约定**默认关闭** `advance_mode`，并把结论写回本节。

F9 复测步骤（X894 / X895 / X896）：

1. 先跑**关闭侧**：GUI 里设 `TAMETSI_ADVANCE=0`（或 CLI 加 `--no-advance`），三关照常
   F9 通关；这是本轮的对照基线，日志在 `.local-data/perf/<关卡>/`。
2. 再跑**开启侧**：设置 `TAMETSI_ADVANCE=1`，同样三关。X894 已能通关，X895 已能通关，
   X896 目前仍在第 16 批 `inconsistent`，两侧都会停在同一处——比较时以停机前那一段为准。
3. 汇总：`python -m tametsi.live.perf tametsi/live/.local-data/perf/X894 ...`，先看
   「标雷期间提前识别」这一行：
   - `沿用 N 格` 应大致等于「批尾重读格 − 本批目标格」；若接近 0，说明候选都被拒了，
     看同一行的「候选被拒」与「未提交与放弃」；
   - `核对不符` 是像素比不上的格（正常会出现：悬停、连做、最后一次翻开未生效），
     但它**不该**带来任何一次 `inconsistent`；
   - `额外抓图` 必须是 **0**（借的是批内已有 probe 画面）。
4. 再看耗时：`batch.after_recognize`、`batch.advance.thread_ms`（嵌套，不能相加）、
   `batch.advance.waited_ms`、`batch.interval_median`、`batch.probe_capture`，以及
   `round.latency.plan_to_first_press` 与整局秒数。判据是**整局秒数下降**，不是
   「批尾识别变快」；若 `interval_median` 或 `probe_capture` 明显上升把收益吃掉，
   就按上一段默认关闭。
5. 任何一格抽检差异、`after-review`、`inconsistent`、`batch-unconfirmed` 都要先停下排查，
   不要继续跑；候选的失败方向是「回退到整帧识别」，不允许改变读数。

#### 2B-3 实机复验（2026-12-13）

功能与并发路径通过，性能未通过，实验默认关闭。GUI 用 `TAMETSI_ADVANCE=1`，CLI 用 `--advance` 可显式开启。保留 2B-1 和 2B-2。

对比 13:44 的 2B-2 和 14:20 的预读版，各关各一次，从会话开始到最后一批，排除 14:20:14 无派发预览。X894 23.88 → 30.06 秒，X895 29.82 → 39.16 秒，X896 29.24 → 39.62 秒。前两关胜利，Weave 仍在同处暂停。716 条动作及处置顺序一致，13 次增量抽检零差异。合计 82.94 → 108.84 秒（+31.2%）。未启动预读的小批次按压间隔中位数也从 66.8 增至 76.5 ms，两次环境有波动，不能据此分离线程的净影响。

独立线程在首旗按下前启动，只执行非红格取样、分类和数字识别。26 次提交中 14 次批尾仍未就绪，12 次按时返回又有 4 次因需全读被弃用，8 批实际使用候选。累计等候 361 ms，无额外截图。后台扫描几乎全部非红格，批尾采样早于候选合并，仍有重复工作。符合条件批次的标雷间隔中位数从 67.0 增至 87.6 ms，批尾确认中位数从 355 增至 587 ms。离线 36 组三帧读数、观察和动作一致，已就绪候选的批尾 P50 从 113.5 降至 99.9 ms，不能代表在线总收益。默认关闭后通过 GUI 41、solver 38、live 294 项及 CLI 开关检查，尚未重跑实机。

### 2B-4　实机区域截图与逐目标背景统计

参考 [深圳纸牌抓图实现](../../shenzhenIO/cv/autoplay.py)，统一改造 live/window.py 的 capture_client 和 capture_canvas。所有实机路径直接用 mss 抓客户区或画布矩形，保留 Tametsi 的坐标系和 RGB 输出。禁止整屏抓取后裁剪，失败也不得回退到全屏。验收检查底层请求矩形。仅背景统计快路做开关对照。

见 [实施任务](prompts/PHASE_2B4_PROMPT.md)。715 次 probe 的抓图和读格两项在两组日志中合计 36.30 和 47.64 秒。先用同版对照测量，优化实际复制的屏幕面积与整帧背景统计。暂缓并发求解。若日后重启预读，先裁掉已缓存格、全读批次与无效候选，在正式取样前合并并按批统计真实节省量。

#### 2B-4 实施与只读验收（2026-12-13）

区域抓图与背景快路已实现，抓图和背景统计的在线耗时明显下降；**尚未做新一轮 X894/895/896 F9 整局对照**（本机游戏窗口当时最小化，且按要求不发送输入），整局收益与点击间隔仍待实机复测。

改动：

- `live/window.py`：新增唯一抓图入口 `grab_region(left, top, width, height)`、按线程复用的 `RegionGrabber`（mss Windows 后端，BGRA→新分配的 C 连续 uint8 RGB）与 `validated_rect`。`capture_client` 只用当前客户区原点/尺寸，`capture_canvas` 只用 `geometry.screen_rect`，在抓图前核对裁切、越屏与非法尺寸，**不合格不抓图**。抓图失败先 `close()` 再抛 `WindowError`，下一次调用重建；不再有 `PIL.ImageGrab` 整屏路径。
- `live/recognize.py` / `calibration.py`：`read_tile(..., background_hint=...)` 与 `recognize(..., background_hint=...)`。`frame_background(image, candidate)` 先精确统计上一帧背景色在当前帧的像素数，**严格过半**才采信（此时必为众数），否则回落原来的整帧打包 + `np.unique`，平票结果不变。
- `live/run.py` / `session.py`：`BatchProbe.timings` 拆成互不重叠的 `check / settle / geometry / grab / convert / recheck / victory / background / sample / classify / ocr / total`，并记录 `probe_region`（底层请求矩形）与 `probe_fast`；`capture_s / read_s` 的旧口径保留、不与分段相加。`TAMETSI_BG_FAST=0`（GUI）与 `--no-background-fast`（CLI）只关背景快路，区域抓图始终启用。
- `live/perf.py`：汇总 `action` 事件的 `probe_ms` 到 `probe.*` 分位，并输出「逐目标探测：次数（请求区域）、背景快路命中/回落」。
- `live/bench_grab.py`：只读基准（窗口客户区/画布、`--rect` 同尺寸区域、`--frame` 离线背景快路），基准中不含整屏抓取。

只读基准（12–20 次，预热 1 次；窗口最小化，1024×768 数据取自同尺寸桌面矩形）：

| 项目 | P50 | P95 | 备注 |
| --- | --- | --- | --- |
| 区域抓图 total（1024×768） | 16.7 ms | 18.3 ms | 含 grab + BGRA→RGB 复制 |
| 其中 grab | 12.7 ms | 13.7 ms | BitBlt 只请求该矩形 |
| 其中 convert | 4.1 ms | 4.4 ms | 新数组，帧间不共享 |
| 背景统计：整帧 | 13.3 ms | — | 真实 UFO 帧 |
| 背景统计：快路命中 | 1.5 ms | — | 8.6×，20/20 命中，结果一致 |

历史全屏 `ImageGrab.grab(bbox=...)` 约 36–37 ms/次（窗口文档与 2A/2B 日志），区域抓图约为其 1/2；715 次 probe 中抓图+读格合计 36.30/47.64 秒的两组日志仍是旧路径基线。

测试：live 322 项（新增 `test_capture.py` 22 项、背景快路 5 项、perf 汇总 1 项）、solver 38 项、gui 41 项（`QT_QPA_PLATFORM=offscreen`）全部通过，`python -m compileall -q tametsi` 通过。日志见 `.local-data/bench_grab/`（`2B4_test_results.txt`、`2B4_region_desktop_1024x768.json`、`2B4_background_ufo.json`）。

限制与未通过项：

- 未跑 F9 实机全流程：点击间隔、首击延迟、每局秒数、实际点击数、漏点与回退都没有新数据；不得据此宣称整局收益。
- 区域抓图数字来自桌面同尺寸矩形（游戏窗口最小化），不等于游戏帧的 BitBlt 成本；DPI 缩放、多显示器、窗口跨屏未实机验证（负坐标仅单测覆盖）。
- 抓图失败不回退全屏，直接 `WindowError` 停止派发；这是有意行为。

回退：背景快路可单独关闭（`TAMETSI_BG_FAST=0` / `--no-background-fast`）；区域抓图没有开关，整体回退需还原 `window.py`、`run.py`、`session.py`、`perf.py` 的相关改动（当前工作区未提交，可用 git 对比）。

复测步骤：

1. 还原游戏窗口，确认客户区 1024×768、前台可见、96 DPI；`python -m tametsi.live.bench_grab --samples 30` 记录客户区/画布/背景快路分位。
2. 同版跑 X894/895/896（每关先预览、再 F9），`python -m tametsi.live.perf <日志目录>` 看 `probe.*`、探测区域计数、背景快路命中/回落、`batch.interval_median`、`round.latency.plan_to_first_press` 与整局秒数，和 13:44/14:20 的 82.94/108.84 秒基线对比。
3. 任一格抽检差异、`after-review`、`inconsistent` 先停下排查；确认 716 条动作与处置顺序一致后，再判断是否保留本轮优化。

#### 2B-4 实机复验（2026-12-13）

通过。用关闭预读的 2B-2（13:44 起）作基线，比较 15:04 起的三局，从会话开始计到最后一批。每版每关一次，未做同版背景快路开关对照。前文未实测的说明限于开发期。

| 关卡 | 旧版秒 | 新版秒 | 区域抓取次数 | 背景快路命中 | 终态 |
| --- | ---: | ---: | ---: | ---: | --- |
| Satellite | 23.88 | 19.85 | 209 | 22/178 | 胜利 |
| Mandala | 29.82 | 19.71 | 308 | 291/291 | 胜利 |
| Weave | 29.24 | 23.97 | 280 | 0/246 | 第 16 批 inconsistent |

- 总耗时 82.94 → 63.53 秒，下降 23.4%。实际 797 次抓取全部为 mss:bitblt 1024×768，无失败或重建。逐目标检查 715 次，抓图加读格累计 36.30 → 17.26 秒。相邻动作都有按压时间的批内间隔 P50/P95 从 66.9/74.2 降至 41.7/51.2 ms。计划到首击 304/545 → 274/456 ms。
- 716 条动作类型、格号、顺序一致。Weave 7 号格从点击确认变为连开跳过。共发送 713 次，705 次逐项确认，8 次在胜利批次结束时仅记已发；连开跳过 3 次。批尾复用 35/35，13 次增量抽检零差异，自动解释调用为零。
- probe 分段累计 grab 7.36 秒、convert 1.93 秒、background 6.90 秒。背景快路 313/715，402 次回退。后续如再优化，可统计少量高频候选色的精确频数，第一名严格超过所有未统计像素总数且领先其他候选时即可证明众数，否则保留精确回退。先测净收益。
- 复验时补上 GUI 工作任务、窗口、CLI 与基准退出时的资源释放，统计改弱引用，初始化失败或异常帧统一抛 WindowError 并允许下次重建。GUI 42、solver 38、live 323 项通过。补修后未跑实机，多屏与 DPI 仍仅有模拟覆盖。

### 2C　单步解释和约束视图

见 [2C 实施任务](prompts/PHASE_2C_PROMPT.md)。

- 自动路径保留正确性所需的求解、最新观察重证和目标检查，关闭额外解释、假设回溯展示、证据树和自动验证任务。Step 默认只展示本动作涉及的变量与约束，点击某条约束才高亮。已存轨迹需要完整审计时保留独立入口。
- 使用传播时记录的来源和整数模型实际输入行，展示格 ID、未知量、约束来源、原数、已知雷、剩余数和覆盖集合。精确解可以展示相关模型范围，明确它未必是最小必要集。不要为 UI 另做逐变量试探、反证或最小化。目标变更只更新视图。
- _reduce 已扣除已知雷、丢弃满足的空行、合并同域同值、检查冲突。_propagate 已到不动点，确定量从余下方程消元。不可删掉仍有未知格的零约束。只在计时显示必要时优化跨轮约束重建，记录原始行、消元后行、活跃变量数，不能把推定的安全格当作已翻数字。
- 验收自动流程中解释调用为零，单步点击显示对应变量和输入约束且无额外求解，批次和自动动作集合一致，旧轨迹仍能独立复证。下方通用优化项按实测取舍。

- 优先检查 `live/glyphs.py`。预计算模板归一化向量，批量算相关性，保留类别、第二候选、分数和临界值判定。模板新增、替换、载入后失效。
- 检查 `live/recognize.py` 的多边形裁剪、光栅化、腐蚀、边缘掩膜及临时数组。每局缓存不随帧变化的几何，键包含布局、变换、画布尺寸和主题。每帧仍读实际像素。RESET、重绑、重标定和窗口变化后验证缓存失效。
- 对照日志查同一帧是否被重复识别或求解。允许同一不可变快照内共享纯计算结果。保留点击前新帧、身份核对、批内位置检查和批尾确认。若等待占主导，单独评估按状态提前结束等待及失败回退。不要统一缩短等待。
- 若完整求解在长尾局占主导，检查 HiGHS 调用次数、可行解复用和跨区域耦合。不能仅按几何连通区拆开有总数约束的棋盘。

验收用同一组开局、中局、残局及异常帧逐项比对观察、复核、计划和动作。覆盖斜字、相邻双数字、真正两位数、悬停、弱描边、归零计数、错关和错位。报告前后 P50/P95、正确性差异、缓存内存和整局收益，收益不足可撤销。

#### 2C 实施与离屏验收（2026-12-13）

单步解释已改为「求解时记录、浏览时只转换」；自动流程不构建解释数据，旧轨迹仍走原有完整复证入口。**未做新的 F9 实机运行**（本机游戏窗口当时最小化，且不发送输入），自动解释调用为零目前由代码路径与单测证明。

改动：

- `solver/deduction.py`：`solve_round(..., explain=True)` 在同一次传播/模型求解里记录原始约束（``adj:<格>`` / ``line:i`` / ``color:i`` / ``total``）、每轮触发的规则与扣除的已知格、整数模型实际变量/输入行、模型强制变量；`explain=False` 不构建任何数据，动作、状态与分段名完全一致。
- `solver/model.py`：`RoundResult.explain`（默认 `None`，不参与等值比较）。
- `live/explain.py`：把记录转成与旧依据兼容的视图（`mode="recorded"`），按动作计算目标、参与约束、已知格/未知格角色与高亮；不求解、不假设回溯、不调用 `verify_with_puzzle`。同轮不同动作共用一份记录。
- `live/step.py` / `run.py` / `session.py`：`prepare(explain=True)` 只给单步请求打开一次性的 `explain_next`；计划事件新增 `recorded`。`session.evidence()` 有记录时直接转换（仍计入 `explain_calls`），没有记录时保留旧的 `evidence_for_plan + verify_with_puzzle` 路径。
- `gui/live.py` / `gui/model.py` / `gui/app.py`：手动预览请求带 `explain=True`，自动运行不带；依据侧栏新增“求解记录”模式（本轮动作、传播推导、整数模型、约束明细），复证标签显示“求解记录（未额外复证）”；约束行显示原值、已知雷/已翻开、剩余、未知与覆盖，HUD 原始读数单独标注；点选约束用 `subset_highlight` 收窄高亮，清除恢复本轮动作；侧栏树可滚动。

验收命令与结果：

- `python -B -X utf8 -m unittest discover -s tametsi/solver -t .` → 38 项通过。
- `python -B -X utf8 -m unittest discover -s tametsi/live -t .` → 333 项通过（新增 `test_explain.py` 10 项：多轮传播、零约束仍含未知、精确模型行/变量、颜色与总数、HUD 与原值分离、同轮动作复用记录、单步记录/自动不记录、浏览不触发重算）。
- `$env:QT_QPA_PLATFORM='offscreen'; python -B -X utf8 -m unittest discover -s tametsi/gui -t .` → 49 项通过（新增 `test_explain.py` 7 项：视图分段、点选高亮为子集/清除恢复、自动运行不请求解释、过期/换目标回调丢弃、三张离屏截图、旧内容被替换）。
- `python -B -X utf8 -m compileall -q tametsi` 通过。
- 截图：`live/.local-data/2c_explain/01_board_default.png`（默认棋盘，仅本轮绿翻/红旗）、`02_constraint_selected.png`（选中约束 `line:0=2`，棋盘收窄高亮，侧栏“求解记录（未额外复证）”）、`03_long_list.png`（30 条约束可滚动）。

证据与限制：

- 单测用 `mock.patch` 让 `evidence_for_plan` / `verify_with_puzzle` 一旦被调用就失败，确认浏览记录只走转换路径；自动 `prepare(limit=None)` 的计划事件 `recorded=None`。
- 离屏截图的棋盘是合成两格棋盘，不是实机对局；长列表为构造数据，只验证布局与滚动，不代表真实线索规模。
- 没有 F9 实机数据：`explain_calls` 的自动运行值、真实侧栏点选耗时、玩家实际观察体验都要在一次 X894/895/896 复测中确认。
- 旧轨迹的完整依据与复证入口未删除；记录路径只对带 `recorded` 的新计划生效。

回退：单步解释没有单独开关，整体回退需还原 `deduction.py` 的 `explain` 参数与 `session.prepare` 的 `explain` 传参；旧的 `evidence_for_plan + verify` 路径保持可用，删除 `recorded` 字段即可回到旧行为。

复测步骤：

1. 绑定 31: UFO 或任一通关帧，点“预览计划”，确认侧栏为“求解记录”，选中约束能在棋盘上收窄高亮，清除后恢复本轮绿/红动作。
2. 点“执行一步”后确认计划 ID 不变、只派发一个动作，并按新帧重新核对。
3. 自动 F9 跑一局，检查结束事件的 `explain_calls` 为 0，每个 round 的 `explanation_recorded` 为 false。手动预览应有记录，浏览同轮动作不应增加求解次数。

#### 2C 复验与补修（2026-12-13）

15:26 起的三局日志与 15:04 的 2B-4 相比，X894 19.85 → 19.09 秒，X895 19.71 → 19.57 秒，X896 23.97 → 22.85 秒。截止最后一批合计 63.53 → 61.52 秒。每局单次样本，不能归因为解释优化。716 条计划类型、目标和顺序相同，Weave 7 号格从连开跳过变为点击确认，仍在第 16 批 inconsistent。前两局胜利。35 次批尾复用命中，13 次增量抽检无差异。

旧日志三局 explain_calls 均为 0，但未区分是否构建记录。检查发现 F9 首轮曾默认开启记录，现已改成仅手动预览显式请求，并加 round.explanation_recorded。单步可点其他红绿候选格，仅切换依据，不改变执行目标。传播依赖按实际扣除的格子追溯，约束数字按触发时的输入展示。已翻开与推定安全分开，选择行可查看完整说明，Ctrl 再点取消。过期回调不能覆盖当前预览。

补修后 GUI 51、solver 38、live 333 项通过。使用本地 X853 Menger Sponge 开局保存帧，Qt 离屏点击全部 22 个候选，目标依据逐个匹配，未新增后台任务，执行目标始终是 act-1 翻开 136。选中约束及 Ctrl 取消通过。截图在 live/.local-data/2c_explain/04_menger.png 和 05_menger_selected.png。补修后未向游戏发送真实输入，F9 首轮开关由离屏回归验证。
4. 打开一条旧轨迹，确认仍能生成旧的完整依据与独立复证结果。

## 第三阶段　按实测继续优化

### 3A　复用标题评分与精确背景统计

执行 [3A 任务](prompts/PHASE_3A_PROMPT.md)。先做标题评分复用，再独立衡量背景统计，分别提供开关。暂缓原生改写。

15:26 三关截至最后一批合计 61.52 秒。计划阶段标题与结构核对累计 3.44 秒，派发前验证至身份核对段 3.49 秒，均为包含其他工作的计时段。715 次 probe 中背景统计 6.73 秒、真实抓取 6.48 秒、转换 1.91 秒。规划与执行前求解分别约 1.09 和 1.08 秒。各指标不能全部相加。不要用关闭身份校验、跳过探测或缩短鼠标等待来换速度。

Menger Sponge 离线 38 帧的标题预处理得到两种有效区域和图案组合，37 次相邻比较中 36 次完全相同。当前 make_title_probe 调用 P50 约 101 ms。三关背景严格过半命中分别为 20/178、291/291、0/246。下一步先证明精确等价，再看同版本逐项开关对照；无实测净收益的路径默认关闭。

#### 3A 实施与离屏验收（2026-12-13）

A 已实现并默认开启；B 已实现但**默认关闭**：离线能拿到的三张保存帧全部走严格过半，唯一能证明候选统计收益的“不过半”图案只有合成样本，缺少 X894/X896 的保存帧，按约定不默认启用。**未做新的 F9 实机运行**（不发送输入），整局收益仍待复测。

改动：

- `live/titlematch.py`：提取与评分拆开。`extract_title_pattern` 每帧仍按原顺序检查左侧/顶部、蓝色墨迹、旋转、裁剪与有效性；`_score_pattern` 只做目录评分。新增 `TitleScorer`：有界（默认 4 条）缓存，键为「区域来源 + 图案形状 + 完整字节 + 字体路径 + 主/备用字体文件大小与 mtime + 目录内容与顺序 + 候选上限 + 评分常量」。命中时仍重新提取，返回深拷贝；`scan_title` 保留为无缓存基准。`stats` 记录请求/命中/未命中/失效原因（`first / pattern-changed / region 变化归入 pattern-changed / font-changed / catalog-changed / limit-changed / params-changed / evicted`）与最近一次提取/评分耗时。
- `live/binding.py`：`make_title_probe` 返回 `TitleScorer`；新增 `reuse` 参数与 `TAMETSI_TITLE_REUSE`（默认 `1`），CLI 新增 `--no-title-reuse`。
- `live/run.py` / `live/session.py`：`identity_check` 把标题探针与结构核对分开计时（`last_title_ms` / `last_structure_ms` / `last_identity_ms`），并记录本次标题缓存状态 `last_title_cache`；round 事件新增 `ms.title_probe`、`ms.structure` 与顶层 `title_cache`。**身份结论不复用**：每次仍完整执行结构、计数与身份核对。
- `live/calibration.py`：`frame_background(..., probe=...)`。严格过半先跑；没过半时按抽样步长 4 取高频色（上限 7）加上一帧背景作候选，在当前帧逐色精确计数。只有当「第一名严格领先所有其他候选」且「第一名严格大于未统计像素数之和」时才采用，否则回落到已打好的包上的 `np.unique`（平票仍取打包值最小者，候选去重、int32 不溢出）。计时新增 `background_mode` / `background_probe` / `background_sample` / `background_pack` / `background_count`。
- `live/timing.py` / `live/recognize.py` / `live/run.py` / `gui/live.py`：`TimingConfig.background_probe`（默认 `False`，与 `background_fast` 独立）；`recognize` / `read_tile` 透传；GUI 用 `TAMETSI_BG_PROBE=0/1` 强制开关，CLI 用 `--background-probe` / `--no-background-probe`（不写时取默认值）。
- `live/bench_3a.py`（新增）：只读离线基准，标题按 `bench_incremental.frames` 顺序回放，背景对同一帧跑「原始 / 2B-4 过半 / 3A-B 候选」三档并校验返回值相同。

复现命令（仓库根目录，`python` 指本机 3.12）：

```
python -B -X utf8 -m unittest discover -s tametsi/solver -t .
python -B -X utf8 -m unittest discover -s tametsi/live -t .
$env:QT_QPA_PLATFORM='offscreen'; python -B -X utf8 -m unittest discover -s tametsi/gui -t .
python -B -X utf8 -m compileall -q tametsi
python -m tametsi.live.bench_3a --repeats 5 -o tametsi/live/.local-data/bench_3a/3a_offline_20261213.json
git diff --check
```

结果：solver 38、live 354（新增标题 10 项、背景 11 项）、gui 51 全部通过，compileall 与 `git diff --check` 通过。

标题（Menger Sponge 38 帧，预热 1 + 重复 5；结果逐帧完全一致，含候选顺序/得分/置信/原因）：

| 口径 | P50 ms | P95 ms | 说明 |
| --- | ---: | ---: | --- |
| 旧版 `scan_title` | 67.9 | 155.9 | 每帧全目录评分 |
| A 复用评分 | 3.1 | 4.0 | 预热后 190/190 命中 |
| A 冷启动首轮 | 3.1 | — | 38 帧中 2 帧真正评分（P50 68.4），36 帧命中 |

背景（同一帧三档，返回值全部相同；1024×768）：

| 样本 | 原始 ms | 2B-4 过半 ms | 3A-B 候选 ms | 候选路径 |
| --- | ---: | ---: | ---: | --- |
| UFO | 13.15 | 1.24 | 1.17 | `majority` 5/5 |
| Doughnut | 16.59 | 1.71 | 1.78 | `majority` 5/5 |
| Menger Sponge | 13.84 | 1.24 | 1.14 | `majority` 5/5 |
| 合成 40/35/25 | 10.39 | 11.79 | 7.80 | `probe` 5/5 |
| 合成 40/40/20 | 10.47 | 12.08 | 13.01 | `probe-fallback` 5/5 |

保存帧的严格过半全部命中，候选路径根本不会触发；合成“可证明”帧比原始统计快约 25%，但“平票回落”帧慢约 24%。真实 X894（严格过半 20/178）与 X896（0/246）没有保存帧，无法离线判断候选路径的净收益，因此 B 默认关闭。

限制与未做项：

- 没有 X894/X896 保存帧；两关只能由 F9 同版本交替对照判断。离线数字不能推算整局速度。
- 标题基准的“冷启动”包含一次完整评分（2 帧 × 68 ms）；预热后的分位不代表首个计划帧的耗时。
- `TitleScorer` 缓存只在一次 `make_title_probe` 生命周期内有效；换关、重绑、目录/字体变化会重建或换键。调用方改写返回值不会污染缓存。
- 背景候选证明是严格条件；平票、平局、候选缺失、悬停、白底胜利与 RESET 都有单测覆盖，但真实 Weave 的候选构成仍未知。
- 没有发送真实点击/按键；`explain_calls`、整局秒数、按压间隔与首击延迟都没有新数据。

回退：

- A：GUI `TAMETSI_TITLE_REUSE=0`，CLI `--no-title-reuse`；只回退评分复用时行为与旧版 `scan_title` 每帧全量评分一致（`reuse=False`）。
- B：默认已关闭；GUI 不设 `TAMETSI_BG_PROBE` 即可，CLI 加 `--no-background-probe`。代码层可把 `DEFAULT_BACKGROUND_PROBE` 保持 `False` 或删掉 `probe` 参数。
- 整体回退：本轮未提交，可按文件对比还原 `titlematch.py` / `binding.py` / `calibration.py` / `timing.py` / `recognize.py` / `run.py` / `session.py` / `cli.py` / `gui/live.py`；`.local-data/` 已忽略。

F9 复测（默认只需同三关一遍）：

1. 默认设置跑 X894/895/896（A 开、B 关）。看 `round.title_cache` 的命中率与 `round.title_probe` / `round.structure`：标题段应明显低于 15:26 基线的 3.44 秒合计，`structure` 仍在。动作集合、暂停原因与 61.52 秒基线逐项对照。
2. 仅 A 对照：GUI 设 `TAMETSI_TITLE_REUSE=0`（或 CLI `--no-title-reuse`）各跑一遍；动作与停止原因必须一致，差值只在标题段。
3. 仅 B 对照：在 X894、X896 上设 `TAMETSI_BG_PROBE=1`（或 CLI `--background-probe`）各跑一遍。看 `probe.background_probe` 命中/回落计数与 `probe.background_*` 分项；若回落占多数且 `probe.total` 或整局秒数没有下降，保持默认关闭。
4. 任一格增量抽检差异、`after-review`、`inconsistent` 先停下排查，不要继续。

#### 3A 实机复验（2026-12-13）

标题评分复用通过，背景候选路径维持实验状态。对比 15:26 与 16:28 起的两组三关，各关每版一次，截止最后一批。另有 16:24 的三次启动仅有 run 和 error，没有动作或错误详情，不计入整局对照。

| 关卡 | 2C 秒 | 3A 秒 | 终态 |
| --- | ---: | ---: | --- |
| X894 | 19.09 | 15.76 | 胜利 |
| X895 | 19.57 | 17.59 | 胜利 |
| X896 | 22.85 | 21.71 | 第 16 批 inconsistent |

合计 61.52 → 55.07 秒，减少 10.5%。38 轮计划阶段身份检查累计 3444 → 58 ms，37 个多动作批次验证至身份检查累计 3378 → 46 ms。批尾到计划中位 144 → 41 ms，计划至首击中位 265 → 174 ms。716 个动作类型、格号及顺序一致，仅 Weave 翻 7 从点击确认变为连开跳过。38 轮 explanation_recorded 均为 false，三局 explain_calls 均为 0，批尾复用 35/35，13 次增量抽检无差异。

复跑 GUI 51、solver 38、live 354 项均通过。Menger 38 帧预热后两遍，标题探针 P50 70.85 → 1.89 ms。候选背景统计默认关闭，本组日志无法据此评估开启后的实机收益。计时缺口见下轮任务。暂缓 3B，先推进 Extra。

### 3B　按需引入 C++ 和 C ABI

进入条件为第二阶段后仍有明确的 CPU 热点，且实测可改善整轮耗时。建议先对占整轮至少 20% 的单个热点做原型，若主要耗时在等待、截图或现成原生库中，允许跳过此阶段并记录依据。

- 首选整帧格子特征提取或批量模板匹配。使用 Windows x64、CMake、Release 动态库、extern "C" 和 ctypes。按帧批量调用，避免逐格跨语言。求解器已经使用原生 HiGHS，先有证据再改。
- 文档写明 ABI 版本、调用约定、固定宽度整数、RGB 排列、跨行字节数、掩膜与输出容量、缓冲区所有权、线程安全及错误码。禁止 C++ 异常跨边界。动态库不可用、版本不匹配时可退回已验证的 Python 路径。结果不完整或冲突不得直接发点击。
- 提供强制 Python、强制原生和自动选择三种测试方式。构建目录和 DLL 排除出 Git。计入转换、拷贝和初始化开销，使用相同输入做输出对照。建议整轮中位数改善至少 10% 且 P95 不恶化再默认启用，否则保留实验结果即可。

## 第四阶段　交互和诊断

### 4A　F9 从主线 100 连续推进 Extra

优先执行 [4A 实施任务](prompts/PHASE_4A_PROMPT.md)。主线 1–99 沿用现有切关；100 胜利后返回选关并选右侧首格。Extra 以 10 行 6 列按行遍历，内部 idx 为 0–59。中途启动 F9 时允许输入当前行列。选关页固定坐标，无菜单识别；只在进入游戏后做左下角标题识别与候选几何核对。最后一局胜利即停。同步补齐 3A 诊断字段。

#### 4A 验收记录

**后续修正（覆盖下文 Top 5 限制）**　冻结帧试绑经 `analyze` 把 `save_cache=False` 传给识别器。左侧竖排标题顺时针旋转 90°，整行匹配不可靠时补充逐字归一化互相关。按全部 Extra 排序，日志仅列前五。标题候选均失败后，对剩下的布局逐一做同帧结构核验，兜底必须唯一通过。完全没有标题图案时仍重试并停止。

离线回放 `jellyfish.png` 和 `squiddy.png`，两者均排名第一并一次试绑通过。强制仅返回错误候选 X702 后，两图分别遍历 60 关并唯一绑定 X450WATER1、X450WATER2。自动化测试 479 项通过。实机跨关仍需复测。

状态：代码、离屏测试、离线标题对照与文档完成；**未提交、未推送、未向真实游戏发送任何输入**。实机复测清单见下。

改动：

| 文件 | 改动 |
| --- | --- |
| `gui/advance.py` | 重写为导航纯函数（`extra_cell/extra_point/extra_index/next_route`）、跨会话 `AdvanceState`、主线 `Advance` 与 `ExtraAdvance` 分阶段任务；`RETURN_POINT=(20,20)`、`x=round(643.5+43.75*col)`、`y=round(165.5+43.75*row)`；返回/选关各只点一次；`idx=59` 胜利后不再点击 |
| `gui/advance.py` | 进关后最多 8 帧、间隔 0.35 s 累计标题排名；冻结同一帧按 Top 5 试绑；结构核对、可靠标题冲突、可核对结构三项检查；分数相近的多个通过候选直接停止；候选级异常逐个捕获 |
| `gui/app.py` | Extra 行列弹窗（行 1–10、列 1–6，取消不启动）；胜利路由改为 `AdvanceState.plan`；绑定成功且 generation 匹配后才提交索引；手动重绑/断开清空；状态栏/日志显示导航阶段与当前行列；推进结果跳过“看起来不像”启发式 |
| `gui/live.py` | `bind_layout(frame=..., save_calibration=...)` 支持冻结帧只读试绑；`_verify_binding(snapshot=...)` 不抓新图 |
| `live/run.py` | `LiveBackend.snapshot_from_frame()`：在已冻结帧上整帧识别，不抓像素 |
| `live/titlematch.py` | 宽松候选入口：`lenient=True` 时不清空不可靠候选，保留达到 0.30 的有序 Top K；按真实 ID 去重（三个 H2O 不合并）；`reliable` 阈值不变；缓存键含 `lenient` 与宽松参数 |
| `live/binding.py` | `make_title_probe(kind=..., lenient=...)`，额外关只排名 `kind=extra` |
| `live/session.py` | 复用批尾帧保留真实发生的 `title_probe` / `structure` / `title_cache`；`begin_run` 记录实际 `background_probe`；`end_run(error=, stage=)` 只给 error 会话写简短错误字段 |
| `live/perf.py` | 汇总新增背景统计模式计数与候选命中/回退次数；旧 JSONL 缺字段按 0，输出不显示空模式 |
| `gui/test_extra.py`（新增） | 22 个用例：60 索引与逆映射、99→100→Extra0…59、重复提交、弹窗取消、跨行、首/第五候选成功、空帧重试、低置信唯一结构、同构歧义、全部失败、窗口/前台变化、越界、暂停恢复、过期回调、冻结帧试绑参数 |
| `gui/test_controls.py` | 更新 F9 额外关弹窗与连续推进断言；新增 100→Extra0、59 停止、过期回调三例 |
| `live/test_titlematch.py` | 新增 3 例：同名 `.puz` 在宽松入口保留、`lenient` 参与缓存键、保存的 Girih 帧严格/宽松第一名一致 |
| `live/test_perf.py`、`live/test_reuse.py`、`live/test_run.py` | 背景模式/回退汇总与旧日志兼容；复用帧标题/结构计时保留；冻结帧识别不写计数缓存 |
| `gui/README.md`、本文件 | 连续推进行为、弹窗、试绑与验收记录 |

复现命令（仓库根目录；本机 `python` 用 `D:/app/programming/python312/python.exe`）：

```bash
python -B -X utf8 -m unittest discover -s tametsi/solver -t .    # 38 OK
python -B -X utf8 -m unittest discover -s tametsi/live -t .      # 359 OK
QT_QPA_PLATFORM=offscreen python -B -X utf8 -m unittest discover -s tametsi/gui -t .  # 78 OK
python -m compileall -q tametsi
git diff --check
```

共 475 项通过（solver 38、live 359、gui 78），跳过 0、失败 0。`git diff --check` 通过（仅 LF→CRLF 提示）。

数据与核对：

- 参考截图 `QQ_2026-12-13_16-31-35.png`（画布偏移 `(1,26)`、客户区 1024×768）实测右侧网格单元：列中心 643 / 686.5 / 730 / 774 / 818 / 861.5，行中心 165 / 208.5 / 252 / 296 / 340 / 383.5 / 427 / 471 / 515 / 558.5；与公式四舍五入结果逐格相差 ≤1 px。
- 保存的 Girih I 开局帧（`live/.local-data/stage11_acceptance/girih_run1/opening/frame.png`）：严格与宽松入口均 `reliable=True`，第一名 `X501GIRIH1` 0.7815，第二 `X791` 0.4142，后续候选顺序一致。
- 三个同名条目测试：严格入口按标题去重为 1 个；宽松入口保留 `A/B/C` 三个真实 ID，且 `reliable=False`，不会被当成身份结论。
- 3A 修正：复用批尾帧的 `round` 事件不再把 `title_probe/structure/title_cache` 写成 `null`；截图与整帧识别仍为 `null`，不重复计入分位数。
- 日志新增：`run` 行记录本局实际 `background_probe` 开关；`end` 的 error 会话可带 `error` / `error_stage`（各截断到 300 字符）；汇总新增背景统计模式、候选命中/回退。

未通过 / 未做 / 仍需人工验证：

- **未做任何实机输入**：F9 从 `MAIN100` 进入 Extra、行末换行、最后一格停止、弹窗取消、暂停恢复、窗口切换/失焦都需实机复核。
- 选关页只做固定 1 s 等待；真实过场超过 1 s 时会先读不到标题，代码会最多再取 8 帧，但未实测慢机器/低帧率。
- 候选标题 OCR 只在保存的 Girih I 帧上离线对照；60 关的实机准确率、同名 `.puz` 的真机区分、同构候选停止的误停率都未统计。
- 额外关的线索读数、计数缓存与主线共用现有标定；不同额外关的首次自动标定耗时未逐关测量。
- 未改求解器、未做 3B/4B。`REUSE`/`INCREMENTAL`/`ADVANCE`/`TITLE_REUSE`/`BG_PROBE` 的开关语义不变。

回退方式：

- 只回退导航：把 `gui/app.py` 的 `_begin_advance` 恢复为 `Advance(next_level(...))` 并用 `git checkout -- tametsi/gui/advance.py tametsi/gui/app.py`（会同时丢弃本轮 GUI 改动，推荐整体回退）。
- 关闭宽松候选：`ExtraAdvance` 的试绑改为严格探针（`lenient=False`）即可退回“读不到可靠标题就停下”。
- 关闭背景候选统计：`TAMETSI_BG_PROBE=0`（默认即关）。
- 整体回退：本轮未提交，`git checkout -- tametsi/` 丢弃全部改动；新增文件用 `git clean -f` 只影响未跟踪文件（`.local-data/` 已忽略）。


#### 4A 无右侧箭头时的终局复核

MAIN100、X500TMI3、X896 的 17:12–17:15 日志中，末批 17、4、2 个动作均确认，丢失的项目仅为总雷数和颜色 HUD。原来点击后判胜与返回选关前的复查都依赖右侧箭头。现在单步、批尾和悬停补读在浅色胜利背景下核对完整棋盘、已证实旗与本批动作、总雷数以及旧数字和线约束。只有终盘成立才允许 HUD 消失。进入 Extra 前使用已确认胜利和新的浅色背景复核，主线 1–99 的右侧按钮点击仍需确认箭头。

用真实末批动作、离线关卡答案重建终盘并配合无箭头合成背景回放，三例均一次判胜。原日志没有终局截图，实机推进仍待复测。

#### Stingray 后续修正（取代上面的完整棋盘判胜条件）

X450WATER3 第 6 批在胜利过场还丢失了 3 个旧读数和 4 个新翻格。已绑定关卡用标定多边形排除棋盘，每隔 8 像素取样。棋盘外至少 55% 的样本接近胜利色 `#E6F0FF` 即判胜，普通背景为 `#140023`。数字、旗、HUD 和箭头均不参与这个条件。已发送动作和旧观察只用于补齐终盘显示。主线点击下一关时仍复查按钮，Extra 返回选关时复查背景。

### 4B　后续交互

- 让手动预览区分本次唯一目标与其余候选，支持点候选看依据并显式选为下一步。动作、证据和执行 ID 必须一致，选择不发输入。执行后提供可选的自动刷新预览，禁止连点。证据默认不覆盖棋盘。
- 将绑定前同步截图和标题比对移出 GUI 线程，避免重复捕获。绑定、预览、后台取证按会话和请求编号过滤过期结果。校验快速切关和停止后迟到的回调。
- 实机历史和离线回放明确分开。侧栏按需折叠次要信息，颜色行带色标，长证明可展开、复制和定位。异常显示具体格子、读数、最后一次复核及恢复入口。保留可见的 F9 运行状态和注册失败时的鼠标入口。
- 验收覆盖 100% 和 150% 缩放、窄窗口、长证据、多颜色布局、只读预览、全局热键冲突、手动重置、连续过关与关闭窗口。用离屏测试验证状态机，实际焦点和按键由实机复核。

## 交付约定

每阶段更新本文件的验收记录，列出改动、复现命令、数据、未通过项和回退方式。每次只做当前阶段，所有实机输入由用户主动启动。临时日志和截图放在已忽略的 `.local-data/`。不提交本机游戏资源，不自动推送。
