"""Exact rank metadata, including modular collisions and primitive rows."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import product
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool
from test_d0_sqlite import BUILD,Native
from test_small_power import binary_power


def rank_at_most_one(rows):
    if not any(any(row)for row in rows):return True
    reference=next(row for row in rows if any(row))
    pivot=next(j for j,v in enumerate(reference)if v)
    return all(reference[pivot]*cell==row[pivot]*reference[j]
               for row in rows for j,cell in enumerate(row))


def expected_factor(rows):
    n=len(rows)
    diagonal=all(not rows[i][j]for i in range(n)for j in range(n)if i!=j)
    return sum(rows[i][i]for i in range(n))if not diagonal and rank_at_most_one(rows)else None


class RankProfileTests(unittest.TestCase):
    def test_all_boolean_three_variable_metadata(self):
        for flat in product((0,1),repeat=9):
            rows=tuple(tuple(flat[3*i:3*i+3])for i in range(3))
            self.assertEqual(Pool()._matrix(rows).rank_factor,expected_factor(rows))

    def test_random_outer_products_and_perturbations(self):
        rng=Random(20261022361)
        for _ in range(1200):
            n=rng.randrange(3,17);bits=rng.choice((1,8,64,257,1025))
            u=[rng.getrandbits(bits)if rng.randrange(3)else 0 for _ in range(n)]
            v=[rng.getrandbits(bits)if rng.randrange(3)else 0 for _ in range(n)]
            rows=[[x*y for y in v]for x in u]
            if rng.randrange(4):rows[rng.randrange(n)][rng.randrange(n)]+=rng.choice((1,65521,65521**2))
            rows=tuple(map(tuple,rows))
            self.assertEqual(Pool()._matrix(rows).rank_factor,expected_factor(rows))

    def test_modular_zero_is_not_a_rank_certificate(self):
        gain=65521*(1<<8192)
        for n in(3,7,16):
            rows=tuple(tuple(gain*(i+17)*(j+23)for j in range(n))for i in range(n))
            self.assertEqual(Pool()._matrix(rows).rank_factor,sum(rows[i][i]for i in range(n)))
            changed=[list(row)for row in rows];changed[-1][-1]+=gain
            self.assertIsNone(Pool()._matrix(tuple(map(tuple,changed))).rank_factor)
        # Both modular probes are zero; a primitive pivot of 5 cannot divide
        # the candidate pivot. The exact integer-scale check must decline.
        rows=((5*gain,7*gain,11*gain),(3*gain,4*gain,7*gain),(0,0,0))
        self.assertIsNone(Pool()._matrix(rows).rank_factor)

    def test_single_column_with_leading_zero_rows_and_zero_trace(self):
        rows=[[0]*16 for _ in range(16)]
        rows[7][15]=1<<8192;rows[9][15]=(1<<8192)+17
        rows=tuple(map(tuple,rows));owner=Pool()._matrix(rows)
        self.assertEqual(owner.rank_factor,0)
        for steps in(1,2,17):
            matrix=binary_power(rows,steps);x=(1,)*16
            expected=tuple(sum(row)for row in matrix)
            self.assertEqual(owner.apply(x,steps),expected)

    def test_sqlite_and_native_rebuild_the_same_metadata(self):
        gain=(1<<1024)+29
        rank1=tuple(tuple(gain*(i+17)*(j+23)for j in range(7))for i in range(7))
        changed=[list(row)for row in rank1];changed[-1][-1]+=65521*gain
        matrices=(rank1,tuple(map(tuple,changed)),((1,1,0),(1,0,0),(17,23,257)))
        with TemporaryDirectory(dir=BUILD)as folder:
            path=Path(folder)/'rank.sqlite3';pool=Pool()
            for a in matrices:pool._matrix(a).power(2)
            pool.save(path)
            with Native()as native:
                native.request('load '+str(path))
                for a in matrices:
                    x=tuple(range(1,len(a)+1));expected=binary_power(a,3)
                    value=tuple(sum(row[j]*x[j]for j in range(len(a)))for row in expected)
                    self.assertEqual(native.apply(native.matrix(a),x,3),value)
                native.request('save '+str(path))
            loaded=Pool(path)
            for a in matrices:
                self.assertEqual(loaded._matrix(a).rank_factor,expected_factor(a))


if __name__=='__main__':unittest.main()
