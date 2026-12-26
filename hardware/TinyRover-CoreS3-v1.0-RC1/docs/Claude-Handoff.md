# TinyRover 全项目交接给 Claude Code

2026-12-26，Mac 本地时间。接手范围为 CoreS3、Mac 控制台、采集训练评估、Deck 独立运行和实车标定。此文档记录交接时刻，后续用新 SHA 和回执追加。先读第 1、2 节再操作。私有运行目录和脱敏事件摘录由车主本机另存，仓库只放复现所需的工程信息。

## 1. 目标、责任与不可越过的边界

最终由 DeckAI 常驻，CoreS3 直连 Deck。Mac 是过渡开发主机。Deck 向手机和 Mac 提供可安全访问的 Web 控制台，显示正向彩色视频、传感器、电量、每次判断和训练进度，支持人工按住驾驶并采集示范。CoreS3 独立控制继电器、截止保护、触摸、传感器和身体模型。Deck 负责复盘、标注、新旧数据训练、独立路线评估和影子预测。人批准后才考虑换模型和实车执行。

- Claude 做负责人，按车主要求派 agent 做开发、测试，另派独立复核。每个改动在独立分支提交、推送、核对远端完整 SHA。不要覆盖其他工作树、强推或直接改 main。不要丢掉已有功能。Codex 在此交接后停止并行修改。
- 当前只可读实机数据、离线开发、隔离测试。禁止向实车发送动作、点方向键、启动 CAL、启用模型驾驶、刷固件、改配对、重启或更新 Deck、写 SD。不要沿用以往的一次性授权。实机测试前重新确认动力与遥控器输出物理隔离及稳定供电。未获授权不重启现用服务。
- 现场遥控是目视、架空台架模式，没有测距避障。看屏驾驶必须保留视频失效停车。保留 Gate、独立检查任务、STOP、失联停止、IMU、锁定、认证、防重放和过期手势拒绝。不能靠无条件放宽超时、自动重发旧动作解决中断。
- 不输出或上传 Wi-Fi、配对密钥、签名私钥、NVS、整片备份、原始日志、私有照片、模型、数据库或带凭据的命令。只交付白名单源码、测试、说明及脱敏证据。不得使用 8787，Mac 上另有项目占用。不要自动打开 Chrome。

## 2. 第一优先级：Web 长按仍未通过

车主要求前后左右及四个斜向按住持续，松手即停，按下有反馈。请先独立复盘早期 b8e73a3 的 host/station.py、dashboard.html 和 Gate.h，再看当前 host/mac_controls.html、mac_preview.py、station.py 与 firmware/cores3/TinyRover 下 Link.h、VideoLink.h、Gate.h、Common.h。早期每约 50 ms 续按，主机 bench_input 以最近接收 650 ms 为上限，当时没有现在单独的图像年龄条件。不可整包回滚丢失 RGB 等后续功能。

| 实机记录 | 可核对事实 | 未解决点 |
|---|---|---|
| cd9c3f1 后 | 九次按下，R 及 L 启动附近 control_timeout，控制状态间隔约 346/502 ms | f4d7cd2 增加短暂等待，仅仍按住的原手势可开始。等待可能影响短按 |
| f4d7cd2 后 | 第六次 B，帧 6374 到 6393 相隔 1264 ms，跳过 18 帧。停车前 9 ms 仍有 pad_status，Mac 发 REL，车端持续 740 ms | 364fcf8 引入目视模式。视频为何中断尚无定论 |
| 364fcf8 后，最新一轮 | 七次按下，FL/F/FR/R/BR/B 正常松手，BL 在 422 ms 时由 S3 报 hold_timeout。车主已勾现场遥控，全部 7 次 down 与 begin 的 sight 都为 false | 必须分别查模式传递和续按延误。此轮无证据表明是 video_timeout，目视模式也必须执行车端截止 |

最新 BL 的相对时间以会话首个 frame/state 的 logged_ns 为零。70831 ms pointerdown，gesture 7，动作 id 31。Mac 在 70834、70887、70941、70995、71049、71103、71156、71209、71262、71317 ms 记录 drive_hold。间隔 53–55 ms。serial 931 accepted，S3 start=1884632 ms、end=1885054 ms，serial 939/941/942/944/945 收到 stale，Mac 71340 ms drive_refused，71384 ms hold_lost。后到的图像证实 hold_timeout。Mac 记录发生在实际发送完成之前，日志不能证明已上网或对端收包时刻。stale 是该手势已失效后的拒绝。心跳超时、Wi-Fi 掉线、任务阻塞均不可凭此断言。

建议两路并行，先保留反例再改代码。

1. 查用户实际加载的 HTML 版本、页面实例、checkbox change、/pad 的 204 回退、split、/bench 的 sight、服务端实际采用模式。查刷新、断开重连、多标签、旧页面和切换时的行为。给出界面可见的服务端模式确认，禁止静默降级或中途切换后延续旧按键。不能归咎车主未勾选。
2. 用同一 session/gesture/serial 关联浏览器事件、Mac 写入前后、车端接收、回调等锁、Gate.tick 和回执。分开测上下行延迟、Wi-Fi 争用、任务调度和视频发送阻塞，必要时先离线实现有界诊断。分开两个 socket 不等于无线带宽独立。核查视频队列覆盖、过期丢弃、发送失败计数。仅统计到时刻、时长和类别。
3. 回归必须模拟真实 Gate 时钟和重放规则。现有浏览器模拟车会直接回答 holding，静态 STOP 图不能证明继电器连续吸合。注入控制包延后成批到达、上行回执丢失、视频冻结和页面失焦。分别断言健康时连续输出、真失联及时停车且恢复后不自启。视频冻结 1264 ms 时，目视保持，看屏停车。超过车端截止必须停，不能让旧包重新起步。
4. 两种模式、八方向、连续 30 秒、短按和快速切换、移出、取消、松手、空格急停、隐藏/关闭、跨会话、IMU 异常都验。记录请求次数、接受次数、实际动作段、最大续按间隔和停止原因。延迟分浏览器到主机、主机到车端、回执、物理触点。没有硬件测量就明确未测。先让 agent 自测，再安排车主配合。

## 3. 版本、拓扑、接口

| 位置 | 已核对版本和用途 |
|---|---|
| chanaliuxing/TinyRover-Learn，codex/cores3-rgb-mac | 交接前 364fcf8c008c52a5b0a177aaa7afec10b3abc3e6。Mac 运行副本的控制页和服务脚本与之核对一致。此文档所在提交只补交接资料 |
| CoreS3 | 上次 OTA 验收 V16，双通道源码 29d17270b17aa7c72df92df3868e755f21e6871d。之后为 Mac 端更新。留存 v16.app.bin SHA-256 为 5e57033823c520957b0a2d54e2133b847eb9455f7d68c18be3fedf8dc6c99fbb。交接时未再读 Flash |
| main | 0c0639ae4a5734257113971081fab041e520158e，离线训练开机恢复。与 Mac 线已分叉。根目录 P4.2-CYCLES.md、P7.4-TRAINER-LIFECYCLE.md 记录 QEMU 离线迭代和故障恢复 |
| deck/deckai-side | a88f43f85f6a89502218669ee06b54ee70fb037f，deck/README.md 映射 chanaliuxing/deckai-baremetal 的 40fa17bab23b7357f55be8aa0adf2cb62834abe9。先重查远端。正式 Deck 构建源在 DeckAI，按该 README 同步镜像，不能只改镜像 |

下文相对路径以 hardware/TinyRover-CoreS3-v1.0-RC1 为根。使用 git worktree 从已核对的 Mac SHA 开独立分支。运行目录和工作树分离。不要从 main、旧下载包或仓库历史二进制推断现用版本。

- 当前 CoreS3 经 Wi-Fi 主动连 Mac station 的 TCP 8765，/rover 传签名控制、心跳和回执，/video 传签名 JPEG。浏览器只访问 http://127.0.0.1:18788/ 。禁止第二个 station 抢占连接。Mac 的 /frame、/pad 可只读，/bench 会产生动作。访问预览会唤醒视频。Deck 当前不在这条链路上，8766 的视觉 API 不是 station，也不是 Donkey 驾驶模型。
- 见 [协议](Protocol.md) 和 [OTA 与双通道](CoreS3-OTA.md)。浏览器按住约每 50 ms 续期，Mac 150 ms 无续按释放。双通道要求签名状态与本会话匹配，主机另有 250/300 ms 反馈和状态期限。S3 200 ms 无有效续按或 300 ms 无心跳停车。视频默认首次 500 ms、持续 1 秒限制。仅显式现场模式跳过视频判断。不要让视频替代心跳。
- CoreS3 的 Device.h、LocalPad.h 管触摸、组合方向、CAL；PanelPower.h、BatteryIndicator.h 管 10 秒息屏、唤醒和充电显示。LinkRecovery.h 与 NVS 保留最近断线记录。Camera.h、FastCamera.h、VideoDemand.h、VideoLink.h 管 RGB、低延迟和按需节电。保留倒装方向纠正、320×240 彩色预览与训练、无人查看时降频/暂停及恢复。曾实测超过 10 FPS，不代表所有网络下都能持续。
- 配对见 Setup.h。BLE 双屏六位数字比对，25 秒未确认拒绝，配对期输出锁定。SSID 与密码同时为空时仅在已存配置有效时沿用，单空或无配置拒绝。先写 ! 再按最多 19 字节分块，四行依次是 SSID、密码、IPv4、密钥，每行以换行结束。成功 saved 后重启。Mac 构建核对 TINYROVER_HOST_OVERRIDE，恢复 Deck 必须确认实际目标与密钥来源，不能只改 NVS 或贸然配对。
- [OTA](CoreS3-OTA.md) 为双槽签名更新，使用前先查设备版本、活动槽、trial 和当前分区表。旧 RC1 单槽地址不适用通用回滚。获专项授权后才可操作。仅更高版本、稳定供电、隔离、静止、非 CAL。验证签名、回读、试启动、同会话递增 RGB STOP 帧、trial 清零和稳定期。失败时先查槽位和重启记录，不重推同版，不整片擦除，不覆盖 NVS。Mac 回滚用上一已知版本对应的完整 host 副本和启动配置，先检查无录制、保存或按键，保留数据与原环境。没有已验收的无故障 Web 版本。

## 4. 采集、自学习、标定及 Deck

- [Mac 学习](Mac-Learning.md)、[Donkey 回放](Donkey-Replay.md)、[LearnKit](LearnKit-Review.md)、[早期基线](Learning.md)。host/mac_learning.py、mac_worker.py、drive_labels.py、donkey_linear.py、donkey_queue.py、donkey_replay.py、donkey_shadow.py 分管数据、训练与只读预测。Donkey Car 轻量 CNN 架构改为 STOP/F/B/L/R/FL/FR/BL/BR 九动作，权重需本车示范。旧 12×8 Softmax 是对照，根目录 BERT-Tiny 文本实验不能当作车用视觉权重。
- 本机启动含 --demo-bundle。交接读取 learning/status.json 为 need_routes，train=0、eval=0、generation=0。model online 只能说明演示进程可用。未通过真实驾驶准确率、彩色优于灰度、实车 LoRA 或自主驾驶验收。当前保留彩色。推理进程没有发动作的接口。
- 采集保存同盘 captures 与 learning/episodes，DONE 最后写入。台架片段只回放。用车端接受、动作编号、曝光、起止和时钟误差对齐，拒绝、超时、失联、过期或不合格传感器样本不入训。复盘改标或 SKIP。训练至少两个布局，留旧、新路线各一组独立评估，训练与评估各至少 12 个有效样本且覆盖九类，严禁跨组重复。评估时隐藏预测。持久队列去重、失败恢复，比较规则、Softmax、前代；打平、漏停、旧路线退化不替换。通过后先影子，低置信显示 STOP。模型批准、回滚和执行权限分开。
- [身体模型](Body-Model.md) 与视觉分开。BodyCalibration.h、BodyModel.h、BodyModelStore.h、Sensors.h、RangeRetry.h。CoreS3 本地查表、插值、EMA 和 Flash。普通方向页与右上角 CAL 分开。Port A → PaHUB，前 ToF 0、后 1。历史近距约 18/15 cm，低于前 35/后 30 cm 门槛，非当前读数。先检查安装方向、前后固定参考板、ToF 新鲜度、IMU 静止与轴向、STOP。真实前后脉冲未验收。车主另行配合后从 50 ms 开始，停稳、双向实测、卷尺独立复核、断电恢复。不得开机自动试车。
- [Deck 验收](Deck-Claude-Deployment.md) 为历史流程，端口、启动路径和配对以当前源码与约束为准。A 为合成离线四项，历史报告通过，移交未重新读取原始回执。B 为 Deck 无 Mac 重启取流，车主认可 16:36 station 重启回执作功能通过，无需补重启。历史通过不证明当前 V16 双通道与最新 Deck 包兼容。C 为实时影子与训练，D 为静止自检和实车标定，均未完成真实闭环。
- DeckAI 长期运行，不切 SteamOS。SSD-only 约束覆盖安装、缓存、回滚和日志。先读镜像 deck/docs/tinyrover-integrate-5-review.md。未证明全路径不写 SD 前不操作 Deck。不要把签名包、镜像提交或 VM 通过当作安装。后续检查 tinyrover_station.py、tinyrover_web.py、watcher、重启恢复、只读模型、训练进度和授权客户端。先在 VM 验证 V16 与旧协议兼容，再讨论硬件切回。不得干扰现有语音和 Home 服务。

## 5. 交付门槛

1. 在隔离 worktree 和临时数据目录使用 tests/*.cpp、tests/test_split_video.py、tests/test_mac_controls.py、tests/mac_controls_browser.py 两种 TEST_SPLIT 设置及 Mac-Learning.md 的学习测试。不要在正式 captures 上运行模拟器。交接版本历史结果 10 个 C++ 程序、49 个 Python 测试通过。模拟 30 秒 B 遇 1264 ms 视频停顿，最大续按间隔 69 ms，释放 4 ms；另测 16 次快按。实机仍失败，以上不构成实机通过。
2. 修复须提供旧版失败、新版通过的同一反例、独立复核、软件和硬件分开的结果、风险、回退方法。更新子目录和仓库根 SHA256SUMS，严格核对文件清单及 hash，检查暂存文件无秘密，再推送并用 git ls-remote 核对。
3. 优先交付两项 P0 的诊断和修复，等待车主授权再做隔离实机验收。之后推进 CAL、真实路线和 Deck 无 Mac 闭环。向车主用中文报告分支、完整 SHA、做了什么、还没证明什么和下一项需要的物理配合。
