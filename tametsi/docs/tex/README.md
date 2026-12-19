# Tametsi 求解器的数学结构

[开发文档](../README.md) · [Tametsi 首页](../../README.md) · [English overview](../../README.en.md)

[五页英文 PDF](main.pdf) · [LaTeX 入口](main.tex) · [验证脚本](verify.py) · [参考文献](refs.bib)

## 从第 100 关看棋盘结构

论文第 2 页并列展示 Solomon’s Knot 的[开局](figures/game.png)和[中盘](figures/game_in_solve.png)，下方是同一中盘的[软件预览](figures/software.png)。第 3 页复算了选中的第 19 格。

这关 156 个格子各有一个 ID，邻接表共有 1,040 项。逐项核对后，每条邻接关系都双向存在，所以可以画成 520 条边的无向图。一般布局按文件中的 `EDGES` 原样读取，程序不会自行补反向边。颜色和线索线另用覆盖集合表示，远隔的格子也能属于同一个集合。求解时每条有效线索对应矩阵的一行，每个仍受约束的未知格对应一列。详见[数据结构](sections/01a_topology.tex)。

中盘第 35 格显示 3。剔除已翻开的四个邻格后，方程为 `x19 + x34 + x36 + x49 = 3`。前三轮传播确定 36、34、49 都是雷，第四轮便能推出 19 安全。软件界面记录的 17 面旗都已证实，复算时沿用这一前提。

## 一轮到底在求什么

假设两条线索分别给出 `a+b=1` 和 `a+b+c=1`。任取一个解，可能得到 `a=1, b=0, c=0`。交换 a 和 b 后线索仍然成立，直接照着这个解点击就有风险。两式相减却始终得到 `c=0`，所以 c 可以翻开。求解器要一次找全这样的格子。

1. **把几何变成集合。** 每格一个二元变量，1 表示雷。邻格、斜线、颜色和全盘计数都可以写成某个集合内的变量之和。已翻开的问号只说明本格安全。已翻开的零还说明邻域全安全。见[模型与计数](sections/01_model.tex)。
2. **把已知量代回。** 倒计时加上范围内可见旗数得到绝对总数，再扣除已证实的雷。例如橙色显示 0，有三面旗但只证明了两面，剩余未知量中仍须有一颗雷。只有三面旗都已证实时才能直接翻开其余格。反复应用零和满两条规则，直到没有新增确定值。
3. **找反例。** 在剩余约束上取一个可行解作为基准。每次让另一个合法布局尽量翻转更多待判定格。发生过翻转的格子已证明有两种取值，只从目标函数中移除，仍保留在约束中。若连一个待判定格也无法翻转，剩下的格子就都是确定的。见[推导与证明](sections/02_inference.tex)和[图 4 源码](figures/backbone.tex)。
4. **读入新线索。** 新数字能进一步缩小解集。单轮穷尽只保证找全当前证据能确定的动作。见[复杂度、回放与跨轮推理](sections/03_validation.tex)。

## 对照源码

| 数学步骤 | 实现 |
| --- | --- |
| 格子、覆盖集合和观察 | [model.py](../../solver/model.py) 中的 `BoardTopology`、`Observation` |
| 倒计时换算 | [counts.py](../../live/counts.py) 中的 `normalize` |
| 约束化简和不动点传播 | [deduction.py](../../solver/deduction.py) 中的 `_constraints`、`_reduce`、`_propagate` |
| 稀疏整数模型和反例搜索 | 同文件的 `_IntegerModel.witness`、`_forced_variables`、`solve_round` |
| 离线回放和动作校验 | [offline.py](../../solver/offline.py) 中的 `OfflineBoard` |

## 复现

在仓库根目录运行以下命令。第一条枚举十格例子的全部 1,024 种赋值，核对 6 个可行布局、5 个确定格和 4 次整数求解调用。第三条分别用两种策略回放表 II 中的四关。

```powershell
python -m tametsi.docs.tex.verify
python -m tametsi.docs.tex.verify --screens
python -m tametsi.docs.tex.verify --replay
```

表 II 的代码基线为 `1760bbe`，使用 SciPy 1.13.1。每轮执行全部动作，直到离线棋盘完成。求解器版本或并列最优解的选择可能改变调用次数。回放不含截图、动画、鼠标输入或实机点击前的复核。

`--screens` 需要本机主线布局和识别模板，读取两张游戏截图，检查邻接关系、计数、传播链和动作数。`--replay` 需要游戏安装目录。以上命令均不操作游戏窗口。

在本目录用带 IEEEtran 和 TikZ 的 TeX Live 编译，使用 BibTeX 生成参考文献。

```powershell
pdflatex -interaction=nonstopmode -halt-on-error main.tex
bibtex main
pdflatex -interaction=nonstopmode -halt-on-error main.tex
pdflatex -interaction=nonstopmode -halt-on-error main.tex
```
