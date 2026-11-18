"""Independent literal checks of monotone-pair phases and original cuts."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
import unittest
from types import SimpleNamespace
from d0 import Pool
from pair_phases import recognition, Plan


def literal(rows, values):
    values = list(values)
    for sources, guards, targets in rows:
        if all(values[g] for g in guards):
            q = min(values[s] for s in sources)
            for s in sources:
                values[s] -= q
            for t in targets:
                values[t] += q
    return tuple(values)


def make_plan(rows, n):
    rows = tuple(rows)
    certificate = recognition(rows, n)
    if certificate is None:
        raise AssertionError(('not recognized', rows))
    return Plan(SimpleNamespace(program=rows, width=n, pool=Pool()), certificate)


def factory(rng, k, n):
    def row(sources):
        choices = [()]
        for j in range(k):
            u, v = 2*j, 2*j+1
            if u not in sources:
                choices.append((u,))
                if v not in sources:
                    choices.append((u, v))
                choices.extend((u, w) for w in range(2*k, n) if w not in sources)
        outside = [v for v in range(2*k, n) if v not in sources]
        choices.extend((v,) for v in outside)
        choices.extend((v, w) for i, v in enumerate(outside) for w in outside[i+1:])
        targets = tuple(sorted(rng.choice(choices)))
        available = [v for v in range(n) if v not in sources+targets]
        guards = tuple(sorted(rng.sample(available, rng.randrange(min(2, len(available))+1))))
        return sources, guards, targets
    rows = [row((2*j, 2*j+1)) for j in range(k)]
    for _ in range(rng.randrange(2, 10)):
        rows.append(row((rng.choice(tuple(range(2*k, n))+tuple(2*j+1 for j in range(k))),)))
    rng.shuffle(rows)
    return tuple(rows)


class PairPhases(unittest.TestCase):
    def test_lower_guard_at_original_cut(self):
        rows = (((0, 1), (), (2,)), ((1,), (0,), (3,)), ((2,), (), (0, 1)))
        plan = make_plan(rows, 4)
        values = (1, 8, 0, 0)
        self.assertEqual(plan._apply(values, 10**100), values)
        self.assertIsNone(plan._first_zero(values, 0))
        # The greater source is positive even though its minimum is zero.
        rows = (((0, 1), (), (2,)), ((1,), (3,), (2,)))
        plan = make_plan(rows, 4)
        self.assertEqual(plan._apply((0, 7, 0, 1), 1), (0, 0, 7, 1))
        self.assertEqual(plan._first_zero((0, 7, 0, 1), 1), 1)

    def test_virtual_fuel_division(self):
        # δ(u,v)->a; a->(u,v); b->u, with b replenished by itself through c.
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)),
                ((3,), (), (0, 4)), ((4,), (), (3,)))
        plan = make_plan(rows, 5)
        fuel = 10**80+7
        values = (2, fuel+2, 0, 3, 0)
        expected = values
        for t in range(20):
            self.assertEqual(plan._apply(values, t), expected)
            expected = literal(rows, expected)
        result = plan._apply(values, 10**100)
        self.assertEqual(result[0]-result[1], 3*10**100-fuel)
        self.assertIsNone(plan._first_zero(values, 0))

    def test_random_crossed_pairs(self):
        rng = random.Random(202610211)
        for case in range(260):
            k = rng.randrange(1, 4)
            n = 2*k+rng.randrange(1, 4)
            rows = factory(rng, k, n)
            plan = make_plan(rows, n)
            values = tuple(rng.randrange(9) if rng.randrange(4) else 0 for _ in range(n))
            history, first = values, [0 if not v else None for v in values]
            for t in range(101):
                if t in (0, 1, 2, 3, 8, 17, 51, 100):
                    self.assertEqual(plan._apply(values, t), history, (case, t, rows, values))
                for v, value in enumerate(history):
                    if not value and first[v] is None:
                        first[v] = t
                history = literal(rows, history)
            for v in range(n):
                actual = plan._first_zero(values, v)
                if first[v] is not None or actual is not None and actual <= 100:
                    self.assertEqual(actual, first[v], (case, v, rows, values))

    def test_finite_exceptions_and_shared_resources(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)),
                ((3,), (), (0, 4)), ((4,), (), (3,)),
                ((5,), (6,), (1,)), ((7, 8), (), (0, 9)), ((9,), (), (8,)),
                ((7, 3), (), (0, 9)))
        plan = make_plan(rows, 10)
        self.assertFalse(plan.spec.unary)
        self.assertTrue(any(plan.spec.lower_weights))
        self.assertEqual(plan.spec.resources, (7,))
        for a, b, finite, resource in ((0, 11, 3, 17), (27, 2, 25, 100), (10, 10, 23, 1), (4, 3, 7, 0)):
            values = (a, b, 0, 3, 0, finite, 1, resource, 3, 0)
            current = values
            first = [0 if not v else None for v in values]
            for t in range(151):
                if t in (0, 1, 2, 7, 17, 35, 100, 150):
                    self.assertEqual(plan._apply(values, t), current)
                for v, x in enumerate(current):
                    if not x and first[v] is None:
                        first[v] = t
                current = literal(rows, current)
            for v in range(10):
                actual = plan._first_zero(values, v)
                if first[v] is not None or actual is not None and actual <= 150:
                    self.assertEqual(actual, first[v], (values, v))
        horizon = (1 << 2048)+117
        # The second delta consumes the carrier only once. Costs are 6,3,6,6,...
        values = (2, 1 << 2049, 0, 3, 0, 7, 1, 6*horizon-4, 3, 0)
        self.assertEqual(plan._first_zero(values, 7), horizon)


if __name__ == '__main__':
    unittest.main()
