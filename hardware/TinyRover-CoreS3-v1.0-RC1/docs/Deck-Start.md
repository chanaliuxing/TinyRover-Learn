# 小车主机程序在 Steam Deck 上怎么用（2026-12-28）

安装包不含照片、密钥、网页密码。需要 aiohttp、numpy、Pillow、onnxruntime，不需要 torch 和 cryptography。
onnxruntime 1.21.1 只装它本身就能跑，不用 coloredlogs、sympy、flatbuffers、protobuf、packaging（`pip install --no-deps`）。

```bash
python host/mac_preview.py --bind <Deck 局域网 IPv4> --pair-key <仅本人可读的配对文件> --data <SSD 目录> --manual-bench --page-here-only --keep-free-gb 10 --run-file <Home 每秒更新的文件> --home-proof <只有 Home 能读的密文文件> --eyes <venv 的 python> <model 目录的绝对路径>
```

启动前把 `eye-learning/current.json` 放到 `<SSD 目录>/eye-learning/`。没有它也能跑，用原来的距离估计。

## 启动后默认停着

程序启动、小车连上、断线重连、`/resume` 都不会让车动。只有人在网页上按下，或在 Deck 屏幕上点“让小车自己学”，才动，每次按下只用一次，过期就拒绝。
STOP、断线停车和各项时限与 Mac 上相同：手按着开、一步一步走都是断线 300 毫秒停；**只有“自己跑”是 3 秒**，这是车主 2026-12-26 同意的，由小车固件执行。网页关掉或切走约 1.5 秒，自己跑就结束。

## 从哪里打开

- **先只在 Deck 上看**：`http://127.0.0.1:18788`，启动时带 `--page-here-only`，局域网打不开。带 `--home-proof` 时，本机打开也要密码，见“谁能问本机端口”。
- **要用手机或 Mac 看**：去掉 `--page-here-only`，地址是 `http://<Deck 地址>:18788`，端口固定。
  没设密码之前，别的设备什么都看不到。Mac 上的密码不会带过来。Deck 没有浏览器时用命令设，运行中的程序马上生效：
  `python host/web_login.py <SSD 目录>/web-login.json`。它生成 12 位密码，只在这一次打印，文件里只有哈希。
- 现有保护：密码只存 scrypt 结果；同一地址连错 5 次要等 60 秒；登录 30 天有效；改密码会让所有设备退出。
- 局限：是普通 HTTP，没有加密，只适合家里自己的 Wi-Fi；密码最短 6 位。不要转发到公网。

## Mac 换到 Deck

1. 小车停稳，人在旁边。Deck 上的程序已在运行，配对密钥与小车现用的相同。
2. 在 **Mac** 的网页打开“把小车交给另一台电脑”，填 Deck 的地址，点“换过去”。
3. 小车锁住电机、重启、去连 Deck。Deck 连续 5 秒收到新画面并答复才算成功；60 秒内不行就自动回 Mac。
4. 在 Deck 的网页看到画面和测距，再开。

换回来：同样的步骤，在 **Deck** 的网页填 Mac 的地址。Mac 的程序要还在运行。
Deck 坏了、网页也打不开时：把小车关掉再开，等 3 分钟，它会锁着电机去找 Mac。

## 谁能问本机端口（`--home-proof`）

Deck 上别的程序和应用也够得着 127.0.0.1:18788，所以带这个参数时，本机和局域网一样要登录，网页上也不能改密码（`/share` 没有了）。
Home 不登录：每次请求带 `X-Home: <文件内容>`，文件至少 32 个字符，只有 Home 的可信部分和本程序能读。没带对就当外人。Mac 上不带这个参数，一切照旧。

| 请求 | 要不要证明 | 做什么 |
|---|---|---|
| `POST /pause` | 不要 | 停车并锁住，谁都可以 |
| `POST /resume`、`GET /state` | 要 | 见下面 |
| `POST /look?age=<毫秒>` | 要 | Deck 的页面正亮在屏幕上，`age` 是 Home 上次画它离现在多久；返回和 `/state` 一样的内容 |
| `POST /drive?token=&stamp=&session=&arm=` | 要 | 手指点了一下：开始“一直跑到电量剩 20%”。后三项抄刚才 `/look` 的回答，超过 200 毫秒、停过车、用过的 token 都拒绝；拒绝的原因在 `X-Refused` |

Deck 开始的跑，只靠 `/look` 维持：1.5 秒没有新的就停，和网页关掉一样；开着的网页不能替它维持，反过来也不能。两边都能停。网页切到后台时停止轮询，发给控制台的离开通知只停止这个标签页发起的自主行驶。返回后使用新标签号，不能续上旧的一跑。

## 不会两台一起控制

小车只主动连一台电脑，另一台收不到它的连接，也就没有东西可控制。命令还绑定当次连接并签名，旧命令无效。
两台电脑的程序可以同时开着；这也是自动退回的前提。

这个切换在 Mac 上用两份程序练过，**还没在真车上做过**。

## 暂停：Home 的文件

带 `--run-file` 时，Home 要每秒更新这个文件的时间。文件不在，或 3 秒没更新，就是暂停：正在走的先停，新的一律拒绝。
旁边的 `home` 文件里是 Home 写的原因（`talk`、`rover-answer`、`hot`，别的都当作 Home 还没好），网页把它说成白话。
画面、心跳和停止键照常。恢复更新只解锁，不会接着走，按钮不到 1 秒自己回来，中间小车重启过也一样。暂停时摄像头模型不算图。

## 状态

`GET http://127.0.0.1:18788/state`，只给本机（带 `--home-proof` 时只给 Home），返回 JSON：`paused` 已暂停；`why` 为什么（`talk`、`hot`、`home`、`lock`）；`locked` 有一次停车锁着，等 `/resume`；`moving` 正在动（`true`、`false`，`null` 表示不知道，要当作可能在动）；
`driving_by_itself`、`connected`、`refused`（不能自己跑的原因，空就是可以）、`no_start`（同上，再加电量不到 20%）、`nonstop`、`by_home`（这一跑是 Deck 屏幕上点的）、`over`（主机这边为什么结束）、`ended`（上次为什么结束）、`camera_model`、`picture_ms`、`battery`、`front`、`rear`、`firmware`。

## 录像放在哪里、怎么留空间

`<SSD 目录>/captures/<纳秒时间>-<小车开机编号>-<会话号>/`：每连上一次一个目录。
里面是 `run.json`（小车信息）、`events.jsonl`（每行一个 JSON，`logged_ns` 是开机以来的纳秒；整理后是内容相同的 `events.jsonl.gz`）、`<序号>.jpg`（320×240 彩色）。有 `DONE` 表示正常结束，没有也是有效录像。
正在写的是名字最大的那个目录，不要动它。

`--keep-free-gb 10`：剩余空间低于 10 GB 就不再存录像，画面会断；低于 10.2 GB 就不让开始自己跑，网页写“存储快满了”。
**程序自己不删任何录像**，照片类别见文末。Mac 上 2 天多的录像约 5.7 GB，那时停着的照片也全存；现在见文末“停着时少存”。

## 量 10 分钟连接

```bash
python host/link_check.py <SSD 目录> 600 report.json
```

车停着、锁着都行，不会让它动。报告有往返时间、最长一次没有回音，以及每分钟超过 150、250、300、1000、3000 毫秒的次数；断线再连的空档也算在内。

## 对话时先停稳

也可以直接叫（只限本机），它会等小车确认停稳再回答：

```bash
curl -X POST -H "X-Rover: pause" http://127.0.0.1:18788/pause
```

- 回 200 `standing`：小车自己确认停稳了，才可以开始对话。
- 其他任何结果：没有确认，摄像头程序要继续有处理器可用。最多等约 3 秒。
- 两种情况都已锁住，直到 `POST /resume`。`/resume` 只解锁，不会让车走。程序重启后不再是暂停状态。
- 小车不自己跑时，摄像头模型不算图，不占处理器。

## 测速（假图片，不连小车）

```bash
ROVER_EYE_THREADS=2 python host/eye_speed.py <venv 的 python> <model 目录> <含 current.json 的目录> 60 5
```

90% 的图要在 300 毫秒内有答案，否则不自己跑。1 线程和 2 线程各测一次。

带 `--home-proof` 时跑完不自动学习，什么时候学由 Home 定。切换测距模型后，没人开车时两三秒内看路程序自己重开，用新的。

## 26767d7 之后（下一个版本号）

**学习在 Deck 上跑**：`eye_learn.py` 看图改用 `depth.onnx`，只要 torch（处理器版）、numpy、Pillow，不要 transformers。

```bash
nice -n 19 python host/eye_learn.py <model 目录> <SSD 目录>/eye-learning <SSD 目录>/captures
```

先把 Mac 的整个 `eye-learning/`（`seen/`、`basis.npz`、`exams.jsonl`、`current.json`）搬过去。没有 `auto` 文件时，学到的只存成
`candidate.json`，**不会自己上车**；换上车要车主同意。车主同意考试通过后自动用。当前版本尚未接入夜间测距学习，Home 不建 `auto`，待能回退并验收后再启用。
换上前把原来的存成 `previous.json`；`python host/eye_learn.py --back <SSD 目录>/eye-learning` 退回一步，两个互换，之后要有新录像才会再换。
在 Deck 上要多久、占多少内存，还没有在真机上测。

**照片类别**：`python host/photo_kinds.py <captures> [--exam 名单] --write`，在每个录像目录写 `kinds.json`，只标不删。
不带 `--write` 只算总数。正在写的那个目录跳过。

| 类别 | 是什么 | 清理规则（车主 2026-12-26 同意） |
|---|---|---|
| exam | 人挑的整段录像，写在名单里 | 从不自动删 |
| event | 碰撞、倾斜、急停、断线前 3 秒到后 1 秒；`before` 是出事前最后一张 | 和车主标的、exam 合计 5 GB |
| near | 差点碰上：朝那边开时，前测距连着两次小于 350 毫米（后 300），没有碰；前 3 秒到后 1 秒，`mm` 是最近距离 | 和 event 一样留 |
| compare | 每个事件配最多三段普通行驶 | 跟着 event 留 |
| drive | 正在开的前后 2 秒内 | 30 天或 1 GB |
| stand | 其余 | 500 MB |

`kinds.json`：`{"version":1,"exam":false,"parts":[{"first":1,"last":85,"kind":"stand"}, …]}`，`first`、`last` 是照片序号，两头都算。
没有类别的照片（日志坏了）一律留着。日志要一直留，可以是压缩的。
Mac 上全部录像试算：stand 228624 张 1795 MB，占照片容量约八成；event 78 MB，compare 199 MB，drive 126 MB。

## 停着时少存，日志压缩，挑训练片段（2026-12-28，还没在真车上试）

只改电脑上的程序，不用刷固件。

- **停着时**：网页照常看到每张画面，但照片只在内存里留 5 秒，每 30 秒存一张。一开动、被碰、倾斜、急停或断线，就把前 5 秒补存下来，
  之后 5 秒也全存。`rounds.py`、`collect_views.py` 这类要读照片文件的程序，向 `/frame` 要画面时不带 `after`，从下一张起 4 秒内全存。学习页录制、升级试用期也全存。
- 日志仍有每张照片的一行；没有马上存的带 `"held":1`。带这个标记又没有文件，是有意不留，不是丢帧。`gap` 仍只说路上丢的。
- **会少什么**：停着时画面里有人走过、但没碰到小车，这种照片不再留。程序被强行结束时，内存里那 5 秒也没了。
- **录像结束后**：没人开满 30 秒，网页程序用最低优先级跑 `tidy.py --finish`：写 `kinds.json`、`training.json`，再压缩日志。压完读回核对一致才删原文件。
  只碰带 `TIDY` 标记的录像，也就是新程序自己录的；有人开车立刻停，之后重做。小车一直连着、歇下来满 30 分钟的录像会换一个新目录，旧的才能整理。
- 读录像的程序都用 `event_log.open_log(目录)`，压没压缩都能读。跟着正在写的日志走的程序照旧读 `events.jsonl`。

```bash
python host/tidy.py <captures>                                   # 只看：各类照片和日志多大
python host/tidy.py <captures> --compress                        # 压缩以前的日志，内容不变
python host/training_list.py <captures> --page 抽看.html          # 训练清单，和随机 20 段的抽看网页（只在本机）
python host/tidy.py <captures> --exam 名单 --list 可删清单         # 只列清单，不删
python host/tidy.py <captures> --delete 可删清单                   # 车主看过清单并同意后才用
```

训练清单只收小车自己在动、画面真的在变的片段：碰撞、差点碰上、对照、普通行驶。插着 USB、原地没动、考试录像、大半太暗或模糊的不收，并按原因计数。
模糊的界线只用人造模糊调过，没有真照片核对，所以要抽看。

云端用假小车量过各 60 秒（12 张/秒，每张约 8 KB，日志按固件格式）：停着开网页，每小时照片 360 → 1 MB，日志 80 MB，录像结束压缩后 12 MB。
心跳间隔、按下、松开和断线停车的时间与原来没有差别。
