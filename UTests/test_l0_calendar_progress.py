"""Independent original-PC regressions for useful calendars and delta slicing."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from contextlib import contextmanager
from functools import wraps
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from l0_generic import GenericPlan
from l0_words import Ledger
from native_test_paths import native_timeout
from pid import Limits, decode
from test_l0_date_only import decimal_integers, native_batch
from test_l0_generic_wire import require_native_driver


HERE = Path(__file__).resolve().parents[1]
L0 = Limits(max_depth=0)
PID = 18446744073689374622
WITNESS = (((0, 1), (), (2, 3)), ((0, 3), (), (1,)), ((1,), (2,), (0,)),
           ((0, 2), (), (3, 4)), ((1, 3), (0,), (4,)), ((5,), (), (0,)),
           ((5, 6), (), (0,)))

# The numerical delta ancestors are 0..3. The guard switches between 7 and 8,
# the consumed exterior observer doubles, and coordinate 10 counts emissions.
SLICE = (((0, 1), (7,), (2, 3)), ((2,), (), (0, 4)), ((3,), (), (1,)),
         ((4,), (), (5, 6)), ((5,), (), (4,)), ((6,), (), (4,)),
         ((7,), (), (9, 10)), ((8,), (), (7,)), ((9,), (), (8,)))
SLICE_INPUT = (1, 2, 0, 0, 1, 0, 0, 1, 0, 0, 0)

# Guard 11 is zero, but its two potential transfers impose equality of the
# bank weights. Any admitted RATE weight is positive on the entire delta core.
GLOBAL_SLICE = SLICE + (((0,), (11,), (1,)), ((1,), (11,), (0,)))
GLOBAL_INPUT = SLICE_INPUT + (0,)

# Both delta banks can amplify a nonzero residual, which prevents a weak
# potential positive on either bank. At the tie (a=b=1) the residuals are zero,
# the numerical core is fixed, and the consumed exterior accumulator grows
# only by one. In the block matrix the unexcited bank-difference mode has
# gain two. Full matrix powering would try to grow it despite the fixed input.
AFFINE = (((0, 1), (), (2, 3)), ((0,), (), (4, 5)), ((4,), (), (0,)), ((5,), (), (0,)),
          ((1,), (), (6, 7)), ((6,), (), (1,)), ((7,), (), (1,)), ((2,), (), (0,)),
          ((3,), (), (1, 8)), ((8,), (), (9,)), ((9,), (), (8,)))
AFFINE_INPUT = (1, 1, 0, 0, 0, 0, 0, 0, 1, 0)

# The delta doubles both banks every other pass. The exterior doubles on every
# pass, so there is no common numerical scale for all consumed coordinates.
RAY = (((0, 1), (11,), (2, 3)), ((2,), (), (4, 5)), ((3,), (), (6, 7)),
       ((4,), (), (0, 8)), ((5,), (), (0,)), ((6,), (), (1,)), ((7,), (), (1,)),
       ((8,), (), (9, 10)), ((9,), (), (8,)), ((10,), (), (8,)),
       ((11,), (), (13,)), ((12,), (), (11,)), ((13,), (), (12,)))
RAY_INPUT = (1, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 1, 0, 0)


def literal(rows, initial, horizon, stop=None):
    """Natural integer PC interpreter; STOP is read only at pass boundaries."""
    x = list(initial)
    if stop is not None and x[stop] == 0:
        return tuple(x), 0, True
    for step in range(1, horizon+1):
        for sources, guards, targets in rows:
            if any(x[v] == 0 for v in guards):
                continue
            quantity = min(x[v] for v in sources)
            for v in sources:
                x[v] -= quantity
            for v in targets:
                x[v] += quantity
        if stop is not None and x[stop] == 0:
            return tuple(x), step, True
    return tuple(x), horizon, False


def witness_input(fuel):
    return 4, 0, 3, 6, 2, fuel, 1


def witness_state(fuel, t):
    # After pass 1: (N+1,0,0,5,5,0,1). From odd to even transfer five a->b;
    # from even to odd consume another ten a, emit five, and restore d=5.
    # These branches hold until the resulting bank a first reaches zero.
    if not t:
        return witness_input(fuel)
    pairs = (t-1)//2
    emitted = 5*(pairs+1)
    if t % 2:
        return fuel+1-15*pairs, 0, 0, 5, emitted, 0, 1
    return fuel-4-15*pairs, 5, 0, 0, emitted, 0, 1


def sliced_state(t):
    pairs, phase = divmod(t, 2)
    power = 1 << (2*pairs)
    observer = power+4*(power-1)//3
    if phase:
        observer = 2*observer+2
    return 1, 2, 0, 0, observer, 0, 0, 1-phase, phase, 0, pairs+phase


def ray_state(t):
    pairs, phase = divmod(t, 2)
    bank = 1 << pairs
    observer = 3*(bank*bank)-2*bank
    if phase:
        observer = 2*(observer+bank)
        bank *= 2
    return bank, bank, 0, 0, 0, 0, 0, 0, observer, 0, 0, 1-phase, phase, 0


def affine_state(t):
    return 1, 1, 0, 0, 0, 0, 0, 0, t+1, 0


def draining_guard(length=41):
    # The core stays (1,1,0,0) while coordinate 8 is positive. At each pass its
    # positive interval moves left one position. Using just the guard bit (or
    # just the numeric core) as cycle key would mistake the prefix for NEVER.
    rows = [((0, 1), (), (2, 3)), ((2,), (8,), (0,)), ((3,), (8,), (1,)),
            ((4,), (), (5, 6)), ((5,), (), (4,)), ((6,), (), (4,)),
            ((8,), (), (4, 7))]
    rows.extend(((v,), (), (v-1,)) for v in range(9, 8+length))
    return tuple(rows), (1, 1, 0, 0, 1, 0, 0, 0)+(1,)*length


@contextmanager
def bounded_literal_work(limit=2048):
    # Let a failure terminate deterministically even if a regression makes
    # a 20,001-bit query scalar. No wall-clock speed assertion is involved.
    import l0_calendar
    import l0_generic
    calls = 0

    def bounded(function):
        def wrapper(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls > limit:
                raise AssertionError('large query fell back to literal iteration')
            return function(*args, **kwargs)
        return wrapper

    with patch.object(l0_calendar, 'abstract_pass', bounded(l0_calendar.abstract_pass)), \
         patch.object(l0_generic, 'one_pass', bounded(l0_generic.one_pass)):
        yield


def native_session(rows, width, commands, *, ledger=(65536, 8 << 20), timeout=15):
    executable = require_native_driver()
    header = [width, len(rows), *ledger]
    for row in rows:
        for role in row:
            header.extend((len(role), *role))
    request = ' '.join(map(str, header))+'\n'+'\n'.join([*commands, 'Q'])+'\n'
    run = subprocess.run([executable, '--session-profile'], input=request,
                         capture_output=True, text=True, cwd=HERE, timeout=native_timeout(timeout))
    if run.returncode:
        raise AssertionError(run.stderr)
    lines = run.stdout.splitlines()
    if len(lines) != len(commands):
        raise AssertionError((len(lines), len(commands), run.stderr))
    return [json.loads(line) if line.startswith('{') else tuple(map(int, line.split()))
            for line in lines]


def request(t, stop, mode, values):
    return 'R '+' '.join(map(str, (t, -1 if stop is None else stop, mode, *values)))


def public_witness(commands, prefix=()):
    # analyze may intern subordinate recipes before the public handle; replay
    # the same leading operations on a fresh process rather than guessing id 0.
    lead = [*prefix, f'analyze {PID} 0 - - -']
    identifier = native_batch(lead)[-1]['id']
    responses = native_batch([*lead, *commands(identifier)])
    assert responses[len(lead)-1]['id'] == identifier
    return responses[len(lead):]


def guarded_large_test(method):
    @wraps(method)
    def run(self):
        case = type(self).__name__+'.'+method.__name__
        answer = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--worker', case],
                                cwd=HERE, capture_output=True, text=True, timeout=45)
        if answer.returncode == 77:
            self.skipTest(answer.stdout.strip())
        self.assertEqual(answer.returncode, 0, answer.stdout+answer.stderr)
    return run


class CalendarFixtures(unittest.TestCase):
    def test_closed_forms_against_independent_pc_oracle(self):
        self.assertEqual(decode(PID, limits=L0), WITNESS)
        for horizon in range(258):
            fuel = 10000
            self.assertEqual(literal(WITNESS, witness_input(fuel), horizon)[0],
                             witness_state(fuel, horizon))
            self.assertEqual(literal(SLICE, SLICE_INPUT, horizon)[0], sliced_state(horizon))
            self.assertEqual(literal(RAY, RAY_INPUT, horizon)[0], ray_state(horizon))
            self.assertEqual(literal(AFFINE, AFFINE_INPUT, horizon)[0], affine_state(horizon))
        for k in (3, 23, 51):
            for fuel, date in ((15*k-1, 2*k+1), (15*k+4, 2*k+2)):
                self.assertEqual(literal(WITNESS, witness_input(fuel), date+10, 0),
                                 (witness_state(fuel, date), date, True))
        rows, values = draining_guard()
        self.assertEqual(literal(rows, values, 100, 0)[1:], (42, True))


class CalendarProgressPython(unittest.TestCase):
    def test_early_nonflat_rejection_is_not_a_closed_partial_graph(self):
        from l0_classify import classify_control
        program = decode(18446744073677820587, limits=L0)
        complete = classify_control(program, 9)
        rejection = classify_control(program, 9, _reject_nonflat=True)
        self.assertTrue(complete.closed)
        self.assertEqual(complete.label, 'CLOSED_NONFLAT')
        self.assertFalse(rejection.closed)
        self.assertEqual(rejection.reason, 'CONTROL_NONFLAT_WITNESS')
        self.assertFalse(rejection.regions)
        self.assertLess(rejection.work['edge_tests'], complete.work['edge_tests'])

    def test_early_admission_gate(self):
        rows = (((0, 1), (), (2,)),)
        for nodes, memory in ((0, 8 << 20), (65536, 64)):
            plan = GenericPlan(rows, 3, ledger=Ledger(nodes, memory))
            self.assertIsNotNone(plan.certificate())
            with patch('l0_flat.FlatPlan', side_effect=AssertionError('impossible Flat cooked')):
                self.assertFalse(plan.prepare_flat())
        ledger = Ledger()
        plan = GenericPlan(rows, 3, ledger=ledger)
        self.assertTrue(plan.prepare_flat())
        self.assertTrue(ledger.reserve(ledger.max_nodes-ledger.nodes, ledger.max_bytes-ledger.bytes))
        self.assertTrue(plan.prepare_flat())

    @guarded_large_test
    def test_odd_even_huge_calendars(self):
        t = 1 << 20000
        fuel = 1 << 20010
        for horizon in (t, t+1):
            with self.subTest(horizon_parity=horizon % 2), bounded_literal_work():
                plan = GenericPlan(WITNESS, 7, ledger=Ledger())
                full = plan.run(witness_input(fuel), horizon)
            self.assertEqual((full.values, full.steps, full.status),
                             (witness_state(fuel, horizon), horizon, 'UP_TO'))
            self.assertGreater(full.stats['jumped_passes'], horizon-2048)

    def test_numeric_route_reuses_calendar_for_moderate_horizon(self):
        t, fuel = 1025, 1 << 257
        full = GenericPlan(WITNESS, 7, ledger=Ledger()).run(witness_input(fuel), t)
        self.assertEqual((full.values, full.steps), (witness_state(fuel, t), t))
        self.assertGreater(full.stats['jumped_passes'], t-128)

    @guarded_large_test
    def test_window_does_not_hide_first_zero_when_policy_changes_at_a_tie(self):
        k = 1 << 4096
        for fuel, date in ((15*k-1, 2*k+1), (15*k+4, 2*k+2)):
            for limit in (date-1, date+101):
                values = witness_input(fuel)
                with bounded_literal_work():
                    found = GenericPlan(WITNESS, 7, ledger=Ledger()).run_bounded(values, limit, 0)
                self.assertEqual((found.status, found.steps),
                                 ('UP_TO', limit) if limit < date else ('FOUND', date))
            with bounded_literal_work():
                full = GenericPlan(WITNESS, 7, ledger=Ledger()).run(values, date+101, 0)
                global_result = GenericPlan(WITNESS, 7, ledger=Ledger()).first_zero_global(values, 0)
            self.assertEqual((full.values, full.steps, full.terminated),
                             (witness_state(fuel, date), date, True))
            self.assertEqual((global_result.status, global_result.steps), ('FOUND', date))

    def test_original_pc_stop_all_coordinates_after_alternation(self):
        for rows, values in ((WITNESS, witness_input(1804)), (SLICE, SLICE_INPUT),
                             (RAY, RAY_INPUT), draining_guard()):
            plan = GenericPlan(rows, len(values), ledger=Ledger())
            # All coordinates, including ones emptied and refilled *within* a pass.
            for horizon in (0, 1, 2, 17, 129, 257):
                for stop in (None, *range(len(values))):
                    with self.subTest(width=len(values), horizon=horizon, stop=stop):
                        expected = literal(rows, values, horizon, stop)
                        full = plan.run(values, horizon, stop)
                        self.assertEqual((full.values, full.steps, full.terminated), expected)
                        if stop is not None:
                            date = plan.run_bounded(values, horizon, stop)
                            self.assertEqual(date.status == 'FOUND', expected[2])
                            if expected[2]:
                                self.assertEqual(date.steps, expected[1])
        rows, values = draining_guard()
        date = GenericPlan(rows, len(values), ledger=Ledger(0, 0)).run_bounded(values, 41, 0)
        self.assertEqual((date.status, date.steps), ('UP_TO', 41))

    def test_slice_reconstructs_expanding_d0_tail_without_a_persistent_cache(self):
        plan = GenericPlan(SLICE, len(SLICE_INPUT), ledger=Ledger(0, 0))
        t = 4097
        with bounded_literal_work():
            full = plan.run(SLICE_INPUT, t)
        self.assertEqual((full.values, full.steps), (sliced_state(t), t))
        self.assertGreater(full.stats['jumped_passes'], t-1024)
        self.assertEqual(plan._ledger.bytes, 0)

    @guarded_large_test
    def test_slice_ray_never_requires_exact_values_of_the_growing_tail(self):
        plan = GenericPlan(RAY, len(RAY_INPUT), ledger=Ledger(0, 0))
        self.assertIsNone(plan.certificate())
        with bounded_literal_work():
            date = plan.run_bounded(RAY_INPUT, 1 << 20000, 0)
        self.assertEqual(date.status, 'NEVER')
        # A proof for this input does not add an all-input domain certificate.
        self.assertIsNone(plan.first_zero_global(RAY_INPUT, 0))

    @guarded_large_test
    def test_affine_slice_ignores_unexcited_growth_modes(self):
        plan = GenericPlan(AFFINE, len(AFFINE_INPUT), ledger=Ledger(0, 0))
        self.assertIsNone(plan.certificate())
        t = 1 << 20000
        with bounded_literal_work():
            full = plan.run(AFFINE_INPUT, t)
        self.assertEqual((full.values, full.steps), (affine_state(t), t))
        self.assertGreater(full.stats['jumped_passes'], t-2048)
        self.assertEqual(plan._ledger.bytes, 0)

    @guarded_large_test
    def test_global_slice_with_existing_rate_weights(self):
        plan = GenericPlan(GLOBAL_SLICE, len(GLOBAL_INPUT), ledger=Ledger(0, 0))
        certificate = plan.certificate()
        self.assertEqual(certificate.method, 'rate')
        self.assertTrue(all(certificate.weights[v] > 0 for v in range(4)))
        result = plan.first_zero_global(GLOBAL_INPUT, 0)
        self.assertIsNotNone(result)
        self.assertEqual(result.status, 'NEVER')


class CalendarProgressNative(unittest.TestCase):
    def test_affine_slice_ignores_unexcited_growth_modes_on_native(self):
        t = 1 << 20000
        with decimal_integers():
            full, stats = native_session(AFFINE, len(AFFINE_INPUT),
                [request(t, None, 0, AFFINE_INPUT), 'S'], ledger=(0, 0))
            self.assertEqual(full, (1, t, *affine_state(t)))
            self.assertGreater(int(stats['jumped_passes']), t-2048)
            self.assertEqual(stats['ledger_bytes'], 0)

    def test_original_pc_stop_all_coordinates_on_native(self):
        for rows, values in ((WITNESS, witness_input(1804)), (SLICE, SLICE_INPUT),
                             (RAY, RAY_INPUT), draining_guard()):
            commands, expected = [], []
            for t in (17, 129, 257):
                for stop in (None, *range(len(values))):
                    state, steps, found = literal(rows, values, t, stop)
                    commands.append(request(t, stop, 0, values))
                    expected.append((state, steps, found))
                    if stop is not None:
                        commands.append(request(t, stop, 1, values))
                        expected.append((None, steps, found))
            answers = native_session(rows, len(values), commands)
            for answer, (state, steps, found) in zip(answers, expected):
                self.assertEqual(answer[0] == 0, found)
                if state is not None:
                    self.assertEqual(answer[1:], (steps, *state))
                elif found:
                    self.assertEqual(answer[1], steps)

    def test_huge_witness_through_standalone_and_public_apis(self):
        t = 1 << 20000
        fuel = 1 << 20010
        initial = witness_input(fuel)
        with decimal_integers():
            results = native_session(WITNESS, 7, [request(t, None, 0, initial), 'S'])
            self.assertEqual(results[0], (1, t, *witness_state(fuel, t)))
            self.assertGreater(int(results[1]['jumped_passes']), t-2048)
            moderate = native_session(WITNESS, 7, [request(1025, None, 0, initial), 'S'])
            self.assertEqual(moderate[0], (1, 1025, *witness_state(fuel, 1025)))
            self.assertGreater(int(moderate[1]['jumped_passes']), 1025-128)
            k = 1 << 4096
            critical = 15*k+4
            date = 2*k+2
            values = ' '.join(map(str, witness_input(critical)))
            public = public_witness(lambda i: [f'firstzerountil {i} {date-1} 0 7 {values}',
                                               f'evaluatel0 {i} {t} 0 7 {values}'])
            self.assertEqual((public[0]['status'], public[0]['steps']), ('UP_TO', date-1))
            self.assertEqual((public[1]['terminated'], public[1]['steps'], tuple(public[1]['values'])),
                             (True, date, witness_state(critical, date)))

    def test_slice_no_cache_full_bounded_global_and_guard_drain(self):
        horizon = 4097
        with decimal_integers():
            full, stats = native_session(SLICE, len(SLICE_INPUT),
                [request(horizon, None, 0, SLICE_INPUT), 'S'], ledger=(0, 0))
            self.assertEqual(full, (1, horizon, *sliced_state(horizon)))
            self.assertGreater(int(stats['jumped_passes']), horizon-1024)
            self.assertEqual(stats['ledger_bytes'], 0)
            bounded, global_result = native_session(RAY, len(RAY_INPUT),
                [request(1 << 20000, 0, 1, RAY_INPUT), request(0, 0, 2, RAY_INPUT)], ledger=(0, 0))
            self.assertEqual(bounded[0], 2)
            self.assertEqual(global_result[0], 3)
        rows, values = draining_guard()
        before, date = native_session(rows, len(values),
            [request(41, 0, 1, values), request(1025, 0, 1, values)], ledger=(0, 0))
        self.assertEqual((before, date), ((1, 41), (0, 42)))
        exact, = native_session(GLOBAL_SLICE, len(GLOBAL_INPUT),
            [request(0, 0, 2, GLOBAL_INPUT)], ledger=(0, 0))
        self.assertEqual(exact[0], 2)

    @guarded_large_test
    def test_alternating_calendar_sqlite_roundtrip_both_directions(self):
        (HERE/'build').mkdir(exist_ok=True)
        t = (1 << 128)+1
        fuel = 1 << 257
        initial = witness_input(fuel)
        encoded = ' '.join(map(str, initial))
        with tempfile.TemporaryDirectory(dir=HERE/'build') as folder:
            first = Path(folder)/'python.sqlite3'
            second = Path(folder)/'gmp.sqlite3'
            pool = Pool()
            analysis = pool.analyze(PID, L0)
            with bounded_literal_work(), patch.object(GenericPlan, 'dynamic', False):
                self.assertEqual(tuple(analysis.apply(initial, t)), witness_state(fuel, t))
            pool.save(first)
            res = public_witness(lambda i: [f'applyl0 {i} {t} 7 {encoded}',
                f'applyl0 {i} {t+1} 7 {encoded}', 'stats', f'applyl0 {i} {t+1} 7 {encoded}',
                'stats', 'save '+str(second)], prefix=['load '+str(first)])
            self.assertEqual(tuple(res[0]['values']), witness_state(fuel, t))
            self.assertEqual(tuple(res[1]['values']), witness_state(fuel, t+1))
            self.assertEqual(res[2]['generic_ledger_bytes'], res[4]['generic_ledger_bytes'])
            self.assertTrue(res[-1]['saved'])
            restored = Pool(second)
            other = restored.analyze(PID, L0)
            with bounded_literal_work(), patch('l0_bounds.classify', side_effect=AssertionError('recooked domain')):
                self.assertEqual(tuple(other.apply(initial, t+1)), witness_state(fuel, t+1))
            restored.save(second)
            self.assertEqual(restored.save(second)['written_entries'], 0)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--worker':
        cls, name = sys.argv[2].split('.')
        case = {c.__name__: c for c in (CalendarProgressPython, CalendarProgressNative)}[cls]
        method = getattr(case, name)
        try:
            with decimal_integers():
                method.__wrapped__(case(name))
        except unittest.SkipTest as skip:
            print('SKIP: '+str(skip))
            raise SystemExit(77)
    else:
        unittest.main()
