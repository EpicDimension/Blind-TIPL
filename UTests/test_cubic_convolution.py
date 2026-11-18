"""Signed Toom interpolation preserves legacy coefficient tables and SQLite."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

import d0
from d0 import Pool
from d0_small_power import cubic_convolution
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power, rows


def convolution(left, right):
    result = [0]*5
    for i, x in enumerate(left):
        for j, y in enumerate(right):
            result[i+j] += x*y
    return tuple(result)


class CubicConvolutionTests(unittest.TestCase):
    def test_arbitrary_signed_convolution_and_square(self):
        rng = Random(20261022117)
        for bits in (0, 1, 8, 64, 257, 1024, 1025, 4096, 4097, 16384, 65536):
            for _ in range(64):
                left = tuple(rng.getrandbits(bits)*rng.choice((-1, 1)) for _ in range(3))
                right = tuple(rng.getrandbits(bits)*rng.choice((-1, 1)) for _ in range(3))
                self.assertEqual(cubic_convolution(left, right), convolution(left, right))
                self.assertEqual(cubic_convolution(left), convolution(left, left))
        for left in ((0, 0, 0), (0, -1, 0), (-1, 0, 1), (1, 1, 1)):
            for right in ((0, 0, 0), (1, 0, 0), (0, 0, -1)):
                self.assertEqual(cubic_convolution(left, right), convolution(left, right))

    def test_both_gates_keep_exact_reduced_ladder_and_sqlite(self):
        # Three distinct modes and a repeated mode give signed reduction
        # coefficients while the public matrices and outputs remain natural.
        examples = (((3, 1, 0), (0, 2, 1), (0, 0, 1)),
                    ((2, 1, 0), (0, 1, 1), (0, 0, 1)))
        digits = sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(0)
        try:
            with TemporaryDirectory(dir=BUILD) as folder:
                path = Path(folder)/'cubic-toom.sqlite3'
                pool = Pool()
                counts = [0, 0]

                def observed(left, right=None):
                    counts[right is None] += 1
                    return cubic_convolution(left, right)

                with patch.object(d0, '_cubic_convolution', observed), Native() as native:
                    for matrix in examples:
                        owner = pool._matrix(matrix)
                        handle = native.matrix(matrix)
                        for steps in (4096, 4233, 8191, 8193):
                            expected = binary_power(matrix, steps)
                            self.assertEqual(rows(owner.power(steps)), expected)
                            values = (11, 17, 23)
                            answer = tuple(sum(expected[i][j]*values[j] for j in range(3))
                                           for i in range(3))
                            self.assertEqual(native.apply(handle, values, steps), answer)
                        trace, minors, determinant = owner.polynomial
                        for left, right in zip(owner.coefficient_squares, owner.coefficient_squares[1:]):
                            full = convolution(left, left)
                            third = full[3]+trace*full[4]
                            self.assertEqual(right, (full[0]+determinant*third,
                                full[1]+determinant*full[4]-minors*third,
                                full[2]-minors*full[4]+trace*third))
                    self.assertTrue(all(counts), counts)
                pool.save(path)
                with Native() as native:
                    native.request('load '+str(path))
                    native.request('save '+str(path))
                loaded = Pool(path)
                for matrix in examples:
                    original, restored = pool._matrix(matrix), loaded._matrix(matrix)
                    self.assertEqual(original.coefficient_squares, restored.coefficient_squares)
                    self.assertEqual(rows(restored.power(8371)), binary_power(matrix, 8371))
        finally:
            sys.set_int_max_str_digits(digits)


if __name__ == '__main__':
    unittest.main()
