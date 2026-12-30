# Simulated driving

Everything here runs in Docker without a network and never talks to a vehicle.

    docker build -t tinyrover-drive-sim sim        # needs the tinyrover-donkey-replay:checked base image
    sim/run.sh OUT train --rooms 40                # about 22 minutes with SIM_CPUS=7
    sim/run.sh OUT exam --first 2000               # 20 rooms; choose a set not used before

How it drives: `host/freespace.py` estimates from one picture how far it is clear in 20
directions. `host/autopilot.py` keeps what it saw on a small map and picks one short step.
The rover's real Gate code times every step and enforces the range limits.

`sim/real_check.py` compares the estimates with the front range sensor on recorded floor
pictures. Those pictures were never trained on, but four of them were used to fit the
simulated camera's height and tilt, so they are not a fully independent test.

## Results, 2026-12-26

Standard, fixed beforehand: 20 unseen rooms, 150 steps each, no crash, at least 70 % of the
ground the all-knowing teacher covers. Model sha256 `36c3a06eb2850cfc17fc69ebf1e993c2194e66b7c71bb78c090de5797321cdd5` (not in Git).

| Rooms | Case | Crashed | Stuck | Ground, of teacher |
|---|---|---|---|---|
| 32000-32019 | normal | 0 | 5 | 98 % |
| 33000-33019 | normal | 0 | 1 | 74 % |
| 32000-32019 | weak battery | 0 | 3 | 62 % |
| 32000-32019 | ranges see 1.3 m | 0 | 4 | 84 % |
| 32000-32019 | same, "nothing in range" blocks, as the firmware does today | 0 | 8 | 36 % |
| 32000-32019 | range sensors only, no camera | 3 | 0 | 60 % |
| 32000-32019 | this driver with perfect distances | 1 | 4 | 63 % |

The simulated exam is passed, but the last row shows the driver itself can still touch
something: no crash in 40 rooms is not proof that it never will. "Stuck" means it stopped
and asked for a person, mostly with less than 35 cm ahead and 30 cm behind.

Real floor pictures (1004 pictures, four scenes, one room, evening light):

| Range sensor | Network, median |
|---|---|
| 0.22 m | 0.57 m |
| 0.36 m | 0.20 m |
| 0.72 m | 0.48 m |
| 1.25 m | 1.05 m |
| 2.18 m | 0.65 m |

**Not good enough to drive the real rover.** Mostly it is too cautious, which only costs
ground, but a dark board filling the view looked farther than it was. The front range
sensor covers straight ahead, nothing covers the sides. Next: record real floor pictures
in several places and lights, fine-tune on some and test on others.

Not measured on the real car: how it turns, its turning radius, the camera's field of
view and the range sensors' cone.

## Ready-made depth model on real pictures (2026-12-26)

Depth Anything V2 Small (Apache-2.0, revision `5426e4f0`) against the front range sensor, on 1174 floor
pictures from one home. Relative depth was turned into metres with the camera height and pitch, fitted on the
floor just ahead; the range sensor was not given to it.

| Sensor median | Model median | Judged much too far | Pictures |
|---|---|---|---|
| 0.19 m | 0.39 m | 74 % | 31 |
| 0.36 m | 0.47 m | 23 % | 22 |
| 0.79 m | 0.71 m | 4 % | 222 |
| 1.25 m | 1.29 m | 4 % | 683 |
| 2.18 m | 1.95 m | 10 % | 186 |

Rank correlation 0.72, against 0.27 for our own network, so ours is no longer developed. Closer than about
35 cm the obstacle hides the floor that the scale comes from, and the model must not be believed. Thirty
pictures gave no scale at all. The camera pitch was fitted on some of these scenes and most pictures repeat a few
views, so this is not an independent test. That needs new places, collected with `host/collect_views.py`.
Speed on the Mac GPU was 31 ms a picture at 252 x 336; the Steam Deck is untested.

### Depth Anything V2 Small：新地点复测（2026-12-26，V18，画面已翻正）

边走边拍的 20 处、40 张，同一个家，之前没有用来调过任何参数。252 px、容差 0.12，参数与上次相同；
Mac 上约 25 ms 一张。前测距视角约 27 度，所以取画面中间正负 60 px 比较（先用正负 24 px 算过，
偏在一侧的物体会漏掉，4 处明显偏远）。换宽范围是看过第一次结果后才定的，因此下面的成绩略偏乐观。

- 前测距有读数的 15 处（0.72 到 1.58 m）：误差中位数 13 %，10 处在 25 % 以内，1 处偏远超过 50 %（0.93 m 估成 1.49 m）。
- 前测距读不到的 5 处：3 处估为 1.8 m 以上；1 处报 0.79 m，画面右侧确有墙角；1 处报 0.57 m，疑为误报，当时车骑在门槛条上，车头翘起。
- 没有 0.7 m 以内的样本。上次近于 0.35 m 时大多估得太远，所以近处仍只能靠测距停车。

结论：可以作为“哪边空”的参考输入继续做影子验证，不能代替测距，也还没有控制过小车。

整个“走、教、学”闭环的推演见 `sim/wide_turns.py` 和 [Driving-Loop](../docs/Driving-Loop.md)。

Coming to a person who calls it: `sim/summon_rooms.py` and [Summon](../docs/Summon.md).

### V36 和 V41 继电器间隔（仅离线）

在硬件目录用 `PYTHONPATH=host:tests python3 -B -m unittest test_roam_pauses` 跑合成用例。Deck 在空闲整理子进程中用 host/roam_pauses.py 覆写最近一次有 ROAM 的封存记录的匿名数字摘要。工具只处理已封存事件，不读照片、音频或位置文件，不连接控制台。真实资料另需授权。现有 inspect_run 和 outcomes 涉及图像，因此这里只复用 event_log 和 drive_labels.after。

- forward_forward、forward_back 包含带转向的前进、后退。last_push_ms 是断动力前最后一个动作的通电时长，off_ms 为同一 ROAM 下 Gate.end 到下一动作 Gate.start 的间隔。没有实际车速。coast_possible 表示前进阶段仍有正估速，不能证明滑行或限速。range_expired、range_invalid 表示间隔内有相应测距快照，不能证明断电原因。
- 不用 cmd.action 判断停车。相邻采样超过 200 ms、动作跳号或缺边沿不补时长，missing 是证据缺口次数。exits 只认匹配车端退出后的 roam.why，link_timeout 表示固件续期超时，不能定位传输故障。between_runs_ms 是连续模式主机 roam_end 到下次已观察到运行的 roam_start 的间隔，不与车钟混算。未观察到的时段无法定性。
