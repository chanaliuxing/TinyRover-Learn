# CoreS3 彩色版局域网更新

首装需要 USB。先隔离动力和遥控器输出，备份 Flash，确认启动程序支持回滚、双应用槽和当前启动槽。只写当前应用槽，回读应用和 NVS。首次安装本身没有自动回滚保障，保留 USB 恢复包。

本版使用 Arduino ESP32 2.0.17、CoreS3、TINYROVER_BODY_CALIBRATION、TINYROVER_RGB_STREAM 和正整数 TINYROVER_OTA_VERSION。后续发布递增版本号。当前构建使用 Mac 主机地址覆盖，不替换配对配置。OtaPublic.h 由机主在首次编译前本地生成，Git 忽略该文件。已有设备必须沿用原签名私钥。OtaPublic.h 是所有者验签公钥，私钥留在签名机，勿放进仓库。发送机需同一份公钥、Python cryptography 和仅所有者可读的配对文件。配对文件可为 32 字节 ASCII 密钥。不要把 NVS 复制到发送机。

```sh
# 首次检出时从现有 P-256 私钥生成本地头文件，随后编译固件
python host/rover_ota.py init-public --key "$SIGNING_PEM"
# 在独立终端运行仅观察服务，浏览器打开 http://127.0.0.1:18788/
python host/mac_preview.py --bind "$MAC_IP" --data "$LOCAL_STATE" --pair-key "$PAIR_FILE"
export CAPTURE_ROOT="$LOCAL_STATE/captures"
python host/rover_ota.py sign --key "$SIGNING_PEM" --app "$APP_BIN" --out "$PACKAGE"
python host/rover_ota.py status --host "$S3_IP" --pair-key "$PAIR_FILE"
python host/rover_ota.py push --host "$S3_IP" --pair-key "$PAIR_FILE" --package "$PACKAGE" --captures "$CAPTURE_ROOT"
```

CAPTURE_ROOT 指向当前 station 的专用采集目录。发送机与 station 在同一台电脑时，建议加上 --captures。这会在确认后继续观察 12 秒，核对只有一个新会话、软件重启、试运行标志、递增彩色 STOP 帧和最新画面到达时间。跨主机发送请省略该选项，单独在 station 核对。若版本已确认但会话检查失败，不要重新推送同版本。先用 status 判断当前分区并检查重启记录。

在受信局域网使用 TCP 3232。协议使用随机挑战和 HMAC，固件包带 P-256 签名，应用内容明文传输。仅签署经核对的应用，不嵌入密码。此机制不提供硬件安全启动。设备正常联网、心跳新鲜、退出 CAL 且静止时才能接受更新。写入另一槽，按签名摘要回读校验，通过后再切换。升级过程中保持物理隔离。

新槽试启动锁定输出。配套 station 对新鲜彩色 STOP 帧通过认证心跳回送帧号。设备要求同会话至少持续 5 秒，回执间隔小于 800 ms。60 秒内未通过则请求回滚。旧 station 不会提供回执。确认发送端显示新版本、槽已变、trial 为 0，并从预览核对递增新帧。若连接中断或地址变化，先查状态，不能据传输结束推断成功。主动断电回滚需要单独验收。

升级写入前，编码任务归还帧缓冲并暂停，摄像头驱动关闭。V3 起，试启动确认阶段由编码任务短暂持有唯一的 RGB565 帧缓冲，确认记录写完再归还并丢弃这一帧。主机在新鲜帧落盘后提前唤醒心跳，仍要求帧龄小于 280 毫秒。普通驾驶的时限和 STOP 逻辑保持原样。

离线检查使用 tests/ota_policy.cpp 和 tests/test_rover_ota.py。它们模拟写入失败和网络对端，不访问小车。

## 彩色链路延迟实测

静止隔离，使用同一台 Mac，保持 320×240 RGB、JPEG 质量 65 和 280 ms 新鲜度上限。表中每列取一次正常会话起始的 500 张有时钟同步数据的帧，含过期帧。各分段独立计算分位数。

| 指标 | V4 | V5 |
| --- | ---: | ---: |
| 采集到发送准备中位数 | 183 ms | 129 ms |
| 到达 station 时帧龄上界中位数 | 282 ms | 199 ms |
| 到达 station 时帧龄上界 P95 | 381 ms | 300 ms |
| 标记为 fresh | 47.4% | 90.4% |
| 接收帧率 | 8.53 fps | 6.66 fps |

V5 在单帧缓冲中直接压缩，减少整帧拷贝，避免上一帧压缩期间下一张曝光提前排队。代价是采集和压缩串行。帧缓冲阶段中位数约 51 ms，JPEG 压缩和归还缓冲约 77 ms。WebSocket 缓冲从 4 KiB 增至 8 KiB，减少常见彩色帧分片。发送准备之后的统计还包含报文组装、认证、时钟误差和网络等待，不能单独归因于 Wi-Fi。V6 并行试验在首次试启动异常重启，设备自动退回已确认的 V5。当时设备保留 V5，后续修复见下文。后续签名请使用未使用过的更高版本号。

本机预览支持 GET /frame?after=上一帧序号。写入新帧后通知等待中的客户端，500 ms 无更新则返回不可用。15 秒回环抽样，Mac 收帧到本机 HTTP 首次读到该帧的中位耗时由 46.8 ms 降至 3.9 ms，P95 由 99.7 ms 降至 10.0 ms。该指标不含浏览器解码和屏幕刷新。已打开的旧页面需刷新一次。

复测时运行以下命令，默认取末尾 500 张有时钟同步数据的帧，单次只分析一个会话。迟到帧仍保留用于复盘，驾驶时限不变。

```sh
python host/stream_latency.py "$RUN_DIR/events.jsonl" --limit 500
```

## V10 双缓冲彩色版

诊断版 V8 通过已认证的握手上报了 V6 的异常摘要。ELF 摘要前缀与本地 V6 调试文件匹配。回溯显示 cam_task 在 vprintf、uart_write 和 FreeRTOS 互斥锁路径触发调试异常。ESP-IDF 4.4.7 将该类原因保存成 64 + 1。V10 从同一份转储的任务控制块和异常现场算出栈指针距栈底仅 16 字节，落在栈末 32 字节监视区。未取回原始转储，未确认当时驱动具体要打印哪一条错误。

通过链接器包装仅把 cam_task 栈从 2048 字节增加到 6144 字节。在新固件运行中，最低剩余栈曾到 4080 字节，说明原预算不足。cam_stack 为该任务的历史最小剩余字节数。panic 是上一次保存在 Flash 的异常摘要，正常重启后仍可能有值。先核对 ELF 标识，不能把它当成本次开机原因。栈偏移的解析只适用于本次验证的 Xtensa 转储格式和 TCB 布局。

构建沿用 Arduino ESP32 2.0.17，使用 [Espressif esp_new_jpeg 1.0.2](https://components.espressif.com/components/espressif/esp_new_jpeg/versions/1.0.2/readme) 的 ESP32-S3 静态库。先从该页下载组件 ZIP，保存在仓库外。脚本校验 ZIP 摘要，输出目录应与源码分离。发布二进制时一并附上输出目录的 ESPRESSIF-JPEG-LICENSE.txt。首次检出仍按本文开头的步骤生成本地验签头文件。

```sh
python firmware/cores3/build_rgb.py --jpeg-zip "$JPEG_ZIP" --version "$NEXT_VERSION" --output "$OUT" --host "$MAC_IP"
python host/rover_ota.py sign --key "$SIGNING_PEM" --app "$OUT/TinyRover.ino.bin" --out "$PACKAGE"
```

省略 --host 时使用 NVS 配对主机，须先确认该主机兼容 RGB 和试启动回执。此版本使用两块 RGB565 帧缓冲和单个编码任务，提交新槽前先持有两块缓冲，待确认完成再归还。OTA 上传仍先停止摄像头。保留 320×240、质量参数 65 和 280 ms 驾驶新鲜度上限。

相同供电与静止场景下，V8 和 V10 各取约 60 秒。下表的帧龄统计到 Mac 收帧为止，不含显示刷新时间。

| 指标 | V8 | V10 |
| --- | ---: | ---: |
| 不重复 RGB STOP 帧 | 393 | 877 |
| Mac 实收帧率 | 6.54 | 14.63 |
| JPEG 阶段中位耗时 | 83 ms | 45 ms |
| 帧龄上界中位数 | 187 ms | 158 ms |
| 帧龄上界 P95 | 287 ms | 239 ms |
| 新鲜帧占比 | 93.9% | 98.9% |

V10 该窗口内最大到达间隔为 304 ms。峰值延迟仍然存在。另用本地 HTTP 客户端连续读取 15 秒得到 218 帧。以上结果仅覆盖静止取流，未测行驶和继电器。

## Mac 控制台与 OTA 观察模式

日常架空台架使用同一地址 http://127.0.0.1:18788/ 。保留启动参数
`--manual-bench` 和同目录的 `mac_controls.html`、`hold_trace.py`，不要用上面的只读验收命令覆盖台架启动配置。
两种模式共用同一个 station，同一时刻只启动一份。

```sh
python host/mac_preview.py --manual-bench --bind "$MAC_IP" --data "$LOCAL_STATE" --pair-key "$PAIR_FILE"
```

- 页面应同时有彩色图像、旋转、电量、充电状态和九宫格。前后左右和四个斜向均需持续按住。
  松手、移出、窗口失焦或停止续按会释放。停止键或空格发送 STOP。没有模型驾驶入口。
- 方向键变黄表示正在等待首次确认。若只是短暂迟帧，页面最多等 150 ms，期间必须一直按住同一键。
  只有新画面通过检查才会发出首次 HOLD。提前松手、滑出、失焦、超时或切换会话都不会补发。
  Mac 不排队执行动作。主机拒绝的首次请求在 events.jsonl 中记为 drive_start_blocked。
- 旧版单通道首次按下仍要求当前彩色图像的采集年龄上界小于 280 ms。仅同一手势、同一会话和同一方向的续按
  可以容忍偶尔的迟帧。默认要求最近 280 ms 内收到合格彩色帧，最近 300 ms 内收到遥测。
  只有同一手势的 HOLD 收到对应 S3 签名回执，且从该命令发出算起不足 150 ms 时，
  才允许彩色帧和遥测短暂间隔到 500 ms。迟帧不续期。网页本身 500 ms 没有更新也会释放。
  这段时间内画面可能落后于实际动作，仅适用于架空的人工台架。模型不使用这个例外。
  手势请求时间戳随按键响应刷新，200 ms 过期。主机超过 150 ms 没收到续按、遥测过期、
  IMU 无效、翻倾或撞击时释放。恢复画面不会自动恢复输出，须重新按下。
- 仅限架空台架。WEB_BENCH 没有测距避障。OTA 与静止验收期间保持动力和遥控器输出物理断开，不按方向键。
- 每个连接的 RGB 原图和 events.jsonl 保存在本机 `$LOCAL_STATE/captures/<会话>/`。
  drive_pointer 记录浏览器按下、启动及结束原因，用 press 匹配同一次按键，gesture 关联车端命令。
  drive_feedback 记录 S3 接受或续按的回执序号和往返时间。drive_refused 记录主机中断原因。
  drive_hold 的 frame_seq 是按键时最新画面，gesture 是本次长按编号。用 serial 对应 ack，
  用 session 和 ack.id 对应 frame.id 和 active。不可将请求直接作为执行标签。
  台架组 manual-bench 不进入自动训练，避免把架空动作混入真实驾驶。
- 回归时运行 `python tests/mac_controls_browser.py`，需要 Playwright 及其 Chromium。
  脚本只操作临时端口、模拟设备和临时采集目录。切换回只读服务单独验收时，省略
  `--manual-bench`，确认方向键和控制请求均不可用。

## V13 视频按需发送与测距恢复

Mac 和 S3 两端共同支持时生效。浏览器在后台会停止续订视频。普通页面请求
`/frame?view=auto`，遥控或在线影子模型使用 75 ms 档，单纯预览
`/frame?view=preview` 使用 200 ms 档。停止请求 4 秒后进入 1000 ms 档，
40 秒后暂停取图和 JPEG 编码，保留状态、心跳、触屏和传感器。再次请求会唤醒。
录制、运动、CAL 和 OTA 验收优先全速。暂停未切断摄像头电源，也没有让主控深睡。
将画面发送量下降比例直接当作整车省电比例会高估效果。

协议仍为 v1。S3 hello 的 video_hint=1 表示支持此功能。只有通过原签名、
会话与序号检查的 HB 可在闲置的 arm 字段携带 0x54520000 | period。
低位取 0、75、200、1000 或 65535（暂停）。HB 的 seq 仍用于 OTA 回执。
旧主机、未知提示或提示过期回到全速，驱动命令和超时保护保持不变。
frame 和 state 的 video_ms 为车端实际档位，单位毫秒。暂停时检查 state 的
ms、front、rear、imu_ok，再请求新图并核对原会话和递增帧号。

PaHUB 启动未识别时每 1.5 秒复查，连续三次轮询失败后丢弃旧距离并重新探测。
每路 ToF 独立初始化，未采样超过 1 秒后允许重试，初始化间隔至少 2 秒。
有效通信但测距无效会报告 -1 和新的时间戳，不能作为启动 CAL 的依据。

## V16 双通道台架遥控

先更新 Mac 的 station.py、mac_preview.py、hold_trace.py 和 mac_controls.html，再使用双通道固件。
两端仍共用已有配对密钥和 8765 端口，只有双方协商成功才分流。旧版、只读主机和
未协商的 Deck 仍沿用单连接。浏览器需刷新页面加载新版，查看本机 /pad 的响应，
200 表示双通道状态接口已启用，204 表示旧版。实际取流还需检查 RGB 序号递增。

- S3 的 hello 声明 video_channel=1。Mac 台架在签名心跳中发送 0x5453 高位，
  低位仍为视频需求间隔。/rover 继续处理控制、心跳、回执和空闲状态。
  心跳回执带 pad，只有匹配本会话未使用的心跳序号、往返小于 200 ms 才更新控制状态。
- /video 使用独立 TCP 连接。每帧检查 HMAC、启动标识、会话、递增序号和 RGB 格式。
  不接收命令和回执。S3 独立任务发送，只保留一张待发画面，允许跳帧。Mac 在工作线程
  校验并保存 JPEG。缺帧照实记录，不插值生成驾驶样本。
- 浏览器通过 /pad 轮询台架状态，按住期间每隔约 50 ms 通过 /bench 续按，松手发送 REL。
  默认看屏驾驶首次按下沿用可见预览的 500 ms 上限。单帧超过模型的 280 ms 限制或上一帧丢失
  不会单独阻止手动按键。模型与训练样本的 fresh 判据不变。视频通道关闭或估计画面年龄
  达到 1 秒时释放，不会自行恢复。以上时间包含采集到主机的估计延迟。
- 双通道台架可勾选“现场遥控”。仅限能持续目视小车的操作者使用，视频停顿或断开时
  仍可启动和续按。模式按每次按下锁定，切换会取消当前按键，刷新恢复看屏驾驶。
  两种模式都要求有效的控制状态和 IMU。控制反馈快过期时，网页最多等 500 ms，
  仅在原按键仍按住且状态恢复后启动。松手即取消，超时后须重新按下。
- 主机分开记录签名心跳的发送与回执时间。250 ms 没有有效状态回执会停止，只有同一次
  已在执行的长按可以用已确认 HOLD 的发送时间证明控制还在线。该证明不能启动新手势，
  也不能延长传感器有效期。从最近已确认心跳的发送时刻起满 300 ms，或浏览器 150 ms
  未续按，主机都会释放。pad_status 记录往返时间，drive_refused 记录状态和按键静默时长。
  S3 独立检查仍在
  200 ms 无续按或 300 ms 无心跳时停车。松手直接发送 REL，不等待下一张图。
  这些数值是软件保护期限，不能作为继电器触点实测时间。两条连接仍共用 Wi-Fi。
- 离线回归运行 python -m unittest discover -s tests -p test_split_video.py，
  以及 TEST_SPLIT=1 python tests/mac_controls_browser.py 和不带该变量的旧版测试。
  实机静止验收只检查 pad_status、彩色新帧、STOP 和零 drive_hold。使用方向键测试前
  须物理断开动力和遥控器输出。

## V17 车端计时短步（2026-12-26）

源码 b6ff22e5b6c81ab9f796099d32c243878e97800f，应用 SHA-256
48a9c79e086498fe63717d7d36716df30fb04b3100668e0059aa3ccf0932493f。动力断开、静止时从 V16
（槽 17）经 OTA 更新到 V17（槽 16），一次重启，收到 237 张递增 STOP 彩色帧后确认，trial=0。
引导程序和分区表与之前版本逐字节相同。Mac 端随后同步更新 station.py、mac_preview.py、
hold_trace.py、capture_context.py 和 train.py，hello 声明 step=300，遥测带 front_status、rear_status。

刷机前跑过全量测试。test_lossy_link_with_close_spacing 在 Mac 高负载、与其他套件并行时失败一次
（主机续按晚到，201 ms 停车），单独重跑三次均通过。sim.py 因 8765 端口被其他程序占用未运行。

尚未在实车执行 STEP，也未测得省电效果。这两项和“前方太空旷”的状态码需要另行验收。

## V18 左右与画面改正（2026-12-26）

源码 18158f81e45f9b70b2d523b32471d3f997a3bb16，应用 SHA-256
c4ab3a3304aedb2e700c157cb2a513df8203d113e657e61613fc78fb3d84a686。动力断开、静止时从 V17（槽 16）
更新到 V18（槽 17），一次重启，216 张 STOP 彩色帧后确认，trial=0。引导程序和分区表不变。

刷机前跑过全量测试：转弯训练的 test_something_moves_in_front 失败一次，原因是工具漏判单步走得不合理地远，
补好后该文件 15 项全部重测通过；其余通过。sim.py 未运行。

- 画面：已翻正。车头图案与旧录像水平翻转后的相关系数为 0.75-0.82，与旧录像原样为 0.25-0.38。
- hello 的 `upright` 却报 0：写入生效，但读回值不等于 0x10，原因未查明。它在 V18 上是误报，区分新旧录像要看固件版本，
  不能只看这个字段。下次改固件时修正。
- 转向：车主已于 2026-12-26 确认前轮方向正确；地面行驶时 FL 左转、FR 右转，与姿态传感器一致。
