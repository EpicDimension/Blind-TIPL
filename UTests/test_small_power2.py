"""Two-variable closed powers avoid exponent-size square ladders."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import itertools
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from d0 import Pool
from test_small_power import binary_power,rows


class TwoPowerTests(unittest.TestCase):
    def test_all_small_matrices_against_independent_binary(self):
        for a,b,c,d in itertools.product(range(5),repeat=4):
            matrix=((a,b),(c,d))
            owner=Pool()._matrix(matrix)
            for count in (0,1,2,3,17,64):
                self.assertEqual(rows(owner.power(count)),binary_power(matrix,count))

    def test_jordan_and_swap_weighted_powers_retain_no_squares(self):
        for root in (1,2,3,257):
            for weight in (1,17,1<<257):
                for matrix in (((root,weight),(0,root)),((root,0),(weight,root))):
                    owner=Pool()._matrix(matrix)
                    for count in (2,17,257,4096):
                        self.assertEqual(rows(owner.power(count)),binary_power(matrix,count))
                    self.assertEqual(len(owner.squares),1)
                    self.assertFalse(getattr(owner.pool,'_small_powers',{}))
        for b,c in ((1,1),(2,3),(257,1<<64)):
            owner=Pool()._matrix(((0,b),(c,0)))
            for count in (2,17,257,4096):
                self.assertEqual(rows(owner.power(count)),binary_power(((0,b),(c,0)),count))
            self.assertEqual(len(owner.squares),1)

    def test_huge_unit_powers_and_sqlite(self):
        count=(1<<65536)+31337
        pool=Pool()
        for matrix,expected in ((((1,17),(0,1)),((1,17*count),(0,1))),
                                (((1,0),(257,1)),((1,0),(257*count,1))),
                                (((0,1),(1,0)),((0,1),(1,0)))):
            owner=pool._matrix(matrix)
            self.assertEqual(rows(owner.power(count)),expected)
            self.assertEqual(len(owner.squares),1)
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build')as folder:
            path=Path(folder)/'two.sqlite3'
            pool.save(path)
            loaded=Pool(path)
            for matrix in (((1,17),(0,1)),((1,0),(257,1)),((0,1),(1,0))):
                self.assertEqual(rows(loaded._matrix(matrix).power(count)),rows(pool._matrix(matrix).power(count)))
                self.assertEqual(len(loaded._matrix(matrix).squares),1)

    def test_apply_closed_coefficients_preserve_legacy_pairs(self):
        for matrix in (((2,17),(0,2)),((3,0),(257,3)),((0,2),(3,0)),((0,257),(1<<64,0))):
            owner=Pool()._matrix(matrix)
            for count in (2,17,257,4096):
                values=(11,17)
                expected=binary_power(matrix,count)
                answer=tuple(sum(expected[i][j]*values[j]for j in range(2))for i in range(2))
                self.assertEqual(owner.apply(values,count),answer)
                u,v=owner.coefficients[count]
                self.assertEqual(tuple(tuple(u*matrix[i][j]+v*int(i==j)for j in range(2))for i in range(2)),expected)
                self.assertEqual(len(owner.coefficient_squares),1)


if __name__=='__main__':unittest.main()
