# 从驾驶记录到候选模型

Mac 控制台的长按录制、复盘、自动训练与影子预测见 [Mac 操作与验收](Mac-Learning.md)。

实车视觉模型第一版采用 Donkey Car KerasLinear 的九动作改版，评估路线见 [Donkey Car 离线回放](Donkey-Replay.md)。以下流程保留现有 Softmax 对照。

以下命令在解压后的项目根目录执行。启动脚本将 Python 环境放在 .venv。训练和主机各用一个终端。严禁把云服务、无线控制台或模型输出当成唯一的急停手段。

## 采集

先完成 bench 测试。准备至少两个不同布局做 train，再用未参与训练的独立布局做 eval。一次只运行一个 station。每次切换布局先点“结束本轮并锁定”，等网页提示已保存，再停止程序并更换 group 参数，确认车上连接恢复。每段使用对应的独立组名，同一真实布局不要通过改名混到两边。默认 bench 和 SIM 永不参加训练。

```bash
bash start.sh --split train --group room-a
bash start.sh --split train --group room-b
bash start.sh --split eval --group corridor-c
```

如果 Mac 已有配对文件，可以用 `--pair-key` 指向该文件，用 `--rover-bind` 只监听 S3 所连接的 Mac 局域网地址。先关掉占用控制台端口的旧 station。显式传入配对文件时，启动日志不打印密钥。

使用直控台架固件做人工示范时，改用 S3 屏幕按住方向。train 复盘会提示从触屏动作开始之前选取的画面，以及已观察到的释放；人工核对后再标注，提示不会自动变成训练标签。eval 复盘保留独立人工标注。完成一轮时点「结束本轮并锁定」；主机必须观察到该次 STOP 的回执以及随后的停止状态才写入 DONE。断线留下的片段可供诊断，但不自动成为完成记录。

使用支持网页点动的固件时，在车上点 ARM，再用网页示范。STOP 会控制并锁定设备；要记录应停标签，使用「标注此帧应停」。故障时先停，再复盘。网页自动提取的正向示范要求动作源自人工、ACK 接受，且后续观测出现相同 id 和 action_seq 的 complete。本机触屏的提示由人复盘确认。每个标签都至少需要后面 800 ms 连续图像，间隔不能大于 400 ms。无效或过期帧、信号异常、冲击、失联及未观测到的网页点动释放会排除相关正向样本。无碰撞记录无法证明车已到目标。

```bash
.venv/bin/python host/review.py captures/具体目录
```

打开生成的 review.html，跳到决策或异常附近并回看前几帧，选择当时应该采取的动作，或 SKIP 剔除。下载 labels.json，核对后放回该记录目录。人工修改比原标签优先，只改动作标签，不会改写原记录。误报和真实事故请分别保留备注。当前系统没有轮速、真实里程或碰撞开关，弱信号不能作为碰撞真值。不要为了增加样本而故意撞车。

## 自动迭代与回滚

```bash
.venv/bin/python host/train.py --watch
```

监测 DONE 和 labels.json，约每十秒检查。候选每轮从所有合格样本重新拟合，复用历史示范。特征为 12×8 灰度缩略图、三路距离和有效位、六轴 IMU，共 108 维。基线为带正则化和类别平衡的 Softmax 分类器。它不理解目的地。训练稳定性、行为泛化、碰撞率和到达率需要独立实测。

最低启动条件为 12 条训练标签、至少两类并含 STOP。数据按 group、episode 和原始图片哈希检查分割重叠。至少两个训练布局和 12 个评估样本、评估覆盖训练类、整体正确数提升、各类正确数不倒退、应停帧零漏停，才允许进入 review。门槛只是软件验收下限。建议持续使用一套从未参与调参的独立终测场景。没有通过时只能 shadow_only，数据不够时为 need_labels。

每次读取 models/latest.json 的 revision 值，以下 REV 为该完整十六进制值。评估表保存在 models/reports。不要用不同进程同时写同一 models 目录。训练不改变正在运行的模型。

```bash
bash start.sh --shadow REV
.venv/bin/python host/train.py --approve REV
bash start.sh --allow-drive
.venv/bin/python host/train.py --rollback
```

分步运行。先影子模式观察，关闭主机后再批准。必须是通过评估并经人核对的版本。审批后重启主机，只有加 --allow-drive、车端 ARM、网页启用本地模型这三项同时满足才能由本机候选发出动作。页面失去前台、授权过期或信心不足会停止模型执行。切换版本前先锁定，回滚后也须重启。低于 0.80 的 Softmax 分数回退到 STOP，该分数不是经过校准的安全概率。模型只发短脉冲，不适合无人值守或开放环境。

## 远程训练与远程推理

默认完全关闭。有两种可选用法，均由主机发起。未配置云资源，以下 cloud-host 和密钥由部署者在本地替换，服务可能收费。仅在确认数据可外发时使用。缩略图特征仍可能包含可识别环境。

1. 自有云主机。只复制 host/ 和 requirements.txt，安装 Python 依赖。两端分别通过受保护的环境变量设置相同的 ROVER_CLOUD_TOKEN，使用至少 24 字符的随机秘密。不要把 .rover-key、Wi-Fi 密码或原始记录一起上传。云机只监听回环，不向公网开放 9088。
```bash
python3 host/worker.py
```
在本地主机建立加密隧道并保持运行。下面三条在独立终端使用。
```bash
ssh -N -L 9088:127.0.0.1:9088 user@cloud-host
.venv/bin/python host/train.py --watch --worker http://127.0.0.1:9088
bash start.sh --teacher http://127.0.0.1:9088
```
/fit 只发送训练特征与人工标签，返回 JSON 权重。本地保留评估集、校验和批准权，失败时原模型保留。远端 /predict 需要独立放置已批准的 models/active.json 和对应版本 JSON，否则只建议 STOP。训练返回的模型不会自动在云机安装。远端教师只给建议，不参与设备心跳，不直接驱动。可用自有 HTTPS 服务替代隧道。默认 worker 仍是轻量基线，增加云算力本身不会产生更强模型。

2. 云端视觉模型对单帧提供第二意见。先用 review.html 检查照片，确认没有隐私内容。设置环境变量 ROVER_VISION_KEY。使用支持 Chat Completions 图像输入的 HTTPS 服务，按提供商实际接口和模型名填写。
```bash
.venv/bin/python host/vision_review.py captures/具体目录 42 --endpoint https://YOUR-SERVICE/v1/chat/completions --model YOUR-VISION-MODEL --send-one-image
```
每次上传指定的一张 JPEG 以及该帧距离、事件和设备时间，返回只接受九种动作代码，保存到 advice.jsonl。重新生成复盘页，人工查看再决定是否导出修正。该路径不发继电器命令，也不直接将建议加入训练。真实外部服务没有在本次构建中调用。
