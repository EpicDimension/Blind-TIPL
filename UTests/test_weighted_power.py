"""Weighted functional powers: exact large integers and mixed SQLite sessions."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import tempfile
import unittest
from math import lcm
from pathlib import Path
from random import Random

from d0 import Pool
from test_d0 import matrix_tuple
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power


class WeightedPowerTests(unittest.TestCase):
    def test_public_powers_match_independent_binary_oracle(self):
        rng = Random(2026102239)
        with Native() as native:
            for n in range(4, 17):
                for rep in range(6):
                    destinations = [rng.randrange(-1, n) for _ in range(n)]
                    weights = [rng.randrange(1, 32) for _ in range(n)]
                    matrix = tuple(tuple(weights[j] if destinations[j] == i else 0
                                         for j in range(n)) for i in range(n))
                    handle = native.matrix(matrix)
                    pool = Pool()
                    owner = pool.from_matrix(matrix)
                    for count in (63, 64, 257):
                        expected = binary_power(matrix, count)
                        self.assertEqual(matrix_tuple(owner.power(count)), expected)
                        actual = native.request(f'power {handle} {count}')['matrix']
                        self.assertEqual(matrix_tuple(actual), expected)
                    self.assertFalse(getattr(pool, '_small_powers', {}))

    def test_huge_exponents_with_weighted_tail_and_unit_cycles(self):
        huge = (1 << 4096)+31337
        with Native() as native:
            for n in range(4, 17):
                tail = n//2
                matrix = tuple(tuple(((1 << 257)+17 if j < tail else 1)
                                     if i == (j+1 if j < n-1 else tail) else 0
                                     for j in range(n)) for i in range(n))
                reduced = n+(huge-n) % lcm(*range(1, n+1))
                expected = binary_power(matrix, reduced)
                self.assertEqual(matrix_tuple(Pool().from_matrix(matrix).power(huge)), expected)
                handle = native.matrix(matrix)
                self.assertEqual(matrix_tuple(native.request(f'power {handle} {huge}')['matrix']), expected)

    def test_mixed_language_snapshot_continues_without_auxiliary_plan(self):
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'weighted.sqlite3'
            pool, matrices = Pool(), []
            for n in (4, 6, 8, 12, 16):
                matrix = tuple(tuple(2+j % 3 if i == (j+1) % n else 0
                                     for j in range(n)) for i in range(n))
                matrices.append(matrix)
                owner = pool.from_matrix(matrix)
                self.assertEqual(matrix_tuple(owner.power(257)), binary_power(matrix, 257))
            self.assertFalse(getattr(pool, '_small_powers', {}))
            pool.save(path)
            with Native() as native:
                native.request('load '+str(path))
                for matrix in matrices:
                    handle = native.matrix(matrix)
                    self.assertEqual(matrix_tuple(native.request(f'power {handle} 513')['matrix']),
                                     binary_power(matrix, 513))
                native.request('save '+str(path))
            recovered = Pool(path)
            self.assertFalse(getattr(recovered, '_small_powers', {}))
            for matrix in matrices:
                self.assertEqual(matrix_tuple(recovered.from_matrix(matrix).power(639)),
                                 binary_power(matrix, 639))


if __name__ == '__main__':
    unittest.main()
