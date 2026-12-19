# Tametsi 开发文档

[使用说明](../README.md) · [English overview](../README.en.md) · [GUI 与 F9 连续推进](../gui/README.md) · [实机识别与诊断](../live/README.md)

## 求解器数学原理

[英文双栏论文](tex/main.pdf) · [中文导读、源码与复现步骤](tex/README.md)

## 路线图

- [第一轮](ROADMAP.md) 记录从几何建模、求解、实机识别到单步与自动操作的开发过程。
- [第二轮](ROADMAP_V2.md) 记录求解覆盖率、性能测量、增量识别、推理展示和 Extra 连续推进的实现与复验。

## 阶段提示词归档

下表按开发顺序保留原任务范围、验收要求和当时的限制。部分任务引用本机截图、日志或旧版本行为。查当前用法请看对应模块的 README，查实测结论请看路线图中该阶段的复验记录。

| 阶段 | 任务 |
| --- | --- |
| 1 | [穷尽当前帧的确定动作并测量耗时](prompts/PHASE_1_PROMPT.md) |
| 2A | [缩短计划到首击的等待](prompts/PHASE_2A_PROMPT.md) · [Weave 终局复核](prompts/PHASE_2A_FOLLOWUP.md) |
| 2B-1 | [复用批尾快照](prompts/PHASE_2B1_PROMPT.md) |
| 2B-2 | [逐格增量识别](prompts/PHASE_2B2_PROMPT.md) |
| 2B-3 | [标雷期间提前识别](prompts/PHASE_2B3_PROMPT.md) |
| 2B-4 | [区域截图与逐目标读格](prompts/PHASE_2B4_PROMPT.md) |
| 2C | [单步解释和约束视图](prompts/PHASE_2C_PROMPT.md) |
| 3A | [标题评分复用与背景色统计](prompts/PHASE_3A_PROMPT.md) |
| 4A | [从主线 100 连续推进 Extra](prompts/PHASE_4A_PROMPT.md) |
