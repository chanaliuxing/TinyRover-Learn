"""Two-repo shadow tests. Only synthetic waveforms, JPEGs, labels and permissions."""
from dataclasses import replace
import unittest

from synthetic_family import OWNER, Scene, top_height, vector
from voice_summon_demo import hear, run


class Identity(unittest.TestCase):
    def blocked(self, scene):
        result = run("过来", scene)
        self.assertEqual(result["peak"], 0, result)
        self.assertNotEqual(result["state"], "arrived")

    def test_result_selects_actual_track_under_both_mounts(self):
        for rotation, key in ((0, "box-291"), (180, "track-A")):
            scene = Scene(simulate=True, rotation=rotation, track=key)
            arm = hear("过来", scene)
            self.assertTrue(arm.plan.active())
            self.assertEqual(arm.selected.track, key)
            self.assertEqual(run("come here", Scene(simulate=True, rotation=rotation))["state"], "arrived")

    def test_never_move_on_the_strength_of_identity(self):
        self.blocked(Scene())
        for name, value in (("session", "e"*32), ("nonce", "e"*32), ("camera", 22), ("rotation", 180),
                            ("stopped", False), ("solo", None), ("mixed", True), ("solo", False)):
            with self.subTest(name=name):
                s = Scene(simulate=True)
                setattr(s, name, value)
                self.blocked(s)
        s = Scene(simulate=True)
        s.hints.single = None
        self.blocked(s)

    def test_neither_other_relative_nor_stranger(self):
        for voice, face in ((1, 0), (0, 1), (1, 1), (2, 0), (0, 2)):
            with self.subTest(voice=voice, face=face):
                s = Scene(simulate=True)
                s.speaker, s.face = voice, face
                self.blocked(s)

    def test_only_legs_are_visible_at_start(self):
        self.assertAlmostEqual(top_height(2.4), .7044, places=4)
        s = Scene(simulate=True)
        s.standing = True
        self.blocked(s)

    def test_four_good_prints_cannot_hide_a_fifth_stranger(self):
        s = Scene(simulate=True)
        s.members.rows[0]["prints"][-1] = vector(1)
        self.assertGreater(s.members.read()[0]["mean"][0], .9)
        self.blocked(s)

    def test_short_speech_and_current_registration(self):
        s = Scene(simulate=True)
        s.frames_of_audio = 39
        self.blocked(s)
        s = Scene(simulate=True)
        s.frames_of_audio = 40
        self.assertEqual(run("过来", s)["state"], "arrived")
        for mutate in (lambda s: s.family.rows.pop(OWNER), lambda s: s.members.rows.pop(0),
                       lambda s: s.members.pending.update({OWNER: "reserved"}),
                       lambda s: s.members.rows[0]["prints"].pop()):
            s = Scene(simulate=True)
            mutate(s)
            self.blocked(s)

    def test_same_frame_same_track_or_abandon(self):
        for name in ("repeat", "crowd", "displaced"):
            scene = Scene(simulate=True)
            setattr(scene, name, True)
            self.blocked(scene)
        for name, value in (("track", "new"), ("camera", 55), ("stopped", False), ("face", 1),
                            ("session", "d"*32), ("permit", None), ("nonce", "d"*32)):
            s = Scene(simulate=True)
            s.during = lambda scene, i: i == 2 and setattr(scene, name, value)
            self.blocked(s)

    def test_expired_at_asr_and_replayed_after_arrival_remain_still(self):
        s = Scene(simulate=True)
        s.now = 3_000_000_000
        self.blocked(s)
        self.assertIsNone(s.family.last)
        s = Scene(simulate=True)
        self.assertEqual(run("过来", s)["state"], "arrived")
        self.blocked(s)

    def test_check_order_age_again_and_do_not_reuse_the_call(self):
        s = Scene(simulate=True)
        s.now = 2_650_000_000
        self.blocked(s)     # 2.65 when heard, 3.01 when last face arrives
        s = Scene(simulate=True)
        self.assertTrue(hear("过来", s).plan.active())
        self.blocked(s)

    def test_latch_stop_on_revocation_or_track_change(self):
        for mutate in (lambda s: s.family.rows.pop(OWNER, None), lambda s: s.members.rows.clear(),
                       lambda s: setattr(s, "track", "new-track"), lambda s: setattr(s, "camera", 18),
                       lambda s: setattr(s, "permit", None), lambda s: setattr(s, "session", "c"*32),
                       lambda s: setattr(s, "rotation", 180), lambda s: setattr(s, "nonce", "d"*32)):
            s = Scene(simulate=True)
            result = run("come here", s, interrupt=lambda *_: mutate(s))
            self.assertEqual(result["state"], "stopped", result)
            self.assertGreater(result["peak"], 0)
            self.assertGreater(result["gap"], 1.2)
        s = Scene(simulate=True)
        s.permit = replace(s.permit, expires_ns=2_400_000_000)
        self.assertEqual(run("come here", s)["reason"], "revoked")
