import json, subprocess, sys, tempfile, unittest
from pathlib import Path
from pretrained_queue import Queue, digest, WORKER

class TestPretrainedQueue(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Path(self.tmp.name)/'trial.sqlite'
    def tearDown(self):self.tmp.cleanup()
    def test_pending_and_duplicate_manifest(self):
        q=Queue(self.db)
        q.submit('trial');q.submit('trial')
        with self.assertRaisesRegex(ValueError,'same evaluation'):q.submit('different-id')
        q.close();q=Queue(self.db)
        self.assertEqual(q.status('trial'),{'status':'pending'})
        self.assertEqual(q.lab.active()[0],'base');q.close()
    def test_no_receipt_or_artifact_on_precommit_process_exit(self):
        p=subprocess.run([sys.executable,'-c',"""from pretrained_queue import Queue,WORKER
import sys,os
q=Queue(sys.argv[1]);q.submit('trial');q.work(WORKER/'base',lambda:os._exit(76))
""",str(self.db)])
        self.assertEqual(p.returncode,76)
        q=Queue(self.db)
        self.assertEqual(q.status('trial'),{'status':'pending'})
        self.assertEqual(q.artifacts('trial'),[])
        r=q.work(WORKER/'base')
        self.assertEqual(r['status'],'finished')
        self.assertFalse(r['published'])
        self.assertEqual(len(q.artifacts('trial')),5)
        self.assertEqual({n:digest(b) for n,_,b in q.artifacts('trial')},r['artifacts'])
        self.assertIsNone(q.work(WORKER/'base'))
        self.assertEqual(q.status('trial'),r)
        self.assertEqual(q.lab.active()[0],'base');q.close()
    def test_unavailable_weights_leave_job_for_retry(self):
        q=Queue(self.db);q.submit('trial')
        with self.assertRaises(subprocess.CalledProcessError):q.work(Path(self.tmp.name)/'unavailable')
        self.assertEqual(q.status('trial'),{'status':'pending'})
        self.assertEqual(q.artifacts('trial'),[]);q.close()
    def test_separate_backend_does_not_mutate_legacy_runner(self):
        from training_cycle import dataset
        q=Queue(self.db);q.submit('pretrained')
        q.lab.submit(*dataset()[0]);q.lab.work_one()
        state=q.lab.active()
        self.assertEqual(q.status('pretrained'),{'status':'pending'})
        self.assertIsNotNone(q.work(WORKER/'base'))
        self.assertEqual(q.lab.active(),state);q.close()
    def test_two_workers_leave_one_receipt(self):
        q=Queue(self.db);q.submit('racing');q.close()
        command=[sys.executable,'pretrained_queue.py',str(self.db),'work',str(WORKER/'base')]
        p=[subprocess.Popen(command,stdout=subprocess.PIPE,text=True) for _ in range(2)]
        output=[json.loads(worker.communicate(timeout=20)[0]) for worker in p]
        self.assertEqual([worker.returncode for worker in p],[0,0])
        self.assertEqual(sum(item is not None for item in output),1)
        q=Queue(self.db)
        self.assertEqual(len(q.artifacts('racing')),5)
        self.assertEqual(q.status('racing')['status'],'finished');q.close()
