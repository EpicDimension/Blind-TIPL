"""Fibonacci/CRT acceleration keeps the canonical polynomial square table."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from random import Random
from unittest.mock import patch
from d0_small_power import fibonacci_coefficients


def polynomial_product(modulus,a,b):
    n=len(modulus)
    values=[0]*(2*n-1)
    for i,x in enumerate(a):
        for j,y in enumerate(b):values[i+j]+=x*y
    for j in range(2*n-2,n-1,-1):
        for i,c in enumerate(modulus):values[j-n+i]+=values[j]*c
    return tuple(values[:n])


def polynomial_power(modulus,count):
    n=len(modulus)
    answer=(1,)+(0,)*(n-1);current=(0,1)+(0,)*(n-2)
    while count:
        if count&1:answer=polynomial_product(modulus,answer,current)
        count>>=1
        if count:current=polynomial_product(modulus,current,current)
    return answer


class FibonacciPowerTests(unittest.TestCase):
    def test_coefficients_and_every_cached_square_against_independent_reduction(self):
        for modulus in ((1,1),*((-c,1-c,c+1)for c in(-1,0,1,2,3,257))):
            n=len(modulus);ladder=[(0,1)+(0,)*(n-2)]
            for count in (*range(97),257,4096,65536,65537,16384,32768,16385):
                result = fibonacci_coefficients(modulus,count,ladder)
                self.assertEqual(result,polynomial_power(modulus,count))
                self.assertTrue(all(type(v) is int for v in result))
            for bit,value in enumerate(ladder):
                self.assertEqual(value,polynomial_power(modulus,1<<bit))

    def test_unrelated_polynomials_leave_the_ladder_untouched(self):
        for modulus in ((0,1),(2,3),(1,2,3),(1,1,1),(0,0,1),(1,2,3,4)):
            ladder=[(0,1)+(0,)*(len(modulus)-2)];before=list(ladder)
            self.assertIsNone(fibonacci_coefficients(modulus,65536,ladder))
            self.assertEqual(ladder,before)

    def test_large_counts_keep_supplied_banks_and_optional_integer_fallback(self):
        for modulus in ((1,1),(-3,-2,4)):
            n = len(modulus)
            supplied = [tuple(bit+i+1 for i in range(n)) for bit in range(15)]
            expected = polynomial_product(modulus,supplied[0],supplied[14])
            self.assertEqual(fibonacci_coefficients(modulus,16385,supplied),expected)
            with patch('d0_small_power._MPZ',False):
                result = fibonacci_coefficients(modulus,16385,[(0,1)+(0,)*(n-2)])
            self.assertEqual(result,polynomial_power(modulus,16385))

    def test_signed_crt_products_against_independent_convolution(self):
        rng=Random(20261022253)
        for c in(-1,0,1,2,3,257):
            modulus=(-c,1-c,c+1)
            for bits in(1,8,64,257):
                for _ in range(50):
                    a=tuple(rng.getrandbits(bits)*rng.choice((-1,1))for _ in range(3))
                    b=tuple(rng.getrandbits(bits)*rng.choice((-1,1))for _ in range(3))
                    # With two supplied entries, exponent 3 executes only
                    # their product, independently of square generation.
                    ladder=[a,b]
                    self.assertEqual(fibonacci_coefficients(modulus,3,ladder),
                                     polynomial_product(modulus,a,b))
                    self.assertEqual(ladder,[a,b])

    def test_large_scalar_roots_against_independent_reduction(self):
        for c in(-(1<<129)+3,(1<<257)+29):
            modulus=(-c,1-c,c+1);ladder=[(0,1,0)]
            for count in(*range(18),129):
                self.assertEqual(fibonacci_coefficients(modulus,count,ladder),
                                 polynomial_power(modulus,count))

    def test_reversed_pairs_keep_the_old_linear_constant_table(self):
        forward,reverse=[(0,1)],[(1,0)]
        for count in(*range(129),4096,65536):
            expected=polynomial_power((1,1),count)
            self.assertEqual(fibonacci_coefficients((1,1),count,reverse,True),expected[::-1])
            self.assertEqual(fibonacci_coefficients((1,1),count,forward),expected)
            self.assertEqual([entry[::-1]for entry in reverse],forward)
        with self.assertRaises(ValueError):
            fibonacci_coefficients((-3,-2,4),17,[(0,1,0)],True)


if __name__=='__main__':unittest.main()
