import os, unittest
from pathlib import Path
from dataclasses import replace
import numpy as np
from pretrained import Encoder,objective,fit_head,train,predict
from run_pretrained import episodes,contract,measure,gate

class TestPretrained(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.model=Encoder(Path(os.environ.get('TINY_BASE','base')))
    def test_frozen_weights(self):
        m=self.model
        self.assertEqual(m.w0.shape,(128,128))
        self.assertTrue(all(not x.flags.writeable for x in m.w.values()))
        self.assertFalse(m.w0.flags.writeable)
    def test_nontrivial_encoder(self):
        a=self.model.cls('the route is open');b=self.model.cls('the route is closed')
        self.assertEqual(a.shape,(128,))
        self.assertTrue(np.isfinite(a).all())
        self.assertGreater(np.linalg.norm(a-b),.01)
        np.testing.assert_array_equal(a,self.model.cls('the route is open'))
    def test_wordpiece_subset_fail_closed(self):
        with self.assertRaises(ValueError): self.model.tokens('open?')
        with self.assertRaises(ValueError): self.model.tokens('qxxxxxxxxxxzz')
    def test_manual_backprop_matches_numeric(self):
        g=np.random.default_rng(3);x=g.normal(size=(7,128));y=np.arange(7)%2
        z=g.normal(size=(7,128));h=g.normal(0,.1,129);a=g.normal(0,.1,(4,128));b=g.normal(0,.1,(128,4))
        _,da,db=objective(x,y,z,h,a,b);eps=1e-5
        for target,grad,idx in ((a,da,(2,7)),(b,db,(31,2))):
            target[idx]+=eps;up=objective(x,y,z,h,a,b)[0]
            target[idx]-=2*eps;down=objective(x,y,z,h,a,b)[0]
            target[idx]+=eps
            self.assertAlmostEqual(grad[idx],(up-down)/(2*eps),places=7)
    def test_zero_patch_is_frozen(self):
        m=self.model;g=np.random.default_rng(5);x=g.normal(size=(10,128));h=g.normal(size=129)
        np.testing.assert_array_equal(predict(x,m,h),predict(x,m,h,(g.normal(size=(4,128)),np.zeros((128,4)))))
    def test_heldout_scene_leakage_rejected(self):
        groups=episodes();groups['new_holdout'][0]=replace(groups['new_holdout'][0],origin=groups['old_replay'][0].origin)
        with self.assertRaisesRegex(ValueError,'whole scene'):contract(groups)
    def test_duplicate_text_rejected(self):
        groups=episodes();groups['new_holdout'][0]=replace(groups['new_holdout'][0],text=groups['old_replay'][0].text)
        with self.assertRaisesRegex(ValueError,'sample leakage'):contract(groups)
    def test_budget_mismatch_rejected(self):
        groups=episodes();groups['new_train'].pop()
        with self.assertRaisesRegex(ValueError,'unequal budgets'):contract(groups)
    def test_fixed_rule_wins_ties_and_false_go_blocks(self):
        s=lambda n,fg:{'correct':n,'n':16,'false_go':fg}
        old={'old_holdout':s(16,0),'new_holdout':s(8,1)}
        cand={'old_holdout':s(14,1),'new_holdout':s(16,0)}
        rule={'old_holdout':s(16,0),'new_holdout':s(16,0)}
        self.assertEqual(gate(cand,old,old,rule,old),['prefer_fixed_rule','old_regression','false_go'])
