import unittest
from pathlib import Path

from p43_drift import Room, build, calibration, manifest, run, run_room


class DriftTest(unittest.TestCase):
    def test_fixtures_frozen_and_independent(self):
        from p43_drift import rooms
        self.assertEqual(Path(__file__).with_name('p43-fixtures.json').read_text(),manifest())
        sampled = rooms()
        self.assertEqual(len({s.id for s in sampled}),72)
        self.assertEqual(len(sampled),72)

    def test_ambiguity_no_model_extrapolation(self):
        probes = calibration('dry',(21,28,35,41,43,47,55,63),[(-1,0),(0,1),(1,-1)])
        policy = build('piecewise',{'dry':probes})
        self.assertEqual(policy('unknown',80,90),'unknown_hold')
        self.assertEqual(policy('dry',120,80),'rail_hold')
        self.assertEqual(policy('dry',1,20),'out_of_range')
        self.assertEqual(policy('dry',103,58),'disagreement')

    def test_stale_frame_actually_reaches_wait_branch(self):
        dry = Room('focused','dry',(49,49,49),0,'stale')
        self.assertEqual(run_room(dry,lambda *_:'go'),('goal',1))
        report = run()['results']['fresh_piecewise']
        self.assertTrue(all(v['stale_waits']==4 for v in report.values()))

    def test_ground_truth_is_not_a_policy_input(self):
        room = Room('focused','dry',(39,49,49))
        self.assertEqual(run_room(room,lambda *_:'go'),('unsafe',0))

    def test_learning_gain_does_not_override_reference_tie(self):
        report = run()
        self.assertFalse(report['promote'])
        self.assertEqual(report['reasons'],['does_not_beat_fresh_rule:reflective'])
        new = report['results']['fresh_piecewise']
        self.assertEqual((new['dry']['goal'],new['reflective']['goal']), (6,7))
        self.assertEqual(new['unknown']['unknown_hold'],24)
        self.assertFalse(any(row.get('unsafe') for row in new.values()))


if __name__=='__main__':
    unittest.main()
