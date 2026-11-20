"""Scalar apply paths preserve the immutable program and exact values."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool, _nonzero_rows
from d0_binary import Reader
from d0_small_power import NumericLimitExceeded, numeric_budget
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power


def applied(matrix, values, steps):
    powered = binary_power(matrix, steps)
    return tuple(sum(row[j]*values[j] for j in range(len(values))) for row in powered)


class MatrixApplyPathTests(unittest.TestCase):
    def test_sparse_checked_apply_and_square_respect_exact_bit_limits(self):
        width = 16
        for coefficient in (1 << 15, 1 << 70):
            # The first row is zero, but column zero is used by another row.
            matrix = tuple(tuple(coefficient if i and j in (i, (i+5) % width) else 0
                                 for j in range(width)) for i in range(width))
            values = (coefficient,)*width
            expected = applied(matrix, values, 1)
            squared = binary_power(matrix, 2)
            for operation, output in (('apply', expected), ('power', tuple(v for row in squared for v in row))):
                bits = max(value.bit_length() for value in output)
                aggregate = sum(value.bit_length() or 1 for value in output)
                for limit, total in ((bits, aggregate), (bits-1, aggregate), (bits-2, aggregate),
                                     (bits, aggregate-1)):
                    with self.subTest(operation=operation, coefficient=coefficient, bits=limit, total=total):
                        program = Pool().from_matrix(matrix)
                        self.assertIsNone(program.kernel.scalar_rows)
                        call, args = (program.apply, (values,)) if operation == 'apply' else (program.power, (2,))
                        with numeric_budget(limit, aggregate_bits=total):
                            if limit == bits and total == aggregate:
                                actual = call(*args)
                                if operation == 'power':
                                    actual = tuple(tuple(map(int, row)) for row in actual)
                                self.assertEqual(actual, expected if operation == 'apply' else squared)
                            else:
                                with self.assertRaises(NumericLimitExceeded):
                                    call(*args)

    def test_bounded_sparse_square_indexes_three_terms_per_row(self):
        width = 24
        coefficient = 1 << 15
        matrix = tuple(tuple(coefficient if j in (i, (i+5) % width, (i+11) % width) else 0
                             for j in range(width)) for i in range(width))
        expected = binary_power(matrix, 2)
        limit = max(v.bit_length() for row in expected for v in row)
        aggregate = sum(v.bit_length() or 1 for row in expected for v in row)

        program = Pool().from_matrix(matrix)
        encoding = Reader(program.kernel.blob)
        self.assertEqual((encoding.u(), encoding.u(), encoding.u()), (width, 8, 3*width))
        self.assertIsNone(program.kernel.scalar_rows)
        with (numeric_budget(coefficient.bit_length(), aggregate_bits=aggregate),
              patch('d0._nonzero_rows', wraps=_nonzero_rows) as index,
              self.assertRaises(NumericLimitExceeded)):
            program.power(2)
        index.assert_not_called()

        with (numeric_budget(limit, aggregate_bits=aggregate),
              patch('d0._nonzero_rows', wraps=_nonzero_rows) as index):
            actual = tuple(map(tuple, program.power(2).tolist()))
        self.assertEqual(actual, expected)
        index.assert_called_once_with(program.kernel.array)

        for bits, total in ((limit-1, aggregate), (limit, aggregate-1)):
            with (self.subTest(bits=bits, aggregate=total),
                  numeric_budget(bits, aggregate_bits=total)):
                for prepared in (program, Pool().from_matrix(matrix)):
                    with self.assertRaises(NumericLimitExceeded):
                        prepared.power(2)

    def test_medium_dense_integer_product_keeps_exact_rows(self):
        width = 24
        a = tuple(tuple((1 << 420)+(i+1)*(j+2) for j in range(width))
                  for i in range(width))
        b = tuple(tuple((1 << 459)+(2*i+1)*(3*j+2) for j in range(width))
                  for i in range(width))
        expected = tuple(tuple(sum(a[i][k]*b[k][j] for k in range(width)) for j in range(width))
                         for i in range(width))
        for backend in (None, False):
            with self.subTest(backend=backend), patch('d0._MPZ_ARRAY', backend):
                pool = Pool()
                product = pool._matrix(a).product(pool._matrix(b))
                self.assertEqual(tuple(map(tuple, product.array.tolist())), expected)

    def test_native_wide_rows_and_fallback_keep_exact_carries(self):
        width = 8
        for coefficient in (1 << 59, 1 << 63):
            matrix = tuple(tuple(coefficient+(2*i+3*j)%7 for j in range(width))
                           for i in range(width))
            values = tuple((1 << 63)+5*i for i in range(width))
            expected = applied(matrix, values, 1)
            with self.subTest(coefficient=coefficient), Native('--in-process', '--unbounded') as native:
                identifier = native.matrix(matrix)
                self.assertEqual(native.apply(identifier, values, 1), expected)
                self.assertEqual(native.apply(identifier, values, 1), expected)
            if expected[0].bit_length() > 128:
                with Native('--in-process', '--max-bits', '128') as native:
                    identifier = native.matrix(matrix)
                    request = ' '.join(map(str, ('apply', identifier, 1, width, *values)))
                    self.assertIn('limite numerico', native.request(request, allow_error=True)['error'])

    def test_wide_live_binary_matrix_keeps_its_nonpermutation_dynamics(self):
        width = 17
        matrix = tuple(tuple(int(j == i or j == (i+1) % width)
                             for j in range(width)) for i in range(width))
        values = tuple(i if i % 3 else 0 for i in range(width))
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'live-binary.sqlite3'
            pool = Pool()
            program = pool.from_matrix(matrix)
            for steps in (1, 2, 5):
                self.assertEqual(program.apply(values, steps), applied(matrix, values, steps))
                self.assertIsNone(program.kernel.transient)
            pool.save(path)
            with Native() as native:
                native.request('load '+str(path))
                self.assertEqual(native.apply(native.matrix(matrix), values, 7),
                                 applied(matrix, values, 7))
                native.request('save '+str(path))
            program = Pool(path).from_matrix(matrix)
            self.assertEqual(program.apply(values, 9), applied(matrix, values, 9))
            self.assertIsNone(program.kernel.transient)

    def test_wide_permutation_keeps_cycles_instead_of_exponent_powers(self):
        lengths = (17, 19)
        width = sum(lengths)+1
        successor = list(range(width))
        start = 0
        for length in lengths:
            for i in range(start, start+length):
                successor[i] = start+(i-start+1) % length
            start += length
        matrix = tuple(tuple(int(i < width-1 and j == successor[i]) for j in range(width))
                       for i in range(width))
        values = tuple((1 << 257)+i if i % 4 else 0 for i in range(width-1))+(17,)
        pool = Pool()
        program = pool.from_matrix(matrix)
        mask = sum(1 << i for i, value in enumerate(values) if value)
        for steps in (0, 1, 17, 129, (1 << 128)+31):
            expected = list(values)
            start = 0
            for length in lengths:
                for i in range(start, start+length):
                    expected[i] = values[start+(i-start+steps) % length]
                start += length
            if steps:
                expected[-1] = 0
            expected = tuple(expected)
            self.assertEqual(program.apply(values, steps), expected)
            self.assertEqual(program.mask_after(mask, steps),
                             sum(1 << i for i, value in enumerate(expected) if value))
        states = [values]
        for _ in range(19):
            states.append(applied(matrix, states[-1], 1))
        for variable in range(width):
            expected = next((t for t, state in enumerate(states) if not state[variable]), None)
            self.assertEqual(program.first_zero(mask, variable), expected)
        self.assertEqual(program.support.nodes, {})
        self.assertEqual(pool.stats()['matrix_products'], 0)
        self.assertEqual(len(pool._matrices), 1)

    def test_weighted_permutation_support_keeps_its_numeric_weights(self):
        lengths = (17, 19)
        last = sum(lengths)
        sources = tuple((i+1) % 17 for i in range(17))+tuple(17+(i+1) % 19 for i in range(19))+(last,)
        matrix = tuple(tuple((2 if i == last else 1) if j == source else 0
                             for j in range(last+1)) for i, source in enumerate(sources))
        values = tuple(i+1 if i < 17 or i % 3 else 0 for i in range(last))+(0,)
        positive = values[:-1]+(7,)
        steps = (1 << 4096)+31
        expected = tuple(values[(i+steps) % 17] for i in range(17))+tuple(
            values[17+(i+steps) % 19] for i in range(19))+(0,)
        mask = sum(1 << i for i, value in enumerate(positive) if value)
        expected_mask = (1 << last) | sum(1 << i for i, value in enumerate(expected) if value)
        pool = Pool()
        program = pool.from_matrix(matrix)
        with patch.object(type(program.support), '_populate', side_effect=AssertionError('joint orbit')):
            self.assertEqual(program.apply(values, steps), expected)
            self.assertEqual(program.apply(positive, 5), applied(matrix, positive, 5))
            self.assertEqual(program.mask_after(mask, steps), expected_mask)
            self.assertIsNone(program.first_zero(mask, 0))
        with Native() as native:
            identifier = native.matrix(matrix)
            self.assertEqual(native.apply(identifier, values, steps), expected)
            self.assertEqual(native.apply(identifier, positive, 5), applied(matrix, positive, 5))
            self.assertEqual(native.request(f'mask {identifier} {mask} {steps}')['mask'], expected_mask)
            self.assertEqual(native.request(f'firstzero {identifier} {mask} 0')['step'], None)

    def test_wide_rotation_word_uses_its_exact_finite_prefix(self):
        from test_d0 import literal

        lengths = (17, 19)
        word, cycles = [], []
        at = 0
        for length in lengths:
            cycle = tuple(range(at, at+length))
            scratch = at+length
            word.append(((at,), (), (scratch,)))
            word.extend(((i+1,), (), (i,)) for i in range(at, scratch-1))
            word.append(((scratch,), (), (scratch-1,)))
            cycles.append(cycle)
            at = scratch+1
        values = tuple(i+1 if i % 3 else 0 for i in range(at))
        first = literal(word, values)
        pool = Pool()
        program = pool._cook_rows(word, width=at)
        mask = sum(1 << i for i, value in enumerate(values) if value)
        for steps in (1, 2, 17, (1 << 128)+31):
            expected = list(first)
            for cycle in cycles:
                for position, variable in enumerate(cycle):
                    expected[variable] = first[cycle[(position+steps-1) % len(cycle)]]
            self.assertEqual(program.apply(values, steps), tuple(expected))
            self.assertEqual(program.mask_after(mask, steps),
                             sum(1 << i for i, value in enumerate(expected) if value))
        states = [values]
        for _ in range(20):
            states.append(literal(word, states[-1]))
        for variable in range(at):
            expected = next((t for t, state in enumerate(states) if not state[variable]), None)
            self.assertEqual(program.first_zero(mask, variable), expected)
        self.assertEqual(program.support.nodes, {})

    def test_long_transient_into_wide_permutation_avoids_joint_orbit(self):
        lengths, tail = (17, 19, 23), 5
        stable = sum(lengths)
        width = stable+tail
        predecessors, cycles = [], []
        for length in lengths:
            start = len(predecessors)
            cycles.append(range(start, start+length))
            predecessors.extend((start+(i+1) % length,) for i in range(length))
        predecessors[0] += (stable,)
        predecessors.extend((i+1,) for i in range(stable, width-1))
        predecessors.append(())
        matrix = tuple(tuple(int(j in row) for j in range(width)) for row in predecessors)
        values = tuple(i+1 if i < lengths[0] or i >= stable or i % 3 else 0
                       for i in range(width))
        states = [values]
        for _ in range(tail):
            states.append(tuple(sum(states[-1][j] for j in row) for row in predecessors))
        exponent = (1 << 4096)+31
        expected = list(states[-1])
        for cycle in cycles:
            for i, coordinate in enumerate(cycle):
                expected[coordinate] = states[-1][cycle[(i+exponent-tail) % len(cycle)]]
        expected = tuple(expected)
        mask = sum(1 << i for i, value in enumerate(values) if value)
        pool = Pool()
        program = pool.from_matrix(matrix)
        with patch.object(type(program.support), '_populate', side_effect=AssertionError('joint orbit')):
            for steps, output in ((2, states[2]), (exponent, expected)):
                self.assertEqual(program.apply(values, steps), output)
                self.assertEqual(program.mask_after(mask, steps),
                                 sum(1 << i for i, value in enumerate(output) if value))
            self.assertIsNone(program.first_zero(mask, 0))
            self.assertEqual(program.first_zero(mask, stable), tail)
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'long-transient.sqlite3'
            pool.save(path)
            with Native() as native:
                native.request('load '+str(path))
                self.assertEqual(native.apply(native.matrix(matrix), values, exponent), expected)
                native.request('save '+str(path))
            self.assertEqual(Pool(path).from_matrix(matrix).apply(values, exponent), expected)

    def test_native_date_leaves_a_nonpermutation_prefix_uncooked(self):
        stable, tail = 19, 9
        width = stable+tail
        rows = [(i, (i+1) % stable) for i in range(stable)]
        rows.extend((i+1,) for i in range(stable, width-1))
        rows.append(())
        matrix = tuple(tuple(int(j in row) for j in range(width)) for row in rows)
        mask = (1 << width)-1
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'uncooked-prefix.sqlite3'
            with Native() as native:
                identifier = native.matrix(matrix)
                for _ in range(2):
                    self.assertEqual(native.request(f'firstzero {identifier} {mask} {stable}')['step'], tail)
                native.request('save '+str(path))
            program = Pool(path).from_matrix(matrix)
            self.assertEqual(program.kernel.transient, (tail, tuple(range(stable)), None, None))
            self.assertEqual(program.apply((1,)*width, tail), (1 << tail,)*stable+(0,)*tail)

    def test_random_inputs_preserve_program_and_support(self):
        rng = Random(20261022127)
        for _ in range(256):
            width = rng.randrange(1, 9)
            matrix = tuple(tuple(rng.randrange(4) if rng.randrange(4) else 0
                                 for _ in range(width)) for _ in range(width))
            values = tuple(rng.getrandbits(rng.choice((0, 4, 257))) for _ in range(width))
            program = Pool().from_matrix(matrix)
            identity = program.matrix_id, program.support_id
            before = tuple(tuple(map(int, row)) for row in program.matrix)
            for steps in (0, 1, 2, 17):
                self.assertEqual(program.apply(values, steps), applied(matrix, values, steps))
                self.assertEqual((program.matrix_id, program.support_id), identity)
                self.assertEqual(tuple(tuple(map(int, row)) for row in program.matrix), before)

    def test_binomial_and_primitive_rank_readers(self):
        for matrix in (((1, 2, 0), (0, 1, 0), (0, 0, 1)),
                       ((1, 2, 0), (0, 1, 3), (0, 0, 1)),
                       ((1, 0, 0), (2, 1, 0), (0, 3, 1))):
            program = Pool().from_matrix(matrix)
            for values in ((0, 0, 0), (17, 0, 0), (0, 0, 23), (1 << 257, 17, 23)):
                for steps in (0, 1, 2, 129):
                    self.assertEqual(program.apply(values, steps), applied(matrix, values, steps))
        for width in (5, 8, 16):
            u = tuple(i+2 if i % 3 else 0 for i in range(width))
            v = tuple((1 << 257)+i for i in range(width))
            matrix = tuple(tuple(x*y for y in v) for x in u)
            values = tuple(i+1 for i in range(width))
            trace = sum(x*y for x, y in zip(u, v))
            total = sum(x*y for x, y in zip(v, values))
            program = Pool().from_matrix(matrix)
            for steps in (1, 2, 17, 129):
                scale = total*pow(trace, steps-1)
                self.assertEqual(program.apply(values, steps), tuple(scale*x for x in u))

    def test_sqlite_keeps_hot_rank_and_binomial_metadata(self):
        matrices = (((1, 2, 0), (0, 1, 3), (0, 0, 1)),
                    tuple(tuple((i+1)*(j+1) for j in range(8)) for i in range(8)),
                    ((2, 1, 0), (1, 1, 1), (0, 0, 0)))
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'apply-paths.sqlite3'
            pool = Pool()
            for matrix in matrices:
                x = tuple(range(11, 11+len(matrix)))
                self.assertEqual(pool.from_matrix(matrix).apply(x, 129), applied(matrix, x, 129))
            pool.save(path)
            with Native() as native:
                native.request('load '+str(path))
                for matrix in matrices:
                    x = tuple(range(17, 17+len(matrix)))
                    self.assertEqual(native.apply(native.matrix(matrix), x, 137), applied(matrix, x, 137))
                native.request('save '+str(path))
            loaded = Pool(path)
            for matrix in matrices:
                x = tuple(range(23, 23+len(matrix)))
                program = loaded.from_matrix(matrix)
                self.assertEqual(program.apply(x, 145), applied(matrix, x, 145))
                known = len(loaded._matrices)
                self.assertEqual(program.apply(x, 145), applied(matrix, x, 145))
                self.assertEqual(len(loaded._matrices), known)


if __name__ == '__main__':
    unittest.main()
