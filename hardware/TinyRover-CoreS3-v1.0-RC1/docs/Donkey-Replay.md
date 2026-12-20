# Donkey Car 视觉 CNN 离线回放

第一版复用 Donkey Car 的 KerasLinear 卷积骨干及 100、50 单元全连接层。上游固定在 `8d04d564c138473d6cdde5045276e7ada0781dcd`，保留 MIT 许可。移除转向和油门的两个回归头，改为 Softmax 九动作头。CoreS3 的 320×240 灰度 JPEG 先缩放到 160×120，再复制为三通道以保留上游输入形状。从随机初始化开始，用 TinyRover 自己的人工示范拟合。此版只做离线回放，输出不接控制台或继电器。

## 数据和比较规则

复用 `host/train.py` 的示范筛选、图像哈希校验、人工修正和动作回执。只读已完成的 train 和 eval 记录，分别检查完整九类、独立布局、会话及图片哈希。现有 bench 记录可用来检查录像输入和模型输出形状。它们不参加训练或效果评估。

三方共用同一批未见场景。Softmax 保留现有灰度缩略图和传感器特征。规则复用已有 AprilTag 检查，将左、右观察结果映射为 L、R，其余为 STOP；规则的三动作覆盖范围会体现在逐类结果里。CNN 与 Softmax 共用 0.80 置信度回退，三方共用现有传感器安全检查。冻结带标签的清单后，以固定配方训练，评估集不参与拟合。报告整体和分场景正确数、各动作正确数、漏停及安全检查否决数。与最强基线打平时报 `tie_only`；正确数严格提高、各类不退步且没有漏停才报 `improved`。离线结果不发布驾驶权重。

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
