"""Specialized coefficient squares preserve the exact legacy ladders."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import sys
import unittest

from d0 import Pool
from test_small_power import binary_power,rows
from test_d0_sqlite import BUILD,Native


def matrices():
    rng=Random(20261022211)
    for n in (2,3):
        for bits in (1,16,64,257):
            for _ in range(8):
                yield tuple(tuple(1+rng.getrandbits(bits)for _ in range(n))for _ in range(n))


class CoefficientSquareTests(unittest.TestCase):
    def test_large_cubics_and_sqlite_keep_exact_coefficients(self):
        digits=sys.get_int_max_str_digits();sys.set_int_max_str_digits(0)
        try:
            k=(1<<63)+17
            examples=(((k,1,2),(3,k+1,1),(1,2,k+3)),
                      ((k,1,1),(1,0,0),(0,1,0)))
            with TemporaryDirectory(dir=BUILD)as folder:
                path=Path(folder)/'large-cubic.sqlite3';pool=Pool()
                with Native()as native:
                    for a in examples:
                        handle=native.matrix(a)
                        for steps in(4096,4233):
                            expected=binary_power(a,steps)
                            values=(11,17,23)
                            actual=tuple(sum(expected[i][j]*values[j]for j in range(3))for i in range(3))
                            self.assertEqual(native.apply(handle,values,steps),actual)
                            self.assertEqual(pool.from_matrix(a).apply(values,steps),actual)
                    native.request('save '+str(path))
                loaded=Pool(path)
                for a in examples:
                    self.assertEqual(rows(loaded._matrix(a).power(4096)),binary_power(a,4096))
                loaded.save(path)
                with Native()as native:
                    native.request('load '+str(path))
                    for a in examples:
                        self.assertEqual(native.apply(native.matrix(a),(31,37,41),4233),
                                         loaded.from_matrix(a).apply((31,37,41),4233))
        finally:sys.set_int_max_str_digits(digits)

    def test_random_pair_and_cubic_ladders_match_general_multiplication(self):
        checked=0
        for a in matrices():
            n=len(a);owner=Pool()._matrix(a)
            for T in (17,64,257):
                expected=binary_power(a,T)
                values=tuple(range(11,11+n))
                self.assertEqual(owner.apply(values,T),tuple(sum(expected[i][j]*values[j]for j in range(n))for i in range(n)))
                if n==3:self.assertEqual(rows(owner.power(T)),expected)
            ladder=owner.coefficient_squares
            if len(ladder)>1:checked+=1
            for left,right in zip(ladder,ladder[1:]):
                if n==2:
                    p,q=left;trace=a[0][0]+a[1][1];det=a[0][0]*a[1][1]-a[0][1]*a[1][0]
                    self.assertEqual(right,(p*p*trace+2*p*q,q*q-p*p*det))
                else:
                    x,y,z=left;u,v,w=left;trace,minors,det=owner.polynomial
                    fourth=z*w;third=y*w+z*v+trace*fourth
                    self.assertEqual(right,(x*u+det*third,x*v+y*u+det*fourth-minors*third,x*w+y*v+z*u-minors*fourth+trace*third))
        self.assertGreater(checked,50)

    def test_native_random_pair_and_cubic_against_independent_binary(self):
        digits=sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(0)
        try:
            with Native()as native:
                for a in matrices():
                    n=len(a);handle=native.matrix(a);values=tuple(range(11,11+n))
                    for T in (17,64,257,1024):
                        expected=binary_power(a,T)
                        self.assertEqual(native.apply(handle,values,T),tuple(sum(expected[i][j]*values[j]for j in range(n))for i in range(n)))
        finally:sys.set_int_max_str_digits(digits)

    def test_mixed_native_sqlite_continues_existing_ladders(self):
        matrices=(((3,7),(5,11)),((2,3,7),(11,5,2),(3,1,13)))
        values=((11,17),(11,17,23))
        with TemporaryDirectory(dir=BUILD)as folder:
            path=Path(folder)/'coefficients.sqlite3';pool=Pool()
            for a,x in zip(matrices,values):pool.from_matrix(a).apply(x,129)
            pool.save(path)
            with Native()as native:
                native.request('load '+str(path))
                for a,x in zip(matrices,values):
                    handle=native.matrix(a)
                    self.assertEqual(native.apply(handle,x,257),pool.from_matrix(a).apply(x,257))
                native.request('save '+str(path))
            loaded=Pool(path)
            for a,x in zip(matrices,values):
                self.assertEqual(loaded.from_matrix(a).apply(x,513),pool.from_matrix(a).apply(x,513))


if __name__=='__main__':unittest.main()
