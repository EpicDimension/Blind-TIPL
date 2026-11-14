"""A controller pays at the CALL, and STOP observes complete parent passes."""

import json
from pathlib import Path
from random import Random
import subprocess
import sys
import tempfile
import unittest

from d0 import Pool
from pid import Call
from test_d0_sqlite import BUILD, HERE, Native
from test_hierarchy import fixture, literal_hierarchy, native_query
from test_hierarchy_clocks import Query, large_native, move, python_query


def copy(source, first, second):
    return (source,), (), (first, second)


DEBIT = (((6, 7), (), (8, 9)), move(8, 7))
FUNDED = (((0, 1), (), (2, 3)), Call(move(2, 5), DEBIT), move(3, 4), move(4, 1))
FUNDED_INPUT = (29, 3, 0, 0, 0, 7, 13, 1, 0, 2)

GUARDED = (Call(((0,), (1,), (2,)), (((1, 3), (), (4,)), move(4, 3))),
           move(0, 7), copy(5, 0, 6), move(6, 5))
GUARDED_INPUT = (5, 17, 4, 1, 0, 5, 0, 9)
GUARDED_SUFFIX = (((8,), (), ()), *GUARDED, ((9,), (1,), (8, 10)), move(10, 9))

TWO = (((3, 6), (), (7, 8)), move(8, 6), move(4, 3), move(7, 4))
THREE = (*TWO[:3], move(5, 4), move(7, 5))
ROTATE = (move(3, 7), move(4, 3), move(5, 4), move(7, 5))


def rearm(body):
    return Call(move(0, 1), body), move(1, 2), move(2, 0)


def ramp(body):
    return (*rearm(body), copy(6, 0, 8), move(8, 6))


def large_cases():
    n = (1 << 96) + 11
    deadline = n + 100
    date = (n+2)//3
    hit = (2*n-3*date, 3, 0, 0, 0, 7+3*date, 0, 1, 0, 2+n)
    final = (0, 3, 0, 0, 0, 7+2*n, 0, 1, 0, 2+n)
    yield 'real_deltas_absorbing_stop', FUNDED, (2*n, *FUNDED_INPUT[1:6], n, *FUNDED_INPUT[7:]), (
        Query(date-1, 6), Query(deadline, 6, date=date), Query(deadline, 6, hit, date),
        Query(deadline, 0, final, (2*n+2)//3), Query(deadline, None, final),
    )

    cut = (n+4)//5
    entry = (5, n, *GUARDED_INPUT[2:])
    at_cut = (5, 0, 4+n, 1, 0, 5, 0, 9+5*cut-n)
    after_cut = (*at_cut[:7], at_cut[7]+35)
    yield 'cut_preserves_unused_timer_at_suffix', GUARDED, entry, (
        Query(cut-1, 1), Query(cut+7, 1, date=cut), Query(cut+7, 1, at_cut, cut),
        Query(cut+7, None, after_cut), Query(cut+7, 0, after_cut),
    )
    yield 'initially_disabled_guard', GUARDED, (5, 0, *GUARDED_INPUT[2:]), (
        Query(n, 1, date=0), Query(n, None, (5, 0, 4, 1, 0, 5, 0, 9+5*n)),
    )
    yield 'cut_changes_a_guard_in_the_parent_suffix', GUARDED_SUFFIX, (*entry, 2, 2, 0), (
        Query(cut-1, 8), Query(cut+7, 8, date=cut), Query(cut+7, 8, (*at_cut, 0, 2, 0), cut),
    )

    entry = (2, 0, 0, 1, 0, 0, 1, 0, 0)
    yield 'delta_restores_skipped_zero', rearm(TWO), entry, (
        Query(n, 3), Query(n, 3, entry), Query(n, None, entry),
    )
    yield 'delta_zero_at_second_child_boundary', rearm(THREE), entry, (
        Query(n, 3, date=1), Query(n, 3, (2, 0, 0, 0, 1, 0, 1, 0, 0), 1),
    )

    entry = (2, 0, 0, 1, 0, 1, 1, 0, 0)
    final = (2+n, 0, 0, *(entry[3:6] if n % 3 == 0 else (1, 1, 0)), 1, 0, 0)
    yield 'quadratic_clock_skips_restorative_zero', ramp(ROTATE), entry, (
        Query(n, 3), Query(n, None, final),
    )
    entry = (3, 0, 0, 1, 1, 0, 2, 0, 0)
    yield 'quadratic_clock_first_observes_zero_on_second_pass', ramp(ROTATE), entry, (
        Query(1, 3), Query(n, 3, date=2), Query(n, 3, (7, 0, 0, 0, 1, 1, 2, 0, 0), 2),
    )

    rotary = (((6, 8), (11,), (9, 10)), move(10, 8), move(7, 6), move(9, 7))
    funded_rotary = (((0, 1), (11,), (2, 3)), Call(move(2, 5), rotary), *FUNDED[2:])
    entry = (2*n+1, 2, 0, 0, 0, 7, 1, 0, 1, 0, 0, 1)
    output = (0, 2, 0, 0, 0, 8+2*n, 0, 1, 1, 0, 0, 1)
    yield 'first_restorative_zero_at_partial_delta_debit', funded_rotary, entry, (
        Query(n, 6), Query(deadline, 6, date=n+1), Query(deadline, 6, output, n+1),
    )
    yield 'all_delta_debits_miss_restorative_zero', funded_rotary, (2*n, *entry[1:]), (
        Query(deadline, 6), Query(deadline, 6, (0, 2, 0, 0, 0, 7+2*n, *entry[6:])),
    )

    body = (((8, 9), (), (10,)), move(10, 9), ((11,), (), ()),
            move(4, 7), move(5, 4), move(6, 5), move(7, 6),
            ((12,), (8,), (11, 13)), move(13, 12), ((12,), (4,), (11, 13)), move(13, 12))
    late = (copy(2, 0, 3), move(3, 2), Call(move(0, 1), body))
    prefix = n-n % 3
    late_date = prefix+2
    entry = (0, 5, 2, 0, 2, 0, 4, 0, 2*prefix+1, 1, 0, 1, 2, 0)
    output = (0, 5+2*late_date, 2, 0, 0, 4, 2, 0, 0, 1, 0, 0, 2, 0)
    yield 'restorative_stop_after_a_long_child_transient', late, entry, (
        Query(late_date-1, 11), Query(deadline, 11, date=late_date), Query(deadline, 11, output, late_date),
    )

    double = (copy(9, 10, 11), move(10, 9), copy(11, 9, 0))
    explosive = (*rearm(TWO), *double)
    entry = (0, 0, 0, 1, 0, 0, 1, 0, 0, 2, 0, 0)
    yield 'date_only_without_materializing_exponential_clock', explosive, entry, (Query(n, 3),)
    consuming = (((3, 6), (), (7, 8)), move(8, 6))
    explosive = (*rearm(consuming), *double)
    entry = (0, 0, 0, (1 << 96)+11, 0, 0, 1, 0, 0, 2, 0, 0)
    output = ((1 << 97)-2, 0, 0, 0, 0, 0, 1, entry[3], 0, 1 << 97, 0, 0)
    yield 'absorbing_stop_with_exponential_clock', explosive, entry, (
        Query(95, 3), Query(n, 3, date=96), Query(n, 3, output, 96),
    )
    refill = (((4, 6), (), (8,)), move(8, 6), ((3,), (), ()),
              ((12,), (4,), (3, 13)), move(13, 12))
    explosive = (*rearm(refill), *double)
    entry = (0, 0, 0, 1, (1 << 96)+11, 0, 1, 0, 0, 2, 0, 0, 1, 0)
    output = ((1 << 97)-2, 0, 0, 0, 0, 0, 1, 0, 0, 1 << 97, 0, 0, 1, 0)
    yield 'restorative_stop_with_exponential_clock', explosive, entry, (
        Query(95, 3), Query(n, 3, date=96), Query(n, 3, output, 96),
    )

    nested = (move(10, 11), Call(move(11, 12), FUNDED))
    entry = (2*n, *FUNDED_INPUT[1:6], n, *FUNDED_INPUT[7:], deadline, 0, 3)
    output = (0, 3, 0, 0, 0, 7+2*n, 0, 1, 0, 2+n, 0, 0, 3+deadline)
    yield 'autonomous_controller_inside_another_call', nested, entry, (
        Query(n, 6, date=1), Query(n, 6, output, 1),
    )

    body = (Call(move(3, 4), (copy(6, 7, 8), move(7, 6))), move(4, 5), move(5, 3))
    outer = (*rearm(body), copy(9, 0, 10), move(10, 9))
    ticks = 3*n+n*(n-1)//2
    entry = (3, 0, 0, 2, 0, 0, 3, 0, 5, 1, 0)
    output = (3+n, 0, 0, 2, 0, 0, 3, 0, 5+6*ticks, 1, 0)
    yield 'autonomous_clock_runs_a_nested_payload', outer, entry, (Query(n, None, output),)

    siblings = (*FUNDED, Call(move(10, 11), (copy(13, 14, 15), move(14, 13))),
                move(11, 12), move(12, 10), move(16, 17))
    entry = (2*n, *FUNDED_INPUT[1:6], n, *FUNDED_INPUT[7:], 2, 0, 0, 3, 0, 7, 11, 0)
    output = (*hit, 2, 0, 0, 3, 0, 7+6*date, 0, 11)
    yield 'siblings_and_flat_group_share_stop_horizon', siblings, entry, (
        Query(deadline, 6, date=date), Query(deadline, 6, output, date),
    )


def run_large_python(index):
    _, raw, entry, queries = tuple(large_cases())[index]
    pid, _, values, names = fixture(raw, entry)
    plan = Pool().analyze(pid)
    return [python_query(plan, values, q.horizon, None if q.stop is None else names.index(q.stop),
                         q.values is not None) for q in queries]


class AutonomousClockTests(unittest.TestCase):
    def compare_large(self, native):
        for index, (name, raw, entry, queries) in enumerate(large_cases()):
            with self.subTest(case=name):
                pid, _, values, names = fixture(raw, entry)
                if native:
                    answers = large_native(pid, values, names, queries)
                else:
                    command = (sys.executable, '-B', '-c',
                               'import json,sys; from test_hierarchy_autonomous import run_large_python; '
                               'print(json.dumps(run_large_python(int(sys.argv[1]))))', str(index))
                    run = subprocess.run(command, cwd=HERE, check=True, capture_output=True, text=True, timeout=15)
                    answers = json.loads(run.stdout)
                for answer, q in zip(answers, queries, strict=True):
                    if q.values is not None:
                        self.assertEqual(tuple(answer['values']), tuple(q.values[v] for v in names))
                        if q.stop is not None:
                            self.assertEqual((answer['steps'], answer['first_zero'], answer['terminated']),
                                             (q.horizon if q.date is None else q.date, q.date, q.date is not None))
                    elif q.date is not None:
                        self.assertEqual((answer['status'], answer['steps']), ('FOUND', q.date))
                    elif answer['status'] != 'NEVER':
                        self.assertEqual((answer['status'], answer['steps']), ('UP_TO', q.horizon))

    def test_python_large(self):
        self.compare_large(False)

    def test_native_large(self):
        self.compare_large(True)

    def compare_literal(self, native=None):
        rng = Random(590301)
        pool = Pool()
        cases = [(raw, tuple(min(v, 5) for v in values)) for name, raw, values, _ in large_cases()
                 if 'exponential_clock' not in name]
        guarded_debit = (FUNDED[0], Call(((2,), (3,), (5,)), DEBIT), *FUNDED[2:])
        cases.append((guarded_debit, FUNDED_INPUT))
        cases.append(((*GUARDED, copy(5, 1, 6), move(6, 5)), GUARDED_INPUT))
        cases.append((GUARDED_SUFFIX, (*GUARDED_INPUT, 2, 2, 0)))
        shared_sink = (*FUNDED, Call(move(10, 11), (copy(13, 14, 9), move(14, 13))),
                       move(11, 12), move(12, 10))
        cases.append((shared_sink, (*FUNDED_INPUT, 2, 0, 0, 3, 0)))
        # A write in the body feeds the next timer through the suffix.
        cases.append(((Call(move(0, 1), (move(3, 5), move(4, 3))), move(5, 0)),
                      (2, 0, 0, 1, 2, 1)))
        for raw, entry in cases:
            pid, tree, _, names = fixture(raw, entry)
            plan = pool.analyze(pid)
            identifier = None if native is None else native.request(f'analyze {pid}')['id']
            for initial in (entry, *(tuple(rng.randrange(4) for _ in entry) for _ in range(4))):
                values = tuple(initial[v] for v in names)
                state, eventual = values, set()
                for _ in range(48):
                    eventual.update(v for v, value in enumerate(state) if not value)
                    state = literal_hierarchy(tree, state, 1)[0]
                for horizon in (0, 1, 3, 9, 23):
                    for stop in (None, *range(len(names))):
                        with self.subTest(pid=pid, initial=initial, horizon=horizon, stop=stop):
                            expected = literal_hierarchy(tree, values, horizon, stop)
                            if native is None:
                                answer = python_query(plan, values, horizon, stop, True)
                            else:
                                mode = 'applyl0' if stop is None else 'evaluatel0'
                                answer = native_query(native, mode, identifier, values, horizon, stop)
                            self.assertEqual(tuple(answer['values']), expected[0])
                            if stop is not None:
                                self.assertEqual((answer['steps'], answer['first_zero'], answer['terminated']),
                                                 expected[1:])
                                date = (python_query(plan, values, horizon, stop, False) if native is None else
                                        native_query(native, 'firstzerountil', identifier, values, horizon, stop))
                                if expected[3]:
                                    self.assertEqual((date['status'], date['steps']), ('FOUND', expected[2]))
                                elif date['status'] == 'NEVER':
                                    self.assertNotIn(stop, eventual)
                                else:
                                    self.assertEqual((date['status'], date['steps']), ('UP_TO', horizon))

    def test_python_literal(self):
        self.compare_literal()

    def test_native_literal(self):
        with Native() as native:
            self.compare_literal(native)

    def test_sqlite_cross_engine_with_a_cut(self):
        pid, tree, values, names = fixture(GUARDED, (5, 122, *GUARDED_INPUT[2:]))
        horizon, stop = 39, names.index(1)
        expected = literal_hierarchy(tree, values, horizon, stop)
        pool = Pool()
        plan = pool.analyze(pid)
        warmed = plan.evaluate(values, horizon, stop_variable=stop)
        self.assertEqual((warmed.values, warmed.steps, warmed.first_zero, warmed.terminated), expected)
        with Native() as native, tempfile.TemporaryDirectory(dir=BUILD) as folder:
            db_python = Path(folder)/'python.sqlite3'
            db_native = Path(folder)/'native.sqlite3'
            pool.save(db_python)
            native.request('load '+json.dumps(db_python.as_posix()))
            identifier = native.request(f'analyze {pid}')['id']
            answer = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
            self.assertEqual((tuple(answer['values']), answer['steps'], answer['first_zero'], answer['terminated']),
                             expected)
            native.request('save '+json.dumps(db_native.as_posix()))
            restored = Pool().load(db_native).analyze(pid)
            self.assertEqual(restored.evaluate(values, horizon, stop_variable=stop), warmed)


if __name__ == '__main__':
    unittest.main()
