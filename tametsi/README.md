# Tametsi 求解器

**简体中文** · [English](README.en.md) · [全部项目](../README.md)

Windows 桌面工具，支持推理预览、单步执行，以及主线和 Extra 连续推进。

## 启动

在仓库根目录使用 Python 3.10 或更高版本运行以下命令。

```powershell
python -m pip install -r tametsi/requirements.txt
python -m tametsi.gui
```

首次使用需要本机安装 Tametsi。主线布局可在界面中从游戏重建，额外关直接读取安装目录里的关卡文件。新环境还需要按[实机识别说明](live/README.md)中的 `learn` 步骤准备数字模板。

进入棋盘后连接窗口，选择并绑定关卡，先预览计划。确认识别正常后可单步执行，或用全局 **F9** 启停连续推进。执行期间请保持游戏在前台。主线第 100 关完成后会转入 Extra。若直接从 Extra 启动，请按提示输入当前关卡的行、列，均从 1 开始。选关坐标按 1024×768 游戏画布设置。

从 Extra 开始时，程序按 10 行 6 列的菜单逐行推进，完成最后一关后停止。预览中的绿色描边表示可安全翻开，红色描边表示应标为雷。

![第 100 关的求解器预览](docs/tex/figures/software.png)

## 求解原理

[英文论文](docs/tex/main.pdf)以第 100 关为例，从邻接表推导第 19 格为何安全。求解器先传播计数约束，再用整数规划找出所有合法雷图中取值相同的格子。当前线索不足以确定下一步时，程序会停下。

在仓库根目录运行 `python -m tametsi.docs.tex.verify`，可用十格示例检查推理结果。截图复算和离线实验见[中文导读与复现说明](docs/tex/README.md)。

## 目录

- [gui](gui/README.md) 提供 PySide6 界面、推理高亮和历史回放。
- [live](live/README.md) 负责关卡加载、标定、识别和点击确认。
- [pos_det](pos_det/README.md) 解析几何与邻接关系，支持独立渲染。
- [solver](solver/README.md) 根据棋盘观察和约束推导动作。
- [开发文档](docs/README.md) 收录两轮路线图、验收记录和阶段提示词。

本机截图、数字模板、标定、布局缓存和回测轨迹保存在各模块的 `.local-data/` 或 `output/` 中。参考仓库 `cmp/` 仅供开发对照。以上内容均不随源码提交。
