"""Two loopback TCP connections, signed simulated CoreS3. No hardware endpoint."""
import asyncio
import json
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
        for _ in range(7):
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
