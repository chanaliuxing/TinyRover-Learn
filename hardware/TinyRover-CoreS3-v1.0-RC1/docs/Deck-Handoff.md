# 移交到 Steam Deck（2026-12-26）

车主决定：Mac 上的控制、自己走和学习都移到 Deck，由 DeckLead 接手。只用 Wi-Fi：不接网线，不关 Mac 的 AWDL。
分支 `claude/timed-step`。[Deck-Pin](Deck-Pin.md) 仍说明协议和图像差异，但它早于 V17/V18，冲突时以本文和代码为准。

## 为什么现在移

模型看图选方向已在实车上走过：第一轮 9 步，第二轮 4 步，没有撞击记录。第二轮前两次开车都没走成，
因为 Mac 的 Wi-Fi 每分钟约 80 次超过 0.15 秒的停顿，碰到 0.3 秒就触发断线停车。Deck 的停顿没有量过，不能假定更好。

## 先做：量 Deck 到小车的停顿

不动车。心跳往返的中位数、99% 和最大值，以及每分钟超过 150 / 250 / 300 毫秒的间隔数，连量 10 分钟。
Mac 的对照：往返中位 17–21、99% 107–165、最大 144–199 毫秒；心跳间隔最大约 225–420，偶有 1256 毫秒。
如果 Deck 也这样，搬过去不解决问题，先一起想办法，不放宽停车时限。

## 要搬的东西

| 文件（`host/`） | 用途 | 到 Deck 要改什么 |
|---|---|---|
| `station.py` | 签名、收发、落盘 | V17 起支持车端计时的 STEP |
| `mac_preview.py`、`hold_trace.py`、`pairing.py` | `/pad`、`/bench`、`/frame` 控制台 | 已能在 Linux 上启动，见下文。DeckLead 决定直接用它，Deck 网页接到它上面 |
| `self_check.py`、`turn_check.py`、`drive_steps.py` | 按键、测距、角度和停车检查 | 只连本机回环控制台，逻辑不改 |
| `depth_view.py`、`rounds.py` | 看图选方向、自己走 | 需要 torch 和 transformers；Mac GPU 约 0.2 秒看 3 张，Deck 速度未测，超过 1.5 秒会自己拒绝走 |
| `learn.py` | 拼图、评语、学习、跑分 | 只用 numpy 和 Pillow |

深度模型是 Depth Anything V2 Small，不在 Git 里，下载到 Deck 要车主同意。照片和评语也不在 Git 里，是否搬过去由车主定。

## 小车固件

现在是 V18，**主机地址编译时写死成 Mac**，所以只改小车里的配置切不到 Deck。要编一版不带 `--host` 的 V19，
它用 NVS 里保存的主机地址。NVS 里现在是不是 Deck 没有读过，刷之前必须用不显示密钥的办法确认。
V19 顺便修 `upright` 误报，已编译：里面没有 Mac 的局域网地址。没有签名，没有刷。hello 多了 `mirror`（寄存器原始值），`upright` 是否修好要刷后看它。刷机前请车主当次同意。

切换时：

- 用 Wi-Fi 签名升级刷，不用 USB，这样 V19 连不上主机时约 60 秒后会自己退回 V18。试用期间电机锁死。
- NVS 里如果是 Deck，刷之前 Deck 的控制台必须已在运行，并且用同一把配对密钥。此时 Mac 上的 `push` 不带 `--captures`，重试前先跑 `status`。
- 给 Deck 固定局域网地址。确认之后没有自动退路：地址一变小车就连不上，也不能再用 Wi-Fi 升级，只能按住屏幕上方开机重新配对。

## 控制台在 Linux 上

```bash
python host/mac_preview.py --bind <Deck 的局域网 IPv4> --pair-key <仅本人可读的配对文件> --data <SSD 上的目录> --manual-bench
```

控制台只监听 `127.0.0.1:18788`，小车连 `<bind>:8765`。`--bind` 不接受 `0.0.0.0` 或公网地址。只需 `requirements.txt` 里的 aiohttp、numpy、Pillow，不需要 cryptography。
两处只在 Mac 上有效，在 Linux 上自动跳过：提高调度优先级，以及读取 TCP 往返和重传。

2026-12-26 在 Linux ARM64 容器中断网、只读挂载测试：13 个 C++ 测试、10 组 Python 测试、67 项自检、转弯和自己走的测试全过；
控制台能启动，页面返回 200。没有在 x86-64、Deck 或连着小车时试过。

## 深度模型

| 项目 | 值 |
|---|---|
| 来源 | Hugging Face `depth-anything/Depth-Anything-V2-Small-hf`，许可证 Apache-2.0 |
| `model.safetensors` | 99173660 字节，SHA-256 `3152477ce0d8d6978d76b995120de97cb5b928701fd0f817769f59e249a16b70` |
| 输入 | 252×336（高×宽），3 通道 |

可以不用 torch：导出的 ONNX 为 99102314 字节，20 张实拍照片上与原版最大相对差约 1e-5。
只用 onnxruntime 时，Mac CPU 4 线程每张约 0.11 秒，进程内存峰值约 400 MB。Deck 上的速度没有测。
导出文件没有进 Git；`depth_view.Eyes` 目前仍用 torch，等 Deck 的 Wi-Fi 合格后再换。

## 不能变的

- 测距、200 毫秒按住续期、300 毫秒断线、STOP、IMU、认证、防重放都不放宽，不自动重发动作。
- 每一轮都要有人在旁边，模型控制小车要车主当次同意。它不认识人。
- 同一时间只能有一个 station 连小车。切换前 Mac 的服务要停，停之前问车主。
- Deck：不切 SteamOS，全部写 SSD、不写 SD，不影响语音和 Home 服务。不外传密钥、照片、原始日志。

## 分工建议

- **DeckLead**：量停顿；定运行环境和目录；测深度模型在 Deck 上的速度、内存和耗电；把控制台接口接到 Deck 网页；开机自启。
- **TinyRover 会话**：V19 固件；让控制台能在 Linux 上跑并测好；回答协议问题；当老师看每一轮的照片。

完成的标准：Mac 关机时，Deck 重启后自己连上小车，网页有画面，按住能开、松手即停；再由车主同意，走一轮 20 步。
