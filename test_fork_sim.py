import unittest
from fork_sim import (camera, layouts, episode, shape_rule, centroid, STOP,
                      LEFT, RIGHT, run)

class ForkSimulation(unittest.TestCase):
    def test_new_pose_changes_observation(self):
        layout = next(layouts())
        self.assertNotEqual(camera(layout,-2,1), camera(layout,2,1))
        left = episode(layout,lambda _: LEFT)
        right = episode(layout,lambda _: RIGHT)
        self.assertEqual([-2,1,LEFT],left['trace'][1])
        self.assertEqual([0,1,RIGHT],right['trace'][1])
        self.assertNotEqual(left['final_pose'],right['final_pose'])

    def test_exact_replay_is_repeatable(self):
        self.assertEqual(run(), run())

    def test_invalid_policy_and_invalid_image_stop(self):
        self.assertEqual(episode(next(layouts()),lambda _: True)['outcome'],'stop')
        self.assertEqual(shape_rule(b''),STOP)

    def test_distractor_and_occlusion_are_separate(self):
        result = run()['counts']
        self.assertEqual(result['clean']['color-centroid']['goal'],12)
        self.assertEqual(result['distractor']['frozen-shape-rule']['goal'],12)
        self.assertEqual(result['occlusion']['frozen-shape-rule']['stop'],12)
        self.assertEqual(result['occlusion']['frozen-shape-rule']['goal'],0)
        self.assertGreater(result['distractor']['color-centroid']['wrong_exit'],0)

if __name__ == '__main__':
    unittest.main()
