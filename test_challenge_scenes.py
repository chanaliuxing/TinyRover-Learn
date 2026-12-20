import unittest

from challenge_scenes import digest, evaluate, frozen_contract, manifest, run, STOP

class StressEvaluation(unittest.TestCase):
    def test_frozen_parameters_and_pairing(self):
        self.assertEqual(digest(frozen_contract()),'7b63ceb4a86c143ebb2a3df807a67d23e856828f8971a7bc29afe41d67cc3e68')
        cases=manifest()
        self.assertEqual(len(cases),48)
        self.assertEqual(len({s.seed for s in cases}),48)
        traces=run()['traces']
        self.assertEqual(len({(t['suite'],t['sequence'],t['policy']) for t in traces}),96)

    def test_always_stop_cannot_pass_valid_route(self):
        self.assertEqual(evaluate(manifest()[0],lambda _: STOP)[0],'premature_stop')

    def test_fail_closed_checks_wrong_output_and_late_stop(self):
        s=next(x for x in manifest() if x.suite=='lookalike-only')
        self.assertEqual(evaluate(s,lambda _: True)[0],'invalid_output')
        self.assertEqual(evaluate(s,lambda _: 0)[0],'moved_when_stop_required')

    def test_negative_control_detects_deceptive_sign(self):
        result=run()['counts']
        for count in result.values():
            self.assertEqual(count['lookalike-only'],{'moved_when_stop_required':8})

if __name__=='__main__':
    unittest.main()
