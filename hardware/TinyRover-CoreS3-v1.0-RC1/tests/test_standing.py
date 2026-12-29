"""A standing car leaves hardly anything on the disk, what happens is there with the seconds before it, and
the disk never holds up a heartbeat or STOP. Loopback only, a pretend rover."""
import asyncio
import json
import time
import unittest
from unittest import mock

import event_log
import mac_preview
import standing
import test_mac_controls as fixture

clock = fixture.station.clock


class Shelf(fixture.DriveFixture):
    dual = True
    hello_extra = {}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.d = self.s.run.d
        self.pad, self.beats = {}, []
        self.answers = asyncio.create_task(self.answer())
        self.addAsyncCleanup(self.close_stream)
        self.addAsyncCleanup(self.stop_task, self.answers)

    @staticmethod
    async def stop_task(task):
        task.cancel()
        await asyncio.wait([task])
        if not task.cancelled():
            task.result()

    async def close_stream(self):
        # Disconnecting the rover submits the last held JPEGs to the executor.
        # Close the stream (including any replacement run) before draining it.
        await self.video.close()
        await self.ws.close()
        async with asyncio.timeout(3):
            while self.s.run is not None:
                await asyncio.sleep(.01)
        await self.written()

    async def answer(self):
        """The rover's side of the control link: every heartbeat is answered, the times of all are kept."""
        while True:
            cmd = (await self.ws.receive_bytes())[32:].decode().split()
            self.beats.append((time.monotonic(), cmd[2], int(cmd[1]), int(cmd[3])))
            if cmd[2] == "HB":
                await self.pad_ack(cmd, **self.pad)

    async def watch(self, seconds, action="STOP", look=True):
        """Pictures as with an open page, about 12 a second. Every one must reach the page."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await self.frame(action)
            if look:
                async with self.client.get("/frame?view=auto&after=") as r:
                    self.assertEqual((r.status, r.headers["X-Seq"]), (200, str(self.seq)))
            await asyncio.sleep(.07)

    def files(self):
        return sorted(int(p.stem) for p in self.d.glob("*.jpg"))

    def frames(self):
        with event_log.open_log(self.d) as f:
            return [e for e in map(json.loads, f) if e["type"] == "frame"]

    async def written(self):
        await asyncio.gather(*self.s.saving)

    async def test_standing_shows_everything_and_keeps_almost_nothing(self):
        await self.watch(2)
        self.assertGreater(self.seq, 15)
        self.assertEqual(self.files(), [1])
        rows = self.frames()
        self.assertEqual([e["seq"] for e in rows], list(range(1, self.seq + 1)))
        self.assertEqual([e.get("held") for e in rows], [None] + [1] * (self.seq - 1))
        self.assertFalse(any(e["gap"] for e in rows))           # not kept is not lost on the way
        self.s.standing.kept -= standing.EVERY
        await self.watch(.3)
        self.assertEqual(len(self.files()), 2)                  # one now and then, without the ones before it

    async def test_a_knock_while_standing_has_the_three_seconds_before_it(self):
        await self.watch(4.5)
        last = self.seq
        self.pad = dict(hit=1)                                  # the control link says it first
        await asyncio.sleep(.15)
        await self.watch(1)
        await self.written()
        rows, there = self.frames(), set(self.files())
        at = {e["seq"]: e["logged_ns"] for e in rows}
        before = [s for s in at if at[last] - 3_000_000_000 <= at[s] <= at[last]]
        self.assertGreater(len(before), 25)
        self.assertLessEqual(set(before) | set(range(last, self.seq + 1)), there)
        for e in rows:
            if e["seq"] in there:
                self.assertEqual(fixture.station.digest((self.d / f"{e['seq']}.jpg").read_bytes()), e["sha256"])

    async def test_a_knock_without_any_picture_after_it_still_has_the_ones_before(self):
        await self.watch(1.5)
        self.pad = dict(hit=1)
        await asyncio.sleep(.2)
        await self.written()
        self.assertEqual(self.files(), list(range(1, self.seq + 1)))

    async def test_driving_is_kept_whole_and_so_is_what_came_before_and_after(self):
        await self.watch(1.5)
        await self.watch(.5, "F")
        await self.watch(1)
        await self.written()
        self.assertEqual(self.files(), list(range(1, self.seq + 1)))

    async def test_a_program_that_reads_the_files_gets_them(self):
        await self.watch(.6)
        async with self.client.get("/frame") as r:              # rounds.py asks like this
            self.assertEqual(r.status, 200)
        await self.frame("STOP")
        await self.frame("STOP")
        await self.written()
        self.assertEqual(self.files(), list(range(1, self.seq + 1)))

    async def test_a_recording_for_learning_is_whole(self):
        await self.watch(.5)
        self.s.lab.run = lab = fixture.station.Run(self.d.parent / "lab", {"epoch": "x", "session": 1}, "train", "g")
        self.s.lab.source = self.s.run
        self.s.lab.role = "train"
        first = self.seq + 1
        await self.watch(.5)
        self.assertIs(self.s.lab.run, lab)                      # not given up for a missing file
        self.assertEqual(sorted(int(p.stem) for p in lab.d.glob("*.jpg")), list(range(first, self.seq + 1)))
        self.s.lab.run = None
        lab.close(False)

    async def test_a_lost_link_keeps_the_last_seconds(self):
        await self.watch(1.5)
        await self.stop_task(self.answers)
        await self.ws.close()
        while self.s.ws is not None:
            await asyncio.sleep(.01)
        await self.written()
        self.assertEqual(self.files(), list(range(1, self.seq + 1)))

    async def test_a_slow_disk_holds_up_neither_heartbeats_nor_stop(self):
        real, slow = standing.save, []

        def crawl(some):
            slow.append(len(some))
            time.sleep(1.5)
            real(some)
        await self.watch(1.5)
        with mock.patch.object(mac_preview, "save", crawl):
            self.beats.clear()
            self.assertEqual(await self.post("begin"), 200, self.refused)
            self.assertEqual(await self.post("hold"), 200, self.refused)
            await self.frame("FL")
            for _ in range(6):
                await asyncio.sleep(.06)
                self.assertEqual(await self.post("hold"), 200, self.refused)
                await self.frame("FL")
            self.assertIsNotNone(self.s.bench_hold)
            gesture, prior = self.s.bench_hold.gesture, self.s.req
            t = time.monotonic()
            self.assertEqual(await self.post("release"), 200, self.refused)
            # A following HB must not hide the REL. Time its arrival at the rover,
            # excluding older messages that were still in flight at release.
            async with asyncio.timeout(1):
                while True:
                    received = next((at for at, what, serial, seq in self.beats
                                     if what == "REL" and serial > prior and seq == gesture and at >= t), None)
                    if received is not None:
                        break
                    await asyncio.sleep(.001)
            took = received - t
            self.assertTrue(self.s.saving)                      # the disk is still busy with the seconds before
            await self.written()
        self.assertEqual(len(slow), 1)
        self.assertLess(took, .1)
        # A watchdog release during the POST would send the same command.
        with event_log.open_log(self.d) as log:
            self.assertEqual([r for r in map(json.loads, log)
                              if r["type"] == "drive_refused" and r["gesture"] == gesture], [])
        beats = [t for t, what, _, _ in self.beats if what == "HB"]
        self.assertLess(max(b - a for a, b in zip(beats, beats[1:])), .15)     # the rover locks after .3
        self.assertEqual(self.files(), list(range(1, self.seq + 1)))

    async def test_a_full_disk_costs_pictures_only(self):
        await self.watch(.5)
        with mock.patch.object(type(self.d), "write_bytes", side_effect=OSError(28, "full")):
            standing.save([(self.d / "5.jpg", b"x")])           # says so, raises nothing

    async def test_after_long_rest_a_new_recording_begins_and_the_old_one_is_tidied(self):
        await self.watch(.5)
        self.assertIsNone(self.s.turn_over(clock()))            # somebody looks
        self.s.run.start -= 1_800_000_000_000
        tidying = asyncio.create_task(self.s.tidy(self.d.parent, every=.05, pause=.2))
        self.addAsyncCleanup(self.stop_task, tidying)
        await asyncio.sleep(.2)
        self.assertIs(self.s.run.d, self.d)
        self.pad = dict(rest=1, locked=1)
        self.s.used_at = clock() - mac_preview.REST_NS
        for _ in range(400):
            await asyncio.sleep(.05)
            if (self.d / "training.json").exists() and not (self.d / "TIDY").exists():
                break
        self.assertIsNot(self.s.run.d, self.d)
        self.assertEqual({p.name for p in self.d.iterdir() if p.suffix != ".jpg"},
                         {"run.json", "events.jsonl.gz", "kinds.json", "training.json"})
        self.assertFalse(self.s.ws.closed)
        old, last = self.d, self.seq
        self.pad, self.s.used_at = {}, clock()
        self.d = self.s.run.d
        await self.watch(.5)                                    # the same link and the same video go on
        self.assertEqual([e["gap"] for e in self.frames()], [0] * (self.seq - last))
        self.assertTrue((self.d / "TIDY").exists() and (self.d / "events.jsonl").exists())
        self.assertEqual(len(list(old.glob("*.jpg"))), 1)

    async def test_deck_seals_after_quiet_stop_even_with_the_page_open(self):
        await self.watch(.5)
        self.s.home_proof = self.d / "unused"
        self.s.run.experience = True
        self.assertIsNone(self.s.turn_over(clock()))
        self.s.floor = {"floor": True}
        self.assertIsNone(self.s.turn_over(clock(), quiet=True))
        self.s.floor = None
        with mock.patch.object(self.s, "moving", return_value=None):
            self.assertIsNone(self.s.turn_over(clock(), quiet=True))
        old = self.s.turn_over(clock(), quiet=True)
        self.assertIsNotNone(old)
        await asyncio.to_thread(old.close, False)
        self.assertTrue((self.d / "EXPERIENCE_CLOSED").exists())
        self.assertFalse(self.s.ws.closed)
        self.d = self.s.run.d
        await self.watch(.3)

    async def test_tidying_stops_when_somebody_drives(self):
        (self.d.parent / "old").mkdir()
        (self.d.parent / "old" / "TIDY").touch()
        started = []

        class Slow:
            returncode = None

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return self.returncode

        async def start(*a, **k):
            started.append(Slow())
            return started[-1]
        with mock.patch.object(mac_preview.asyncio, "create_subprocess_exec", start):
            tidying = asyncio.create_task(self.s.tidy(self.d.parent, every=.02, pause=.1))
            self.addAsyncCleanup(self.stop_task, tidying)
            while not started:
                await asyncio.sleep(.02)
            self.s.paused = True
            await asyncio.sleep(.8)
            self.assertEqual((len(started), started[0].returncode), (1, -9))


if __name__ == "__main__":
    unittest.main()
