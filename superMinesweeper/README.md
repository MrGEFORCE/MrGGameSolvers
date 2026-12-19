# 扫雷自动化与 winmine 大棋盘补丁

**简体中文** · [English](README.en.md) · [全部项目](../README.md)

面向 Windows XP 扫雷 `winmine.exe` 的自动游玩与逆向实验，包含两条互不依赖的自动路线和一套反汇编补丁。

| 目录 | 方式 | 依赖 |
| --- | --- | --- |
| [cv_autosweeper/](cv_autosweeper/) | 后台截图 + 颜色直方图识别，规则与概率求解 | numpy |
| [memory_autosweeper/](memory_autosweeper/) | 直接读进程内存，开局即知全部雷位 | Python 标准库 `ctypes` |
| [winmine_patch/](winmine_patch/) | 反汇编等长补丁，棋盘上限 30×24 → 62×62 | capstone、pefile |
| [ref/](ref/) | 原始参考脚本，仅作对照 | numpy、pywin32、pillow |

```powershell
python -m pip install -r requirements.txt
```

内存自动扫雷和彩蛋只依赖标准库，不装上面这些包也能跑。

两个自动游玩脚本都用后台窗口消息截图和点击，窗口被遮挡、不在前台也能运行，不需要真实鼠标键盘。

## CV 自动扫雷

用 `PrintWindow` 抓客户区，按 16×16 格子的颜色直方图分类数字、旗、问号、未开和踩雷，再用单格规则、子集规则、全局剩余雷数和前沿连通分量枚举求解；没有确定解时按概率挑最安全的格子。

```powershell
python cv_autosweeper/cv_autosweeper.py --dry-run
python cv_autosweeper/cv_autosweeper.py --launch winmine_patch/winmine.exe --games 3
python cv_autosweeper/cv_autosweeper.py --no-guess
```

算法细节见 [算法文档](cv_autosweeper/算法文档.md)。

## 内存自动扫雷

读取目标进程里的宽、高、雷数和棋盘数组，开局时雷位已经写入内存，因此可以只点非雷格，不会踩雷，也不需要图像识别。

```powershell
python memory_autosweeper/memory_autosweeper.py --dry-run
python memory_autosweeper/memory_autosweeper.py --launch winmine_patch/winmine.exe
python memory_autosweeper/memory_autosweeper.py --launch winmine_patch/winmine_bigbrd.exe
```

同目录的 `easter_egg_win.py` 会把当前对局直接改成胜利状态，属于彩蛋。

## 大棋盘补丁

对 `winmine.exe` 做等长静态补丁，把棋盘上限从 30×24 提升到 62×62，不改指令长度，也不需要重定位。

仓库不附带微软的 `winmine.exe`，请先按 [反汇编与补丁注意事项](winmine_patch/反汇编与补丁注意事项.md) 里的地址下载原程序并核对 MD5，然后：

```powershell
python winmine_patch/patch_winmine_bigboard.py   # 生成 winmine_bigbrd.exe
python winmine_patch/verify_runtime.py           # 运行时验证尺寸、雷数和洪水展开
```

补丁脚本只对已知 MD5 的原程序生效，版本不匹配会直接退出。
