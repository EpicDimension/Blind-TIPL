"""Exact per-query phase jumps through the Python and GMP L0 engines."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from math import comb
from pathlib import Path
from random import Random
import subprocess
import sys
import tempfile
import unittest

from d0 import Pool
from l0_generic import GenericPlan
from l0_words import Ledger, Limits as CacheLimits
from native_test_paths import test_subprocess_env
from pid import Call, Limits, decode, encode
from test_d0_sqlite import BUILD, HERE, Native
from test_hierarchy import literal_hierarchy
from test_l0_date_only import decimal_integers, native_batch
from test_l0_total_regression import literal


L0 = Limits(max_depth=0)
STATE_EDGE_PID = 18446744073693825536
STATE_EDGE = (379, 0, 435, 272, 345, 312, 432, 376, 379)
LATE_STATE_EDGE = (379, 0, 435, 272, 690, 312, 432, 376, 379)
DATE_EDGE_PID = 128290968324991433718280
DATE_EDGE = (1, 50, 0, 0, 0, 13, 0, 0, 1)
LATE_DATE_EDGE = (1, 150, 0, 0, 0, 13, 0, 0, 1)
WEAK_PID = 18446744073696859617
WEAK = (816383903715, 0, 650467538456, 765797260333, 761148855935, 573312828999, 0)
DORMANT_PID = 18446744073676914033
DORMANT = (151, 220, 109, 103, 378, 240, 167)
CYCLE_PID = 18446744073677010882
CYCLE = (7, 6, 7, 960, 51158, 102, 4, 1, 36)

# Each pair copies a running sum and restores its source. The delta debits
# the cubic sum from the fuel, which reaches zero at the exact tied minimum.
CUBIC = (
    ((0,), (), (1, 2)), ((1,), (), (0,)),
    ((2,), (), (1, 3)), ((1,), (), (2,)),
    ((3,), (), (1, 4)), ((1,), (), (3,)),
    ((4,), (), (1, 5)), ((1,), (), (4,)),
    ((5, 6), (), ()),
)

# The first source is restored and the second is doubled after its debit.
# A large date query must avoid computing an exponentially large value.
PERMANENT = (
    ((0, 1), (), (2,)), ((2,), (), (0,)),
    ((1,), (), (3, 4)), ((3,), (), (1,)), ((4,), (), (1,)),
)
N = (1 << 128) + 13
FUEL = comb(N+3, 4)
LONG = (1, 0, 0, 0, 0, 0, FUEL)
EXPONENTIAL = (1, 3, 0, 0, 0)

GUARDED = (
    ((0, 1), (2, 3), (4, 5)), ((4,), (), (0,)), ((5,), (), (1,)),
    ((2,), (), (6,)), ((7,), (), (2,)), ((6,), (), (7,)),
)


def cubic_state(elapsed, fuel=FUEL):
    return (1, 0, elapsed, comb(elapsed+1, 2), comb(elapsed+2, 3),
            0, fuel-comb(elapsed+3, 4))


def encoded(rows, values):
    pid, names = encode(rows, limits=L0, index_to_name=True)
    return pid, names, tuple(values[v] for v in names)


def analyze(pid):
    return f'analyze {pid} 0 - - -'


def command(identifier, operation, values, horizon=None, stop=None):
    args = [operation, identifier]
    if horizon is not None:
        args.append(horizon)
    if stop is not None:
        args.append(stop)
    return ' '.join(map(str, (*args, len(values), *values)))


def native_queries(pid, values, queries, *, hierarchy=False):
    request = f'analyze {pid} - - - -' if hierarchy else analyze(pid)
    identifier = native_batch([request])[0]['id']
    before, *answers, after = native_batch([request, 'stats',
        *(command(identifier, op, values, time, stop) for op, time, stop in queries),
        'stats'])[1:]
    return answers, before, after


def clocked(payload, initial, budget):
    reserve, quantum, timer, scratch, counter = range(len(initial), len(initial)+5)
    rows = (((reserve, quantum), (), (timer, scratch)),
            Call(((timer,), (), (counter,)), payload),
            ((scratch,), (), (quantum,)))
    pid, names = encode(rows, index_to_name=True)
    values = initial+(budget, 2, 0, 0, 0)
    return pid, names, tuple(values[v] for v in names)


def sampled_child():
    ticks = 2*N
    fuel = comb(ticks+3, 4)
    pid, names, values = clocked(CUBIC, LONG[:-1]+(fuel,), ticks+2)
    expected = cubic_state(ticks, fuel)+(2, 2, 0, 0, ticks)
    return pid, values, names.index(6), tuple(expected[v] for v in names)


def rotating_debit(period, copies):
    copies = (((7,), (6,), (8,)), ((8,), (), (7,)))*copies
    rotor = (((9,), (6,), (9+period,)),
             *(((v,), (), (v-1,)) for v in range(10, 10+period)))
    return copies+rotor+CUBIC, LONG+(1, 0, 1)+(0,)*period


def wide_polynomial():
    # A five-pass rotor keeps the same fuel guard live in 116 copy pairs.
    return encoded(*rotating_debit(5, 116))


def unsampled_child():
    # The first guard swaps at each tick. The second makes this observer
    # depend on the delta's fuel, which keeps the zero inside the D1 child.
    payload = CUBIC+(
        ((7,), (6, 9), (8,)), ((8,), (10,), (7,)),
        ((9,), (), (11,)), ((10,), (), (9,)), ((11,), (), (10,)),
    )
    initial = LONG[:-1]+(comb(7, 4), 13, 0, 1, 0, 0)
    pid, names, values = clocked(payload, initial, 260)
    return pid, values, names.index(7), literal(payload, initial, 1, 7).first_zero


def random_words():
    rng = Random(107267)
    for _ in range(24):
        rows = []
        for index in range(rng.randrange(2, 7)):
            sources = 2 if index == 0 else rng.randrange(1, 3)
            guards = 2 if index == 0 else rng.randrange(3)
            targets = rng.randrange(3)
            selected = rng.sample(range(6), sources+guards+targets)
            rows.append((tuple(selected[:sources]), tuple(selected[sources:sources+guards]),
                         tuple(selected[sources+guards:])))
        pid, names = encode(tuple(rows), limits=L0, index_to_name=True)
        for _ in range(3):
            values = tuple(rng.choice((0, 1, 2, 3, 7, (1 << 65)+3)) for _ in range(6))
            yield pid, tuple(values[v] for v in names), rng.randrange(len(names))


def long_python_public():
    pid, names, values = encoded(CUBIC, LONG)
    stop = names.index(6)
    target = Pool().analyze(pid, L0)
    before = target.first_zero_until(values, N-1, stop)
    assert (before.status, before.steps) == ('UP_TO', N-1)
    result = target.evaluate(values, N+1, stop_variable=stop)
    assert result.first_zero == result.steps == N
    assert result.values == tuple(cubic_state(N)[v] for v in names)
    answer = target.first_zero_global(values, stop)
    assert (answer.status, answer.steps) == ('FOUND', N)

    pid, names, values = encoded(PERMANENT, EXPONENTIAL)
    target = Pool().analyze(pid, L0)
    stop = names.index(1)
    assert target.first_zero_until(values, 1 << 128, stop).status == 'NEVER'
    assert target.first_zero_global(values, stop).status == 'NEVER'


def sparse_python_public():
    pid, values, stop, expected = sampled_child()
    analysis = Pool().analyze(pid)
    before = analysis.first_zero_until(values, N-1, stop)
    assert (before.status, before.steps) == ('UP_TO', N-1)
    date = analysis.first_zero_until(values, N, stop)
    assert (date.status, date.steps) == ('FOUND', N)
    result = analysis.evaluate(values, N+1, stop_variable=stop)
    assert (result.values, result.steps, result.first_zero) == (expected, N, N)


def wide_python_public():
    pid, names, values = wide_polynomial()
    analysis = Pool().analyze(pid, L0)
    for horizon, expected in ((N-1, ('UP_TO', N-1)), (N+1, ('FOUND', N))):
        answer = analysis.first_zero_until(values, horizon, names.index(6))
        assert (answer.status, answer.steps) == expected


class DynamicPhaseTests(unittest.TestCase):
    def test_state_warming_keeps_the_date_probe_available(self):
        pid = 18446744073705162587
        rows = decode(pid, limits=L0)
        pool = Pool()
        analysis = pool.analyze(pid, L0)
        horizon = 16385
        fixtures = ((9, 9, 0, 10, fuel, 1, 0, 0, 0, 0) for fuel in (16385, 16386))
        request = analyze(pid)
        identifier = native_batch([request])[0]['id']
        commands = [request]
        for entry in fixtures:
            self.assertEqual(analysis.apply(entry, horizon), literal(rows, entry, horizon).values)
            self.assertEqual(analysis.first_zero_until(entry, horizon, 0).status, 'NEVER')
            commands.append(command(identifier, 'applyl0', entry, horizon))
            commands.append(command(identifier, 'firstzerountil', entry, horizon, 0))
        with decimal_integers():
            replies = native_batch(commands)
        self.assertEqual([row['status'] for row in replies[2::2]], ['NEVER', 'NEVER'])

    def test_python_bounded_state_skips_far_future_policy_exit(self):
        from l0_dynamic import DynamicLimits, advance

        fuel = comb((1 << 4096)+16, 4)
        horizon = 1025
        result = advance(CUBIC, LONG[:-1]+(fuel,), horizon,
                         limits=DynamicLimits(work=640))
        self.assertTrue(result.complete)
        self.assertEqual((result.steps, result.values), (horizon, cubic_state(horizon, fuel)))
        self.assertGreater(result.stats.get('dynamic_polynomial', 0), 0)

    def test_python_bounded_state_stops_at_full_and_partial_blocks(self):
        from l0_dynamic import advance

        # The fuel's last positive guard is read before the debit in each pass.
        rotate = (((7,), (6,), (9,)), ((8,), (), (7,)), ((9,), (), (8,)))
        rows = rotate+CUBIC
        fuel = comb(83, 4)
        initial = LONG[:-1]+(fuel, 1, 0, 0)
        for horizon in (79, 80, 81, 82):
            with self.subTest(horizon=horizon):
                result = advance(rows, initial, horizon)
                self.assertTrue(result.complete)
                self.assertEqual((result.steps, result.values),
                                 (horizon, literal(rows, initial, horizon).values))
                self.assertGreater(result.stats.get('dynamic_polynomial', 0), 0)

    def test_python_long_policy_trace_keeps_exact_dates_and_state(self):
        from l0_dynamic import DynamicLimits, advance

        for period, copies in ((6, 0), (10, 116)):
            rows, initial = rotating_debit(period, copies)
            with self.subTest(period=period):
                for horizon, status in ((N-1, 'UP_TO'), (N+1, 'FOUND')):
                    result = advance(rows, initial, horizon, 6, date_only=True)
                    self.assertTrue(result.complete)
                    self.assertEqual((result.status, result.steps), (status, min(N, horizon)))
                horizon = N-1
                rotor = [0]*(period+1)
                rotor[-horizon % period] = 1
                result = advance(rows, initial, horizon)
                self.assertTrue(result.complete)
                self.assertEqual((result.steps, result.values),
                                 (horizon, cubic_state(horizon)+(1, 0)+tuple(rotor)))
                medium = advance(rows, initial, 10000)
                rotor = [0]*(period+1)
                rotor[-10000 % period] = 1
                self.assertTrue(medium.complete)
                self.assertGreater(medium.stats['literal_passes'], 32)
                self.assertEqual(medium.values, cubic_state(10000)+(1, 0)+tuple(rotor))

        rows, initial = rotating_debit(10, 116)
        limited = advance(rows, initial, N+1, 6, date_only=True,
                          limits=DynamicLimits(cells=179500))
        self.assertFalse(limited.complete)
        self.assertGreaterEqual(limited.steps, 32)
        self.assertLess(limited.steps, 64)
        self.assertEqual(limited.values, literal(rows, initial, limited.steps).values)

    def test_python_reproves_a_long_phase_before_speculative_static_cooking(self):
        rows, initial = rotating_debit(10, 116)
        plan = GenericPlan(rows, len(initial), ledger=Ledger())
        snapshot = plan.export()
        horizon, date = 10000, 9999
        fuel = comb(date+3, 4)
        changed = initial[:6]+(fuel,)+initial[7:]
        self.assertTrue(plan.run(initial, horizon).stats.get('dynamic_completed'))
        result = plan.run(changed, horizon, 6)
        self.assertTrue(result.stats.get('dynamic_completed'))
        self.assertEqual((result.values, result.steps, result.first_zero),
                         (literal(rows, changed, date).values, date, date))

        answer = plan.run_bounded(initial, horizon, 6)
        self.assertEqual((answer.status, answer.steps), ('UP_TO', horizon))
        self.assertTrue(answer.stats.get('dynamic_completed'))
        answer = plan.run_bounded(changed, horizon, 6)
        self.assertEqual((answer.status, answer.steps), ('FOUND', date))
        self.assertTrue(answer.stats.get('dynamic_completed'))
        self.assertEqual(plan.export(), snapshot)

    def test_python_polynomial_roots_include_tangencies(self):
        from l0_dynamic import binomial_value, first_nonpositive

        tangent = (N*N, 1-2*N, 2)
        self.assertIsNone(first_nonpositive(tangent, 0, N-1))
        self.assertEqual(first_nonpositive(tangent, 0), N)
        self.assertEqual(first_nonpositive(tangent, N-1, N+1), N)
        rng = Random(8592)
        for degree in range(7):
            for _ in range(24):
                coefficients = tuple(rng.randrange(-60, 61) for _ in range(degree+1))
                left = rng.randrange(15)
                wanted = next((k for k in range(left, 64)
                               if sum(comb(k, i)*a for i, a in enumerate(coefficients)) <= 0), None)
                self.assertEqual(first_nonpositive(coefficients, left, 63), wanted)
                self.assertEqual(binomial_value(coefficients, left),
                                 sum(comb(left, i)*a for i, a in enumerate(coefficients)))

    def test_python_corrected_kernel_stops_at_the_first_bad_block(self):
        from l0_dynamic import advance

        rows = decode(STATE_EDGE_PID, limits=L0)
        for values, at in ((STATE_EDGE, 218), (LATE_STATE_EDGE, 761)):
            for horizon in (at-1, at, at+1):
                out = advance(rows, values, horizon)
                self.assertTrue(out.complete)
                self.assertEqual((out.values, out.steps), (literal(rows, values, horizon).values, horizon))
                self.assertGreater(out.stats.get('dynamic_polynomial', 0), 0)
        rows = decode(DATE_EDGE_PID, limits=L0)
        # The public date entry point first executes one exact pass.
        for values, at in ((DATE_EDGE, 102), (LATE_DATE_EDGE, 302)):
            prefix = literal(rows, values, 1).values
            for horizon in (at-1, at, at+1):
                out = advance(rows, prefix, horizon-1, 5, date_only=True)
                self.assertTrue(out.complete)
                self.assertEqual((out.status, out.steps+1),
                                 ('UP_TO', horizon) if horizon < at else ('FOUND', at))
                self.assertGreater(out.stats.get('dynamic_polynomial', 0), 0)

    def test_python_dynamic_proofs_are_transient(self):
        from l0_dynamic import advance

        ledger = Ledger()
        plan = GenericPlan(CUBIC, len(LONG), ledger=ledger)
        saved = plan.export()
        result = plan.run(LONG, N+1, 6)
        self.assertEqual((result.values, result.steps, result.first_zero), (cubic_state(N), N, N))
        self.assertGreater(result.stats.get('dynamic_polynomial', 0), 0)
        self.assertEqual((plan.export(), ledger.nodes, ledger.bytes), (saved, 0, 0))

        out = advance(PERMANENT, EXPONENTIAL, 1 << 128, 1, date_only=True)
        self.assertEqual((out.status, out.complete, out.values), ('NEVER', True, None))
        self.assertGreater(out.stats.get('dynamic_permanent', 0), 0)

    def test_python_work_and_output_budget_keep_exact_resume_state(self):
        from l0_dynamic import DynamicLimits, advance

        work = advance(CUBIC, LONG, N, 6, limits=DynamicLimits(work=80))
        output = advance(PERMANENT, EXPONENTIAL, 1 << 128, limits=DynamicLimits(output_bits=128))
        for rows, values, out in ((CUBIC, LONG, work), (PERMANENT, EXPONENTIAL, output)):
            self.assertFalse(out.complete)
            self.assertGreater(out.steps, 0)
            self.assertEqual(out.values, literal(rows, values, out.steps).values)
            self.assertEqual(out.stats.get('dynamic_budget_declined'), 1)
        date = advance(PERMANENT, EXPONENTIAL, 1 << 128, 1, date_only=True,
                       limits=DynamicLimits(output_bits=128))
        self.assertEqual((date.status, date.complete, date.values), ('NEVER', True, None))

        plan = GenericPlan(CUBIC, len(LONG), limits=CacheLimits(work=1))
        result = plan.run(LONG, 128, 6)
        self.assertEqual(result.values, literal(CUBIC, LONG, 128).values)
        self.assertEqual(result.stats.get('dynamic_budget_declined'), 1)

    def test_python_dormant_probe_resumes_at_exact_pass(self):
        from l0_dynamic import advance

        rows = decode(DORMANT_PID, limits=L0)
        out = advance(rows, DORMANT, 257, 1, date_only=True)
        self.assertFalse(out.complete)
        self.assertGreater(out.steps, 0)
        self.assertLess(out.steps, 36)
        self.assertEqual((out.values, out.status), (literal(rows, DORMANT, out.steps).values, 'UP_TO'))
        analysis = Pool().analyze(DORMANT_PID, L0)
        date = analysis.first_zero_until(DORMANT, 257, 1)
        self.assertEqual((date.status, date.steps), ('FOUND', 36))
        stopped = analysis.evaluate(DORMANT, 257, stop_variable=1)
        self.assertEqual((stopped.values, stopped.steps, stopped.first_zero),
                         (literal(rows, DORMANT, 36).values, 36, 36))

    def test_python_cycles_across_different_proved_phases(self):
        from l0_dynamic import advance

        rows = decode(CYCLE_PID, limits=L0)
        date = advance(rows, CYCLE, None, 6, date_only=True)
        self.assertEqual((date.complete, date.status, date.values), (True, 'NEVER', None))
        self.assertGreater(date.stats.get('dynamic_cycles', 0), 0)
        horizon = 250001
        state = advance(rows, CYCLE, horizon)
        self.assertEqual((state.complete, state.steps, state.values),
                         (True, horizon, literal(rows, CYCLE, horizon).values))
        self.assertGreater(state.stats.get('dynamic_cycles', 0), 0)

    def test_native_dormant_probe_resumes_at_exact_pass(self):
        got, before, after = native_queries(DORMANT_PID, DORMANT, (
            ('firstzerountil', 257, 1), ('evaluatel0', 257, 1),
        ))
        rows = decode(DORMANT_PID, limits=L0)
        self.assertEqual((got[0]['status'], got[0]['steps']), ('FOUND', 36))
        self.assertEqual((tuple(got[1]['values']), got[1]['steps'], got[1]['first_zero']),
                         (literal(rows, DORMANT, 36).values, 36, 36))
        self.assertGreater(after['dynamic_queries'], before['dynamic_queries'])

    def test_python_public_state_and_stop_at_changed_partial_block(self):
        pool = Pool()
        word = pool.analyze(STATE_EDGE_PID, L0)
        rows = decode(STATE_EDGE_PID, limits=L0)
        for values, at in ((STATE_EDGE, 218), (LATE_STATE_EDGE, 761)):
            for horizon in (at-1, at, at+1):
                with self.subTest(horizon=horizon):
                    self.assertEqual(word.apply(values, horizon), literal(rows, values, horizon).values)
        word = pool.analyze(DATE_EDGE_PID, L0)
        for values, at in ((DATE_EDGE, 102), (LATE_DATE_EDGE, 302)):
            for horizon in (at-1, at, at+1):
                with self.subTest(horizon=horizon):
                    answer = word.first_zero_until(values, horizon, 5)
                    self.assertEqual((answer.status, answer.steps),
                                     ('UP_TO', horizon) if horizon < at else ('FOUND', at))

    def test_python_public_large_dates(self):
        run = subprocess.run(
            (sys.executable, '-B', '-c', 'from test_l0_dynamic import long_python_public; long_python_public()'),
            cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_native_public_state_and_stop_at_changed_partial_block(self):
        rows = decode(STATE_EDGE_PID, limits=L0)
        for values, at in ((STATE_EDGE, 218), (LATE_STATE_EDGE, 761)):
            horizons = (at, at-1, at+1)
            got, before, after = native_queries(STATE_EDGE_PID, values,
                                               [('applyl0', h, None) for h in horizons])
            self.assertEqual([tuple(row['values']) for row in got],
                             [literal(rows, values, h).values for h in horizons])
            if at == 761:
                self.assertGreater(after['dynamic_jumps'], before['dynamic_jumps'])
        for values, at in ((DATE_EDGE, 102), (LATE_DATE_EDGE, 302)):
            got, before, after = native_queries(DATE_EDGE_PID, values,
                                               [('firstzerountil', h, 5) for h in (at, at-1, at+1)])
            self.assertEqual([(row['status'], row['steps']) for row in got],
                             [('FOUND', at), ('UP_TO', at-1), ('FOUND', at)])
            if at == 302:
                self.assertGreater(after['dynamic_jumps'], before['dynamic_jumps'])

    def test_native_public_large_dates_use_dynamic_proofs(self):
        pid, names, values = encoded(CUBIC, LONG)
        stop = names.index(6)
        got, before, after = native_queries(pid, values, (
            ('firstzerountil', N-1, stop), ('evaluatel0', N+1, stop), ('firstzeroglobal', None, stop),
        ))
        self.assertEqual((got[0]['status'], got[0]['steps']), ('UP_TO', N-1))
        self.assertEqual((got[1]['steps'], got[1]['first_zero'], got[1]['terminated']), (N, N, True))
        self.assertEqual(tuple(got[1]['values']), tuple(cubic_state(N)[v] for v in names))
        self.assertEqual((got[2]['status'], got[2]['steps']), ('FOUND', N))
        self.assertGreater(after['dynamic_proofs'], before['dynamic_proofs'])

        pid, names, values = encoded(PERMANENT, EXPONENTIAL)
        stop = names.index(1)
        got, before, after = native_queries(pid, values, (
            ('firstzerountil', 1 << 128, stop), ('firstzeroglobal', None, stop),
        ))
        self.assertEqual([row['status'] for row in got], ['NEVER', 'NEVER'])
        self.assertGreater(after['dynamic_proofs'], before['dynamic_proofs'])

    def test_python_wide_phase_with_repeated_guard(self):
        run = subprocess.run(
            (sys.executable, '-B', '-c', 'from test_l0_dynamic import wide_python_public; wide_python_public()'),
            cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_native_wide_phase_with_repeated_guard(self):
        pid, names, values = wide_polynomial()
        stop = names.index(6)
        got, before, after = native_queries(pid, values, (
            ('firstzerountil', N-1, stop), ('firstzerountil', N+1, stop),
        ))
        self.assertEqual([(row['status'], row['steps']) for row in got],
                         [('UP_TO', N-1), ('FOUND', N)])
        self.assertGreater(after['dynamic_proofs'], before['dynamic_proofs'])

    def test_python_sparse_child_clock_finds_sampled_huge_date(self):
        run = subprocess.run(
            (sys.executable, '-B', '-c', 'from test_l0_dynamic import sparse_python_public; sparse_python_public()'),
            cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_native_sparse_child_clock_finds_sampled_huge_date(self):
        pid, values, stop, expected = sampled_child()
        got, before, after = native_queries(pid, values, (
            ('firstzerountil', N-1, stop), ('firstzerountil', N, stop), ('evaluatel0', N+1, stop),
        ), hierarchy=True)
        self.assertEqual([(row['status'], row['steps']) for row in got[:2]],
                         [('UP_TO', N-1), ('FOUND', N)])
        self.assertEqual((tuple(got[2]['values']), got[2]['steps'], got[2]['first_zero']),
                         (expected, N, N))
        self.assertGreater(after['dynamic_proofs'], before['dynamic_proofs'])

    def test_unsampled_child_zero_is_not_a_root_stop(self):
        pid, values, stop, child_date = unsampled_child()
        self.assertEqual(child_date, 1)
        rows = decode(pid)
        queries = []
        analysis = Pool().analyze(pid)
        for horizon in (1, 3, 80):
            with self.subTest(horizon=horizon):
                expected, elapsed, first, terminated = literal_hierarchy(rows, values, horizon, stop)
                self.assertEqual((first, terminated), (None, False))
                result = analysis.evaluate(values, horizon, stop_variable=stop)
                date = analysis.first_zero_until(values, horizon, stop)
                self.assertEqual((result.values, result.steps, result.terminated),
                                 (expected, elapsed, False))
                self.assertIn(date.status, ('UP_TO', 'NEVER'))
                queries.extend((('evaluatel0', horizon, stop), ('firstzerountil', horizon, stop)))
        got, before, after = native_queries(pid, values, queries, hierarchy=True)
        for horizon, state, date in zip((1, 3, 80), got[::2], got[1::2], strict=True):
            expected = literal_hierarchy(rows, values, horizon, stop)[0]
            self.assertEqual((tuple(state['values']), state['steps'], state['terminated']),
                             (expected, horizon, False))
            self.assertIn(date['status'], ('UP_TO', 'NEVER'))
        self.assertGreater(after['dynamic_queries'], before['dynamic_queries'])

    def compare_literal(self, native=None):
        pool = Pool()
        guarded = (
            (7, 7, 1, 1, 0, 0, 0, 0), (2, 7, 1, 1, 0, 0, 0, 0),
            (7, 2, 1, 1, 0, 0, 0, 0), (7, 7, 1, 0, 0, 0, 0, 0),
            (7, 7, 0, 1, 0, 0, 0, 1), (0, 7, 1, 1, 0, 0, 0, 0),
        )
        fixtures = list(random_words())
        for value in guarded:
            pid, names, values = encoded(GUARDED, value)
            fixtures.extend((pid, values, names.index(stop)) for stop in (0, 1, 2, 3))
        for pid, values, stop in fixtures:
            rows = decode(pid, limits=L0)
            if native is None:
                analysis = pool.analyze(pid, L0)
            else:
                identifier = native.request(analyze(pid))['id']
            for horizon in (1, 257):
                with self.subTest(pid=pid, values=values, stop=stop, horizon=horizon):
                    full = literal(rows, values, horizon).values
                    expected = literal(rows, values, horizon, stop)
                    if native is None:
                        self.assertEqual(analysis.apply(values, horizon), full)
                        result = analysis.evaluate(values, horizon, stop_variable=stop)
                        date = analysis.first_zero_until(values, horizon, stop)
                        state = (result.values, result.steps, result.first_zero, result.terminated)
                        status, steps = date.status, date.steps
                    else:
                        got = native.request(command(identifier, 'applyl0', values, horizon))
                        self.assertEqual(tuple(got['values']), full)
                        result = native.request(command(identifier, 'evaluatel0', values, horizon, stop))
                        date = native.request(command(identifier, 'firstzerountil', values, horizon, stop))
                        state = (tuple(result['values']), result['steps'], result['first_zero'], result['terminated'])
                        status, steps = date['status'], date['steps']
                    output, elapsed, recorded_date, terminated = state
                    self.assertEqual((output, elapsed, terminated),
                                     (expected.values, expected.steps, expected.first_zero is not None))
                    if terminated:
                        self.assertEqual(recorded_date, expected.first_zero)
                    elif recorded_date is not None:
                        self.assertGreater(recorded_date, horizon)
                    if expected.first_zero is None:
                        self.assertIn(status, ('UP_TO', 'NEVER'))
                        if status == 'UP_TO':
                            self.assertEqual(steps, horizon)
                    else:
                        self.assertEqual((status, steps), ('FOUND', expected.first_zero))

    def test_python_random_and_guarded_words_match_literal(self):
        self.compare_literal()

    def test_native_random_and_guarded_words_match_literal(self):
        with Native() as native:
            self.compare_literal(native)

    def test_weak_global_fallback_survives_sqlite_cross_process(self):
        from l0_dynamic import advance

        pool = Pool()
        proof = pool.analyze(WEAK_PID, L0)
        plan = proof.parts[0].word.generic()
        self.assertFalse(advance(decode(WEAK_PID, limits=L0), WEAK, None, 0,
                                 date_only=True, idle=31).complete)
        self.assertTrue(plan.prepare_phase(2))
        self.assertEqual(proof.first_zero_global(WEAK, 0).status, 'NEVER')
        saved = plan.export()

        dynamic = pool.analyze(STATE_EDGE_PID, L0)
        expected = literal(decode(STATE_EDGE_PID, limits=L0), LATE_STATE_EDGE, 761).values
        self.assertEqual(dynamic.apply(LATE_STATE_EDGE, 761), expected)

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            source = Path(folder)/'python.sqlite3'
            target = Path(folder)/'native.sqlite3'
            pool.save(source)
            with Native() as native:
                loaded = native.request('load '+json.dumps(source.as_posix()), allow_error=True)
                if loaded == {'error': 'SQLite support was disabled at build time'}:
                    self.skipTest('native build has no SQLite')
                self.assertTrue(loaded.get('loaded'), loaded)
                identifier = native.request(analyze(WEAK_PID))['id']
                self.assertEqual(native.request(command(identifier, 'firstzeroglobal', WEAK, stop=0))['status'],
                                 'NEVER')
                identifier = native.request(analyze(STATE_EDGE_PID))['id']
                before = native.request('stats')
                result = native.request(command(identifier, 'applyl0', LATE_STATE_EDGE, 761))
                self.assertEqual(tuple(result['values']), expected)
                after = native.request('stats')
                self.assertGreater(after['dynamic_proofs'], before['dynamic_proofs'])
                self.assertEqual(after['generic_ledger_bytes'], before['generic_ledger_bytes'])
                native.request('save '+json.dumps(target.as_posix()))
            restored = Pool(target)
            reopened = restored.analyze(WEAK_PID, L0)
            recipe = reopened.parts[0].word.generic().export()
            self.assertEqual((recipe[0], recipe[-1]), (saved[0], saved[-1]))
            self.assertEqual(reopened.first_zero_global(WEAK, 0).status, 'NEVER')
            self.assertEqual(restored.analyze(STATE_EDGE_PID, L0).apply(LATE_STATE_EDGE, 761), expected)


if __name__ == '__main__':
    unittest.main()
