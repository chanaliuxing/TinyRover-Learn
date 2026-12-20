import tempfile
import unittest
from pathlib import Path
from replay_queue import Queue
from vision_replay import compile_job,extract,make_demo,ppm

class VisionReplayTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.manifest=make_demo(self.root/'samples')
        self.samples=self.root/'samples'

    def test_features_actually_read_pixels(self):
        color,side=extract(ppm(1,-1,2,120))
        self.assertEqual(color,-1)
        self.assertEqual(side,2)
        self.assertEqual(extract(ppm(-1,1,2,130))[1],-2)

    def test_hash_and_sequence_gate(self):
        row=self.manifest['train'][0]
        p=self.samples/row['file']
        original=p.read_bytes()
        p.write_bytes(original+b'junk')
        with self.assertRaisesRegex(ValueError,'digest'):
            compile_job(self.manifest,self.samples)
        p.write_bytes(original)
        self.manifest['train'][1]['sequence']=row['sequence']
        with self.assertRaisesRegex(ValueError,'duplicate frame'):
            compile_job(self.manifest,self.samples)

    def test_exact_frame_cannot_be_in_both_splits(self):
        row=self.manifest['train'][0]
        self.manifest['held'][0].update(file=row['file'],sha256=row['sha256'])
        with self.assertRaisesRegex(ValueError,'image bytes overlap'):
            compile_job(self.manifest,self.samples)

    def test_rank_one_candidate_and_equal_budget_control_from_pixels(self):
        q=Queue(self.root/'image.sqlite')
        self.addCleanup(q.close)
        job=compile_job(self.manifest,self.samples)
        self.assertEqual(len(job['train']),len(job['control']))
        q.enqueue('image',job)
        r=q.work()
        self.assertEqual(r['status'],'rejected')
        self.assertEqual(r['reason'],'prefer_fixed_rule')
        self.assertEqual(r['fixed_rule'],r['after'])
        self.assertEqual(q.active(),'V0')
        self.assertEqual(r['after'],{'old-task':1.0,'new-task':1.0})
        self.assertEqual(r['same_budget_control']['new-task'],0.0)
        self.assertEqual(r['mode'],'synthetic-feature-replay-v1')
