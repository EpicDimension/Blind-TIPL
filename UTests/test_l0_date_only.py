"""First-zero dates need no irrelevant numeric state at a proved boundary."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_small_power import NumericLimitExceeded, numeric_budget
from l0_generic import GenericPlan
from native_test_paths import native_executable
from test_l0_generic import static_routes
from l0_words import Ledger
from pid import Limits, encode


HERE = Path(__file__).resolve().parents[1]
L0 = Limits(max_depth=0)
GAIN = (((0, 1), (), (2, 3)), ((2,), (), (0, 1)),
        ((3,), (), (4, 5)), ((4,), (), (0, 1)))
# Guard7 can enable an exponentially replenished delta for other inputs, so
# there is no global fuel certificate. On this input it stays zero. Guard6
# connects the doubling observer to the original delta's component.
FOUND = (((0, 1), (6,), (2,)), ((2,), (), (0,)),
         ((3,), (), (4, 5)), ((4, 5), (7,), (0, 1)),
         ((4,), (), (3, 6)), ((5,), (), (3,)))
CUT = FOUND[:4]+(((4,), (1,), (3, 6)), ((5,), (1,), (3,)))
OVERWRITE = (((3,), (), (4, 5)), ((4,), (), (3,)), ((5,), (), (3,)),
             ((0, 1), (), (2,)), ((2,), (), (0,)), ((6,), (), (7,)),
             ((7,), (1,), (6,)), ((3,), (7,), ()), ((8,), (7,), (3,)))


def literal(rows, values, horizon, stop):
    values = list(values)
    if not values[stop]:
        return tuple(values), 0, True
    for step in range(1, horizon+1):
        for sources, guards, targets in rows:
            if all(values[v] for v in guards):
                amount = min(values[v] for v in sources)
                for v in sources:
                    values[v] -= amount
                for v in targets:
                    values[v] += amount
        if not values[stop]:
            return tuple(values), step, True
    return tuple(values), horizon, False


@contextmanager
def forbid_giant_power():
    import l0_clocks
    original = l0_clocks.scalar_power
    def guarded(base, exponent):
        if base > 1 and exponent.bit_length() > 32:
            raise AssertionError('a query materialized an enormous observer')
        return original(base, exponent)
    with patch('l0_clocks.scalar_power', side_effect=guarded):
        yield


def prepared(rows, original, pool=None):
    number, names = encode(rows, limits=L0)
    pool = pool or Pool()
    analysis = pool.analyze(number, L0)
    values = [0]*analysis.width
    for old, value in enumerate(original):
        if old in names:
            values[names[old]] = value
    return pool, analysis, number, names, tuple(values)


class DateOnlyPythonTests(unittest.TestCase):
    def test_bounded_stop_declines_a_calendar_jump_that_exceeds_the_state_quota(self):
        initial = (1, 13, 0, 1, 0, 0, 1, 0)
        _, analysis, _, names, values = prepared(FOUND, initial)
        with numeric_budget(4):
            before = analysis.first_zero_until(values, 12, names[1])
            self.assertEqual((before.status, before.steps), ('UP_TO', 12))
            at = analysis.first_zero_until(values, 80, names[1])
            self.assertEqual((at.status, at.steps), ('FOUND', 13))
            self.assertFalse(literal(FOUND, initial, 80, 3)[2])
            answer = analysis.first_zero_until(values, 80, names[3])
            self.assertIn(answer.status, ('UP_TO', 'NEVER'))
            with self.assertRaises(NumericLimitExceeded):
                analysis.apply(values, 13)

    def test_global_d0_dates_survive_a_cold_matrix_quota(self):
        doubling = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (0,)))
        for rows, initial, old_stop, date in (
                (doubling, (1, 1, 0), 1, 1),
                (doubling, (1, 1, 0), 0, None),
                (GAIN, (1, 1, 0, 0, 0, 0), 0, None)):
            with self.subTest(rows=rows, stop=old_stop):
                _, analysis, _, names, values = prepared(rows, initial)
                stop = names[old_stop]
                _, step, found = literal(rows, initial, 16, old_stop)
                self.assertEqual(step if found else None, date)
                for bits in (1, 8, 1):
                    with numeric_budget(bits):
                        self.assertEqual(analysis.first_zero(values, stop), date)
                        global_date = analysis.first_zero_global(values, stop)
                        self.assertEqual(global_date.status, 'FOUND' if date is not None else 'NEVER')
                        if date is not None:
                            self.assertEqual(global_date.steps, date)
                        bounded = analysis.first_zero_until(values, 16, stop)
                        self.assertEqual(bounded.status == 'FOUND', date is not None)
                        if date is not None:
                            self.assertEqual(bounded.steps, date)
                with numeric_budget(1):
                    oversized = (2, *values[1:])
                    with self.assertRaises(NumericLimitExceeded):
                        analysis.first_zero_global(oversized, stop)
                    with self.assertRaises(NumericLimitExceeded):
                        analysis.apply(values, 1)

    def test_exhausted_unary_emitter_keeps_original_pass_and_stop_boundary(self):
        rows = (((0,), (1,), (2,)), ((4,), (), (5,)), ((2,), (5,), (3,)),
                ((5,), (3,), (4,)), ((6, 7), (0,), (2, 8)))
        values = (1, 0, 1, 0, 1, 0, 1 << 96, 1, 0)
        plan = GenericPlan(rows, len(values))
        for _ in range(3):
            answer = plan.run_bounded(values, 257, 2)
            self.assertEqual((answer.status, answer.steps), ('FOUND', 2))
        self.assertEqual(answer.certificate, 'finite-emission')

        # The second input enables the emitter and disables the delta in the
        # first pass. The original STOP boundary now occurs one pass earlier.
        changed = (values[0], 1, *values[2:])
        for initial in (values, changed, (*values[:7], 3, 0)):
            for stop in plan.consumed:
                expected, steps, found = literal(rows, initial, 257, stop)
                result = plan.run_bounded(initial, 257, stop)
                self.assertEqual(result.status == 'FOUND', found)
                if found:
                    self.assertEqual(result.steps, steps)
                actual = plan.run(initial, 257, stop)
                self.assertEqual((actual.values, actual.steps, actual.terminated),
                                 (expected, steps, found))

    def test_literal_prefix_checks_refills_and_keeps_the_original_learning(self):
        from l0_generic import _STOP_PREFIX_TRIED, one_pass

        delta = (((0, 1), (2,), ()),)
        tail = (((3,), (0,), (4,)), ((4,), (), (3,)))*24
        rows = delta+tail
        width = 6
        equal = (1 << 96, 1 << 96, 1, 17, 3, 0)
        dry = (1 << 96, 0, 1, 17, 3, 0)
        actual, reference = GenericPlan(rows, width), GenericPlan(rows, width)
        reference._stop_prefix = _STOP_PREFIX_TRIED
        with patch('l0_generic.one_pass', wraps=one_pass) as executed:
            self.assertEqual(actual.run_bounded(equal, 64, 0), reference.run_bounded(equal, 64, 0))
            self.assertEqual([len(call.args[0]) for call in executed.call_args_list], [1, len(rows)])
        for values, horizon in ((dry, 65), (equal, 128), (dry, 257), (dry, 16384)):
            self.assertEqual(actual.run_bounded(values, horizon, 0), reference.run_bounded(values, horizon, 0))
            self.assertEqual((actual._phase_seen, actual._ray_hint, actual._date_prefer, actual.export()),
                             (reference._phase_seen, reference._ray_hint, reference._date_prefer, reference.export()))

        refill = delta+(((5,), (2,), (0,)),)+tail
        values = (*equal[:-1], 1)
        actual = GenericPlan(refill, width)
        result = actual.run_bounded(values, 64, 0)
        self.assertEqual(result.status, 'NEVER')
        self.assertIs(actual._stop_prefix, _STOP_PREFIX_TRIED)
        full = actual.run(values, 2, 0)
        self.assertEqual((full.values, full.steps, full.terminated), literal(refill, values, 2, 0))

    def test_warm_date_projects_an_original_delta_past_an_unrelated_shared_guard(self):
        rows = (((0, 1), (), (2, 3)), ((2,), (), (0,)),
                ((4,), (), (5, 3)), ((5,), (3,), (4,)),
                ((6,), (7,), (8, 3)), ((8,), (), (6,)))
        pool, analysis, _, names, values = prepared(rows, (2, 203, 0, 9, 3, 0, 5, 1, 0))
        variable = names[1]
        part = analysis.parts[0]
        key = part.word, part.local_to_global.index(variable)
        for fuel in (203, 221, 241):
            x = list(values)
            x[variable] = fuel
            answer = analysis.first_zero_until(x, 128, variable)
            self.assertEqual((answer.status, answer.steps), ('FOUND', (fuel+1)//2))
        _, projected, _ = pool._l0_date_projections[key]
        self.assertEqual(projected.width, 3)
        x[variable] = 203
        answer = analysis.first_zero_until(x, 101, variable)
        self.assertEqual((answer.status, answer.steps), ('UP_TO', 101))
        result = analysis.evaluate(x, 128, stop_variable=variable)
        expected = literal(part.word.program, tuple(x[v] for v in part.local_to_global), 128, key[1])
        self.assertEqual((tuple(result.values[v] for v in part.local_to_global), result.steps, result.terminated), expected)

    def test_cold_clock_proof_keeps_its_warm_leaf(self):
        from test_l0_dynamic import EXPONENTIAL, PERMANENT

        horizon = 1025
        expected = (1, (1 << horizon)+2, 0, 0, 0)
        plan = GenericPlan(PERMANENT, len(EXPONENTIAL))
        first, cooked, hot = (plan.run(EXPONENTIAL, horizon) for _ in range(3))
        self.assertEqual((first.values, cooked.values, hot.values), (expected,)*3)
        self.assertEqual(first.stats.get('dynamic_permanent'), 1)
        self.assertGreater(cooked.stats['proofs'], 0)
        self.assertEqual(hot.stats['literal_passes'], 0)
        self.assertGreater(hot.stats['hits'], 0)

    @static_routes
    def test_overwrite_erases_exponential_history_before_full_state_replay(self):
        horizon, replacement = 1 << 128, 1 << 200
        values = (1, horizon, 0, 1, 0, 0, 1, 0, replacement)
        expected = (1, 0, 0, replacement, 0, 0, 0, 1, 0)
        plan = GenericPlan(OVERWRITE, len(values))
        with forbid_giant_power():
            full = plan.run(values, horizon, 1)
            self.assertEqual((full.values, full.steps, full.first_zero),
                             (expected, horizon, horizon))

            _, analysis, _, names, renamed = prepared(OVERWRITE, values)
            mapped = tuple(expected[i] for i in sorted(names, key=names.__getitem__))
            self.assertEqual(analysis.apply(renamed, horizon), mapped)
            full = analysis.evaluate(renamed, horizon, stop_variable=names[1])
            self.assertEqual((full.values, full.steps, full.first_zero),
                             (mapped, horizon, horizon))
            date = analysis.first_zero_until(renamed, horizon, names[1])
            self.assertEqual((date.status, date.steps), ('FOUND', horizon))

    @static_routes
    def test_huge_window_does_not_materialize_a_nonterminating_observer(self):
        plan = GenericPlan(GAIN, 6)
        self.assertIsNone(plan.certificate())
        horizon = 1 << 20000
        with forbid_giant_power():
            result = plan.run_bounded((1, 1, 0, 0, 0, 0), horizon, 0)
        self.assertEqual((result.status, result.steps), ('UP_TO', horizon))
        self.assertLess(result.stats.get('literal_passes', 0), 64)
        with forbid_giant_power():
            global_result = plan.first_zero_global((1, 1, 0, 0, 0, 0), 0)
        self.assertEqual((global_result.status, global_result.certificate),
                         ('NEVER', 'terminal-geometric'))

    def test_huge_found_date_skips_the_observer_in_one_pending_component(self):
        date = (1 << 4096)+13
        values = (1, date, 0, 1, 0, 0, 1, 0)
        pool, analysis, _, names, renamed = prepared(FOUND, values)
        self.assertFalse(analysis.complete)
        self.assertEqual(len(analysis.parts), 1)
        self.assertIsNone(analysis.parts[0].word.generic().certificate())
        with forbid_giant_power():
            result = analysis.first_zero_until(renamed, 1 << 20000, names[1])
        self.assertEqual((result.status, result.steps), ('FOUND', date))
        self.assertLess(result.stats.get('literal_passes', 0), 64)
        with forbid_giant_power():
            global_result = analysis.first_zero_global(renamed, names[1])
        self.assertEqual((global_result.status, global_result.steps), ('FOUND', date))
        self.assertFalse(analysis.complete)

    def test_original_pc_oracle_all_stop_coordinates_and_full_state(self):
        cases = ((GAIN, (1, 1, 0, 0, 0, 0)),
                 (GAIN, (0, 1, 7, 3, 0, 0)),
                 (FOUND, (1, 17, 0, 1, 0, 0, 1, 0)),
                 (FOUND, (1, 17, 0, 1, 0, 0, 0, 0)))
        for rows, values in cases:
            for ledger in (Ledger(0, 0), Ledger()):
                plan = GenericPlan(rows, len(values), ledger=ledger)
                for horizon in (0, 1, 2, 17, 129):
                    for stop in range(len(values)):
                        with self.subTest(rows=rows, horizon=horizon, stop=stop):
                            expected, steps, found = literal(rows, values, horizon, stop)
                            actual = plan.run_bounded(values, horizon, stop)
                            self.assertEqual(actual.status == 'FOUND', found)
                            if found:
                                self.assertEqual(actual.steps, steps)
                            full = plan.run(values, horizon, stop)
                            self.assertEqual((full.values, full.steps, full.terminated),
                                             (expected, steps, found))
        # Source0 is temporarily empty during every GAIN pass, then restored.
        # A guard changes before source3 is restored in the critical pass.
        values = (1, 17, 0, 1, 0, 0, 1, 0)
        plan = GenericPlan(CUT, 8)
        expected = literal(CUT, values, 4096, 3)
        actual = plan.run_bounded(values, 4096, 3)
        self.assertEqual((actual.status, actual.steps), ('FOUND', expected[1]))
        self.assertEqual(expected[1], 17)
        full = plan.run(values, 4096, 3)
        self.assertEqual((full.values, full.steps, full.terminated), expected)

    def test_sqlite_hot_reload_uses_the_same_proofs_and_no_new_format(self):
        with tempfile.TemporaryDirectory(dir=HERE/'build') as folder:
            path = Path(folder)/'dates.sqlite3'
            pool, analysis, number, names, values = prepared(FOUND, (1, 257, 0, 1, 0, 0, 1, 0))
            self.assertEqual(analysis.first_zero_until(values, 129, names[1]).status, 'UP_TO')
            pool.save(path)
            restored = Pool(path)
            target = restored.analyze(number, L0)
            _, _, _, _, large = prepared(FOUND, (1, (1 << 4096)+13, 0, 1, 0, 0, 1, 0))
            with forbid_giant_power(), patch('l0_bounds.classify', side_effect=AssertionError('recooking after LOAD')):
                result = target.first_zero_until(large, 1 << 20000, names[1])
            self.assertEqual((result.status, result.steps), ('FOUND', (1 << 4096)+13))
            self.assertEqual(result.stats.get('proofs', 0), 0)
            # The existing writer may canonicalize an empty calendar v1 to
            # its v2 representation on the first merge, without new proofs.
            restored.save(path)
            self.assertEqual(restored.save(path)['written_entries'], 0)


@contextmanager
def decimal_integers():
    old = sys.get_int_max_str_digits() if hasattr(sys, 'get_int_max_str_digits') else None
    if old is not None:
        sys.set_int_max_str_digits(0)
    try:
        yield
    finally:
        if old is not None:
            sys.set_int_max_str_digits(old)


def native_batch(commands):
    executable = native_executable('d0', variable='D0_CPP_EXE')
    if not executable.is_file():
        raise unittest.SkipTest('compile the C++/SQLite engine first')
    result = subprocess.run([str(executable), '--batch'], input='\n'.join(commands)+'\n',
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding='ascii', cwd=HERE, timeout=30)
    if result.returncode:
        raise AssertionError((result.returncode, result.stderr))
    answers = [json.loads(line) for line in result.stdout.splitlines() if line]
    if len(answers) != len(commands) or any('error' in answer for answer in answers):
        raise AssertionError(answers)
    return answers


class DateOnlyNativeTests(unittest.TestCase):
    def test_exhausted_emission_then_exact_date_and_numeric_fallback(self):
        rows = (((0,), (), (1, 2)), ((2, 3), (1, 4), (5,)), ((2, 3), (4,), (0,)),
                ((1,), (), (3, 5)), ((4,), (6, 7), (1,)), ((0, 5), (3,), (2, 8)))
        scale = 1 << 96
        initial = (scale, 3, scale, 7, 1, 7, 1, 3, 1)
        _, _, pid, names, _ = prepared(rows, initial)
        setup = f'analyze {pid} 0 - - -'
        analysis, = native_batch([setup])
        values = (initial, tuple(v*7 for v in initial), (0, 3, scale, 0, 1, 7, 0, 3, 1))

        def query(operation, original):
            x = tuple(original[i] for i in sorted(names, key=names.__getitem__))
            args = ' '.join(map(str, (len(x), *x)))
            if operation == 'applyl0':
                return f"{operation} {analysis['id']} 257 {args}"
            return f"{operation} {analysis['id']} 257 {names[1]} {args}"

        commands = [setup] + [query('applyl0', x) for x in values]
        commands += [query('firstzerountil', x) for x in values*2]
        dates = native_batch(commands)[4:]
        for answer, x in zip(dates, values*2, strict=True):
            _, steps, found = literal(rows, x, 257, 1)
            self.assertEqual(answer['status'] == 'FOUND', found)
            if found:
                self.assertEqual(int(answer['steps']), steps)

    def test_unconditional_clear_at_boundary_and_later_refill(self):
        rows = (((0,), (1,), (2, 3)), ((3, 4), (), ()),
                ((5,), (1,), (0, 3)), ((0, 2), (), (4, 5)),
                ((3,), (6, 7), (2,)), ((0,), (), (6,)), ((0,), (), ()))
        initial = (1, 11, 13, 0, 0, 1, 11, 0)
        for program in (rows, rows+(((6,), (), (0,)),)):
            _, _, number, names, values = prepared(program, initial)
            setup = f'analyze {number} 0 - - -'
            analysis, = native_batch([setup])
            stop = names[0]
            vectors = [values, tuple(v << 70 for v in values), values]
            commands = [setup]
            for x in vectors:
                args = ' '.join(map(str, (len(x), *x)))
                commands.append(f"firstzerountil {analysis['id']} 64 {stop} {args}")
            answers = native_batch(commands)[1:]
            for answer, x in zip(answers, vectors, strict=True):
                original = tuple(x[names[v]] for v in range(len(initial)))
                _, date, found = literal(program, original, 64, 0)
                if found:
                    self.assertEqual(answer, {'status': 'FOUND', 'steps': date})
                else:
                    self.assertIn(answer['status'], ('UP_TO', 'NEVER'))

    def test_native_huge_dates_and_original_full_pass_boundaries(self):
        with decimal_integers():
            for rows, initial, stop, status, date in (
                (GAIN, (1, 1, 0, 0, 0, 0), 0, None, None),
                (FOUND, (1, (1 << 4096)+13, 0, 1, 0, 0, 1, 0), 1, 'FOUND', (1 << 4096)+13)):
                _, _, number, names, values = prepared(rows, initial)
                horizon = 1 << 20000
                answers = native_batch([f'analyze {number} 0 - - -',
                    f'firstzerountil 0 {horizon} {names[stop]} {len(values)} '+' '.join(map(str, values))])
                self.assertEqual(answers[0]['id'], 0)
                if status is None:
                    self.assertIn(answers[1]['status'], ('UP_TO', 'NEVER'))
                else:
                    self.assertEqual((answers[1]['status'], answers[1]['steps']), (status, date))
        for rows, old in ((FOUND, 1), (CUT, 3)):
            _, _, number, names, values = prepared(rows, (1, 17, 0, 1, 0, 0, 1, 0))
            answers = native_batch([f'analyze {number} 0 - - -',
                f'firstzerountil 0 129 {names[old]} {len(values)} '+' '.join(map(str, values)),
                f'evaluatel0 0 129 {names[old]} {len(values)} '+' '.join(map(str, values))])
            expected, steps, found = literal(rows, (1, 17, 0, 1, 0, 0, 1, 0), 129, old)
            remapped = [0]*len(values)
            for variable, value in enumerate(expected):
                remapped[names[variable]] = value
            self.assertEqual((answers[1]['status'], answers[1]['steps']), ('FOUND', steps))
            self.assertEqual((answers[2]['values'], answers[2]['steps'], answers[2]['terminated']),
                             (remapped, steps, found))

    def test_native_sqlite_then_python_huge_hot_continuation(self):
        with tempfile.TemporaryDirectory(dir=HERE/'build') as folder, decimal_integers():
            path = Path(folder)/'cross.sqlite3'
            pool, analysis, number, names, values = prepared(FOUND, (1, 257, 0, 1, 0, 0, 1, 0))
            analysis.first_zero_until(values, 129, names[1])
            pool.save(path)
            _, _, _, _, large = prepared(FOUND, (1, (1 << 4096)+13, 0, 1, 0, 0, 1, 0))
            answers = native_batch(['load '+str(path), f'analyze {number} 0 - - -',
                f'firstzerountil 0 {1 << 20000} {names[1]} {len(large)} '+' '.join(map(str, large)),
                'save '+str(path)])
            self.assertEqual((answers[2]['status'], answers[2]['steps']), ('FOUND', (1 << 4096)+13))
            restored = Pool(path)
            target = restored.analyze(number, L0)
            with forbid_giant_power():
                result = target.first_zero_until(large, 1 << 20000, names[1])
            self.assertEqual((result.status, result.steps), ('FOUND', (1 << 4096)+13))
            self.assertEqual(result.stats.get('proofs', 0), 0)


if __name__ == '__main__':
    unittest.main()
