"""Shared legacy scalar banks retain exact signed rows and stable SQLite data."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from d0 import Pool
from d0_binary import matrix_pack, uint, vector
from d0_small_power import legacy_profile, restore_legacy_ladders, validate_legacy_ladder
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power


def square(key, values):
    # Independent convolution and long division, in ascending monomial order.
    width = key[0]
    source = values[::-1] if width == 2 else values
    modulus = (-key[2], key[1]) if width == 2 else (key[3], -key[2], key[1])
    full = [0]*(2*width-1)
    for i, x in enumerate(source):
        for j, y in enumerate(source):
            full[i+j] += x*y
    for degree in range(len(full)-1, width-1, -1):
        for j, c in enumerate(modulus):
            full[degree-width+j] += full[degree]*c
    result = tuple(full[:width])
    return result[::-1] if width == 2 else result


def matrices(width):
    if width == 2:
        return tuple(((2, j), (0, 3)) for j in (1, 2, 3))
    return tuple(((2, j, j+1), (0, 3, j+2), (0, 0, 5)) for j in (1, 2, 3))


class LegacyLadderTests(unittest.TestCase):
    def test_large_misses_share_without_retaining_small_groups(self):
        for width in (2, 3):
            pool = Pool()
            owners = [pool._matrix(matrix) for matrix in matrices(width)]
            values = tuple(range(11, 11+width))
            for owner in owners:
                owner.apply(values, 17)
            self.assertFalse(getattr(pool, '_legacy_ladders', None))
            for owner in owners:
                owner.apply(values, 4096)
            bank = owners[0].coefficient_squares
            self.assertTrue(all(owner.coefficient_squares is bank for owner in owners))
            owners[-1].apply(values, 8192)
            for owner in owners:
                self.assertIs(owner.coefficient_squares, bank)
                for previous, current in zip(bank, bank[1:]):
                    self.assertEqual(square(legacy_profile(owner), previous), current)
                expected = binary_power(tuple(tuple(map(int, row)) for row in owner.array), 129)
                self.assertEqual(owner.apply(values, 129), tuple(sum(row[j]*values[j] for j in range(width))
                                                                 for row in expected))

    def test_signed_validation_and_late_corruption_are_atomic(self):
        rng = Random(20261022139)
        for width in (2, 3):
            for _ in range(64):
                key = ((2, rng.randrange(20), rng.randrange(-100, 101)) if width == 2 else
                       (3, rng.randrange(20), rng.randrange(-100, 101), rng.randrange(-100, 101)))
                rows = [(1, 0) if width == 2 else (0, 1, 0)]
                for _ in range(8):
                    rows.append(square(key, rows[-1]))
                validate_legacy_ladder(key, rows)
                changed = rows[:]
                changed[-1] = tuple(v+int(i == width-1) for i, v in enumerate(changed[-1]))
                with self.assertRaises(ValueError):
                    validate_legacy_ladder(key, changed)
            pool = Pool()
            owners = [pool._matrix(matrix) for matrix in matrices(width)]
            owners[0].apply((1,)*width, 4096)
            bank = owners[0].coefficient_squares
            before = tuple(bank)
            tail = list(bank)
            for _ in range(2):
                tail.append(square(legacy_profile(owners[0]), tail[-1]))
            tail[-1] = tuple(v+int(i == 0) for i, v in enumerate(tail[-1]))
            prior = owners[1].coefficient_squares
            with self.assertRaises(ValueError):
                restore_legacy_ladders(pool, ((owners[1], tail),))
            self.assertIs(owners[1].coefficient_squares, prior)
            self.assertEqual(tuple(bank), before)

    def test_sqlite_representative_is_stable_and_checks_the_whole_tail(self):
        for width in (2, 3):
            with TemporaryDirectory(dir=BUILD) as folder:
                first, second = (Path(folder)/name for name in ('first.db', 'second.db'))
                pool = Pool()
                owners = [pool._matrix(matrix) for matrix in sorted(matrices(width), key=matrix_pack)]
                if width == 3:
                    owners[0].apply((1,)*width, 17)
                owners[-1].apply((1,)*width, 4096)
                pool.save(first)
                loaded = Pool(first)
                bank = loaded._matrix(tuple(tuple(map(int, row)) for row in owners[0].array)).coefficient_squares
                # Every pair base is declared. An unused three-variable
                # Matrix still has its constructor's pair marker, which is
                # not a triple bank and is deliberately absent from slot4.
                declared = owners if width == 2 else (owners[0], owners[-1])
                for original in declared:
                    matrix = tuple(tuple(map(int, row)) for row in original.array)
                    self.assertIs(loaded._matrix(matrix).coefficient_squares, bank)
                if width == 3:
                    middle = loaded._matrix(tuple(tuple(map(int, row)) for row in owners[1].array))
                    self.assertEqual(middle.coefficient_squares, ((1, 0),))
                loaded.save(second)
                snapshots = []
                for path in (first, second):
                    conn = sqlite3.connect(path)
                    try:
                        snapshots.append(tuple(conn.execute('SELECT o.data,e.key,e.value FROM d0_entries e '
                            'JOIN d0_objects o ON o.id=e.owner WHERE e.slot=4 ORDER BY o.data,e.key')))
                    finally:
                        conn.close()
                self.assertEqual(snapshots[0], snapshots[1])
                with Native() as native:
                    native.request('load '+str(first))
                    for matrix in matrices(width):
                        values = tuple(range(17, 17+width))
                        self.assertEqual(native.apply(native.matrix(matrix), values, 4233),
                                         loaded.from_matrix(matrix).apply(values, 4233))
                conn = sqlite3.connect(first)
                try:
                    owner = conn.execute('SELECT id FROM d0_objects WHERE kind=1 AND data=?',
                                         (owners[0].blob,)).fetchone()[0]
                    changed = tuple(v+int(i == 0) for i, v in enumerate(bank[-1]))
                    conn.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=4 AND key=?',
                                 (vector(changed), owner, uint(len(bank)-1)))
                    conn.commit()
                finally:
                    conn.close()
                with self.assertRaises(ValueError):
                    Pool(first)


if __name__ == '__main__':
    unittest.main()
