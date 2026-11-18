"""Independent exact oracles for the unconditional L0 D0 engine.

Run with ``python -B test_d0.py -v``.  The oracle deliberately
executes transfers on vectors, rather than reusing the matrix compiler.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from itertools import product
import random
import unittest

import numpy as np

from pid import Limits, decode, encode


L0_D0 = Limits(max_depth=0, max_deltas=0)


def literal(program, values, steps=1):
    """Execute the mathematical transfer definition with Python integers."""
    result = list(map(int, values))
    for _ in range(steps):
        for sources, conditions, targets in program:
            if len(sources) != 1 or conditions:
                raise ValueError("oracle accepts only unconditional D0")
            source = sources[0]
            amount = result[source]
            result[source] = 0
            for target in targets:
                result[target] += amount
    return tuple(result)


def program_matrix(program, size=None):
    """Compile by evaluating every basis vector, independently of row updates."""
    if size is None:
        size = 1 + max((v for row in program for group in row for v in group),
                       default=-1)
    columns = [literal(program, [int(i == j) for i in range(size)])
               for j in range(size)]
    return tuple(tuple(columns[j][i] for j in range(size))
                 for i in range(size))


def matvec(matrix, values):
    return tuple(sum(int(a) * int(b) for a, b in zip(row, values))
                 for row in matrix)


def repeated(matrix, values, steps):
    result = tuple(map(int, values))
    for _ in range(steps):
        result = matvec(matrix, result)
    return result


def boolean_step(matrix, mask):
    return sum(1 << i for i, row in enumerate(matrix)
               if any(a and mask & (1 << j) for j, a in enumerate(row)))


def orbit(matrix, mask):
    states, positions = [], {}
    while mask not in positions:
        positions[mask] = len(states)
        states.append(mask)
        mask = boolean_step(matrix, mask)
    return tuple(states), positions[mask]


def first_zero_oracle(matrix, mask, variable):
    states, _ = orbit(matrix, mask)
    return next((t for t, value in enumerate(states)
                 if not value & (1 << variable)), None)


def matrix_tuple(value):
    return tuple(tuple(map(int, row)) for row in value)


def vector_tuple(value):
    return tuple(map(int, value))


def sample_programs():
    """Mix exhaustive small PIDs with reproducible long instruction streams."""
    for number in range(1, 30001):
        program = decode(number, limits=L0_D0)
        if all(len(row[0]) == 1 and not row[1] for row in program):
            yield number, program
    rng = random.Random(722943)
    for size in range(2, 8):
        for length in (1, 2, 5, 12, 40):
            for _ in range(4):
                program = []
                for _ in range(length):
                    source = rng.randrange(size)
                    targets = rng.sample([i for i in range(size) if i != source],
                                         rng.randrange(min(2, size - 1) + 1))
                    program.append(((source,), (), tuple(sorted(targets))))
                number, _ = encode(program, limits=L0_D0)
                yield number, decode(number, limits=L0_D0)


class UniformD0Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global Pool
        from d0 import Pool

    def test_compiler_against_basis_vectors_and_literal(self):
        pool = Pool()
        for number, program in sample_programs():
            expected = program_matrix(program)
            engine = pool.cook(number, limits=L0_D0)
            values = tuple((i + 1) ** 2 for i in range(len(expected)))
            with self.subTest(pid=number):
                self.assertEqual(matrix_tuple(engine.matrix), expected)
                self.assertEqual(engine.width, len(expected))
                active = tuple(i for i in range(len(expected))
                               if any(expected[i]) or
                               any(row[i] for row in expected))
                self.assertEqual(tuple(engine.active), active)
                for steps in (0, 1, 2, 5, 13):
                    self.assertEqual(vector_tuple(engine.apply(values, steps)),
                                     literal(program, values, steps))

    def test_all_three_variable_binary_supports(self):
        pool = Pool()
        for bits in range(1 << 9):
            matrix = tuple(tuple((bits >> (3 * i + j)) & 1
                                 for j in range(3)) for i in range(3))
            engine = pool.from_matrix(matrix)
            for mask in range(8):
                states, prefix_length = orbit(matrix, mask)
                route = engine.trajectory(mask)
                cycle = states[prefix_length:]
                pivot = cycle.index(min(cycle))
                canonical = cycle[pivot:] + cycle[:pivot]
                phase = canonical.index(states[prefix_length])
                with self.subTest(matrix=bits, mask=mask):
                    self.assertEqual(tuple(route.states), states)
                    self.assertEqual(tuple(route.prefix), states[:prefix_length])
                    self.assertEqual(tuple(route.cycle), canonical)
                    self.assertEqual(route.phase, phase)
                    for variable in range(3):
                        self.assertEqual(engine.first_zero(mask, variable),
                                         first_zero_oracle(matrix, mask, variable))
                    for steps in (0, 1, 2, 5, 19, 10**70 + 97):
                        index = (steps if steps < len(states) else
                                 prefix_length +
                                 (steps - prefix_length) % len(cycle))
                        self.assertEqual(engine.mask_after(mask, steps), states[index])

    def test_numeric_random_matrices_and_explicit_powers(self):
        rng, pool = random.Random(704816), Pool()
        for size in range(1, 9):
            for _ in range(12):
                matrix = tuple(tuple(rng.randrange(5) for _ in range(size))
                               for _ in range(size))
                engine = pool.from_matrix(matrix)
                values = tuple(rng.randrange(20) for _ in range(size))
                for steps in (0, 1, 2, 7, 15):
                    expected = repeated(matrix, values, steps)
                    self.assertEqual(vector_tuple(engine.apply(values, steps)), expected)
                    power = matrix_tuple(engine.power(steps))
                    self.assertEqual(matvec(power, values), expected)
                    for j in range(size):
                        basis = tuple(int(i == j) for i in range(size))
                        self.assertEqual(matvec(power, basis),
                                         repeated(matrix, basis, steps))

    def test_sparse_products_preserve_exact_coefficients_and_interning(self):
        for width, degrees, bits in ((8, 1, 8), (32, 2, 48), (64, 4, 1024)):
            rng = random.Random(width)
            matrices = [tuple(tuple((1 << bits) + i + j if j in columns else 0
                                    for j in range(width))
                              for i, columns in enumerate(rng.sample(range(width), degrees)
                                                          for _ in range(width)))
                        for _ in range(2)]
            left, right = matrices
            expected = tuple(tuple(sum(a*right[k][j] for k, a in enumerate(row) if a)
                                   for j in range(width)) for row in left)
            pool = Pool()
            a, b = (pool.from_matrix(matrix).kernel for matrix in matrices)
            result = a.product(b)
            self.assertEqual(matrix_tuple(result.array), expected)
            self.assertIs(result, pool.from_matrix(expected).kernel)
            self.assertIs(result, a.product(b))

    def test_cubic_powers_signed_coefficients_and_large_unipotent(self):
        cases = (((2, 1, 1), (1, 1, 1), (1, 1, 2)),
                 ((1, 2, 0), (0, 1, 1), (2, 0, 1)),
                 ((0, 0, 2), (3, 0, 0), (0, 5, 0)),
                 ((0, 1, 0), (1, 0, 1), (0, 1, 0)),
                 ((0, 1, 1), (1, 0, 0), (0, 0, 1)),
                 ((1, 2, 3), (2, 4, 6), (0, 1, 1)),
                 ((0, 2, 4), (0, 0, 3), (0, 0, 0)))
        for matrix in cases:
            engine = Pool().from_matrix(matrix)
            for steps in (0, 1, 2, 3, 7, 17, 101):
                power = matrix_tuple(engine.power(steps))
                for column in range(3):
                    basis = tuple(int(i == column) for i in range(3))
                    self.assertEqual(matvec(power, basis),
                                     repeated(matrix, basis, steps))
        horizon = 10**300
        pairs = horizon * (horizon-1)//2
        matrix = ((1, 1, 0), (0, 1, 1), (0, 0, 1))
        pool = Pool()
        engine = pool.from_matrix(matrix)
        self.assertEqual(matrix_tuple(engine.power(horizon)),
                         ((1, horizon, pairs), (0, 1, horizon), (0, 0, 1)))
        self.assertEqual(engine.apply((2, 3, 5), horizon),
                         (2+3*horizon+5*pairs, 3+5*horizon, 5))
        before = pool.stats()["matrix_products"]
        engine.power(horizon+1)
        self.assertEqual(pool.stats()["matrix_products"], before)

    def test_four_variable_pid_reduces_to_three_live_rows(self):
        raw = (((3,), (), ()), ((1,), (), (0, 3)), ((3,), (), (1,)),
               ((2,), (), (1, 3)), ((3,), (), (2,)))
        number, mapping = encode(raw)
        values = [0]*4
        for variable, canonical in mapping.items():
            values[canonical] = (2, 3, 5, 7)[variable]
        horizon = 10**300
        expected = (2+3*horizon+5*horizon*(horizon-1)//2, 3+5*horizon, 5, 0)
        canonical_expected = [0]*4
        for variable, canonical in mapping.items():
            canonical_expected[canonical] = expected[variable]
        engine = Pool().cook(number)
        self.assertEqual(engine.apply(values, horizon), tuple(canonical_expected))

    def test_unipotent_fixed_and_linear_vectors_at_huge_horizon(self):
        pool = Pool()
        engine = pool.from_matrix(((1, 1, 0), (0, 1, 1), (0, 0, 1)))
        horizon = 1 << 1000000
        self.assertEqual(engine.apply((7, 0, 0), horizon), (7, 0, 0))
        self.assertEqual(engine.apply((7, 5, 0), horizon), (7+5*horizon, 5, 0))
        self.assertEqual(pool.stats()["matrices"], 1)
        # Direct binomial evaluation does not request a matrix power; even
        # the intrinsic A**1 entry is now left implicit until it is needed.
        self.assertFalse(engine.kernel.powers)

    def test_equivalent_programs_share_matrix_and_pid_binding(self):
        pool = Pool()
        erase = ((0,), (), ())
        first_pid = encode((erase,))[0]
        second_pid = encode((erase, erase))[0]
        self.assertNotEqual(first_pid, second_pid)
        first, second = pool.cook(first_pid), pool.cook(second_pid)
        self.assertEqual(first.matrix_id, second.matrix_id)
        self.assertEqual(first.support_id, second.support_id)
        before = pool.stats()
        self.assertIs(pool.cook(first_pid), first)
        after = pool.stats()
        self.assertEqual(after["matrices"], before["matrices"])
        self.assertEqual(after["supports"], before["supports"])
        self.assertGreater(after["cook_hits"], before["cook_hits"])
        # PID alone is not a cache key: D0 removes instruction alternatives.
        canonical, restricted = pool.cook(7), pool.cook(7, limits=L0_D0)
        self.assertEqual(canonical.width, 2)
        self.assertEqual(restricted.width, 3)
        self.assertEqual(matrix_tuple(canonical.matrix), ((0, 0), (1, 1)))
        self.assertEqual(matrix_tuple(restricted.matrix),
                         ((0, 0, 0), (1, 1, 0), (1, 0, 1)))

    def test_equal_support_reuses_routes_without_equal_quantities(self):
        pool = Pool()
        first = pool.from_matrix(((1, 1), (0, 2)))
        second = pool.from_matrix(((3, 4), (0, 7)))
        self.assertNotEqual(first.matrix_id, second.matrix_id)
        self.assertEqual(first.support_id, second.support_id)
        first.trajectory(2)
        before = pool.stats()
        self.assertEqual(tuple(first.trajectory(2).states),
                         tuple(second.trajectory(2).states))
        after = pool.stats()
        self.assertEqual(after["successor_computations"],
                         before["successor_computations"])
        self.assertNotEqual(first.apply((2, 3), 4), second.apply((2, 3), 4))

    def test_every_visited_universe_is_populated_and_reused(self):
        pool = Pool()
        engine = pool.from_matrix(((0, 0, 0, 0), (1, 0, 0, 0),
                                   (0, 1, 0, 0), (0, 0, 1, 1)))
        states, _ = orbit(engine.matrix, 1)
        engine.trajectory(1)
        before = pool.stats()
        for mask in states:
            route = engine.trajectory(mask)
            self.assertEqual(tuple(route.states), orbit(engine.matrix, mask)[0])
            for variable in range(4):
                self.assertEqual(engine.first_zero(mask, variable),
                                 first_zero_oracle(engine.matrix, mask, variable))
        after = pool.stats()
        self.assertEqual(after["successor_computations"],
                         before["successor_computations"])
        self.assertEqual(after["nodes"], before["nodes"])

    def test_cycle_phases_and_huge_horizon(self):
        engine = Pool().from_matrix(((0, 0, 1), (1, 0, 0), (0, 1, 0)))
        period = (1, 2, 4)
        for mask in period:
            route = engine.trajectory(mask)
            self.assertEqual(tuple(route.cycle), period)
            self.assertEqual(route.phase, period.index(mask))
            self.assertEqual(tuple(route.states),
                             period[route.phase:] + period[:route.phase])
        steps = 10**200 + 17
        expected = repeated(((0, 0, 1), (1, 0, 0), (0, 1, 0)), (2, 5, 9), steps % 3)
        self.assertEqual(engine.apply((2, 5, 9), steps), expected)

    def test_tail_into_three_cycle_has_correct_phase(self):
        matrix = ((0, 0, 0, 0), (1, 0, 0, 1),
                  (0, 1, 0, 0), (0, 0, 1, 0))
        engine = Pool().from_matrix(matrix)
        route = engine.trajectory(1)
        self.assertEqual(tuple(route.states), (1, 2, 4, 8))
        self.assertEqual(tuple(route.prefix), (1,))
        self.assertEqual(tuple(route.cycle), (2, 4, 8))
        self.assertEqual(route.phase, 0)
        for mask in (1, 2, 4, 8):
            expected = mask
            for steps in range(16):
                self.assertEqual(engine.mask_after(mask, steps), expected)
                self.assertEqual(engine.trajectory(mask).mask_after(steps), expected)
                expected = boolean_step(matrix, expected)

    def test_segmented_suffix_views_and_numeric_universes(self):
        size = 8
        targets = (1, 2, 3, 4, 5, 5, 2, 6)
        matrix = tuple(tuple(int(targets[j] == i) for j in range(size))
                       for i in range(size))
        pool = Pool()
        engine = pool.from_matrix(matrix)
        # Later starts join already stored tails, including a tail of a tail.
        for mask in (1, 64, 128):
            route = engine.trajectory(mask)
            states, prefix = orbit(matrix, mask)
            self.assertEqual(tuple(route.states), states)
            self.assertEqual(tuple(route.prefix), states[:prefix])
            self.assertEqual(len(route.states), len(states))
            for i in range(len(states)):
                self.assertEqual(route.states[i], states[i])
                self.assertEqual(route.states[i - len(states)], states[i])
            self.assertEqual(route.states[1:-1], states[1:-1])
            with self.assertRaises(IndexError):
                _ = route.states[len(states)]
        weighted = ((0, 0, 0, 0), (7, 0, 0, 5),
                    (0, 2, 0, 0), (0, 0, 3, 0))
        engine = pool.from_matrix(weighted)
        universe = engine.universe(1)
        self.assertEqual(matrix_tuple(universe.initial_matrix), weighted)
        basis = [tuple(int(i == j) for i in range(4)) for j in range(4)]
        columns = [repeated(weighted, vector, 3) for vector in basis]
        expected_cycle = tuple(tuple(columns[j][i] for j in range(4))
                               for i in range(4))
        self.assertEqual(matrix_tuple(universe.cycle_matrix), expected_cycle)
        before = pool.stats()
        for mask in (2, 4, 8):
            universe = engine.universe(mask)
            identity = tuple(tuple(int(i == j) for j in range(4)) for i in range(4))
            self.assertEqual(matrix_tuple(universe.initial_matrix), identity)
            self.assertEqual(matrix_tuple(universe.cycle_matrix), expected_cycle)
        after = pool.stats()
        self.assertEqual(after["matrix_products"], before["matrix_products"])

    def test_zero_row_alone_is_not_a_removable_variable(self):
        engine = Pool().from_matrix(((0, 0), (5, 1)))
        self.assertEqual(tuple(engine.active), (0, 1))
        self.assertEqual(engine.apply((7, 2), 0), (7, 2))
        self.assertEqual(engine.apply((7, 2), 1), (0, 37))
        self.assertEqual(engine.apply((7, 2), 13), (0, 37))

    def test_zero_row_and_column_removal_preserves_t0(self):
        engine = Pool().from_matrix(((0, 0, 0), (0, 2, 0), (0, 0, 0)))
        self.assertEqual(tuple(engine.active), (1,))
        self.assertEqual(engine.apply((91, 3, 77), 0), (91, 3, 77))
        self.assertEqual(engine.apply((91, 3, 77), 8), (0, 768, 0))
        self.assertEqual(engine.first_zero(7, 0), 1)
        self.assertEqual(engine.first_zero(6, 0), 0)
        self.assertEqual(engine.first_zero(7, 1), None)
        self.assertEqual(engine.mask_after(7, 0), 7)
        self.assertEqual(engine.mask_after(7, 1), 2)
        pool = Pool()
        left = pool.from_matrix(((2, 0), (0, 0)))
        right = pool.from_matrix(((0, 0), (0, 2)))
        self.assertEqual(left.matrix_id, right.matrix_id)
        self.assertEqual(left.apply((3, 7), 5), (96, 0))
        self.assertEqual(right.apply((3, 7), 5), (0, 224))
        self.assertEqual(left.first_zero(3, 1), 1)
        self.assertEqual(right.first_zero(3, 0), 1)

    def test_first_zero_precedes_numeric_explosion(self):
        engine = Pool().from_matrix(((0, 0), (0, 2)))
        result = engine.evaluate((8, 3), 10**1000, stop_variable=0)
        self.assertEqual(vector_tuple(result.values), (0, 6))
        self.assertEqual(result.steps, 1)
        self.assertEqual(result.first_zero, 1)
        self.assertTrue(result.terminated)
        immediate = engine.evaluate((0, 3), 10**1000, stop_variable=0)
        self.assertEqual(vector_tuple(immediate.values), (0, 3))
        self.assertEqual(immediate.steps, 0)
        self.assertEqual(immediate.first_zero, 0)
        # A zero entry must not trigger an unrelated enormous diagonal power.
        diagonal = Pool().from_matrix(((2, 0), (0, 1)))
        self.assertEqual(diagonal.apply((0, 7), 10**300), (0, 7))
        # The zero source row leaves an exact 2x2 unipotent live kernel.
        triangular = Pool().from_matrix(((0, 0, 0), (0, 1, 1), (0, 0, 1)))
        horizon = 10**300
        self.assertEqual(triangular.apply((9, 0, 3), horizon), (0, 3 * horizon, 3))

    def test_first_zero_boundary_and_never(self):
        engine = Pool().from_matrix(((0, 0, 0), (1, 0, 0), (0, 1, 0)))
        for horizon in range(5):
            result = engine.evaluate((3, 5, 7), horizon, stop_variable=2)
            effective = min(horizon, 3)
            self.assertEqual(vector_tuple(result.values),
                             repeated(engine.matrix, (3, 5, 7), effective))
            self.assertEqual(result.steps, effective)
            self.assertEqual(result.first_zero, 3)
            self.assertEqual(result.terminated, horizon >= 3)
        growth = Pool().from_matrix(((2,),))
        self.assertIsNone(growth.first_zero(1, 0))
        self.assertEqual(growth.apply((7,), 100), (7 << 100,))
        self.assertEqual(growth.apply((0,), 10**1000), (0,))

    def test_uniform_ancestor_stop_shares_support_and_keeps_future_date(self):
        def shift(width, scale):
            return tuple(tuple(scale if i and j == i-1 else 0 for j in range(width))
                         for i in range(width))

        pool = Pool()
        for width in (5, 64, 65, 130):
            program = pool.from_matrix(shift(width, 3))
            other = pool.from_matrix(shift(width, 2))
            support = program.support
            self.assertIs(support, other.support)
            mask = (1 << width)-1
            self.assertEqual(program.first_zero(mask, width-1), width)
            if width > 64:
                # A finite date beyond the ancestor budget uses the exact graph.
                self.assertEqual(other.first_zero(mask, width-1), width)
                self.assertEqual(support.zeros[mask, width-1], width)
            else:
                self.assertEqual(other.first_zero(mask ^ 2, width-1), width-2)
                self.assertEqual(support.nodes, {})
            result = program.evaluate((1,)*width, 1, stop_variable=width-1)
            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                             ((0,)+(3,)*(width-1), 1, width, False))

        # A sparse wide support exercises the GMP/integer-mask reader, not the
        # budget fallback for the wide shifts above.
        matrix = [list(row) for row in shift(67, 3)]
        matrix[65][65] = 1
        wide = pool.from_matrix(matrix)
        self.assertIsNone(wide.first_zero((1 << 65) | (1 << 66), 66))
        self.assertEqual(wide.first_zero(1 << 66, 66), 1)
        self.assertEqual(wide.support.nodes, {})

    def test_uniform_ancestor_cap_preserves_learned_never(self):
        sizes = (5, 7, 11)
        width = 1+sum(sizes)
        matrix = [[0]*width for _ in range(width)]
        first = 1
        for size in sizes:
            matrix[0][first] = 1
            for i in range(size):
                matrix[first+(i+1)%size][first+i] = 1
            first += size
        pool = Pool()
        program = pool.from_matrix(matrix)
        mask = (1 << width)-1
        self.assertIsNone(program.first_zero(mask, 0))
        self.assertIn((mask, 0), program.support.zeros)
        self.assertIsNone(program.support.zeros[mask, 0])
        before = pool.stats()
        self.assertIsNone(program.first_zero(mask, 0))
        self.assertEqual(before['successor_computations'], pool.stats()['successor_computations'])

    def test_integer_storage_boundaries_and_overflow(self):
        boundaries = ((0, np.uint8), (255, np.uint8), (256, np.uint16),
                      (65535, np.uint16), (65536, np.uint32),
                      (2**32 - 1, np.uint32), (2**32, np.uint64),
                      (2**64 - 1, np.uint64), (2**64, object))
        for value, dtype in boundaries:
            engine = Pool().from_matrix(((value,),))
            with self.subTest(value=value):
                self.assertEqual(engine.matrix.dtype, np.dtype(dtype))
                self.assertEqual(engine.apply((value + 1,), 3),
                                 ((value + 1) * value**3,))
        for value in (200, 50000, 2**31, 2**63, 2**80):
            matrix = ((value, value), (value, value))
            engine = Pool().from_matrix(matrix)
            self.assertEqual(engine.apply((value, value), 4),
                             repeated(matrix, (value, value), 4))
            self.assertEqual(matrix_tuple(engine.power(3)),
                             ((4 * value**3, 4 * value**3),) * 2)

    def test_caches_do_not_repeat_numeric_products(self):
        pool = Pool()
        matrix = ((1, 1, 0), (0, 1, 1), (1, 0, 1))
        engine = pool.from_matrix(matrix)
        expected = repeated(matrix, (2, 3, 7), 71)
        self.assertEqual(engine.apply((2, 3, 7), 71), expected)
        before = pool.stats()
        for _ in range(4):
            self.assertEqual(engine.apply((2, 3, 7), 71), expected)
        after = pool.stats()
        self.assertEqual(after["matrix_products"], before["matrix_products"])
        self.assertGreater(after["power_hits"], before["power_hits"])

    def test_rank_one_exact_factors_and_zero_inputs(self):
        for u, v in (((1, 2, 3, 0), (1, 2, 3, 1)),
                     ((0, 1, 3, 0), (2, 1, 0, 4)),
                     ((0, 1, 3, 0), (2, 0, 0, 4))):
            matrix = tuple(tuple(a*b for b in v) for a in u)
            engine = Pool().from_matrix(matrix)
            values = (2, 3, 5, 7)
            first = matvec(matrix, values)
            factor = sum(a*b for a, b in zip(u, v))
            for steps in (0, 1, 2, 5, 101):
                expected = values if not steps else tuple(x*factor**(steps-1) for x in first)
                self.assertEqual(engine.apply(values, steps), expected)
                self.assertEqual(matvec(engine.power(steps), values), expected)
            if factor <= 1:
                horizon = 10**300
                self.assertEqual(engine.apply(values, horizon),
                                 first if factor else (0,)*4)
        growth = Pool().from_matrix(((2, 4, 0), (1, 2, 0), (0, 0, 0)))
        self.assertEqual(growth.apply((0, 0, 9), 10**300), (0, 0, 0))

    def test_public_matrices_cannot_corrupt_shared_knowledge(self):
        for value in (7, 2**100):
            pool = Pool()
            engine = pool.from_matrix(((value,),))
            exposed = engine.matrix
            try:
                exposed.flags.writeable = True
                exposed[0, 0] = 0
            except ValueError:
                pass
            self.assertEqual(matrix_tuple(engine.matrix), ((value,),))
            self.assertEqual(engine.apply((2,), 2), (2 * value**2,))

    def test_rejections_are_explicit(self):
        pool = Pool()
        for matrix in (((-1,),), ((1.5,),), ((1, 2),), ((1,), (1, 2))):
            with self.subTest(matrix=matrix), self.assertRaises((ValueError, TypeError)):
                pool.from_matrix(matrix)
        engine = pool.from_matrix(((1, 0), (0, 1)))
        for values, steps in (((1,), 1), ((1, -1), 1), ((1, 2.0), 1),
                              ((1, 2), -1), ((1, 2), 1.0), ((1, 2), True)):
            with self.subTest(values=values, steps=steps), \
                    self.assertRaises((ValueError, TypeError)):
                engine.apply(values, steps)
        for mask in (-1, 4, 1.5):
            with self.subTest(mask=mask), self.assertRaises((ValueError, TypeError)):
                engine.trajectory(mask)
        for variable in (-1, 2, 0.5):
            with self.subTest(variable=variable), self.assertRaises((ValueError, TypeError)):
                engine.first_zero(3, variable)
        guarded = encode((((0,), (1,), ()),))[0]
        delta = encode((((0, 1), (), ()),))[0]
        self.assertEqual(pool.cook(guarded).apply((5, 1)), (0, 1))
        with self.assertRaises(ValueError):
            pool.cook(delta)


if __name__ == "__main__":
    unittest.main()
