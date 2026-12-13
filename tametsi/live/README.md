# Tametsi 实机观察、单步、连续通关与逐步事件（live）

阶段 1 的实机定位与观察、阶段 2 的**单步点击与确认**、阶段 3 的**连续通关与故障定位**，以及阶段 4 的**前台输入提速与逐步事件接口**：从手动打开的已知额外关卡读取 Windows 客户区画面，把可见格子状态与提示数字绑定到 `.puz` 的格子 ID、颜色组 ID 和线索线 ID；识别结果先换成求解器要求的绝对雷数，再交给 `solve_round`。`step` 默认只输出动作计划，显式加 `--execute` 才发出**一次**真实点击；`run` 默认只预览首轮计划，`--execute` 才连续执行，直到识别到实测胜利画面或给出明确停止状态；`session` 复用同一个执行控制器，先返回计划并暂停，再明确执行一次。

- 几何、邻接、线索覆盖来自 [`pos_det`](../pos_det/README.md)。
- `Observation` 对接 [`solver`](../solver/README.md) 的 `solve_round`；求解器只接收绝对雷数。
- 窗口捕获与鼠标注入只在 Windows 上可用；`analyze --frame <PNG>` 可在任意平台重放已保存画面。
- 除 `step --execute` / `run --execute` / `session --execute` 之外，模块不发送任何键盘或鼠标事件。
  阶段 4 起**鼠标只在奔赴实际点击目标时移动**：不移动开局光标，也不在点击后移开光标，
  光标就停在刚翻开或插旗的格子上；失焦时暂停等待用户把窗口切回前台。

```
tametsi/live/
  window.py       # Win32 窗口枚举/置前/客户区抓取、前台窗口、PNG 载入
  calibration.py  # 源坐标↔像素 相似变换、自动/手工标定、核对、Tk 点选
  raster.py       # 多边形栅格化与亮度
  theme.py        # 固定主题的判据（亮度/色度阈值）
  glyphs.py       # 数字/问号模板：归一化、在线聚类、匹配、存取
  counts.py       # 界面「剩余雷数」→ 绝对雷数换算、干净开局计数缓存
  recognize.py    # 格子状态、格内数字、线索数值、颜色计数、待复核与扣下读数
  report.py       # 叠加图、reading.json、Observation、标定选择
  input.py        # 一次鼠标点击（左键翻格 / 右键插旗）；不负责移开光标
  timing.py       # 可调等待：定位、按键持续、点击后观察、反馈轮询、整帧等待
  step.py         # 单步：计划 → 预检 → 一次点击 → 反馈确认 → 新快照与下一轮
  victory.py      # 实测胜利画面识别（WIN_BG 背景 + 右侧三角按钮）
  run.py          # 连续运行：LiveBackend / LiveAdapter / 轨迹 / 轨迹审计
  session.py      # 逐步事件：StepController（计划/确认/暂停/终局，可序列化）
  install.py      # 游戏安装目录、额外关卡目录、游戏自带 JDK/字体发现（只读）
  catalog.py      # 统一关卡目录：名称/编号/preset:/extra:/路径解析（CLI、GUI、回放共用）
  titlematch.py   # 客户区标题识别：左侧竖排/顶部横排，用游戏字体做模板比对
  identity.py     # 绑定身份 + 边界核对：标题/结构/已翻格数字/稳定计数（阶段 10/11）
  binding.py      # GUI 与 CLI 共用的实机入口：标题探针 → 绑定帧 → 身份基线 → 后端
  preset_dump/    # 主线导出助手 DumpPuzzles.java（已纳入源码，只读 tametsi.exe）
  test_run.py     # 阶段 3/4 模拟回归（0 点击、1 点击、失焦暂停、事件顺序、胜利收紧）
  test_catalog.py # 关卡目录搜索/重名/来源解析
  test_titlematch.py # 竖排标题识别、无可读文字与缺字体回退
  test_identity.py # 阶段 10/11：标题冲突、退回菜单、线索/数字改写、瞬态不误报
  test_entry.py   # 阶段 11：CLI step/session/run 绑定冲突零派发、同关正常推进
  cli.py          # capture / calibrate / analyze / learn / compare / step / run / session / audit
.local-data/      # 本机截图、标定、模板、计数缓存与输出（git 忽略）
```

## 依赖

```powershell
python -m pip install -r tametsi/live/requirements.txt
```

`numpy`、`Pillow`、`scipy`；`tkinter` 仅用于可选的手工点选窗口（标准库自带）。

## 运行

以下命令均在仓库根目录执行。

```powershell
# 1) 抓取当前 Tametsi 窗口客户区（同时写入 window.json）
python -m tametsi.live capture --puzzle "...\2018_01_15_A.puz" --window Tametsi

# 2) 标定：自动（填充色连通域，异形棋盘自动改用已翻开深色格）
python -m tametsi.live calibrate --puzzle "...\2018_01_15_A.puz" --frame "...\frame.png" `
    --counts "total=969,101,66,44"

# 2b) 标定：手工点选 3 个以上已知格中心（可复用的基准流程）
python -m tametsi.live calibrate --puzzle "...\2018_01_15_A.puz" --frame "...\frame.png" `
    --ids 0,4,40,76,80 --interactive

# 2c) 标定：无窗口点选，直接给点对（格子 ID:x,y）
python -m tametsi.live calibrate --puzzle "...\2018_01_15_A.puz" --frame "...\frame.png" `
    --pairs "0:247.98,132.39;4:511.47,132.39;40:511.47,395.88;76:511.47,659.37"

# 3) 自举字符模板（一次性；之后可跨帧复用）
python -m tametsi.live learn --puzzle "...\2018_01_30_A.puz" --frame "...\girih.png" `
    --expect-count "total=38" "color:0=12" "color:1=17"

# 4) 识别：输出 frame.png / overlay.png / reading.json
python -m tametsi.live analyze --puzzle "...\2018_01_15_A.puz" --frame "...\frame.png"

# 4b) 现场抓取并识别（等价于 capture + analyze）
python -m tametsi.live analyze --puzzle "...\2018_01_30_A.puz" --frame window --window Tametsi

# 5) 同一张 PNG 重跑一致性
python -m tametsi.live analyze --puzzle "...\2018_01_15_A.puz" --frame "...\frame.png" -o out2
python -m tametsi.live compare out1/reading.json out2/reading.json

# 6) 单步：只输出计划与预检结果（只读）
python -m tametsi.live step --puzzle "...\2018_01_30_A.puz" --window Tametsi

# 6b) 单步：真正发送一次点击（左键翻格 / 右键插旗），确认后输出下一轮计划
python -m tametsi.live step --puzzle "...\2018_01_30_A.puz" --window Tametsi --execute

# 6c) 离线预览：用已保存的画面算计划，不碰窗口
python -m tametsi.live step --puzzle "...\2018_01_30_A.puz" --frame "...\frame.png"

# 7) 连续运行：默认只抓帧、求解并输出首轮计划，不发送输入
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi

# 7b) 连续运行：真正发送输入，直到胜利画面或明确停止（默认走批量，见阶段 5）
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute

# 7c) 可调反馈预算（用于实测超时停止路径）
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute `
    --budget 0.05 --interval 0.5 --max-actions 1

# 7d) 快配置：预设 + 单项覆盖（最终推荐值见“阶段 4/5”验收记录）
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute `
    --preset fast --hold 0.01 --after-settle 0.05 --interval 0.01 --budget 2.0

# 7g) 批量：批大小、批内按下间隔、退回单步
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute `
    --preset fast --batch-size 9 --batch-interval 0.01
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute --no-batch

# 7e) 逐步事件：只准备计划并暂停（不发送输入），事件写入 events.jsonl
python -m tametsi.live session --puzzle "...\2018_01_15_A.puz" --window Tametsi

# 7f) 逐步事件：准备计划 → 暂停 → 明确执行一次 → 收到确认（--confirm 会等回车）
python -m tametsi.live session --puzzle "...\2018_01_15_A.puz" --window Tametsi `
    --execute --confirm

# 8) 轨迹复核：逐步从保存的 Observation 重跑推理，并做离线回放对照
python -m tametsi.live audit --puzzle "...\2018_01_15_A.puz" `
    --trajectory "...\run_...\trajectory.json" -o audit.json
```

`analyze` 的退出码：`0` 正常（含 `needs-review`），`3` 需要重新校准或确认关卡（客户区尺寸/关卡不匹配、
轮廓与画面不对应、超过一半格子无法确认）。

`step` 的退出码：`0` 计划可用（或点击已确认），`3` 快照不可信/求解没有可用动作，`2` 预检失败、窗口变化、
反馈超时或读数不明（已保存前后帧）。

`run` 的退出码：`0` 已确认胜利或首轮预览可用，`3` 待复核/重校准/求解完成但未识别到胜利/动作未被证明，
`2` 预检失败、窗口变化、失焦、反馈超时、输入失败或观察矛盾。`audit` 的退出码：`0` 所有动作在点击前
均已证明，`1` 存在未证明动作（离线对照结果会一并打印）。

## 主线关卡布局（阶段 8）

额外关卡在游戏目录的 `puzzles/*.puz` 里，主线关卡没有 `.puz`：布局写死在 `tametsi.exe` 归档内的
`puzzle/PuzzlePresets.class`（`loadPuzzle1..N`），归档里也没有任何 `.puz`。`presets.py` 读取
一份**本地只读导出**，转成和 `.puz` 完全相同的 `pos_det.Puzzle`，之后的标定、识别、求解、
`BoardTopology` 与界面全部复用同一条链路。

导出（一次性，写工作区不写游戏目录）：

```powershell
# 游戏自带 JDK 编译并运行只读反射导出（.local-data/javaprobe/DumpPuzzles.java）
$jar = "F:\game\steam\steamapps\common\Tametsi\tametsi.exe"
$javac = "F:\game\steam\steamapps\common\Tametsi\jre\bin\javac.exe"
$java  = "F:\game\steam\steamapps\common\Tametsi\jre\bin\java.exe"
& $javac -encoding UTF-8 -cp $jar -d tametsi/live/.local-data/javaprobe/out `
    tametsi/live/.local-data/javaprobe/DumpPuzzles.java
& $java "-Dfile.encoding=UTF-8" -cp "$jar;tametsi/live/.local-data/javaprobe/out" `
    DumpPuzzles tametsi/live/.local-data/mainline_presets.json
```

导出脚本只用反射调用 `loadPuzzle(int, Puzzle)` 并读公开字段；预设代码会用到
`game.Game.mh` / `Game.w` / `Game.h` 等静态对象，脚本补了最小可用的占位（`MouseHandler(null)`、
1024×768）后再构造。`Node.poly` 是**以格子中心为原点**的局部多边形，棋盘坐标要加上 `Node.pos`。

用法：任何 `--puzzle` 参数都接受 `preset:<序号|标题>`，也可以直接写序号或标题：

```powershell
python -m tametsi.live.presets --list
python -m tametsi.live.presets --preset "20: Comb" --dump out/comb_layout.json
python -m tametsi.live analyze --puzzle "preset:20" --frame window
python -m tametsi.live step --puzzle "preset:20" --window Tametsi --execute
python -m tametsi.live run  --puzzle "preset:20" --window Tametsi --execute --preset fast
```

约定：

- 关卡 ID 是 `MAIN<序号>`（如 `MAIN020`），标题保留游戏原文；标定与计数缓存按这个 ID 分文件。
- 转换默认**丢弃雷位**（`hasMine`），实机求解只拿到玩家可见信息；只有 `--include-answers`
  （或 `learn --answers`）才把雷位写进布局，用于给字符模板贴标签与离线对照，缓存文件也是分开的。
- 颜色组来自 `puzzle.Hint`（覆盖格 + 颜色），线索线来自 `puzzle.ColumnHint`（覆盖格、文字位置、
  旋转、`bent`）；`textLocation` 缺失时退回覆盖格质心。
- 本地缓存：`.local-data/layouts/main_<序号>.json`（实机用）与 `main_<序号>_answers.json`
  （仅离线贴标签），都不入库。缓存格式版本 `2` 起 `clue_lines` 带上公开雷数
  `public_mines` / `public_source`（见下节）；读到版本 1 或损坏的旧缓存会按当前预设重建并覆盖。
- 预设里的 `columnHints[].numMines` 是玩家可见的**公开边缘线索**（绝对雷数），转换时保留成
  `ClueLine.public_mines`（`0` 是合法读数，只有字段缺失才是 `None`）。值必须是
  `0..覆盖格去重数` 的整数、覆盖格必须都在本关，否则按缺失处理并把原因写进 `Puzzle.warnings`。
  额外关的 `.puz` 没有这个字段，继续靠画面识别。

## 坐标约定


三套坐标显式分开，阶段 1 只用前两套：

| 名称 | 含义 | 用途 |
| --- | --- | --- |
| 源坐标 | `.puz` 的 `POS` + `POINTS`，未缩放 | 几何、邻接、线索锚点 |
| 客户区像素 | 截图内坐标，左上角为 (0, 0) | 识别与叠加图 |
| 屏幕像素 | 客户区原点 + 客户区像素 | 阶段 2 发点击时使用 |

阶段 13 起“客户区像素”实际上就是**画布坐标**：游戏画布固定 1024×768 且锚定客户区左上角，
抓帧只取画布子矩形，屏幕像素 = **画布原点** + 画布坐标。窗口放大/移动不改变画布内坐标，
只有客户区小于画布（裁切）或画布越屏（补黑）时停下。

变换只有一个统一缩放加平移（游戏不旋转棋盘）：

```
px = offset_x + scale * sx
py = offset_y + scale * sy
```

标定文件记录 `scale`、`offset`、`client_size`、`puzzle_id`、`theme`、`label_height`、拟合用到的点
（`seed_pairs`）、颜色计数读取框（`count_anchors`）与核对结果。窗口尺寸变化或换关后必须重新标定；
`analyze` 发现尺寸不符会直接要求重校准。默认路径是
`tametsi/live/.local-data/calibration/<关卡 ID>_<宽>x<高>.json`。

## 识别口径

| 画面 | 状态 | 输出 |
| --- | --- | --- |
| 未翻格（含颜色组提示格） | `unopened` | 不进入 `open_clues` |
| 已翻开有数字 | `opened` | `value = 数字` |
| 已翻开且空白（邻雷 0） | `opened` | `value = 0`，`text = ""` |
| 已翻开的 `SECRET` 问号 | `opened` | `text = "?"`，`open_clues[id] = None` |
| 普通旗 | `flagged` | 只是画面状态；只有“求解器证明 + 画面确认”的旗才进 `confirmed_mines` |
| 未翻开且被标问号（描边变亮白） | `question` | 不进入 `open_clues` |
| 填充色/数字无法确认 | `unreadable` | 进入 `review`，不写入 `Observation` |

- 格内区域按标定后的多边形内缩后取样；`HAS_MINE` 不参与识别。
- 线索线数值按 `TEXT_LOCATION` 投影到像素后读取；颜色计数用标定的读取框。
- `Observation.open_clues` 只含**通过复核**的已翻开格；`clue_counts` 是换算后的绝对雷数。

### 旋转/弯折线索（阶段 12）

`pos_det` 的线索线带 `text_location`、`text_rotation`、`text_size_factor`。`bent`（或旋转角
非零）的线索走独立读取路径 `clue_glyph_groups()`：

1. 以 `text_location` 为锚点、`label_height × text_size_factor` 为字高，裁出 `±1.6×字高` 的方块；
2. 取暖色（黄色系）掩膜，排除灰面、紫面、棋盘轮廓与白色描边；
3. 按 `-text_rotation` **把整块文字转回水平**，再按 x 排序得到阅读顺序；
4. 逐字符归一化匹配，记录每个字符的候选值/分数、被扣下的连通域及原因、读取框与旋转角。

掩膜先按严格色相比（`(r-b)/max ≥ 0.45`、`(g-b)/max ≥ 0.38`）取；悬停线索覆盖格时游戏会把格子
涂成低饱和土黄（实测 `(161,153,107)`，色相比 0.33/0.29），严格掩膜不会把它并进文字。严格读数
低于 `LOW_CONFIDENCE_TEXT`（0.90）时再用宽松阈值重试一次，专门照顾被亮背景混淡的**暗化线索**，
两次结果都以 `mask`、`candidates`、`rejected` 留在读数里。`clue_lines` 的 JSON 因此多了
`rotation_deg`、`box`、`candidates`、`rejected`、`mask` 字段。

- Menger Sponge 的 12 条弯折线索覆盖 0°（`line:0-3`）、+30°（`line:4-7`）、−30°（`line:8-11`），
  单字与两位数（`line:3=10`、`line:6=12`）都按同一路径读取。
- 读数被读取框裁切、只剩半截字形、或字符被全部扣下时，返回 `value=None` 并带原因，进入
  `review`，帧状态变 `needs-review`，`step` 只预览、`run` 停止。
- `learn` 的线索训练复用同一套提取（旋转线索先校正朝向），按覆盖格雷数逐字符贴标签。

### 公开边缘线索与旋转兜底（阶段 16）

主线和额外关都优先使用公开雷数，保留画面 OCR 候选，冲突时暂停。额外关的
`.puz` 仅保存每条黄色线索的覆盖范围。目录与直接路径加载时均按游戏
`Puzzle.setHintMineCounts` 的规则，对该范围内去重后的格子汇总 `HAS_MINE`，
仅将线索总数作为求解约束。缺少雷位数据或引用不完整时仍使用 OCR。

1. 常规 `_read_clue`（必要时含旋转路径）先照常读；读到后与公开值**换算到同一口径**再比较：
   画面值是剩余雷数，`column countdown=true` 时先加回该线索覆盖范围内的可见旗数（`_line_absolute`）。
2. 画面值置信度 ≥ 0.90 且与公开值不一致 → 该条标 `conflict=true`、写进 `review` 与 `excluded`，
   诊断同时给出「画面读数 / 绝对 / 置信度」和「公开值」，整帧 `needs-review`，`run` 零派发。
3. 画面读不出来或低置信 → 采用公开值，`source="file"`，`note` 记下画面候选与公开值来源。
   文件值已经是绝对雷数，不再按旗数加一遍，也不会再规划一次插旗。
4. 公开值缺省且常规读法失败时，`_probe_clue` 围绕布局给出的角度（±4°）、字高
   （±8%）与锚点（±0.12 格）做 8 个变体试探，仍走 `clue_glyph_groups`；同一值至少 2 票且无
   同票者才采用，低置信/分歧/截断照旧进待复核。实测把 UFO 的锚点整体偏移 2.4px 后，
   4 条线索由试探恢复成正确值。
5. `ClueReading` 新增 `source`（`hud` / `file` / `cache`）、`public_value`、`flags_in_scope`、
   `conflict`；`stats` 新增 `clue_public`、`clue_probed`、`clue_conflict`。叠加图对非 `hud`
   来源画成 `7[file]`，冲突项标红加 `*`。
6. **身份核对只采信画面**：`identity._observed_values` 跳过 `source != "hud"` 的线索，
   文件值与缓存值不参与关卡身份判定。计数缓存也只写入 `source == "hud"` 的高置信值。

### 计数语义（阶段 2 修正）

画面上的总数与颜色组计数是**剩余雷数**：``界面读数 = 绝对雷数 − 该线索覆盖范围内画面上的旗数``。
实测问号不减少计数。因此识别层按

```
绝对 = 界面读数 + |覆盖范围 ∩ 画面上已插旗的格子|
```

换算，覆盖范围取自 `topology_from_puzzle()` 的 `color:<索引>` / `total`。诊断字段仍保留
`hud_value` 原始读数、`flags_in_scope` 与 `source`（`hud` / `hud+flags`）。

同一关、同一客户区尺寸下，**没有旗且整帧可信**的画面会把读数写进
`tametsi/live/.local-data/counts/<关卡 ID>_<宽>x<高>.json`（干净开局缓存）。有旗时换算结果会与
缓存交叉核对，不一致就把该计数标为 `trusted=false`、扣下并进入待复核。缓存与画面确实不一致时，
删掉这个文件让它重新学习。

### 关卡常量缓存（阶段 8）

同一关同一客户区尺寸下，总数、颜色组总数与每条线索线的数值都是**关卡常量**，不随旗或翻开变化。
`counts/<关卡 ID>_<宽>x<高>.json` 除干净开局的计数外，还记录整帧可信帧上确认过的 `line:<索引>`：

- 连续通关时 HUD 总数会经过 40–49 这类两位数，两个数字笔画相连成一个连通域，字形匹配只能给
  低置信分数。此时直接用缓存里的绝对总数，原始读数留在 `hud_value` 与 `note`，`source` 写作
  `cache`；单格/单行颜色计数仍按「HUD 读数 + 覆盖范围旗数」换算。
- 线索线被游戏判为满足后会变暗，同一字符的匹配分数会掉到 0.90 以下。命中阈值的线值本来就已经
  在可信帧上入过缓存，于是低置信或读不出来时沿用缓存值，并注明「沿用本关已确认的数值」。
  有公开值的关卡（`public_mines` 非空）不写也不查 `line:i` 缓存，直接用公开值，避免重复加旗。
- 缓存是本地文件（git 忽略），换关、换主题或换分辨率时按关卡 ID + 客户区尺寸自然分文件；怀疑
  读数不对时删掉对应文件即可重新学习。

轮廓核对（`border_fraction`）只看**真正未翻开**的格子：翻开的格子没有描边，插旗格还会被旗面
遮住边缘；连续通关到后段时两类格占多数，此前会把「低边界占比」误判成需要重新标定。

### 待复核与扣下读数

- 待复核项写在 `review`，扣下项写在 `excluded`；两者都会在叠加图上用红色与 `*` 标出。
- 只有通过复核的读数进入 `Observation`。字符置信度低于 `0.85`（`LOW_CONFIDENCE_TILE`）、
  线索与计数置信度低于 `0.90`（`LOW_CONFIDENCE_TEXT`）的读数留在诊断字段，求解器看不到。
- **计数例外**：若计数已经用「干净开局缓存 + 覆盖范围旗数」换算出绝对值且核对一致（`trusted=true`、
  `source="hud+flags"`），HUD 字形置信度偏低只影响界面文本，不影响求解器使用的绝对值，阶段 3 起不再
  因此把整帧判成待复核；低置信仍保留在 JSON 里。没有缓存时仍按低置信扣下。
- 线索线被游戏判为满足后会**变暗**，同一字符的模板匹配分数会下降（实测暗色 `5` 0.88、暗色 `3` 0.83）。
  用该帧跑一次 `learn` 会把暗色字形加进模板库；阶段 3 的验收关卡已补齐到 16 个模板。
- 只要存在待复核或扣下项，帧状态就是 `needs-review`；`step` 在这种帧上只预览、不执行，`run` 则停止。

## 字符模板

模板是从真实画面裁出的文字掩膜（归一化到 24×32），存在
`tametsi/live/.local-data/glyphs/`（git 忽略，不随仓库分发）。

- `learn` 用 `.puz` 的雷位给真实样本贴标签：格内数字用邻雷数，`SECRET` 用 `?`，
  线索用覆盖格雷数，颜色计数用 `--expect-count` 显式给出的期望值。
- 同一字符可有多个模板（在线聚类，NCC ≥ 0.97 才合并，最多 12 个），用于兼容不同字号与
  画法（格内白字 / 外围线索黄字 / 旋转校正后的弯折线索 / 暗化线索）。满载时淘汰样本数最少
  的模板，而不是按插入顺序挤掉最早的（阶段 12 修正）。
- 模板缺失或匹配置信度低时输出 `unreadable` 或“置信度偏低”的待复核项，而不是猜测。

## 标定核对

| 指标 | 含义 |
| --- | --- |
| `residual_mean_px` / `residual_max_px` | 投影中心与**独立检测**到的格子中心（连通域包围盒中心）的残差 |
| `within_tolerance` | 残差在阈值内的格子数 |
| `holdout_max_px` | 手工标定的留一交叉验证误差（用其余点拟合、预测被留下的点） |
| `interior_fill_mean` / `tiles_below_fill` | 投影多边形内部“仍是格子填充而不是背景”的占比 |
| `centers_inside_polygon` | 投影中心落在自己多边形内的格子数（应为全部） |
| `tiles_outside_count` | 投影越出客户区的格子数 |

识别阶段还会核对：`border_fraction`（多边形边缘与填充色的差异比例，衡量轮廓是否贴合画面边界）与
`background_fraction`（内部背景占比）。**已翻开的格子本来就没有描边，不参与轮廓核对**；只检查未翻/旗/
问号格（`border_checked`）。低边界占比超过检查集的三成、或内部背景命中超过两成时判为 `recalibrate`。
连续通关时已翻格会超过三成，阶段 3 修正了此前把已翻格算进分母导致的误报。

## 单步执行（阶段 2）

`step` 每次调用只做一个动作：

1. 抓一帧 → 识别 → 只有 `status == "ok"`（可信快照）才继续，否则停下并保存前后帧（退出码 3）。
2. `solve_round()` 求本轮动作；先吸收「求解器证明是雷、画面上已插旗」的格子进 `confirmed_mines`
   再重解，避免对同一格重复插旗。同类动作优先翻格，没有可翻的才插旗。
3. 预检：HWND、PID、前台窗口、画布可见性（客户区 ≥ 画布、画布在屏幕内）、标定关卡、目标格当前状态
   （翻格要求未翻/问号）、点击点落在画布内且反投影回目标多边形内部、屏幕坐标按**当前画布原点**重算。
   任何一项失败都停下，不发点击；窗口只是移动时把重算结果写进 `canvas_moved` 检查项。
4. 按下前（`send_click` 的 `guard`，阶段 14）：再核一次前台、画布可见性与落点接收窗口，并把旧屏幕点
   反算回画布坐标与计划目标比对；预检后又移动/缩放/失焦就作废这次点击（`window-changed` / `lost-focus`）。
4. `--execute` 时发一次左键（翻格）或右键（插旗）；右键是切换动作，预检只允许在未翻/问号格上执行。
5. 轮询目标格（默认间隔 0.15s、预算 5s），要求预期状态**连续两次**出现。超时后先重读一次状态
   （可能是反馈来得晚），仍不符就停下；画面与点击前完全相同会写进停止原因。
6. 整帧重识别，核对目标格；翻格要读到实际数字、`?` 或空白零雷（`0`），插旗要确认旗。读数不明就停下。
7. 用新快照更新 `Observation`（插旗成功且求解器已证明的格子加入 `confirmed_mines`），再跑一轮求解，
   只输出下一轮计划。

停止原因代码：`window` / `untrusted-snapshot` / `solver` / `preflight` / `input` / `window-changed` /
`lost-focus` / `timeout` / `unclear-reading`。

输出目录（默认 `live/.local-data/output/<关卡 ID>/step_<时间>/`）：

```
before/frame.png, before/overlay.png, before/reading.json
after/frame.png,  after/overlay.png,  after/reading.json      # 只在点击后存在
step.json    # 计划、预检逐项结果、点击坐标、反馈、确认读数、新观察、下一轮计划、停止原因
```

## 连续通关与故障定位（阶段 3）

`run` 默认只做“开局抓帧 → 识别 → 求解 → 输出首轮计划”，不发送输入；加 `--execute` 才进入单步循环。
每一步的流程：

1. **观察**：抓最新客户区帧，整帧识别；只有 `status == "ok"` 才继续。求解时把跨轮累计的
   `confirmed_mines` 和「画面已插旗、求解器证明是雷」的格子并入，再跑 `solve_round()`。
2. **决策**：求解状态必须是 `progress` 且至少有一个画面允许的动作；优先翻格，没有可翻的才插旗。
3. **点击前复核**：再抓一张最新帧，**整帧重识别**（不是只看目标格），核对窗口身份、客户区尺寸/原点、
   前台窗口、标定关卡和完整观察。帧待复核 → 0 次点击；已确认读数被改写 → `inconsistent`；出现新增信息 →
   改用最新观察重新求解，本轮不点。
4. **动作适用性**：用最新求解结果确认请求的动作仍在候选里，再生成点击点、反投影回目标多边形、逐项预检。
5. **点击与反馈**：左键翻格 / 右键插旗；鼠标只在这里移动到目标格，点击后**留在该格**（阶段 4 删除了
   开局移位和点击后移开）。悬停高亮由识别层直接读取：读取框会丢弃几乎与框同高的高亮描边连通域，
   避免把格子白边当成线索字符。轮询目标格，要求预期状态连续两次稳定出现；超时先重读一次（插旗是切换动作）。
6. **点击后整帧**：先检测胜利画面，再看整帧可信度。翻格/插旗动画期允许最多 3 次短暂重试；目标格已确认、
   整帧仍待复核时记录已发生的动作、保存现场并暂停（`after-review`）。只有可信新快照才更新到下一轮；
   用 `solver.replay.confirmed_changes()` 的同一套语义核对新增翻格/确认雷没有丢历史。
7. **完成**：求解器 `complete` 后等待并检测胜利画面；只有 `victory.confirmed` 才报告 `complete`。

用户负责让 Tametsi 保持前台。抓帧、反馈轮询或确认时发现失焦，运行器先发出 `pause` 事件（`code=lost-focus`），
再等待用户把窗口切回前台（`--wait-focus`，默认 60s）；恢复后用最新帧重新核对再继续，期间不发送输入；
等待超时才以 `lost-focus` 停止。窗口移动、尺寸变化或进程变化仍然直接停止。

### 停止状态

| 代码 | 含义 |
| --- | --- |
| `complete` | 已识别到胜利画面，确认通关 |
| `preview` | 预览模式输出了首轮计划，未发送输入 |
| `needs-review` / `recalibrate` / `untrusted-snapshot` | 整帧/开局帧不可信，未执行动作 |
| `verify-untrusted` | 点击前最新整帧待复核，0 次点击 |
| `after-review` | 点击已执行且目标格已确认，但点击后整帧待复核，暂停 |
| `unclear-reading` | 点击后目标格读数与预期不符 |
| `inconsistent` | 新观察改写/丢失了已确认的翻格或线索计数 |
| `observation-changed` | 点击前发现新增观察，已切换快照重新求解（不算一次动作） |
| `observation-unstable` | 连续多次在点击前发现观察变化 |
| `solver-<status>` / `no-action` | 求解停滞/矛盾/超时，或候选动作都已被画面满足 |
| `action-unproven` | 最新观察重解后不再包含请求的动作 |
| `stale-plan` / `no-plan` | 逐步接口收到不匹配或尚未准备的动作 ID（不发送输入） |
| `preflight` / `input` | 预检失败 / 鼠标注入失败 |
| `window-changed` | 窗口消失、进程或客户区变化、窗口移动 |
| `lost-focus` | 失焦暂停后等待用户切回前台超时；暂停期间不追加输入 |
| `timeout` / `no-feedback` | 反馈轮询超时或未收到反馈 |
| `budget` / `error` | 达到动作上限 / 未预期异常 |

### 胜利画面

从游戏可执行文件的绘制逻辑实测得到：局中背景是 `BGCOLOR=(20,0,35)`；进入 `State.WON_GAME` 后
`Drawer.fillBG()` 改用 `WIN_BG=(230,240,255)` 填充整个客户区，并在右侧中部画一个半透明三角按钮。
`victory.py` 阶段 4 起要求**两类证据同时成立**：

1. **背景**：至少 3 个角接近 `WIN_BG`（占比 ≥ 0.5）且外圈边框带占比 ≥ 0.35；
2. **界面**：右侧中部三角按钮区域（按窗口比例取 x 0.90–0.985、y 0.44–0.56）蓝色像素占比 ≥ 0.04。

另外，整屏几乎全是 `WIN_BG`（≥ 0.995、没有按钮）的纯色画面一律拒绝。普通棋盘背景是 `NORMAL_BG`，
两项都不达标；右侧被其他窗口遮挡时按钮占比变成 0，同样拒绝。验收帧的实测值：3/4 个角
（0.81/0.90/1.00，左上角有标题文字 0.20）、外圈 0.95、按钮占比 0.13。

### 轨迹与耗时

默认输出到 `live/.local-data/output/<关卡 ID>/run_<时间>/`：

```
opening/{frame.png, overlay.png, reading.json}
steps/step_NNN/before/{frame.png, overlay.png, reading.json}   # 点击前最新整帧
steps/step_NNN/after/{frame.png, overlay.png, reading.json}    # 点击后整帧/胜利帧
victory/{frame.png, victory.json}                              # 确认胜利时
stop.json                                                      # 非 complete/preview 的停止现场
events.jsonl                                                   # 逐步事件（plan/confirm/pause/end）
trajectory.json                                                # 完整轨迹（含 timing/events/pauses）
```

`trajectory.json` 每步包含：`observation_before`（点击前交给求解器的完整 `Observation`）、
`round`（求解状态、说明、候选动作）、`action`（求解器给出的动作）、`click`（格 ID、按钮、客户区/屏幕/
源坐标）、`confirmed`（点击后确认读数）、`new_clues`（新增翻格与确认雷）、`verification`（点击前整帧状态、
观察差异、是否重新求解）、`checks`（预检逐项）、`timings`（捕获/识别/求解/确认，以及反馈轮询内部的
抓帧/单格识别/等待分项）、`snapshot_status_after`、`victory`、`stop`。顶层 `totals` 分项统计捕获、识别、
求解、确认耗时与总耗时，并给出确认延迟的 `confirm_median_s` / `confirm_p95_s` / `confirm_max_s` 与暂停次数。
胜利画面会改掉整屏背景，最后一帧可能整帧不可信；此时仍记录 `confirmed`（目标格读数）与 `victory`，
但 `new_clues` 允许为空，不伪造新增观察。`timing` 记录本次使用的全部等待参数。

`audit` 从 `observation_before` 逐步重建 `Observation` 并重跑 `solve_round()`，检查记录的动作是否在候选里，
并核对重解出的候选集与轨迹里 `round.actions` 是否一致；同时用 `OfflineBoard` + `run_replay()`
从 `.puz` 答案独立跑一遍，给出离线轮数与完成状态（轮数/顺序允许不同）。

## 公开接口

```python
from tametsi.live import (
    find_window, capture_client, load_frame,      # 画面
    calibrate_auto, calibrate_from_pairs,        # 标定
    load_calibration, save_calibration,
    analyze, write_report,                       # 识别 + 输出
    GlyphStore, learn_glyphs,                    # 模板
    plan_step, execute_step, write_step_report,  # 单步（execute=True 才点击）
    StepController, TimingConfig,                # 逐步事件（计划/确认/暂停/终局）
    LiveBackend, run_continuous, audit_trajectory,  # 连续运行（execute=True 才输入）
    detect_victory,                               # 胜利画面识别
)

puzzle = load_puzzle(r"...\2018_01_15_A.puz")
info = find_window(title="Tametsi")
frame = capture_client(info)                      # (H, W, 3) uint8 RGB
calibration = calibrate_auto(puzzle, frame)       # 或 calibrate_from_pairs(puzzle, frame, pairs)
result = analyze(puzzle, frame, info=info, calibration=calibration)

result.calibration.scale, result.calibration.offset
result.recognition.tiles["0"].state, result.recognition.tiles["0"].value
result.recognition.observation                    # solver.Observation（绝对雷数）
result.recognition.trusted                        # 是否全部读数通过复核
write_report(result, "out/dir")                   # frame.png / overlay.png / reading.json

plan = plan_step(puzzle, result, info=info)       # 只读：动作 + 点击点 + 候选
report = execute_step(puzzle, info=info, calibration=result.calibration, execute=False)
report = execute_step(puzzle, info=info, calibration=result.calibration, execute=True)  # 一次点击

backend = LiveBackend(puzzle, info, calibration)  # 可传 timings=TimingConfig.fast()
preview = run_continuous(puzzle, backend, execute=False)   # 预览首轮计划
report = run_continuous(puzzle, backend, execute=True)     # 连续点击到胜利/停止
audit = audit_trajectory(report.to_json(), puzzle)         # 轨迹证明复核 + 离线对照

# 逐步事件：同一控制器供 CLI、GUI 与回放使用
controller = StepController(puzzle, backend, execute=True)
controller.subscribe(lambda event: print(event["type"], event.get("action_id")))
plan_event = controller.prepare()                 # 返回 plan 事件并暂停，未发送输入
confirm_event = controller.execute(plan_event["action_id"])  # 明确执行一次
controller.to_json()["events"]                    # 可序列化的 plan/confirm/pause/end
```

## `reading.json` 结构

```
version, generated_at, status, trusted
frame      : source, width, height, background
window     : hwnd / pid / title / client_size / client_origin（现场抓取时）
puzzle     : path, id, title, tiles, clue_lines, color_groups
theme      : 判据阈值
calibration: scale, offset, method, label_height, seed_pairs, count_anchors, validation
tiles      : 按格子 ID → {state, value, text?, confidence, fill?, note?}
flags      : 画面上已插旗的格子 ID
clue_lines : line:<索引> → {value, text?, pixel, confidence, note?}
clue_counts: <键> → {hud_value, value, flags_in_scope, source, trusted, text?, box, confidence, note?}
review     : [{kind, id, reason}]（待复核）
excluded   : [{kind, id, reason}]（扣下、没写进 Observation 的读数）
observation: {open_clues, clue_counts, confirmed_mines}
summary    : 状态计数、线索/计数读取数、observation_tiles、excluded、border_mean 等
```

`compare` 比较 `tiles` / `clue_lines` / `clue_counts` / `observation` / `excluded` 与标定关键字段，
同一张 PNG 重跑结果为空差异。

## 验收记录

本机：Windows 11，Tametsi 窗口模式，`column countdown=false`、`revealed tile countdown=false`，
客户区 1024×768（窗口原点是屏幕坐标，窗口移动不影响按客户区像素定义的标定），默认深色主题。

| 关卡 | 帧 | 关卡 ID | 识别结果 |
| --- | --- | --- | --- |
| Combination Lock IV | 开局 | `X555CL4` | 81 格全部未翻；18/18 条线索（5 1 1 5 4 1 3 5 4 5 5 3 0 4 4 4 5 3）；总数 31 |
| Combination Lock IV | 人工翻格后 | `X555CL4` | 已翻 9：`0=1, 2=?, 22=5, 67=3, 68=2, 69=3, 76=1, 77=0, 78=2`；旗 1（8 号）；问号 1（14 号）；总数 30 |
| Girih I（异形） | 开局 | `X501GIRIH1` | 已翻 11（开局提示）：`0=3, 1=1, 3=3, 7=1, 16=1, 21=3, 106=1, 108=2, 112=2, 121=?, 126=1`；计数 38 / 12 / 17 |
| Girih I（异形） | 人工翻格后 | `X501GIRIH1` | 已翻 22（新增 `4=1, 5=0, 25=1, 29=3, 45=2, 47=1, 48=0, 49=0, 109=1, 110=0, 134=2`）；旗 1（2 号）；计数 37 / 12 / 16 |

阶段 2 回归（同一批四张真机 PNG，界面读数 → 求解器输入）：

| 关卡 | 帧 | 计数（界面 → 绝对） | 帧状态 |
| --- | --- | --- | --- |
| `X555CL4` | 开局 | `total 31 → 31` | `ok` |
| `X555CL4` | 插旗后 | `total 30 → 31`（旗 1） | `ok` |
| `X501GIRIH1` | 开局 | `38/12/17 → 38/12/17` | `ok` |
| `X501GIRIH1` | 插旗后 | `total 37 → 38`、`color:1 16 → 17`、`color:0 12 → 12` | `ok` |

标定与核对：

| 关卡 | 方式 | scale | offset | 核对 |
| --- | --- | --- | --- | --- |
| Combination Lock IV | `auto-fill-components`（82 个连通域：81 格 + 1 个角装饰） | 0.903119 | 49.072, 49.079 | 残差均值 0.232 px、最大 0.691 px、≤2 px 81/81、格内填充 1.000、越界 0 |
| Girih I | `auto-revealed-seeds`（11 个已翻开深色格 ↔ `.puz` 的 11 个 `REVEALED`） | 0.783072 | 10.289, 101.685 | 格内填充 1.000（131/131）、越界 0、轮廓 ok |

手工标定通道用同一张画面单独验证：5 个点（0/4/40/76/80）拟合得
`scale=0.903123, offset=(49.071, 49.081)`，与自动结果相差 < 1e-5；留一误差 0.0 px。
把其中一个点故意偏 3 px 后，留一误差升到 5.5 px、`holdout_over_tolerance=true`，核对能报出来。

一致性：

- 同一张 PNG 重跑 `analyze` 后 `compare` 报告“读数一致”（两张关卡各验一次）。
- 两帧对照：线索与颜色计数按“雷数 − 旗数”变化；新增翻格全部绑定到正确 ID，读数与画面一致。
- 用离线答案逐项核对（只用于验收，不在识别路径内）：4 帧共 42 个已翻格、18 条线索、8 个计数，
  0 处不符。
- 失配画面：把 Girih I 的画面套上 Combination Lock IV 的标定 → `status=recalibrate`、退出码 3、
  53 个格子报告“投影大部分落在背景上”，读数不被直接采信。
- 截断画面（700×500）→ 退出码 3，提示“已有标定 1024x768 与当前画面 700x500 不一致”。

### 阶段 2 · 单步执行

实机环境：Girih I（`X501GIRIH1`，131 格异形拼贴），窗口 `hwnd=657664 pid=36500`，
客户区 1024×768，窗口原点在测试期间变动过（1514,524 → 1528,613），标定按客户区像素定义不受影响。

| 动作 | 命令 | 目标格 | 结果 |
| --- | --- | --- | --- |
| 插旗 | `step --puzzle ...2018_01_30_A.puz --window Tametsi --execute` | `46`（右键，屏幕 1987,1158） | 轮询 2 次（0.41s）确认 `flagged`；`confirmed_mines` 增加 `46`；读数 37→38、16→17 仍一致 |
| 翻格 | 同上（下一轮） | `6`（左键，屏幕 2228,1017） | 轮询 2 次（0.45s）确认 `opened value=0`；自动展开 `8=?`、`193=2`；已翻 23→26 |

- 插旗前 `total` 界面 37 / 绝对 38，`color:1` 界面 16 / 绝对 17；插旗后 `total` 界面 36 / 绝对 38，
  `color:1` 界面 15 / 绝对 17（两把旗都在 `color:1` 覆盖范围内）。
- 翻格后下一轮求解：`progress`，`flag 192`、`flag 194`（快照 `ok`）。
- 预检逐项均为 `ok`：HWND/PID/客户区尺寸与原点/前台窗口/标定关卡/目标格状态/点击点反投影。

停止记录（都保存了前后帧与 `step.json`）：

| 场景 | 结果 |
| --- | --- |
| 用 Combination Lock IV 的 `.puz` 对 Girih I 的画面执行 `step --execute` | `stop=untrusted-snapshot`，帧状态 `recalibrate`，退出码 3，未发点击 |
| 移走 `?` 模板后用 Girih I 开局帧预览 | `stop=untrusted-snapshot`，帧状态 `needs-review`，扣下 `121='7'`，退出码 3 |
| 第一次插旗尝试时屏幕上有其他光标输入 | `stop=input`，光标落点与目标相差超过 2px、按下前复核失败，未发点击；改成重试定位后通过 |

按题意复现低置信问题：把 `.local-data/glyphs` 复制一份并删掉 `question_*.png` 及其 `templates.json`
条目后，

- Girih I 的 `121` 读成 `7`（置信度 0.69），Combination Lock IV 的 `2` 读成 `7`（置信度 0.72）；
- 两帧都是 `needs-review`，`excluded` 里各有一条，`observation.open_clues` 中没有这两个 `7`；
- 叠加图上对应格子标红并带 `*`。

仍待补验：窗口中途移动/被遮挡时的实测停止（阶段 3 只实测了反馈超时）、倒计数开启时的
计数归一化、全屏与其他主题。

产物目录（均已忽略）：

```
tametsi/live/.local-data/
  calibration/X555CL4_1024x768.json, X501GIRIH1_1024x768.json
  counts/X555CL4_1024x768.json, X501GIRIH1_1024x768.json   # 干净开局绝对计数
  glyphs/                        # 16 个模板（0-9、?，含多字号与暗色线索聚类）
  output/X555CL4/frame_a_opening|frame_a_analysis|frame_b_revealed|frame_b_analysis/
  output/X501GIRIH1/frame_a_opening|frame_a_analysis|frame_b_revealed|frame_b_analysis|frame_b_rerun/
  output/X501GIRIH1/step_live_flag|step_live_reveal/       # 单步前后帧 + step.json
  output/mismatch_step/                                    # 停止记录
  output/acceptance_stage3/cl4_clean_win7/                 # 81 步完整通关轨迹 + 胜利截图
  output/acceptance_stage3/cl4_timeout_stop/               # 反馈超时停止现场
  output/acceptance_stage3/step_preview|step_execute/      # 阶段 3 单步回归
```

### 阶段 3 · 连续通关

实机环境：Combination Lock IV（`X555CL4`，81 格），窗口 `hwnd=657664 pid=36500`，客户区 1024×768，
窗口原点 (1483,124)，默认主题。开局由游戏内 RESET / 重新进入关卡恢复到 0 翻 0 旗。

```powershell
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute `
    -o "tametsi/live/.local-data/output/acceptance_stage3/cl4_clean_win7"
```

| 项目 | 结果 |
| --- | --- |
| 结束状态 | `complete/complete`，胜利检测 `True`（3/4 角接近 `WIN_BG`，外圈 0.95，三角按钮 0.25） |
| 动作 | 81 个（50 次翻格、31 次插旗），没有未执行动作 |
| 轨迹复核 | `audit` 逐步重解，81/81 个动作在点击前已证明；离线 `run_replay` 13 轮 `complete` |
| 耗时 | 总 109.875s；捕获 34.89s、识别 23.479s、求解 0.691s、确认 33.733s（163 帧） |
| 现场 | `cl4_clean_win7/{trajectory.json,audit.json,victory/frame.png,steps/step_001..081}` |

故障停止（真实点击 + 反馈超时）：

```powershell
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute `
    --budget 0.05 --interval 0.5 --max-actions 1 `
    -o "tametsi/live/.local-data/output/acceptance_stage3/cl4_timeout_stop"
```

结果 `stop=timeout`，退出码 2；第 1 步点击已发出但未在预算内稳定确认，`steps/step_001/before|after`
保留点击前后帧，`stop.json` 记录停止原因。

模拟回归（`python -m unittest tametsi.live.test_run -v`，5 个用例）：

- 点击前最新帧缺提示区（目标格仍未翻）→ `needs-review`，**0 次点击**，轨迹只有一次未执行尝试。
- 点击后目标格已翻开、整帧待复核 → `after-review`，**只保留已执行的 1 次点击**，并记录 `opened` 确认。
- 适配器一次收到两个动作 → `partial-batch`，只执行第一个并如实记录未执行部分。
- 合成胜利帧（`WIN_BG` 全屏 + 深色棋盘）→ `detect_victory=True`；普通深色帧 → `False`。
- 轨迹审计对真动作判“已证明”、对伪造的 `flag b` 判“未证明”；离线对照 `complete`。

既有回归：四张真机 PNG 重跑 `analyze` 仍为 `ok`，`total` 31/31、Girih `total` 38、`color:1` 17；
`step` 预览与单步执行各重跑一次（格子 6，屏幕 2126,256）仍通过；离线 `test_solver` 8 个用例通过。

仍待补验：Girih I（异形）只做过离线完整对照，未做本阶段实机整局；窗口移位/遮挡的实测停止本阶段
只选了反馈超时；更长的连续运行（>81 动作）与不同主题/全屏。

### 阶段 4 · 前台输入提速与逐步事件

实机环境与阶段 3 相同（Combination Lock IV、客户区 1024×768），窗口原点在本次验收时是 (1529,610)；
每次运行开始都会重新读取并核对原点。开局由游戏内左下角鱼形按钮（客户区约 `(53,738)`）重置到 0 翻 0 旗。

**悬停读数**（光标停在目标格上，不移开）：

```powershell
# 光标停在未翻开格 0（同时高亮相关线索）
python tametsi/live/.local-data/hover_probe.py unopened_tile0 0
# 单击翻格后用同一光标位置再抓帧（step 点击后不再移开光标）
python -m tametsi.live step --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute
python tametsi/live/.local-data/hover_probe.py opened_tile6
# 右键插旗后停在旗上
python tametsi/live/.local-data/hover_probe.py flagged_tile8
```

| 画面 | 状态 | 线索 | 计数 | 结论 |
| --- | --- | --- | --- | --- |
| 光标停在未翻开格 0 | `ok`，待复核 0 | 18/18 | 31→31 | 悬停高亮不影响格子/线索读数（格子 0 会被读成 `question`，仍是可翻状态，不进入 Observation） |
| 光标停在刚翻开的格 6 | `ok`，待复核 0 | 18/18，与移开前一致 | 31→31 | 已翻格 + 悬停边框不影响数字与线索 |
| 光标停在插旗格 8 | `ok`，待复核 0 | 18/18 | 界面 30→绝对 31 | 旗标与悬停同时存在时计数换算正确 |

实测到一处真实回归：基准配置跑到第 10 步时，光标停在左上角格 0 上，游戏给格 0 画的白色高亮描边
进入了左侧线索标签 `line:1` 的读取框，被当成字符导致模板匹配失败（置信 0.322）→ `after-review` 暂停。
修复方式是在读取框里丢弃高度 ≥ 0.9×框高的连通域（高亮描边几乎与框同高，字符远低于此）；
同一张保存帧修复后重跑 `analyze` 为 `ok`，`line:1` 置信 0.993。之后两次快配置整局都没有再出现。

**提速对照**（同一关卡、同一机器，旧配置一次、快配置两次）：

| 配置 | 整关耗时 | 捕获 | 识别 | 求解 | 确认 | 确认中位数 | 确认 P95 | 动作 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 阶段 3 固定等待（`baseline`） | 107.875s | 34.689s | 23.618s | 0.697s | 33.483s | 0.407s | 0.437s | 81 | `complete`，胜利检测通过 |
| `fast` 第 1 局 | 54.313s | 10.168s | 21.702s | 0.689s | 10.842s | 0.125s | 0.172s | 81 | `complete`，胜利检测通过 |
| `fast` 第 2 局 | 54.469s | 10.101s | 21.610s | 0.691s | 11.027s | 0.125s | 0.187s | 81 | `complete`，胜利检测通过 |

阶段 3 的报告里“确认”只有总时长；阶段 4 把轮询内部的等待、抓帧、单格识别分开统计
（快配置一局约 1.7s / 6.4s / 2.7s），因此确认延迟中位数从 0.407s 降到 0.125s，主要是
`feedback_interval` 从 0.15s 降到 0.01s、`after_settle` 从 0.35s 降到 0.05s。识别仍是最大固定成本
（约 21.6s / 163 帧 ≈ 0.13s/帧），继续压缩等待不再明显缩短整关耗时。

推荐配置（`--preset fast`）：

```
initial_settle 0.05, locate_settle 0.005, hold 0.01,
after_settle 0.05, after_retry_settle 0.05, after_retry_delay 0.08, after_attempts 3,
feedback_interval 0.01, feedback_budget 2.0,
victory_settle 0.15, victory_interval 0.08, focus_wait 60.0, focus_poll 0.1
```

失效临界（真机实测）：

- `--hold 0 --locate-settle 0`：点击仍然生效（`mouse_event` 的按下/抬起同一 tick 也能被该窗口接收），
  2 步全部 `confirmed`；没有找到比 0 更低的失效点。
- `--after-settle 0 --retry-settle 0 --retry-delay 0`（保留 3 次重试）：3 步全部可信；
  `--after-attempts 1` 也仍能通过。原因是目标格反馈轮询本身就提供了约 0.03–0.05s 的延后，
  自动展开动画在这段时间内已经结束。**这块关卡上“点击后首次观察等待”不是瓶颈，可以设为 0**；
  但推荐配置仍保留 0.05s + 3 次重试，避免其他关卡或更慢机器上动画更长。
- `--budget 0.03 --interval 0.001`：反馈预算低于“一次抓帧 + 单格识别”（本机约 0.04s），
  第 1 步点击后必然 `timeout`。这是实测到的硬下界：轮询预算至少要覆盖约 2 次稳定读数
  （≥ 2 × 单轮抓帧+识别）。停止后不追加点击，见 `cl4_tiny_budget_stop2`。

两次快配置完整通关的轨迹都做了逐动作审计（`audit`）：81/81 个动作在点击前均已证明，
候选集与保存的 `Observation` 重解一致，离线 `run_replay` 13 轮 `complete`：

```powershell
python -m tametsi.live audit --puzzle "...\2018_01_15_A.puz" `
    --trajectory "tametsi/live/.local-data/output/acceptance_stage4/cl4_fast_win1/trajectory.json" `
    -o "tametsi/live/.local-data/output/acceptance_stage4/cl4_fast_win1/audit.json"
```

阶段 3 的旧轨迹（`version: 1`）仍可直接审计：对 `cl4_clean_win7/trajectory.json` 重跑
得到 81/81 已证明、离线 13 轮 `complete`（`acceptance_stage4/stage3_trajectory_audit.json`）。

**明确停止记录**：

| 场景 | 命令 | 结果 |
| --- | --- | --- |
| 失焦暂停后超时停止 | `run --preset fast --wait-focus 1.0 --focus-poll 0.1`，运行中把记事本切到前台 3s | 已完成 9 个动作；第 9 步点击后抓帧失焦 → `pause(lost-focus)` → 等 1.0s 未恢复 → `stop=lost-focus`，没有第 10 次点击，`events.jsonl`/`stop.json` 保留暂停事件 |
| 反馈预算过低（失效下界） | `run --preset fast --budget 0.03 --interval 0.001 --max-actions 1` | 点击 1 次后 `stop=timeout`，只保留这一次已执行动作，没有追加点击 |
| 动作上限 | `run --preset fast --max-actions 3` | `stop=budget`，3 个动作全部确认 |
| 阶段 3 反馈超时 | `--budget 0.05 --interval 0.5 --max-actions 1` | `stop=timeout`（阶段 3 记录仍有效） |

**逐步事件接口**（`session.py` 的 `StepController`，CLI / 后续 GUI / 回放共用同一执行链路）：

```powershell
# 只准备计划并暂停（不发送输入）
python -m tametsi.live session --puzzle "...\2018_01_15_A.puz" --window Tametsi `
    -o "...\acceptance_stage4\session_plan"

# 准备计划 → 暂停 → 明确执行一次 → 收到确认 → 返回下一轮计划（--confirm 会等回车）
python -m tametsi.live session --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute `
    -o "...\acceptance_stage4\session_execute"
```

`session_execute/events.jsonl` 的顺序是 `plan(act-0001) → confirm(act-0001) → plan(act-0002)`，
三个事件分别用 `snapshot_id=snap-0001/0002/0003` 关联各自的整帧；`confirm` 里记录点击坐标、
确认读数、`observation_after`、`new_clues` 与反馈分项耗时。事件字段：

| 事件 | 关键字段 |
| --- | --- |
| `plan` | `level_id`、`snapshot_id`、`action_id`、`action`、`plan`（客户区/屏幕/源坐标）、`round`、`observation`、`candidates`、`tiles.opened` / `tiles.candidates`、`clues`、`checks`、`screenshot`、`evidence`（阶段 5 占位） |
| `confirm` | 同一 `action_id`、新的 `snapshot_id`、`click`、`confirmed`、`observation_after`、`new_clues`、`auto_opened`、`verification`、`feedback`、`victory`、`timings` |
| `pause` | `code`（`lost-focus` / `needs-review` / `timeout` / `stale-plan` / `preview` …）、`detail`；已发出的点击会原样记录，不追加 |
| `end` | `status`（`board-complete` / `lost-focus` …）、`detail`、可选 `victory` |

模拟适配器回归（不需要打开游戏）：

```powershell
python -m unittest tametsi.live.test_run -v
```

覆盖：计划事件暂停时 0 次点击、错误 `action_id` 不点击、预览控制器不输入、失焦暂停后恢复且只点 1 次、
点击后待复核只保留已执行的 1 次点击、反馈超时/动作上限不追加点击、胜利帧必须同时有 `WIN_BG` 背景
与右侧三角按钮（纯 `WIN_BG`、普通棋盘、遮挡帧均拒绝）、旧轨迹审计。

验收产物（`tametsi/live/.local-data/output/acceptance_stage4/`）：

| 路径 | 内容 |
| --- | --- |
| `cl4_baseline_win2/` | 旧配置完整通关：`trajectory.json`、`events.jsonl`、`victory/frame.png`、81 组步骤帧 |
| `cl4_fast_win1/`、`cl4_fast_win2/` | 快配置两次完整通关 + `audit.json`（81/81 已证明） |
| `cl4_lost_focus_stop/` | 失焦暂停 → 超时停止现场（9 个动作、`lost-focus` 暂停、无追加点击） |
| `cl4_tiny_budget_stop2/` | 反馈预算 0.03s 的失效下界（1 次点击后 `timeout`） |
| `hover/` | 未翻格/已翻格/旗标悬停三组 `frame.png` + `reading.json` |
| `session_plan/`、`session_execute/` | 逐步事件演示的 `events.jsonl`、`session.json` |
| `stage3_trajectory_audit.json` | 阶段 3 旧轨迹在新代码下的审计结果 |

仍未实测：其他关卡上的悬停样式差异，以及把 `after_settle` 设为 0 在更慢机器/更长动画关卡上的表现。
PySide6 界面已在阶段 7 落地（见 [`gui/README.md`](../gui/README.md)），实机预览/单步/自动暂停恢复/胜利确认已实测。

### 阶段 5 · 同轮批量执行与点击间隔

**执行模型**（`LiveAdapter._apply_batch` + `StepController.execute_batch`）：

- 批次开始前只做一次完整验证：抓最新整帧、整帧识别、重解、`observation_delta` 对照上一轮观察，
  再对批内每个目标格做预检。验证通过后**冻结同一份证明快照**，批内不再重识别、不再重解。
- 批内每次发输入前只做轻量核对：前台窗口、窗口 pid/尺寸/原点、一次裸抓帧（不做整帧识别）
  与目标格单格读数。失焦、窗口变化、目标变成已翻/已有旗/不可读或按键注入失败时立即停止派发。
- 目标格已被同批前一次翻格自动带开 → 记为 `auto-opened` 并跳过；插旗目标已有旗 → 记为
  `already-flagged` 并跳过（右键是「旗 ⇄ 问号 ⇄ 无」切换，重复右键会抹掉已有的旗）。
- 批尾只抓一次整帧，从新观察逐动作判定 `confirmed` / `sent-unconfirmed`，自动展开的格子一起确认，
  然后用 `confirmed_changes(证明观察, 批尾观察, 已发送动作)` 更新观察与 `confirmed_mines`，
  下一轮再求解。批尾整帧待复核时保留全部已发送点击并暂停（`after-review`）。
- 批大小取 `min(timings.batch_size, 剩余动作预算, 本轮证明的候选数)`；`--batch-size 1` / `--no-batch`
  退回阶段 4 的一次一个动作，`step`、`session --execute` 仍只执行一个动作。

`TimingConfig` 新增两项：`batch_size`（baseline 1、fast 9）与 `batch_interval`（fast 0.01）。
按下时刻由 `send_click(on_press=...)` 在**实际发出按下事件处**取 `time.monotonic()`，单步与批量同来源。

**开局整列对照**（同一关、同一机器；干净开局一次证明第 7 列 `6,15,24,33,42,51,60,69,78` 共 9 格）：

```powershell
# 批量（推荐配置）
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute `
    --preset fast --max-actions 9 -o "...\acceptance_stage5\cl4_batch_col7_i10"
# 同口径单步基线
python -m tametsi.live run --puzzle "...\2018_01_15_A.puz" --window Tametsi --execute `
    --preset fast --no-batch --max-actions 9 -o "...\acceptance_stage5\cl4_single_col7"
```

| 配置 | 整列首击→末击 | 批内按下间隔 中位 / P95 | 批尾确认 | 整帧识别 | 求解 | 单格核对 | 整次运行 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 单步 `--no-batch` | **5.140s** | —（无批内间隔） | — | 19 | 19 | 0 | 6.203s | 9/9 确认，`stop=budget` |
| 批量 `--batch-interval 0` | 0.578s | 0.078 / 0.079s | 0.250s | 3 | 3 | 9 | 1.547s | 9/9 确认 |
| 批量 `0.005` | 0.531s | 0.063 / 0.078s | 0.250s | 3 | 3 | 9 | 1.516s | 9/9 确认 |
| 批量 `0.01`（推荐） | **0.531s** | **0.063 / 0.078s** | **0.234s** | 3 | 3 | 9 | 1.516s | 9/9 确认 |
| 批量 `0.02` | 0.531s | 0.063 / 0.078s | 0.250s | 3 | 3 | 9 | 1.531s | 9/9 确认 |

同一列从 5.140s 压到 0.531s（9.7 倍）。整帧识别与求解从 19/19 降到 3/3：开局 1 次、
批次验证 1 次、批尾 1 次，批内 9 次点击只花 9 次单格核对（约 0.02s/次），
`trajectory.json` 里没有任何批内整帧识别记录。0–20ms 四档在本机没有可分辨差异，
按下到按下的 0.063s 中位数主要由「裸抓帧 + 单格读数 + 按下」的固定成本决定，
所以推荐值保留 0.01s（与 0 和 0.005 同速，但给游戏的事件处理留一点余量）。

**两次整局通关**（推荐配置 `--preset fast` = `batch_size 9`、`batch_interval 0.01`）：

| 局 | 整关耗时 | 动作 | 批次 | 整帧识别 | 求解 | 批内间隔 中位 / P95 | 批尾确认 中位 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 第 1 局 | 14.843s | 80（49 翻格 + 31 插旗） | 13 | 29 | 28 | 0.063 / 0.078s | 0.250s | `complete`，胜利检测通过 |
| 第 2 局 | 14.453s | 80（49 翻格 + 31 插旗） | 13 | 29 | 28 | 0.063 / 0.078s | 0.250s | `complete`，胜利检测通过 |

对照阶段 4 的单步快配置（54.313s / 54.469s，81 个动作），整关约快 3.7 倍；
平均每个动作 0.18s（单步 0.67s）。80 次点击里有 79 次在批次内，只有 1 次退回单步
（该轮证明只剩 1 个动作）。每局 75 个动作在批尾被整帧确认；最后一批的 5 个动作只记
`sent`——批尾帧已经是胜利画面、棋盘被替换，胜利本身由胜利检测单独确认。

两次轨迹逐动作审计通过（`all_proven=true`：80/80 步、13 个批次均可从同一份证明快照复证），
离线 `run_replay` 13 轮 `complete`：

```powershell
python -m tametsi.live audit --puzzle "...\2018_01_15_A.puz" `
    --trajectory "...\acceptance_stage5\cl4_batch_win1\trajectory.json" `
    -o "...\acceptance_stage5\cl4_batch_win1\audit.json"
```

阶段 4 与阶段 3 的旧轨迹（`version: 1/2`，无 `batch_id`/`action_id`）仍可审计。

**批量插旗**：两局各有 5 个批次含插旗，例如 `batch-0003` 一次派发 4 次翻格 + 4 次插旗
（`11,30,31,35`），`batch-0012` 一次派发 1 次翻格 + 5 次插旗（`52,58,59,66,79`），
批尾全部 `confirmed`。模拟回归还覆盖「目标已有旗则不再右键」：预检读到 `flagged` 时记
`already-flagged` 并跳过，批尾从整帧确认该旗仍在。

**自动展开**：第 1 局 `batch-0011` 先点开零雷格 77，批尾整帧读到相邻的格 67 被连带翻开，
在 `batch_confirm.auto_opened=['67']` 里记录并从新观察进入下一轮；第 2 局同样出现。
如果某个目标在批内被前一次翻格带开，轻量核对读到 `opened` 会记 `auto-opened` 并跳过，
这条路径由 `test_auto_opened_target_is_skipped_without_click` 覆盖（同批第 2 个目标被带开时只点 1 次）。

**再次左击已翻格（实测）**：在已翻开的格 6 上间隔 0.196s 连点两次左键，
单格读数仍是 `opened`，已翻数、旗数、线索与颜色计数全部不变（`reclick_probe.py`），
即误点在已翻格上不会改变棋盘状态；批量仍优先用轻量核对跳过这类目标。

**停止与部分执行**（真实窗口）：

| 场景 | 命令 | 结果 |
| --- | --- | --- |
| 批中失焦 | `--preset fast --batch-interval 0.3 --max-actions 9 --wait-focus 0.5`，运行中把目标窗口隐藏 3s | 已发 3 次点击后，第 4/9 个动作前的轻量核对发现前台不是目标窗口 → 停止派发；`pause(lost-focus, recoverable=true)` 带 `sent=3 / unsent=6`，等 0.5s 未恢复 → `stop=lost-focus`，没有第 4 次点击（`cl4_batch_lostfocus`） |
| 部分执行（预算截断） | `--preset fast --max-actions 4` | 计划从 9 个动作裁到 4 个，一批发完 4 次点击并确认，`stop=budget`（`cl4_batch_budget4`） |
| 批尾未确认 | 反馈/前台被抢导致点击丢失 | 批尾整帧只确认能读到的动作，缺失的记 `sent-unconfirmed` 并以 `stop=batch-unconfirmed` 暂停，不追加点击 |

单步语义保持不变：`step`、`session --execute` 一次只执行一个动作，`run --no-batch` 同在阶段 4。

**事件与轨迹字段**（`version: 3`）：

| 位置 | 新增字段 |
| --- | --- |
| `plan` 事件 | `batch`（`batch_id`、`proof_id`=本批证明快照、`size`、`action_ids`、每个动作的 `action`/`click`/`checks`） |
| `batch_confirm` 事件 | `batch_id`、`proof_id`、`actions[]`（`action_id`、`disposition`、`sent`、`confirmed`、`click`、`press_offset_s`、`press_interval_s`、`probe`）、`sent`/`skipped`/`unsent`、`span_s`、`interval_median_s`、`interval_p95_s`、`tail_confirm_s`、`auto_opened`、`observation_after`、`new_clues` |
| `pause` 事件 | 批次暂停时带 `batch`（已发送/未发送与逐动作处置）与 `recoverable`（批中失焦且已有点击） |
| `trajectory.json` | 每个动作一行：`action_id`、`batch_id`、`proof_id`、`batch_index`/`batch_size`、`disposition`（`confirmed` / `sent` / `sent-unconfirmed` / `auto-opened` / `already-flagged` / `unsent`）、`press_offset_s`、`press_interval_s`、`probe`；顶层 `batches[]` 汇总每批的首末击中时长、间隔中位数/P95、批尾确认与结果 |
| `totals` | `full_frame_recognitions`、`solve_calls`、`probes`、`batch_count`/`batch_sent`/`batch_skipped`/`batch_unsent`、`press_interval_median_s`/`p95`、`batch_span_median_s`/`max`、`batch_tail_median_s`/`max`、`click_span_s`/`first_press_s`/`last_press_s` |

批次成员共享同一份 `observation_before` 与证明快照，审计对每个成员都用这份观察重解并核对候选集，
所以「同一批里的动作是否都由同一份快照证明」可以直接从 `trajectory.json` 复验；
批次帧只落盘一次（`steps/step_NNN/before|after` 取该批第一个成员）。

**产物**（`tametsi/live/.local-data/output/acceptance_stage5/`）：

| 路径 | 内容 |
| --- | --- |
| `cl4_batch_col7_i10/`、`cl4_single_col7/` | 开局整列批量与单步同口径对照 |
| `cl4_batch_i0/`、`cl4_batch_i0p005/`、`cl4_batch_i0p01/`、`cl4_batch_i0p02/` | 批内间隔 0 / 5 / 10 / 20ms 扫描 |
| `cl4_batch_win1/`、`cl4_batch_win2/` | 推荐配置两次完整通关 + `audit.json`（80/80 已证明）+ `victory/frame.png` |
| `cl4_batch20_autoopen/` | 批大小 20 的对照（本轮证明仍只有 9 个候选，批次结构不变） |
| `cl4_batch_lostfocus/` | 批中失焦：3 次已发送、6 个未发送、`pause(lost-focus)` → `stop=lost-focus` |
| `cl4_batch_budget4/` | 预算把批次裁到 4 个动作，`stop=budget` |
| `session_plan_batch/` | `session` 预览：计划事件里 9 个动作共享 `snap-0001`，0 次输入 |

批量路径的模拟回归（不需要游戏）：

```powershell
python -m unittest tametsi.live.test_run -v
```

覆盖：一批两个动作只做 1 次验证 + 1 次批尾确认、逐动作 `action_id`/`batch_id`/`proof_id`、
间隔只出现在第 2 个动作、自动展开跳过、已有旗不右键、批中失焦（未点击 → 暂停恢复后重新验证；
已点击 → 暂停带部分处置）、目标状态异常时 0 次点击、审计按批次复证。

### 阶段 6 · 可审计的逐动作推理依据

求解层新增 `tametsi/solver/evidence.py`（只吃公开观察与棋盘拓扑），`tametsi/live/evidence.py`
负责把轨迹/暂停计划里的冻结观察、动作与标定接进来；CLI 新增 `evidence`，
`StepController.evidence()` 供后续 GUI 在暂停期间取证。证据代码不在自动循环里：
`plan` / `confirm` / `batch_confirm` 事件的 `evidence` 仍为 `null`，`trajectory.json` 仍只保留
点击前观察、动作 ID 与批次关系，详细依据按需生成。

**约束目录**（`constraint_catalog`）：每条原始约束都有稳定 ID 与可高亮来源。

| 类别 | ID | 来源位置 |
| --- | --- | --- |
| 格内数字 | `adj:<格子 ID>` | 格子中心 |
| 线索线 | `line:<索引>` | `ClueLine.text_location` 经标定换算 |
| 颜色组 | `color:<索引>` | 标定里的计数读取框中心（另带 `color`） |
| 全局计数 | `total` | 同上 |

每条记录保留 `visible`（**截图上的界面原始读数**）、`absolute`（绝对雷数）、`scope`、
`known_mines`、`known_safe`、`unknown`、`remaining` 与 `source.point`。`visible` 只填识别到的
HUD 读数：同一帧带 `hud_counts` 时写入，旧轨迹没有原始读数时留空（`null`），绝不用换算后的
绝对值冒充。界面上的「绝对雷数 / 按已证实雷折算的剩余 / HUD 原始读数」分别取自
`absolute`、`absolute - len(known_mines)` 与 `visible`。问号格（读数为 `None`）只作为已知安全格
参与折算，不生成约束；旧轨迹缺少的画面读数不推测，点位留空。

**两类依据**（`mode`）：

- `propagation`：与求解器同一条不动点规则（剩 0 雷 → 范围内全安全；剩雷数 = 未知格数 → 全是雷），
  逐轮生成 `d000`、`d001`… 推导步骤，每步写明所用约束、推出的格子、`depends_on`（前一步或
  `premise:<格子>`）与中文理由；目标动作的链只保留被引用的步骤。
- `exact`：先取与目标共享未知格的约束连通分量（`component_size`），整体复证「约束集有解、加入反向
  假设无解」，再逐条尝试移除并复证（先移不覆盖目标的、后移覆盖目标的）；超时保留最后一组已经复证的
  约束（`timeout=true`、`minimized=false`）。反向假设：翻格假设目标是雷，插旗假设目标不是雷。

**证据 JSON 字段**（`version`/`report_version` 各 1）：

| 字段 | 用途 |
| --- | --- |
| `level_id`、`action_id`、`batch_id`、`proof_id`、`step_index`、`source`、`disposition` | 与轨迹/事件关联；同一批动作共用 `proof_id` |
| `action`、`target_state`、`observation` | 待证动作与它依据的冻结观察（复证只认这里） |
| `constraints[]` | 参与该动作的原始约束（传播链引用 / 精确求解的充分集） |
| `propagation.target_step_id`、`steps_total`、`chain[]` | 推导链与所在不动点规模 |
| `exact.target`、`assumption`、`sufficient_size`、`removed`、`timeout`、`why` | 反向假设与最小化过程 |
| `highlight.target`、`number_tiles`、`clues`、`covered`、`inference`、`premises`、`reference` | GUI 高亮分工：目标格 / 提供数字的格子 / 边缘线索与颜色计数 / 覆盖格角色 / 真正参与推理的未知格 / 已知前提 / 仅供浏览的邻域 |
| `locations.tiles`、`locations.clues`、`client_size`、`calibration` | 客户区像素；无标定时为空表 |
| `verification` | CLI 复证结果（`ok`、`errors`、`checks`） |

`inference` 与 `reference` 分开：前者是充分集里仍未定的格子，后者只是与这些格子共享约束、但
对本次证明没有贡献的邻域，GUI 可用不同颜色区分。

**命令**：

```powershell
# 轨迹里的单个动作（批次里任取一个动作 ID 都可以）
python -m tametsi.live evidence --puzzle "...\2018_01_15_A.puz" `
    --trajectory "...\acceptance_stage5\cl4_batch_win1\trajectory.json" --action act-0010 `
    -o "...\acceptance_stage6"
# 整批 / 整条轨迹（不给选择器时逐动作生成）
python -m tametsi.live evidence --puzzle "...\2018_01_15_A.puz" `
    --trajectory "...\acceptance_stage5\cl4_batch_win1\trajectory.json" --batch batch-0001
# 暂停中的计划（session 的 plan 事件，未执行）
python -m tametsi.live evidence --puzzle "...\2018_01_15_A.puz" --session "...\session_plan_batch\session.json"
```

选择器：`--index N`（轨迹步骤序号）、`--action act-XXXX`、`--batch batch-XXXX`；选项：
`--time-limit`（最小化时限，默认 2s）、`--verify-time-limit`（默认 5s）、`--no-minimize`、
`--no-verify`、`--calibration`、`-o`。复证失败或以非零退出码结束。控制器侧：
`StepController.evidence(action_id=None)` 返回同样结构（`source="session"`、`disposition="planned"`），
不发输入、不改计划。

**样例一 · 开局整列（传播，`line:12 = 0`）**：`act-0001`（翻开格子 `6`）。

```json
{
  "mode": "propagation",
  "action": {"kind": "reveal", "tile_id": "6"},
  "target_state": "safe",
  "constraints": [{
    "id": "line:12", "kind": "line", "label": "line:12=0", "visible": null, "absolute": 0,
    "scope": ["33","51","69","6","24","42","60","78","15"], "known_mines": [], "known_safe": [],
    "unknown": ["33","51","69","6","24","42","60","78","15"], "remaining": 0,
    "source": {"type": "line", "clue_id": "line:12", "point": [643.21, 76.4]}
  }],
  "propagation": {"target_step_id": "d000", "steps_total": 1, "chain": [{
    "step_id": "d000", "rule": "constraint-empty", "constraint_ids": ["line:12"],
    "assigned": [{"tile_id": "6", "state": "safe"}, "… 共 9 格"],
    "depends_on": [],
    "why": "line:12=0 覆盖 9 格，已证实雷 0 个，剩 0 雷；范围内 9 个未知格 → 全部安全"
  }]},
  "highlight": {
    "target": {"tile_id": "6", "point": [643.21, 132.39]},
    "number_tiles": [],
    "clues": [{"constraint_id": "line:12", "kind": "line", "point": [643.21, 76.4]}],
    "inference": ["15","24","33","42","51","6","60","69","78"],
    "reference": ["0","1","2","… 其余 72 格"]
  }
}
```

复证：`{"ok": true, "checks": ["传播链 1 步、1 条约束与观察重建结果一致，6 由传播推出为 safe"]}`。
同一批 `batch-0001` 的 9 个动作都引用这条约束（`proof_id = snap-0001`）。

**样例二 · 跨列精确求解（`batch-0002` 的 `act-0010`，翻开格子 `0`）**：

```json
{
  "mode": "exact",
  "action": {"kind": "reveal", "tile_id": "0"},
  "target_state": "safe",
  "catalog_size": 28,
  "constraints": [
    {"id": "adj:24", "visible": 3, "absolute": 3, "scope": ["16","32","33","34","23","25","14","15"], "known_safe": ["33","15"], "remaining": 3, "unknown": ["16","32","34","23","25","14"]},
    {"id": "line:0",  "visible": null, "absolute": 5, "scope": ["0","18","36","54","72","9","27","45","63"], "unknown": ["…9 格"], "remaining": 5},
    {"id": "line:16", "visible": null, "absolute": 5, "scope": ["80","17","35","53","71","8","26","44","62"], "unknown": ["…9 格"], "remaining": 5},
    {"id": "total",   "visible": null, "absolute": 31, "scope": ["…81 格"], "known_safe": ["6","15","24","33","42","51","60","69","78"], "remaining": 31}
  ],
  "exact": {
    "target": {"tile_id": "0", "state": "safe"},
    "assumption": {"tile_id": "0", "state": "mine", "label": "假设 0 是雷"},
    "component_size": 27, "sufficient_size": 11, "removed": 16,
    "minimized": true, "timeout": false,
    "feasible_without_assumption": true, "infeasible_with_assumption": true,
    "why": "11 条原始约束本身有解，但加入「0 是雷」后无解 → 该假设不成立"
  }
}
```

最小化后的 11 条约束是 `adj:24`、`adj:51`、`adj:78`、`line:0/1/2/4/6/8/16` 与 `total`：
目标格 `0` 在第 1 列，`line:0` 把同列 9 格连成一条，`line:16` 又跨到第 9 列（`80,17,35,53,71,8,26,44,62`），
再由 `adj:78`（第 9 行）、`line:1`（第 1 行）与 `total` 收口，属于「线索线把远处格子连起来」的案例。
`highlight.clues` 给出 8 个线索点位（7 条线 + 侧栏 `total=31` 的 `[969, 101]`），
`number_tiles` 给出 `adj:24/51/78` 三格与其数字，`inference` 是 72 个仍未定但参与推理的格子，
`reference` 只有 9 格（同约束覆盖、未参与本次证明）。
复证：`{"ok": true, "checks": ["11 条约束本身有解，加入反向假设后无解"]}`。

**复证与旧轨迹**：`verify_evidence` 只按证据里保存的 `observation` 重建拓扑约束，逐条核对
`visible/absolute/remaining/scope/known_mines/known_safe/unknown`（`visible` 用同一个
`observation.hud_counts` 重建），再重算传播链或重解充分集。传播模式额外核对：目标步骤、
链的成员与顺序、每一步的 `rule/constraint_ids/assigned/depends_on`、`constraints[]` 与链引用的
约束集合完全一致、`premises[]` 与 `depends_on` 引用的前提一致，以及传播推出的目标状态与动作
方向一致（`reveal` 要求 `safe`、`flag` 要求 `mine`）。两点回归：把 `reveal 6` 改成 `flag 6`
会报「结论与动作方向不一致」，删掉整份 `constraints[]` 会报「缺少被引用的约束」；少一步或
去掉 `depends_on` 同样失败。精确模式核对 `target`/`assumption` 与动作方向、`constraints[]`
必须等于 `exact.sufficient[]`。旧轨迹没有 `locations`/点位的，`locations` 为空表但复证照常
通过（位置不参与推理）。

**共享证明审计修正**：`audit_trajectory` 现在按 `batch_id` 实际汇总 `proof_ids` 与冻结观察的稳定指纹
`observation_ids`（`observation_before` 规范化 JSON 的 SHA-1 前 12 位），输出 `shared_proof_id`、
`shared_observation`、`shared_consistent`；`all_proven` 仍表示逐动作证明，新增 `ok = all_proven and
shared_consistent`，`_cmd_audit` 的退出码用 `ok`。替换同批任一动作的 `proof_id` 或观察会分别报
`shared_proof_id=false` / `shared_observation=false`；无 `proof_id` 的旧轨迹跳过编号检查但仍核对观察。

**按下前落点核对**：`window.window_from_point` 取落点处接收鼠标输入的窗口，`require_press_target`
核对前台、客户区原点/尺寸，以及落点窗口是否为目标窗口本身或其子窗口（`IsChild`），失败抛
`PressTargetError`（`lost-focus` / `window-changed`）。`send_click(..., guard=...)` 在光标就位后、
发出按下事件之前调用它，抛异常就一个鼠标事件都不发；`LiveBackend.press_guard` 把结果写进
`last_press_target`，批次轨迹逐动作记录 `press_target`（接收窗口、前台、客户区坐标）。真实窗口实测
200 次核对 3.2 ms（单次 0.016 ms）。模拟回归覆盖「轻量核对通过 → 按下前失焦」：`PressGuardBackend`
记录到落点由窗口 22 接收、目标窗口是 11，`clicks=0`、`sent=0`、`stop=lost-focus`。

**自动模式性能回归**：证据不在自动路径里，所以批内点击节奏与阶段 5 不变；新增的每击成本只有
落点核对 0.016 ms（相对 0.063 s 的按中间隔约 0.025%，整局 80 击约 1.3 ms），轨迹新增
`press_target` 约 297 B/动作（阶段 5 轨迹约 23 KB/动作）。按需生成的实测成本：

| 项目 | 结果 |
| --- | --- |
| `cl4_batch_win1` 全部 80 个动作生成依据 + 独立复证 | 5.74 s（80 个文件，共 2.5 MB） |
| 依据模式分布 | 传播 23 个、精确 57 个 |
| 复证通过 | 80/80，最小充分集平均 11 条左右，最大 27 条 |

作为对照，阶段 5 整局自动运行 14.843 s / 14.453 s（80 个动作），本阶段没有给自动循环增加
识别、求解或证据生成；如果把 80 份依据内联进自动循环，会额外增加约 5.7 s（约 +39%），因此保持按需生成。

> 本阶段的性能回归没有重跑整局实机：验收时游戏已切到主线关卡 `1B: Gridlock I`，安装目录的
> 60 个外置 `.puz` 中没有该关卡，无法在不干扰游戏的情况下回到 Combination Lock IV 的干净开局。
> 落点核对开销是在当前真实窗口上测得，按需生成成本用阶段 5 的完整轨迹测得。

**产物**（`tametsi/live/.local-data/output/acceptance_stage6/`）：

| 路径 | 内容 |
| --- | --- |
| `evidence_act-0001.json` | 开局 `line:12 = 0` 的传播依据（9 格整列） |
| `evidence_act-0010.json` | `batch-0002` 的精确求解依据（跨列充分集 11 条） |
| `all_actions/` | 80 个动作各一份依据，全部带复证结果 |
| `audit.json` | 阶段 5 通关轨迹的阶段 6 审计（80/80 + 13 批共享证明一致） |
| `evidence_all.log` | 批量生成依据的命令输出 |

回归（不需要游戏）：

```powershell
python -m unittest tametsi.live.test_run tametsi.live.test_evidence tametsi.solver.test_evidence -v
```

覆盖：约束目录字段、传播链与 `depends_on`、精确求解与最小化、篡改拒绝、JSON 往返复证、轨迹/会话
三种选择器、旧轨迹缺读数、暂停计划取证（0 次点击）、同批 `proof_id`/观察篡改、按下前失焦 0 点击、
`send_click` 的 `guard`、落点接收窗口与子窗口判定。

## 阶段 9：按名称绑定与统一布局来源

日常实机不再要求先选 `.puz`：GUI 只点「连接窗口」就能看到客户区画面，然后按标题或编号绑定关卡。
CLI、GUI 与历史回放都走同一个解析入口 `catalog.resolve_layout`。

```powershell
# 列出目录（主线 + 安装目录 puzzles/*.puz），并显示游戏目录
python -m tametsi.live.catalog --list

# 按名称/编号搜索（重名时同时显示编号与来源）
python -m tametsi.live.catalog --search "Girih"
python -m tametsi.live.catalog --resolve "20: Comb"

# 主线导出缓存的状态与重建（用游戏自带 JDK，只读 tametsi.exe）
python -m tametsi.live.presets --status
python -m tametsi.live.presets --build
```

解析规则：

- `20` / `preset:20` / `20: Comb` / `Comb` 走主线导出与 `live/.local-data/layouts/main_NNN.json` 缓存；
- `Girih I` 同时在主线和额外关卡里搜索；同名时 `LayoutLookupError` 列出 `[主线 042]`、`[额外 X501GIRIH1]`
  等候选与来源，必须用 `main:` / `extra:` 或选中具体条目；
- `extra:X501GIRIH1`、`puzzles/2018_01_30_A.puz` 与显式 `.puz` 路径都可用；
- 导出文件缺失或与 `tametsi.exe` 版本不一致时，`ensure_presets` 自动调用游戏自带 `javac`/`java`
  重建；没有游戏目录或 JDK 时给出可理解的错误，不写游戏目录；
- 主线导出仍不记录 `REVEALED` / `SECRET`，布局缓存与实机求解**不带雷位**。`audit --puzzle preset:20`
  现在把离线对照标为 `available=false`，不再把无雷布局当成答案误报「1 轮完成」；逐动作证明不变。
  只有显式带雷位且来源不是 `preset:` 的布局（如 `.puz`）才运行离线对照。

标题识别（`titlematch.py`）只在画面左侧竖条与顶部横条找浅蓝文字，用游戏自带 `DejaVuSans` 粗体/常规
渲染候选标题做归一化互相关；最高分 ≥ 0.55、与第二名差 ≥ 0.08、倒角距离 ≤ 1.0 才算可靠。
可靠时 GUI 列出候选；读不到或候选接近时回到名称搜索，不阻止手动绑定。绑定前会重新抓帧识别，
若画面标题与所选关卡不一致，取消旧计划并等待复核。

已实际比对过的标题（保存帧或实机）：`20: Comb`（0.638）、`Girih I`（0.771）、`Slings and Arrows`
（0.657）、`Daisy Chain`（0.818，实机）。其余主线/额外关卡未逐关验证，识别不到时按名称选择即可。

## 阶段 10：执行期身份核对与去旗

### 关卡身份核对（`identity.py`）

绑定时从核对帧记录 `LevelIdentity`：`puzzle_id`、标题、格数、已读到的绝对线索计数、已翻格，
以及**已翻格上可靠读出的数字**（阶段 11）。之后在三处边界用新帧核对同一个 `LevelIdentity.check()`：

- `LiveAdapter.observe()`：预览抓到的整帧；
- `_apply_single()`：单步点击前的新帧；
- `_apply_batch()`：批次派发前的新帧。

判定顺序与停止代码：

| 条件 | `code` |
| --- | --- |
| 标题探针可靠且不是本关 | `title-conflict` |
| 画面没有可识别棋盘内容（菜单/其他界面） | `left-board` |
| 绑定时的线索绝对读数或已翻格被改写 | `structure-mismatch` |
| 标题读不到，但同一格 ID 的已确认数字被改写 | `tile-conflict` |
| 标题读不到，且结构/数字都无法与绑定对上 | `identity-unverifiable` |

只有**整帧可信**时数字指纹才参与比对；动画期的 `UNREADABLE`、低置信读数与暂时读不出的
已翻格记在 `structure.transient_tiles`，不计入冲突。已翻格“消失”只按画面明确回到未翻/旗
判断（`state` 不再是 `opened`/`unreadable`）。不通过时 `SessionStop(code)` →
`StepController.pause(code)`，清空 `pending`，不发送任何点击；失败帧保留在
`adapter.last_identity_snapshot`。

**统一入口（阶段 11）**：GUI 与 CLI 的 `step` / `session` / `run` 都通过
`live/binding.py` 构造标题探针与身份基线（`make_title_probe` / `bind_live_backend`）。
CLI 新增 `--game-dir`，目录或游戏字体不可用时只按名称手选、没有标题层。绑定帧同时交给
后端复用（`LiveBackend.seed()`），下一次 `observe()` 不再多抓一张；首帧待复核时不拿它
当基线，后续边界仍独立核对标题（`check_title_only`）。CLI `step --execute` 在点击前新帧
上做同一套核对，冲突时把该帧保存为 `snapshot_after` 并结束。

### 去旗（`ActionKind.UNFLAG`）

只有求解器已证明同一格 `reveal`、且画面可靠识别该格为旗时才计划 `unflag`；`_proven_action()`
负责这层映射，`audit` 也按同一条映射复证。切换动作一次只派发一个物理点击；确认后重建观察、
重新证明，再计划翻格。已证明是雷的旗仍按“纳入已证实雷”的规则吸收，未确定的旗保持原状。
`unflag` 在事件/轨迹里额外记录 `state_before`、`state_after`、`safety`（`proven_action`）与
HUD 前后读数；批次里的 `already-cleared` 处置与 `already-flagged` 对称。

实机测量（`tametsi/live/.local-data/stage10_measure/`，主线 `25: Crossword` 续盘，在已证明安全的格上操作）：

```powershell
python tametsi\live\.local-data\stage10_measure\measure_rightclick.py   # 右键循环
python tametsi\live\.local-data\stage10_measure\measure_question.py     # 问号格
python tametsi\live\.local-data\stage10_measure\live_unflag_run.py      # 去旗→重证→翻格
python tametsi\live\.local-data\stage10_measure\girih_replay_unflag.py  # Girih I 轨迹离线复现
python tametsi\live\.local-data\stage10_measure\audit_unflag.py         # 去旗轨迹逐动作审计
```

结论：Tametsi 的右键是**未翻 ↔ 旗**二元切换（三次右键依次 `flagged → unopened → flagged`），
构建里没有 question 状态；画面上识别为 `?` 的格子是**已翻开的线索格**（`open_clues` 文本 `?`），
不是标记，因此不需要额外一次右键。去旗确认允许 `unopened` 或 `question`（右键动画中可能短暂读到
问号），下一次边界抓帧会重新确认。实机 `live_unflag_run.py` 连续清掉三面旧旗（格 31/43/45），
每次一个右键，随后重证并确认翻开；`girih_replay_unflag.py` 从阶段 8 轨迹末帧解出 `reveal 2`，
合成“格 2 有旗”后得到 `unflag 2`，只派发一次点击。

## 阶段 11：统一执行入口、去旗审计与实机复测

### 1. 统一的实机身份检查

`binding.py` 把“关卡目录 → 标题探针 → 绑定帧 → 身份基线 → 后端”收成一个入口，GUI 与 CLI
的 `step` / `session` / `run` 共用：

```powershell
# CLI 单步：预览、执行都会先核对标题/结构/已翻格数字
python -m tametsi.live step --puzzle "20: Comb" --window Tametsi --game-dir F:\game\steam\steamapps\common\Tametsi --execute
# CLI 逐步事件与连续运行
python -m tametsi.live session --puzzle "Girih I" --window Tametsi --execute --game-dir ...
python -m tametsi.live run --puzzle "Combination Lock IV" --window Tametsi --execute --preset fast --game-dir ...
```

绑定冲突（标题可靠读出其他关卡）时 `run` / `session` 返回 `3`，只保存 `binding_frame.png`，
不建立控制器；`step` 在点击前新帧冲突时 `stop=title-conflict` 或 `tile-conflict`，不发送点击。
标题始终读不到时沿用按名称手选，靠绑定时记录的线索计数与已翻格数字做指纹。
**缓存不算指纹**：观察层在线索读不出时会沿用本关此前确认的值（`confidence=0.0`、注明“沿用”），
那不能证明这一帧仍在同一关；结构核对只用本帧真正读到的读数，否则退回菜单后缓存会让身份
误判为“结构命中”。

实机复现（`stage11_acceptance/live_identity_conflict.py`，真实窗口、只统计按下次数）：

- `other`：绑定 `Combination Lock V` → 菜单切到 `Girih I` → `run_continuous(execute)` 在
  点击前新帧命中 `title-conflict`，0 次按下，窗口/坐标都不变；
- `menu`：绑定后只退回 `Select puzzle` → 命中 `identity-unverifiable`，0 次按下（菜单帧上的
  缓存线索值被排除，肉眼可见的菜单数字也不会被当成棋盘证据）。

`同格数字冲突` 需要两个同形关卡且数字不同，只在控制器/CLI 入口的合成帧回归里复现。

回归：`tametsi.live.test_entry`（9 项）覆盖标题冲突零派发、不可读标题记录已翻数字、首帧待复核
不建立基线、CLI `session`/`run` 返回 3 且不调用 `run_continuous`、`step` 在点击前帧上的标题冲突、
同格数字冲突与退回菜单均 0 点击、同关正常推进越过身份检查；`tametsi.live.test_identity`（15 项）
覆盖标题冲突、退回菜单、线索改写、同格数字改写（`tile-conflict`）、缓存值不算指纹、低置信瞬态
不误报与同关正常推进。

### 2. 去旗审计拆分安全证明与执行确认

`audit` 每个动作现在同时给出：

- `safety_proof`：动作能否从冻结观察独立复证。去旗要求同一格存在已证明的 `reveal`，
  且记录的 `safety.proven_action` 指向同一格；目标在 `confirmed_mines` 里、缺 `safety`、
  或 `proven_action` 被改成别的格子都会失败。
- `execution`：物理执行结果。已发生的去旗必须有 `state_before="flagged"`、
  `state_after∈{"unopened","question"}`、目标格确认读数与之一致、点击记录为右键；缺任一
  前后状态、目标被改、状态转换非法、确认读数与 `state_after` 不一致，都会列入
  `execution.problems`，并汇总到 `execution_rejected`。

顶层 `all_proven` 只表示“点击前已证明”；`execution_ok` / `execution_checked` / `unflag`
单独表示执行确认。`ok = all_proven and execution_ok and shared_consistent`。没有去旗的旧
轨迹（阶段 3/4/5）仍然通过。

保存帧复查（`stage11_acceptance/recheck_question_frames.py`）：阶段 10 的 `02_after_unflag_2/3.png`
里格 43/45 读到 `question`，依据是填充亮度 122/123、亮环占比 0.689/0.557、白色占比
0.006/0.003 —— 是点击后残留的悬停描边，不是旗（白色占比应 ≥0.25），也不是已翻开的
问号线索（那要求 `state=opened` 且文本 `?`；同一批帧里格 22/34/66 就是这种）。下一张整帧
两格均回到 `unopened`，因此去旗确认同时接受 `question`/`unopened` 并在下一边界复核。

### 3. Girih I 续盘到胜利

```powershell
python -m tametsi.live step --puzzle "Girih I" --window Tametsi      # 预览：unflag 格子 2
python -m tametsi.live run  --puzzle "Girih I" --window Tametsi --execute --preset fast --out ...\girih_run1
python -m tametsi.live audit --puzzle "Girih I" --trajectory ...\girih_run1\trajectory.json
```

实机结果：开局 `unflag 2`（flag → unopened，一次右键），下一轮 `reveal 2` 确认数字 2，
随后 83 条轨迹步（81 个动作 + 2 个被自动带开）、16 个批次通关，整关 21.281 秒；胜利判定
`confirmed=true`、`score=0.8342`，离线对照 29 轮 `complete`；审计 83/83 条轨迹步已证明，
去旗安全证明 1/1、执行确认 1/1。证据：
`stage11_acceptance/girih_run1/{opening,steps/step_001,steps/step_002,victory}`。

**Menger Sponge 入口已找到**：菜单 → 右侧章节网格的 BOX 组，`client (843,452)` 直接打开
`X853 Menger Sponge`（相邻的 `(789,452)` 是 `X851 Parcel`），标题探针可靠读出。进入后：

- 布局有 12 条 `bent` 线索，每条覆盖 18 格（离线布局，`out/menger_entry.json`）；
- 覆盖格与锚点的投影叠加图 `out/menger_clue_overlay.png` 与画面路线一致；
- 线索数字是**旋转的黄色文字**（左边缘 0°，顶面/右面约 ±30°，含两位数字如 `12`）。
  当前识别器按全局背景取阈值、只做 0° 模板匹配，12/12 条线索都读不出（4 条“文字位置偏离锚点”、
  8 条“字符模板匹配失败”），整帧 `needs-review`，因此执行入口在点击前停止，**0 次点击**。
  离线原型（`prototype_clue_rotation.py`）用局部背景 + 尺寸搜索 + ±30° 旋转可读出 11/12
  （`8,6,9,10,6,7,?,8,7,7,6,8`），最后一条两位数字仍不稳定；未把半成品读数写进 `Observation`。
  独立复跑原型的 11 个读数与实机截图一致，缺少 `line:6 = 12`。覆盖格投影已验证，
  基于实机观察的推理依据高亮和确认单步仍待生产识别通过。

### 4. Combination Lock IV 当前版本复测

```powershell
# 先确认字形库：阶段 10 的训练把 CL4 线索用的 “5” 模板挤掉，6 条 5 低到 0.897 被扣下
python -m tametsi.live learn --puzzle "Combination Lock IV" --frame <干净开局帧>
python -m tametsi.live run --puzzle "Combination Lock IV" --window Tametsi --execute --preset fast --out ...\cl4_run1
python -m tametsi.live audit --puzzle "Combination Lock IV" --trajectory ...\cl4_run1\trajectory.json
python tametsi\live\.local-data\stage11_acceptance\collect_cl4_stats.py
```

| 指标 | 阶段 5（win1 / win2） | 阶段 11（cl4_run1） |
| --- | --- | --- |
| 动作 / 批次 | 80 / 13 | 80 / 13 |
| 同批相邻按下间隔 中位数 / P95 | 63 ms / 78 ms | 78 ms / 79 ms（max 94 ms） |
| 单批跨度 中位数 / 最大 | 0.343 s / 0.547 s | 0.343 s / 0.609 s |
| 整帧识别 | 29 次，3.704 s（123.8 ms/轮） | 29 次，4.229 s（145.8 ms/轮） |
| 求解 | 28 次，0.150 s | 28 次，0.161 s（5.7 ms/轮） |
| 批尾确认 | 13 次，3.421 s（0.250 s/批） | 13 次，3.705 s（0.282 s/批） |
| 批内单格核对 | 79 次，4.111 s（52.0 ms/次） | 79 次，4.245 s（53.7 ms/次） |
| 整关耗时 | 14.843 s / 14.453 s | 17.094 s |
| 胜利判定 | `score=0.8322` | `score=0.8322` |
| 审计 | 80/80 已证明，13 轮 `complete` | 80/80 已证明，13 轮 `complete` |

间隔中位数从 63 ms 升到 78 ms，整关多 2.25 s，本次单局对照没有分别测量各项检查对差值的贡献。
普通批次仍连续派发，单批跨度中位数不变。两局都保留了 9 个动作的连续派发（阶段 11 最大批次跨度 0.609 s）。

## 阶段 12：弯折线索识别、模板库与严格审计

### 1. 旋转线索接入正式识别（Menger Sponge）

`clue_glyph_groups()` 按 `text_location` / `text_rotation` / `text_size_factor` 裁块、取暖色掩膜、
整块校正朝向后按阅读顺序读数字（细则见「旋转/弯折线索」）。验收数据：

| 帧 | 来源 | 12 条线索 | `line:6` | HUD（总/紫/蓝） | 帧状态 |
| --- | --- | --- | --- | --- | --- |
| `stage11_acceptance/menger_preview/before/frame.png` | 阶段 11 旧实机帧 | 12/12 | `12`（0.92） | 77 / 24 / 28 | `ok` |
| `stage12_acceptance/gui_menger/raw/bind_frame.png` | 新抓实机帧（GUI 绑定） | 12/12 | `12`（0.98） | 77 / 24 / 28 | `ok` |
| `stage12_acceptance/hover/hover_line6.png` | 新抓「光标停在 `line:6` 标签上」 | 12/12 | `12`（0.98） | 77 / 24 / 28 | `ok` |
| `stage12_acceptance/menger_run/victory/frame.png` | 通关帧（暗化线索） | 12/12 | `12`（缓存换算） | 胜利面板无数值 | `ok` |
| `stage12_proto/variants/dimmed.png` | 合成暗化（黄字 ×0.30） | 12/12（3 条低置信取缓存） | `12`（0.92） | 77 / 24 / 28 | `ok`（删缓存后 `needs-review`） |
| `stage12_proto/variants/hovered.png` | 合成白色悬停描边 | 12/12 | `12`（1.00） | 77 / 24 / 28 | `ok` |
| `stage12_proto/variants/half_erased.png` | 合成「上半截擦掉」 | 无缓存时 11 条进入观察 | 读成 `1`（独立复查 0.778）→ 扣下 | 77 / 24 / 28 | 无缓存时 `needs-review` |

- HUD 三值与 `.puz` 答案（`total=77`、`color:0=24`、`color:1=28`）逐项一致；标定用
  `calibrate --counts total=971,101,40,30 --counts color:0=970,140,40,30 --counts color:1=970,178,40,30`
  写入 `X853` 标定文件。
- 低置信/截断一律 `value=None` + `note`，进 `review`；`step` 只预览、`run` 停止。删掉
  `.local-data/counts/X853_1024x768.json` 后再读暗化帧，3 条低于 0.90 的线索就会把整帧判成
  `needs-review`（复现命令见 `stage12_proto/variants.py`）。

### 2. 模板库不再挤掉旧样式

`GlyphStore` 从 `MERGE_NCC=0.93 / MAX_PER_LABEL=4 / 满载 pop(0)` 改为
`0.97 / 12 / 淘汰样本数最少者`（见上节「字符模板」）。回归顺序与结果（每步都先 `analyze` 再比对）：

| 步骤 | 关卡 | 结果 |
| --- | --- | --- |
| 基线 | Combination Lock IV | 18/18 线索，`total=31`，`ok` |
| 基线 | Girih I | 3 个计数、`?` 仍读成 `?`，`ok` |
| 训练 | Menger Sponge（`menger_preview` 帧） | 12 条线索 + 51 格已翻；模板 24 → 40 |
| 回归 | Combination Lock IV | 18/18，`total=31`，未变 |
| 回归 | Girih I | 未变，`?` 仍识别 |
| 训练 | Menger Sponge（`hover_line6` 帧，严格掩膜样本） | 模板 40 → 48 |
| 验收 | Menger Sponge（**独立**旧帧） | 12/12，全部 ≈1.00，无扣下 |

阶段 11 里六条 CL4 `5` 线索曾是 0.897 被扣下；现在同帧读数为 0.978–1.000。

### 3. 识别耗时与相邻点击间隔

`stage12_acceptance/performance.json`（每帧重复 5 次取中位数）：

| 帧 | 识别中位 / 范围 | 线索 |
| --- | --- | --- |
| Menger 新抓绑定帧 | 329.9 ms / 325.3–390.2 | 12/12（8 条旋转） |
| Menger 通关前帧 | 480.2 ms / 450.1–542.0 | 12/12 |
| Menger 合成暗化 | 331.8 ms / 326.4–385.6 | 12/12 |
| Combination Lock IV | 207.9 ms / 190.3–231.0 | 18/18 |
| Girih I | 237.8 ms / 231.4–259.7 | — |

同批相邻按下间隔（轨迹里同一批次内连续两次按下）：

| 关卡 | 步数 | 间隔数 | 中位 | 范围 |
| --- | --- | --- | --- | --- |
| Menger Sponge（`menger_run`） | 121 | 103 | 63 ms | 62–79 ms |
| Combination Lock IV（`cl4_run1`） | 80 | 66 | 78 ms | — |
| Girih I（`girih_run1`） | 83 | 62 | 78 ms | — |

### 4. 执行与审计补齐

- **没有标题探针也能建基线**：`bind_live_backend(title_probe=None)` 抓可信帧 →
  `LevelIdentity.from_snapshot(title_confirmed=False)`，用线索读数/已翻格/已翻格数字做结构核对；
  绑定帧不可信（或完全没有可比对的结构）时返回 `ok=false, code=identity-unverifiable`，不发送输入。
  实机取证脚本直接创建未配置标题探针的会话，`bind.json` 的 `title` 为 `null`。从保存帧重放
  GUI 的连接流程时，默认标题探针可靠匹配到了 Menger Sponge。
- **严格执行核对**：轨迹格式升到 4，标为已发送的去旗必须留下右键点击记录、目标格、前后状态与
  确认读数；`unsent` 却带点击/确认的记录会进 `execution_contradicted` 并让 `execution_ok=false`。
  旧轨迹（`version < 4`）仍按「前后状态」旧口径回放，`stage11_acceptance/girih_run1` 依然 83/83 通过。
- 三种情况都有测试：`test_strict_audit_covers_missing_click_unsent_and_blocked_steps`
  （删点击与确认 / 点了却标未发送 / 切关拦截没点）、`test_legacy_trajectory_keeps_lenient_execution_check`、
  `test_without_title_probe_still_builds_a_structure_baseline`、
  `test_without_title_probe_pauses_when_the_frame_is_untrusted`、`test_glyphs.py` 的模板库口径。

### 5. Menger Sponge 实机验收（GUI 路径）

```powershell
# 绑定 + 预览/高亮 + 单步（含一条弯折约束）
python tametsi\live\.local-data\stage12_proto\gui_menger.py tametsi\live\.local-data\stage12_acceptance\gui_menger
python tametsi\live\.local-data\stage12_proto\gui_menger_bent.py tametsi\live\.local-data\stage12_acceptance\gui_menger_bent 40
python tametsi\live\.local-data\stage12_proto\render_bent.py tametsi\live\.local-data\stage12_acceptance\gui_menger_bent\bent line:6
# 自动通关 + 严格审计
python -m tametsi.live run --puzzle "Menger Sponge" --execute --preset fast --game-dir "F:\game\steam\steamapps\common\Tametsi" -o tametsi\live\.local-data\stage12_acceptance\menger_run
python -m tametsi.live audit --puzzle "Menger Sponge" --trajectory tametsi\live\.local-data\stage12_acceptance\menger_run\trajectory.json -o ...\audit.json
```

- 绑定：12/12 线索（8 条旋转）、51 格已翻、3 个计数；结构核对通过；`title` 未确认（探针不可用）。
- 确认单步：`reveal 71` → 确认数字 1，前后帧 `gui_menger/step/{before,after}.png`。
- 弯折约束预览：第 36 个动作的证明同时引用 `color:0`、`total`、`line:0/6/7`；`line:6 = 12`
  （+30°、覆盖 18 格，本步 18 格全部参与推理），目标格 `127` 在其中。对照图
  `gui_menger_bent/bent/{full,bent_line6,bent_line7}.png` + `bent_line6.json`。
- 自动通关：121 步（67 次翻开 + 54 次插旗）、17 个批次、总耗时 30.656 s（整帧识别 37 次
  共 13.343 s、求解 0.279 s）、胜利判定 `confirmed=true`、`score=0.8304`；严格审计
  121/121 已证明、批次共享观察一致、执行核对全部通过。

## 阶段 13：窗口几何变化后的安全恢复

### 1. 画布、客户区与屏幕像素

实测结论（`stage13_acceptance/geometry/geometry.json`，8 组记录）：

- Tametsi（Java AWT）把画面画在**固定 1024×768 的画布**上，锚定**客户区左上角**（偏移 `(0,0)`）。
- 客户区放大 → 画布外露出桌面；客户区缩小 → 画布被裁切（右上 HUD 被切掉）；
  画布越出屏幕 → 屏幕拷贝补黑，底部还可能压到任务栏。
- 所以点击坐标一律是**画布坐标**，屏幕坐标 `= 画布原点 + 画布坐标`；
  窗口移动只改画布原点，画布内容与画布内坐标都不变。

`window.py` 因此提供：

| 接口 | 作用 |
| --- | --- |
| `CanvasGeometry` | 客户区原点/尺寸、画布尺寸与偏移、屏幕矩形、DPI、`clipped`、`on_screen` |
| `canvas_geometry(info, size)` | 按当前窗口算画布几何（不抓帧） |
| `capture_canvas(info, size)` | 只抓画布子矩形，返回 `(画面, 几何)`；裁切/越屏直接抛 `WindowError` |
| `canvas_point(geometry, x, y)` / `geometry.point()` | 画布 ↔ 屏幕换算 |
| `screen_bounds()` / `window_dpi(hwnd)` | 虚拟屏幕矩形与 DPI |
| `require_press_target(..., canvas_size=...)` | 按下前按画布核对落点，允许窗口移动/放大 |

`LiveBackend` 以标定尺寸作为画布尺寸：窗口移动、客户区放大都不再算 `window-changed`，
只有 `pid/hwnd` 变化、客户区小于画布、画布越屏才停。纯移动时 `preflight` 用当前画布原点
**重算** `plan.screen_point`，并写 `canvas_moved` 检查项；绝不按宽高比例沿用旧坐标。
`step.execute_step`、`probe`、`await_feedback` 也都改走画布抓帧。

### 2. GUI 恢复

`LiveSession` 在 `prepare` / `execute` / `execute_batch` 入口对比画布几何，发现移动、缩放或
DPI 变化就执行 `recover_geometry`：

1. 清空 `plans`/`last_plan` 并 `request_stop()`（作废未派发动作，日志与已发历史保留）；
2. 按新画布原点重新抓帧（裁切/越屏 → `geometry-unusable`，保持暂停）；
3. 用新帧重建后端快照并核对关卡身份（标题 + 线索读数 + 已翻格数字）；
4. 画布尺寸没变就复用同尺寸标定，变了才重新标定；
5. 只有可信的新预览生成后才 `clear_stop()` 恢复执行；无法核对时报 `geometry-unverifiable`。

### 3. 实机验收

```powershell
python tametsi\live\.local-data\stage13_proto\geometry_probe.py tametsi\live\.local-data\stage13_acceptance\geometry
python tametsi\live\.local-data\stage13_proto\gui_geometry.py tametsi\live\.local-data\stage13_acceptance\gui_menger_geometry move
python tametsi\live\.local-data\stage13_proto\gui_geometry.py tametsi\live\.local-data\stage13_acceptance\gui_menger_large large
python tametsi\live\.local-data\stage13_proto\cl4_batch.py tametsi\live\.local-data\stage13_acceptance\cl4_batch 9
```

- Menger（1024×768）：绑定 12/12 线索、52 格已翻、3 个 HUD 计数；预览 `reveal 44` →
  只移动窗口 → 旧计划**零派发**（`dispatch_calls=0`，`invalidated.plans=2`）→ 自动恢复后
  同一格的新屏幕点由新原点重算 → 真实单步确认 `value=1`。再放大到 1138×829 再次恢复。
- 第二组画面（客户区 1138×829，画布 1024×768@(1364,471)）：绑定 12/12、53 格已翻，
  预览 `reveal 47`（(1709,702)）并确认 `value=3`。
- CL4 一批 9 个动作全部确认，相邻按下间隔中位 78 ms、P95 78 ms、最小 63 ms。
- 高 DPI（本机 96/1.00）、全屏（`config.txt fullscreen=false`）、`column countdown` 与
  `revealed tile countdown` 均为未实测项，原因与复现路径写在 `ROADMAP.md` 阶段 13 验收。

## 阶段 14：按下前的目标坐标锁定

预检通过之后、鼠标按下之前仍可能发生窗口移动。阶段 14 把最后一道核对补成“目标坐标锁定”：

```python
require_press_target(
    baseline, x, y,
    canvas_size=(1024, 768),           # 按画布核对
    expect_canvas=plan.client_point,    # 计划里的画布目标
)
```

- 守卫把屏幕点按**当前**画布原点反算回画布坐标，与 `expect_canvas` 比对；
  偏差 >1px 就报 `window-changed`，`drift` 给出 `(+70.2, +50.2)` 这样的偏移。
  因此“窗口移动了、但旧落点仍在同一个 HWND 内”也会被拒绝，不会点到相邻格。
- `LiveBackend.press_guard(plan)` 传入 `plan.client_point`，GUI 单步、自动批次与
  `step.execute_step`（CLI）共用；失败转成 `SessionStop("window-changed")`，
  未发送动作停止，等新帧和新计划。
- 守卫只读窗口几何、前台与 `WindowFromPoint`，不抓帧、不做整帧识别，
  普通批次速度不变（CL4 一批 9 个动作仍是中位 78 ms）。
- 实机回放：`stage14_acceptance/press_guard/press_guard.json`（拦截 `send_click`，
  按下前把窗口移 (70,50)，守卫拒绝、零真实按键）；主窗口端到端见
  `stage14_acceptance/gui_main_window/summary.json`。

## 已知偏差与限制

- **模板覆盖**：阶段 3 从连续运行的 HUD 帧补齐了 `9`，并从变暗线索帧补了暗色 `5`/`3`；当前模板库 48 个
  （阶段 12 训练 Menger 旋转线索后）。新关卡或新的字号/变暗样式仍可能低置信，用同一张画面加 `learn`
  （必要时配合 `--expect-count`）补齐。阶段 12 已把「满 4 个就先进先出」改为「几乎完全一致才合并、
  满载淘汰样本最少者」，并按 Combination Lock IV → Girih I → Menger → Combination Lock IV 回归，
  旧关卡的线索与格内 `?` 都不再被新训练挤掉。
- **问号的跨字号匹配**：`?` 在 28 px（Combination Lock）与 14 px（Girih）两处形状差异较大。
  模板库里两种字号都有时能正确读出；只用一种字号做模板去读另一种时，会把它读成 `7`（实测置信度
  0.69 / 0.72），被判为待复核并扣下，不会静默进入 `Observation`。
- **置信度阈值**：字符 `0.85`、线索与计数 `0.90`。阶段 3 起，计数若已用干净开局缓存核对一致
  （`trusted=true`、`source="hud+flags"`），HUD 字形低置信不再判待复核；线索仍严格按阈值，暗色线索
  需用 `learn` 补模板。低于阈值的其他读数一律扣下。
- **轮廓核对**：只检查未翻/旗/问号格的 `border_fraction`；已翻格没有描边，不计入分母。全部格子都已翻开
  时该检查自动跳过，仍由内部背景占比兜底。
- **计数缓存**：只会用「整帧可信且画面上没有旗」的帧写入。若画面与缓存真的不一致（例如换关后
  忘了换 `.puz`），该计数会被扣下并停在预览；删除 `.local-data/counts/<关卡 ID>_<宽>x<高>.json`
  即可让它重新学习。
- **旗与 `confirmed_mines`**：只有「求解器证明是雷 + 画面确认插旗」才写入。画面上已有、但当前约束
  证明不了的旗（例如人工随手插的）只作为界面状态和计数归一化的输入，不进入 `confirmed_mines`。
- **动作选择与批次**：每批按本轮证明的候选取「去旗优先、其次翻格、最后插旗」，最多 `batch_size` 个
  （`fast` 预设 9）；含去旗时强制只派发 1 个物理点击。批内只做轻量窗口/目标核对，不再逐格整帧识别、
  重解或完整反馈轮询。`batch_size=1` / `--no-batch` 回到一次一个动作。`LiveAdapter.apply()` 收到多个
  动作时按批次执行，不再用 `partial-batch` 只做第一个。
- **没有 question 状态**：本机构建里右键只在「未翻 ↔ 旗」间切换，画面上的 `?` 是已翻开的线索文本；
  `_CLEARED` 仍接受 `question`，以便其他构建或动画过渡帧不误判。去旗确认后下一次边界抓帧会再核对一次。
- **Menger Sponge**：阶段 12 已把旋转/弯折线索接入正式识别，12/12 条线索与 HUD 三读数在旧帧、
  新抓帧、悬停帧、暗化通关帧上都读对；实机绑定 → 单步 → 自动通关已跑通（见「阶段 12」）。
  暗化线索在亮背景上仍有 4–6 条落在 0.82–0.88，低置信时沿用本关已确认的缓存值；没有缓存时
  整帧判 `needs-review` 并停在预览，不会代入猜测值。
- **线索标签被界面覆盖**：阶段 4 起光标停在格子上不再移开。悬停会高亮目标格与相关线索，
  高亮描边若进入线索读取框，会以 ≥0.9×框高的连通域被丢弃（字符远低于此）；其他形状的覆盖
  （例如弹窗、被别的窗口压住）仍会按低置信进待复核，不会静默进入 `Observation`。
- **连续运行的现场**：`run` 每一步保存点击前/后整帧与 `reading.json`，81 步约 29 MB；另写
  `events.jsonl` 保存 plan/confirm/pause/end 事件；`.local-data/` 已 git 忽略。停止时
  `stop.json` 指向最后一组异常帧。
- **胜利判定**：基于实测的 `WIN_BG` 全屏背景 **且** 右侧三角按钮存在；如果游戏改成弹窗式胜利面板
  或按钮位置变化，需要更新 `victory.py` 的采样。纯 `WIN_BG` 画面因没有按钮证据会被拒绝。
- **自动展开**：一次翻格可能带开多格。单步只对目标格做状态轮询，其余新格由点击后的整帧重识别读取；
  批量在批尾整帧里一起确认，并把没点过却已翻开的格子记进 `auto_opened`。若同批后续目标已被带开，
  轻量核对读到 `opened` 会跳过该次点击（误点在已翻格上实测无副作用）。
- **旋转/缩放的数字**：`.puz` 的 `TEXT_ROTATION` 目前不影响读取框（本机额外关卡的线索标签都是水平文本）。
  倾斜或竖排标签需要扩展读取框方向。
- **`?` 的两种语义**：未翻开的手动问号是“描边变亮、填充仍为未翻灰”，靠 `ring_fraction` 判定；
  已翻开的 `SECRET` 问号是格内字符，靠模板判定。两者输出不同（前者 `question`，后者 `opened` + `None`）。
- **颜色计数位置**必须手工标定（`--counts key=x,y[,w,h]`）；不同关卡布局不同，不做自动发现。
- **主题**只验证了默认深色主题与窗口模式；全屏、其他主题、倒计数界面尚未实测。
- **窗口几何**（阶段 13）：游戏画布固定 1024×768 且锚定客户区左上角，抓帧按画布子矩形进行。
  允许客户区 ≥ 画布且画布整块在屏幕内（更大时露出的桌面不参与识别）；客户区小于画布（画面被裁切）
  或画布越屏（会补黑）会明确拒绝。窗口移动只是重算屏幕坐标，不重新识别标定。
- **屏幕抓取与点击**要求目标窗口在最前面：该 Java 窗口 `PrintWindow` 返回空白，只能屏幕拷贝；
  `capture_client` 会用 `AttachThreadInput` 置前。点击用 `mouse_event` 注入，DPI 已按物理像素核对，
  光标被人工挪动时会放弃本次点击而不是硬点。
- **点击/插旗语义**：左键翻格、右键在「旗 ⇄ 问号 ⇄ 无标记」之间切换；右键是切换动作，所以超时后
  先重读状态再判断。左键翻到雷会进入失败面板（可 undo）。

仍待补验：全屏、高 DPI（125%/150%）与多显示器间拖动、两类游戏内倒计数开启时的计数归一化、其他主题、
标题识别在其余关卡的覆盖率、更多数字字号的模板覆盖；遮挡仍靠置前抓帧规避。阶段 13/14 已实测
「预览 → 移动 → 恢复 → 单步」「放大 → 恢复」「预检后按下前移动被拒绝」与批次速度不变，
交付范围为 Windows 窗口模式（客户区 ≥ 1024×768 且画布整块在屏内）。未手工标定颜色计数读取框的关卡
（如 Daisy Chain、Slings and Arrows）颜色计数仍读不出来，界面只显示绝对值里已有的 `total`。
