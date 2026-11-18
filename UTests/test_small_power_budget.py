"""Exact small powers under a quota, including signed-plan fallback."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool
from d0_small_power import NumericLimitExceeded, numeric_budget
from native_test_paths import BUILD
from test_d0 import matrix_tuple
from test_d0_sqlite import Native
from test_small_power import binary_power


def blocks(width, weight):
    return tuple(tuple(2 if i == j else weight if i % 2 == 0 and j == i+1 else 0
                       for j in range(width)) for i in range(width))


NILPOTENT = ((0, 0, 0, 0), (512, 0, 0, 0), (512, 512, 0, 0), (0, 512, 512, 0))


def cases():
    for width, weight, count in ((4, 512, 128), (4, 1, 1024), (7, 512, 1024), (16, 512, 1024)):
        matrix = blocks(width, weight)
        expected = binary_power(matrix, count)
        yield matrix, count, max(v.bit_length() for row in expected for v in row), expected


class SmallPowerBudget(unittest.TestCase):
    def test_cold_and_warm_fit_exact_result(self):
        for matrix, count, limit, expected in cases():
            with self.subTest(width=len(matrix), count=count, limit=limit):
                plan = Pool().from_matrix(matrix)
                with numeric_budget(limit):
                    self.assertEqual(matrix_tuple(plan.power(count)), expected)
                    self.assertEqual(matrix_tuple(plan.power(count)), expected)
                with numeric_budget(limit-1), self.assertRaises(NumericLimitExceeded):
                    plan.power(count)
                with numeric_budget(limit-1), self.assertRaises(NumericLimitExceeded):
                    Pool().from_matrix(matrix).power(count)

    def test_aggregate_budget_only_charges_final_result(self):
        matrix, count, limit, expected = next(cases())
        aggregate = sum(v.bit_length() or 1 for row in expected for v in row)
        with numeric_budget(limit, aggregate_bits=aggregate):
            self.assertEqual(matrix_tuple(Pool().from_matrix(matrix).power(count)), expected)
        with numeric_budget(limit, aggregate_bits=aggregate-1), self.assertRaises(NumericLimitExceeded):
            Pool().from_matrix(matrix).power(count)

    def test_transient_overflow_can_disappear_from_a_power(self):
        expected = binary_power(NILPOTENT, 128)
        with numeric_budget(10):
            self.assertEqual(matrix_tuple(Pool().from_matrix(NILPOTENT).power(128)), expected)

    def test_native_cold_and_warm_apply_same_limit(self):
        for matrix, count, limit, expected in cases():
            with self.subTest(width=len(matrix), count=count, limit=limit):
                with Native('--in-process', '--max-bits', str(limit)) as native:
                    identifier = native.matrix(matrix)
                    for _ in range(2):
                        actual = native.request(f'power {identifier} {count}')['matrix']
                        self.assertEqual(tuple(map(tuple, actual)), expected)
                with Native('--in-process', '--max-bits', str(limit-1)) as native:
                    identifier = native.matrix(matrix)
                    rejected = native.request(f'power {identifier} {count}', allow_error=True)
                    self.assertIn('limite numerico', rejected['error'])
        with Native('--in-process', '--max-bits', '10') as native:
            identifier = native.matrix(NILPOTENT)
            actual = native.request(f'power {identifier} 128')['matrix']
            self.assertEqual(tuple(map(tuple, actual)), binary_power(NILPOTENT, 128))

    def test_cross_engine_recovers_powers_computed_at_tight_limit(self):
        matrix, count, limit, expected = next(cases())
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as directory:
            path = Path(directory)/'bounded-power.sqlite'
            wire_path = json.dumps(path.as_posix())
            pool = Pool()
            with numeric_budget(limit):
                self.assertEqual(matrix_tuple(pool.from_matrix(matrix).power(count)), expected)
            pool.save(path)
            with Native('--in-process', '--max-bits', str(limit+1)) as native:
                native.request(f'load {wire_path}')
                identifier = native.matrix(matrix)
                misses = native.request('stats')['power_misses']
                actual = native.request(f'power {identifier} {count}')['matrix']
                self.assertEqual(tuple(map(tuple, actual)), expected)
                self.assertEqual(native.request('stats')['power_misses'], misses)
                actual = native.request(f'power {identifier} {count+1}')['matrix']
                expected = binary_power(matrix, count+1)
                self.assertEqual(tuple(map(tuple, actual)), expected)
                native.request(f'save {wire_path}')
            pool = Pool(path)
            with numeric_budget(limit+1):
                prepared = pool.from_matrix(matrix)
                misses = pool.stats()['power_misses']
                self.assertEqual(matrix_tuple(prepared.power(count+1)), expected)
                self.assertEqual(pool.stats()['power_misses'], misses)


if __name__ == '__main__':
    unittest.main()
