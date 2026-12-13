# 2B-4 全部实机截图改为区域抓取，优化逐目标读格

在 MrGGameSolvers 工作，阅读 tametsi/docs/ROADMAP_V2.md 的 2B-2、2B-3 实测记录。保留未提交工作，不提交推送，不向游戏发送真实输入。标雷预读保持默认关闭，不改求解器、等待参数、阈值和 GUI 操作流程。保留现有批尾复用与增量识别。

## 本轮新增硬性要求

参考同仓库 shenzhenIO/cv/autoplay.py 第 176、198–220 行。深圳纸牌复用 mss.mss()，在 frame() 中明确传入 left、top、width、height，操作前后检查焦点，结束时 close()。本机 mss 10.1.0 的 Windows 后端直接按此矩形 BitBlt。只借鉴区域抓取和资源管理，不修改深圳纸牌，不照搬它的窗口外框、固定尺寸或 BGR 通道。

Tametsi 所有实机入口都不得先抓全屏或虚拟桌面再裁剪，包括初始化、连接、绑定、预览、单步、F9、执行前重验、probe、反馈轮询、批尾、重试、胜利、切关和 CLI。异常回退、测试和基准也不得重新启用全屏抓取。离线 PNG 读取及 GUI 自身渲染导出不受影响。

## 定位和测量

从 live/run.py 的 LiveBackend.probe 跟踪 capture_canvas、victory_visible、read_tile、frame_background。13:44 和 14:20 各三局均调用 715 次 probe，抓图与读格合计分别 36.30 和 47.64 秒。当前 probe_capture、probe_read 也包含部分窗口检查与胜利检测。拆分前后台核对、真实抓图、转换、胜利判断、背景统计、目标采样、分类与 OCR，记录次数、P50/P95、总耗时和回退原因。不要把嵌套耗时相加。

## 实施

1. 在 tametsi/live/window.py 将 capture_client 与 capture_canvas 的两处 ImageGrab.grab 统一替换为共享区域抓取函数，优先 mss，补充 live/requirements.txt 并检查顶层安装入口及 README。capture_client 仅用 current.client_origin 和 client_size，capture_canvas 用 geometry.screen_rect，宽高为右减左、下减上。保持现有签名、几何核对、计时和异常语义。按抓图线程复用并在所属线程释放资源，不跨线程共用句柄。将 BGRA 转成独立、C 连续的 uint8 RGB 数组，避免下一帧覆盖。保留多屏负坐标、DPI、画布偏移、尺寸变化、遮挡与越界保护。失败时仅允许同矩形的区域后端或抛出 WindowError 停止派发。禁止 ImageGrab.grab(bbox=...) 回退，本机 Pillow 会先抓整屏。不要用 monitors[0] 或整块显示器代替请求矩形。
2. read_tile 未传背景色时会对全画布打包 RGB 并 np.unique。优先做等价快路，例如用前一背景作候选，在当前帧快速精确统计该 RGB 的像素数，严格过半时必为众数，否则走原算法。测实际开销，保留平票语义。也可复用同一目标未变时的可信读数，必须核对当前像素、背景及所有识别依赖，不直接信任旧帧。不得用局部格子主色替代全局背景。

## 验收

- 每动作仍有新画面与按下前检查。保留焦点、窗口、身份、可见性、胜利、取消、连开跳过、已标旗跳过、悬停和批尾确认。不能盲发、重发或缩短等待。
- 用模拟抓图后端断言两入口真正请求的矩形，覆盖客户区大于画布、非零偏移、负坐标、RGB 红蓝通道、连续帧所有权、异常退出及重建。越界或尺寸无效时不得抓图。让测试中的 ImageGrab.grab 一旦被调用就失败，检查整个 tametsi 实机路径无旁路。验收要给出底层请求区域证据，不能仅检查输出尺寸。
- 有序回放对比目标读数、派发/跳过/暂停决定和终态；覆盖背景切换、平票、连开、RESET、撤旗、胜利白底、窗口移动、负坐标、缓存覆盖与资源释放。提供只读实机基准或 F9 对照方式，说明离线与实机验证边界。根目录设 QT_QPA_PLATFORM=offscreen，分别运行 python -B -X utf8 -m unittest discover -s tametsi/live -t . 以及 solver、gui 同类命令。
- 区域截图始终启用。仅为背景统计快路提供独立开关，同版对照 X894、X895、X896。记录抓图区域尺寸、次数、耗时、点击间隔、首击延迟、每局秒数、实际点击数、漏点与回退。旧截图路径仅引用历史日志。更新路线图并交付测试、已知限制和复测步骤。
