"""Intrinsic A**1 stays declarative; unused result matrices need no map entry."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing
import sqlite3
import unittest

from d0 import Pool
from d0_binary import natural, uint, matrix_pack, matrix_unpack, tree_unpack
from d0_journal import Journal
from d0_sqlite import checkpoint
from test_d0 import matrix_tuple
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power, rows


class PowerBaseCacheTests(unittest.TestCase):
    def test_lazy_base_keeps_hits_and_period_three(self):
        pool = Pool()
        owner = pool._matrix(((2, 1), (1, 1)))
        self.assertFalse(owner.powers)
        before = dict(pool._stats)
        self.assertIs(owner.power(1), owner)
        self.assertEqual(pool._stats['power_hits'], before['power_hits']+1)
        self.assertEqual(pool._stats['power_misses'], before['power_misses'])
        result = owner.power(17)
        self.assertIs(owner.powers[1], owner)
        self.assertFalse(result.powers)
        self.assertIs(owner.power(17), result)
        for matrix in (((1, 0), (0, 1)), ((0, 0), (0, 0)),
                       ((1, 7), (0, 0)), ((1, 0, 0), (2, 0, 0), (0, 0, 0))):
            fixed = pool._matrix(matrix)
            self.assertIs(fixed.powers[1], fixed)
            self.assertIs(fixed.power(129), fixed)
        cycle = ((0, 1, 0), (0, 0, 1), (1, 0, 0))
        owner = pool._matrix(cycle)
        self.assertFalse(owner.powers)
        self.assertIs(owner.power(4), owner)
        self.assertIs(owner.power(7), owner)
        self.assertIs(owner.powers[1], owner)
        for count in (0, 2, 3, 129):
            self.assertEqual(rows(owner.power(count)), binary_power(cycle, count))

    def test_sqlite_declares_unused_base_without_retaining_it(self):
        untouched = ((11, 17), (23, 29))
        queried = ((2, 1), (1, 1))
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'lazy-base.sqlite3'
            pool = Pool()
            pool._matrix(untouched)
            pool._matrix(queried).power(17)
            pool.save(path)
            loaded = Pool(path)
            self.assertFalse(loaded._matrix(untouched).powers)
            self.assertIs(loaded._matrix(queried).powers[1], loaded._matrix(queried))
            with Native() as native:
                native.request('load '+str(path))
                x = (31, 37)
                self.assertEqual(native.apply(native.matrix(queried), x, 129),
                                 loaded.from_matrix(queried).apply(x, 129))
                native.request('save '+str(path))
            recovered = Pool(path)
            self.assertFalse(recovered._matrix(untouched).powers)
            self.assertEqual(rows(recovered._matrix(queried).power(17)), binary_power(queried, 17))
            conn = sqlite3.connect(path)
            try:
                matrices = {tuple(tuple(row) for row in matrix_unpack(payload)): identity
                            for identity, payload in conn.execute('SELECT id,data FROM d0_objects WHERE kind=1')}
                # Even an entry omitted from RAM must be validated before it
                # is discarded: a wrong A**1 cannot silently pass the loader.
                conn.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=1 AND key=?',
                             (uint(matrices[queried]), matrices[untouched], natural(1)))
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(ValueError):
                Pool(path)

    def test_incremental_checkpoints_keep_canonical_scalar_ladders(self):
        cases = (
            (4, ((0, 1), (1, 1)), ((1, 1), (1, 0)), 4096, 8192),
            (4, ((1, 1, 1), (1, 0, 0), (0, 1, 0)),
             ((0, 1, 0), (0, 0, 1), (1, 1, 1)), 4096, 8192),
            (141, ((0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1), (1, 1, 0, 0)),
             ((0, 0, 1, 1), (1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0)), 1024, 2048),
        )

        def snapshot(path):
            with closing(sqlite3.connect(path)) as sql:
                tables = ('d0_meta', 'd0_objects', 'd0_entries', 'd0_programs',
                          'd0_guard_programs', 'l0_programs', 'l0_runtime')
                return {table: sorted(sql.execute(f'SELECT * FROM {table}')) for table in tables
                        if sql.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone()}

        for slot, matrix, conjugate, first, later in cases:
            with self.subTest(width=len(matrix)), TemporaryDirectory(dir=BUILD) as folder:
                path = Path(folder)/'scalar-ladder.sqlite3'
                smaller, larger = sorted((matrix, conjugate), key=matrix_pack)
                pool = Pool()
                pool._journal = Journal(True)

                def checkpoint_and_check():
                    self.assertFalse(checkpoint(pool, path)['fallback'])
                    before = snapshot(path)
                    pool.save(path)
                    self.assertEqual(snapshot(path), before)

                def ladder_length(matrix):
                    with closing(sqlite3.connect(path)) as sql:
                        values = list(sql.execute('SELECT e.value FROM d0_entries e JOIN d0_objects o '
                                                  'ON o.id=e.owner WHERE o.kind=1 AND o.data=? AND e.slot=?',
                                                  (matrix_pack(matrix), slot)))
                    return (len(tree_unpack(values[0][0])[3]) if slot == 141 else len(values))

                original = pool.from_matrix(larger)
                self.assertEqual(matrix_tuple(original.power(first)), binary_power(larger, first))
                checkpoint_and_check()
                length = first.bit_length()
                self.assertEqual(ladder_length(larger), length)

                replacement = pool.from_matrix(smaller)
                if slot == 141 or len(smaller) == 3:
                    replacement.power(first if slot == 141 else 5)
                checkpoint_and_check()
                self.assertEqual(ladder_length(smaller), length)

                self.assertEqual(matrix_tuple(original.power(later)), binary_power(larger, later))
                checkpoint_and_check()
                self.assertEqual(ladder_length(smaller), later.bit_length())
                self.assertEqual(checkpoint(pool, path)['written_bytes'], 0)
                with Native() as native:
                    native.request('load '+str(path))
                    for matrix in (smaller, larger):
                        identifier = native.matrix(matrix)
                        expected = binary_power(matrix, later)
                        self.assertEqual(matrix_tuple(native.request(f'power {identifier} {later}')['matrix']), expected)


if __name__ == '__main__':
    unittest.main()
