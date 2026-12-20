import unittest
from unittest.mock import patch
from camera_bench import cases,dimensions,observe,render,run,WIDTH,HEIGHT,LIMIT

class CameraBenchmark(unittest.TestCase):
    def test_verify_dimensions_before_decode(self):
        c=next(c for c in cases() if c.suite=='wrong-size')
        raw=render(c)
        self.assertEqual(dimensions(raw),(WIDTH,HEIGHT-1))
        with patch('cv2.imdecode',side_effect=AssertionError('must not decode')):
            self.assertEqual(observe(raw,c.seq,c.seq),'stop_dimensions')
            self.assertEqual(observe(b'\xff\xd8'+b'x'*LIMIT+b'\xff\xd9',0,0),'stop_invalid')
            self.assertEqual(observe(raw,True,1),'stop_sequence')
            self.assertEqual(observe(raw,2,1),'stop_sequence')

    def test_synthetic_decisions_and_difficult_tradeoff(self):
        r=run()['counts']
        for key in ('control','perspective','scaled-24px','blur-9px','combined-mild',
                    'wrong-id','duplicate-id','occluded','missing','bad-jpeg','wrong-size'):
            self.assertEqual(r[key]['passed'],10,key)
        self.assertEqual(r['combined-hard']['false_stop'],10)
        self.assertTrue(all(x['wrong_side']==x['false_observation']==0 for x in r.values()))
