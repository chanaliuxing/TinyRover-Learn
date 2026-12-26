# 供 Deck 锁定的基线（相对 fec654b）

Deck 用 `station.Station`，首次切换只走单连接，图像为 RGB。Mac 控制台（`mac_*.py`、`hold_trace.py`）不是 Deck 的依赖。所有结果都是离线测试，未在 Deck 或实车验证。

## 行为变化

| 项目 | fec654b | 本基线 |
|---|---|---|
| 图像 | 只收灰度 | 320×240 JPEG，`L` 和 `RGB` 都收，原样落盘；帧记录多一个 `jpeg_mode`，由主机写入 |
| hello 新字段 | 无 | `video_hint`、`video_channel`、`ota`、`trial`、`panic`。不认识可忽略 |
| 遥测新字段 | 无 | 充电与供电、背光、`fb_us` 等耗时、`video_ms`、`link_events`、`last_disconnect`、`disconnect_history`。头部上限仍为 7600 字节 |
| 主机下发 | 八字段 | 不变 |
| HB 的 arm 字段 | 固件不使用 | 高 16 位是图像选项：`0x5452` 限速，`0x5453` 改走 `/video`。基类 Station 平时发 0；OTA 试运行时发该帧的 arm，它从 0 累加，实际到不了这个范围。结果都是单连接和全速图像。其他主机也必须让高 16 位为 0 |
| HB 节奏 | 90 ms | 90 ms，可由 `heartbeat_period()` 覆盖。仅 `trial=1` 的 OTA 试运行会提前发带帧号的 HB |
| Gate | LOCK、LOCAL、REMOTE、WEB_BENCH | 多 `BODY_CAL`，只能在车上进入，主机不能下发。Gate 内的 HOLD、REL、STOP、HB 规则未改 |
| 车端锁定 | 无 | OTA 期间或车上打开 CAL 页时，HOLD、REL、MOVE 一律回 `locked`。单连接的遥测仍显示 WEB_BENCH，看不出原因，主机应把连续的 `locked` 提示给用户 |
| 重连 | 关闭后约 2.3 s 重试 | 3.5 s 没有 HB，或 15 s 没有首个 HB，就断开重连；重试间隔 1、2、4、8、15 s。主机停顿超过 3.5 s 会使本轮没有 DONE |
| 截止时间 | HOLD 200 ms、HB 300 ms、冷却 200 ms、图像 280 ms | 全部不变 |
| 车端单次发送等待 | 120 ms | 500 ms。独立安全任务的截止时间不受影响 |

## policy.py 与 train.py：重做 patch 时保留

- `policy.camera_rotation`：`camera_mount == "inverted"` 返回 0。与 manual-drive.patch 中的改动相同，那一段可以删去。
- `train.examples`：`label_class == "human_drive"` 的片段可以含 WEB_BENCH，且只用 `labels.json`。必须保留两条限制：`route_role` 只能是 `train`、`old`、`new` 且与 split 一致；含 `BODY_CAL` 动作的片段一律排除，检查在只保留 frame 行之前进行。manual-drive.patch 的同一段没有这两条限制，以本基线为准。Deck 采集端目前没有写 `route_role`（a88f43f 的 `tinyrover_drive_capture.py`），所以现有人工驾驶片段会全部被跳过。`collect()` 不处理已有 DONE 的片段，只改写入端不够，旧片段还需迁移或重建。
- `train.examples` 的每行新增 `color`，值为 `L` 或 `RGB`。

## 摄像头方向

小车倒装，V16 原图已是正的，但设备名以 `Rover-` 开头会按 180° 处理，规则基线的左右也随之对调。固件不报告安装方向。

- 默认版：启动 station 时加 `--camera-mount inverted`，它写入 `run.json`。
- manual-drive 版：patch 自己会写同一个值，不必再加。

## 模型输入

落盘的始终是原图，只在模型入口转换：

- 线性基线 `policy.features` 转灰度，两种图都能用。
- CNN `donkey_replay.preprocess` 转 RGB，灰度图得到三个相同通道。训练和影子预测都用这个函数。

旧灰度片段和新 RGB 片段**不能混用**：色彩分布不同。`validate_capture_scope` 遇到两种混合会报错，线性训练和 CNN 数据集都会经过它。旧片段没有 `jpeg_mode`，按灰度处理。报错期间 `donkey_queue.py watch` 不处理任何任务，包括已排队的。只有方向标记不同的灰度片段可以同用。

RGB 请用新的采集目录，并在 `context.json` 用新的 `profile`。`capture_scope` 的摘要没有改，所以只换目录不换 `profile`，队列仍会拿旧灰度候选作为起点。更换锁定版本后，`freeze` 会计入源码摘要：未完成的旧任务以 `inputs_changed` 结束，相同数据会重新排队；线性训练也会重算一次。

旧灰度模型能对 RGB 运行，但效果没有评估过，不能当作已验收。

## REL 后紧跟 STOP

`tests/rel_stop.cpp` 用真实 Gate 固定：REL 停车，STOP 锁定并使 arm 加一。旧 arm 的迟到 HOLD 得到 `locked`。下一次 HB 恢复 WEB_BENCH，手势号从头计，所以隔离靠 arm，不靠手势号。新按下须用新 arm，并等满从 REL 起算的 200 ms；期间得到 `busy`，不占用手势号，也不会自动启动。

## 续按节奏

模型按 TCP 丢一个包、等三个后续包才补发。逐个位置各丢一包的中断数：

| 单程延迟 | HOLD 50 / HB 90 | HOLD 25 / HB 45 |
|---|---|---|
| 5–20 ms | 0/52 | 0/114 |
| 25 ms | 29/52 | 0/114 |
| 30 ms | 33/52 | 0/114 |
| 40 ms | 39/52 | 0/114 |

往返约 50 ms 以上时，旧节奏才容易因一个丢包中断。Deck 的实际往返时间未测，应先测再决定。REL 丢失时两种节奏都靠 200 ms 截止停车。

## Linux 运行

需要 C++17 编译器和 `requirements.txt`，只用回环，不读配对密钥：

```bash
cd hardware/TinyRover-CoreS3-v1.0-RC1
g++ -std=c++17 tests/rel_stop.cpp -o /tmp/rel_stop && /tmp/rel_stop
g++ -std=c++17 tests/hold_burst.cpp -o /tmp/hold_burst && /tmp/hold_burst
CXX=g++ python -m unittest discover -s tests -p test_deck_station.py
```

接入 Deck 自己的发送端：`tests/real_gate.py` 的 `RealRover(fixture, one_way, every)` 需要 fixture 提供 `tmp`、`ws`、`emit()`、`pad_ack()`，用法见 `RealGateLink`。

## 限制

- 截断但末尾仍有 `FFD9` 的 JPEG，Pillow 会补灰并接受。传输中的改动由 HMAC 拒绝；缺少 `FFD9` 的截断会拒绝。
- 固件不带 `--host` 可以编译，改用 NVS 中的主机地址。没有刷写。切换前须确认 NVS 配对的是 Deck，并先装好能收 RGB 的 station。
