# Hexologic 求解器

**简体中文** · [English](README.en.md) · [全部项目](../README.md)

从一张 Hexologic 游戏截图出发，识别格子、链接色、固定点、比较符号和目标数字，转成整数线性约束，再用 cvxpy 求出每格取值，并输出标注图与答案图。

识别细节见 [识别.md](识别.md)，求解模板见 [solver.py](solver.py)。

## 能力

| 环节 | 内容 |
| --- | --- |
| 格子识别 | 由连通域估计六边形格心与格距，点顶/平顶都按格心处理 |
| 变量合并 | 同色描边格取值相同，合并为一个变量 |
| 固定格 | 白点个数即格子值，作为常数 |
| 比较符号 | `=`、`<`、`>` 及旋转后的 `V`/`∧`，比较直线两侧连续格段 |
| 目标数字 | OCR 识别，支持多位数 |
| 求解 | 整数线性约束，按 HIGHS → MOSEK → ECOS_BB 选择可用求解器 |
| 输出 | 标注图、答案渲染图、识别结果 JSON |

## 环境

Python 3.12，依赖：

```powershell
python -m pip install -r requirements.txt
```

`highspy` 用于给 cvxpy 提供开源 MIP 求解器，推荐安装；有 MOSEK 授权也可以直接用。

## 用法

在该目录下运行：

```powershell
python hexologic.py games/h81.png
python hexologic.py games/h81.png --json out/h81.json --overlay out/h81_solved.png
python hexologic.py games/h81.png --annotate
python hexologic.py games/h81.png --no-solve
```

- `--annotate` 把识别结果画回原图，默认写到图片同级的 `out/<图名>_annotated.png`。
- `--overlay` 渲染求解结果，不写路径时同样落在 `out/`。
- `--no-solve` 只识别并生成约束。
- `--objective zero|sum` 控制多解时的取解方式，默认只求可行解。

## 目录

| 路径 | 说明 |
| --- | --- |
| [hexologic.py](hexologic.py) | 识别入口 `extract(path)`、约束生成和渲染 |
| [solver.py](solver.py) | 整数线性约束求解模板（cvxpy） |
| [digit_templates.npz](digit_templates.npz) | 数字 OCR 模板 |
| [识别.md](识别.md) | 识别流程与实现细节 |
| `games/` | 28 张测试牌局截图，用于识别与回归 |

`games/` 下的截图是游戏画面，只用于测试；识别和求解产物写入 `out/`，由 Git 忽略。
