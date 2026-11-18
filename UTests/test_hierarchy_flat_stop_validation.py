"""One public state validation before a hierarchical root's flat STOP query."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest
from unittest.mock import call, patch

from d0 import Pool, _vector
from d0_small_power import NumericLimitExceeded, numeric_budget
from test_hierarchy import independent_parallel_case, literal_hierarchy


class HierarchyFlatStopValidationTests(unittest.TestCase):
    def setUp(self):
        pid, self.tree, self.values, names = independent_parallel_case()
        self.plan = Pool().analyze(pid)
        self.stop = names.index(0)

    def test_combined_evaluation_validates_once_and_keeps_flat_stop_horizon(self):
        for steps in (1, 200, 500):
            with self.subTest(steps=steps), patch('components._vector', wraps=_vector) as validate:
                values = iter(self.values)
                result = self.plan.evaluate(values, steps, stop_variable=self.stop)
                self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                 literal_hierarchy(self.tree, self.values, steps, self.stop))
                root_calls = [entry for entry in validate.call_args_list
                              if entry.args[1] == self.plan.width]
                self.assertEqual(root_calls, [call(values, self.plan.width)])

    def test_public_state_and_date_reject_invalid_arguments(self):
        methods = (
            lambda values, steps, variable: self.plan.evaluate(values, steps, stop_variable=variable),
            self.plan.first_zero_until,
        )
        for method in methods:
            for values, steps, variable, expected in (
                (self.values[:-1], 500, self.stop, ValueError),
                ((True, *self.values[1:]), 500, self.stop, TypeError),
                ((-1, *self.values[1:]), 500, self.stop, ValueError),
                (self.values, True, self.stop, TypeError),
                (self.values, -1, self.stop, ValueError),
                (self.values, 500, True, TypeError),
                (self.values, 500, self.plan.width, ValueError),
            ):
                with self.subTest(values=values, steps=steps, variable=variable):
                    with self.assertRaises(expected):
                        method(values, steps, variable)
            with numeric_budget(8), self.assertRaises(NumericLimitExceeded):
                method(self.values, 500, self.stop)
