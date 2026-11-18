"""The concrete Flat rejection only uses certified original-PC transitions."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from unittest.mock import patch

from l0_classify import _branching_witness, classify_control
from l0_generic import GenericPlan
from l0_words import Ledger
from test_l0_total_regression import literal


BRANCHING = (((0,), (1,), (2, 3)), ((0, 3), (1,), ()), ((1, 4), (), (0, 5)),
             ((4,), (1, 5), ()), ((2,), (3,), (1, 4)), ((4, 5), (), (2,)))
VALUES = (2, 2, 4, 16389, 0, 9)
FLAT = (((0, 1), (), (2,)), ((2,), (), (0, 1)))


class BranchingWitnessTests(unittest.TestCase):
    def test_rejects_flat_without_consuming_the_full_control_report(self):
        self.assertTrue(_branching_witness(BRANCHING, VALUES))
        self.assertEqual(classify_control(BRANCHING, len(VALUES)).label, 'CLOSED_NONFLAT')
        plan = GenericPlan(BRANCHING, len(VALUES), ledger=Ledger())
        with patch('l0_classify.classify_control', wraps=classify_control) as classify:
            control = plan._control_attempt(share_history=True)
            self.assertFalse(plan.prepare_flat(_control=control, _sample=VALUES))
            self.assertFalse(classify.called)
            full = control()
            self.assertIs(control(), full)
            self.assertEqual(full.label, 'CLOSED_NONFLAT')
            self.assertEqual(classify.call_count, 1)
            self.assertEqual(plan.prepare_next(_control=control), 0)
            plan.prepare_late(_control=control)
            self.assertEqual(classify.call_count, 1)

    def test_a_numeric_policy_nominee_cannot_reject_flat(self):
        # Force a false nominee with observed policy IDs A→A, A→B, B→A.
        # Leave numeric transitions and exact canonical decisions untouched.
        from l0_dynamic import policy_pass

        labels = iter((0, 0, 1, 0))

        def nominee(program, values):
            policy_pass(program, values)
            return next(labels, 0)

        from l0_words import compile_leaf

        plan = GenericPlan(FLAT, 3, ledger=Ledger())
        with patch('l0_dynamic.policy_pass', side_effect=nominee), patch('l0_words.compile_leaf', wraps=compile_leaf) as verify:
            self.assertTrue(plan.prepare_flat(_sample=(1, 1, 0)))
            self.assertTrue(verify.called)

    def test_public_states_and_stop_match_the_literal_interpreter(self):
        for rows, values in ((BRANCHING, VALUES), (FLAT, (7, 3, 0))):
            plan = GenericPlan(rows, len(values), ledger=Ledger())
            for stop in (None, *range(len(values))):
                for horizon in (257, 513):
                    want = literal(rows, values, horizon, stop)
                    got = plan.run(values, horizon, stop)
                    self.assertEqual((got.values, got.steps, got.first_zero),
                                     (want.values, want.steps, want.first_zero))
                    if stop is not None:
                        date = plan.run_bounded(values, horizon, stop)
                        self.assertEqual(date.status == 'FOUND', want.first_zero is not None)
                        if date.status == 'FOUND':
                            self.assertEqual(date.steps, want.first_zero)


if __name__ == '__main__':
    unittest.main()
