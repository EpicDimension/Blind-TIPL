"""Finite hierarchy compared with a literal interpreter of the original tree."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
import subprocess
import sys
import unittest
from concurrent.futures import ProcessPoolExecutor
from itertools import count
from unittest.mock import patch

from d0 import Pool
from native_test_paths import native_executable, native_timeout
from pid import Call, Limits, decode, encode
from test_d0_sqlite import Native


def _literal_hierarchy_pass(program, state):
    for instruction in program:
        if isinstance(instruction, Call):
            sources, guards, targets = instruction.header
            timer = sources[0]
            completed = 0
            for _ in range(state[timer]):
                if any(not state[v] for v in guards):
                    break
                _literal_hierarchy_pass(instruction.body, state)
                completed += 1
            state[timer] -= completed
            for variable in targets:
                state[variable] += completed
            continue
        sources, guards, targets = instruction
        if any(not state[v] for v in guards):
            continue
        amount = min(state[v] for v in sources)
        for variable in sources:
            state[variable] -= amount
        for variable in targets:
            state[variable] += amount


def literal_hierarchy(program, values, steps, stop=None):
    state = list(values)
    for elapsed in range(steps+1):
        found = stop is not None and not state[stop]
        if found or elapsed == steps:
            return tuple(state), elapsed, elapsed if found else None, found
        _literal_hierarchy_pass(program, state)


def literal_hierarchy_queries(program, values, horizons):
    """Observe one literal trajectory at requested root horizons and first zeros."""
    horizons = set(horizons)
    last = max(horizons)
    state = list(values)
    samples = {}
    first_zeros = [None]*len(state)
    for elapsed in range(last+1):
        hits = [v for v, value in enumerate(state) if not value and first_zeros[v] is None]
        if hits or elapsed in horizons:
            sample = tuple(state)
            if elapsed in horizons:
                samples[elapsed] = sample
            first = elapsed, sample
            for v in hits:
                first_zeros[v] = first
        if elapsed < last:
            _literal_hierarchy_pass(program, state)

    def answer(horizon, stop=None):
        zero = None if stop is None else first_zeros[stop]
        if zero is not None and zero[0] <= horizon:
            elapsed, sample = zero
            return sample, elapsed, elapsed, True
        return samples[horizon], horizon, None, False

    return answer


def fixture(raw, values):
    pid, names = encode(raw, index_to_name=True)
    return pid, decode(pid), tuple(values[v] for v in names), names


def native_query(native, operation, identifier, values, horizon, stop=None):
    args = (operation, identifier, horizon)
    if stop is not None:
        args += (stop,)
    return native.request(' '.join(map(str, (*args, len(values), *values))))


RESTORED_CHILD_GUARD = (
    Call(((0,), (1,), (2,)), (((1,), (), (3,)), ((3,), (), (1,)))),
)
RESTORED_ROOT_STOP = (
    Call(((0,), (), (1,)), (((2,), (), (3,)),)),
    ((3,), (), (2,)),
)
NESTED_GUARD = (
    Call(((0,), (1,), (2,)), (
        Call(((3,), (), (4,)), (((1,), (), (5,)),)),
        ((5,), (), (1,)),
    )),
)
INDEPENDENT = (
    ((0, 1), (), (2,)),
    Call(((3,), (), (4,)), (((5,), (), (6, 7)), ((6,), (), (5,)), ((7,), (), (5,)))),
    ((2,), (), (1,)),
    ((4,), (), (3,)),
)
CHILD_GROUPS = (
    Call(((0,), (1,), (2,)), (
        ((1, 3), (), (4,)),
        ((5,), (), (6, 7)),
        ((4,), (), (3,)),
        ((6,), (), (5,)),
        ((7,), (), (5,)),
    )),
)
SINGLE = (Call(((0,), (), (1,)), (((2,), (), (3,)),)),)
SWAP = (Call(((0,), (), ()), (((1,), (), (2,)), ((3,), (), (1,)), ((2,), (), (3,)))),)
REARM_NEXT_PASS = (
    Call(((0,), (), ()), (((3,), (), (4,)),)),
    Call(((1,), (), (0,)), (((5,), (), (6,)),)),
    Call(((2,), (), (1,)), (((7,), (), (8,)),)),
)
NESTED_INDEPENDENT_CLOCK = (
    Call(((0,), (), (1,)), (
        Call(((2,), (3,), (4,)), (
            Call(((5,), (), (6,)), (((3,), (7,), (8,)),)),
            ((6,), (), (12,)),
            ((9,), (), (10,)), ((11,), (), (9,)), ((10,), (), (11,)),
        )),
    )),
)
EXPLOSIVE_GUARD = (
    Call(((0,), (1,), (2,)), (
        ((1,), (), (3, 4)), ((3,), (), (1,)), ((4,), (), (1,)),
    )),
)
READ_SHARED_ACCUMULATOR = (
    Call(((0,), (), (1,)), (((2,), (), (3,)),)),
    Call(((4,), (1,), ()), (((5,), (), (6,)),)),
)


def cases():
    return (
        fixture(RESTORED_CHILD_GUARD, (5, 7, 2, 0)),
        fixture(RESTORED_CHILD_GUARD, (5, 0, 2, 4)),
        fixture(RESTORED_ROOT_STOP, (1, 0, 9, 0)),
        fixture(NESTED_GUARD, (5, 7, 2, 2, 0, 0)),
        fixture(INDEPENDENT, (3, 1, 0, 1, 0, 2, 0, 0)),
        fixture(CHILD_GROUPS, (5, 3, 4, 1, 0, 2, 0, 0)),
        fixture(SWAP, (1, 4, 0, 0)),
        fixture(SWAP, (2, 4, 0, 0)),
        fixture(REARM_NEXT_PASS, (0, 0, 1, 7, 0, 8, 0, 9, 0)),
        fixture(READ_SHARED_ACCUMULATOR, (2, 0, 5, 0, 2, 9, 0)),
    )


def deep_case():
    depth = 1100
    body = (((depth,), (), (depth+1,)),)
    for timer in range(depth-1, -1, -1):
        body = (Call(((timer,), (), ()), body),)
    pid, names = encode(body, index_to_name=True)
    initial = tuple(1 if v < depth else 9 if v == depth else 0 for v in names)
    output = tuple(9 if v == depth+1 else 0 for v in names)
    return pid, initial, output, names.index(depth)


def nested_clock_cases():
    timer = 1 << 80
    for toggle in (0, 1):
        pid, _, values, names = fixture(NESTED_INDEPENDENT_CLOCK,
                                       (1, 2, timer, 3, 4, 1, 6, toggle, 8, 9, 0, 0, 4))
        expected = ((0, 3, timer-1, 0, 5, 0, 0, 1, 11, 0, 0, 9, 11) if toggle else
                    (0, 3, 0, 3, 4+timer, 0, 0, 0, 8, 9, 0, 0, 11))
        yield pid, values, tuple(expected[v] for v in names), names.index(3), bool(toggle)


def independent_parallel_case():
    debit = (((0, 1), (), (2,)), ((2,), (), (1,)))
    first = Call(((3,), (), (4,)), (((5,), (), (6, 7)), ((7,), (), (5,))))
    second = Call(((8,), (), (9,)), (((10,), (), (11, 12)), ((12,), (), (10,))))
    raw = (*debit, first, ((4,), (), (3,)), second, ((9,), (), (8,)))
    return fixture(raw, (307, 1, 0, 1, 0, 2, 5, 0, 1, 0, 3, 7, 0))


def shared_sinks_case(nested):
    reserve = 1 << 95
    # Both autonomous loops add their completed passes to variable 14.
    first = (((0, 1), (), (2, 3)), Call(((2,), (), (14,)), (((4,), (), (5,)),)),
             ((3,), (), (1,)))
    second = (((6, 7), (), (8, 9)), Call(((8,), (), (14,)), (((10,), (), (11,)),)),
              ((9,), (), (7,)))
    raw = first + second
    initial = (reserve, 1, 0, 0, 7, 0, reserve, 2, 0, 0, 11, 0, 0, 0, 13, reserve)
    final = (0, 1, 0, 0, 0, 7, 0, 2, 0, 0, 0, 11, 0, 0, 13+2*reserve, 0)
    if nested:
        raw = (Call(((15,), (), ()), raw),)
    pid, _, values, names = fixture(raw, initial)
    return pid, values, tuple(final[v] for v in names), 1 if nested else reserve, names.index(0)


def prepared_span_case():
    swap = (((1,), (), (2,)), ((3,), (), (1,)), ((2,), (), (3,)))
    raw = (Call(((0,), (), (4,)), (((5,), (), (1,)),)), *swap*401, ((4,), (), (0,)))
    return fixture(raw, (1, 7, 0, 9, 0, 2))


def growing_guard_cases():
    call = Call(((0,), (1,), (2,)), (((3,), (), (1, 4)), ((4,), (), (3,))))
    restore = ((2,), (), (0,))
    horizon = 10**40
    for raw, initial, guard in (
        ((call, restore), (1, 1, 0, 1, 0), horizon+1),
        ((call, ((5,), (1,), (6,)), restore), (1, 1, 0, 1, 0, 0, 0), horizon+1),
        ((call, restore, ((5,), (), (1,))), (1, 0, 0, 1, 0, 3), horizon+2),
    ):
        pid, tree, values, names = fixture(raw, initial)
        want = list(initial)
        want[1] = guard
        if initial[1] == 0:
            want[5] = 0
        yield pid, tree, values, tuple(want[v] for v in names), names.index(0), horizon


class HierarchyTests(unittest.TestCase):
    def test_monotone_call_guards_preserve_cycles_and_activation(self):
        for pid, tree, values, expected, stop, horizon in growing_guard_cases():
            analysis = Pool().analyze(pid)
            self.assertEqual(analysis.apply(values, 5), literal_hierarchy(tree, values, 5)[0])
            self.assertEqual(analysis.apply(values, horizon), expected)
            self.assertNotEqual(analysis.first_zero_until(values, horizon, stop).status, 'FOUND')

    def test_directed_states_and_all_root_stops(self):
        pool = Pool()
        for pid, program, values, _ in cases():
            analysis = pool.analyze(pid)
            self.assertTrue(analysis.available)
            self.assertFalse(analysis.complete)
            for horizon in (0, 1, 2, 5):
                self.assertEqual(analysis.apply(values, horizon),
                                 literal_hierarchy(program, values, horizon)[0])
                for stop in range(analysis.width):
                    with self.subTest(pid=pid, horizon=horizon, stop=stop):
                        want = literal_hierarchy(program, values, horizon, stop)
                        result = analysis.evaluate(values, horizon, stop_variable=stop)
                        self.assertEqual((result.values, result.steps, result.first_zero,
                                          result.terminated), want)
                        date = analysis.first_zero_until(values, horizon, stop)
                        self.assertEqual(date.status == 'FOUND', want[3])
                        if want[3]:
                            self.assertEqual(date.steps, want[2])
                        elif date.status == 'UP_TO':
                            self.assertEqual(date.steps, horizon)

    def test_large_timers_and_root_horizon(self):
        amount = (1 << 140)+7
        pid, _, values, names = fixture(SINGLE, (amount, 3, 9, 2))
        plan = Pool().analyze(pid)
        expected = tuple((0, 3+amount, 0, 11)[v] for v in names)
        self.assertEqual(plan.apply(values, 1 << 180), expected)
        result = plan.evaluate(values, 1 << 180, stop_variable=names.index(0))
        self.assertEqual((result.values, result.steps, result.first_zero), (expected, 1, 1))

    def test_depth_beyond_python_recursion_limit(self):
        pid, values, output, stop = deep_case()
        plan = Pool().analyze(pid)
        result = plan.evaluate(values, 1, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero), (output, 1, 1))

    def test_independent_nested_clock_with_early_guard(self):
        pool = Pool()
        for pid, values, expected, stop, terminates in nested_clock_cases():
            result = pool.analyze(pid).evaluate(values, 1, stop_variable=stop)
            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                             (expected, 1, 1 if terminates else None, terminates))

    def test_timer_date_without_materializing_explosive_child(self):
        pid, _, values, names = fixture(EXPLOSIVE_GUARD, (1 << 80, 1, 0, 0, 0))
        result = Pool().analyze(pid).first_zero_until(values, 1, names.index(0))
        self.assertEqual((result.status, result.steps), ('FOUND', 1))

    def test_constrained_numbering_routes_to_same_solver(self):
        limits = Limits(2, 0, 6, 2)
        restricted, restricted_names = encode(NESTED_GUARD, limits=limits, index_to_name=True)
        canonical, _, values, names = fixture(NESTED_GUARD, (5, 7, 2, 2, 0, 0))
        self.assertEqual(restricted_names, names)
        pool = Pool()
        self.assertEqual(pool.analyze(restricted, limits=limits).apply(values, 5),
                         pool.analyze(canonical).apply(values, 5))

    def test_independent_processes_share_the_stop_horizon(self):
        pid, tree, values, names = independent_parallel_case()
        stop = names.index(0)
        expected = literal_hierarchy(tree, values, 500, stop)
        self.assertEqual(expected[1], 307)
        plan = Pool().analyze(pid)
        self.assertGreaterEqual(len(plan.parts), 3)
        with ProcessPoolExecutor(max_workers=2) as executor:
            out = plan.evaluate(values, 500, stop_variable=stop, executor=executor)
        self.assertEqual((out.values, out.steps, out.first_zero, out.terminated), expected)

    def test_worker_admission_uses_observed_work_at_the_stop_horizon(self):
        class RecordingExecutor:
            def __init__(self):
                self.steps = []

            def submit(self, function, *args):
                self.steps.append(args[-1])

                class Result:
                    def result(self):
                        return function(*args)

                return Result()

        pid, tree, values, names = independent_parallel_case()
        values = tuple(1 << 20 if name == 11 else value for name, value in zip(names, values))
        stop = names.index(0)
        expected = literal_hierarchy(tree, values, 500, stop)
        for cost, submissions in ((10_000, []), (3_000_000, [307])):
            executor = RecordingExecutor()
            plan = Pool().analyze(pid)
            with patch('components.perf_counter_ns', side_effect=count(0, cost)):
                for i in range(3):
                    out = plan.evaluate(values, 500, stop_variable=stop, executor=executor)
                    self.assertEqual((out.values, out.steps, out.first_zero, out.terminated), expected)
                    if i < 2:
                        self.assertEqual(executor.steps, [])
            self.assertEqual(executor.steps, submissions)

    def test_shared_additive_sinks_and_prepared_span(self):
        for nested in (False, True):
            pid, values, expected, horizon, stop = shared_sinks_case(nested)
            plan = Pool().analyze(pid)
            out = plan.evaluate(values, horizon, stop_variable=stop)
            self.assertEqual((out.values, out.steps, out.first_zero), (expected, horizon, horizon))
        pid, tree, values, _ = prepared_span_case()
        prepared = Pool().analyze(pid)
        expected = literal_hierarchy(tree, values, 7)[0]
        for _ in range(16):
            self.assertEqual(prepared.apply(values, 7), expected)


class NativeHierarchyTests(unittest.TestCase):
    def test_nested_summaries_and_repeats_count_complete_passes(self):
        def transfer(source, target):
            return ((source,), (), (target,))

        if hasattr(sys, 'set_int_max_str_digits'):
            self.addCleanup(sys.set_int_max_str_digits, sys.get_int_max_str_digits())
            sys.set_int_max_str_digits(0)
        horizon = 1 << 100
        payload = (((4,), (), (5, 6)), transfer(5, 4))
        for rearm, scratch in (((transfer(3, 2),), ()),
                               ((transfer(3, 8), transfer(8, 2)), (0,))):
            raw = (Call(transfer(0, 1), (Call(((2,), (7,), (3,)), payload), *rearm)),)
            initial = (horizon, 3, 1, 0, 2, 0, 5, 1 << 270000, *scratch)
            expected = (0, 3+horizon, 1, 0, 2, 0, 5+2*horizon, initial[7], *scratch)
            pid, _, values, names = fixture(raw, initial)
            with Native() as native:
                identifier = native.request(f'analyze {pid}')['id']
                result = native_query(native, 'evaluatel0', identifier, values, 1, names.index(0))
            self.assertEqual((tuple(result['values']), result['first_zero']),
                             (tuple(expected[v] for v in names), 1))

        payload = (((4,), (), (5, 6)), transfer(5, 4), ((6, 7), (), (8,)))
        raw = (Call(((0,), (7,), (1,)), (Call(transfer(2, 3), payload), transfer(3, 2))),)
        pid, _, values, names = fixture(raw, (horizon, 3, 1, 0, 1, 0, 0, 127, 5))
        expected = (horizon-127, 130, 1, 0, 1, 0, 0, 0, 132)
        with Native() as native:
            identifier = native.request(f'analyze {pid}')['id']
            result = native_query(native, 'evaluatel0', identifier, values, 2, names.index(7))
            date = native_query(native, 'firstzerountil', identifier, values, 2, names.index(0))
        self.assertEqual((tuple(result['values']), result['first_zero']),
                         (tuple(expected[v] for v in names), 1))
        self.assertEqual(date['status'], 'NEVER')

    def test_permanently_blocked_call_leaves_an_ordered_l0_tail(self):
        pid = 26731248175535
        horizon = 1 << 100
        with Native() as native:
            identifier = native.request(f'analyze {pid}')['id']
            for timer in (0, 1):
                values = (2, 0, 3, 0, timer, 0, 0)
                result = native_query(native, 'evaluatel0', identifier, values, horizon, 0)
                want = (2, 0, 2*(horizon-timer)+(0 if timer else 3), 0, 0, timer, 5*timer)
                self.assertEqual((tuple(result['values']), result['steps'], result['first_zero']),
                                 (want, horizon, None))

    def test_nested_guard_and_idle_tail_keep_peeled_pass_counts(self):
        def transfer(source, target):
            return ((source,), (), (target,))

        horizon = 1 << 100
        peeled = (((11,), (), (12, 13)), transfer(12, 11))
        payload = (((4,), (), (5, 6)), transfer(5, 4), ((6, 7), (), (8,)))
        nested = (Call(transfer(2, 3), payload), transfer(3, 9), transfer(9, 2), *peeled)
        raw = (Call(((10,), (), ()), (Call(((0,), (7,), (1,)), nested),)),)
        initial = (horizon, 3, 1, 0, 1, 0, 0, 127, 5, 0, 1, 3, 0, 7)
        expected = (horizon-127, 130, 1, 0, 1, 0, 0, 0, 132, 0, 0, 3, 0, 388)
        pid, _, values, names = fixture(raw, initial)
        with Native() as native:
            identifier = native.request(f'analyze {pid}')['id']
            result = native_query(native, 'evaluatel0', identifier, values, 1, names.index(7))
            self.assertEqual((tuple(result['values']), result['first_zero']),
                             (tuple(expected[v] for v in names), 1))

            body = (*decode(26731248175535), *peeled)
            raw = (Call(((10,), (), ()), (Call(((8,), (9,), (7,)), body),)),)
            initial = (2, 0, 3, 0, 1, 0, 0, 0, horizon, 1, 1, 3, 0, 7)
            expected = (2, 0, 2*(horizon-1), 0, 0, 1, 5, horizon, 0, 1, 0, 3, 0, 7+3*horizon)
            pid, _, values, names = fixture(raw, initial)
            identifier = native.request(f'analyze {pid}')['id']
            result = native_query(native, 'evaluatel0', identifier, values, 1, names.index(10))
            self.assertEqual((tuple(result['values']), result['first_zero']),
                             (tuple(expected[v] for v in names), 1))

            drain = (((14,), (), (15, 16)), transfer(16, 14), ((9, 15), (), ()))
            raw = (Call(((10,), (), ()), (Call(((8,), (9,), (7,)), (*body, *drain)),)),)
            initial = (2, 0, 3, 0, 1, 0, 0, 0, horizon, 127, 1, 3, 0, 7, 1, 0, 0)
            expected = (2, 0, 252, 0, 0, 1, 5, 127, horizon-127, 0, 0, 3, 0, 388, 1, 0, 0)
            pid, _, values, names = fixture(raw, initial)
            identifier = native.request(f'analyze {pid}')['id']
            result = native_query(native, 'evaluatel0', identifier, values, 1, names.index(9))
            self.assertEqual((tuple(result['values']), result['first_zero']),
                             (tuple(expected[v] for v in names), 1))

    def test_child_guard_query_remains_bounded_on_a_cold_orbit(self):
        rows = [((1,), (), (2,)), ((2,), (3,), (1,))]
        initial = [66, 1, 0, 1]
        for period in (7, 11, 13, 17):
            first = len(initial)
            scratch = first+period
            initial.extend((1, *([0]*period)))
            rows.append(((scratch-1,), (1,), (scratch,)))
            rows.extend(((source,), (1,), (source+1,)) for source in range(scratch-2, first-1, -1))
            rows.append(((scratch,), (1,), (first,)))
        pid, _, values, names = fixture((Call(((0,), (1,), ()), tuple(rows)),), initial)
        with Native() as native:
            identifier = native.request(f'analyze {pid}')['id']
            for gate, status in ((1, 'FOUND'), (0, 'NEVER'), (9, 'FOUND'), (0, 'NEVER')):
                trial = list(values)
                trial[names.index(3)] = gate
                date = native_query(native, 'firstzerountil', identifier, trial, 1, names.index(0))
                self.assertEqual(date, {'status': status, 'steps': 1})
            self.assertLess(native.request('stats')['nodes'], 66)

    def test_monotone_call_guards_preserve_cycles_and_activation(self):
        with Native() as native:
            for pid, tree, values, expected, stop, horizon in growing_guard_cases():
                identifier = native.request(f'analyze {pid} - - - -')['id']
                small = native_query(native, 'applyl0', identifier, values, 5)
                self.assertEqual(tuple(small['values']), literal_hierarchy(tree, values, 5)[0])
                full = native_query(native, 'applyl0', identifier, values, horizon)
                self.assertEqual(tuple(full['values']), expected)
                date = native_query(native, 'firstzerountil', identifier, values, horizon, stop)
                self.assertNotEqual(date['status'], 'FOUND')

    def test_directed_states_and_all_root_stops(self):
        with Native() as native:
            for pid, program, values, _ in cases():
                info = native.request(f'analyze {pid} - - - -')
                self.assertTrue(info['available'])
                self.assertFalse(info['complete'])
                identifier = info['id']
                for horizon in (0, 1, 2, 5):
                    state = native_query(native, 'applyl0', identifier, values, horizon)
                    self.assertEqual(tuple(state['values']), literal_hierarchy(program, values, horizon)[0])
                    for stop in range(info['width']):
                        with self.subTest(pid=pid, horizon=horizon, stop=stop):
                            want = literal_hierarchy(program, values, horizon, stop)
                            result = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
                            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                                              result['terminated']), want)
                            date = native_query(native, 'firstzerountil', identifier, values, horizon, stop)
                            self.assertEqual(date['status'] == 'FOUND', want[3])
                            if want[3]:
                                self.assertEqual(date['steps'], want[2])
                            elif date['status'] == 'UP_TO':
                                self.assertEqual(date['steps'], horizon)

    def test_large_clock_and_deep_frames(self):
        amount = (1 << 140)+7
        pid, _, values, names = fixture(SINGLE, (amount, 3, 9, 2))
        expected = tuple((0, 3+amount, 0, 11)[v] for v in names)
        with Native() as native:
            identifier = native.request(f'analyze {pid} - - - -')['id']
            result = native_query(native, 'applyl0', identifier, values, 1 << 180)
            self.assertEqual(tuple(result['values']), expected)
            result = native_query(native, 'evaluatel0', identifier, values, 1 << 180, names.index(0))
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero']), (expected, 1, 1))
            pid, values, output, stop = deep_case()
            identifier = native.request(f'analyze {pid} - - - -')['id']
            result = native_query(native, 'evaluatel0', identifier, values, 1, stop)
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero']), (output, 1, 1))

    def test_independent_nested_clock_with_early_guard(self):
        with Native() as native:
            for pid, values, expected, stop, terminates in nested_clock_cases():
                identifier = native.request(f'analyze {pid} - - - -')['id']
                result = native_query(native, 'evaluatel0', identifier, values, 1, stop)
                self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                                  result['terminated']),
                                 (expected, 1, 1 if terminates else None, terminates))

    def test_timer_date_without_materializing_explosive_child(self):
        pid, _, values, names = fixture(EXPLOSIVE_GUARD, (1 << 80, 1, 0, 0, 0))
        with Native() as native:
            identifier = native.request(f'analyze {pid} - - - -')['id']
            result = native_query(native, 'firstzerountil', identifier, values, 1, names.index(0))
        self.assertEqual((result['status'], result['steps']), ('FOUND', 1))

    def test_constrained_numbering_routes_to_same_solver(self):
        limits = Limits(2, 0, 6, 2)
        restricted, _ = encode(NESTED_GUARD, limits=limits)
        canonical, _, values, _ = fixture(NESTED_GUARD, (5, 7, 2, 2, 0, 0))
        with Native() as native:
            a = native.request(f'analyze {restricted} 2 0 6 2')['id']
            b = native.request(f'analyze {canonical} - - - -')['id']
            self.assertEqual(native_query(native, 'applyl0', a, values, 5),
                             native_query(native, 'applyl0', b, values, 5))

    def test_independent_threads_share_the_stop_horizon(self):
        pid, tree, values, names = independent_parallel_case()
        stop = names.index(0)
        expected = literal_hierarchy(tree, values, 500, stop)
        with Native() as native:
            meta = native.request(f'analyze {pid} - - - -')
            self.assertGreaterEqual(len(meta['parts']), 3)
            self.assertEqual(native.request('hierarchyworkers 2')['workers'], 2)
            out = native_query(native, 'evaluatel0', meta['id'], values, 500, stop)
        self.assertEqual((tuple(out['values']), out['steps'], out['first_zero'], out['terminated']), expected)

    def test_nested_independent_lanes_resume_after_either_budget_error(self):
        executable = native_executable('d0', variable='D0_CPP_EXE')
        if not executable.is_file():
            self.skipTest('compile C++/SQLite build/d0 first')

        def move(source, target):
            return (source,), (), (target,)

        def part(start):
            outer, outer_done, inner, inner_done, source, sink, copy = range(start, start+7)
            body = (((source,), (), (sink, copy)), move(copy, source))
            nested = (Call(move(inner, inner_done), body), move(inner_done, inner))
            return Call(move(outer, outer_done), nested), move(outer_done, outer)

        raw = (((0, 1), (), (2,)), move(2, 1), *part(3), *part(10))
        pid, tree, values, names = fixture(raw, (307, 1, 0, 3, 0, 9, 0, 2, 7, 0, 3, 0, 9, 0, 3, 11, 0))
        stop = names.index(0)

        def evaluate(state):
            return ' '.join(map(str, ('evaluatel0', 0, 500, stop, len(state), *state)))

        normal = evaluate(values)
        # Warm the same scheduling keys. The larger sinks keep the masks and bit buckets.
        commands = [f'analyze {pid}', 'hierarchyworkers 2', *[normal]*4]
        for sink in (8, 15):
            overflowing = list(values)
            overflowing[names.index(sink)] = (1 << 16)-3
            commands.extend((evaluate(overflowing), normal))
        run = subprocess.run((executable, '--max-bits', '16', '--batch'),
                             input='\n'.join(commands)+'\n', encoding='utf-8', capture_output=True,
                             timeout=native_timeout(15), check=True)
        self.assertEqual(run.stderr, '')
        analysis, workers, *replies = map(json.loads, run.stdout.splitlines())
        self.assertEqual([p['calls'] for p in analysis['parts']], [0, 2, 2])
        self.assertEqual(workers, {'workers': 2})
        state, steps, first, terminated = literal_hierarchy(tree, values, 500, stop)
        good = dict(values=list(state), steps=steps, first_zero=first, terminated=terminated)
        error = {'error': 'La evaluacion supera el limite numerico de la consola.'}
        self.assertEqual(replies, [good]*4 + [error, good, error, good])

    def test_shared_additive_sinks_and_prepared_span(self):
        with Native() as native:
            for nested in (False, True):
                pid, values, expected, horizon, stop = shared_sinks_case(nested)
                identifier = native.request(f'analyze {pid} - - - -')['id']
                out = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
                self.assertEqual((tuple(out['values']), out['steps'], out['first_zero']),
                                 (expected, horizon, horizon))
            pid, tree, values, _ = prepared_span_case()
            identifier = native.request(f'analyze {pid} - - - -')['id']
            expected = literal_hierarchy(tree, values, 7)[0]
            for _ in range(3):
                out = native_query(native, 'applyl0', identifier, values, 7)
                self.assertEqual(tuple(out['values']), expected)


if __name__ == '__main__':
    unittest.main()
