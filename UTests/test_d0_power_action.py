"""Verify the large-horizon binomial action and existing SQLite power slots."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from math import comb
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_journal import Journal
from d0_small_power import Binomial, _INTEGER_BITS
from d0_sqlite import checkpoint
from l0_clocks import matvec
from pid import Limits, encode
from test_d0_sqlite import Native
from test_small_power import binary_power


FIRST_BINOMIAL = 1 << 64
L0D0 = Limits(max_depth=0, max_deltas=0)


def permuted_chain(width):
    permutation = list(range(width))
    Random(width).shuffle(permutation)
    matrix = [[int(i == j) for j in range(width)] for i in range(width)]
    for i in range(width-1):
        matrix[permutation[i+1]][permutation[i]] = 2+i%7
    return tuple(map(tuple, matrix)), permutation


def chain_oracle(permutation, values, steps):
    result = list(values)
    for i, target in enumerate(permutation):
        product = 1
        for j in range(i-1, -1, -1):
            product *= 2+j%7
            result[target] += comb(steps, i-j)*product*values[permutation[j]]
    return tuple(result)


class D0PowerActionTests(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=build, prefix='binomial')
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'powers.sqlite'

    def test_large_new_horizons_need_no_squared_matrices(self):
        for width in (5, 9, 16, 24, 40, 64):
            with self.subTest(width=width):
                matrix, permutation = permuted_chain(width)
                owner = Pool()._matrix(matrix)
                values = tuple((j*j+7)%13 or 1 for j in range(width))
                for steps in (FIRST_BINOMIAL, (1 << 96)+5, (1 << 128)+117):
                    self.assertEqual(owner.apply(values, steps), chain_oracle(permutation, values, steps))
                    self.assertIn(steps, owner.powers)
                self.assertIsInstance(owner.binomial, Binomial)
                self.assertEqual(owner.binomial.degree, width-1)
                self.assertEqual(len(owner.squares), 1)
                self.assertEqual(len(owner.pool._matrices), 4)

    def test_threshold_and_reuse_of_completed_powers(self):
        matrix, permutation = permuted_chain(7)
        owner = Pool()._matrix(matrix)
        values = (1, 4, 3, 2, 5, 7, 9)
        below = FIRST_BINOMIAL-1
        self.assertEqual(owner.apply(values, below), chain_oracle(permutation, values, below))
        self.assertIsNone(owner.binomial)
        first, learned = FIRST_BINOMIAL, (1 << 96)+17
        owner.power(learned)
        self.assertEqual(owner.apply(values, first), chain_oracle(permutation, values, first))
        self.assertIn(first, owner.powers)
        with patch.object(Binomial, 'power', side_effect=AssertionError('ignored the resident power')):
            for steps in (learned, first, below):
                self.assertEqual(owner.apply(values, steps), chain_oracle(permutation, values, steps))

    def test_cycle_rejection(self):
        width = 5
        ring = tuple(tuple(int(i == j or (i+1)%width == j) for j in range(width)) for i in range(width))
        self.assertIs(Binomial.cook(Pool()._matrix(ring)), False)

    def test_console_limit_remains_enforced(self):
        matrix, permutation = permuted_chain(5)
        owner = Pool()._matrix(matrix)
        token = _INTEGER_BITS.set(128)
        try:
            with self.assertRaises(RuntimeError):
                owner.apply((1,)*5, FIRST_BINOMIAL)
        finally:
            _INTEGER_BITS.reset(token)
        token = _INTEGER_BITS.set(1024)
        try:
            self.assertEqual(owner.apply((1,)*5, FIRST_BINOMIAL),
                             chain_oracle(permutation, (1,)*5, FIRST_BINOMIAL))
        finally:
            _INTEGER_BITS.reset(token)

    def test_completed_powers_round_trip_through_existing_sqlite_slots(self):
        matrix, permutation = permuted_chain(7)
        values = tuple(range(1, len(matrix)+1))
        horizon = (1 << 96)+31
        pool = Pool()
        pool._journal = Journal(True)
        plan = pool.from_matrix(matrix)
        for steps in (horizon-1, horizon, horizon):
            self.assertEqual(plan.apply(values, steps), chain_oracle(permutation, values, steps))
        self.assertIn(horizon-1, plan.kernel.powers)
        self.assertIn(horizon, plan.kernel.powers)
        self.assertFalse(checkpoint(pool, self.path)['fallback'])
        restored = Pool(self.path).from_matrix(matrix)
        self.assertIn(horizon, restored.kernel.powers)
        self.assertIsNone(restored.kernel.binomial)
        with Native() as native:
            native.request('load '+str(self.path))
            identifier = native.matrix(matrix)
            self.assertEqual(native.apply(identifier, values, horizon),
                             chain_oracle(permutation, values, horizon))
            native.request(f'power {identifier} {horizon+1}')
            native.request('save '+str(self.path))
        restored = Pool(self.path).from_matrix(matrix)
        self.assertIn(horizon+1, restored.kernel.powers)
        self.assertEqual(restored.apply(values, horizon+1), chain_oracle(permutation, values, horizon+1))

    def test_native_cold_binomial_width_horizon_and_cache(self):
        huge = (1 << 96)+19
        with Native() as native:
            for width, steps, uses_binomial in ((11, huge, False),
                    (12, FIRST_BINOMIAL-1, False), (12, FIRST_BINOMIAL, True),
                    (64, huge, True)):
                with self.subTest(width=width, steps=steps):
                    matrix, permutation = permuted_chain(width)
                    # Keep the two width-12 owners independent.
                    if steps == FIRST_BINOMIAL-1:
                        matrix = tuple(tuple(matrix[-i-1][-j-1] for j in range(width))
                                       for i in range(width))
                        permutation = [width-1-i for i in permutation]
                    values = tuple(1+i%9 for i in range(width))
                    expected = chain_oracle(permutation, values, steps)
                    identifier = native.matrix(matrix)
                    before = native.request('stats')
                    self.assertEqual(native.apply(identifier, values, steps), expected)
                    cold = native.request('stats')
                    self.assertEqual(cold['matrix_products']==before['matrix_products'], uses_binomial)
                    self.assertEqual(native.apply(identifier, values, steps), expected)
                    self.assertEqual(native.request('stats')['power_hits'], cold['power_hits']+1)
            native.request('save '+str(self.path))

        loaded = Pool(self.path)
        matrix, permutation = permuted_chain(64)
        values = tuple(1+i%9 for i in range(64))
        plan = loaded.from_matrix(matrix)
        self.assertIn(huge, plan.kernel.powers)
        self.assertEqual(plan.apply(values, huge), chain_oracle(permutation, values, huge))

    def test_pid_tail_and_stop_at_large_horizon(self):
        rows = tuple(row for i in range(7) for row in
                     (((i,), (), (8, i+1)), ((8,), (), (i,))))
        pid, labels = encode(rows, limits=L0D0, index_to_name=True)
        program = Pool().cook(pid, L0D0)
        initial = tuple(0 if v == 8 else v+1 for v in labels)
        horizon = (1 << 96)+25
        matrix = tuple(tuple(map(int, row)) for row in program.matrix)
        expected = matvec(binary_power(matrix, horizon), initial)
        result = program.evaluate(initial, horizon, stop_variable=labels.index(0))
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         (expected, horizon, None, False))
        stopped = program.evaluate(initial, horizon, stop_variable=labels.index(8))
        self.assertEqual((stopped.values, stopped.steps, stopped.first_zero, stopped.terminated),
                         (initial, 0, 0, True))


if __name__ == '__main__':
    unittest.main()
