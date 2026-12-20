import tempfile
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from replay_queue import Clock, Frame, Queue, demo_job, inspect_frames

class ReplayTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)/'work.sqlite'
        self.q=Queue(self.path)
        self.addCleanup(self.q.close)

    def test_epoch_change_and_buffered_old_frame(self):
        frames=[Frame('boot-old',500,100,1000,1001),Frame('boot-new',0,899,1000,1001),
                Frame('boot-new',1,990,1002,1005),Frame('boot-new',3,991,1004,1006),
                Frame('boot-new',2,990,1005,1006)]
        result=inspect_frames(frames,'boot-new',Clock('boot-new',0,2),100)
        self.assertEqual([r['reason'] for r in result],
                         ['wrong_source_epoch','expired_or_uncertain','fresh','sequence_gap','duplicate_or_out_of_order'])
        self.assertEqual(result[1]['ingress_to_decision_ns'],1)

    def test_replay_without_mapping_cannot_claim_capture_age(self):
        r=inspect_frames([Frame('x',0,10,100,110)],'x',None,100)[0]
        self.assertIsNone(r['capture_age_upper_ns'])
        self.assertEqual(r['reason'],'capture_age_unknown')

    def test_queue_promotes_rejects_and_rolls_back(self):
        g=demo_job()
        self.assertTrue(self.q.enqueue('good',g))
        self.assertFalse(self.q.enqueue('good',g))
        with self.assertRaises(ValueError): self.q.enqueue('good',demo_job(bad=True))
        first=self.q.work()
        self.assertEqual(first['status'],'promoted')
        self.assertEqual(first['same_budget_control']['new-task'],0)
        self.q.enqueue('bad',demo_job(bad=True))
        self.assertEqual(self.q.work()['reason'],'old_task_regression')
        self.assertEqual(self.q.active(),first['candidate'])
        self.assertIsNone(self.q.work())
        with self.assertRaises(ValueError): self.q.rollback('V0','stale expected pointer')
        self.assertEqual(self.q.rollback(first['candidate'],'manual test'),'V0')
        self.assertEqual(self.q.db.execute('SELECT count(*) FROM rollbacks').fetchone()[0],1)

    def test_invalid_episode_consumed_without_promotion(self):
        p=demo_job()
        p['held'][0]['episode_id']=p['train'][0]['episode_id']
        self.q.enqueue('leaked',p)
        self.assertIn('episode leakage',self.q.work()['reason'])
        p=demo_job()
        p['train'][0]['label_source']='candidate'
        self.q.enqueue('self_label',p)
        self.assertIn('independent label',self.q.work()['reason'])
        self.assertEqual(self.q.active(),'V0')

    def test_process_crash_before_commit_retries_original_job_once(self):
        self.q.enqueue('crash',demo_job())
        p=subprocess.run([sys.executable,'-c',
            'import os,sys; from replay_queue import Queue; Queue(sys.argv[1]).work(lambda:os._exit(77))',
            str(self.path)],check=False)
        self.assertEqual(p.returncode,77)
        self.assertEqual(self.q.active(),'V0')
        self.assertEqual(self.q.work()['status'],'promoted')
        self.assertIsNone(self.q.work())
        self.assertEqual(self.q.db.execute('SELECT count(*) FROM releases').fetchone()[0],2)
        self.assertEqual(self.q.db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
