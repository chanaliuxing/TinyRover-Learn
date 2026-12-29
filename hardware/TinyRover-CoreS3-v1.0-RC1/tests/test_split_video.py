"""Two loopback TCP connections, signed simulated CoreS3. No hardware endpoint."""
import asyncio
import json
import time
import test_mac_controls as fixture

class SplitVideo(fixture.DriveFixture):
    async def asyncSetUp(self):
        self.dual = True
        await super().asyncSetUp()
        self.watchdog = asyncio.create_task(self.s.watchdog())
        self.addCleanup(self.watchdog.cancel)

    async def start_hold(self):
        self.assertEqual(await self.post("begin"), 200)
        self.assertEqual(await self.post("hold"), 200)
        await self.command("HOLD")

    async def test_separate_sockets_release_during_video_stall(self):
        t = self
        self.assertIsNot(t.ws, t.video)
        self.assertEqual((await t.client.get("/pad")).headers["X-Drive"],"ready")
        await self.start_hold()
        # No more JPEGs. Keep only control connected and responsive.
        for _ in range(14):     # 14 driving heartbeats, over 600 ms without video
            await t.pad_ack(await t.command("HB"))
            self.assertEqual(await t.post("hold"), 200)
            await t.command("HOLD")
        self.assertEqual(t.seq,1)
        self.assertEqual(await t.post("release"),200)
        await t.command("REL")
        self.assertEqual(await t.post("hold"),409)
        self.assertEqual(await t.post("begin",token="b"*36),409)
        await t.frame("STOP")
        self.assertIsNone(self.s.bench_hold)

    async def test_video_cannot_supply_control_heartbeat(self):
        t = self
        await self.start_hold()
        for _ in range(3):
            await asyncio.sleep(.061)
            await t.frame("FL")
            self.assertEqual(await t.post("hold"),200)
            await t.command("HOLD")
        await t.command("REL")
        self.assertIsNone(self.s.bench_hold)
        self.assertEqual(self.s.blocked(fixture.station.clock()),"control_timeout")
        await t.frame("FL")
        self.assertEqual(await t.post("hold"),409)

    async def test_control_close_retires_video_and_gesture(self):
        t = self
        await self.start_hold()
        await t.ws.close()
        await asyncio.wait_for(t.video.receive(),1)
        self.assertIsNone(self.s.bench_hold)
        self.assertEqual(await t.post("hold"),409)

    async def test_retire_idle_video_then_resume_on_same_control_session(self):
        owner = self.s.ws
        self.assertIsNotNone(self.s.video_ready)
        await self.video.close()
        for _ in range(100):
            if self.s.video_ws is None:
                break
            await asyncio.sleep(.002)
        self.assertIsNone(self.s.video_ws)
        self.assertIsNone(self.s.video_ready)
        self.assertIs(self.s.ws, owner)
        await self.pad_ack(await self.command("HB"))
        self.video = await self.client.ws_connect("/video")
        await self.frame("STOP")
        self.assertIs(self.s.ws, owner)
        self.assertIs(self.s.video_owner, owner)
        self.assertIsNotNone(self.s.video_ready)
        self.assertEqual(self.s.video_seq, 2)
        self.assertIsNone(self.s.bench_hold)

    async def test_video_drop_and_replay(self):
        t = self
        await self.start_hold()
        await t.video.close()
        await t.command("REL")
        self.assertIsNone(self.s.bench_hold)
        for packet in (b"unsigned", fixture.station.sign(self.s.key,b'{"type":"ack"}\n'),
                       fixture.station.sign(self.s.key,json.dumps(dict(type="frame",epoch=t.epoch,
                               session=9,seq=1)).encode()+b"\n"+t.jpeg)):
            bad = await t.client.ws_connect("/video")
            await bad.send_bytes(packet)
            await bad.receive(timeout=1)
            self.assertTrue(bad.closed)
        self.assertIsNone(self.s.video_ws)
        t.video = await t.client.ws_connect("/video")
        await t.frame("STOP")
        self.assertEqual(self.s.video_seq,2)
        self.assertEqual(await t.post("hold"),409)

    async def test_imu_and_arm_block_even_while_video_healthy(self):
        t = self
        await self.start_hold()
        await t.pad_ack(await t.command("HB"),hit=1)
        await t.command("REL")
        await t.frame("STOP")
        self.assertTrue(self.s.last["hit"])
        self.assertFalse(self.s.ready(fixture.station.clock()))

    async def test_changed_arm_never_resumes_old_gesture(self):
        t = self
        await self.start_hold()
        await t.pad_ack(await t.command("HB"),arm=8)
        await t.command("REL")
        self.assertEqual(await t.post("hold"),409)
        await t.pad_ack(await t.command("HB"))
        await t.frame("STOP")
        self.assertEqual(await t.post("hold"),409)

    async def test_camera_traffic_cannot_replay_control_ack(self):
        t = self
        cmd = await t.command("HB")
        before = self.s.last_rx
        forged = dict(type="ack", epoch=t.epoch, session=9, serial=int(cmd[1]),
                      seq=0, result="hb", rx_us=9, pad=dict(arm=99))
        await t.video.send_bytes(fixture.station.sign(t.s.key,json.dumps(forged).encode()+b"\n"))
        await t.video.receive(timeout=1)
        self.assertTrue(t.video.closed)
        self.assertFalse(t.ws.closed)
        self.assertEqual(self.s.last_rx,before)
        self.assertEqual(self.s.last["arm"],7)

    async def test_reverse_replays_real_ack_delay(self):
        await self.start_hold()
        now = fixture.station.clock()
        # HB sent 256 ms ago, response received 236 ms ago. The next
        # acknowledgement arrived 14 ms after the old implementation stopped.
        self.s.acks[2103] = now-256_000_000
        self.s.on_ack(dict(type="ack", result="hb", serial=2103, session=9, rx_us=1,
                           pad=dict(self.s.last, active="FL")), now-236_000_000)
        self.assertEqual(self.s.last_rx, now-236_000_000)
        hold = self.s.bench_hold
        self.assertIsNone(self.s.hold_blocked(hold,now))
        self.s.hold_proof = (hold, now-219_000_000)
        self.assertIsNone(self.s.hold_blocked(hold, now+15_000_000))
        self.assertEqual(self.s.blocked(now+15_000_000), "control_timeout")
        self.s.hold_proof = (hold, now)
        self.assertEqual(self.s.hold_blocked(hold,now+44_000_000), "control_timeout")

    async def test_manual_start_does_not_require_model_eligible_image(self):
        now = fixture.station.clock()
        frame = self.s.frames[-1]
        for state, age in [("fresh", 274), ("expired", 314), ("gap", 198)]:
            frame.update(ingress_ns=now, age_upper_ns=age*1_000_000, fresh=state)
            self.assertTrue(self.s.ready(now+40_000_000))
            self.assertEqual(frame["fresh"],state)
        self.assertEqual(await self.post("begin",a="BL"),200)
        self.assertEqual(await self.post("hold",a="BL"),200)
        self.assertEqual((await self.command("HOLD"))[5],"BL")
        self.assertEqual(await self.post("release"),200)
        await self.command("REL")
        frame.update(age_upper_ns=500_000_000)
        self.assertFalse(self.s.ready(fixture.station.clock()))

    async def test_sight_no_video_but_control_and_imu_required(self):
        await self.video.close()
        await asyncio.sleep(.02)
        self.assertEqual(await self.post("begin"),409)
        self.assertEqual(await self.post("begin", sight=1),200)
        self.assertEqual(await self.post("hold", sight=1),200)
        await self.command("HOLD")
        await self.pad_ack(await self.command("HB"),tilt=1)
        await self.command("REL")
        self.assertIsNone(self.s.bench_hold)
        self.assertEqual(await self.post("begin", sight=1, token="b"*36),409)

    async def test_sight_cannot_replace_video_mid_press(self):
        await self.start_hold()
        self.assertEqual(await self.post("hold", sight=1),409)
        await self.command("REL")
        self.assertIsNone(self.s.bench_hold)

    async def test_sight_video_close_then_release(self):
        self.assertEqual(await self.post("begin", sight=1),200)
        self.assertEqual(await self.post("hold", sight=1),200)
        await self.command("HOLD")
        await self.video.close()
        await self.pad_ack(await self.command("HB"))
        self.assertEqual(await self.post("hold", sight=1),200)
        await self.command("HOLD")
        self.assertEqual(await self.post("release", sight=1),200)
        await self.command("REL")

    async def test_page_mode_is_confirmed_and_logged(self):
        for sight in ("0", "1"):
            r = await self.client.get("/pad", params=dict(sight=sight))
            self.assertEqual((r.headers["X-Sight"], r.headers["X-Page"]), (sight, self.s.page_id))
        self.assertIn(self.s.page_id, await (await self.client.get("/")).text())
        before = self.s.bench_hold
        self.assertEqual(await self.post("mode", sight=1, why="change", tab="0badcafe"), 204)
        self.assertEqual(await self.post("mode", sight=0, why="x", tab="<bad>"), 204)
        self.assertIs(self.s.bench_hold, before)
        log = [json.loads(x) for x in (self.s.run.d/"events.jsonl").read_text().splitlines()]
        modes = [(e["asked"], e["sight"], e["why"], e["tab"]) for e in log if e["type"] == "drive_mode"]
        self.assertEqual(modes, [(True, True, "change", "0badcafe"), (False, False, "unspecified", None)])

    async def test_trace_is_bounded_and_keeps_late_refusals(self):
        await self.start_hold()
        self.assertEqual(self.s.heartbeat_period(), .045)
        trace = self.s.trace
        now = fixture.station.clock()
        for n in range(100):
            trace.send(1000+n, now+n*25_000_000)
        ack = dict(type="ack", session=9, seq=1, id=3)
        trace.ack(dict(ack, serial=1097, rx_us=5_000_000, result="holding"), now)
        self.s.on_ack(dict(ack, serial=1098, rx_us=5_201_000, result="stale"), now+1)
        self.assertIsNone(self.s.bench_hold)
        self.assertEqual(self.s.heartbeat_period(), .045)   # until the rover reports STOP
        self.s.on_ack(dict(ack, serial=1099, rx_us=5_203_000, result="stale"), now+2)
        await asyncio.sleep(.5)
        log = [json.loads(x) for x in (self.s.run.d/"events.jsonl").read_text().splitlines()]
        found = [e for e in log if e["type"] == "hold_trace"]
        self.assertEqual(len(found), 1)
        self.assertEqual(len(found[0]["rows"]), 32)
        self.assertEqual([r[4] for r in found[0]["rows"][-3:]], ["holding", "stale", "stale"])
        self.assertEqual(found[0]["max_rover_rx_gap_ms"], 201.0)
        self.assertGreaterEqual(found[0]["max_host_late_ms"], 0)
        self.assertLess(len(json.dumps(found[0])), 4000)

    async def test_new_press_waits_until_rover_reports_rest(self):
        clock = fixture.station.clock
        await self.start_hold()
        self.assertEqual(await self.post("release"), 200)
        rel = await self.command("REL")
        # A status from before the release proves nothing.
        await self.pad_ack(await self.command("HB"), active="FL")
        await asyncio.sleep(.02)
        self.assertEqual(self.s.blocked(clock()), "control_pending")
        self.assertTrue(self.s.can_wait(clock()))
        cmd = await self.command("HB")
        self.assertGreater(int(cmd[1]), int(rel[1]))
        await self.pad_ack(cmd)
        await asyncio.sleep(.02)
        self.assertEqual(await self.post("begin", token="b"*36), 409)   # still cooling
        ready = clock()+230_000_000
        while clock() < ready:
            await self.pad_ack(await self.command("HB"))
        await asyncio.sleep(.02)
        await self.frame("STOP")
        self.assertEqual(await self.post("begin", token="c"*36), 200)

    async def test_idle_page_uses_normal_heartbeat(self):
        self.s.pad_polled = 0
        self.assertEqual(self.s.heartbeat_period(), .09)
        await self.client.get("/pad")
        self.assertEqual(self.s.heartbeat_period(), .045)

    async def test_sending_never_queries_the_kernel(self):
        self.assertEqual(await self.post("begin"), 200)
        self.s.tcp = lambda: self.fail("kernel call on the renewal path")
        trace = self.s.trace
        self.assertEqual(await self.post("hold"), 200)
        await self.command("HOLD")
        self.assertEqual(trace.sent, 1)

    async def test_host_pause_is_recorded(self):
        await self.start_hold()
        trace = self.s.trace
        time.sleep(.12)             # block the event loop as a paused process would
        await asyncio.sleep(.05)
        self.assertGreater(trace.host_late, 80_000_000)

    async def test_trace_failure_cannot_block_a_release(self):
        def broken(*args):
            calls.append(1)
            raise RuntimeError
        calls = []
        self.assertEqual(await self.post("begin"), 200)
        trace = self.s.trace
        trace.send = trace.ack = trace.summary = broken
        self.assertEqual(await self.post("hold"), 200)
        cmd = await self.command("HOLD")
        await self.emit(type="ack", serial=int(cmd[1]), seq=1, id=3, rx_us=5, result="accepted")
        self.assertEqual(await self.post("hold"), 200)
        await self.command("HOLD")
        self.assertEqual(await self.post("release"), 200)
        await self.command("REL")
        await asyncio.sleep(.5)
        self.assertGreaterEqual(len(calls), 4)      # send, ack, send, summary
        self.assertIsNone(self.s.trace)
        self.assertFalse(self.watchdog.done())

    async def test_link_loss_during_a_press_keeps_its_trace(self):
        await self.start_hold()
        folder = self.s.run.d
        await self.ws.close()
        await asyncio.wait_for(self.video.receive(), 1)
        await asyncio.sleep(.05)
        log = [json.loads(x) for x in (folder/"events.jsonl").read_text().splitlines()]
        self.assertEqual([e["sent"] for e in log if e["type"] == "hold_trace"], [1])

    async def test_rest_gate_restarts_with_a_new_session(self):
        self.s.rest_owner, self.s.rest_serial, self.s.last_hold = object(), 5000, 4990
        await self.start_hold()
        self.assertFalse(self.s.at_rest())
