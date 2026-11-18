"""Date calendars bound concrete states without bounding symbolic searches."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest

from d0_small_power import numeric_budget
from l0_clocks import Clock
from l0_extended import algebra_parameters
from l0_linear import _Algebraic, _Cycle, _OutputBudget, _Polynomial


class LinearQuotaTests(unittest.TestCase):
    def test_affine_calendar_enforces_the_boundary_budget(self):
        matrix = ((1, 1, 0), (0, 1, 0), (0, -1, 1))
        drifts = ((0, 1, 0), (0, 0, 0), (0, -1, 0))
        stops = tuple(((None, Clock(0, 1, 1, (row,), (drift,))),)
                      for row, drift in zip(matrix, drifts))
        cycle = _Cycle(1, (), 0, 1, (), stops, 1, False, 0, ())
        counter = (1 << 63)+17
        state = (1 << 63, 1, counter)
        with numeric_budget(64):
            self.assertEqual(cycle.window(state, 2, counter+9), (counter+9, counter))
            self.assertEqual(cycle.advance_core(state, 5, 64, strict=False),
                             ((1 << 63)+5, 1, counter-5))
            with self.assertRaises(_OutputBudget):
                cycle.advance_core(state, counter-1, 64, strict=False)

    def test_quadratic_calendar_enforces_the_boundary_budget(self):
        matrix = ((1, 1, 0), (0, 1, 1), (0, 0, 1))
        drifts = ((0, 1, 1), (0, 0, 1), (0, 0, 0))
        seconds = ((0, 0, 1), (0, 0, 0), (0, 0, 0))
        stops = tuple(((None, _Polynomial(0, 1, (row,), (drift,), (second,))),)
                      for row, drift, second in zip(matrix, drifts, seconds))
        cycle = _Cycle(1, (), 0, 1, (), stops, 2, False, 0, ())
        state = (1 << 63, 1 << 62, 1)
        with numeric_budget(64):
            self.assertEqual(cycle.advance_core(state, 1, 64, strict=False),
                             ((3 << 62), (1 << 62)+1, 1))
            with self.assertRaises(_OutputBudget):
                cycle.advance_core(state, 2, 64, strict=False)

    def test_quadratic_root_calendar_checks_samples_and_closed_form(self):
        matrix = ((1, 1), (1, 0))
        cycle = _Algebraic(matrix, (), (matrix,), algebra_parameters(1, 1), 0, ())
        state = (1 << 62, 1 << 62)
        with numeric_budget(64):
            self.assertEqual(cycle.advance_core(state, 2, 64, strict=False), (3 << 62, 2 << 62))
            for count in (3, 9):
                with self.subTest(count=count), self.assertRaises(_OutputBudget):
                    cycle.advance_core(state, count, 64, strict=False)
