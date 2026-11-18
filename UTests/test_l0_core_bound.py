"""The huge-state selector returns the exact preexisting CORE bound."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from math import comb, prod
import random
import unittest
from unittest.mock import patch

from l0_generic import GenericPlan, Zero, _core_states, _CORE_BOUND_THRESHOLD


class CoreBoundTests(unittest.TestCase):
    def test_small_exhaustive_and_random_weights_preserve_exact_minimum(self):
        for count in range(1, 9):
            for fuel in range(65):
                for weights in ((1,)*count, tuple(range(1, count+1)), (2,)*count,
                                tuple(range(2, count+2))):
                    self.assertEqual(_core_states(fuel, weights),
                                     min(prod(fuel//w+1 for w in weights), comb(fuel+count, count)))
        rng = random.Random(202610221612)
        for _ in range(8000):
            count = rng.randrange(1, 17)
            fuel = rng.randrange(10000)
            weights = tuple(rng.randrange(1, 65) for _ in range(count))
            self.assertEqual(_core_states(fuel, weights),
                             min(prod(fuel//w+1 for w in weights), comb(fuel+count, count)))

    def test_huge_random_weights_and_unaffordable_coordinates_preserve_minimum(self):
        rng = random.Random(202610221613)
        for _ in range(160):
            count = rng.randrange(3, 17)
            fuel = (1 << rng.choice((4095, 4096, 16384, 20000)))+rng.randrange(1000)
            weights = tuple((1 << 32768) if rng.randrange(15) == 0 else rng.randrange(1, 33)
                            for _ in range(count))
            self.assertEqual(_core_states(fuel, weights),
                             min(prod(fuel//w+1 for w in weights), comb(fuel+count, count)))

    def test_proved_larger_bound_is_not_materialized(self):
        class NoDivision(int):
            def __floordiv__(self, value):
                raise AssertionError('unneeded huge box bound')
        fuel = NoDivision(1 << 4096)
        self.assertEqual(_core_states(fuel, (1, 1, 1, 1)), comb(fuel+4, 4))
        weights = tuple(range(2, 18))
        expected = prod(int(fuel)//w+1 for w in weights)
        with patch('math.comb', side_effect=AssertionError('unneeded huge simplex bound')):
            self.assertEqual(_core_states(int(fuel), weights), expected)

    def test_global_threshold_and_continuation_keep_the_original_bound_exact(self):
        rows = (((0, 1), (), (2, 3)), ((2, 3), (), (0, 1)))
        for amount, selected in ((_CORE_BOUND_THRESHOLD//8, False),
                                 (_CORE_BOUND_THRESHOLD//2, True)):
            plan = GenericPlan(rows, 4)
            self.assertEqual(plan.certificate().weights, (1, 1, 1, 1))
            values = (amount, amount, amount, amount+1)
            fuel = 4*amount+1
            bound = min((fuel+1)**4, comb(fuel+4, 4))
            with patch('l0_generic._core_states', wraps=_core_states) as choose, \
                    patch.object(GenericPlan, 'run_bounded', return_value=Zero('UP_TO', bound-1, None, {})) as bounded:
                result = plan.first_zero_global(values, 3)
            self.assertEqual(choose.call_count, int(selected))
            bounded.assert_called_once_with((2*amount, 2*amount, 0, 1), bound-1, 3)
            self.assertEqual((result.status, result.steps), ('NEVER', bound))


if __name__ == '__main__':
    unittest.main()
