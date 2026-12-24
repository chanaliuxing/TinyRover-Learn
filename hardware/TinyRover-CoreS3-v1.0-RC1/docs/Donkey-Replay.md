# Donkey Car 视觉 CNN 离线回放

第一版复用 Donkey Car 的 KerasLinear 卷积骨干及 100、50 单元全连接层。上游固定在 `8d04d564c138473d6cdde5045276e7ada0781dcd`，保留 MIT 许可。移除转向和油门的两个回归头，改为 Softmax 九动作头。CoreS3 的 320×240 灰度 JPEG 先缩放到 160×120，再复制为三通道以保留上游输入形状。从随机初始化开始，用 TinyRover 自己的人工示范拟合。此版只做离线回放，输出不接控制台或继电器。

## 数据和比较规则

复用 `host/train.py` 的示范筛选、图像哈希校验、人工修正和动作回执。只读已完成的 train 和 eval 记录，分别检查完整九类、独立布局、会话及图片哈希。现有 bench 记录可用来检查录像输入和模型输出形状。它们不参加训练或效果评估。

三方共用同一批未见场景。Softmax 保留现有灰度缩略图和传感器特征。规则复用已有 AprilTag 检查，将左、右观察结果映射为 L、R，其余为 STOP；规则的三动作覆盖范围会体现在逐类结果里。CNN 与 Softmax 共用 0.80 置信度回退，三方共用现有传感器安全检查。冻结带标签的清单后，以固定配方训练，评估集不参与拟合。报告整体和分场景正确数、各动作正确数、漏停及安全检查否决数。与最强基线打平时报 `tie_only`；正确数严格提高、各类不退步且没有漏停才报 `improved`。离线结果不发布驾驶权重。

当前 CoreS3 的安装方向在电脑预览和复盘中都校正为旋转 180°。AprilTag 规则把原图的左右位置换算为车身方向，和人工标注使用同一套前后左右。清单记录这项方向换算，训练与影子读取同一份原始 JPEG 格式。

## 在 Linux 虚拟机中运行

从仓库根目录构建镜像。测试可使用 Docker Desktop 的 Linux VM；运行时关闭网络，源码和车端记录只读挂载。

```sh
pkg=hardware/TinyRover-CoreS3-v1.0-RC1
docker build -t tinyrover-donkey-replay - < "$pkg/Dockerfile.donkey"

docker run --rm --network none -v "$PWD:/repo:ro" -v "$CAPTURE:/capture:ro" \
  tinyrover-donkey-replay python "/repo/$pkg/host/donkey_replay.py" smoke /capture

docker run --rm --network none -v "$PWD:/repo:ro" -v "$CAPTURES:/captures:ro" \
  -v "$OUTPUT:/output" tinyrover-donkey-replay \
  python "/repo/$pkg/host/donkey_replay.py" compare --data /captures --out /output/trial-01
```

`CAPTURE` 是一段有 JPEG 的实车记录目录，`CAPTURES` 是包含 train 和 eval 记录的父目录，`OUTPUT` 是已存在的本机输出目录。比较器写入新试验目录里的冻结清单、Keras 候选和报告。样本不足时报 `need_demonstrations`。实车回放烟测只检查输入和九动作输出，随机权重的结果没有驾驶意义。

离线比较通过之后，再在 Steam Deck 从实车画面运行影子预测，测延迟和断流恢复。迭代微调及实车执行另行验证。

本地验收使用 Docker Desktop 的 Linux ARM64 虚拟机和断网容器。24 张 CoreS3 实拍录像帧通过哈希校验，得到 24×9 输出。另用合成夹具完成了三方训练及评估的流程检查。现场已有记录均为台架记录，未得到合格的训练和独立评估示范，因此暂无真实驾驶模型的胜负结论。

随后在静止的 CoreS3 上实测两次 STOP 回执、录像完成和离线回放。第二次从设备帧 5 开始，34 帧连续，7 帧超过时效门槛。两段录像都留在台架分组，队列继续等待正式示范。[实机台架验收汇总](../../../evidence/donkey-capture/bench-finish.json)

## 自动候选队列与旧路线保留

Mac 或 Linux 从 Git 检出启动时，可用仓库自带的 `vision_service.py` 管理 watcher。需要 Python 3.11 或 3.12、Git 和已运行的 Docker。下列命令在仓库根目录执行，`CAPTURES` 指向已有的本机采集目录。

```sh
pkg=hardware/TinyRover-CoreS3-v1.0-RC1
service="$pkg/host/vision_service.py"
python3 "$service" build
python3 "$service" start --captures "$CAPTURES"
python3 "$service" status
python3 "$service" logs
python3 "$service" restart
```

默认容器为 `tinyrover-vision`，运行目录为 `~/.tinyrover-vision`。用全局参数 `--runtime 路径 --name 容器名` 可以隔开正式环境和演练环境。watcher 以只读方式挂载已提交的源码快照和录像目录，SQLite、路线计划和待影子测试的包都在外部运行目录的 `state/`。容器断网，停止或重启会保留这些文件。升级时先用 `stop` 停旧容器，再用 `start` 启动新提交。需要自定义路线时在首次启动传入 `--routes`，以后修改运行目录里的 `state/routes.json`。

在本地创建路线计划 JSON，例如 `{"old":["heldout-old"],"new":["heldout-new"]}`。两组都必须存在，不能互相重叠，并覆盖本轮所有 eval 布局。训练继续使用所有合格 train 数据，含历史示范。界定旧路线和独立新路线后，可启动 watcher：

```sh
docker run --rm --network none -v "$PWD:/repo:ro" -v "$CAPTURES:/captures:ro" \
  -v "$OUTPUT:/output" tinyrover-donkey-replay \
  python "/repo/$pkg/host/donkey_queue.py" --db /output/training.sqlite watch \
    --data /captures --routes /output/routes.json --scratch /output \
    --shadow-ready /output/shadow-ready
```

记录完成或人工修正时重新扫描。样本数量和动作覆盖满足后，如果还有计划中的路线没有合格标注，watcher 会报告 `need_holdout_routes` 并继续监听。未列入计划的已标注评估路线会报 `route_plan_mismatch`，更正路线计划后自动重查。相同清单复用原任务，图片和遥测哈希、标签和训练源码共同冻结。视觉任务在同一 SQLite 存储与工作锁下使用专属表，保留文本实验和已有版本指针。超时后任务保持待办。收据和候选权重在同一事务提交；训练过程中断或在提交前中断时，重开可继续，同一清单只留下一个收据。旧清单选中的记录找不到时等待恢复；已确认标签或源码变动时记录 `inputs_changed`，新清单可另行排队。

有新的数据或评估清单时，`watch` 自动选择最近一个在旧、新路线对比中达标的 Donkey 候选作对照，并把它固定到新任务中。相同输入即使在 watcher 重启或另一候选达标后，也复用原任务和原对照。训练使用累计示范。新路线要求超过规则、Softmax 和所选旧候选；旧路线逐场景比较，任何退步或应停漏停都不报改进。需要指定固定对照时，可在 `submit` 或 `watch` 加 `--previous-job JOB`。用 `status JOB` 查收据，`export JOB --out /output/candidate` 导出校验过的候选包与报告。用于评估对照的候选不写入驾驶版本指针。

首代完整训练。有对照模型时，后续候选从其权重初始化，冻结卷积、原有全连接权重和偏置，在两个全连接层和九动作输出层训练秩为 4 的 LoRA。训练继续使用历史和新增示范。导出会把低秩增量折叠进普通 Keras 权重，折叠前后在独立评估帧上的输出必须在数值误差内一致。若候选未达标，队列继续沿用上一达标候选。

在 Mac 控制台的「驾驶记录」里选择下一轮的分组和路线，例如 `train-hall-a`。点「保存并开始下一轮」，等收到 STOP 回执并确认当前分组已切换，再开始采集。每轮路线名写入新的录像清单，已经保存的录像保持原分组。结束训练或评估录像时可把下一轮切回「台架」。设备重连后，未结束的录像不会进入训练队列，新录像使用主机启动时的分组和路线。

Mac 主机和 CoreS3 联机时用静止台架实测了两次分组切换。744 帧和 23 帧的录像分别带有匹配的 STOP 回执，目录保留各自的路线名，最后恢复默认台架分组。两轮均无方向指令，且不作为训练或评估数据。

当前 S3 直控版的网页长按只用于台架。正式采集用 S3 屏幕人工控制，主机记录图像与本机动作状态。在 Mac 控制台打开「已保存的录像」，选中一轮，标完点「保存标注」。主机会把 `labels.json` 写进这轮录像目录，由 watcher 自动读取。台架录像只供回放。也可用 `python "$pkg/host/review.py" "$CAPTURES/目录名"` 生成离线复盘页并手动导出标签。

训练录像可参考复盘里的动作和释放记录。独立评估应使用从未进训练集的布局，由人工单独判断各帧应采取的动作。评估复盘隐藏已执行动作、模型预测、教师建议和主机动作记录，Donkey Car 队列只读取该轮复盘标签。

## Steam Deck 影子运行

可在连接实机前，先构建供 Deck 使用的 Linux x86-64 环境并跑离线检查。源码挂载为只读，检查时关闭网络。

```sh
pkg=hardware/TinyRover-CoreS3-v1.0-RC1
docker build --platform linux/amd64 -t tinyrover-donkey-replay:deck-amd64 - < "$pkg/Dockerfile.donkey"
docker run --rm --platform linux/amd64 --network none -v "$PWD:/repo:ro" \
  tinyrover-donkey-replay:deck-amd64 python "/repo/$pkg/tests/test_donkey_shadow.py"
```

在 Mac 的 Linux ARM64 容器中保存了随机初始化的 Donkey Keras 模型，再用模拟的 x86-64 Linux 容器安全加载。两个环境都用同一张通过校验的 CoreS3 台架图像输出九项概率，最大绝对差为 `7.45e-9`。x86-64 镜像中三项影子程序测试也通过。此项验证模型格式和 CPU 运行环境的兼容性，Deck 的硬件表现需现场测量。

真实旧路线和新路线比较都通过后，watcher 会把校验过的模型、报告、清单和收据放在本机 `shadow-ready/<任务编号>`，并输出 `shadow_ready` 事件。候选包一次性出现在目标目录，重启能补齐已经在队列中达标的任务。把该包复制到 Steam Deck 后，通过现有 SSH 通道把 Mac 的回环控制台转发到 Deck 的回环 8787。Deck 只需读控制台的状态与 JPEG，无需车端配对密钥。

```sh
ssh -N -L 8787:127.0.0.1:8787 MAC_SSH_HOST
python hardware/TinyRover-CoreS3-v1.0-RC1/host/donkey_shadow.py ./candidate --seconds 120 > shadow.jsonl
```

Deck 的 Linux 环境若已安装 Docker Engine，也可用一次验收过的 x86-64 镜像运行客户端。保留前面的 SSH 隧道，在另一终端从仓库根目录执行以下命令。候选包和源码都是只读挂载，日志写在 Deck 本机。容器通过 Linux 的主机网络读取 Deck 上的回环隧道。[Docker 主机网络文档](https://docs.docker.com/engine/network/drivers/host/)

```sh
pkg=hardware/TinyRover-CoreS3-v1.0-RC1
docker run --rm --platform linux/amd64 --network host \
  -v "$PWD:/repo:ro" -v "$CANDIDATE:/candidate:ro" tinyrover-donkey-replay:amd64 \
  python "/repo/$pkg/host/donkey_shadow.py" /candidate --seconds 120 > shadow.jsonl
```

影子程序校验候选收据和模型，要求旧、新路线对比通过。首条 `started` 记录包含模型、冻结样本、清单和离线报告的 SHA-256，以及运行系统、CPU 架构、Python、TensorFlow 和 Keras 版本。程序只用 HTTP GET 读图像和状态，丢弃超龄帧，以及帧号、会话或 JPEG 校验值不匹配的画面。每条预测记录候选版本、车端会话、帧号、建议动作、推理时延及预测时的画面年龄上界。超过一秒没有可用预测时记录 `stream_stalled`，恢复后标记首个有效预测和间隔，即便 HTTP 仍在返回同一张旧画面。正常结束时输出 `summary`，包含预测次数、断流和恢复次数、最长断流、结束时是否仍断流，以及推理和画面年龄上界的 P95。影子程序的断流记录已用测试序列验证，Deck 的实时延迟、断流恢复及持续运行仍待实机验证。

一次 Linux 虚拟机验收使用随机初始化的 Donkey CNN 和合成 HTTP 摄像头。服务器持续返回同一帧，随后切换到新会话。四秒内得到 27 次预测，记录一次断流和一次恢复，间隔 1.49 秒。该测试只验证影子客户端的记录行为。

Mac 的只读控制台另外实测取回了 12 张连续采样的 CoreS3 实时 JPEG，每张的帧号和 SHA-256 都与主机记录的帧元数据匹配。这次测试只验收取流及帧完整性。

## 软件验收与人工复核

在 Linux 容器内可用以下命令重跑整条软件链路。它覆盖模拟录制和复盘标注入口、训练中断与恢复，以及在一次性目录中启动真实 watcher，等待合成录像、跨重启执行两代训练、模拟摄像头断流恢复、复核和回滚。容器只挂载仓库源码，关闭网络，只使用回环接口提供模拟画面。

```sh
pkg=hardware/TinyRover-CoreS3-v1.0-RC1
service="$pkg/host/vision_service.py"
python3 "$service" build
python3 "$service" acceptance
python3 "$service" build --platform linux/amd64 --image tinyrover-donkey-replay:amd64
python3 "$service" acceptance --platform linux/amd64 --image tinyrover-donkey-replay:amd64
```

一次完整执行中，首代在 27 张新路线图上正确 27 张，规则和 Softmax 各正确 3 张，漏停为 0。加入新示范后，第二代对累计 252 条样本做了 LoRA 训练并完成固化，评估打平，保留首代对照。测试实际加载首代候选完成了 22 次影子预测、一次断流恢复，以及人工复核记录和回滚。所有数据和摄像头都由软件生成。

预览方向校正后，在模拟 Linux x86-64 容器内重跑同一脚本。首代和第二代的评分结论一致，模拟影子运行得到 21 次有效预测，断流恢复一次，复核和回滚通过。同一环境另用 40 组带 AprilTag 的合成图像核对原图与 180° 图像，换算后的车身动作均一致。上述结果覆盖 x86-64 上的软件流程，Steam Deck 实机性能仍待测。

基础设施验收用干净检出验证了启动、状态、日志、重启和停止后再启动，路线配置及 SQLite 文件均保留。ARM64 和模拟 x86-64 都从无录像开始运行真实 watcher，自动发现合成录像、训练首代、重启复用首代，并把新增样本送入第二代，数据库共留下两个任务。两种架构首代在新路线均为 27/27、零漏停，第二代使用 252 条累计样本固化 LoRA，打平后未生成新的影子包。实际运行影子客户端分别得到 23 和 20 次预测，各完成一次断流恢复，人工复核与回滚通过。演练目录与现有实车采集和模型目录分开。

负例另覆盖新路线全对且零漏停、但老路线比分下降的情况，评估必须返回 `no_improvement`。只要出现漏停，正确数提高也不能报达标。

将 `shadow.jsonl` 拿回保存该任务的主机后，可复核整次影子记录。以下命令使用与 watcher 相同的数据库和已封存的候选目录。

```sh
python "$pkg/host/donkey_queue.py" --db "$OUTPUT/training.sqlite" approve-shadow \
  "$OUTPUT/shadow-ready/$JOB" --log "$SHADOW_LOG"
python "$pkg/host/donkey_queue.py" --db "$OUTPUT/training.sqlite" shadow-review-status
python "$pkg/host/donkey_queue.py" --db "$OUTPUT/training.sqlite" rollback-shadow
```

人工复核会核对模型和数据版本、完整运行编号、预测计数和断流恢复记录，把审阅版本与日志校验值写入本机数据库。没有有效预测、仍处于断流或日志不属于该候选时会拒绝记录。回滚可逐次退回此前的已审阅版本。这个记录只用于软件影子复核，实车执行仍走独立的人工批准。

## 无人值守的实车阶段

开机时读取到已保存的 Wi-Fi 配置而路由器暂不可用，固件源码会在输出锁定的状态下每 18 秒重试。网络恢复后自动启动传感器、相机和主机连接。连接期间长按屏幕上半部仍可进入配网。没有配置的设备沿用首次配网流程。

重新连上主机后，新版固件会在握手中发送 ESP32-S3 的复位码，显示在控制台并写入本轮录像清单。Arduino-ESP32 2.0.17 中，`1` 是上电，`3` 是软件重启，`4` 是程序异常，`5–7` 是看门狗，`9` 是欠压。旧版握手没有此字段。若车端完全连不上主机，控制台无法取得此次复位码。

一次重复复位排查中，最近 30 个连接里出现了 25 次启动切换，全部报 `4`。只读取得的转储通过校验，配合同版 ELF 定位到摄像头驱动的 `cam_task`，其异常栈已损坏。修复候选将原始 RGB565 捕获切到单缓冲、逐帧采集，保留分辨率和原有 JPEG 格式。修复的实机验收以应用区回读一致、实时画面连续和启动标识稳定为准。

手动进入下载模式后，单缓冲版写入应用区并逐字节回读通过。长度为 1,367,264 字节，SHA-256 为 `535edcf0f919cf1c37dcd3d5cdaa712cf66eaf6e09a5f31b52053202fba73dec`。设备在仅 USB 供电且输出隔离时启动，Mac 收到实时画面。

从首张实时画面起观察 314.74 秒，记录 2,804 帧并抽查了 35 张实时 JPEG 的校验值。S3 保持同一个启动标识和 `STOP`，期间没有重启或新增复位码 `4`。存在两次视频间隔，分别是 15.40 和 15.64 秒，均通过新 WebSocket 会话自动恢复，车端启动标识相同。这是单次台架稳定性观察。

Mac 连续一秒没有收到 JPEG 时，控制台会隐藏旧图并提示摄像头断流，收到新帧后自动恢复。影子推理要求更严格的帧时效，查询状态时会把画面在 Mac 上已经等待的时间加到年龄上界。录像保留画面到达主机时的原始时间。

已在仅用 USB 供电、断开小车动力及遥控器输出的 CoreS3 上烧录并验收启动。应用区从 `0x10000` 写入并回读 1,367,264 字节，逐字节一致，SHA-256 为 `987a0f4558e41d1e67b79d9850c75ef0bdc9531a591533404b1f4a336bf3598c`。USB RTS 复位后烧录工具的 RAM stub 仍在响应，改用 esptool 看门狗复位启动应用。CoreS3 用保存的配置自动联网，Mac 在同一会话内校验了 12 张实时 JPEG，车端保持 `STOP`。这次启动测试覆盖已保存配置的自动连接。

另停掉 Mac 主机程序 8 秒，期间 CoreS3 的 IP 仍响应 ping。主机重新启动 7.62 秒后收到校验一致的新 JPEG。车端保持同一次启动，建立了新的 WebSocket 会话，恢复后连续校验 6 张图像，动作一直为 `STOP`。此项覆盖主机连接中断后恢复画面。路由器切断 CoreS3 的 Wi-Fi 再恢复仍待实测。

新版联机后完成了一段 2,497 帧静止台架录像。主机收到匹配的 STOP 回执后封存，本轮没有方向指令。取其中 24 张带校验值的实拍图像，在断网的模拟 x86-64 Linux 容器中得到 24×9 输出，权重为随机初始化。车尾在 35 秒内更新了 142 次测距时间戳，输出均为无效距离，倒车及两种后向组合无法通过正式示范筛选。这段录像继续归为台架，候选队列没有新增样本。

实车验收时，先验证路由器晚于 S3 启动仍能恢复画面，再验证相机断流、遥测过期或运动方向的测距不可用时，控制端收不到可执行的模型动作。候选模型先用真实独立路线与规则和 Softmax 比较，随后在 Deck 做影子运行。在获准的实车阶段，只有人工批准的版本才能执行；候选继续自动训练，独立评估仍以独立标注为准。无人采集、LoRA 固化和无人值守驾驶尚待实车验收。

### 不让总分掩盖安全退步

对每个基线和候选，报告 `stop_samples`（标注应停的样本数）、
`raw_missed_stop`（置信度回退后、安全拦截前建议运动的次数）及
`missed_stop`（经过安全层仍误动的次数）。所有否决数不能代替这两个安全指标。
旧路线按每个布局、每个动作记录样本数和错误数；即使总分持平，
任一已有动作不如任一基线都会记在 `old_route_regressions`，候选不算进步。
离线评分不会放行车辆。

正式盲测由独立评估者将最终路线和标签保存在 watcher 扫描目录之外，
训练与调参只用开发目录。先固定候选和基线，再以同一批保留路线评分；
报告看过后的修改必须换一批保留路线复验。现有 old/new 开发回放不是这份盲测，
目前也没有用真实、独立保留路线证明学习收益。

### 未覆盖 STOP 的路线不能晋级
旧、新路线分别记录 STOP 标签样本数、原始误动和安全层后漏停。某一组没有 STOP 样本时，状态为 `not_tested`，误动和漏停为 null（不以零冒充测试）；缺路线计划也不产生通过决定。实际漏停或其他已知退步仍为 `no_improvement`。即使新路线正确率改善，若只有旧路线存在 STOP 样本也不得进入通过队列。没有改变执行、安全参数或物理设备；仅合成离线评测。

2026-12-23 离线 Linux x86_64 CPU 回归：使用 Dockerfile 指定的 TensorFlow 2.20.0、Keras 3.16.0、NumPy 2.2.6、Pillow 11.3.0、OpenCV 4.12.0.88，运行四项 STOP 曝露测试、七项回放测试，以及实际候选队列的限时/提交前中止/恢复/LoRA 折叠测试（其中通过候选和影子审核的行为是显式测试夹具，不代表真实批准）。另一项真实 CPU watcher 过程回归从空目录启动，随后自动拾取合成回合；同一进程再拾取新回合，保留两份不同任务收据，两个报告的新路线 STOP 状态均为 not_tested、误动/漏停为 null，无批准或发布。本轮是 Linux 宿主内真实训练和进程恢复，不是 systemd/QEMU 开机测试；无实车、独立盲测或学习收益结论。复验入口：

```sh
cd hardware/TinyRover-CoreS3-v1.0-RC1/tests
python -m unittest -v test_stop_exposure test_donkey_replay
python donkey_queue.py
python test_watch_stop_exposure.py
```

### 区分模型停车意图与安全层兜底（2026-12-24）

旧的 status 判定仍是安全层过滤之后的整体策略评分，不改变安全层、旧路线门槛或晋级决定；新字段 status_scope 明示 guard_filtered_policy。stop_intent_review 按全部、旧、新路线及每个比较基线单列 STOP 样本数、置信度回退后/安全层前误动、被安全层拦为 STOP 的次数、拦截后漏停；零 STOP 曝露时三项均为 null。比较的是同批明确标签，不是原始概率向量或学习因果证明。

独立合成反例：四个标签 STOP、STOP、F、L；前两个传感器条件触发已有安全层。候选安全层前 F、F、F、L，基线 STOP、STOP、STOP、L。组合策略候选 4/4、基线 3/4，候选两次误动均被兜底、漏停 0，但在 pre-guard STOP 比较中标为 worse，不能因此称模型学会停车。该反例不代表真实模型或小车曾发生此行为。evaluation_scope 另外记录帧数、声明的布局分组数和录制回合数；不同名称并不能证明物理场景独立，最终独立盲测仍需由评估者保管在 watcher 外。此改动是报告解释层，未修改模型发布条件，也未重新发布候选；因冻结配方含源码摘要，旧候选收据保持原样，跨版本未完成任务仍用原冻结软件处理。
