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
