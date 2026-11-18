"""Unit gathers reuse exact input values without copying large integers."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool
from test_small_power import binary_power
from test_d0_sqlite import BUILD,Native


class GatherUnitTests(unittest.TestCase):
    def test_zero_unit_and_weighted_rows_small_and_large_values(self):
        for n in (3,4,6,8,12,16):
            for gain in (1,3,257):
                a=tuple(tuple(gain if i%3 and j==(i+1)%n else 0 for j in range(n))for i in range(n))
                owner=Pool()._matrix(a)
                for bits in (8,257,65536):
                    for values in ((0,)*n,tuple((1<<bits)+i if i%3 else 0 for i in range(n)),tuple((1<<bits)+i for i in range(n))):
                        expected=tuple(sum(a[i][j]*values[j]for j in range(n))for i in range(n))
                        got=owner.dot(values)
                        self.assertEqual(got,expected)
                        if gain==1:
                            for i in range(n):
                                if i%3:self.assertIs(got[i],values[(i+1)%n])

    def test_mixed_native_sqlite(self):
        with TemporaryDirectory(dir=BUILD)as folder:
            path=Path(folder)/'gather.sqlite3';pool=Pool();cases=[]
            for n in (3,6,12):
                for gain in (1,3):
                    a=tuple(tuple(gain if j==(i+1)%n else 0 for j in range(n))for i in range(n))
                    values=tuple((1<<257)+i if i%3 else 0 for i in range(n))
                    expected=binary_power(a,129)
                    expected=tuple(sum(row[j]*values[j]for j in range(n))for row in expected)
                    self.assertEqual(pool.from_matrix(a).apply(values,129),expected)
                    cases.append((a,values,expected))
            pool.save(path)
            with Native()as native:
                native.request('load '+str(path))
                for a,values,expected in cases:self.assertEqual(native.apply(native.matrix(a),values,129),expected)
                native.request('save '+str(path))
            loaded=Pool(path)
            for a,values,expected in cases:self.assertEqual(loaded.from_matrix(a).apply(values,129),expected)


if __name__=='__main__':unittest.main()
