"""Independent closed-form witnesses for the resource optimizations.

Expected values come from conserved quantities and scalar sums. These tests do
not call the production observer, power, integer-root or threshold helpers.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import product
from math import comb
import unittest

from test_d0_sqlite import Native
from test_nonrenewable import rotation
from test_resources import prepared, literal


def geometric_program(multiplier, reserve=1, carrier=0, following=2):
    """Copy a returned delta amount into exactly multiplier carriers."""
    def copy_tree(source, leaves, next_variable):
        if leaves == 1:
            return [((source,), (), (carrier,))], next_variable
        left, right = next_variable, next_variable+1
        first, next_variable = copy_tree(left, leaves//2, next_variable+2)
        second, next_variable = copy_tree(right, leaves-leaves//2, next_variable)
        return [((source,), (), (left, right))]+first+second, next_variable
    left, right = following, following+1
    first, following = copy_tree(left, multiplier//2, following+2)
    second, following = copy_tree(right, multiplier-multiplier//2, following)
    return (((carrier, reserve), (), (left, right)),)+tuple(first)+tuple(second), following


def polynomial_program(degree):
    """A Jordan chain: x[i]'=x[i]+x[i+1], the last carrier is constant."""
    reserve, scratch = degree, degree+1
    rows = [((0, reserve), (), (scratch,)), ((scratch,), (), (0,))]
    following = degree+2
    for source in range(1, degree):
        first, second = following, following+1
        following += 2
        rows += [((source,), (), (first, second)),
                 ((first,), (), (source,)), ((second,), (), (source-1,))]
    return tuple(rows), following, reserve


def polynomial_debit(seeds, steps):
    return sum(value*comb(steps, j+1) for j, value in enumerate(seeds) if steps > j)


def functional_program():
    """A positive two-cycle with one transient copy and three reserve observers."""
    return (((0, 3), (), (6,)), ((6,), (), (0,)),
            ((1, 4), (), (7,)), ((7,), (), (1,)),
            ((2, 5), (), (8,)), ((8,), (), (2,)),
            ((2,), (), ()), ((0,), (), (2, 9)),
            ((1,), (), (0,)), ((9,), (), (1,)))


def alternating_crossing(first, second, fuel):
    full, remainder = divmod(fuel-1, first+second)
    return 2*full+(1 if remainder+1 <= first else 2)


def alternating_polynomial_program(guard_period=None):
    """a'=b+c, b'=a, c'=c; the original debit observes a before each pass."""
    guards = () if guard_period is None else (8,)
    rows = (((0, 3), guards, (4,)), ((4,), (), (0,)),
            ((0,), (), (5,)), ((1,), (), (0,)), ((5,), (), (1,)),
            ((2,), (), (6, 7)), ((6,), (), (2,)), ((7,), (), (0,)))
    if guard_period is not None:
        rows += rotation(tuple(range(8, 8+guard_period)), 8+guard_period)
    return rows


def alternating_polynomial_debit(a, b, c, steps):
    pairs, odd = divmod(steps, 2)
    return pairs*(a+b)+pairs*pairs*c+odd*(a+pairs*c)


def guarded_alternating_debit(a, b, c, period, steps):
    """The guard is true at original cuts 0,period,2*period,...; period is odd."""
    events = (steps+period-1)//period
    pairs, odd = divmod(events, 2)
    return (pairs*(a+b)+c*(period*pairs*pairs-(period-1)//2*pairs)
            +odd*(a+period*pairs*c))


def exchanged_jordan_program():
    """M=[[0,A],[A,0]], A=[[1,1],[0,1]], with four positive carriers."""
    rows = (((0, 4), (), (5,)), ((5,), (), (0,)),
            ((0,), (), (8,)), ((1,), (), (8, 9)),
            ((2,), (), (6,)), ((3,), (), (6, 7)))
    return rows+tuple(((i+6,), (), (i,)) for i in range(4))


def exchanged_jordan_debit(seeds, steps):
    a, b, c, d = seeds
    pairs, odd = divmod(steps, 2)
    return pairs*(a+c)+pairs*(pairs-1)*b+pairs*pairs*d+odd*(a+2*pairs*b)


class ResourceMathematicalWitnesses(unittest.TestCase):
    def test_geometric_exact_boundaries_with_different_integer_factors(self):
        for factor in (2, 3, 5):
            raw, width = geometric_program(factor)
            for exponent in (1, 7, 61, 509):
                exact = 3*(factor**exponent-1)//(factor-1)
                for difference in (-1, 0, 1):
                    fuel = exact+difference
                    initial = dict.fromkeys(range(width), 0)
                    initial.update({0: 3, 1: fuel})
                    plan, program, values, labels = prepared(raw, initial)
                    # Iterating this small scalar sum is independent of the
                    # logarithmic helper under test, including its rounding.
                    debit, rate, crossing = 0, 3, 0
                    while debit < fuel:
                        debit += rate
                        rate *= factor
                        crossing += 1
                    with self.subTest(factor=factor, exponent=exponent, difference=difference):
                        self.assertEqual(plan.first_zero(values, labels[1]), crossing)
                        output = plan.apply(values, 10**100)
                        self.assertEqual(output[labels[0]], 3+(factor-1)*fuel)
                        self.assertEqual(output[labels[1]], 0)
                        for variable in range(2, width):
                            self.assertEqual(output[labels[variable]], 0)
                        if exponent < 10:
                            self.assertEqual(plan.apply(values, crossing), literal(program, values, crossing))

    def test_polynomial_boundaries_and_the_indefinitely_growing_d0_tail(self):
        crossing = (1 << 200)+7
        for degree in range(2, 8):
            raw, width, reserve = polynomial_program(degree)
            seeds = tuple(range(2, degree+2))
            exact = polynomial_debit(seeds, crossing)
            for difference in (-1, 0, 1):
                initial = dict.fromkeys(range(width), 0)
                initial.update(enumerate(seeds))
                initial[reserve] = exact+difference
                plan, _, values, labels = prepared(raw, initial)
                with self.subTest(degree=degree, difference=difference):
                    self.assertEqual(plan.first_zero(values, labels[reserve]), crossing+(difference > 0))
                    horizon = crossing+2
                    output = plan.apply(values, horizon)
                    self.assertEqual(output[labels[reserve]], 0)
                    for i in range(degree):
                        expected = sum(comb(horizon, j-i)*seeds[j] for j in range(i, degree))
                        self.assertEqual(output[labels[i]], expected)

    def test_one_reserve_consumed_by_distinct_geometric_rates(self):
        first, following = geometric_program(2, reserve=1, carrier=0, following=3)
        second, width = geometric_program(3, reserve=1, carrier=2, following=following)
        raw = first+second
        crossing = 127
        def debit(steps):
            return 2*(2**steps-1)+3*(3**steps-1)//2
        for difference in (-1, 0, 1):
            fuel = debit(crossing)+difference
            initial = dict.fromkeys(range(width), 0)
            initial.update({0: 2, 1: fuel, 2: 3})
            plan, _, values, labels = prepared(raw, initial)
            expected_crossing = crossing+(difference > 0)
            self.assertEqual(plan.first_zero(values, labels[1]), expected_crossing)
            before_first = 2*2**(expected_crossing-1)
            before_second = 3*3**(expected_crossing-1)
            remaining = fuel-debit(expected_crossing-1)
            first_amount = min(before_first, remaining)
            second_amount = min(before_second, remaining-first_amount)
            output = plan.apply(values, 10**100)
            self.assertEqual(output[labels[0]], before_first+first_amount)
            self.assertEqual(output[labels[2]], before_second+2*second_amount)
            self.assertEqual(output[labels[1]], 0)

    def test_huge_geometric_fuel_needs_no_exponent_sized_state(self):
        raw, width = geometric_program(2)
        initial = dict.fromkeys(range(width), 0)
        initial.update({0: 1, 1: (1 << 5000)-1})
        plan, _, values, labels = prepared(raw, initial)
        self.assertEqual(plan.first_zero(values, labels[1]), 5000)
        output = plan.apply(values, 1 << 10000)
        self.assertEqual(output[labels[0]], 1 << 5000)
        self.assertEqual(output[labels[1]], 0)

    def test_positive_unused_reserve_survives_an_empty_numeric_kernel(self):
        raw, width = geometric_program(2)
        initial = dict.fromkeys(range(width), 0)
        initial[1] = (1 << 5000)+7
        plan, _, values, labels = prepared(raw, initial)
        self.assertEqual(plan.first_zero(values, labels[1]), None)
        self.assertEqual(plan.apply(values, 1 << 6000), values)

    def test_two_phase_polynomial_thresholds_preserve_odd_original_passes(self):
        a, b, c = 3, 5, 2
        raw = alternating_polynomial_program()
        for phase in (0, 1):
            crossing = (1 << 200)+phase
            exact = alternating_polynomial_debit(a, b, c, crossing)
            for adjustment in (-1, 0, 1):
                fuel = exact+adjustment
                initial = dict.fromkeys(range(8), 0)
                initial.update({0: a, 1: b, 2: c, 3: fuel})
                plan, _, values, labels = prepared(raw, initial)
                expected_crossing = crossing+(adjustment > 0)
                self.assertEqual(plan.first_zero(values, labels[3]), expected_crossing)
                for horizon in (crossing-1, crossing, crossing+1, crossing+7):
                    pairs, odd = divmod(horizon, 2)
                    first = b+(pairs+1)*c if odd else a+pairs*c
                    second = a+pairs*c if odd else b+pairs*c
                    expected = {0: first, 1: second, 2: c,
                                3: max(0, fuel-alternating_polynomial_debit(a, b, c, horizon))}
                    output = plan.apply(values, horizon)
                    self.assertEqual(output, tuple(expected.get(v, 0) for v, _ in sorted(labels.items(), key=lambda item: item[1])))
                self.assertIsNone(plan.first_zero(values, labels[0]))

    def test_two_phase_polynomial_with_a_guard_and_an_intermediate_termination(self):
        a, b, c, period = 3, 5, 2, 3
        raw = alternating_polynomial_program(period)
        events = (1 << 200)+1
        crossing = period*(events-1)+1
        exact = guarded_alternating_debit(a, b, c, period, crossing)
        for adjustment in (-1, 0, 1):
            initial = dict.fromkeys(range(12), 0)
            initial.update({0: a, 1: b, 2: c, 3: exact+adjustment, 8: 1})
            plan, program, values, labels = prepared(raw, initial)
            self.assertEqual(plan.first_zero(values, labels[3]), crossing+period*(adjustment > 0))
            for horizon in (crossing-1, crossing, crossing+1, crossing+period):
                output = plan.apply(values, horizon)
                self.assertEqual(output[labels[3]], max(0, exact+adjustment-guarded_alternating_debit(a, b, c, period, horizon)))
                pairs, odd = divmod(horizon, 2)
                self.assertEqual(output[labels[0]], b+(pairs+1)*c if odd else a+pairs*c)
                for position in range(period):
                    self.assertEqual(output[labels[8+position]], int(position == horizon % period))
            result = plan.evaluate(values, crossing, stop_variable=labels[8])
            self.assertEqual((result.steps, result.first_zero, result.terminated), (1, 1, True))
            self.assertEqual(result.values, literal(program, values, 1))

    def test_two_phase_polynomial_uses_a_general_exchanged_jordan_state(self):
        seeds, raw = (2, 3, 5, 7), exchanged_jordan_program()
        crossing = (1 << 160)+1
        fuel = exchanged_jordan_debit(seeds, crossing)
        initial = dict.fromkeys(range(10), 0)
        initial.update(enumerate(seeds))
        initial[4] = fuel
        plan, _, values, labels = prepared(raw, initial)
        self.assertEqual(plan.first_zero(values, labels[4]), crossing)
        for horizon in (crossing-1, crossing, crossing+1):
            a, b, c, d = seeds
            expected = (c+horizon*d, d, a+horizon*b, b) if horizon & 1 else (a+horizon*b, b, c+horizon*d, d)
            output = plan.apply(values, horizon)
            self.assertEqual(tuple(output[labels[i]] for i in range(4)), expected)
            self.assertEqual(output[labels[4]], max(0, fuel-exchanged_jordan_debit(seeds, horizon)))

    def test_functional_numeric_cycles_with_transient_fanout_and_shared_component(self):
        raw = functional_program()
        fuel = (1 << 5000)+7
        initial = {0: 3, 1: 5, 2: 13, 3: fuel, 4: fuel+17,
                   5: fuel+31, 6: 0, 7: 0, 8: 0, 9: 0}
        plan, program, values, labels = prepared(raw, initial)
        expected = {3: alternating_crossing(3, 5, fuel),
                    4: alternating_crossing(5, 3, fuel+17),
                    5: 1+alternating_crossing(3, 5, fuel+31-13)}
        for variable, first in expected.items():
            self.assertEqual(plan.first_zero(values, labels[variable]), first)
        # The support of the three carriers is constant, while their numeric
        # values rotate. The transient third carrier loses its own old value.
        self.assertEqual(plan.first_zero(values, labels[0]), None)
        for horizon in (1, 2, 3, 19):
            self.assertEqual(plan.apply(values, horizon), literal(program, values, horizon))
        horizon = (1 << 6000)+1
        output = plan.apply(values, horizon)
        self.assertEqual(tuple(output[labels[v]] for v in range(3)), (5, 3, 3))
        self.assertTrue(all(not output[labels[v]] for v in range(3, 10)))

    def test_guard_free_pair_ring_shares_one_mode_for_all_numeric_signs(self):
        pairs = 5
        raw = tuple(((2*i, 2*i+1), (),
                     (2*((i+1) % pairs), 2*((i+1) % pairs)+1)) for i in range(pairs))
        plan, program, _, labels = prepared(raw, dict.fromkeys(range(2*pairs), 1))
        for mode in product((-1, 0, 1), repeat=pairs):
            initial = {2*i: 1+(sign > 0) for i, sign in enumerate(mode)}
            initial.update({2*i+1: 1+(sign < 0) for i, sign in enumerate(mode)})
            values = tuple(initial[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
            self.assertEqual(plan.apply(values, 10**100), literal(program, values, 2))
        solver = plan.parts[0].word.solver()
        self.assertEqual(len(solver.modes), 1)

    def test_only_an_observed_pair_member_distinguishes_its_two_guard_modes(self):
        raw = (((0, 1), (), (2, 3)), ((2, 3), (), (0, 1)), ((4,), (0,), (5,)))
        plan, program, _, labels = prepared(raw, dict.fromkeys(range(6), 0))
        for first_sign, second_sign in product((-1, 0, 1), repeat=2):
            initial = {0: int(first_sign > 0), 1: int(first_sign < 0),
                       2: int(second_sign > 0), 3: int(second_sign < 0), 4: 3, 5: 2}
            values = tuple(initial[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
            self.assertEqual(plan.apply(values, 100), literal(program, values, 2))
            self.assertEqual(plan.first_zero(values, labels[4]), 1 if first_sign > 0 else None)
        reduced = next(part for part in plan.parts if part.word._strategy == 'reduced')
        self.assertEqual(len(reduced.word.solver().modes), 2)


class NativeResourceMathematicalWitnesses(unittest.TestCase):
    def test_gmp_two_phase_parities_zero_prefix_and_two_reserves(self):
        crossing = (1 << 2500)+1
        with Native() as native:
            for a, b, c in ((3, 5, 2), (3, 0, 2), (0, 5, 2)):
                raw = alternating_polynomial_program()
                raw = raw[:2]+(((1, 8), (), (4,)), ((4,), (), (1,)))+raw[2:]
                def first_debit(count):
                    return alternating_polynomial_debit(a, b, c, count)
                def second_debit(count):
                    return alternating_polynomial_debit(b, a, c, count)-(count//2)*c
                initial = dict.fromkeys(range(9), 0)
                initial.update({0: a, 1: b, 2: c, 3: first_debit(crossing)+1,
                                8: second_debit(crossing-5)})
                plan, program, values, labels = prepared(raw, initial)
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                text = f'{len(values)} '+' '.join(map(str, values))
                for variable, first in ((3, crossing+1), (8, crossing-5)):
                    self.assertEqual(plan.first_zero(values, labels[variable]), first)
                    self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[variable]} {text}')['step'], first)
                for horizon in (1, crossing-6, crossing-5, crossing-1, crossing, crossing+1):
                    output = tuple(native.request(f'applyl0 {identifier} {horizon} {text}')['values'])
                    pairs, odd = divmod(horizon, 2)
                    expected = {0: b+(pairs+1)*c if odd else a+pairs*c,
                                1: a+pairs*c if odd else b+pairs*c, 2: c,
                                3: max(0, initial[3]-first_debit(horizon)),
                                8: max(0, initial[8]-second_debit(horizon))}
                    self.assertEqual(output, tuple(expected.get(v, 0) for v, _ in sorted(labels.items(), key=lambda item: item[1])))
                    self.assertEqual(plan.apply(values, horizon), output)
                    if horizon == 1:
                        self.assertEqual(output, literal(program, values, 1))

    def test_gmp_two_phase_guard_observes_original_cuts(self):
        a, b, c, period = 3, 5, 2, 3
        events = (1 << 2500)+1
        crossing = period*(events-1)+1
        exact = guarded_alternating_debit(a, b, c, period, crossing)
        raw = alternating_polynomial_program(period)
        initial = dict.fromkeys(range(12), 0)
        initial.update({0: a, 1: b, 2: c, 3: exact+1, 8: 1})
        plan, program, values, labels = prepared(raw, initial)
        with Native() as native:
            identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
            text = f'{len(values)} '+' '.join(map(str, values))
            self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[3]} {text}')['step'], crossing+period)
            self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[8]} {text}')['step'], 1)
            for horizon in (1, crossing-1, crossing, crossing+1, crossing+period):
                output = tuple(native.request(f'applyl0 {identifier} {horizon} {text}')['values'])
                self.assertEqual(output[labels[3]], max(0, exact+1-guarded_alternating_debit(a, b, c, period, horizon)))
                pairs, odd = divmod(horizon, 2)
                self.assertEqual(output[labels[0]], b+(pairs+1)*c if odd else a+pairs*c)
                self.assertEqual(output[labels[1]], a+pairs*c if odd else b+pairs*c)
                for position in range(period):
                    self.assertEqual(output[labels[8+position]], int(position == horizon % period))
                if horizon == 1:
                    self.assertEqual(output, literal(program, values, 1))

    def test_gmp_two_phase_general_exchanged_jordan_state(self):
        seeds, raw = (2, 3, 5, 7), exchanged_jordan_program()
        crossing = (1 << 2500)+1
        fuel = exchanged_jordan_debit(seeds, crossing)
        initial = dict.fromkeys(range(10), 0)
        initial.update(enumerate(seeds))
        initial[4] = fuel
        plan, _, values, labels = prepared(raw, initial)
        with Native() as native:
            identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
            text = f'{len(values)} '+' '.join(map(str, values))
            self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[4]} {text}')['step'], crossing)
            for horizon in (crossing-1, crossing, crossing+1):
                output = tuple(native.request(f'applyl0 {identifier} {horizon} {text}')['values'])
                a, b, c, d = seeds
                expected = (c+horizon*d, d, a+horizon*b, b) if horizon & 1 else (a+horizon*b, b, c+horizon*d, d)
                self.assertEqual(tuple(output[labels[i]] for i in range(4)), expected)
                self.assertEqual(output[labels[4]], max(0, fuel-exchanged_jordan_debit(seeds, horizon)))

    def test_gmp_matches_scalar_geometric_and_polynomial_boundaries(self):
        fixtures = []
        raw, width = geometric_program(3)
        fuel = (3**300-1)//2
        initial = dict.fromkeys(range(width), 0)
        initial.update({0: 1, 1: fuel})
        fixtures.append((raw, initial, 1, 300, 10**100, {0: 1+2*fuel, 1: 0}))
        raw, width, reserve = polynomial_program(4)
        seeds, crossing = (2, 3, 4, 5), (1 << 200)+7
        initial = dict.fromkeys(range(width), 0)
        initial.update(enumerate(seeds))
        initial[reserve] = polynomial_debit(seeds, crossing)
        horizon = crossing+2
        expected = {i: sum(comb(horizon, j-i)*seeds[j] for j in range(i, 4)) for i in range(4)}
        expected[reserve] = 0
        fixtures.append((raw, initial, reserve, crossing, horizon, expected))
        raw = functional_program()
        fuel = (1 << 5000)+7
        initial = {0: 3, 1: 5, 2: 13, 3: fuel, 4: fuel+17,
                   5: fuel+31, 6: 0, 7: 0, 8: 0, 9: 0}
        fixtures.append((raw, initial, 5, 1+alternating_crossing(3, 5, fuel+31-13),
                         (1 << 6000)+1, {0: 5, 1: 3, 2: 3}))
        raw, width = geometric_program(2)
        initial = dict.fromkeys(range(width), 0)
        initial[1] = (1 << 5000)+7
        fixtures.append((raw, initial, 1, None, 1 << 6000, {1: initial[1]}))
        with Native() as native:
            for raw, initial, reserve, crossing, horizon, expected in fixtures:
                plan, _, values, labels = prepared(raw, initial)
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                text = f'{len(values)} '+' '.join(map(str, values))
                answer = native.request(f'firstzeroknown {identifier} {labels[reserve]} {text}')
                self.assertEqual(answer['step'], crossing)
                output = tuple(native.request(f'applyl0 {identifier} {horizon} {text}')['values'])
                for variable in initial:
                    self.assertEqual(output[labels[variable]], expected.get(variable, 0))


if __name__ == '__main__':
    unittest.main()
