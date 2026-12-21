# TinyRover · CoreS3 1.0 RC1

这是实车台架候选版，请先读 docs/TinyRover-Guide.pdf。以单台 M5Stack CoreS3、两块 U131 和原厂遥控器为目标。适配 TinyRover-Learn 提交 a7a67a35e196a23836f6d4d5465c75c76c291226 的离线回放检查器。解压目录可作为原仓库的 hardware/ 子目录，原训练和硬件命名空间分开。没有云账号、配对密钥、家庭 Wi-Fi 信息、真实照片或已训练驾驶模型。

## 本机长按台架更新

已烧录原 RC1 合并镜像的 CoreS3，可把 `TinyRover-CoreS3-v1.0-RC1-local-hold.app.bin` 写到 `0x10000` 更新应用并保留 NVS 配网设置。新版点一次 LOCAL 即可长按任意方向，松手停止。FL、FR、BL、BR 同时保持前进或后退与转向。停留在 LOCAL 期间可以依次长按不同方向。STOP 退出 LOCAL；离线时也可在开机提示处按住屏幕下半部进入台架。LOCAL 沿用原台架 TEST 的测距行为，请在架空条件下验证输出。

新版仍支持持续远程授权。点 WEB ARM 后，同一连接内保持授权。STOP、断线、重启或安全检查失败都会重新锁定远程控制。原 RC1 合并镜像和 PDF 对应最初交付版本，`TinyRover-CoreS3-v1.0-RC1-persistent-arm.app.bin` 对应先前只更新远程 ARM 的版本。

## 网页台架长按

把 `TinyRover-CoreS3-v1.0-RC1-web-bench.app.bin` 写到 `0x10000` 并启动本目录的主机程序。车轮架空后，在 S3 屏幕点 WEB BENCH，再在网页按住方向。松手、移出按键或失去续报即释放。台架模式允许未接测距时试前后和组合动作。日常网页点动仍走 WEB ARM。两种模式都可用 STOP 锁定。

## 台架直控版

把 `TinyRover-CoreS3-v1.0-RC1-direct-bench.app.bin` 写到 `0x10000`。S3 屏幕可以直接长按方向。启动已配对的主机后，网页方向键也会自动就绪。本机触屏优先于网页，松手后网页可重新长按。STOP、松手或断线释放输出，重连后需要重新按方向。此应用保留配对验证和触摸超时，台架方向输出无需测距。需要普通测距保护的网页点动时，可刷回上面的 web-bench 应用并使用 WEB ARM。

## 不接车也可以先看控制台

在本目录启动 Mac/Linux 终端。推荐 Python 3.11 或 3.12，首次安装依赖需联网。Linux 若没有 venv，请先安装该 Python 版本的 venv 支持。

```bash
bash start.sh
```

浏览器打开 http://127.0.0.1:8787/ 。实机尚未连接时，可以在同一目录第二个终端运行以下命令模拟 60 秒。不要同时接入真车。代码标识 SIM，自动训练会跳过该数据。

```bash
.venv/bin/python tests/sim.py 60
```

实机与模拟器共用一个连接名额。实机操作见 PDF。主机首次启动会生成 .rover-key，安装包和仓库中都不应包含它。默认 bench 只录制。局域网只开放 TCP 8765 给车，控制台仅监听本机。手机可用于配网，不能直接访问该主机控制台。不要公开 WS 服务或端口转发给公网。

## 可复现工具

- [Donkey 训练部署与无车验收](docs/Donkey-Replay.md) 说明如何启动、检查和重启 watcher，以及如何在隔离容器内重跑软件闭环。
- docs/Protocol.md 说明数据、校时、授权和可能的失效。
- docs/Learning.md 说明训练、复盘、云端服务与模型审批。
- tests/gate.cpp 引用固件本身的状态机。tests/learning.py 使用一次性临时目录和 9088 回环端口，先关闭已有 worker。
- 在电脑运行以下命令。构建程序的板包使用 Arduino-ESP32 2.0.17，库版本见下。Arduino IDE 打开 firmware/cores3/TinyRover/TinyRover.ino 即可。构建和烧录请在移除遥控器电池、切断小车电源、断开输出的状态下进行。

```bash
g++ -std=c++11 tests/gate.cpp -o /tmp/tinyrover-gate && /tmp/tinyrover-gate
.venv/bin/python tests/learning.py
arduino-cli core install esp32:esp32@2.0.17 --additional-urls https://espressif.github.io/arduino-esp32/package_esp32_index.json
arduino-cli lib install --no-deps NimBLE-Arduino@1.4.3 VL53L1X@1.3.1 VL53L0X@1.3.1
arduino-cli compile --fqbn esp32:esp32:m5stack-cores3 --output-dir out firmware/cores3/TinyRover
```

编译前，将 GitHub 上 M5Unified 和 M5GFX 的 `0.3.1` 标签检出到 Arduino sketchbook 的 `libraries/` 目录。

固件用 Arduino CLI 1.6.1 编译，本地手动安装核心的供应商目录名为 espressif，板管理器安装时为 esp32。合并镜像用 esptool 4.5.1 将 0x0 bootloader、0x8000 partitions、0xe000 boot_app0.bin、0x10000 应用写入同一文件。只有合并镜像可以在网页按 0x0 写入，独立应用不行。请备份原固件及 NVS。库许可见 licenses/，Arduino 核心见 https://github.com/espressif/arduino-esp32/tree/2.0.17 。

## 实测范围

编译与分区合并校验、GPIO 逻辑单测、真实主机程序接入模拟设备、Chrome 无头浏览器测试、JPEG 与回放 API 对接、合成数据训练与回环 worker 测试均已完成。固件本身没有实机运行或射频测试。测试数字不能当作实车指标。先给驱动电机准备可直接切断电源的独立开关，并确认小车失去发射信号时的行为。遥控器松键不等于刹车。
