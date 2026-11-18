"""Original-cut conformance of native monotone-pair phases."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
import unittest

from pid import Limits, encode
from test_d0_sqlite import Native
from test_pair_phases import factory, literal, make_plan


class NativePairPhases(unittest.TestCase):
    def test_finite_lower_exceptions_and_recharged_resources(self):
        rng = random.Random(2026102249)
        with Native() as native:
            for case in range(180):
                # Shared cyclic replenishment, a one-shot lower exception,
                # and two deltas competing for the same finite resource.
                rows = [((0, 1), (), (2,)), ((2,), (), (0, 1)),
                        ((3,), (), (0, 4)), ((4,), (), (3,)),
                        ((5,), (6,) if case % 2 else (), (1,)),
                        ((7, 8), (), (0, 9)), ((9,), (), (8,)),
                        ((7, 3), (), (0, 9))]
                if case % 3 == 0:
                    rows.append(((5,), (), (7,)))
                rng.shuffle(rows)
                rows = tuple(rows)
                plan = make_plan(rows, 10)
                self.assertFalse(plan.spec.unary)
                self.assertTrue(any(plan.spec.lower_weights))
                self.assertEqual(len(plan.spec.resources), 1)
                values = tuple(rng.randrange(22) if rng.randrange(4) else 0 for _ in range(10))
                number, labels = encode(rows, limits=Limits(max_depth=0))
                ordered = tuple(sorted(labels, key=labels.get))
                canonical = tuple(values[v] for v in ordered)
                identifier = native.request(f'analyze {number} 0 - - -')['id']
                text = str(len(canonical))+' '+' '.join(map(str, canonical))
                history = values
                for t in range(101):
                    if t in (0, 1, 2, 7, 17, 51, 100):
                        self.assertEqual(tuple(native.request(f'applyl0 {identifier} {t} {text}')['values']),
                                         tuple(history[v] for v in ordered), (case, t, rows, values))
                    history = literal(rows, history)
                for v in ordered:
                    self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[v]} {text}')['step'],
                                     plan._first_zero(values, v), (case, v, rows, values))

    def test_original_pc_guards_and_crossed_pairs(self):
        rng = random.Random(2026102212)
        with Native() as native:
            for case in range(300):
                k = rng.randrange(1, 4)
                n = 2*k+rng.randrange(1, 4)
                rows = factory(rng, k, n)
                values = tuple(rng.randrange(9) if rng.randrange(4) else 0 for _ in range(n))
                plan = make_plan(rows, n)
                number, labels = encode(rows, limits=Limits(max_depth=0))
                ordered = tuple(sorted(labels, key=labels.get))
                canonical = tuple(values[v] for v in ordered)
                identifier = native.request(f'analyze {number} 0 - - -')['id']
                text = str(len(canonical))+' '+' '.join(map(str, canonical))
                history = values
                for t in range(101):
                    if t in (0, 1, 2, 7, 17, 51, 100):
                        self.assertEqual(tuple(native.request(f'applyl0 {identifier} {t} {text}')['values']),
                                         tuple(history[v] for v in ordered), (case, t, rows, values))
                    history = literal(rows, history)
                for v in ordered:
                    self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[v]} {text}')['step'],
                                     plan._first_zero(values, v), (case, v, rows, values))

    def test_huge_virtual_fuel_and_shared_physical_resource(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)),
                ((3,), (), (0, 4)), ((4,), (), (3,)))
        values = (2, (1 << 2048)+9, 0, 3, 0)
        horizon = (1 << 4096)+17
        cases = [(rows, values, horizon, (2+3*horizon, values[1], 0, 3, 0), None)]
        shared = rows+(((5,), (6,), (1,)), ((7, 8), (), (0, 9)),
                       ((9,), (), (8,)), ((7, 3), (), (0, 9)))
        huge = (1 << 4096)+117
        initial = (2, 1 << 4097, 0, 3, 0, 7, 1, 6*huge-4, 3, 0)
        cases.append((shared, initial, 80, None, (7, huge)))
        with Native() as native:
            for program, values, count, expected, stopped in cases:
                plan = make_plan(program, len(values))
                number, labels = encode(program, limits=Limits(max_depth=0))
                ordered = tuple(sorted(labels, key=labels.get))
                canonical = tuple(values[v] for v in ordered)
                text = str(len(canonical))+' '+' '.join(map(str, canonical))
                identifier = native.request(f'analyze {number} 0 - - -')['id']
                if expected is None:
                    expected = values
                    for _ in range(count):
                        expected = literal(program, expected)
                got = tuple(native.request(f'applyl0 {identifier} {count} {text}')['values'])
                self.assertEqual(got, tuple(expected[v] for v in ordered))
                if stopped:
                    variable, time = stopped
                    self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[variable]} {text}')['step'], time)
                    self.assertEqual(plan._first_zero(values, variable), time)
                else:
                    for variable in (0, 1, 3):
                        self.assertIsNone(native.request(f'firstzeroknown {identifier} {labels[variable]} {text}')['step'])


if __name__ == '__main__':
    unittest.main()
