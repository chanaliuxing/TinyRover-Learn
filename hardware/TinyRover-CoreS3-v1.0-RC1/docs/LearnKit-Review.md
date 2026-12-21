# LearnKit 与 TinyRover 的集成评审

## 系统目标与职责

CoreS3 直接连接 Deck。CoreS3 从 ToF 和 IMU 标定身体模型，保存本机脉冲表并独立控制继电器的互锁和截止。Deck 同时运行 RC1 主机、录像复盘、标注、训练队列、评估和只读取流。常规部署只依赖这两台设备；试验可以在其他机器的隔离环境复跑。Deck 现有系统的用户态、开机运行方式和持久目录仍须实机验证。

| LearnKit 部分 | 处理方式与依据 |
| --- | --- |
| `run.json`、`events.jsonl`、JPEG、`DONE`、人工标签 | 与 RC1 共用。保留现有录像和 Donkey 队列。补充 `context.json` 描述设备安装、任务和用途，并把它纳入冻结清单。 |
| 录制用途、设备与安装档隔离 | 已接入。拒收 `bench`、明确标记为合成的记录、台架/标定模式里发出动作的录像，以及用途为 `shadow` 或 `calibration` 的记录。没有 `context.json` 的旧记录仍可按同一设备单独使用。 |
| 混淆矩阵、召回率、平衡准确率 | 已接入 Donkey 候选报告，与现有各动作计数、旧/新布局和漏停一起显示。矩阵为真值行、决策列。决策含现有置信度回退与传感器否决。 |
| 固定 120 ms 标定和 `body.py` | 仅适合其定义的历史样本离线复算。当前 CoreS3 标定可产生多个脉冲档位，车端测量、EMA、持久化和继电器截止由 `BodyModel`、`BodyCalibration` 和 `Gate` 负责。 |
| 4 帧时序策略和 ToF 结果头 | 作为离线研究候选。其权重是 NumPy `.npz`，当前 Donkey 队列采用已校验的 `.keras`。结果头预测动作后的测距变化，量值不等于车身位移。等有独立真实路线后，再用同一冻结样本比较。 |
| LearnKit 本身的 watcher、候选目录和复核阈值 | 当前 Deck 路径沿用已有 SQLite 队列、旧/新布局门槛和影子审批。附带工具的合成产物只用于验收，模型和日志不进入正式队列。 |

## Deck 本机数据接口

Deck 实机安装与断开 Mac 后的重启验收见 [Steam Deck 部署与验收](Deck-Claude-Deployment.md)。

在 Deck 准备只读的录制上下文文件，按实际安装填写。换车、换镜头位置、改装传感器或切换任务时换 `profile` 或 `task`。

```json
{"profile":"rover01_mount01","task":"indoor_short_step","purpose":"demo","firmware":"实际编译版本"}
```

使用 `station.py --capture-context <文件>`，主机启动时校验一次，之后在每轮新录制中写入 `context.json` 快照。`demo` 和 `correction` 可进入正常筛选；`shadow` 与 `calibration` 用于分析。可选字段为 `firmware`、`vehicle`、`mount`、`floor`、`light`、`car_battery_mv`、`level_surface`、`fixed_boards`、`yaw_sign`。固件的 WebSocket 协议保持原样。

在 Deck 用户目录准备 Python 3.12 环境，依赖版本沿用 `Dockerfile.donkey`。保留完整仓库目录，训练会读取仓库中的预处理代码并冻结源码指纹。先准备本地配对文件及路线计划，例如 `{"old":["heldout-old"],"new":["heldout-new"]}`。CoreS3 的主机目标使用 Deck 的 LAN 地址。以下两个入口由 Deck 的启动机制分别管理，路径和 LAN 地址按实机填写。

```sh
python3 "$pkg/host/station.py" --rover-bind "$DECK_LAN_IP" \
  --pair-key "$state/rover-key" --data "$captures" --models "$models" \
  --capture-context "$state/capture-context.json"

python3 "$pkg/host/donkey_queue.py" --db "$state/training.sqlite" watch \
  --data "$captures" --routes "$state/routes.json" --scratch "$state" \
  --shadow-ready "$state/shadow-ready"
```

在 Deck 浏览器打开 `http://127.0.0.1:8787`。主机默认采集为 `bench`。正式采集时在控制台保存本轮并选择下一轮的 `train` 或 `eval` 分组及路线名，也可用 `--split` 和 `--group` 指定开机后的第一轮。在同一个控制台复盘和标注。通过离线评估的本机候选可直接读取同一个 Deck 控制台的画面进行影子预测。

```sh
python3 "$pkg/host/donkey_shadow.py" "$state/shadow-ready/$job" \
  --console http://127.0.0.1:8787 --seconds 120 > "$state/shadow-$job.jsonl"
```

独立评估仍使用不同路线和独立人工标签。watcher 重新检查修改过的上下文，遇到混用车辆、安装档或任务时记录 `invalid_input`，修正后重新检查。同一 `设备 + profile + task` 范围内才复用已有达标候选。缺少来源证明的旧候选仍可归档；新任务从可验证的同范围候选继续。未达现有门槛时维持原发布状态。

## 验收范围

订立本次比较时，LearnKit 归档在断网、只读根目录、无设备挂载的 Linux ARM64 和模拟 AMD64 环境中复跑。两边十二项测试及合成演示通过，默认训练均把演示样本判为 `need_data`。现有仓库回归另外覆盖上下文复制、校验、候选隔离、统计和断流恢复。Deck 实机冷启动、CoreS3 直连、无 Mac 运行、正式带标签路线数据及硬件标定留待相应阶段验收。
