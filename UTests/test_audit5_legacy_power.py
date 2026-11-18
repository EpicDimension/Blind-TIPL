"""Bounded legacy D0 powers use the exact nonnegative result."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest

from d0 import Pool
from d0_small_power import LIMIT_ERROR, numeric_budget
from test_d0_sqlite import Native


class LegacyPowerBudgetTests(unittest.TestCase):
    def test_native_cold_power_keeps_valid_entries_after_signed_cancellation(self):
        cases = (
            (((1, 1, 0), (0, 1, 1), (0, 0, 1)), 23,
             [[1, 23, 253], [0, 1, 23], [0, 0, 1]]),
            (((2, 1), (0, 3)), 5, [[32, 211], [0, 243]]),
        )
        with Native('--in-process', '--max-bits', '8') as native, numeric_budget(8):
            for matrix, steps, expected in cases:
                with self.subTest(matrix=matrix):
                    ident = native.matrix(matrix)
                    request = f'power {ident} {steps}'
                    self.assertEqual(native.request(request)['matrix'], expected)
                    self.assertEqual(Pool().from_matrix(matrix).power(steps).tolist(), expected)
                    refused = native.request(f'power {ident} {steps+1}', allow_error=True)
                    self.assertEqual(refused['error'], LIMIT_ERROR)
                    self.assertEqual(native.request(request)['matrix'], expected)
