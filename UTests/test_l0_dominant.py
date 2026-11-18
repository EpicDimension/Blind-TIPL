"""Exact certificates and first events for the dominant L0 reader."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from fractions import Fraction
from random import Random
import unittest

from l0_dominant import _count_inside, _irreducible, certify, first, infer, stop_absent, tail_cutoff


TRIBONACCI = (1, -1, -1, -1)
NEGATIVE = (1, 0, -1, 1)
QUARTIC = (1, -1, 0, 0, -1)


def replay(factor, seeds, count):
    values = list(seeds)
    _, a, b, c = factor
    for k in range(5, count):
        values.append(values[k-2]-a*(values[k-1]-values[k-3])
                      -b*(values[k-2]-values[k-4])-c*(values[k-3]-values[k-5]))
    return values[:count]


class DominantReaderTests(unittest.TestCase):
    def test_exact_root_count_and_matrix_identity(self):
        # The roots are -2, 1 and 3. A boundary may be inconclusive.
        factor = (1, -2, -5, 6)
        self.assertEqual(_count_inside(factor, Fraction(5, 2)), 2)
        self.assertIsNone(_count_inside(factor, Fraction(3)))
        self.assertIsNone(certify(factor))
        self.assertIsNone(certify((1, 0, 0, -2)))
        self.assertFalse(certify(TRIBONACCI).negative)
        self.assertTrue(certify(NEGATIVE).negative)

        # A nilpotent coordinate and a root of unity can share the matrix.
        core = ((0, 1, 0, 0, 0),
                (0, 0, 1, 0, 0),
                (1, 1, 1, 0, 0),
                (0, 0, 0, -1, 0))
        self.assertEqual(infer((*core, (0, 0, 0, 0, 0))), certify(TRIBONACCI))
        self.assertIsNone(infer((*core, (0, 0, 0, 0, 2))))

    def test_scalar_dates_and_norm_cutoff(self):
        rng = Random(25081)
        predicates = {'GE': lambda n: n < 0, 'GT': lambda n: n <= 0,
                      'EQ': lambda n: n != 0, 'STOP': lambda n: n == 0}
        for factor in (TRIBONACCI, NEGATIVE, (1, -2, 1, -1), (1, -2, -1, 1)):
            proof = certify(factor)
            for _ in range(24):
                seeds = tuple(rng.randrange(-(1 << 31), 1 << 31) for _ in range(proof.order))
                tail = tail_cutoff(proof, seeds)
                self.assertIsNotNone(tail)
                known = replay(factor, seeds, tail+33)
                stride = 2 if proof.negative else 1
                for k in range(tail+stride, len(known)):
                    self.assertGreater(known[k]*known[k-stride], 0)
                for limit in (None, 0, 1, 5, 6, 37):
                    for relation, test in predicates.items():
                        expected = next((k for k, value in enumerate(known[:limit]) if test(value)), None)
                        self.assertEqual(first(proof, seeds, relation, limit), expected)

    def test_late_zero_and_skipped_zero(self):
        proof = certify(TRIBONACCI)
        at = 10000
        a, b, c = 0, 1, 1
        for _ in range(2, at):
            a, b, c = b, c, a+b+c
        seeds = tuple(c-value for value in (0, 1, 1, 2, 4))
        self.assertIsNone(first(proof, seeds, 'STOP', at))
        self.assertEqual(first(proof, seeds, 'STOP', at+1), at)
        self.assertEqual(first(proof, seeds, 'GT'), at)
        self.assertEqual(first(proof, seeds, 'GE'), at+1)
        odd = tuple(2*v+1 for v in seeds)
        self.assertIsNone(first(proof, odd, 'STOP'))
        self.assertEqual(first(proof, odd, 'GT'), at+1)

    def test_periodic_and_monotone_readers(self):
        proof = certify(TRIBONACCI)
        periodic = (2, -3, 2, -3, 2)
        self.assertIsNone(tail_cutoff(proof, periodic))
        self.assertEqual(first(proof, periodic, 'GE', 1 << 20000), 1)
        self.assertIsNone(first(proof, periodic, 'STOP'))
        growing = tuple(v << 8192 for v in (1, 2, 3, 4, 5))
        self.assertIsNone(first(proof, growing, 'GT'))
        self.assertIsNone(first(proof, growing, 'STOP'))
        self.assertIsNone(first(proof, tuple(-v for v in growing), 'STOP'))

    def test_quartic_and_cubic_share_five_seeds(self):
        # Each product has two irreducible monic quadratic factors.
        self.assertFalse(_irreducible((1, 3, 8, 9, 9)))
        self.assertFalse(_irreducible((1, 0, 4, 1, 6)))
        self.assertIsNone(certify((1, 0, 0, 0, -2)))
        proof = certify(QUARTIC)
        self.assertEqual((proof.order, proof.period), (5, 1))
        core = ((0, 1, 0, 0, 0),
                (0, 0, 1, 0, 0),
                (0, 0, 0, 1, 0),
                (1, 0, 0, 1, 0))
        self.assertEqual(infer(tuple(row[:4] for row in core)), proof)
        self.assertEqual(infer((*core, (0, 0, 0, 0, 1))), proof)
        self.assertIsNone(infer((*core, (0, 0, 0, 0, -1))))

        # Dividing out the allowed -1 mode can shrink coefficients of
        # the intermediate quartic back into the regular profile.
        large = 1 << 20
        cubic = ((0, 1, 0, 0),
                 (0, 0, 1, 0),
                 (1, 1, large, 0),
                 (0, 0, 0, -1))
        self.assertEqual(infer(cubic).factor, (1, -large, -1, -1))

    def test_quartic_dates_and_stop_exclusion(self):
        proof = certify(QUARTIC)
        at = 10000
        samples = [0, 1, 1, 1]
        for i in range(4, at+1):
            samples.append(samples[i-1]+samples[i-4])
        seeds = tuple(samples[-1]-x for x in samples[:5])
        self.assertFalse(stop_absent(proof, seeds))
        self.assertIsNone(first(proof, seeds, 'STOP', at))
        self.assertEqual(first(proof, seeds, 'STOP'), at)
        self.assertEqual(first(proof, seeds, 'GT'), at)
        self.assertEqual(first(proof, seeds, 'GE'), at+1)
        self.assertTrue(stop_absent(proof, tuple(2*v+1 for v in seeds)))
        self.assertTrue(stop_absent(proof, (2, 4, 6, 8, 10)))
        self.assertTrue(stop_absent(certify(NEGATIVE), (2, 3, 2, 3, 2)))
        self.assertFalse(stop_absent(proof, (0, 2, 4, 6, 8)))

    def test_scaling_preserves_crossings_and_negative_dates(self):
        signed = certify((1, -8, -5, 10, 3))
        seeds = tuple(v << 8192 for v in (2, 3, 5, 9, 17))
        self.assertIsNone(first(signed, seeds, 'STOP'))
        self.assertIsNone(first(signed, tuple(-v for v in seeds), 'STOP'))

        proof = certify((1, 0, -30, -3, 1))
        for sign in (-1, 1):
            seeds = tuple(sign*v << 8192 for v in (4, 5, 4, 4, 4))
            self.assertIsNone(first(proof, seeds, 'STOP', 5))
            self.assertEqual(first(proof, seeds, 'STOP', 6), 5)
            self.assertEqual(first(proof, seeds, 'STOP', 1 << 96), 5)

    def test_doubling_differences_need_the_same_sign_for_stop(self):
        quartic = certify((1, -8, -5, 10, 3))
        self.assertEqual(quartic.growth, 3)
        increasing = (2, 3, 5, 9, 17)
        self.assertTrue(stop_absent(quartic, increasing))
        self.assertTrue(stop_absent(quartic, tuple(-value for value in increasing)))
        self.assertFalse(stop_absent(quartic, (2, 3, 5, 9, 16)))

        cubic = certify((1, -5, 6, -1))
        self.assertEqual(cubic.growth, 3)
        mixed = (-28, 1, -27, 3, -23)
        self.assertFalse(stop_absent(cubic, mixed))
        self.assertEqual(first(cubic, mixed, 'STOP', 1 << 96), 6)

    def test_signed_growth_preserves_ordered_differences(self):
        proof = certify((1, -2, 1, -1))
        rising = (2, 4, 4, 8, 10)
        self.assertTrue(stop_absent(proof, rising))
        self.assertTrue(stop_absent(proof, tuple(-v for v in rising)))
        self.assertIsNone(first(proof, rising, 'GE'))
        self.assertIsNone(first(proof, rising, 'GT'))
        self.assertFalse(stop_absent(proof, (2, 10, 6, 12, 8)))


if __name__ == '__main__':
    unittest.main()
