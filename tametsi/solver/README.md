# Tametsi 无猜求解与回放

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

求解器先传播剩余雷数为零或等于未知格数的线索，再检查全盘约束一致性。有基础推导结果时即可返回一批动作。卡住时，求解器用多个可行雷图剔除仍可翻转的格子。剩余格子必须通过「存在一个不同取值」约束无解的检查，才能成为动作。停滞、矛盾、时限及后端错误均返回空动作。HiGHS 返回的雷图还会用整数约束复核。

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
