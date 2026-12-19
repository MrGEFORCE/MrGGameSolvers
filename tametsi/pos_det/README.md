# Tametsi 位置检测前置模块（pos_det）

[Tametsi 首页](../README.md) · [开发文档](../docs/README.md) · [English overview](../README.en.md)

从 Tametsi 的 `.puz` 文件构建**棋盘几何**与**线索拓扑**，并生成可离线打开的调试 HTML。

本模块只负责：文件解析、几何模型、调试渲染。
窗口匹配、OCR、自动点击和求解留给后续模块；`cmp/` 是只读的对照仓库，未做任何修改。

仅使用 Python 标准库，无需安装依赖（Python 3.10+）。

## 运行

在仓库根目录：

```powershell
# 渲染调试页（默认输出到 tametsi/pos_det/output/<文件名>.html）
python -m tametsi.pos_det render "F:\game\steam\steamapps\common\Tametsi\puzzles\2018_01_15_A.puz"

# 自定义输出路径
python -m tametsi.pos_det render "F:\game\steam\steamapps\common\Tametsi\puzzles\2018_01_30_A.puz" -o tametsi/pos_det/output/girih.html

# 附带答案层（HAS_MINE），输出为 <文件名>.answers.html
python -m tametsi.pos_det render "F:\game\steam\steamapps\common\Tametsi\puzzles\2018_05_05_C.puz" --answers

# 批量校验整个安装目录
python -m tametsi.pos_det validate "F:\game\steam\steamapps\common\Tametsi\puzzles"
```

也可以先进入 `tametsi/`，再用 `python -m pos_det ...`。

渲染产物和答案图都写在 `tametsi/pos_det/output/`（已在 `.gitignore` 中排除），不会进入仓库。

## 调试图功能

- 真实多边形绘制，整板统一 `translate` + `scale` 适配视口（窗口尺寸变化会重新适配）。
- 未翻开格按颜色组填色；已翻开格显示开局邻雷数字，`SECRET` 已翻开格保留 `?`。
- 颜色组在右侧图例中显示雷数；线索线按 `TEXT_LOCATION` / `TEXT_ROTATION` / `TEXT_SIZE_FACTOR` 绘制标签。
- 鼠标移动：左下角同时显示**文件源坐标**与**渲染坐标**，以及命中格 ID 或“格间空隙（无命中）”。
- 点击格子：高亮它的 `EDGES` 邻居，右栏列出邻居 ID、`POS`、棋盘顶点与所属颜色组/线索线。
- 点击颜色组或线索线：高亮其 `IDS` 覆盖的格子；`BENT` 线索同样只高亮覆盖格。
- 开关：显示全部格子 ID、显示棋盘顶点（检查坐标对齐）、答案层（`--answers` 生成后才可勾选）。

## 坐标约定

- 文件中的 `POS` 与 `POINTS` 都是**源坐标**，Tametsi 自己会整体缩放，这里不做任何预缩放。
- 棋盘顶点 = `POS + 局部顶点`，全程用浮点数保留源坐标精度。
- `X_SCALING` / `Y_SCALING` 按格式文档只影响边框类渲染参数，**不**再乘到棋盘多边形上。
  它们仍按格保存，供后续渲染使用。
- 页面渲染变换：`render = (tx + scale * source_x, ty + scale * source_y)`；
  左下角状态栏直接给出这两个坐标系下的读数，右栏给出当前 `scale` / `translate`。
- 真实文件里的 `TEXT_ROTATION` 以弧度存储（如 `0.5236` 即 30°），与格式文档写的“角度”不一致。
  解析时原样保存，渲染时自适应：`|值| <= 2π` 视为弧度，否则视为角度。
- 视图包围盒 = 棋盘包围盒 ∪ 线索标签锚点。部分关卡的标签本来就落在棋盘外留白处，
  因此适配视口时会把标签一起纳入。

## 公开接口

```python
from tametsi.pos_det import load_puzzle, parse_puzzle, render_file, validate_directory

puzzle = load_puzzle(path)          # 传文本用 parse_puzzle(text)
puzzle.id, puzzle.title             # 原始 ID 与标题
puzzle.tiles                        # tuple[Tile]

tile = puzzle.tile("7")
tile.pos                            # 源坐标 (x, y)
tile.local_polygon                  # 局部顶点（浮点）
tile.board_polygon                  # POS + 局部顶点
tile.edges                          # EDGES 邻接 ID（原始顺序）
tile.revealed / tile.has_mine / tile.secret / tile.small_tile
tile.x_scaling / tile.y_scaling

puzzle.neighbors("7")               # 按 EDGES 解析出的邻格
puzzle.color_group_of("7")          # ColorGroup | None
puzzle.clue_lines_covering("7")     # 覆盖该格的线索线
puzzle.geometry.bounds              # (min_x, min_y, max_x, max_y)
puzzle.hit_test(x, y)               # -> Tile | None，格间空隙为 None
puzzle.geometry.contains("7", x, y) # 单格命中判断
puzzle.opening_hint("7")            # 开局数字：已翻开且非雷/非问号才有值
puzzle.mine_count(ids)              # 给定 ID 集合的雷数（仅用于线索/答案层）

puzzle.color_groups                 # ColorGroup(ids, color, is_dark, covered_ids)
puzzle.clue_lines                   # ClueLine(ids, text_location, text_rotation,
                                    #           text_size_factor, bent, covered_ids)

render_file(path, out=None, show_answers=False)
validate_directory(dir)             # -> list[FileReport]
```

约定：

- 邻接只认 `EDGES`；线索覆盖只认 `IDS`，与邻接、`IDS` 排列顺序无关。
- `ids` 保留文件原始顺序；`covered_ids` 是去重且存在于图中的覆盖集合，渲染与计数都用它。
- 几何模型只依赖 `board_polygon`，不读取雷位，因此几何与线索覆盖可以独立于 `HAS_MINE` 使用。
- 重复格子 ID 会保留在 `warnings` 中，索引取第一次出现的格子；`EDGES` 指向未知 ID 时
  `neighbors()` 会忽略，`validate` 会报告。

## 验证结果

批量校验安装目录的 60 个 `.puz`：

```
汇总: 60/60 文件解析成功, 12354 格, 132 颜色组, 602 线索线, 0 条问题, 0 个文件未通过
```

检查项：重复格子 ID、`EDGES` 引用、颜色组/线索线 `IDS` 引用、`POINTS` 顶点格式
（坐标数量为偶数、至少 3 个顶点、全部为有限浮点）、多边形面积与全局包围盒。
60 个文件也全部完成默认视图与答案层渲染（共 120 个 HTML，最大 303 KB）。

三张验收图（`output/` 下同时保留默认页与答案页）：

| 文件 | 标题 | 格数 | 线索线 | 备注 |
| --- | --- | --- | --- | --- |
| `2018_01_15_A.puz` | Combination Lock IV | 81 | 18（0 条 BENT） | 方格棋盘，行/列标签位于棋盘外留白 |
| `2018_01_30_A.puz` | Girih I | 131 | 0 | 异形拼贴，10/6 边形混合，131 格全部带 `X/Y_SCALING` |
| `2018_05_05_C.puz` | Menger Sponge | 243 | 12（全部 BENT） | 旋转立方体拼贴，标签按 0°/30° 旋转 |

几何与命中验证（每张图独立执行）：

- 81 / 131 / 243 个格子的包围盒中心**全部**命中原格，0 个误命中。
- 所有棋盘顶点都能命中某个格子（共用顶点不会掉进空隙）。
- 在包围盒内各随机采样 20000 点：方格图（格子间约 3.6 单位缝隙）约 9.1% 落在空隙，
  两张异形图分别约 29.5% / 31.8%；所有返回 `None` 的采样点都确实不在任何多边形内（假空隙 0）。
- 线索标签计数与覆盖格雷数一致；`covered_ids` 覆盖数、颜色组雷数（BLUE 12 / INDIGO 17 /
  GREY 9，总计 38）与文件一致。
- 页面交互实测：选中格子高亮邻居 7 个（与该格 `EDGES` 数一致）；选中 `BENT` 线索线高亮 18 个
  覆盖格并显示锚点；选中颜色组高亮 64 格；答案层显示 77 个雷标；浏览器控制台无报错。

## 文件结构

```
tametsi/pos_det/
  parser.py      # .puz -> Puzzle / Tile / ColorGroup / ClueLine
  geometry.py    # 多边形包围盒、点命中、BoardGeometry
  render.py      # 单文件离线 HTML 调试图
  validate.py    # 批量结构校验
  cli.py         # render / validate 子命令
  __main__.py    # python -m tametsi.pos_det
  requirements.txt
  output/        # 本地渲染产物（git 忽略）
```
