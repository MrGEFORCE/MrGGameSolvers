# CUDA 阶段一：1,434 局历史正确性回归

在 RTX 5060 Ti 8 GB（WDDM、驱动 616.64）上用 CUDA 12.8.61、`sm_120` 构建 `cuda_batch_prover`。以 `case_id` 匹配 [CPU 终版实验](../20261209-205500-final-math-perf/README.md) 的 1,434 个开局。GPU 使用 64 个动态槽、每槽 `2^22` 个深度表条目和最多 1,024 父节点的切片，超过 2,000,000 条目的局迁回 CPU。单局 CPU 使用 8 个工作线程，预算 120 秒。

| 结果 | 局数 |
| --- | ---: |
| GPU 完成最优性证明 | 1,316 |
| GPU 迁出，CPU 补完最优性证明 | 69 |
| CPU 首解阶段穷尽无解 | 49 |
| 与 CPU 历史基准偏差 | 0 |
| 独立回放通过的获胜路径 | 1,385 / 1,385 |

首次运行保存 587 局后应用户要求暂停。续跑补齐剩余 847 局，用时 186.617 秒（批次墙钟）；该段发出 168,912 次搜索切片，最长搜索 kernel 7.325 ms，CUDA 初始化 98.7 ms。显式设备缓冲共分配 4,297,412,612 字节（约 4.002 GiB）。续跑记录的 59 次迁出均因达到条目阈值。完整历史库没有单次不中断的墙钟计量，故不据此给出 1,434 局的批次加速比。

原始输入、首次输出、续跑输出及合并核验结果在 `.local-data/experiments/20261211-001000-cuda-stage1/`，分别为 `history_inputs.jsonl`、`history-gpu.jsonl`、`history-gpu-resume.jsonl`、`history-combined.jsonl` 和 `history-summary.json`。`history-gpu-resume.stderr` 包含 CUDA 计时和设备缓冲统计。可执行文件 SHA-256 为 `e46f47cd7bdca07b9963ba4683990ee784c546d7a8931e6eea9ccd497c918eea`。
