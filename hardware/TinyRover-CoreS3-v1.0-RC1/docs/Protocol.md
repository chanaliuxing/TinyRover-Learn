# 车端与主机之间的消息

## 一个连接的生命周期

CoreS3 是 WebSocket 客户端，目标为 ws://主机IPv4:8765/rover 。一台主机同时接受一辆车。配网只在 SETUP 进行，正常启动后网页控制台位于主机回环 8787，和旧版车端 HTTP API 不兼容。旧版 BLE 方向控制已取消。重新连接、重新上电都要在车上重新 ARM。连接建立时车端发送 hello，主机验签后约每 90 ms 发送 HB，固件收到有效心跳后发送画面。首次无心跳不开始传图。

局域网使用 ws 明文，二进制包加 HMAC-SHA256，密钥为 32 个小写十六进制字符的 ASCII 字节。不能保证保密或防止网络堵塞。不要把摄像头对准敏感内容。只在隔离且可信的家庭网络测试。密钥和家庭密码在 NVS 内没有闪存加密。Wi-Fi 热点与 BLE 配置仅在 SETUP 开放。网页、终端和固件都不得包含云提供商密钥。

## 消息格式

双方每条消息都在原始内容前放 32 字节 HMAC，覆盖其后全部字节。车端内容是 UTF-8 单行 JSON、一个 LF 和仅 frame 含有的灰度 JPEG。最大收包 74000 字节。主机内容是空格分隔 ASCII，无尾部换行，共八个字段。下面是一条去掉消息鉴别码的示例。

```text
715 41 MOVE 203 5 FL 120 280
```

依次为 session、串行号、HB/MOVE/STOP、原图序号、arm 代次、动作、脉冲毫秒、图像 TTL 毫秒。会话与 ARM 是不同的。错误会话、旧串行号、错误签名无执行。STOP 可无对应帧。9 类为 STOP / F / B / L / R / FL / FR / BL / BR。F+B 与 L+R 无编码。HB 不续期 ARM。每次执行后清空可引用的旧帧。不可重发旧动作来弥补网络抖动。

| 记录 | 内容及语义 |
|---|---|
| hello | v=1、device、epoch（本次开机）、session（本次连接）、camera 初始化状态 |
| frame / state | 同一批遥测，frame 携图，state 在没有新图时只报告状态。seq 是已提交发送的图像编号，未编码或入队前丢掉的画面不计入 seq |
| capture_us / send_us / ms | 帧驱动给出的时间、序列化时刻与设备毫秒。前两个是本次启动的微秒，ms 为 uint32 回绕计数。state 无采集时间 |
| front / rear / sonar | [毫米,设备毫秒]，无效距离为 -1。ToF 时间为读取时刻，超声波记触发时刻。近距超声波可否决前进，不能代替缺失的 ToF |
| imu | 自上次传送以来最近 32 个 [毫秒,ax,ay,az,gx,gy,gz]，单位 g、度/秒。imu_drop 为环形缓冲溢出的样本数，imu_total 为累计有效样本。未上传区间不补造 |
| hit / tilt | 装车后约 50 个静止样本确定参考重力。模长 >2.2 g 或 <0.28 g 标记异常，相对参考方向偏转约 60° 标记姿态异常。保留约 1 秒。急加速、颠簸和翻转都可能误判。hit_ms、tilt_ms 指最近一次超阈值时间 |
| light / env / battery | [CH0,CH1,接近原始值,毫秒]，不是 lux/mm。[温度×100,相对湿度×100,毫秒]。无数据时环境时间为 0，湿度 -1。[板载电池百分比,毫伏] 与原车电池不同，负数或异常值按缺失处理 |
| ack | serial、seq、id、rx_us、result。accepted 表示软件开始脉冲，complete 在后续遥测的 why，均不代表车轮已经实际移动 |
| id / arm / active / last / action_seq / start / end | 本次开机脉冲编号、授权代次、当前输出、最近动作、动作来源帧、本次开始与最近一次释放的设备毫秒。执行中 end 可能属于前次动作 |
| cmd / prediction / teacher / label | 人工或模型下发、候选预测、云端建议、人工应停标注。来源和结果独立保存。模型输出不自动变成人工正确标签 |

## 时效与回放

时间换算使用最近 2 秒心跳中最小往返时延的样本，主机发送和收到确认的单调时钟中点减去设备接收时刻得到偏移，误差估计为半个往返加 2 ms 加样本年龄的千分之一。这是局域网估计，不能替代硬件同步。主机筛选小于 260 ms 的动作候选，固件再从自己的采集时间独立检查 280 ms。相机在曝光、编码、网络和推理后才产生决策。随帧遥测接近发送时刻，可晚于曝光，模型特征取决策前最近样本，不能用于宣称硬件同时采样。

固件目标是独立任务每约 3 tick 检查时效，心跳间隔达到 300 ms 取消远程授权。网页方向仍使用 120 ms 脉冲，固件硬限制 50–180 ms，释放后 200 ms 冷却。持续 ARM 版在当前连接内保持远程授权，遇到 STOP、断连、心跳超时或安全检查失败时回到锁定状态。原 RC1 合并镜像的 ARM 有效期为 20 秒，台架 TEST 只能单方向点动一次。

长按版把台架 TEST 改为持续的 LOCAL 模式。只有屏上单指按住同一方向时保持输出，松手或移出按键立即释放，两指或 STOP 锁定。独立检查任务在 120 ms 内未收到新的触摸采样时释放并锁定。连续换方向须先松手。LOCAL 沿用旧台架模式的测距行为，可在架空条件下使用，且不依赖主机心跳。Wi-Fi 断连或任务堵塞下仍须验证实际触点释放时间，不能视为硬实时保证。

每轮保存 run.json、events.jsonl、编号.jpg，正常结束或“结束本轮并锁定”在观察到锁定状态后创建 DONE。没有 DONE 的轮次保留复盘，自动训练跳过。主机断开期间车端无持久队列。可用空间不足 256 MiB 的周期检查会主动断开。请定期归档，不会自动删除旧数据。

```bash
.venv/bin/python host/inspect_run.py captures/具体目录
.venv/bin/python -m pip install -r /path/to/TinyRover-Learn/requirements-camera.txt
.venv/bin/python host/export.py captures/具体目录 --repo /path/to/TinyRover-Learn
```

metrics.json 给出帧率、到达帧龄上界的 P95、信号完整性、ACK 缺失和未观测到完成的次数。replay.jsonl 按帧调用原库 Frame、Clock、inspect_frames、camera_bench.observe。未作决策时 decision_ns 以接收时间占位，decision_recorded=false，不能计入模型延迟。合成特征队列不是相机训练数据集，适配器不向原 Queue 写伪标签。原视觉基准寻找特定 AprilTag，普通场景得到 stop_no_target 很正常。
