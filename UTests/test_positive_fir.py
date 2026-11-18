"""Independent positive feedback certificates, capped sums and first events."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
import unittest

from positive_fir import Clock


def factory(rng, h, extra=0):
    n = h+extra
    q = [[0]*n for _ in range(n)]
    for i in range(1, h):
        q[i][i-1] = rng.randrange(1, 3)
        for j in range(i-1):
            q[i][j] = rng.randrange(2) if rng.randrange(4) == 0 else 0
    for i in range(h, n):
        if i+1 < n:
            q[i][i+1] = 1
        if h > 1:
            q[rng.randrange(1, h)][i] = 1
    l = [0]*n
    l[h-1] = rng.randrange(1, 3)
    if h == 1:
        for i in range(h, n):
            l[i] = 1
    if h > 2:
        l[rng.randrange(h-1)] = 1
    v = [1]+[rng.randrange(2) for _ in range(n-1)]
    a = tuple(tuple(q[i][j]+v[i]*l[j] for j in range(n)) for i in range(n))
    b = tuple((j, rng.randrange(1, 3)) for j in range(n) if j == 0 or rng.randrange(4) == 0)
    rows = tuple(tuple((j, c) for j, c in enumerate(row) if c) for row in a)
    return rows, b


def literal(rows, b, values, count):
    total = 0
    for _ in range(count):
        total += sum(c*values[j] for j, c in b)
        values = tuple(sum(c*values[j] for j, c in row) for row in rows)
    return total


def return_word(h):
    """Upper returns at h and h+1; lower at h, from distinct producer PCs."""
    n = 4
    rows = [((0, 1), (), (2, 3))]
    def allocate(count):
        nonlocal n
        out = tuple(range(n, n+count))
        n += count
        return out
    upper, delayed = allocate(h), allocate(h+1)
    rows.append(((2,), (), (upper[0], delayed[0])))
    lower = (3,)+allocate(h-1)
    for stages, target in ((upper, 0), (delayed, 0), (lower, 1)):
        for j in range(len(stages)-1, -1, -1):
            rows.append(((stages[j],), (), (target if j+1 == len(stages) else stages[j+1],)))
    return tuple(rows), n


class PositiveFIR(unittest.TestCase):
    def test_public_return_events_use_compact_profile(self):
        from test_finite_returns import make_plan, literal as pass_once
        from test_d0_sqlite import Native
        from d0 import Pool
        from pid import encode, Limits
        for h in (4, 8):
            rows, n = return_word(h)
            plan = make_plan(rows, n)
            self.assertEqual(plan.spec.kind, 1)
            values = (2, 10031)+(1,)*(n-2)
            state = values
            for t in range(101):
                if t in (0, 1, 2, 7, 17, 31, 63, 99, 100):
                    self.assertEqual(plan._apply(values, t), state)
                state = pass_once(rows, state)
            for v in (0, 1):
                self.assertIsNone(plan._first_zero(values, v))
            profiles = [clock for mode in plan.modes.values() for clock in (mode._fir or {}).values() if clock]
            self.assertTrue(profiles)
            self.assertTrue(all(len(clock.alpha) >= 4 for clock in profiles))
            # Public analysis keeps the return family and tests original
            # boundaries around every small horizon, including each barrier.
            number, labels = encode(rows, limits=Limits(max_depth=0))
            order = sorted(labels, key=labels.get)
            canonical = tuple(values[v] for v in order)
            pool = Pool(); analysis = pool.analyze(number, Limits(max_depth=0))
            self.assertEqual(analysis.parts[0].word._strategy, 'return')
            with Native() as native:
                identifier = native.request(f'analyze {number} 0 - - -')['id']
                text = str(n)+' '+' '.join(map(str, canonical))
                state = values
                for t in range(101):
                    expected = tuple(state[v] for v in order)
                    self.assertEqual(analysis.apply(canonical, t), expected)
                    self.assertEqual(tuple(native.request(f'applyl0 {identifier} {t} {text}')['values']), expected)
                    state = pass_once(rows, state)
                for v in (0, 1):
                    self.assertIsNone(native.request(f'firstzeroknown {identifier} {labels[v]} {text}')['step'])

    def test_signed_free_certificate_and_events(self):
        rng = random.Random(2026102257)
        for case in range(600):
            h = rng.randrange(1, 11)
            rows, b = factory(rng, h, rng.randrange(3))
            clock = Clock.recognize(rows, b, 0, min_order=1)
            self.assertIsNotNone(clock, (case, rows, b))
            values = tuple(rng.randrange(9) for _ in rows)
            fuel = rng.randrange(1, 1 << 16)
            totals = [literal(rows, b, values, count) for count in range(61)]
            for count in (0, 1, 2, 3, 7, 17, 31, 60):
                for cap in (1, 7, 255, fuel):
                    self.assertEqual(clock.debit(values, count, cap), min(cap, totals[count]),
                                     (case, count, cap))
            first = next((i for i, total in enumerate(totals) if total >= fuel), None)
            for limit in (0, 1, 7, 60):
                expected = first if first is not None and first <= limit else None
                self.assertEqual(clock.first_crossing(values, fuel, limit), expected,
                                 (case, fuel, limit, clock.alpha, clock.offset))
            answer = clock.first_crossing(values, fuel)
            if first is not None:
                self.assertEqual(answer, first)
            elif answer is not None:
                self.assertGreater(answer, 60)

    def test_periodic_huge_horizon_and_unrelated_observer(self):
        h = 9
        rows = (((h-1, 1),),)+tuple(((i-1, 1),) for i in range(1, h))
        # A passive accumulator cannot reach the debit and is discarded.
        rows += (((h, 2), (0, 3)),)
        b = ((0, 1),)
        clock = Clock.recognize(rows, b, 0)
        self.assertEqual(len(clock.indices), h)
        values = (3,)+(0,)*(h-1)+(1 << 4096,)
        fuel = (1 << 4096)+17
        expected = ((fuel-1)//3)*h+1
        self.assertEqual(clock.first_crossing(values, fuel), expected)
        self.assertEqual(clock.first_crossing(values, fuel, expected-1), None)
        self.assertEqual(clock.first_crossing(values, fuel, 1 << 8192), expected)

    def test_unrecognized_multiple_independent_cycles(self):
        rows = (((0, 2),), ((1, 3),))
        self.assertIsNone(Clock.recognize(rows, ((0, 1), (1, 1)), 0, min_order=1))
        self.assertIsNone(Clock.recognize(rows, ((0, -1),), 0, min_order=1))
        self.assertIsNone(Clock.recognize((((0, -2),),), ((0, 1),), 0, min_order=1))


if __name__ == '__main__':
    unittest.main()
