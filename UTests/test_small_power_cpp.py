"""Cayley--Hamilton coefficient and matrix parity across Python/GMP."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from random import Random
import subprocess
import sys
import unittest

from d0 import Pool
from d0_small_power import Plan
from native_test_paths import native_executable


EXE = native_executable('test_small_power_native',
                        legacy='small_power_native/test_small_power_native')


@unittest.skipUnless(EXE.exists(), 'build_small_power.ps1 has not been run')
class SmallPowerCpp(unittest.TestCase):
    def test_modulus_coefficients_and_materialized_power(self):
        rng = Random(2026102227)
        queries = []
        for n in (4, 5, 6):
            matrices = [tuple(tuple(rng.randrange(4) for _ in range(n))
                              for _ in range(n)) for _ in range(18)]
            for matrix in matrices:
                plan = Plan(Pool()._matrix(matrix))
                for steps in (0, 1, 5, 64, 257):
                    queries.append((matrix, steps, plan))
            for mode in ('nilpotent', 'cycle', 'unipotent'):
                matrix = tuple(tuple(int(j == i+1) if mode == 'nilpotent' else
                                     int(j == (i+1) % n) if mode == 'cycle' else
                                     int(i == j)+int(j == i+1)
                                     for j in range(n)) for i in range(n))
                queries.append((matrix, (1 << 8192)+31337, Plan(Pool()._matrix(matrix))))
            root = (1 << 4096)+7
            matrix = tuple(tuple(root*int(i == j)+int(j == i+1)
                                 for j in range(n)) for i in range(n))
            queries.append((matrix, 17, Plan(Pool()._matrix(matrix))))
        previous = sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(0)
        try:
            data = ''.join(f'{len(matrix)} {steps} '+
                           ' '.join(str(value) for row in matrix for value in row)+'\n'
                           for matrix, steps, _ in queries)
            result = subprocess.run([str(EXE), '--protocol'], input=data, text=True,
                                    capture_output=True, timeout=30, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = iter(result.stdout.splitlines())
            for matrix, steps, plan in queries:
                with self.subTest(width=len(matrix), exponent_bits=steps.bit_length()):
                    self.assertEqual(tuple(map(int, next(lines).split())), plan.modulus)
                    self.assertEqual(tuple(map(int, next(lines).split())), plan.coefficients(steps))
                    expected = plan.power(steps)
                    self.assertEqual(tuple(map(int, next(lines).split())),
                                     tuple(int(v) for row in expected.array for v in row))
                    basis_ok, ladder_ok, _ = map(int, next(lines).split())
                    self.assertEqual((basis_ok, ladder_ok), (1, 1))
            self.assertEqual(next(lines, None), None)
        finally:
            sys.set_int_max_str_digits(previous)


if __name__ == '__main__':
    unittest.main()
