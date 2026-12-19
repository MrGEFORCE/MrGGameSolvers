# Tametsi 桌面界面

[Tametsi 首页](../README.md) · [开发文档](../docs/README.md) · [English overview](../README.en.md)

PySide6 界面把已有的求解链路可视化：棋盘用 `pos_det` 的真实多边形与线索位置绘制，格子状态
来自当前已确认的 `Observation`，侧栏展示阶段 6 的传播链或精确求解证明，历史回放、实机单步与
自动模式共用同一块棋盘与同一个 `StepController`。阶段 9 起实机流程是**先连接窗口看到画面，
再按标题或名称绑定关卡**；日常连接不需要选择 `.puz`、JSON 或校准文件。

## 单步查看推理

绑定关卡后点「预览计划」。绿色表示可翻开，红色表示可标雷。点击推理棋盘上的任一候选格查看其求解记录，不会向游戏发送输入。「执行一步」始终执行预览时确定的动作，浏览其他候选时侧栏会另列待执行格。

点选依据行可高亮对应格子和线索，在列表下方查看完整说明。按住 Ctrl 再点选中行可取消选择，恢复整轮动作。传播记录显示直接规则及其依赖，剩余雷数按规则触发时计算。整数模型展示本轮实际输入的变量和行，范围可能大于证明某一格所需的最小集合。浏览记录不额外求解或复证，旧轨迹仍可独立复证。

## 连续推进

连接窗口，手动输入关卡名称或编号并绑定。全局 **F9** 与工具栏「自动 F9」共用同一个开关。阶段 4A 起按整数 `idx` 连续推进：

- 主线 1–99：胜利后点一次右侧下一关按钮，等待约一秒，按编号核对并绑定新棋盘。
- 主线 100：胜利后点一次左上返回三角形 `(20,20)`，等约一秒，再点 Extra 首格（`idx=0`）。
- Extra：10 行 × 6 列、行优先、`idx` 0–59；第 i 格胜利后同样返回并进入 i+1。选关页不做任何视觉判断，只用可取消的固定等待；进入棋盘后才读左下角标题。
- `idx=59` 胜利后停 F9，保留终局，不再返回或点击。

直接绑定额外关再按 F9 时，界面会一次性询问当前正在玩的行（1–10）与列（1–6），`idx = (行-1)*6 + (列-1)`；取消则不启动。确认后先玩完当前关，胜利后再进入下一格。索引由跨会话的推进控制器持有：手动换关、重绑或断开后清空；同关 F9 停止再恢复沿用原索引，不重复询问。

进关后的标题识别只用 `kind=extra` 的目录条目，宽松候选入口保留真实 `.puz` 标识（三个同名的 H2O 不会合并），低分候选不会被当成可靠身份。最多取 6–8 帧、间隔 0.35 秒累计稳定排名，在同一张冻结棋盘帧上按排名试绑：结构核对、可靠标题冲突与可核对结构都必须通过；多个候选结构相近时停止并提示手动绑定，不会只凭菜单位置放行。试绑使用 `save_calibration=False`，失败不会写入正式标定、计数或身份缓存。

游戏在前台时也能按 **F9** 停止。若已点返回或选关格，在过场中停止后再按 F9 会继续未发送的部分，不重复点击。窗口变化、失去前台、候选全部失败或 `idx=59` 已通过时停止。

「预览计划」自动将游戏切到前台，等待一秒后识别。红绿标记展示同轮候选，「执行一步」仅执行标题中指定的一个动作，执行前重新核对。上一动作、下一动作和查看点击后只在打开轨迹时显示。可上下拖动推理依据和历史之间的分隔条。

## 模块与边界

| 文件 | 职责 |
| --- | --- |
| `model.py` | 与 Qt 无关的数据视图：`BoardLayout`（源坐标 → 场景坐标）、`tile_views`（格子状态）、`clue_labels`（线索引 / 颜色组标签位置）、`counts_view`（三口径雷数）、`highlight_from_evidence` / `subset_highlight`（依据高亮）、`HistoryModel`（保存轨迹的批次与前后视图） |
| `board.py` | `QGraphicsScene` / `QGraphicsView`：按真实多边形画格子、数字、旗、线索标签，叠加目标框、提供数字的格子、边缘线索、推理范围与邻域参考 |
| `worker.py` | `QThreadPool` 包装：后台执行抓帧/识别/求解/取证，回调用 token 携带 generation 与动作 ID |
| `live.py` | `LiveSession`：连接/发现窗口、先抓帧显示，再按名称绑定布局；预览、单步、批次、暂停/停止、按冻结观察重算依据；阶段 4A 支持在冻结帧上只读试绑 |
| `advance.py` | 主线/Extra 连续推进：10×6 导航纯函数、跨会话 `AdvanceState`、主线下一关与 Extra 返回/选关/标题/试绑分阶段任务 |
| `app.py` | 主窗口：连接后的截图页 + 绑定的棋盘页、关卡选择器与身份核对、雷数口径、依据树、历史树、日志与后台结果分发 |
| `__main__.py` | `python -m tametsi.gui` 入口；`--connect`、`--layout` 与 `--shot` 无窗口截图 |
| `test_model.py` | 布局、状态、口径、高亮、历史视图的单元测试（不需要 Qt） |

关卡来源与标题识别复用 `live/catalog.py`、`live/install.py`、`live/titlematch.py`：连接时按
Tametsi 进程定位棋盘窗口，从安装目录读 `puzzles/*.puz` 建目录；标题识别只读画面像素；布局、
标定与计数缓存都按关卡 ID 管理（`live/.local-data/layouts/`、`calibrations/`、`counts/`）。

界面线程只做绘制。截图、整帧识别、求解、依据生成与复证全部在后台线程；返回时按
`generation`（切换关卡/轨迹 +1）与 `action_id` 比对，不属于当前快照与动作的结果直接丢弃并
记一条日志。

## 启动

```powershell
# 交互界面：先启动 Tametsi 并进入任意关卡，再点「连接窗口」看画面、选关卡
python -m tametsi.gui

# 启动即连接；唯一候选直接连，多候选弹窗选择
python -m tametsi.gui --connect

# 连接后按名称/编号绑定（也可以在界面里输入）
python -m tametsi.gui --connect --layout "20: Comb"
python -m tametsi.gui --connect --layout "Girih I" --no-execute

# 高级：显式指定与画面一致的 .puz（调试用，日常不需要）
python -m tametsi.gui --connect --layout "D:\...\2018_01_15_A.puz"

# 交互界面：打开保存的轨迹（历史入口与实机分离）
python -m tametsi.gui --trajectory <trajectory.json>

# 把某个动作的界面渲染成 PNG（不弹窗，仍用本机字体）
python -m tametsi.gui --trajectory <trajectory.json> --action act-0010 `
    --select-row 3 --reference --shot out/act-0010.png

python -m tametsi.gui --list-windows    # 列出可见窗口，找 hwnd
```

`--shot` 使用 `WA_DontShowOnScreen` 完成布局后 `grab()`；纯 `QT_QPA_PLATFORM=offscreen`
在本机没有可用字体（中文会变成方块），所以没有采用。

## 阶段 9：直接连接与按名称绑定

1. **连接**：按 Tametsi 进程枚举可见窗口，标题正好是 `Tametsi` 的棋盘窗口优先（安装目录里的
   `.puz Parser` 等 Java 小工具不会混进来）；只有一个候选直接连接，多个才弹出选择。连接只抓一帧
   客户区并立即显示截图，**不要求先绑定关卡**；未绑定时单步/自动保持禁用。
2. **选关** 连接后手动输入关卡，绑定和执行时仍核对画面标题。
3. **选择器**：可编辑下拉框支持「20: Comb」「20」「Girih I」「extra:X501GIRIH1」等输入；主线来自
   现有预设，额外关来自安装目录 `puzzles/*.puz`；同名时列表显示编号与来源，解析报错也会列出候选。
4. **绑定核对**：每次绑定前重抓当前画面并重新识别标题；若标题与所选关卡冲突，取消旧计划、保留
   截图等待复核。绑定过程检查标定残差、越界格、线索线读数与未读格；标题读不到且大量
   已翻格读不出数字（选关菜单/非棋盘画面）时拒绝绑定。**阶段 10 起，结构核对不通过时直接解除绑定**，
   不再保留“已连接但未核对”的可执行会话。绑定成功后才允许预览、单步与自动运行。
5. **计划取消**：退出棋盘、切到菜单或尝试换关时，旧计划被清空；预览每次都丢弃缓存快照重新抓帧，
   不再用绑定时的旧画面。已按下的点击仍留旧会话历史，未派发的点击在批次边界取消。
6. **执行期身份核对（阶段 10/11）**：绑定时记录关卡 ID、标题、线索绝对读数、已翻格与**已翻格
   上的可靠数字**。预览、单步点击前和批次派发前各用一张新帧核对：标题探针（与 CLI 共用
   `make_title_probe`）指向其他关卡 → `title-conflict`；画面没有棋盘内容 → `left-board`；
   已确认的线索或已翻格被改写 → `structure-mismatch`；标题读不到但同一格 ID 的数字变了 →
   `tile-conflict`；标题读不到且结构也对不上 → `identity-unverifiable`。任一不通过都暂停、
   清空 `pending` 与界面计划、零点击，保留冲突截图与已发送历史，提示重新绑定。绑定帧直接交给
   适配器复用（`LiveBackend.seed()`），第一次预览不再多抓一张。
7. **去旗（阶段 10）**：预览把“已证明安全但画面是旗”的格子计划成「取消错误旗」，说明栏写
   `取消错误旗 <格子>` 并附带安全依据（`target_state=safe`、约束/反向假设）。单步一次只发一个右键，
   确认后重新抓帧、重证再翻格；自动模式在确认后继续。历史回放会先去旗再翻格，审计可从冻结观察
   重证安全并核对 `flagged → unopened/question`。

行为验收（`tametsi/gui/.local-data/acceptance_stage9_behaviors/report.json`）：

| 场景 | 结果 |
| --- | --- |
| 无窗口 | 不建会话，状态栏与对话框提示「没有找到运行中的 Tametsi 窗口」 |
| 多窗口选择 | 用模拟的双候选列表验证选择流程，随后连接到实际 Tametsi 窗口 |
| 未进棋盘（选关菜单） | 标题 `no-text`；绑定被拒（「画面不像所选关卡」），截图保留 |
| 输错关名 | 不绑定，保留截图；对话框列出找不到的名称 |
| 在 Comb 画面尝试绑定 Boost | 画面标题与所选冲突，GUI 清空当前计划，仍停留在原关卡绑定 |
| 退出到菜单 | 下一次预览返回 `pause(recalibrate)`，旧计划清空 |

从空缓存验收：

```powershell
# 1) 删除布局缓存与主线导出，确认能按本机安装重建（只读游戏归档）
Remove-Item tametsi\live\.local-data\layouts\* -Force
Remove-Item tametsi\live\.local-data\mainline_presets.json -Force
python -m tametsi.live.catalog --resolve "20: Comb"

# 2) 游戏停在 20: Comb 后只点连接：截图 → 标题候选 → 预览 → 一次确认单步
python tametsi\gui\.local-data\stage9_acceptance.py --layout "20: Comb" --step `
    --out acceptance_stage9_comb_empty

# 3) 额外关（Daisy Chain）同样从空布局缓存绑定、预览、单步
python tametsi\gui\.local-data\stage9_acceptance.py --layout "Daisy Chain" --step `
    --out acceptance_stage9_daisy
```

| 关卡 | 来源 | 标题候选 | 几何/线索核对 | 预览与单步 |
| --- | --- | --- | --- | --- |
| `20: Comb`（主线） | 重建后的 `preset:20` 导出 → 空布局缓存 | `20: Comb` 0.638（第二 `33: Boost` 0.382） | 195/195、残差 0.593px、线索 8/8、HUD 60 | 绝对 60 = HUD 60；`reveal 71` 确认 1 次 |
| `Daisy Chain`（额外） | 安装目录 `.puz`，空布局缓存 | `Daisy Chain` 0.818 | 自动标定通过、未读格 0 | `reveal 21` 确认 1 次 |

截图、原始帧与会话事件在 `tametsi/gui/.local-data/acceptance_stage9_*/`（git 忽略）：`01_connected_unbound.png`
展示「连接即见画面」，`02_bound.png`、`03_plan.png`、`04_step.png` 分别对应绑定、预览与单步。
空缓存当次的报告是 `acceptance_stage9_comb_empty/report.json`；修复后的复跑在
`acceptance_stage9_comb_final/`。

阶段 9 独立回放另发现：已经绑定关卡后，如果新帧保留相同棋盘内容和窗口几何、只变更标题，预览及点击前的检查仍会采用原绑定。执行期防护纳入[阶段 10](../docs/ROADMAP.md#阶段-10--切关防护续盘旧旗与异形关卡通关)。


## 棋盘与依据高亮

- 棋盘按 `.puz` 的 `board_polygon` 等比缩放到固定场景；格内数字来自 `Observation.open_clues`，
  旗来自 `confirmed_mines`，未翻格保持深色。线索引标签用 `text_location`，颜色组标签用覆盖格
  的质心，数值取 `observation.clue_counts`。
- 目标格：橙色粗边 + 虚线圆环；标题栏同时写明动作（如「act-0010 · 点击前 · 翻开 0」）。
- 选中某条依据（传播的一步或一条约束）时重新计算高亮子集：
  - **提供数字的格子**：青色描边（`number_tiles`，按 `adj:<格子>` 与所选约束匹配）；
  - **边缘线索 / 颜色计数 / 全局计数**：粉色标签框，并给覆盖格加细描边；
  - **真正参与推理的格子**：绿色半透明覆盖（`inference`）；
  - **已知前提**：黄色描边（`premises`）；
  - **仅供浏览的邻域**：灰色虚线，默认收起，勾选工具栏「显示仅供浏览的邻域」才出现。
- 侧栏依据树按「传播推导链 / 充分约束集 + 独立复证」分组；点任一行只保留该步/该约束引用的
  格子与线索。复证结论直接显示在树下（通过时列出检查项，失败时列出错误）。

## 雷数口径

侧栏固定三行，绝不互相顶替：

| 行 | 来源 |
| --- | --- |
| 绝对雷数（求解输入） | 约束目录的 `absolute` |
| 按已证实雷折算的剩余 | `absolute - len(known_mines)`，并显示已证实雷个数 |
| 截图 HUD 原始读数 | 证据/观察摘要里的 `hud_counts`；旧轨迹没有保存时显示「—（无原始读数）」 |

线索与全局计数的 `visible` 字段只填截图读数：同一帧有 `hud_counts` 时写入，否则为 `null`。
阶段 5 的轨迹没有保存原始读数，因此 `act-0027` 的 HUD 行留空；它记录的绝对总雷数是 31、已证实
雷 4 个，折算剩余 27，与当时截图上的 HUD 27 一致。阶段 7 起 `run`/`session` 的观察摘要与计划
事件开始写 `hud_counts`，实机预览可以直接显示 HUD 31。

## 会话切换（阶段 8 修正）

打开历史轨迹、换关、重连之前统一走 `_teardown_live(reason)`：先把自动模式置停，把停止请求送到
`LiveAdapter` 的批次派发边界（尚未按下的点击不发出），等后台任务结束（最多 2 秒），再
`generation + 1` 让晚到的结果全部过期，最后关会话并清空 `live_plan`、`live_by_action`、依据缓存与
胜利标记。已经按下的点击不会被撤回，仍会作为旧会话的历史保留；界面之后只显示新会话。

## 暂停批次入历史（阶段 8 修正）

批次被暂停打断时，`pause` 事件里的 `batch.actions` 同样逐条入历史：`confirmed` / `sent` /
`sent-unconfirmed` / `auto-opened` / `already-flagged` 都记录，`unsent` 不记录并写明个数。
确认事件与暂停事件重复到达同一个 `action_id` 时只记一次。`live/run.py` 也改成整批预登记条目，
所以暂停时未派发的动作仍留在批事件里，`sent` / `skipped` / `unsent` 能逐动作对上。

恢复自动运行后，第一份新计划会与已记录动作做一次重叠核对：无重叠时写「恢复核对：……不会重复
点击」，有重叠时逐个列出动作 ID 并提示这些目标会重新点击（不自动跳过，避免掩盖画面问题）。
同一个已准备好的批次被再次执行时，控制器返回 `pause(no-plan)`，不会重复点击（回归见
`live/test_run.py`）。

## 回放前后各用自己那一帧

- 点击前：`history.view(..., phase="before")` 用该动作冻结的 `observation_before` 与它自己的
  `hud_counts`；同一批次共用证明快照时，标题写作「点击前共用证明快照观察（batch-0002，9 个动作，snap-0002）」。
- 点击后：用 `observation_after` 与 `hud_counts_after` / `observation_after.hud_counts`，
  **绝不回退到点击前的读数**。整批共用一张批尾帧时，标题写作「点击后共用批尾整帧
  （batch-0002，9 个动作只抓一次整帧）」；没有保存点击后整帧的旧动作显示「点击后未保存整帧，沿用点击前观察」，
  雷数面板的 HUD 行留空并注明原因。实机历史走同一套语义（`live_step_view`）。

## 三种工作模式

**历史回放**：`打开轨迹…` 载入 `trajectory.json`，按 `batch_id` 分组，批次可展开成逐动作，
勾选「查看点击后」切换点击前/后状态，`上一动作`/`下一动作` 顺序浏览。依据在选中动作后按需
在后台生成（每个动作只生成一次，切换动作时旧结果按 generation 丢弃）。

**实机单步** 连接窗口并绑定关卡后，预览和执行各自切回游戏再抓帧。预览不点击，执行一步只发送预览指定的动作。若窗口或现场发生变化，按原来的执行前检查决定取消或重建。

**自动模式** F9 启停。默认 fast 模式下，未显式指定批大小时按棋盘格数设置上限。停止后取消未发送的动作，已经发出的动作照常确认并记入历史。2B-1 起，连续运行的轮次之间允许把上一批的批尾整帧一次性借给下一轮规划（首轮、手动预览、单步、暂停恢复、重试都重新抓帧）；`TAMETSI_REUSE=0` 可整段关掉。2B-2 起，整帧识别只重读「像素变了 / 未翻开 / 上批点过」的格，已翻开与已标雷格在像素逐字节未变时沿用上一帧读数，每 5 帧整帧全读抽检一次，抽检不一致会转待复核并暂停；`TAMETSI_INCREMENTAL=0` 关闭、`compare` 只比对不省时。2B-3 起，一批动作先翻开再标雷时（剩余至少 5 面旗），会在首个标雷 probe 的那一帧上启动一次后台只读：只读非红格，不读 HUD/计数/线索，末击后按像素逐格核对再沿用，核对不上的格与所有红格照常重读；`TAMETSI_ADVANCE=0` 关闭（批尾回到原来的整帧识别）。3A 起，标题评分默认按「区域 + 完整图案字节 + 字体/目录/参数」复用，身份与结构仍每帧完整核对，`TAMETSI_TITLE_REUSE=0` 关闭；背景在严格过半没命中时可做候选精确统计，默认关闭，`TAMETSI_BG_PROBE=1` 开启。细节见 [`../live/README.md`](../live/README.md) 的「第二轮阶段 2B-1 / 2B-2 / 2B-3 / 3A」。

## 复证修正（本阶段先做）

`verify_evidence` 现在除了逐字段重建约束，还核对：

- 传播：目标步骤必须由动作目标格推出；链的成员与顺序必须等于按观察重建的 `_chain_for`；每一步的
  `rule`、`constraint_ids`、`assigned`、`depends_on` 逐项比对；`constraints[]` 必须与链引用的约束
  集合完全一致（缺项或多出都报错）；`premises[]` 必须覆盖链里引用的全部前提；**传播结论必须与
  动作方向一致**（`reveal` 要 `safe`、`flag` 要 `mine`）。
- 精确：`target`、`assumption` 与动作方向一致；`constraints[]` 必须等于 `exact.sufficient[]`，
  不允许重复或为空。

回归（`solver/test_evidence.py`）：把 `reveal 6` 改成 `flag 6` 会报「结论与动作方向不一致」；
删掉整份 `constraints[]` 会报「缺少被引用的约束」；删掉链上一步、去掉 `depends_on` 均失败；
HUD 读数被篡改时 `visible` 比对失败。

## 验收

### 保存轨迹（`live/.local-data/output/acceptance_stage5/cl4_batch_win1`）

| 动作 | 期望 | 结果 |
| --- | --- | --- |
| `act-0001` | 开局整列：`line:12 = 0` 一步解释 9 格 | `mode=propagation`，链 1 步，9 格全部绿色推理范围，目标格 6 橙色框；复证通过 |
| `act-0010` | 翻开格 0 的精确依据 | 11 条充分约束（`adj:24/51/78`、`line:0/1/2/4/6/8/16`、`total`），复证「约束集有解、加反向假设无解」通过 |
| `act-0010` 选中 `adj:78` | 只高亮该数字格与其 4 个未知格 | 青色描边 78 与数字 2，绿色只剩 4 个邻格 |
| `act-0027` | 绝对 31 / 折算剩余 27 / HUD 留空 | 面板显示 `31`、`27（已证实雷 4）`、`—（无原始读数）`；`total` 约束详情注明「截图读数未保存」 |

截图：`act-0001.png`、`act-0010.png`、`act-0010-row3.png`、`act-0027.png`、
`act-0001-reference.png`（邻域展开）。全部由上面的 `--shot` 命令生成。

### 实机（Combination Lock IV，干净开局，HUD 31）

| 步骤 | 结果 |
| --- | --- |
| 连接 + 预览 | 唯一事件 `plan`，0 次点击；依据 `propagation` 且复证通过；面板 `31 / 31（已证实雷 0）/ 31` |
| 执行一步 | 恰好 1 次 `confirm`：格子 6 翻开为 `2`，控制台只补一条确认日志，界面保持暂停 |
| 自动运行 | `batch-0001` 完成；`batch-0002` 派发到第 8/9 个动作时暂停：`sent=7`、`unsent=2`、`pause(cancelled)`，棋盘刷新为批尾确认后的状态 |
| 恢复 + 胜利 | 继续到 13 个批次、15 次确认事件；胜利判定 `score=0.8322`（3/4 角接近 `WIN_BG`、右侧按钮占比 0.13）；约 19 秒（含预览、单步、暂停与恢复） |
| 事后历史 | 73 个动作进入历史树；选中 `act-0001` 重新生成依据并通过复证，HUD 行显示 31 |

产物在 `tametsi/gui/.local-data/acceptance_stage7/`：`live_01_connected.png`、`live_02_plan.png`、
`live_03_step_after.png`、`live_04_paused.png`、`live_05_end.png`、`live_06_history.png`、
`live_05_victory_frame.png`，以及 `live_events.jsonl`（32 个事件）、`live_session.json`、
`live_acceptance.json`。原始窗口帧为 `live_02_frame.png`、`live_03_frame.png`、`live_04_frame.png`。

## 阶段 8 验收

用阶段 7 的实机事件重放，不打开游戏窗口：

```powershell
python tametsi/gui/.local-data/stage8_replay_acceptance.py
```

| 检查 | 结果 |
| --- | --- |
| 切换会话 | 旧会话收到 `request_stop`、被 `close`，`generation` 只加 1，`live_plan`/`live_by_action`/自动模式清空 |
| 暂停批次入历史 | `batch-0002` 的 7 个已发送动作全部入历史；`act-0017`（`unsent`）被排除并写日志；全量重放共 80 个动作（阶段 7 只记到 73） |
| 前后帧 | 每个动作的点击前用冻结观察 + `hud_counts`（31），点击后用批尾整帧 + 它自己的 `hud_counts`（31）；标题分别写明「点击前共用证明快照观察（batch-0002，8 个动作，snap-0002）」与「点击后共用批尾整帧（batch-0002，8 个动作只抓一次整帧）」 |
| 逐个复证 | 7 个动作的证据全部通过独立复证（传播 2、精确 5），前后 14 张界面截图在 `acceptance_stage8/` |
| 恢复不重复点击 | 恢复后的新计划与已记录动作零重叠，日志写「恢复核对：……不会重复点击」 |

实机覆盖（1024×768、100% 缩放、窗口模式）：

| 关卡 | 类型 | 布局来源 | 标定/识别 | 实机动作 | 终局 |
| --- | --- | --- | --- | --- | --- |
| Combination Lock IV | 方格 + 18 条线索线 | `.puz` | 阶段 7 | 阶段 7 73 个动作 | 胜利 `0.8322` |
| `20: Comb`（主线） | 方格 + 2 色 + 8 条弯折线索线 | `preset:20` | 自动标定 0 越界、线索 8/8、计数 3/3 | 单步 1 次（翻开格子 72=1）+ 连续 5 段共 130 个动作 | 胜利 `0.8317`，审计 `all_proven=true` |
| Girih I | 六边形拼贴 + 2 色 | `.puz` | 自动标定、计数 3/3（`total` 38、`color:1` 17） | 单步插旗 1 次（格子 192）+ 批量 17 个动作 | **未完成**：求解器证明一枚续盘投机旗是安全格，工具没有取消插旗动作 |
| Slings and Arrows | 六边形+三角形 + 2 色 | `.puz` | 自动标定 0 越界、44 个已翻读数一致、颜色计数未标定（0/2） | 仅离线分析 | — |
| Daisy Chain / Fingerprint / Parcel / Not a Knot | 异形 / 3D 立方 / 3D 环 | `.puz` | 只打开取画面 | — | — |
| Menger Sponge | 243 格 / 2 色 / 12 条线索线 | `.puz` | 未到达（选关界面没找到入口） | — | — |

失败样本（保留在 `live/.local-data/` 与 `gui/.local-data/`）：主线连续运行三次分别停在
HUD 两位数笔画相连（44）、线索线满足后变暗（5 / 9）、旗子过多把轮廓核对拉低；三次都先修识别
再续跑，修复前的帧与 `reading.json` 都留着。Girih I 的 `run1/stop.json` 记录了
`no-action`：求解器把格子 2 证明为安全格，但画面上它是旧旗。

## 阶段 10 验收（身份核对与去旗）

```powershell
# 1) 只换标题像素、HWND/棋盘/坐标不变：旧计划不能到达点击接口，预览继续暂停
python tametsi\gui\.local-data\acceptance_stage10_identity\replay_identity.py

# 2) 预览给出 unflag、界面说明「取消错误旗」、依据 target_state=safe 且复证通过
python tametsi\gui\.local-data\acceptance_stage10_unflag\gui_unflag_preview.py
```

结果（均在上述目录的 `report.json`，截图同名）：

- 身份：`plan → pause(title-conflict)`，`mock_input == []`，旧动作 ID 再执行得到 `no-plan`，
  重新预览仍是 `pause(title-conflict)`；`bound_layout` 保持 `MAIN020` 不换关。
- 去旗：`plan.action = {"kind":"unflag","tile_id":"31"}`、`state_before = flagged`、
  `safety.proven_action = reveal 31`；界面说明含「取消错误旗 31」，单步按钮可用；
  依据 `mode=exact`、约束 `adj:30/adj:32/line:5`、`verification=True`。
- 结构核对不通过时绑定被拒并 `unbind()`（阶段 9 验收遗留项），棋盘与已发送历史不清空。

## 阶段 11 验收（统一身份入口与去旗审计）

```powershell
# 统一入口回归：标题冲突、同格数字冲突、同关推进、CLI session/run 零派发、step 点击前拦截
python -m unittest tametsi.live.test_identity tametsi.live.test_entry

# 实机：Girih I 续盘（去旗 → 重证 → 翻开 → 胜利）与当前版本 CL4 复测见 live/README 阶段 11
```

- GUI 的标题探针改为与 CLI 共用的 `make_title_probe`；`_refresh_catalog` 时重建，绑定帧通过
  `LiveBackend.seed()` 复用，第一次预览不再多抓一张。
- 同格数字冲突（标题不可读）由 `LevelIdentity` 的已翻格数字指纹发现，控制器 `pause(tile-conflict)`
  并清空 `pending`；低置信瞬态只留档，不误报。
- 去旗审计在报告里分列 `safety_proof` 与 `execution`；旧轨迹（无去旗）判定不变。

## 阶段 12 验收（Menger Sponge 绑定、弯折约束预览与自动通关）

```powershell
# 绑定 + 预览/高亮 + 单步（含前后帧）
python tametsi\live\.local-data\stage12_proto\gui_menger.py tametsi\live\.local-data\stage12_acceptance\gui_menger
# 连续推进到某一步真的引用弯折线索，再对那一步做预览/高亮与单步
python tametsi\live\.local-data\stage12_proto\gui_menger_bent.py tametsi\live\.local-data\stage12_acceptance\gui_menger_bent 40
# 用已保存的依据重画某条约束的对照图（不发送输入）
python tametsi\live\.local-data\stage12_proto\render_bent.py ...\gui_menger_bent\bent line:6
```

- `LiveSession.connect()` + `bind_layout("Menger Sponge")`：识别 12/12 条弯折线索（8 条旋转）、
  51 格已翻、3 个计数，`_verify_binding` 放行。取证脚本使用结构基线（`title_confirmed=false`）。
  用相同的保存帧重放 GUI 默认连接流程，得到可靠标题候选 `X853`，按名绑定与预览通过。
- 第 36 步的证明引用 `color:0`、`total`、`line:0/6/7`。`BoardScene` 按依据高亮：
  `annotated/full.png` 是完整依据，`bent_line6.png` 只留 `line:6 = 12`（+30°、覆盖 18 格，
  本步 18 格全部参与推理，目标格 127 在其中），`bent_line6.json` 记录角色与覆盖格。
  Qt 离屏渲染没有系统字体（文字变方框），对照图用 `QT_QPA_PLATFORM=windows`（只画到 `QImage`，
  不弹窗、不改光标）重画。
- 单步：`reveal 71` → 确认数字 1，`after.png` 里该格已翻开；`execute.json` 保存点击、前后状态与确认读数。
- 连续通关（CLI `run --execute`）：121 步 / 17 批 / 30.656 s，胜利 `confirmed=true`、`score=0.8304`，
  严格审计 121/121、执行核对全部通过。实机截图、对照图与轨迹见
  `live/.local-data/stage12_acceptance/`。

## 阶段 13 验收（窗口几何变化后的安全恢复）

```powershell
# 绑定 → 预览 → 只移动窗口（旧计划零派发）→ 自动恢复 → 新画面确认单步 → 放大后再恢复
python tametsi\live\.local-data\stage13_proto\gui_geometry.py tametsi\live\.local-data\stage13_acceptance\gui_menger_geometry move
# 另一组有效画面（客户区大于画布）：绑定 + 预览 + 确认单步
python tametsi\live\.local-data\stage13_proto\gui_geometry.py tametsi\live\.local-data\stage13_acceptance\gui_menger_large large
# 普通批次点击间隔回归
python tametsi\live\.local-data\stage13_proto\cl4_batch.py tametsi\live\.local-data\stage13_acceptance\cl4_batch 9
```

- 画布固定 1024×768 且锚定客户区左上角：放大只露出桌面，缩小是裁切，越屏会补黑。会话按**画布**
  抓帧与换算坐标，窗口移动只重算屏幕坐标。
- Menger（1024×768 客户区）：绑定 12/12 线索、52 格已翻、3 个 HUD 计数 → 预览 `reveal 44`
  （屏幕 (1812,771)）→ 只移动 (−70,−50) → `execute(旧 id)` 返回 `geometry` 事件、
  `dispatch_calls=0`、`invalidated.plans=2`，旧 id 已不在计划里 → 自动恢复后新预览仍是
  `reveal 44`，屏幕点重算为 (1742,721) → 真实单步确认 `opened/value=1`。随后放大到 1138×829，
  再次恢复并给出 `reveal 47`。
- 第二组画面（客户区 1138×829、画布 1024×768@(1364,471)）：绑定 12/12、53 格已翻，
  预览 `reveal 47`（(1709,702)）并确认 `value=3`。
- CL4 一批 9 个动作全部确认，相邻按下间隔中位 78 ms、P95 78 ms、最小 63 ms。
- 恢复顺序：作废未派发 → 保留截图与已发历史 → 重抓画布 → 核对关卡身份 → 复用同尺寸标定 →
  新预览 → 才恢复执行。不能核对时停在 `geometry-unusable` / `geometry-unverifiable` / 身份冲突。

## 阶段 14 验收（按下前目标坐标与主窗口端到端）

```powershell
# 真正的主窗口：预览 → 移动窗口 → 执行旧计划（零派发）→ 用户再确认 → 真实单步 → 缩小后失败提示
python tametsi\live\.local-data\stage14_proto\gui_main_window.py tametsi\live\.local-data\stage14_acceptance\gui_main_window
# 回放：预检通过后、按下前把窗口移走，守卫必须拒绝（拦截输入，无真实按键）
python tametsi\live\.local-data\stage14_proto\press_guard_live.py tametsi\live\.local-data\stage14_acceptance\press_guard
```

- 按下前守卫多了**目标画布坐标**：`require_press_target(..., expect_canvas=plan.client_point)` 把旧屏幕点
  按当前画布原点反算，与计划目标偏差 >1px 就拒绝（`window-changed`，`drift` 记录偏移）。GUI 单步、
  自动批次、CLI `step --execute` 共用同一守卫。
- 主窗口实机：绑定 X853（客户区 1024×768@(1486,506)）→ 预览 `act-0001 reveal 14`（(1864,794)）→
  移动 (−70,−50) → `execute_live()`：`dispatch_calls=0`，界面显示新计划 `act-0002 reveal 14`
  （旧 id 未复用），事件 `geometry/recovered`、`invalidated.plans=2`，新屏幕点 (1794,744)；
  再次 `execute_live()` 才真实点击：`unopened → opened`、`value=2`，`after.png` 取确认后的快照并能
  重读到该变化，历史 +1、计划清空。
- 失败路径：窗口缩到 814×591 后 `prepare_live()` 报 `geometry-unusable`，状态栏显示“客户区 (814,591)
  小于画布 (1024,768)…”，计划清空、已发历史保留。
- 回归：Menger 单步 1 次、CL4 一批 9 个动作全部确认（间隔中位 78 ms、P95 79 ms、最小 62 ms）、
  版本 4 审计 121 步通过。共 161 项测试通过。

## 已验证的窗口条件与未验证设置

**已验证（交付范围：Windows 窗口模式）**

- 客户区 ≥ 1024×768，整块 1024×768 画布在屏幕内；窗口在前台。
- 单显示器、96 DPI（100% 缩放）；`config.txt`：`w=1024 h=768 fullscreen=false column countdown=false revealed tile countdown=false`。
- 窗口可移动（仅重算屏幕坐标）、可放大（露出的桌面不参与识别）、可缩小到小于画布（明确拒绝并提示放大）。

**未验证**

- 高 DPI（125%/150%）与多显示器之间拖动导致的 DPI 变化：`preflight` 的 `canvas_dpi` 会报失败并要求重标，但没有实测样本。
- 全屏：需要改 `config.txt` 并重启游戏（会丢失当前关卡进度），未实测。
- 两类游戏内倒计数（`column countdown`、`revealed tile countdown`）开启后的计数归一化，未实测。
- 其他主题、非默认字体。

## 阶段 4A 验收（Extra 连续推进）

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest tametsi.gui.test_extra tametsi.gui.test_advance tametsi.gui.test_controls
```

- 纯函数：`extra_cell` / `extra_point` / `extra_index` 覆盖 60 格与逆映射；坐标 `x=round(643.5+43.75*col)`、`y=round(165.5+43.75*row)`（画布 1024×768）。
- 状态机：从 `MAIN099` 出发模拟 `MAIN100 → Extra 0 → … → 59`，顺序恰为一次、没有 101 或 60；重复提交同一目标不会多加一次。
- 流程：主线胜利点右侧按钮一次；`MAIN100` 之后返回点一次再点 `idx=0`；Extra 每局两次点击；`idx=59` 胜利后零点击。
- 边界：第 1 行第 6 列（`idx=5`）胜利后进入第 2 行第 1 列（`idx=6`）；直接绑定额外关时弹窗取消不启动；停止后可只补未发送的选关点击。
- 试绑：首候选失败后逐个尝试，第 5 个成功；空标题帧重试；低置信但结构唯一可绑定；两个相近候选都通过时停止；全部失败、窗口变化、失去前台、越界索引均零点击。
- 过期回调：generation 不匹配的推进结果不会替换会话或提交索引。
- 实测标题：用保存的 Girih I 开局帧（`live/.local-data/stage11_acceptance/girih_run1/opening/frame.png`）离线对照，严格与宽松入口的第一名都是 `X501GIRIH1`；三个同名条目在宽松入口保留三个真实 ID。

本轮未发送任何真实点击/按键；实机需要复测 F9 从 100 进 Extra、跨行、最后一格停止、弹窗取消、暂停恢复与窗口切换。未覆盖：真实菜单过渡超过固定等待、候选标题 OCR 在全部 60 关的准确率、同构额外关的真机区分。

## 仍待验证的范围

- Girih I 已完成实机续盘并通过胜利轨迹审计。Slings and Arrows 的实机记录覆盖分析和一次翻格。
  Menger Sponge 已完成绑定、弯折约束预览/高亮、确认单步与自动通关（阶段 12）。
- 颜色计数读取框是**按关卡手工标定**的一次性工作（HUD 数字的像素框）；没有标定的关卡（如
  Slings and Arrows）颜色计数读不出来，只能用绝对值里已有的 `total`。
- 实机只在本机 96 DPI / 100% 缩放的单显示器环境验证；高 DPI、多显示器未实测（`preflight` 会在
  `canvas_dpi` 变化时报失败并保持暂停）。
- 续盘已覆盖 Girih I 的去旗、重证、翻开与胜利。带倒计数的续盘未测。
- 暂停落在批次中的位置取决于按下时的派发进度（本轮停在第 8/9 个动作）；更细粒度的「点第 N 个
  动作前」需要自动化钩子，目前未提供。
- 长会话（多关卡连续运行）的历史树与日志内存未做压力测试；日志已限制 4000 行。
- 自动模式的耗时只做了单局对比（约 19 秒含交互环节），没有重复测量分布。
- 标题识别只在 6 个关卡上实测（`20: Comb`、`Girih I`、`Slings and Arrows`、`Daisy Chain`、
  `Menger Sponge`、`Combination Lock IV`）；其余约 160 个主线/额外关没有逐关验证，读不到时走名称搜索。
- 未手工标定颜色计数读取框的关卡（Daisy Chain、Slings and Arrows 等）只显示绝对值里已有的
  `total`，颜色计数与 HUD 分色读数留空。
- 窗口移动、缩放（客户区 ≥ 画布）与画布越屏/裁切已实测，恢复流程见阶段 13 验收。高 DPI
  （本机 96 DPI / 100%）与全屏（`config.txt` 为 `fullscreen=false`）仍未验证，也没有多显示器
  场景的实测记录；客户区小于画布时明确拒绝并提示放大。

## 测试

```powershell
python -m unittest tametsi.gui.test_model tametsi.live.test_run tametsi.live.test_identity `
    tametsi.live.test_entry tametsi.live.test_presets tametsi.live.test_catalog `
    tametsi.live.test_titlematch tametsi.live.test_evidence tametsi.live.test_glyphs `
    tametsi.solver.test_evidence tametsi.solver.test_solver
```

共 161 项通过（阶段 14 新增 `test_window.py` 5 项、批次中途与后端守卫 3 项、CLI 守卫接线 2 项）。
