"""Small Fibonacci kernels preserve old pair/triple roles across SQLite/GMP."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

from d0 import Pool
from test_d0_sqlite import BUILD,Native
from test_fibonacci_power import polynomial_product
from test_small_power import binary_power,rows


def examples():
    yield ((1,1),(1,0))
    yield ((0,1),(1,1))
    for root in(0,1,2,3,257):
        # Every coordinate is active, including the observer when root=0.
        yield ((1,1,0),(1,0,0),(17,23,root))


def applied(matrix,values,steps):
    a=binary_power(matrix,steps)
    return tuple(sum(a[i][j]*values[j]for j in range(len(matrix)))
                 for i in range(len(matrix)))


class LegacyFibonacciTests(unittest.TestCase):
    def test_exact_powers_new_inputs_and_legacy_scalar_tables(self):
        for a in examples():
            n=len(a);owner=Pool()._matrix(a)
            for steps in(17,64,257,1024,4096):
                self.assertEqual(rows(owner.power(steps)),binary_power(a,steps))
                for values in(tuple(range(11,11+n)),(0,)+(1,)*(n-1)):
                    self.assertEqual(owner.apply(values,steps),applied(a,values,steps))
            ladder=owner.coefficient_squares
            if n==2:
                self.assertEqual(ladder[0],(1,0))
                for before,after in zip(ladder,ladder[1:]):
                    p,q=before
                    self.assertEqual(after,(p*p+2*p*q,q*q+p*p))
            else:
                trace,minors,det=owner.polynomial
                modulus=(det,-minors,trace)
                self.assertEqual(ladder[0],(0,1,0))
                for before,after in zip(ladder,ladder[1:]):
                    self.assertEqual(after,polynomial_product(modulus,before,before))

    def test_python_native_sqlite_and_new_input_after_reload(self):
        digits=sys.get_int_max_str_digits();sys.set_int_max_str_digits(0)
        try:
            with TemporaryDirectory(dir=BUILD)as folder:
                path=Path(folder)/'fibonacci.sqlite3';pool=Pool()
                for a in examples():
                    owner=pool._matrix(a);owner.power(1024)
                    owner.apply(tuple(range(11,11+len(a))),1024)
                pool.save(path)
                with Native()as native:
                    native.request('load '+str(path))
                    for a in examples():
                        x=tuple(range(17,17+len(a)));handle=native.matrix(a)
                        self.assertEqual(native.apply(handle,x,4096),applied(a,x,4096))
                    native.request('save '+str(path))
                loaded=Pool(path)
                for a in examples():
                    owner=loaded._matrix(a);x=tuple(range(23,23+len(a)))
                    self.assertEqual(owner.apply(x,8192),applied(a,x,8192))
                    expected=owner.apply(x,8192)
                    with patch('d0._fibonacci_coefficients',side_effect=AssertionError('hot recooking')):
                        self.assertEqual(owner.apply(x,8192),expected)
                loaded.save(path)
                recovered=Pool(path)
                for a in examples():
                    x=tuple(range(31,31+len(a)))
                    self.assertEqual(recovered._matrix(a).apply(x,8192),applied(a,x,8192))
        finally:sys.set_int_max_str_digits(digits)


if __name__=='__main__':unittest.main()
