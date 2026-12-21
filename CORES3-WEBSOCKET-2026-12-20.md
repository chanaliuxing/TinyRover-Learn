# CoreS3 WebSocket 断线实测日志

记录时间为 2026-12-20，美国东部标准时间（UTC−05:00）。以下是 Mac 主机终端、CoreS3 上报和 Mac 网卡抓包的节选。主机日志保留事件类型、错误类型和时间，抓包以端点角色替代 IP 与硬件地址。

## 实机镜像

- 镜像为本地编译的 CoreS3 RC1 断线诊断版，包含 `b860da6` 的摄像头单帧缓冲修复。
- 从应用分区 `0x10000` 回读 1,368,176 字节，与写入镜像逐字节一致。
- 镜像 SHA-256 为 `bd446ebdd73420939f1a8933674acac846f25aa805d1dcbf230db78d53998607`。以下日志来自这份镜像的实机运行。

## 21:04:39 主机断线与重连

这一段没有 `stream:` 行，终端输出的是 `link` 事件。下列代码块为原始 `link` 行的节选，行前补有本地时间。

```text
21:04:39.157 link {"event": "disconnected", "wall_ns": 1797818679157256000, "epoch": "178877F9F829A971", "session": 2762342627, "reason": "transport_ended", "detail": "ConnectionResetError", "close_code": null, "terminal": "CLOSED", "last_uptime_ms": 155372, "last_rssi": -31}
21:04:54.234 link {"event": "connected", "wall_ns": 1797818694234125000, "epoch": "178877F9F829A971", "session": 983712579, "reset_reason": 1}
21:04:54.457 link {"event": "preview_resumed", "wall_ns": 1797818694457159000, "epoch": "178877F9F829A971", "session": 983712579, "previous_session": 2762342627, "same_boot": true, "gap_ms": 15299}
```

同一个旧会话的板端事件如下。时间是 S3 自启动以来的毫秒数。

```text
140325 websocket_connected
153975 application_heartbeat_late detail=303
155551 websocket_disconnected
155558 websocket_disconnected
```

应用心跳迟到记录比第一条板端断线记录早 1,576 ms。画面停止期间，S3 与路由器的 ping 均为 16/16，Mac 观察到的 USB 设备节点保持一致，重连后收到了有效 JPEG。主机从记录旧会话断开到接受新会话约 15.08 秒。

## 20:54:18 TCP 关闭方向

```text
20:54:18.175967  S3  -> Mac  FIN + ACK，附带 319 字节 TCP 数据
20:54:18.176757  Mac -> S3   FIN + ACK
20:54:18.177814  S3  -> Mac  RST + ACK
20:54:18.179537  S3  -> Mac  RST + ACK
20:54:18.181926  S3  -> Mac  RST + ACK
20:54:18.183227  S3  -> Mac  RST + ACK
20:54:33.194551  S3  -> Mac  新连接 SYN
```

S3 先发 FIN，随后发 RST。主机记录画面间隔 15,219 ms，重连前后启动标识一致。

## 20:59:24 从握手到断线的抓包

```text
20:59:14.572352  S3  -> Mac  WebSocket PING
20:59:14.572655  Mac -> S3   WebSocket PONG
20:59:24.697762  Mac -> S3   68 字节 TCP 数据
20:59:24.749876  S3  -> Mac  FIN + ACK，附带 917 字节 TCP 数据
20:59:24.751295  Mac        ConnectionResetError
20:59:39.980720  Mac        确认恢复出图，画面间隔 15,228 ms，启动标识一致
```

从主机接受 WebSocket 到 FIN 约 10.19 秒。捕获到 PING/PONG 往返，也没有捕获到 WebSocket CLOSE 帧。这一轮可以排除 S3 默认的 120 秒 WebSocket PONG 超时。

## 待确认的触发原因

固件 `Link.h` 调用 `esp_websocket_client_send_bin()` 时传入 120 ms。底层发送失败和接收失败都可能主动关闭 TCP，板端现有的 `websocket_disconnected` 事件没有携带具体读写错误。因此 120 ms 发送失败仍是待验证的假设。21:04 的应用心跳迟到和 20:59 的 WebSocket PING/PONG 属于不同层级，前者只是记录 S3 没有及时处理下一条应用心跳。这些样本中主机在 FIN/RST 到来时就记录了旧连接退出，日志未显示主机等待 8 秒才释放旧会话，也没有新连接被拒的记录。

两轮在 ToF 拆下且前后测距均未更新时仍出现相同的 TCP 重置，重连时启动标识一致。另有一轮在主机记录 WebSocket PONG 超时后以新的启动标识上线，属于观察到的重启事件。
