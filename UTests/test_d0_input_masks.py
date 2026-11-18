"""Direct input masks preserve exact global STOP dates and public validation."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
import numpy as np

from d0 import D0, Pool
from test_d0 import first_zero_oracle
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power


def applied(matrix, values, count):
    p = binary_power(matrix, count)
    return tuple(sum(row[j]*values[j] for j in range(len(matrix))) for row in p)


class D0InputMaskTests(unittest.TestCase):
    def test_every_small_mask_stop_coordinate_and_inactive_input(self):
        rng = Random(202610225)
        self.assertFalse(D0._apply.__code__.co_cellvars)
        for n in range(1, 7):
            for _ in range(4):
                matrix = tuple(tuple(rng.randrange(3) if not rng.randrange(3) else 0
                                     for _ in range(n)) for _ in range(n))
                program = Pool().from_matrix(matrix)
                identity = program.matrix_id, program.support_id
                for mask in range(1 << n):
                    values = tuple((i+1)*17 if mask >> i & 1 else 0 for i in range(n))
                    original = values[:]
                    for count in (0, 1, 17):
                        self.assertEqual(program.apply(values, count), applied(matrix, values, count))
                        for stop in range(n):
                            date = first_zero_oracle(matrix, mask, stop)
                            actual = count if date is None else min(count, date)
                            result = program.evaluate(values, count, stop_variable=stop)
                            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                (applied(matrix, values, actual), actual, date,
                                 date is not None and date <= count))
                        self.assertEqual(values, original)
                        self.assertEqual((program.matrix_id, program.support_id), identity)

    def test_zero_horizon_initial_zero_and_invalid_boolean_are_not_skipped(self):
        program = Pool().from_matrix(((0, 0), (1, 1)))
        initial = program.evaluate((0, 17), 1 << 4096, stop_variable=0)
        self.assertEqual((initial.values, initial.steps, initial.first_zero, initial.terminated),
                         ((0, 17), 0, 0, True))
        before = program.evaluate((11, 17), 0, stop_variable=0)
        self.assertEqual((before.values, before.steps, before.first_zero, before.terminated),
                         ((11, 17), 0, 1, False))
        never = program.evaluate((0, 17), 17, stop_variable=1)
        self.assertIsNone(never.first_zero)
        self.assertFalse(never.terminated)
        for boolean in (False, True, np.bool_(False)):
            with self.assertRaises(TypeError):
                program.apply((0, 17), boolean)
            with self.assertRaises(TypeError):
                program.evaluate((0, 17), boolean, stop_variable=0)
            with self.assertRaises(TypeError):
                program.evaluate((0, 17), 0, stop_variable=boolean)
            with self.assertRaises(TypeError):
                program.evaluate((boolean, 17), 0, stop_variable=0)
        with self.assertRaises(ValueError):
            program.evaluate((0, 17), 0, stop_variable=2)
        empty = Pool().from_matrix(())
        self.assertEqual(empty.apply((), 17), ())
        self.assertEqual(empty.evaluate((), 17).values, ())

    def test_sqlite_native_dates_and_fresh_numeric_values_share_the_cache(self):
        matrix = ((0, 0, 0, 0), (1, 0, 0, 0), (0, 1, 1, 0), (0, 0, 0, 0))
        pool = Pool()
        program = pool.from_matrix(matrix)
        for mask in range(16):
            values = tuple(i+11 if mask >> i & 1 else 0 for i in range(4))
            for stop in range(4):
                program.evaluate(values, 129, stop_variable=stop)
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'d0-input-masks.db'
            pool.save(path)
            loaded = Pool(path)
            recovered = loaded.from_matrix(matrix)
            with Native() as native:
                native.request('load '+str(path))
                handle = native.matrix(matrix)
                for mask in range(16):
                    values = tuple((1 << 257)+i if mask >> i & 1 else 0 for i in range(4))
                    original = values[:]
                    for stop in range(4):
                        date = native.request(f'firstzero {handle} {mask} {stop}')['step']
                        result = recovered.evaluate(values, 129, stop_variable=stop)
                        self.assertEqual(result.first_zero, date)
                        self.assertEqual(result.values, native.apply(handle, values, result.steps))
                    self.assertEqual(values, original)
                native.request('save '+str(path))
            self.assertEqual(Pool(path).from_matrix(matrix).apply((0, 17, 0, 23), 129),
                             applied(matrix, (0, 17, 0, 23), 129))


if __name__ == '__main__':
    unittest.main()
