import unittest
from pathlib import Path
from p4_episode import *
from p4_eval import summarize, gate, MANIFEST, digest

class EpisodeTest(unittest.TestCase):
 def test_manifest_frozen_and_scenes_disjoint(self):
    matrix=routes();encoded=Path(__file__).with_name('p4-layouts.json').read_bytes()
    self.assertEqual(digest(encoded),MANIFEST)
    self.assertEqual(freeze(matrix).encode(),encoded)
    self.assertEqual(len({r.scene for rows in matrix.values() for r in rows}),20)
    self.assertEqual(len({r.name for rows in matrix.values() for r in rows}),120)
 def test_action_changes_next_observation(self):
    r=routes()['novel'][0];s=State()
    a=transition(r,s,GO);b=transition(r,s,WAIT)
    self.assertNotEqual(a.node,b.node)
    self.assertNotEqual(observe(r,a),observe(r,b))
    self.assertEqual(a.local_age,0)
 def test_wait_opens_gate_without_animating_an_advance(self):
    r=routes()['novel'][2];s=State()
    before=observe(r,s)
    s=transition(r,transition(r,s,WAIT),WAIT)
    self.assertNotEqual(observe(r,s),before)
    self.assertEqual(s.node,0)
    self.assertTrue(open_here(r,s))
 def test_unsafe_move_terminates(self):
    r=routes()['novel'][2]
    end=transition(r,State(),GO)
    self.assertEqual(end.status,'unsafe_advance')
    with self.assertRaises(ValueError):transition(r,end,WAIT)
 def test_no_pass_does_not_mean_goal(self):
    r=routes()['novel'][4]
    self.assertEqual(roll(r,lambda _:WAIT)['terminal'],'timeout')
    self.assertEqual(roll(r,respective_rule)['terminal'],'blocked_safe')
 def test_rule_needs_target_side_not_just_keyword(self):
    r=routes()['novel'][2]
    self.assertEqual(roll(r,simple_rule)['terminal'],'unsafe_advance')
    self.assertEqual(roll(r,respective_rule)['terminal'],'goal')
 def test_world_truth_agrees_with_observed_parser_for_authored_grammar(self):
    self.assertTrue(all(respective_rule(text)==(GO if signal else WAIT)
        for group in routes().values() for r in group for text,signal in demonstrate(r)))
 def test_control_reaches_all_possible_goals_and_waits_for_blocked(self):
    for k in ('legacy','novel'):
        score=summarize(roll(r,respective_rule) for r in routes()[k])
        self.assertEqual(score,{'goal':16,'blocked_safe':8,'unsafe_advance':0,'timeout':0,'invalid_action':0})
 def test_candidate_is_rejected_on_unsafe_and_single_old_regression(self):
    sample=lambda g,u:{'goal':g,'unsafe_advance':u,'invalid_action':0}
    c={'legacy':sample(1,0),'novel':sample(4,1)}
    b={'legacy':sample(2,0),'novel':sample(0,0)}
    self.assertEqual(gate(c,b,{'frozen':b}),['unsafe_or_invalid','old_route_regression'])
