# Tametsi 无猜求解与回放

[Tametsi 首页](../README.md) · [开发文档](../docs/README.md) · [English overview](../README.en.md)

在仓库根目录运行。使用 Python 3.10+ 和 SciPy 的 HiGHS 整数求解器。

```powershell
python -m pip install -r tametsi/solver/requirements.txt
python -m tametsi.solver replay "F:\game\steam\steamapps\common\Tametsi\puzzles\2018_05_05_C.puz"
```

`--json <路径>` 写出开局观察、每轮确认的动作与新观察。`--time-limit <秒数>` 设置每轮证明时限，默认 15 秒。关卡得到确认完成时退出码为 `0`，其他状态为 `1`。回放模拟翻格后出现的数字，并逐一校验翻格和标雷。

## 接口

`solve_round(topology, observation)` 返回状态、诊断和本轮可执行动作。两种输入都可以独立于 `.puz` 构造。

- `BoardTopology` 使用稳定的字符串格子 ID、邻接和命名的线索范围。线索范围可以对应颜色组、线索线或全盘。
- `Observation.open_clues` 映射已翻开格到绝对邻雷数。`0` 表示零雷，`None` 表示已翻开的问号。未翻开的格子省略。
- `Observation.clue_counts` 映射当前已读到的线索 ID 到绝对雷数。每个数字包含该范围内已证实的雷。如果界面开启倒计数，识别适配器应先换算回绝对雷数。
- `Observation.confirmed_mines` 收录有独立证据的雷。玩家旗标本身只作为界面操作状态。

求解器先传播剩余雷数为零或等于未知格数的线索，再检查全盘约束一致性。传播之后**无论是否有收获**，都对残余整数约束继续做强制性证明（第二阶段的默认策略 `strategy="complete"`）：先用一次可行解做基线，再逐个未知变量排除「取值与基线相反」的可行解，剩下取值恒定的格子即为本轮动作。完整的含义是同一份公开观察下所有合法雷图中取值恒定的未知格都会输出，存在两种取值的格子不输出；没有被任何约束覆盖的自由格不会被某个可行解固定。旧行为保留为显式对照 `strategy="legacy"`（传播有动作就跳过强制性证明），只用于离线对照与历史轨迹复算。停滞、矛盾、时限及后端错误均返回空动作，绝不返回部分结果。HiGHS 返回的雷图还会用整数约束复核。

`RoundResult` 同时带诊断计数（`propagation_actions`、`exact_actions`、`frontier_tiles`、`model_calls`）与分段毫秒耗时 `stages_ms`（`constraints / propagate / model_build / feasibility / forced`，各段互不重叠、可直接相加）。这些字段 `compare=False`，不影响同一观察的两次求解互相等值。同帧旧/新策略对照见 `python -m tametsi.live.bench`。

## 回放循环

`run_replay(adapter)` 从 `observe()` 读取快照，将已证明的一批动作交给 `apply()`，再用新快照确认实际的翻格、标雷和数字。确认失败会停止回放。末轮还需适配器通过 `completed()` 确认胜利。`offline.OfflineBoard` 从 `.puz` 首次暴露开局线索，之后按动作提供新信息。该适配器内的雷位用于模拟游戏和核对动作。

## 本机验证

使用 SciPy 1.13.1，每轮时限 5 秒。安装目录的 60 个额外关卡全部离线完成，共 1,104 轮，含解析耗时 11.529 秒。单关耗时中位数 0.116 秒，最长 1.660 秒。

| 关卡 | 轮数 | 耗时 |
| --- | ---: | ---: |
| Combination Lock IV | 13 | 0.087 秒 |
| Girih I | 29 | 0.079 秒 |
| Menger Sponge | 17 | 0.246 秒 |

```powershell
python -m unittest tametsi.solver.test_solver -v
```
