"""Structural hierarchy proofs at original root boundaries."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_small_power import LIMIT_ERROR, numeric_budget
from pid import Call, decode
from test_d0_sqlite import Native
from test_hierarchy import fixture, literal_hierarchy, native_query


def move(source, target, guards=()):
    return (source,), guards, (target,)


GATED = Call(((0,), (1,), (2,)), (move(1, 3),))
BLOCKED = (
    Call(((0,), (1,), (2,)), (move(3, 4, (1,)), move(4, 1))),
    move(5, 2, (1,)),
    move(3, 5, (1,)),
)


def global_cases():
    for raw, entry in (
        ((GATED,), (3, 5, 7, 0)),
        ((Call(((0,), (1,), (2,)), (move(1, 3), move(3, 1))),), (4, 1, 2, 6)),
        ((Call(((4,), (1,), (5,)), (GATED,)),), (3, 5, 7, 0, 8, 2)),
        (BLOCKED, (14, 0, 7, 11, 0, 3)),
    ):
        yield fixture(raw, entry)


def mass_cases():
    steady = (Call(move(0, 1), (move(2, 3), move(3, 2))), move(1, 0))
    yield steady, (2, 0, 5, 0), 0, 'NEVER', None
    yield (*steady, ((4,), (), (2, 3))), (2, 0, 5, 0, 2), 2, 'NEVER', None
    rotation = (Call(move(0, 1), (move(5, 6, (2,)),)), move(1, 0),
                move(2, 7), move(3, 2), move(4, 3), move(7, 4))
    yield rotation, (2, 0, 1, 1, 0, 1, 0, 0), 2, 'FOUND', 2
    wake = (Call(move(0, 1), (move(2, 3, (4,)),)), move(1, 0), move(5, 4, (6,)), move(7, 6))
    yield wake, (2, 0, 5, 0, 0, 1, 0, 1), 2, 'FOUND', 3
    nested = (Call(move(0, 1), (Call(move(2, 3), (((4,), (), (5, 6)),)), move(3, 2))), move(1, 0))
    yield nested, (2, 0, 1, 0, 3, 0, 0), 4, 'FOUND', 1
    accumulating = (Call(move(0, 1), (((2,), (), (3, 4)), move(3, 2))), move(1, 0))
    yield accumulating, (2, 0, 5, 0, 0), 2, 'NEVER', None


def global_native(native, identifier, values, stop):
    args = (identifier, stop, len(values), *values)
    return native.request('firstzeroglobal ' + ' '.join(map(str, args)))


def bridge_cases():
    bridge = Call(((0,), (), ()), (move(1, 2),))
    left = (((1,), (), (3, 4)), move(3, 1), move(4, 1))
    right = Call(((5,), (), (6,)), (move(2, 7),))
    for restores_bridge in (False, True):
        reset = ((6,), (), (0, 5)) if restores_bridge else move(6, 5)
        raw = (bridge, *left, right, reset, move(7, 2))
        # A previously skipped child can either be enabled on entry or recover
        # its timer from the return of the other child.
        for timer in (0, 1, 0):
            yield fixture(raw, (timer, 4, 3, 0, 2, 1, 0, 0))
    delta_child = Call(((5,), (), (6,)), (((2, 8), (), (7,)),))
    yield fixture((bridge, *left, delta_child, move(6, 5), move(7, 2)),
                  (0, 4, 3, 0, 2, 1, 0, 2, 5))


def sampled_d0_case():
    # The three rings align every 5*7*11 leaf passes. The watched coordinate
    # is emptied only on that phase, then restored on the next leaf pass.
    body = [((24,), (), (25, 26)), move(25, 24), move(24, 25, (0, 5)),
            ((26,), (25, 12), ()), move(25, 24)]
    for a, b in ((0, 4), (5, 11), (12, 22)):
        body.extend((move(a, 23), *(move(v+1, v) for v in range(a, b)), move(23, b)))
    body = tuple(tuple(tuple(v+2 for v in role) for role in row) for row in body)
    entry = (128, 0, *(int(v in (0, 5, 12, 24, 26)) for v in range(27)))
    return fixture((Call(move(0, 1), body), move(1, 0)), entry)


def sampled_d0_never_case():
    body = [((26,), (), ()), move(24, 25, (0, 5)), ((25,), (12,), (24, 26)), move(25, 24)]
    for a, b in ((0, 4), (5, 11), (12, 22)):
        body.extend((move(a, 23), *(move(v+1, v) for v in range(a, b)), move(23, b)))
    # Growth outside support makes iteration infeasible at large horizons.
    body.extend((((24,), (), (27, 28)), move(27, 24), move(28, 24)))
    body.extend((move(24, 25), move(25, 24))*30)
    initial = tuple(int(v in (0, 5, 12, 24, 26)) for v in range(29))
    shifted = literal_hierarchy(body, initial, 1)[0]
    raw = (Call(move(29, 30), tuple(body)), move(30, 31), move(31, 29))
    return fixture(raw, (*shifted, 385, 0, 0))


def rearmed_d0_case(timer=23*514):
    first, last, a, b, out = 5, 28, 29, 30, 31
    body = (*(move(v, v+1) for v in range(last-1, first-1, -1)),
            ((1,), (last,), ()), ((a,), (), (b, out)), move(b, a))
    raw = (((2,), (), (1, 3)), move(3, 2), Call(move(0, 4, (1,)), body), move(last, first))
    return fixture(raw, tuple(timer if v == 0 else int(v in (1, 2, first, a)) for v in range(out+1)))


def warm_d0_child(analysis, entry):
    child = analysis.child(0, 0)
    values = child.project(entry)
    return tuple(part.word.prepare().trajectory(sum(1 << i for i, v in enumerate(part.local_to_global) if values[v]))
                 for part in child.analysis.parts)


class HierarchyStructuralTests(unittest.TestCase):
    def test_support_successors_are_shared_by_observers_and_magnitudes(self):
        body = (((2,), (), (3, 4)), move(3, 2), move(4, 2))
        raw = (Call(move(0, 1), body), move(1, 0), move(5, 9), move(6, 5, (2,)),
               move(7, 6), move(8, 7), move(9, 8))
        pid, tree, entry, names = fixture(raw, (3, 0, 1, 0, 0, 1, 1, 1, 0, 0))
        root = Pool().analyze(pid)
        self.assertEqual(root.first_zero_global(entry, names.index(5)).steps, 3)
        wider = tuple(2 * value for value in entry)
        with patch('hierarchy_support._step', side_effect=AssertionError('certified support was replayed')):
            for coordinate, date in ((6, 2), (7, 1)):
                stop = names.index(coordinate)
                for values in (entry, wider):
                    proof = root.first_zero_global(values, stop)
                    self.assertEqual((proof.status, proof.steps), ('FOUND', date))
                    bounded = root.first_zero_until(values, 8, stop)
                    self.assertEqual((bounded.status, bounded.steps), ('FOUND', date))
                    expect = literal_hierarchy(tree, values, 8, stop)
                    self.assertEqual(expect[1:3], (date, date))

    def test_global_fixed_points_match_the_root_boundary(self):
        for pid, program, entry, _ in global_cases():
            plan = Pool().analyze(pid)
            for stop in range(len(entry)):
                with self.subTest(pid=pid, stop=stop):
                    _, _, date, _ = literal_hierarchy(program, entry, 5, stop)
                    result = plan.first_zero_global(entry, stop)
                    self.assertIsNotNone(result)
                    self.assertEqual(result.status, 'NEVER' if date is None else 'FOUND')
                    if date is not None:
                        self.assertEqual(result.steps, date)

    def test_global_does_not_certify_a_guard_about_to_wake(self):
        raw = (GATED, move(4, 1))
        pid, program, entry, names = fixture(raw, (1, 0, 5, 0, 2))
        stop = names.index(0)
        self.assertEqual(literal_hierarchy(program, entry, 5, stop)[2], 2)
        result = Pool().analyze(pid).first_zero_global(entry, stop)
        if result is not None:
            self.assertEqual((result.status, result.steps), ('FOUND', 2))
        with Native() as native:
            identifier = native.request(f'analyze {pid}')['id']
            answer = global_native(native, identifier, entry, stop)
            self.assertIn(answer['status'], ('UNAVAILABLE', 'FOUND'))
            if answer['status'] == 'FOUND':
                self.assertEqual(answer['steps'], 2)

    def test_global_observes_without_materializing_an_unrelated_output(self):
        body = (((1,), (), (2, 3)), move(2, 1), move(3, 1), move(4, 5))
        pid, _, entry, names = fixture((Call(((0,), (), ()), body),), (1 << 96, 1, 0, 0, 5, 0))
        stop = names.index(4)
        root = Pool().analyze(pid)
        with numeric_budget(128):
            proof = root.first_zero_global(entry, stop)
        self.assertEqual((proof.status, proof.steps), ('FOUND', 1))
        with Native('--in-process', '--max-bits', '128') as native:
            identifier = native.request(f'analyze {pid}')['id']
            self.assertEqual(global_native(native, identifier, entry, stop), {'status': 'FOUND', 'steps': 1})

    def test_native_global_fixed_points_match_the_root_boundary(self):
        with Native() as native:
            for pid, program, entry, _ in global_cases():
                identifier = native.request(f'analyze {pid}')['id']
                for stop in range(len(entry)):
                    with self.subTest(pid=pid, stop=stop):
                        _, _, date, _ = literal_hierarchy(program, entry, 5, stop)
                        result = global_native(native, identifier, entry, stop)
                        self.assertEqual(result['status'], 'NEVER' if date is None else 'FOUND')
                        if date is not None:
                            self.assertEqual(result['steps'], date)

    def test_global_bounded_active_mass_matches_literal(self):
        pool = Pool()
        with Native() as native:
            for raw, values, watched, status, date in mass_cases():
                pid, program, entry, names = fixture(raw, values)
                stop = names.index(watched)
                with self.subTest(pid=pid):
                    expected = literal_hierarchy(program, entry, 12, stop)
                    self.assertEqual(expected[2], date)
                    plan = pool.analyze(pid)
                    proof = plan.first_zero_global(entry, stop)
                    self.assertEqual(proof.status, status)
                    if date is not None:
                        self.assertEqual(proof.steps, date)
                    result = plan.evaluate(entry, 12, stop_variable=stop)
                    self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)
                    identifier = native.request(f'analyze {pid}')['id']
                    proof = global_native(native, identifier, entry, stop)
                    self.assertEqual(proof['status'], status)
                    if date is not None:
                        self.assertEqual(proof['steps'], date)
                    result = native_query(native, 'evaluatel0', identifier, entry, 12, stop)
                    self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                                      result['terminated']), expected)

    def test_global_support_accepts_growth_and_declines_ambiguous_payments(self):
        growing = (Call(move(0, 1), (((2,), (), (3, 4)), move(3, 2), move(4, 2))), move(1, 0))
        slow_debit = (Call(move(0, 2, (1,)), (move(1, 3),)), move(3, 1))
        with Native() as native:
            for raw, values, variable, status in ((growing, (2, 0, 5, 0, 0), 0, 'NEVER'),
                                                   (slow_debit, (1 << 96, 1, 0, 0), 0, 'UNAVAILABLE')):
                pid, _, entry, names = fixture(raw, values)
                stop = names.index(variable)
                with self.subTest(pid=pid):
                    proof = Pool().analyze(pid).first_zero_global(entry, stop)
                    self.assertEqual('UNAVAILABLE' if proof is None else proof.status, status)
                    identifier = native.request(f'analyze {pid}')['id']
                    self.assertEqual(global_native(native, identifier, entry, stop)['status'], status)

    def test_hierarchical_support_proves_date_without_computing_magnitudes(self):
        pid = 1563078877016612574289153
        values = (1 << 96, 0, 1, 0, 0, 0, 0, 1)
        analysis = Pool().analyze(pid)
        with numeric_budget(128):
            self.assertEqual(analysis.first_zero_global(values, 2).steps, 2)
            for horizon in (2, 8, 1 << 96):
                answer = analysis.first_zero_until(values, horizon, 2)
                self.assertEqual((answer.status, answer.steps), ('FOUND', 2))
        with Native('--in-process', '--max-bits', '128') as native:
            identifier = native.request(f'analyze {pid}')['id']
            self.assertEqual(global_native(native, identifier, values, 2), {'status': 'FOUND', 'steps': 2})
            for horizon in (2, 8, 1 << 96):
                answer = native_query(native, 'firstzerountil', identifier, values, horizon, 2)
                self.assertEqual((answer['status'], answer['steps']), ('FOUND', 2))

    def test_same_support_partial_payments_have_different_stop_dates(self):
        pid = 5054566
        analysis = Pool().analyze(pid)
        with Native('--in-process') as native:
            identifier = native.request(f'analyze {pid}')['id']
            for timer, wanted in ((1, 'FOUND'), (2, 'NEVER')):
                values = (timer, 1, 0, 0, 0)
                proof = analysis.first_zero_until(values, 16, 0)
                native_proof = native_query(native, 'firstzerountil', identifier, values, 16, 0)
                self.assertEqual((proof.status, native_proof['status']), (wanted, wanted))
                if timer == 1:
                    self.assertEqual((proof.steps, native_proof['steps']), (1, 1))

    def test_global_mass_skips_large_repeated_child_cycles(self):
        raw = (Call(move(0, 1), (move(2, 4), move(3, 2), move(4, 3))), move(1, 0))
        pid, _, entry, names = fixture(raw, (1 << 96, 0, 1, 2, 0))
        stop = names.index(2)
        self.assertEqual(Pool().analyze(pid).first_zero_global(entry, stop).status, 'NEVER')
        with Native() as native:
            identifier = native.request(f'analyze {pid}')['id']
            self.assertEqual(global_native(native, identifier, entry, stop)['status'], 'NEVER')

    def test_resident_child_trajectory_observes_only_root_samples_after_reopen(self):
        pool = Pool()
        pid, program, entry, names = sampled_d0_case()
        stop = names.index(28)
        root = pool.analyze(pid)
        self.assertEqual(tuple(len(route.cycle) for route in warm_d0_child(root, entry)), (385,))
        expected = literal_hierarchy(program, entry, 1000, stop)
        self.assertEqual(expected[2], 382)
        result = root.evaluate(entry, 1000, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)

        never, _, positive, never_names = sampled_d0_never_case()
        observed = never_names.index(26)
        different_stride = list(positive)
        different_stride[never_names.index(29)] += 1
        root = pool.analyze(never)
        self.assertEqual(tuple(len(route.cycle) for route in warm_d0_child(root, positive)), (385,))
        folder = Path(__file__).resolve().parents[1]/'build'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp, Native('--in-process', '--max-bits', '128') as native:
            path = Path(tmp) / 'child-cycles.sqlite'
            argument = json.dumps(path.as_posix())
            pool.save(path)
            native.request('load ' + argument)
            identifier = native.request(f'analyze {pid}')['id']
            date = native_query(native, 'firstzerountil', identifier, entry, 1000, stop)
            self.assertEqual((date['status'], date['steps']), ('FOUND', 382))
            identifier = native.request(f'analyze {never}')['id']
            for horizon in (1024, 1 << 96):
                date = native_query(native, 'firstzerountil', identifier, positive, horizon, observed)
                self.assertEqual(date['status'], 'NEVER')
            date = native_query(native, 'firstzerountil', identifier, different_stride, 1024, observed)
            self.assertEqual((date['status'], date['steps']), ('FOUND', 1))
            native.request('save ' + argument)
            restored = Pool().load(path).analyze(never)
            with numeric_budget(128):
                for horizon in (1024, 1 << 96):
                    self.assertEqual(restored.first_zero_until(positive, horizon, observed).status, 'NEVER')
                date = restored.first_zero_until(different_stride, 1024, observed)
                self.assertEqual((date.status, date.steps), ('FOUND', 1))

    def test_rearmed_d0_child_payments_at_exact_and_partial_exhaustion(self):
        pool = Pool()
        with Native() as native:
            for timer in (23*66, 23*66+9):
                pid, program, entry, names = rearmed_d0_case(timer)
                plan = pool.analyze(pid)
                warm_d0_child(plan, entry)
                identifier = native.request(f'analyze {pid}')['id']
                for horizon in (16, 65, 66, 67, 72):
                    for stop in (None, names.index(0), names.index(1), names.index(5), names.index(31)):
                        with self.subTest(timer=timer, horizon=horizon, stop=stop):
                            expected = literal_hierarchy(program, entry, horizon, stop)
                            if stop is None:
                                self.assertEqual(plan.apply(entry, horizon), expected[0])
                                answer = native_query(native, 'applyl0', identifier, entry, horizon)
                                self.assertEqual(tuple(answer['values']), expected[0])
                            else:
                                result = plan.evaluate(entry, horizon, stop_variable=stop)
                                self.assertEqual((result.values, result.steps, result.first_zero,
                                                  result.terminated), expected)
                                self.assertEqual(plan.first_zero_until(entry, horizon, stop).status == 'FOUND',
                                                 expected[3])
                                answer = native_query(native, 'evaluatel0', identifier, entry, horizon, stop)
                                self.assertEqual((tuple(answer['values']), answer['steps'], answer['first_zero'],
                                                  answer['terminated']), expected)
                                date = native_query(native, 'firstzerountil', identifier, entry, horizon, stop)
                                self.assertEqual(date['steps'] if date['status'] == 'FOUND' else None, expected[2])

    def test_rearmed_d0_payments_keep_the_intermediate_numeric_limit(self):
        # A wide intermediate is erased later in the same root pass.
        pid = 2050569550343564445336219367795722785437545551188847001629685937756804321062231761149443
        entry = (1, 1, 0, 495, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 32760, 0, 0, 0, 1, 0)
        plan = Pool().analyze(pid)
        self.assertEqual(plan.apply(entry, 43), literal_hierarchy(decode(pid), entry, 43)[0])
        with numeric_budget(16), self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
            plan.apply(entry, 43)
        with Native('--in-process', '--max-bits', '16') as native:
            identifier = native.request(f'analyze {pid}')['id']
            arguments = (identifier, 43, len(entry), *entry)
            rejected = native.request('applyl0 ' + ' '.join(map(str, arguments)), allow_error=True)
            self.assertEqual(rejected['error'], LIMIT_ERROR)

    def check_bridge(self, check):
        cases = list(bridge_cases())
        outer = Call(((8,), (), (9,)), decode(cases[0][0]))
        cases.append(fixture((outer,), (*cases[0][2], 2, 3)))
        empty_body = Call(((0,), (), (1,)), (
            Call(((2,), (), ()), (move(3, 4),)),
        ))
        cases.append(fixture((empty_body,), (5, 2, 0, 4, 0)))
        for pid, program, entry, _ in cases:
            for horizon in (0, 1, 16, 129):
                for stop in (None, *range(len(entry))):
                    with self.subTest(pid=pid, horizon=horizon, stop=stop):
                        check(pid, entry, horizon, stop, literal_hierarchy(program, entry, horizon, stop))

    def test_repartition_uses_each_query_activation_and_common_stop(self):
        pool = Pool()

        def check(pid, values, horizon, stop, expected):
            plan = pool.analyze(pid)
            if stop is None:
                self.assertEqual(plan.apply(values, horizon), expected[0])
            else:
                result = plan.evaluate(values, horizon, stop_variable=stop)
                self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)
                date = plan.first_zero_until(values, horizon, stop)
                self.assertEqual(date.steps if date.status == 'FOUND' else None, expected[2])

        self.check_bridge(check)

    def test_native_repartition_preserves_state_and_stop(self):
        with Native() as native:
            identifiers = {}

            def check(pid, values, horizon, stop, expected):
                if pid not in identifiers:
                    identifiers[pid] = native.request(f'analyze {pid}')['id']
                identifier = identifiers[pid]
                action = 'applyl0' if stop is None else 'evaluatel0'
                result = native_query(native, action, identifier, values, horizon, stop)
                self.assertEqual(tuple(result['values']), expected[0])
                if stop is not None:
                    self.assertEqual((result['steps'], result['first_zero'], result['terminated']), expected[1:])
                    date = native_query(native, 'firstzerountil', identifier, values, horizon, stop)
                    self.assertEqual(date['steps'] if date['status'] == 'FOUND' else None, expected[2])

            self.check_bridge(check)

    def test_repartition_separates_a_d0_piece_from_a_live_nested_call(self):
        pid = 45719473912710204469510593126057709383862188
        values = (16, 0, 4, 3, 0, 2, 12, 0, 7, 0, 0, 0)
        plan = Pool().analyze(pid)
        horizon, stop = 129, 2
        expected = literal_hierarchy(decode(pid), values, horizon, stop)
        result = plan.evaluate(values, horizon, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)
        self.assertTrue(plan.pool._hierarchy_residual_levels[0])
        self.assertIn((plan.parts[0].word, 1), plan.pool._child_plans)
        with Native() as native:
            identifier = native.request(f'analyze {pid}')['id']
            answer = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
            self.assertEqual((tuple(answer['values']), answer['steps'], answer['first_zero'],
                              answer['terminated']), expected)

    def test_repartition_preserves_existing_child_learning(self):
        bridge = Call(((0,), (), ()), (move(1, 2),))
        left = (((1,), (), (3, 4)), move(3, 1), move(4, 1))
        right = Call(((5,), (), (6,)), (move(2, 7), move(8, 2)))
        pid, program, entry, names = fixture((bridge, *left, right, move(6, 5), move(7, 8)),
                                             (0, 4, 3, 0, 2, 3, 0, 0, 1))
        pool = Pool()
        plan = pool.analyze(pid)
        stop = names.index(2)
        expected = literal_hierarchy(program, entry, 129, stop)
        result = plan.evaluate(entry, 129, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)
        self.assertIn((plan.parts[0].word, 1), pool._child_plans)

        pid, program, entry, names = fixture((bridge, *left, right, move(6, 5), move(7, 8)),
                                             (0, 4, 3, 0, 2, 5, 0, 0, 1))
        stop = names.index(1)
        expected = literal_hierarchy(program, entry, 129, stop)
        folder = Path(__file__).resolve().parents[1]/'build'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp, Native() as native:
            path = Path(tmp) / 'links.sqlite'
            identifier = native.request(f'analyze {pid}')['id']
            result = native_query(native, 'evaluatel0', identifier, entry, 129, stop)
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                              result['terminated']), expected)
            native.request('save ' + json.dumps(path.as_posix()))
            loaded = Pool().load(path)
            self.assertIn((loaded.analyze(pid).parts[0].word, 1), loaded._child_plans)

    def test_sqlite_preserves_original_root_and_child_links(self):
        pid, program, entry, _ = next(bridge_cases())
        fixed, _, gated_entry, _ = next(global_cases())
        pool = Pool()
        plan = pool.analyze(pid)
        stop, horizon = 4, 129
        expected = literal_hierarchy(program, entry, horizon, stop)
        link = plan.child(0, 1)
        plan.evaluate(entry, horizon, stop_variable=stop)
        pool.analyze(fixed).first_zero_global(gated_entry, 1)
        folder = Path(__file__).resolve().parents[1]/'build'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp, Native() as native:
            path = Path(tmp) / 'structural.sqlite'
            argument = json.dumps(path.as_posix())
            pool.save(path)
            native.request('load ' + argument)
            identifier = native.request(f'analyze {pid}')['id']
            result = native_query(native, 'evaluatel0', identifier, entry, horizon, stop)
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                              result['terminated']), expected)
            fixed_id = native.request(f'analyze {fixed}')['id']
            self.assertEqual(global_native(native, fixed_id, gated_entry, 1), {'status': 'FOUND', 'steps': 1})
            native.request('save ' + argument)
            restored = Pool().load(path)
            again = restored.analyze(pid)
            child = again.child(0, 1)
            self.assertEqual(child.local_to_global, link.local_to_global)
            self.assertEqual(again.apply(entry, horizon), literal_hierarchy(program, entry, horizon)[0])
            proof = restored.analyze(fixed).first_zero_global(gated_entry, 1)
            self.assertEqual((proof.status, proof.steps), ('FOUND', 1))


if __name__ == '__main__':
    unittest.main()
