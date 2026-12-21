# Steam Deck 部署与验收 · 给 Deck 上的 Claude

本次交付使用 `chanaliuxing/TinyRover-Learn` 的 `codex/learnkit-deck` 分支。请记录实际检出的完整提交号。CoreS3 负责标定和继电器，Deck 负责采集、标注、训练、评估和只读影子预测。验收分两步，先在 Deck 上跑合成闭环，再拔掉 Mac 依赖，验证 Deck 重启后能自己接回 CoreS3 并恢复新帧。

全程保持小车动力和遥控器输出物理断开，CoreS3 单独供电。只操作配网、主机进程和回环读流。不要刷固件、启动标定、触摸方向键或发送驾驶命令。现场无法确认动力隔离时，完成合成验收即可，实机阶段标记阻塞。

## A. 在 Deck 本机跑合成闭环

1. 检查 Deck 当前系统的用户态、CPU 架构、Python/容器支持、开机服务监督机制、网络接口和重启后仍可写的目录。按实际环境选择运行方式。用 [Dockerfile.donkey](../Dockerfile.donkey) 的固定版本作为 CPU 依赖基线，先做导入检查。保留完整仓库。安装和构建可临时联网，合成验收本身使用隔离环境。
2. 从仓库根目录执行下列原生示例。`PYTHON` 指向 Deck 上准备好的解释器，验收目录独立于正式采集和模型目录。支持 Docker 时也可用同一镜像，仓库只读挂载，设置 `--network none` 和可写临时目录。测试内部使用回环模拟摄像头，不连接 CoreS3。

   ```sh
   pkg=hardware/TinyRover-CoreS3-v1.0-RC1
   export TF_NUM_INTRAOP_THREADS=2 TF_NUM_INTEROP_THREADS=2 OMP_NUM_THREADS=2
   "$PYTHON" "$pkg/tests/test_capture.py"
   "$PYTHON" "$pkg/tests/test_donkey_replay.py"
   "$PYTHON" "$pkg/tests/donkey_queue.py"
   "$PYTHON" "$pkg/tests/donkey_software_loop.py"
   ```

3. 保存源码 SHA、依赖版本、退出码和日志。完整演练应从空队列生成首代候选，重启 watcher 后复用，新增样本后生成第二代。现有夹具的第二代预期为 `tie_only`，首代保留。还应看到一次模拟断流恢复和测试数据库中的复核及回滚。`scope=synthetic_software_only` 的分数只用于软件验收，临时样本、队列、模型和审批状态均留在测试目录。

## B. Deck 开机自动接回 CoreS3

1. 在 Deck 的持久目录建立 `captures/`、`models/`、`state/` 和 `evidence/`。用实际开机启动机制托管 station 和 watcher，记录服务定义并配置崩溃后重启。Deck 使用车端可达的稳定局域网 IPv4，优先用路由器的地址保留。station 的 `8765/tcp` 仅在可信局域网使用，控制台保持本地回环 `8787/tcp`。服务等网络可用后启动，或在绑定地址尚未就绪时自动重试。
2. 用本机受限文件保存 32 字符的小写十六进制配对密钥，文件权限设为 `0600`。使用 CoreS3 现有 SETUP 界面更新主机 IPv4 和配对密钥，沿用原 2.4 GHz 网络。本机可在 S3 屏幕显示的热点设置页操作，通常为 `http://192.168.4.1`。保存设置会使 CoreS3 正常重启。随后 Deck 回到原局域网。密钥与 Wi-Fi 密码留在设备本地，日志、回执和 Git 均不包含凭据。
3. 本机服务入口如下。路径全部填写为 Deck 的绝对路径。 `capture-context.json` 示例见 [LearnKit 集成文档](LearnKit-Review.md)；`routes.json` 可用 `{"old":["heldout-old"],"new":["heldout-new"]}` 作为部署初值。站点的控制台用 Deck 本机浏览器打开。实际静止录像保持 `bench`，正式 watcher 可以正常运行并等待合格示范。

   ```sh
   "$PYTHON" "$pkg/host/station.py" --rover-bind "$DECK_LAN_IP" \
     --pair-key "$state/rover-key" --data "$captures" --models "$models" \
     --capture-context "$state/capture-context.json" --split bench --group deck-stationary

   "$PYTHON" "$pkg/host/donkey_queue.py" --db "$state/training.sqlite" watch \
     --data "$captures" --routes "$state/routes.json" --scratch "$state" \
     --shadow-ready "$state/shadow-ready"
   ```

4. **重启前基线。** 关闭 Mac 上的 station，并让 Mac 断网或关机。Deck 上不使用 SSH 隧道、Mac 挂载目录或 Mac 上的代理。验证 CoreS3 与 Deck 的 `8765/tcp` 直连，记录对端、Deck 的本次启动标识和时间戳。打开 `http://127.0.0.1:8787/` 确认画面。按下面的只读帧检查采集基线。
5. **重启后验收。** 仅重启 Deck，CoreS3 继续供电。证据要显示 station 和 watcher 由开机服务启动，且无需手动启动进程、重配网络或重启 CoreS3；服务恢复后采到连续更新的 live JPEG。记下从 Deck 启动到首张有效新帧的耗时、前后 Deck 启动标识、CoreS3 的 `epoch`、`session` 和帧号，以及旧录像/SQLite 仍可读取。再重启一次 Deck 上的 station 单进程，确认 CoreS3 自动重连、画面再次恢复。若超时或恢复依赖手动操作，记录耗时和日志，标记失败或阻塞。

### 只读帧检查

使用 `donkey_shadow.py` 已有的 `Console` 客户端。下列命令等待同一会话中三个帧号递增的有效新帧，核对摄像头状态、STOP、帧号、会话和 JPEG 哈希，只记录元数据。两次状态读取之间刚好换帧时自动重试。用于重启前和重启后，在不同回执文件中保存结果。

```sh
PYTHONPATH="$pkg/host" "$PYTHON" - <<'PY'
import json
import time
from urllib.error import URLError
from donkey_shadow import Console
from policy import digest

console = Console("http://127.0.0.1:8787")
deadline = time.monotonic() + 90
started = time.monotonic()
collected = []
while time.monotonic() < deadline:
    try:
        before = console.state()
        seq, jpeg = console.image()
        after = console.state()
    except (URLError, TimeoutError, ValueError):
        time.sleep(0.1)
        continue
    frame = before["frame"]
    identity = (frame.get("epoch"), frame.get("session"))
    following = after["frame"]
    if (
        before["camera"] == after["camera"] == "live"
        and frame.get("active") == following.get("active") == "STOP"
        and seq > 0 and seq == before["seq"] == frame.get("seq")
        and None not in identity and identity == (following.get("epoch"), following.get("session"))
        and jpeg and digest(jpeg) == frame.get("sha256")
    ):
        if collected and identity != collected[-1]["identity"]:
            collected.clear()
        if not collected or seq > collected[-1]["seq"]:
            collected.append(dict(identity=identity, seq=seq, jpeg_sha256=digest(jpeg),
                                  wall_ns=time.time_ns(), wait_s=round(time.monotonic() - started, 3)))
            if len(collected) == 3:
                break
    time.sleep(0.1)
print(json.dumps({"status": "pass" if len(collected) == 3 else "fail", "frames": collected}))
raise SystemExit(0 if len(collected) == 3 else 1)
PY
```

## 交回结果

交回部署所用 Git SHA、Deck 运行环境、服务定义和可复做的一页安装步骤。随附 `synthetic.log`、重启前/后的取流结果、station 与 watcher 的启动/恢复日志，以及一份 `acceptance.json`，分别标记 `synthetic_loop`、`direct_no_mac`、`deck_reboot_camera`、`station_restart_camera` 为 `pass`、`fail` 或 `blocked` 并附原因。CoreS3 持续供电时，恢复证据应显示同一启动标识下的新会话，或清楚记录现有固件实际报告的变化。真实路线效果和实车标定留待各自阶段验收。
