"""Two-repo shadow tests. Only synthetic waveforms, JPEGs, labels and permissions."""
from dataclasses import replace
import unittest
import math
from avatar import speaker_id as speaker

from synthetic_family import OWNER, OTHER, Scene, top_height, vector
from voice_summon_demo import hear, run, drive


class Identity(unittest.TestCase):
    def blocked(self, scene):
        result = run("过来", scene)
        self.assertEqual(result["peak"], 0, result)
        self.assertNotEqual(result["state"], "arrived")

    def test_result_selects_actual_track_under_both_mounts(self):
        for rotation, key in ((0, "box-291"), (180, "track-A")):
            scene = Scene(simulate=True, marked=True, rotation=rotation, track=key)
            arm = hear("过来", scene)
            self.assertTrue(arm.plan.active())
            self.assertEqual(arm.selected.track, key)
            self.assertEqual(run("come here", Scene(simulate=True, marked=True, rotation=rotation))["state"], "arrived")

    def test_never_move_on_the_strength_of_identity(self):
        self.blocked(Scene())
        for name, value in (("session", "e"*32), ("nonce", "e"*32), ("camera", 22), ("rotation", 180),
                            ("stopped", False), ("solo", None), ("mixed", True), ("solo", False)):
            with self.subTest(name=name):
                s = Scene(simulate=True, marked=True)
                setattr(s, name, value)
                self.blocked(s)
        s = Scene(simulate=True, marked=True)
        s.hints.single = None
        self.blocked(s)

    def test_neither_other_relative_nor_stranger(self):
        for voice, face in ((1, 0), (0, 1), (1, 1), (2, 0), (0, 2)):
            with self.subTest(voice=voice, face=face):
                s = Scene(simulate=True, marked=True)
                s.speaker, s.face = voice, face
                self.blocked(s)

    def test_standing_geometry_with_correct_evidence_still_rejects(self):
        self.assertAlmostEqual(top_height(2.4), .7044, places=4)
        for rotation in (0, 180):
            for distance in (.8, 1.2, 2.4, 4., 6.):
                s = Scene(simulate=True, marked=True, rotation=rotation)
                s.standing = True
                s.metres = distance
                self.assertTrue(s.badges)
                self.blocked(s)
                self.assertGreater(s.locate_calls, 0)

    def test_four_good_prints_cannot_hide_a_fifth_stranger(self):
        s = Scene(simulate=True, marked=True)
        s.members.rows[0]["prints"][-1] = vector(1)
        s.grant()
        self.assertGreater(s.members.read()[0]["mean"][0], .9)
        self.blocked(s)

    def test_each_enrollment_sentence_must_choose_the_owner(self):
        for x, y in ((.4, .7), (.51, .75)):
            s = Scene(simulate=True, marked=True)
            a = [1., 0., 0.] + [0.] * (speaker.DIM-3)
            b = [0., 1., 0.] + [0.] * (speaker.DIM-3)
            c = [x, y, math.sqrt(1-x*x-y*y)] + [0.] * (speaker.DIM-3)
            s.members.rows[0]["prints"] = [a]*4 + [c]
            s.members.rows[1]["prints"] = [b]*5
            s.grant()  # bind the conflicting roster itself, not a stale grant
            rows = s.members.read()
            self.assertEqual(speaker.decide(c, 1.2, rows)["id"], OTHER)
            self.assertEqual(speaker.decide(rows[0]["mean"], 1.2, rows)["id"], OWNER)
            if x > .5:
                self.assertGreater(speaker.cosine(a, c), speaker.MATCH)
            self.blocked(s)

    def test_roster_bound_at_grant_during_matching_and_after_start(self):
        twin = dict(id="p-00000003", name="twin", prints=[vector(0, k) for k in range(5)])
        for mutate in (lambda s: s.members.rows.append(twin),
                       lambda s: s.members.rows.pop(),
                       lambda s: s.members.rows[1].update(name="changed"),
                       lambda s: s.family.rows.pop(OTHER, None),
                       lambda s: setattr(s.family, "revision", 2)):
            s = Scene(simulate=True, marked=True)
            mutate(s)
            self.blocked(s)
            s = Scene(simulate=True, marked=True)
            s.during = lambda scene, i: i == 1 and mutate(scene)
            self.blocked(s)
            s = Scene(simulate=True, marked=True)
            result = run("过来", s, interrupt=lambda arm, *_: arm.plan.active() and mutate(s))
            self.assertEqual(result["reason"], "revoked")
        s = Scene(simulate=True, marked=True)
        s.members.rows.append(twin)
        s.grant()
        self.blocked(s)   # not a stale permit: tied identities

    def test_body_evidence_from_first_motion_frame_and_after_start(self):
        for key, value in (("face", 1), ("generation", 2), ("occluded", True), ("indistinct", True)):
            s = Scene(simulate=True, marked=True)
            arm = hear("过来", s)
            setattr(s, key, value)
            result = drive(arm, scene=s)
            self.assertEqual((result["peak"], result["reason"]), (0., "continuity"))
            s = Scene(simulate=True, marked=True)
            result = run("过来", s, interrupt=lambda *_: setattr(s, key, value))
            self.assertEqual(result["reason"], "continuity")
            self.assertTrue(result["peak"] > 0 and result["gap"] > 1.2)

    def test_previous_deadline_survives_slow_inference_and_revocation_check(self):
        # Delay the first frame (captured at 100) or the next frame (at
        # 200, after a normal frame at 0). Neither can renew after 700 ms.
        for first in (True, False):
            for finished in (699, 700, 780):
                for slow_permission in (True, False):
                    s = Scene(simulate=True, marked=True)
                    arm = hear("过来", s)
                    check = arm.permitted

                    def frame(seq, taken):
                        s.now = check.start + (taken + 280)*1_000_000
                        jpeg = s.sample(seq, check.start + taken*1_000_000)
                        person = dict(name="person", score=.95, degrees=0, metres=2.4, track=s.track)
                        return arm.observe(taken+280, taken, [person], session=s.session, linked=True,
                                           safe=True, manual=False, front=2.4, rear=.85, clear=[2.]*3, evidence=jpeg)

                    if not first:
                        self.assertEqual(frame(4, 0)["state"], "waiting")
                    bodies, permission = check.body.bodies, check.current

                    def slow():
                        allowed = permission()
                        s.now = check.start + finished*1_000_000
                        return allowed

                    def infer(image):
                        if slow_permission:
                            check.current = slow
                        else:
                            s.now = check.start + finished*1_000_000
                        return bodies(image)

                    check.body.bodies = infer
                    got = frame(4, 100) if first else frame(5, 200)
                    if finished == 699:
                        self.assertEqual(got["state"], "waiting" if first else "coming")
                    else:
                        self.assertEqual((got["state"], got["way"]), ("stopped", "stand"))
                        self.assertEqual(frame(6, 550)["state"], "stopped")

    def test_replayed_missing_and_wrong_camera_observations(self):
        for mutate in (lambda data: data.update(evidence=None),
                       lambda data: data["evidence"][1].update(seq=3),
                       lambda data: data["evidence"][1].update(session=42),
                       lambda data: data["evidence"][1].update(ingress_ns=0),
                       lambda data: data["evidence"][1].update(sha256="0"*64)):
            result = run("过来", Scene(simulate=True, marked=True), interrupt=lambda a, b, data: mutate(data))
            self.assertEqual(result["reason"], "continuity")
        s = Scene(simulate=True, marked=True)
        def cover_once(arm, people, data):
            s.occluded = not s.occluded
        self.assertEqual(run("过来", s, interrupt=cover_once)["reason"], "continuity")

    def test_independent_evidence_absent_unclear_or_wrong_at_start(self):
        self.blocked(Scene(simulate=True))
        for step in (0, 1, 2):
            s = Scene(simulate=True, marked=True)
            s.during = lambda scene, i: scene.badges.clear() if i == step else None
            self.blocked(s)
        s = Scene(simulate=True, marked=True)
        s.badges[0] = Scene(simulate=True, marked=True).badges[0]
        self.blocked(s)
        s = Scene(simulate=True, marked=True)
        s.unclear = True
        self.blocked(s)

    def test_same_number_and_clothes_different_target_first_or_after_departure(self):
        for rotation in (0, 180):
            s = Scene(simulate=True, marked=True, rotation=rotation)
            s.coat = 0
            arm = hear("过来", s)
            self.assertTrue(arm.plan.active())
            s.face = 1
            self.assertEqual(drive(arm, scene=s)["peak"], 0)
            s = Scene(simulate=True, marked=True, rotation=rotation)
            s.coat = 0
            result = run("过来", s, interrupt=lambda *_: setattr(s, "face", 1))
            self.assertEqual((result["state"], result["reason"]), ("stopped", "continuity"))
            self.assertTrue(result["peak"] > 0 and result["gap"] > 1.2)
            self.assertEqual(s.locate_calls, 3)

    def test_missing_unclear_or_one_frame_late_latches_stop(self):
        for change in ("missing", "unclear", "recompressed"):
            s = Scene(simulate=True, marked=True)
            s.coat = 0
            def lose(*args):
                if change == "missing":
                    s.badges.clear()
                elif change == "unclear":
                    s.unclear = True
                else:
                    s.face = 1
                    # Each new picture has independent background noise and
                    # different JPEG compression, with the previous patch.
                    s.badges[1] = (s.badges[0][0],) + s.badges[0][:-1]
                    s.quality = 72
            result = run("过来", s, interrupt=lose)
            self.assertEqual((result["state"], result["reason"]), ("stopped", "continuity"))
            self.assertGreater(result["peak"], 0)
            self.assertEqual(s.locate_calls, 3)

    def test_fully_synchronized_copy_is_indistinguishable(self):
        # Negative control, NOT a real-world acceptance.
        s = Scene(simulate=True, marked=True)
        s.coat = 0
        s.badges[1] = s.badges[0]
        result = run("过来", s, interrupt=lambda *_: setattr(s, "face", 1))
        self.assertEqual(result["state"], "arrived")
        self.assertEqual(s.locate_calls, 3)

    def test_short_speech_and_current_registration(self):
        s = Scene(simulate=True, marked=True)
        s.frames_of_audio = 39
        self.blocked(s)
        s = Scene(simulate=True, marked=True)
        s.frames_of_audio = 40
        self.assertEqual(run("过来", s)["state"], "arrived")
        for mutate in (lambda s: s.family.rows.pop(OWNER), lambda s: s.members.rows.pop(0),
                       lambda s: s.members.pending.update({OWNER: "reserved"}),
                       lambda s: s.members.rows[0]["prints"].pop()):
            s = Scene(simulate=True, marked=True)
            mutate(s)
            self.blocked(s)

    def test_same_frame_same_track_or_abandon(self):
        for name in ("repeat", "crowd", "displaced"):
            scene = Scene(simulate=True, marked=True)
            setattr(scene, name, True)
            self.blocked(scene)
        for name, value in (("track", "new"), ("camera", 55), ("stopped", False), ("face", 1),
                            ("session", "d"*32), ("permit", None), ("nonce", "d"*32)):
            s = Scene(simulate=True, marked=True)
            s.during = lambda scene, i: i == 2 and setattr(scene, name, value)
            self.blocked(s)

    def test_expired_at_asr_and_replayed_after_arrival_remain_still(self):
        s = Scene(simulate=True, marked=True)
        s.now = 3_000_000_000
        self.blocked(s)
        self.assertIsNone(s.family.last)
        s = Scene(simulate=True, marked=True)
        self.assertEqual(run("过来", s)["state"], "arrived")
        self.blocked(s)

    def test_check_order_age_again_and_do_not_reuse_the_call(self):
        s = Scene(simulate=True, marked=True)
        s.now = 2_650_000_000
        self.blocked(s)     # 2.65 when heard, 3.01 when last face arrives
        s = Scene(simulate=True, marked=True)
        self.assertTrue(hear("过来", s).plan.active())
        self.blocked(s)

    def test_latch_stop_on_revocation_or_track_change(self):
        for mutate in (lambda s: s.family.rows.pop(OWNER, None), lambda s: s.members.rows.clear(),
                       lambda s: setattr(s, "track", "new-track"), lambda s: setattr(s, "camera", 18),
                       lambda s: setattr(s, "permit", None), lambda s: setattr(s, "session", "c"*32),
                       lambda s: setattr(s, "rotation", 180), lambda s: setattr(s, "nonce", "d"*32)):
            s = Scene(simulate=True, marked=True)
            result = run("come here", s, interrupt=lambda *_: mutate(s))
            self.assertEqual(result["state"], "stopped", result)
            self.assertGreater(result["peak"], 0)
            self.assertGreater(result["gap"], 1.2)
        s = Scene(simulate=True, marked=True)
        s.permit = replace(s.permit, expires_ns=2_400_000_000)
        self.assertEqual(run("come here", s)["reason"], "revoked")
