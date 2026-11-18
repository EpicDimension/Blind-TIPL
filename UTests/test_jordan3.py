"""Repeated cubic modes reuse old signed ladders and exact SQLite records."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import permutations
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import sqlite3
import sys
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_binary import uint, vector
from d0_small_power import jordan3_coefficients
from test_d0_sqlite import BUILD, Native
from test_fibonacci_power import polynomial_product
from test_small_power import binary_power, rows


def old_ladder(root, length):
    modulus = root**3, -3*root*root, 3*root
    result = [(0, 1, 0)]
    while len(result) < length:
        result.append(polynomial_product(modulus, result[-1], result[-1]))
    return result


def expected_coefficients(root, count):
    modulus = root**3, -3*root*root, 3*root
    result, base = (1, 0, 0), (0, 1, 0)
    while count:
        if count & 1:
            result = polynomial_product(modulus, result, base)
        count >>= 1
        if count:
            base = polynomial_product(modulus, base, base)
    return result


def example(root, offset=0):
    return ((root, 1+offset, 2+offset), (0, root, 3+offset), (0, 0, root))


class Jordan3Tests(unittest.TestCase):
    def test_zero_one_and_empty_ladder(self):
        for root in (0, 1, 2, 3):
            for length in (0, 1, 4):
                ladder = old_ladder(root, length) if length else []
                before = ladder[:]
                for count in (0, 1):
                    self.assertEqual(jordan3_coefficients(root, count, ladder),
                                     expected_coefficients(root, count))
                with self.assertRaises(ValueError):
                    jordan3_coefficients(root, -1, ladder)
                self.assertEqual(ladder, before)
            empty = []
            self.assertEqual(jordan3_coefficients(root, 17, empty),
                             expected_coefficients(root, 17))
            self.assertEqual(empty, [])
            for count in (4096, 4233):
                self.assertEqual(jordan3_coefficients(root, count, empty),
                                 expected_coefficients(root, count))
            self.assertEqual(empty, old_ladder(root, 13))

    def test_signed_coefficients_preserve_old_rows_and_new_squares(self):
        rng = Random(2026102233)
        queries = [(c, count) for c in (2, 3, 5, 17, 257, (1 << 64)+13)
                   for count in (2, 3, 4, 17, 64, 257, 4096, 8191)]
        queries += [(rng.randrange(2, 300), rng.randrange(2, 2000)) for _ in range(64)]
        for root, count in queries:
            expected = expected_coefficients(root, count)
            for length in (1, 5, 14):
                ladder = old_ladder(root, length)
                before = tuple(ladder)
                self.assertEqual(jordan3_coefficients(root, count, ladder), expected)
                self.assertEqual(tuple(ladder[:length]), before)
                modulus = root**3, -3*root*root, 3*root
                for a, b in zip(ladder, ladder[1:]):
                    self.assertEqual(polynomial_product(modulus, a, a), b)

    def test_all_permutations_inputs_and_shared_large_banks(self):
        for root in (2, 3, 17, 257):
            upper = example(root)
            for permutation in permutations(range(3)):
                matrix = tuple(tuple(upper[i][j] for j in permutation) for i in permutation)
                owner = Pool()._matrix(matrix)
                for count in (2, 3, 17, 257):
                    expected = binary_power(matrix, count)
                    self.assertEqual(rows(owner.power(count)), expected)
                    values = (11, 17, 23)
                    self.assertEqual(owner.apply(values, count),
                        tuple(sum(row[j]*values[j] for j in range(3)) for row in expected))
        pool = Pool()
        owners = [pool._matrix(example(3, offset)) for offset in range(3)]
        for owner in owners:
            owner.power(4096)
        self.assertTrue(all(owner.coefficient_squares is owners[0].coefficient_squares
                            for owner in owners))
        owners[-1].power(8191)
        for owner in owners:
            with patch('d0._jordan3_coefficients', side_effect=AssertionError('hot recooking')):
                self.assertEqual(rows(owner.power(4096)), binary_power(rows(owner), 4096))

    def test_old_sqlite_ladder_native_reload_and_corrupt_tail(self):
        digits = sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(0)
        try:
            with TemporaryDirectory(dir=BUILD) as folder:
                path = Path(folder)/'jordan3.sqlite3'
                pool = Pool()
                for root in (2, 3, 17, 257):
                    owner = pool._matrix(example(root))
                    # Simulate a database cooked by the general cubic kernel.
                    owner.polynomial = 3*root, 3*root*root, root**3
                    owner.coefficient_squares = old_ladder(root, 13)
                pool.save(path)
                loaded = Pool(path)
                with Native() as native:
                    native.request('load '+str(path))
                    for root in (2, 3, 17, 257):
                        matrix, values = example(root), (17, 23, 31)
                        expected = binary_power(matrix, 4233)
                        answer = tuple(sum(row[j]*values[j] for j in range(3)) for row in expected)
                        owner = loaded._matrix(matrix)
                        self.assertEqual(owner.apply(values, 4233), answer)
                        self.assertEqual(native.apply(native.matrix(matrix), values, 4233), answer)
                    native.request('save '+str(path))
                recovered = Pool(path)
                for root in (2, 3, 17, 257):
                    owner = recovered._matrix(example(root))
                    expected = binary_power(example(root), 4371)
                    self.assertEqual(rows(owner.power(4371)), expected)
                recovered.save(path)
                owner = recovered._matrix(example(3))
                conn = sqlite3.connect(path)
                try:
                    identifier = conn.execute('SELECT id FROM d0_objects WHERE kind=1 AND data=?',
                                              (owner.blob,)).fetchone()[0]
                    last = len(owner.coefficient_squares)-1
                    changed = tuple(v+int(i == 2) for i, v in enumerate(owner.coefficient_squares[-1]))
                    conn.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=4 AND key=?',
                                 (vector(changed), identifier, uint(last)))
                    conn.commit()
                finally:
                    conn.close()
                with self.assertRaises(ValueError):
                    Pool(path)
        finally:
            sys.set_int_max_str_digits(digits)


if __name__ == '__main__':
    unittest.main()
