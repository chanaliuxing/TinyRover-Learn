import unittest
from recorded_bench import match

class RecordedBenchChecks(unittest.TestCase):
    def test_requires_same_id_and_preserves_one_to_one(self):
        truth=[(0,(0,0)),(0,(5,0)),(2,(10,0))]
        self.assertEqual(match(truth,[(0,(1,0)),(7,(10,0))]),1)
        self.assertEqual(match(truth,[(0,(1,0)),(0,(6,0)),(2,(10,0))]),3)
        self.assertEqual(match(truth,[(0,(18,0))]),0)

    def test_matching_is_not_greedy(self):
        self.assertEqual(match([(0,(6,0)),(0,(1,0))],[(0,(0,0)),(0,(11,0))]),2)
