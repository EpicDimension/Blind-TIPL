"""Differential checks for affine-geometric cycle certificates and dates."""

from itertools import product
from types import SimpleNamespace
import unittest

from d0_small_power import _INTEGER_BITS
from l0_affine_geometric import certify, early, first
from l0_classify import ControlLimits, _Deferred, _Work
from l0_clocks import dot, matvec


class AffineGeometric(unittest.TestCase):
    def test_exact_scalar_dates_with_and_without_horizon(self):
        events = {'GE': lambda v: v < 0, 'GT': lambda v: v <= 0,
                  'EQ': lambda v: v != 0, 'STOP': lambda v: v == 0}
        for a, b, c, gain in product(range(-3, 4), range(-3, 4), range(-3, 4), (2, 3, 7)):
            values = [a+b*k+c*gain**k for k in range(32)]
            for relation, bad in events.items():
                date = next((k for k, value in enumerate(values) if bad(value)), None)
                for limit in (None, 0, 1, 4, 13):
                    expected = date if limit is None or date is not None and date < limit else None
                    self.assertEqual(first(a, b, c, gain, relation, limit), expected,
                                     (a, b, c, gain, relation, limit))

    def test_tangent_plateau_and_skipped_zeros(self):
        self.assertEqual(first(2, -3, 1, 2, 'STOP'), 2)
        self.assertIsNone(first(2, -3, 1, 2, 'GE'))
        self.assertEqual(first(0, -2, 1, 2, 'STOP'), 1)
        self.assertIsNone(first(12, -9, 1, 2, 'STOP'))
        self.assertEqual(first(13, -9, 1, 2, 'STOP'), 5)  # no zero at the first sign change

    def test_large_affine_and_geometric_dates_do_not_materialize_the_state(self):
        fuel = 1 << 20000
        for relation, offset in (('GE', 1), ('GT', 0), ('STOP', 0)):
            self.assertEqual(first(fuel, -1, 0, 2, relation), fuel+offset)
        crossing = 50000
        target = 1 << crossing
        token = _INTEGER_BITS.set(32)
        try:
            for drift in (0, 7):
                initial = target-drift*crossing
                for relation, offset in (('GE', 1), ('GT', 0), ('STOP', 0)):
                    self.assertEqual(first(initial, drift, -1, 2, relation), crossing+offset)
                    self.assertIsNone(first(initial, drift, -1, 2, relation, crossing+offset))
        finally:
            _INTEGER_BITS.reset(token)

    def test_exact_matrix_recurrence_for_each_residue(self):
        matrix = ((1, 1, 0, 0, 0), (0, 1, 0, 0, 0), (0, 0, -2, 0, 0),
                  (0, 0, 0, -1, 0), (0, 0, 0, 0, 0))
        row = (1, 0, 1, 1, 1)
        recipe = SimpleNamespace(matrix=matrix, predicates=((row, 'GE'),), readers=matrix)
        warm, period, gain, forms, clocks = certify(recipe, _Work(ControlLimits()))
        self.assertEqual((warm, period, gain), (5, 2, 4))
        initial = state = (6, 2, 3, 7, 15)
        scale = (gain-1)**2
        for at in range(warm+20):
            if at >= warm:
                k, r = divmod(at-warm, period)
                for form, clock in zip(forms, clocks):
                    self.assertEqual(scale*dot(form, state), dot(clock.bases[r], initial)
                                     +k*dot(clock.drifts[r], initial)+gain**k*dot(clock.seconds[r], initial))
            state = matvec(matrix, state)
        incompatible = SimpleNamespace(matrix=((2, 0), (0, 3)), predicates=(), readers=())
        self.assertIsNone(certify(incompatible, _Work(ControlLimits())))
        with self.assertRaises(_Deferred):
            certify(recipe, _Work(ControlLimits(work=1)))

    def test_late_affine_exit_requires_a_faster_witness(self):
        matrix = ((1, 1, 0, 0), (0, 1, 0, 0), (0, 0, 2, 0), (0, 0, 0, 1))
        delayed = ((-1, 0, 0, 1), 'GE')
        geometric = ((0, 0, -1, 1), 'GE')
        guard = ((0, -1, 1, 0), 'GE')
        for predicates, expected in (((delayed,), False), ((delayed, geometric), False),
                                      ((delayed, geometric, guard), True)):
            recipe = SimpleNamespace(matrix=matrix, predicates=predicates, readers=())
            work = _Work(ControlLimits())
            self.assertEqual(early(recipe, certify(recipe, work), work), expected)


if __name__ == '__main__':
    unittest.main()
