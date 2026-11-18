"""Input projection preserves every reachable coordinate and old SQLite data."""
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
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power, rows


def reachable(matrix, mask):
    reached = {i for i in range(len(matrix)) if mask >> i & 1}
    pending = list(reached)
    for j in pending:
        for i in range(len(matrix)):
            if matrix[i][j] and i not in reached:
                reached.add(i)
                pending.append(i)
    return tuple(sorted(reached))


class MatrixProjectPathTests(unittest.TestCase):
    def test_connected_matrix_shares_one_projection_across_input_masks(self):
        width = 8
        matrix = tuple(tuple(int(j in (i, (i+1) % width)) for j in range(width))
                       for i in range(width))
        owner = Pool()._matrix(matrix)
        for mask in range(1, 1 << width):
            values = tuple(i+1 if mask & (1 << i) else 0 for i in range(width))
            indices, projected, selected = owner.project(values)
            self.assertEqual(indices, tuple(range(width)))
            self.assertIs(projected, owner)
            self.assertIs(selected, values)
        self.assertEqual(tuple(owner.projections), ((1 << width)-1,))

    def test_all_small_masks_and_wide_sparse_inputs_are_immutable(self):
        rng = Random(202610224)
        for n in range(17):
            for _ in range(4):
                matrix = tuple(tuple(rng.randrange(4) if not rng.randrange(4) else 0
                                     for _ in range(n)) for _ in range(n))
                owner = Pool()._matrix(matrix)
                masks = (range(1 << n) if n <= 6 else
                         (0, (1 << n)-1, *(1 << i for i in range(n)),
                          *(rng.randrange(1 << n) for _ in range(32))))
                for mask in masks:
                    expected = reachable(matrix, mask)
                    for bits in (4, 257):
                        values = tuple((1 << bits)+i if mask >> i & 1 else 0 for i in range(n))
                        original = values[:]
                        indices, selected, selected_values = owner.project(values)
                        self.assertEqual(indices, expected)
                        self.assertEqual(rows(selected), tuple(tuple(matrix[i][j] for j in expected)
                                                               for i in expected))
                        self.assertEqual(selected_values, tuple(values[i] for i in expected))
                        self.assertEqual(values, original)
                        self.assertEqual(rows(owner), matrix)
                        self.assertFalse(owner.array.flags.writeable)

    def test_sqlite_projection_snapshot_and_new_values_are_stable(self):
        matrix = ((2, 0, 0, 0), (1, 3, 0, 0), (0, 1, 5, 0), (0, 0, 0, 7))
        pool = Pool()
        owner = pool._matrix(matrix)
        for mask in range(16):
            owner.project(tuple(i+11 if mask >> i & 1 else 0 for i in range(4)))
        with TemporaryDirectory(dir=BUILD) as folder:
            first, second = (Path(folder)/name for name in ('first.db', 'second.db'))
            pool.save(first)
            loaded = Pool(first)
            loaded.save(second)
            snapshots = []
            for path in (first, second):
                conn = sqlite3.connect(path)
                try:
                    snapshots.append((tuple(conn.execute('SELECT * FROM d0_objects ORDER BY id')),
                        tuple(conn.execute('SELECT * FROM d0_entries ORDER BY owner,slot,key'))))
                finally:
                    conn.close()
            self.assertEqual(snapshots[0], snapshots[1])
            with Native() as native:
                native.request('load '+str(first))
                handle = native.matrix(matrix)
                for mask in range(16):
                    values = tuple((1 << 257)+i if mask >> i & 1 else 0 for i in range(4))
                    original = values[:]
                    p = binary_power(matrix, 129)
                    expected = tuple(sum(row[j]*values[j] for j in range(4)) for row in p)
                    self.assertEqual(loaded._matrix(matrix).apply(values, 129), expected)
                    self.assertEqual(native.apply(handle, values, 129), expected)
                    self.assertEqual(values, original)


if __name__ == '__main__':
    unittest.main()
