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
