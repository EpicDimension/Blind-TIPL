"""Unused matrix caches share an immutable empty object until first write."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool, _EMPTY_MATRIX_CACHE
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power


def expected(matrix, values, count):
    p = binary_power(matrix, count)
    return tuple(sum(row[j]*values[j] for j in range(len(matrix))) for row in p)


class MatrixEmptyMapTests(unittest.TestCase):
    def test_shared_empty_is_immutable_and_writes_are_isolated(self):
        pool = Pool()
        untouched = pool._matrix(((257, 1), (0, 263)))
        self.assertIs(untouched.coefficients, _EMPTY_MATRIX_CACHE)
        self.assertIs(untouched.projections, _EMPTY_MATRIX_CACHE)
        with self.assertRaises(TypeError):
            untouched.coefficients[17] = (1, 2)
        for matrix in (((3,),), ((2, 0, 0), (0, 3, 0), (0, 0, 4)),
                       ((2, 4), (3, 6)), ((2, 1), (1, 3))):
            owner = pool._matrix(matrix)
            values = tuple(range(11, 11+len(matrix)))
            self.assertEqual(owner.apply(values, 17), expected(matrix, values, 17))
            self.assertIsInstance(owner.coefficients, dict)
            self.assertIs(owner.projections, _EMPTY_MATRIX_CACHE)
            self.assertIs(untouched.coefficients, _EMPTY_MATRIX_CACHE)
        projected = pool._matrix(((2, 1, 0), (0, 3, 0), (0, 0, 5)))
        projected.project((1, 0, 0))
        self.assertIsInstance(projected.projections, dict)
        self.assertIs(projected.coefficients, _EMPTY_MATRIX_CACHE)
        self.assertIs(untouched.projections, _EMPTY_MATRIX_CACHE)

    def test_intermediate_and_hot_caches_keep_the_same_objects(self):
        matrix = ((2, 1, 0, 0), (0, 3, 1, 0), (0, 0, 5, 1), (0, 0, 0, 7))
        pool = Pool()
        owner = pool._matrix(matrix)
        result = owner.power(17)
        self.assertIs(result.coefficients, _EMPTY_MATRIX_CACHE)
        self.assertIs(result.projections, _EMPTY_MATRIX_CACHE)
        values = (11, 17, 23, 31)
        answer = owner.apply(values, 17)
        def state():
            return tuple((m.identity, id(m.coefficients), id(m.projections),
                          len(m.coefficients), len(m.projections), len(m.powers))
                         for m in pool._matrices.values())
        before = state()
        for _ in range(128):
            self.assertEqual(owner.apply(values, 17), answer)
        self.assertEqual(state(), before)
        self.assertIs(result.coefficients, _EMPTY_MATRIX_CACHE)
        self.assertIs(result.projections, _EMPTY_MATRIX_CACHE)

    def test_sqlite_clones_only_caches_with_stored_entries(self):
        matrices = (((3,),), ((2, 0, 0), (0, 3, 0), (0, 0, 4)),
                    ((2, 4), (3, 6)), ((2, 1), (1, 3)),
                    ((2, 1, 0), (0, 3, 0), (0, 0, 5)))
        unused_matrix = ((257, 1), (0, 263))
        with TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'empty-maps.sqlite3'
            pool = Pool()
            pool._matrix(unused_matrix)
            for matrix in matrices:
                owner = pool._matrix(matrix)
                values = tuple(range(11, 11+len(matrix)))
                owner.apply(values, 17)
                owner.project((1,)+(0,)*(len(matrix)-1))
            pool.save(path)
            with Native() as native:
                native.request('load '+str(path))
                native.request('save '+str(path))
            loaded = Pool(path)
            unused = loaded._matrix(unused_matrix)
            self.assertIs(unused.coefficients, _EMPTY_MATRIX_CACHE)
            self.assertIs(unused.projections, _EMPTY_MATRIX_CACHE)
            for matrix in matrices:
                owner = loaded._matrix(matrix)
                if pool._matrix(matrix).coefficients:
                    self.assertIsInstance(owner.coefficients, dict)
                else:
                    self.assertIs(owner.coefficients, _EMPTY_MATRIX_CACHE)
                self.assertIsInstance(owner.projections, dict)
                values = tuple(range(17, 17+len(matrix)))
                self.assertEqual(owner.apply(values, 129), expected(matrix, values, 129))


if __name__ == '__main__':
    unittest.main()
