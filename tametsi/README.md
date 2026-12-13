# Tametsi 求解器

Windows 桌面工具，支持推理预览、单步执行、自动完成当前关卡和主线连续推进。当前版本已做逐关增量回测，最后几次修复后尚未从头重跑全部关卡。

## 启动

在仓库根目录使用 Python 3.10 或更高版本运行以下命令。

```powershell
python -m pip install -r tametsi/requirements.txt
python -m tametsi.gui
```

首次使用需要本机安装 Tametsi。主线布局可在界面中从游戏重建，额外关直接读取安装目录里的关卡文件。新环境还需要按[实机识别说明](live/README.md)中的 `learn` 步骤准备数字模板。

进入棋盘后连接窗口，选择并绑定关卡，先预览计划。确认识别正常后可单步执行或自动运行。主线使用全局 **F9** 启停连续推进，执行期间请保持游戏在前台。

## 目录

- [gui](gui/README.md) 提供 PySide6 界面、推理高亮和历史回放。
- [live](live/README.md) 负责关卡加载、标定、识别和点击确认。
- [pos_det](pos_det/README.md) 解析几何与邻接关系，支持独立渲染。
- [solver](solver/README.md) 根据棋盘观察和约束推导动作。

本机截图、数字模板、标定、布局缓存和回测轨迹保存在各模块的 `.local-data/` 或 `output/` 中。参考仓库 `cmp/` 仅供开发对照。以上内容均不随源码提交。
