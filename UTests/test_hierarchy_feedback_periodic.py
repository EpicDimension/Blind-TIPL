"""Quadratic parent feedback with a different guard policy in each phase."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool
from d0_small_power import LIMIT_ERROR, NumericLimitExceeded, numeric_budget
from hierarchy_feedback_periodic import _stop, prove_periodic
from hierarchy_feedback_ray import _prepare
from pid import Call
from test_d0_sqlite import BUILD, Native
from test_hierarchy import fixture, literal_hierarchy, native_query
from test_hierarchy_clocks import Query, large_native, move, python_query, run_large_python_batch
import test_hierarchy_feedback_polynomial as polynomial


def _events(tree):
    for op in tree:
        if isinstance(op, Call):
            yield 1, op.header
            yield from _events(op.body)
            yield 2, None
        else:
            yield 0, op


def pulse(period, quota=1025, hit=None):
    ring = tuple(range(10, 10+period))
    scratch = ring[-1]+1
    cycle = (move(ring[0], scratch), *(move(b, a) for a, b in zip(ring, ring[1:])),
             move(scratch, ring[-1]))
    entry = [0]*(scratch+1)
    entry[0], entry[1], entry[2], entry[5], entry[ring[0]] = quota, 17, 1, 1, 1

    def payments(elapsed):
        rounds, tail = divmod(max(0, elapsed-1), period)
        return quota*elapsed+period*rounds*(rounds+1)//2+tail*(rounds+1)

    body = polynomial.add(2, 3, 4)
    guards = ()
    if hit is not None:
        guards = (6,)
        body += (((6, 7), (), (8, 9)), move(8, 7))
        paid = payments(hit-1)+(payments(hit)-payments(hit-1))//2
        entry[6], entry[7], entry[9] = 3*paid+1, 3, 11
    tree = (Call(((0,), guards, (1,)), body), move(3, 0), *polynomial.add(5, 0, 4, (ring[0],)), *cycle)

    def state(elapsed):
        result = entry.copy()
        total = payments(elapsed)
        if hit is not None:
            debit = min(entry[6], 3*total)
            result[6] -= debit
            result[9] += debit
            total = min(total, (entry[6]+2)//3)
        result[0] += (elapsed+period-1)//period
        result[1] += total
        result[ring[0]] = 0
        result[ring[-elapsed % period]] = 1
        return tuple(result)

    return tree, tuple(entry), state


def witnesses():
    horizon = (1 << 96)+7
    for p in range(2, 9):
        tree, entry, state = pulse(p)
        yield tree, entry, (Query(horizon+p, None, state(horizon+p)),)
    for p, residue in ((2, 1), (5, 3), (8, 0)):
        hit = horizon-horizon%p+residue
        tree, entry, state = pulse(p, hit=hit)
        yield tree, entry, (
            Query(hit-1, 6), Query(hit-1, 6, state(hit-1)),
            Query(hit, 6, date=hit), Query(hit+1, 6, state(hit), hit),
            Query(hit+4, None, state(hit+4)),
        )


def erased_peak():
    tree, entry, state = pulse(3)
    a, b, c, d = range(len(entry), len(entry)+4)
    tail = (((1,), (), (a, b)), ((b,), (), (c, d)), move(a, c),
            ((c, d), (), ()), move(c, 1))
    horizon = 8192
    pid, _, values, names = fixture((*tree, *tail), (*entry, 0, 0, 0, 0))
    wanted = (*state(horizon), 0, 0, 0, 0)
    output = tuple(wanted[v] for v in names)
    return pid, values, horizon, output, max(output).bit_length()


def large_python(index):
    tree, entry, queries = tuple(witnesses())[index]
    pid, _, values, names = fixture(tree, entry)
    plan = Pool().analyze(pid)
    return [python_query(plan, values, q.horizon, None if q.stop is None else names.index(q.stop),
                         q.values is not None) for q in queries]


class FeedbackPeriodicTests(unittest.TestCase):
    compare_query = polynomial.FeedbackPolynomialTests.compare_query

    def test_certificate_and_literal_oracle(self):
        for period in range(2, 9):
            cut = 5*period+3
            raw, entry, state = pulse(period, quota=21, hit=cut)
            pid, tree, values, names = fixture(raw, entry)
            body = _prepare(_events(tree))
            length, phases = prove_periodic(body, values, 1024)
            self.assertEqual(len(phases), period)
            self.assertEqual(length, cut-1)
            self.assertIsNone(_stop(length, phases, names.index(6)))
            plan = Pool().analyze(pid)
            stop = names.index(6)
            for horizon in (0, period+1, cut-1, cut, cut+2):
                with self.subTest(period=period, horizon=horizon):
                    expected = literal_hierarchy(tree, values, horizon, stop)
                    self.assertEqual(expected[0], tuple(state(expected[1])[v] for v in names))
                    observed = plan.evaluate(values, horizon, stop_variable=stop)
                    self.assertEqual((observed.values, observed.steps, observed.first_zero, observed.terminated),
                                     expected)

    def test_first_zero_checks_intermediate_boundaries(self):
        curves = (((9, 0, 0),), ((9, -4, 2),), ((0, 1, 0),))
        self.assertIsNone(_stop(1, curves, 0))
        self.assertEqual(_stop(30, curves, 0), 2)
        self.assertEqual(_stop(30, (((1, -1, 0),), ((1, 0, 0),)), 0), 2)

    def test_declines_affine_and_period_nine(self):
        for period in (2, 9):
            raw, original, _ = pulse(period)
            entry = list(original)
            if period == 2:
                entry[5] = 0
            _, tree, values, _ = fixture(raw, entry)
            self.assertIsNone(prove_periodic(_prepare(_events(tree)), values, 4096))

    def test_erased_peak_keeps_the_numeric_limit(self):
        pid, values, horizon, expected, bits = erased_peak()
        plan = Pool().analyze(pid)
        self.assertEqual(plan.apply(values, horizon), expected)
        with numeric_budget(bits), self.assertRaises(NumericLimitExceeded):
            plan.apply(values, horizon)
        with numeric_budget(bits+1):
            self.assertEqual(plan.apply(values, horizon), expected)

    def test_native_erased_peak_keeps_the_numeric_limit(self):
        pid, values, horizon, expected, bits = erased_peak()
        for limit in (bits, bits+1):
            with self.subTest(limit=limit), Native('--in-process', '--max-bits', str(limit)) as native:
                ident = native.request(f'analyze {pid}')['id']
                command = ' '.join(map(str, ('applyl0', ident, horizon, len(values), *values)))
                wanted = ({'error': LIMIT_ERROR} if limit == bits else {'values': list(expected)})
                self.assertEqual(native.request(command, allow_error=limit == bits), wanted)

    def compare_large(self, native):
        cases = tuple(witnesses())
        python = None if native else run_large_python_batch(
            'test_hierarchy_feedback_periodic', 'large_python', len(cases))
        for index, (tree, entry, queries) in enumerate(cases):
            with self.subTest(index=index):
                pid, _, values, names = fixture(tree, entry)
                answers = large_native(pid, values, names, queries, test=self) if native else python(index)
                for answer, q in zip(answers, queries, strict=True):
                    self.compare_query(answer, q, names, q.date)

    def test_python_large(self):
        self.compare_large(False)

    def test_native_large(self):
        self.compare_large(True)

    def test_cross_sqlite_restores_exact_state_and_stop(self):
        hit = (1 << 96)+6
        raw, entry, state = pulse(5, hit=hit)
        pid, _, values, names = fixture(raw, entry)
        stop = names.index(6)
        query = Query(hit+1, 6, state(hit), hit)
        pool = Pool()
        plan = pool.analyze(pid)
        expected = python_query(plan, values, query.horizon, stop, True)
        self.compare_query(expected, query, names, hit)
        self.assertEqual(plan.prepare_children(1), 0)
        with Native() as native, TemporaryDirectory(dir=BUILD) as folder:
            source, destination = [Path(folder)/f'{name}.sqlite3' for name in ('python', 'gmp')]
            pool.save(source)
            native.request('load '+json.dumps(source.as_posix()))
            ident = native.request(f'analyze {pid}')['id']
            got = native_query(native, 'evaluatel0', ident, values, query.horizon, stop)
            self.compare_query(got, query, names, hit)
            self.assertEqual(native.request(f'preparechildren {ident} 1')['prepared'], 0)
            native.request('save '+json.dumps(destination.as_posix()))
            restored = Pool().load(destination).analyze(pid)
            self.assertEqual(restored.prepare_children(1), 0)
            self.assertEqual(python_query(restored, values, query.horizon, stop, True), expected)
