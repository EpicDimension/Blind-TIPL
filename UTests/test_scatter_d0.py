"""Exact column-map prefixes, their negative cache, and portable snapshots."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
from contextlib import closing
import json
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import d0_binary as binary
from d0 import Pool
from d0_hot import scatter, validate_scatter
from test_d0_sqlite import Native


BUILD = Path(__file__).resolve().parents[1]/'build'


def rows(destination):
    return tuple(tuple(int(target == i) for target in destination)
                 for i in range(len(destination)))


def repeated(matrix, values, steps):
    for _ in range(steps):
        values = tuple(sum(c*v for c, v in zip(row, values)) for row in matrix)
    return values


class _Files(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)


class ScatterTests(_Files):
    def test_random_functional_prefixes(self):
        randomizer = random.Random(8871)
        for n in (8, 9, 16, 33):
            for _ in range(20):
                # A dead chain guarantees a transient; the remainder includes
                # merging paths and may contain arbitrary cycles.
                destination = [-1]+list(range(0, n//2-1))
                destination.extend(randomizer.randrange(-1, n) for _ in range(n-len(destination)))
                raw = rows(destination)
                pool = Pool()
                matrix = pool._matrix(raw)
                values = tuple(randomizer.getrandbits(129) if randomizer.randrange(3) else 0
                               for _ in range(n))
                for steps in (0, 1, 2, 3, n//2-1, n//2, n+1):
                    self.assertEqual(matrix.apply(values, steps), repeated(raw, values, steps))
                plan = scatter(matrix)
                for steps in (2, 5, n+3):
                    self.assertEqual(plan.apply(values, steps), repeated(raw, values, steps))

    def test_short_chain_does_not_cook_reduced_matrices(self):
        pool = Pool()
        matrix = pool._matrix(rows(tuple(range(1, 64))+(-1,)))
        values = tuple(range(1, 65))
        self.assertEqual(matrix.apply(values, 62), (0,)*62+(1, 2))
        self.assertEqual(len(pool._matrices), 1)
        self.assertIsNotNone(matrix.scatter)
        self.assertEqual(matrix.scatter.squares[0], matrix.scatter.destination)
        self.assertEqual(tuple(matrix.scatter.powers), (62,))
        with patch.object(type(matrix), 'dot', side_effect=AssertionError('warm matvec')):
            self.assertEqual(matrix.apply(values, 62), (0,)*62+(1, 2))

    def test_rejected_profiles_are_cached(self):
        for mode in ('weight', 'fanout'):
            raw = [list(row) for row in rows(tuple(range(1, 12))+(-1,))]
            raw[3][2] = 2 if mode == 'weight' else 1
            if mode == 'fanout':
                raw[4][2] = 1
            matrix = Pool()._matrix(tuple(map(tuple, raw)))
            values = tuple(range(12))
            self.assertEqual(matrix.apply(values, 3), repeated(raw, values, 3))
            self.assertIs(matrix.scatter, False)
            with patch('d0_hot.scatter', side_effect=AssertionError('rechecking rejection')):
                self.assertEqual(matrix.apply(values, 3), repeated(raw, values, 3))

    def test_snapshot_merge_and_recovery(self):
        raw = rows(tuple(range(1, 32))+(-1,))
        with tempfile.TemporaryDirectory(dir=BUILD, prefix='scatter sqlite ') as directory:
            path = Path(directory)/'cache.sqlite'
            pool = Pool()
            matrix = pool._matrix(raw)
            matrix.apply(tuple(range(32)), 3)
            pool.save(path)
            other = Pool()
            second = other._matrix(raw)
            second.apply(tuple(range(32)), 29)
            other.save(path)
            restored = Pool(path)
            recovered = restored._matrix(raw)
            self.assertEqual(set(recovered.scatter.powers), {3, 29})
            self.assertEqual(len(recovered.scatter.squares), 5)
            values = tuple(1 << (100+i) for i in range(32))
            with patch.object(type(recovered), 'dot', side_effect=AssertionError('recovered matvec')):
                self.assertEqual(recovered.apply(values, 29), repeated(raw, values, 29))
            with closing(sqlite3.connect(path)) as connection:
                record = connection.execute('SELECT value FROM d0_entries WHERE slot=99').fetchone()[0]
            self.assertEqual(binary.tree_unpack(record), recovered.scatter.snapshot())

    def test_corrupt_summaries_rejected(self):
        matrix = Pool()._matrix(rows(tuple(range(1, 12))+(-1,)))
        matrix.apply(tuple(range(12)), 7)
        good = matrix.scatter.snapshot()
        bad_base = (0,)+good[1][1:]
        bad_square = (tuple([-1]*12),)+good[2][1:]
        bad_powers = ((7, tuple([-1]*12)),)
        for record in ((1, bad_base, good[2], good[3]),
                       (1, good[1], bad_square, good[3]),
                       (1, good[1], good[2], bad_powers),
                       (1, None, (), ()),
                       (1, good[1], good[2], ((12, good[1]),))):
            with self.assertRaises(ValueError):
                validate_scatter(matrix, record)
        with patch.object(type(matrix), 'apply', side_effect=AssertionError('query replay')):
            self.assertEqual(validate_scatter(matrix, good).snapshot(), good)


class NativeScatterTests(_Files):
    def test_valid_extra_squares_survive_recovery(self):
        raw = rows(tuple(range(1, 12))+(-1,))
        pool = Pool()
        matrix = pool._matrix(raw)
        matrix.apply(tuple(range(12)), 3)
        snapshot = matrix.scatter.snapshot()
        last = snapshot[2][-1]
        extra = tuple(last[j] if j >= 0 else -1 for j in last)
        record = snapshot[:2]+(snapshot[2]+(extra,), snapshot[3])
        self.assertEqual(validate_scatter(matrix, record).snapshot(), record)
        with tempfile.TemporaryDirectory(dir=BUILD, prefix='scatter extra ') as directory:
            path, reverse = Path(directory)/'extra.sqlite', Path(directory)/'reverse.sqlite'
            pool.save(path)
            with closing(sqlite3.connect(path)) as connection:
                connection.execute('UPDATE d0_entries SET value=? WHERE slot=99', (binary.tree_pack(record),))
                connection.commit()
            with Native() as native:
                native.request('load '+json.dumps(path.as_posix()))
                native.request('save '+json.dumps(reverse.as_posix()))
            restored = Pool(reverse)
            self.assertEqual(restored._matrix(raw).scatter.snapshot(), record)

    def test_disjoint_power_union_and_negative_descriptor(self):
        raw = rows(tuple(range(1, 16))+(-1,))
        rejected = [list(row) for row in raw]
        rejected[4][2] = 1
        rejected = tuple(map(tuple, rejected))
        values = tuple((1 << 129)+i for i in range(16))
        with tempfile.TemporaryDirectory(dir=BUILD, prefix='scatter union ') as directory:
            path = Path(directory)/'mixed.sqlite'
            reverse = Path(directory)/'native.sqlite'
            pool = Pool()
            pool.from_matrix(raw).apply(values, 3)
            pool.from_matrix(rejected).apply(values, 3)
            pool.save(path)
            with Native() as native:
                handle = native.matrix(raw)
                self.assertEqual(native.apply(handle, values, 13), repeated(raw, values, 13))
                # The native engine has learned different exponents without
                # first loading the Python snapshot.
                native.request('save '+json.dumps(path.as_posix()))
            with Native() as native:
                native.request('load '+json.dumps(path.as_posix()))
                native.request('save '+json.dumps(reverse.as_posix()))
            restored = Pool(reverse)
            matrix = restored._matrix(raw)
            self.assertEqual(set(matrix.scatter.powers), {3, 13})
            self.assertIs(restored._matrix(rejected).scatter, False)
            with patch.object(type(matrix), 'dot', side_effect=AssertionError('recovered matvec')):
                for steps in (3, 13):
                    self.assertEqual(matrix.apply(values, steps), repeated(raw, values, steps))

    def test_descriptor_edge_cases_rejected_by_both_backends(self):
        raw = rows(tuple(range(1, 12))+(-1,))
        pool = Pool()
        pool.from_matrix(raw).apply(tuple(range(12)), 7)
        pool.from_matrix(tuple(tuple(int(i == j) for j in range(12)) for i in range(12)))
        pool.from_matrix(((0, 1), (0, 0)))
        with tempfile.TemporaryDirectory(dir=BUILD, prefix='scatter invalid ') as directory:
            path = Path(directory)/'invalid.sqlite'
            pool.save(path)
            with closing(sqlite3.connect(path)) as connection:
                owner, blob = connection.execute('SELECT owner,value FROM d0_entries WHERE slot=99').fetchone()
                support = connection.execute('SELECT id FROM d0_objects WHERE kind=2 LIMIT 1').fetchone()[0]
                objects = connection.execute('SELECT id,data FROM d0_objects WHERE kind=1').fetchall()
                identity = next(identifier for identifier, data in objects
                                if binary.matrix_unpack(data) == tuple(tuple(int(i == j) for j in range(12)) for i in range(12)))
                tiny = next(identifier for identifier, data in objects if len(binary.matrix_unpack(data)) == 2)
            good = binary.tree_unpack(blob)
            variants = [
                (owner, (1, good[1], good[2], ((0, good[1]),))),
                (owner, (1, good[1], good[2], ((1, good[1]),))),
                (owner, (1, good[1], (), good[3])),
                (owner, (1, good[1], good[2][:-1], good[3])),
                (owner, (1, good[1], good[2]+((-1,)*12,), good[3])),
                (owner, (1, good[1], good[2], good[3]+good[3])),
                (owner, (1, None, (), ())),
                (support, good), (identity, good), (tiny, good),
                (owner, (1, (-2,)+good[1][1:], good[2], good[3])),
            ]
            with Native() as native:
                for target, record in variants:
                    with closing(sqlite3.connect(path)) as connection:
                        connection.execute('DELETE FROM d0_entries WHERE slot=99')
                        connection.execute('INSERT INTO d0_entries VALUES(?,99,?,?)',
                                           (target, b'', binary.tree_pack(record)))
                        connection.commit()
                    with self.assertRaises(ValueError):
                        Pool(path)
                    response = native.request('load '+json.dumps(path.as_posix()), allow_error=True)
                    self.assertIn('error', response, record)


if __name__ == '__main__':
    unittest.main()
