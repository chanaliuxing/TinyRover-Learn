"""Two-repository offline tests only. No microphone, web server, controls or car."""
import unittest

from voice_distance_demo import COME, FORWARD, TOLERANCE_MM, Scene, corridor, hear, run


def scene():
    return Scene(simulate=True, marked=True)


class VoiceDistance(unittest.TestCase):
    def test_original_approach_still_requires_target(self):
        got = run(COME, scene())
        self.assertEqual(got["state"], "arrived")
        self.assertTrue(.60 <= got["gap"] <= 1.20)
        self.assertEqual(run(COME, Scene(simulate=True))["peak"], 0)

    def test_javis_transcription(self):
        for words, expected in ((COME, "person"), (FORWARD, "distance")):
            got = run(words.replace("Jarvis", "javis"), scene())
            self.assertEqual((got["state"], got["reason"]), ("arrived", expected))

    def test_feedback_and_coasting(self):
        normal = run(FORWARD, scene())
        slow = run(FORWARD, scene(), limit=.25)
        half = run("Jarvis，叫小车往前走半米", scene())
        for got, target in ((normal, 1000), (slow, 1000), (half, 500)):
            self.assertEqual(got["target_mm"], target)
            self.assertEqual(got["state"], "arrived")
            self.assertLessEqual(abs(got["error_mm"]), TOLERANCE_MM)
            self.assertGreater(got["ms"], got["cut_ms"])
        self.assertLess(half["cut_ms"], normal["cut_ms"])
        self.assertLess(normal["cut_ms"], slow["cut_ms"])
        # A coherent positive displacement bias must change the cut, even at the same speed.
        biased = corridor(1000, interrupt=lambda t, p: (p[0]-60, p[1]+60, t) if t >= 1200 else p)
        self.assertLess(biased["cut_ms"], normal["cut_ms"])
        self.assertLess(biased["measured_mm"], 960)
        self.assertEqual(biased["reason"], "off_target")
        self.assertLessEqual(abs(biased["estimate_mm"]-1000), TOLERANCE_MM)

    def test_multiple_range_noise_sequences(self):
        for seed in range(20):
            got = corridor(1000, seed=seed)
            self.assertEqual(got["reason"], "distance", (seed, got))
            self.assertLessEqual(abs(got["error_mm"]), TOLERANCE_MM, (seed, got))

    def test_bad_transcripts_files_and_replay(self):
        for phrase in ("Jarvis，叫小车往前走一迷", "Jarvis，叫小车往前走十米", "Jarvis，别叫小车过来",
                       "他说叫小车往前走一米", "Jarvis，叫小车往前走一米吗？", "Jarvis，叫小车往前走一米再倒车"):
            self.assertEqual(run(phrase, scene())["peak"], 0, phrase)
        self.assertEqual(run(FORWARD, scene(), corrupt=True)["peak"], 0)
        self.assertEqual(run(FORWARD, Scene())["peak"], 0)
        old = scene()
        old.now = 3_000_000_000
        self.assertEqual(run(FORWARD, old)["peak"], 0)
        s = scene()
        self.assertGreater(run(FORWARD, s)["peak"], 0)
        self.assertEqual(run(FORWARD, s)["peak"], 0)
        for target in (True, 0, 1001, .5):
            with self.assertRaises(ValueError):
                corridor(target)
        self.assertEqual(corridor(1)["reason"], "below_resolution")

    def test_fault_latches_and_glides_to_rest(self):
        def cancel(t, p):
            events = []
            hear("Jarvis，停车", Scene(), motion_preview=events.append, nonce="d"*32)
            self.assertEqual([e["intent"] for e in events], ["stop"])
            return events[0]["intent"]

        for reason, inject in (("cancelled", cancel), ("obstacle", lambda t, p: (780, p[1], t)),
                               ("range_lost", lambda t, p: None), ("range_lost", lambda t, p: (p[0], -1, t)),
                               ("stale", lambda t, p: (*p[:2], t-60)),
                               ("disagreement", lambda t, p: (p[0]-200, p[1], t))):
            got = run(FORWARD, scene(), interrupt=lambda t, p: inject(t, p) if t == 1200 else p)
            self.assertEqual((got["state"], got["reason"], got["cut_ms"]), ("stopped", reason, 1200))
            self.assertTrue(got["ms"] > 1200 and 0 < got["measured_mm"] < 800)
        self.assertEqual(corridor(1000, interrupt=lambda t, p: None)["peak"], 0)
        self.assertEqual(corridor(1000, interrupt=lambda t, p: (1850, 200, t))["reason"], "no_progress")
        late = corridor(1000, interrupt=lambda t, p: None if t == 3000 else p)
        self.assertEqual(late["reason"], "range_lost")


if __name__ == "__main__":
    unittest.main()
