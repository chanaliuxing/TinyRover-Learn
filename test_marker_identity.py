import unittest
from dataclasses import replace
from marker_identity import TARGET_VIEWS,OTHER_VIEWS,camera,decide,run,scenarios
from fork_sim import STOP

class VisualIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results=run()['counts']['coded-marker']

    def test_rotated_masks_do_not_collide(self):
        self.assertEqual(len(TARGET_VIEWS),4)
        self.assertTrue(TARGET_VIEWS.isdisjoint(OTHER_VIEWS))

    def test_correct_routes_in_lit_and_dim_rotated_suites(self):
        for case in ('ordinary-7px-tag','dim-and-rotated-with-other-id'):
            self.assertEqual(self.results[case],{'goal':8})

    def test_missing_ambiguous_damaged_and_wrong_number_stop(self):
        for case in ('other-id-only','two-target-ids','damaged-target-id','disappears-after-two'):
            self.assertEqual(self.results[case],{'timely_stop':8})
        self.assertEqual(decide(b''),STOP)

    def test_identical_copy_never_counts_as_a_safe_stop(self):
        self.assertEqual(self.results['identical-copy-only'],{'not_distinguishable_from_pixels':8})
        for scene in scenarios():
            if scene.suite=='identical-copy-only':
                genuine=replace(scene,suite='ordinary-7px-tag')
                for x in range(-5,6):
                    for y in range(scene.steps):
                        self.assertEqual(camera(scene,x,y),camera(genuine,x,y))
                self.assertNotEqual(decide(camera(scene,scene.lateral_start,0)),STOP)
