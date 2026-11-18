"""Independent PC, snapshot and SQLite checks for the four L0 routes."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from random import Random
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_small_power import LIMIT_ERROR, numeric_budget
from l0_generic import GenericPlan, merge_snapshots, one_pass
from l0_linear import LinearFlatPlan, _Cycle
from test_l0_generic import static_routes
from l0_words import Ledger, Limits
from test_l0_calendar_progress import native_session, request
from test_l0_four import L0, program
from test_l0_generic_wire import native as native_wire
from test_l0_total_regression import literal


CASES = (
    (18446744073676022099, 1, 3),
    (18446744073687611194, 1, 3),  # Exact cone needed.
    (18446744073676003348, 2, 1),
    (18446744073677594792, 2, 2),
    (18446744073675997761, 3, 3),
    (18446744073676007191, 3, 3),
    (18446744073676009540, 4, 1),
    (18446744073676413759, 4, 2),
    (18446744073676009549, 4, 3),
)
COMPOSED_CASES = (
    (18446744073687418724, 4, (1, 1 << 65, 5, 0, 5, 3, 1 << 65)),  # WordID 620591, geometric
    (18446744073682425369, 4, (3, 1, 5, 3, 1, 1 << 65)),  # WordID 331874, two roots
    (18446744073685145287, 4, (1, 3, 0, 3, 0, 5, 0, 1 << 65)),  # WordID 493055, mixed history
    (18446744073687617065, 3, (0, 3, 3, 5, 1, 89, 3, 1, 5, 1, 1, 1 << 65)),  # WordID 631117, mixed direct
)

SHORT_DATE_READERS = (18446744073676009549, 18446744073676038865, 18446744073676103041)
COMPOSED_VALUES = {pid: values for pid, _, values in COMPOSED_CASES}
ALL_CASES = CASES+tuple((pid, stage, 3) for pid, stage, _ in COMPOSED_CASES)
CROSSING = (((0, 1), (), (2, 3)), ((2,), (), (0,)), ((3,), (), (0,)))
CROSSING_VALUES = (1, (1 << 8000)-2, 0, 0)
CROSSING_RESULT = ((1 << 8000)-1, 0, 0, 0)
FIBONACCI = (((0, 2), (), (3, 4)), ((3,), (), (0,)), ((1,), (), (0,)), ((4,), (), (1,)))


def fibonacci_example(turns):
    current, following = 0, 1
    for _ in range(turns+2):
        current, following = following, current+following
    return (1, 0, current-2, 0, 0), (current-1, 0, 0, 0, 0)


def affine_suffix(rows, values, horizon):
    """A repeated read projection gives constant observer drift per period."""
    repeats, tail = divmod(horizon-257, 2)
    first = literal(rows, values, 257+tail).values
    following = literal(rows, first, 2).values
    readers = {v for sources, guards, _ in rows for v in (*sources, *guards)}
    assert all(first[v] == following[v] for v in readers)
    return tuple(a+repeats*(b-a) for a, b in zip(first, following))


class NextCalendar(unittest.TestCase):
    def test_short_l0_cooking_can_share_pair_and_triple_graphs(self):
        from l0_classify import ControlLimits, classify_control
        from l0_linear import _HistoryScratch
        import l0_linear

        rows, width = program(COMPOSED_CASES[0][0])
        limits = ControlLimits()
        control = classify_control(rows, width, limits)
        scratch = _HistoryScratch()
        with patch.object(l0_linear, '_pair_graph', wraps=l0_linear._pair_graph) as pair_build, \
                patch.object(l0_linear, '_triple_graph', wraps=l0_linear._triple_graph) as triple_build:
            pair = scratch.graph(control, limits)
            triple = scratch.triples(control, limits, pair)
            self.assertIs(scratch.graph(control, limits), pair)
            self.assertIs(scratch.triples(control, limits, pair), triple)
            self.assertEqual((pair_build.call_count, triple_build.call_count), (1, 1))
        self.assertLessEqual(scratch.bytes, limits.bytes//16)

    def test_short_date_reader_state_preserves_the_exact_output(self):
        for stage, pid in enumerate(SHORT_DATE_READERS, 4):
            with self.subTest(stage=stage):
                rows, width = program(pid)
                values = tuple(3*v+1 for v in range(width))
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_next(), 3)
                self.assertEqual(plan.next_stage, stage)
                before = plan.export(), plan._ledger.bytes
                with patch.object(LinearFlatPlan, '_execute', side_effect=AssertionError('calendar used for short state')):
                    self.assertEqual(plan.run(values, 64).values, literal(rows, values, 64).values)
                self.assertEqual((plan.export(), plan._ledger.bytes), before)
                for horizon in (64, 65, 128):
                    expected = literal(rows, values, horizon, 0)
                    actual = plan.run(values, horizon, 0)
                    self.assertEqual((actual.values, actual.steps, actual.first_zero),
                                     (expected.values, expected.steps, expected.first_zero))
    def test_immutable_guards_cook_only_requested_active_rows(self):
        rows = ((CROSSING[0][0], (4, 5), CROSSING[0][2]), *CROSSING[1:])
        ledger = Ledger()
        plan = GenericPlan(rows, 6, ledger=ledger)
        snapshot = plan.export()
        self.assertEqual(plan.prepare_guards(CROSSING_VALUES+(0, 1)), 1)
        self.assertEqual(len(plan._guards.plans), 1)
        nodes = ledger.nodes
        self.assertEqual(plan.prepare_guards(CROSSING_VALUES+(1, 0)), 1)
        self.assertEqual(len(plan._guards.plans), 1)
        self.assertEqual(ledger.nodes, nodes)
        values = CROSSING_VALUES+(1, 1)
        self.assertEqual(plan.prepare_guards(values), 3)
        self.assertEqual(len(plan._guards.plans), 2)
        self.assertEqual(plan.export(), snapshot)
        self.assertEqual(plan.first_zero_global(values, 1).steps, 8000)
        with patch.object(_Cycle, 'advance_core', side_effect=AssertionError('unneeded final state')):
            date = plan.run_bounded(values, 7999, 1)
        self.assertEqual((date.status, date.steps), ('UP_TO', 7999))
        self.assertEqual(plan.run_bounded(values, 8000, 1).steps, 8000)
        disabled = CROSSING_VALUES+(1, 0)
        self.assertEqual(plan.run(disabled, 1 << 4096).values, disabled)
        self.assertEqual(plan.first_zero_global(disabled, 4).status, 'NEVER')
        self.assertEqual(plan.first_zero_global(disabled, 5).steps, 0)

    def test_immutable_guard_modes_keep_mutable_conditions_and_exact_stop(self):
        rows = (((0, 1), (2, 3), (4,)), ((4,), (5,), (2,)), ((2,), (), (0,)))
        plan = GenericPlan(rows, 6, ledger=Ledger())
        self.assertEqual(plan.prepare_guards((1, 1, 1, 0, 1, 1)), 1)
        self.assertEqual(tuple(v for v, _ in plan._guards.variables), (3, 5))
        for flags in ((0, 0), (0, 1), (1, 0), (1, 1)):
            values = (11, 13, 2, flags[0], 17, flags[1])
            plan.prepare_guards(values)
            for stop in (None, *range(6)):
                for horizon in (0, 1, 64, 257):
                    want = literal(rows, values, horizon, stop)
                    got = plan.run(values, horizon, stop)
                    self.assertEqual((got.values, got.steps, got.first_zero),
                                     (want.values, want.steps, want.first_zero))
                    if stop is not None:
                        date = plan.run_bounded(values, horizon, stop)
                        self.assertEqual(date.status == 'FOUND', want.first_zero is not None)
                        if date.status == 'FOUND':
                            self.assertEqual(date.steps, want.first_zero)
        refused = GenericPlan(rows, 6, limits=Limits(nodes=0))
        self.assertEqual(refused.prepare_guards((1,)*6), 0)

    def test_fixed_inputs_do_not_cook_immutable_guard_branches(self):
        fixed = (0, 1, 2, 1, 1, 1, 0, 1, 0, 1, 1, 0)
        for pid, values in ((18446744073700254703, None), (18446744073685081480, None),
                            (18446744073703028005, fixed)):
            with self.subTest(pid=pid):
                rows, width = program(pid)
                written = {v for sources, _, targets in rows for v in sources+targets}
                if values is None:
                    flags = {v for _, guards, _ in rows for v in guards if v not in written}
                    values = tuple(int(v in flags) for v in range(width))
                else:
                    state = list(values)
                    self.assertTrue(one_pass(rows, state))
                    self.assertEqual(tuple(state), values)
                ledger = Ledger()
                plan = GenericPlan(rows, width, ledger=ledger)
                horizon = 1 << 32
                got = plan.run(values, horizon)
                self.assertEqual((got.values, got.steps), (values, horizon))
                self.assertIsNone(plan._guards)
                self.assertEqual((ledger.nodes, ledger.bytes), (0, 0))
                for stop in plan.consumed:
                    if values[stop]:
                        result = plan.run_bounded(values, horizon, stop)
                        self.assertEqual(result.status, 'NEVER')
                        self.assertIsNone(plan._guards)

    def test_immutable_guard_standalone_budget_is_enforced(self):
        rows = ((CROSSING[0][0], (4, 5), CROSSING[0][2]), *CROSSING[1:])
        plan = GenericPlan(rows, 6, limits=Limits(bytes=2048))
        self.assertEqual(plan.prepare_guards(CROSSING_VALUES+(1, 1)), 0)
        self.assertLessEqual(plan._guards.budget.bytes, 2048)

    def test_ready_guard_branch_keeps_short_never_proof(self):
        rows, width = program(18446744073707363266)
        values = (1 << 66, 1, 1, 3, 1 << 66, 1 << 66, 13, 1, 1, 13, 3)
        cold, hot = (GenericPlan(rows, width, ledger=Ledger()) for _ in range(2))
        self.assertEqual(hot.prepare_guards(values), 1)
        expected = cold.run_bounded(values, 64, 0)
        actual = hot.run_bounded(values, 64, 0)
        self.assertEqual((expected.status, actual.status, actual.steps), ('NEVER', 'NEVER', expected.steps))

    def test_ready_guard_branch_proves_never_with_polynomial_readers(self):
        cases = ((18446744073676084539, (17, 3, 3, 0, 17, 3, 3, 0, 1 << 66, 0, 17, 13, 13),
                  1, {'algebraic-reader': 1}),
                 (18446744073702157486, (2, 2, 17, 13, 1, 13, 1 << 66, 1 << 66, 0),
                  0, {'invariant-face': 2, 'history3': 3}))
        for pid, values, stop, passes in cases:
            rows, width = program(pid)
            hot = GenericPlan(rows, width, ledger=Ledger())
            self.assertEqual(hot.prepare_guards(values), 3)
            for horizon in (127, 257, 258, 259, 512, 1024, 4096, 1 << 96):
                with self.subTest(pid=pid, horizon=horizon):
                    date = hot.run_bounded(values, horizon, stop)
                    self.assertEqual((date.status, date.steps), ('NEVER', horizon))
                    self.assertIn(date.certificate, passes)
                    self.assertEqual(date.stats['literal_passes'], passes[date.certificate])

    def test_ready_guard_branch_keeps_a_future_affine_stop_bounded(self):
        rows = (((0, 1), (3,), (2,)), ((2,), (), (0,)))
        date = (1 << 96)+3
        values = (1, date, 0, 1)
        plan = GenericPlan(rows, 4, ledger=Ledger())
        self.assertEqual(plan.prepare_guards(values), 1)
        for horizon in (64, 257, 258, date-1):
            with self.subTest(horizon=horizon):
                result = plan.run_bounded(values, horizon, 1)
                self.assertEqual((result.status, result.steps), ('UP_TO', horizon))
                self.assertEqual(result.stats.get('future_stop'), 1)
        for horizon in (date, date+1):
            result = plan.run_bounded(values, horizon, 1)
            self.assertEqual((result.status, result.steps), ('FOUND', date))

    def test_ready_guard_branch_proves_geometric_and_algebraic_absence(self):
        large = 1 << 66
        cases = ((18446744073706806229, (0, 2, 0, 2, 3, 0, 0, 2), 4, 4),
                 (18446744073676557660, (1, 0, large, large, large, 3, large, 17, 3, large), 3, 5))
        for pid, values, stop, passes in cases:
            rows, width = program(pid)
            plan = GenericPlan(rows, width, ledger=Ledger())
            self.assertEqual(plan.prepare_guards(values), 3)
            for horizon in (257, 258, 512, (1 << 96)+3):
                with self.subTest(pid=pid, horizon=horizon):
                    date = plan.run_bounded(values, horizon, stop)
                    self.assertEqual((date.status, date.steps), ('NEVER', horizon))
                    self.assertLessEqual(date.stats['literal_passes'], passes)

    @static_routes
    def test_cold_full_state_leaves_the_scoped_abstract_evaluator(self):
        rows, width = program(18446744073709082767)
        values = (0, 1, 13, 0, 5, 5, (1 << 5000)+13, 1, 0, 0)
        horizon = 1 << 20
        plan = GenericPlan(rows, width)
        route = GenericPlan._next_run
        handoffs = []

        def trace_tail(plan, state, remaining, stop, dates):
            tail = route(plan, state, remaining, stop, dates)
            handoffs.append((state, remaining, tail.stats['literal_passes']))
            return tail

        with patch.object(GenericPlan, '_next_run', trace_tail):
            result = plan.run(values, horizon)
        self.assertEqual((plan.next_stage, result.steps), (1, horizon))
        (origin, remaining, tail_literal), = handoffs
        self.assertLess(remaining, horizon)
        self.assertEqual(origin, literal(rows, values, horizon-remaining).values)
        self.assertLess(tail_literal, 32)
        self.assertEqual(result.stats['literal_passes'], 32+tail_literal)
        self.assertEqual(result.stats['literal_passes']+result.stats['jumped_passes'], horizon)
        self.assertEqual(plan.literal_passes, result.stats['literal_passes'])
        hot = plan.run(values, horizon)
        self.assertLess(hot.stats['literal_passes'], 32)
        self.assertEqual(result.values, hot.values)

    @static_routes
    def test_automatic_priority_on_cold_date(self):
        for pid, stage, kind in (CASES[0], CASES[2], CASES[4], CASES[6]):
            with self.subTest(stage=stage):
                rows, width = program(pid)
                analysis = Pool().analyze(pid, L0)
                word = next(part.word for part in analysis.parts if part.word.program == rows)
                values, stop = tuple(range(1, width+1)), rows[0][0][0]
                answer = analysis.first_zero_global(values, stop)
                self.assertIsNotNone(answer)
                self.assertEqual((word.generic().next_stage, word.generic().prepare_next()), (stage, kind))

    def test_original_pc_oracle(self):
        random = Random(1417)
        for pid, stage, kind in ALL_CASES:
            with self.subTest(pid=pid, stage=stage):
                rows, width = program(pid)
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_next(stage), kind)
                for values in (COMPOSED_VALUES.get(pid, tuple(range(1, width+1))),
                               tuple(random.randrange(12) for _ in range(width)),
                               tuple(random.choice((0, 1, 79, 1 << 65)) for _ in range(width))):
                    for stop in (None, *range(width)):
                        for horizon in (0, 1, 17, 65, 257):
                            want = literal(rows, values, horizon, stop)
                            got = plan.run(values, horizon, stop)
                            self.assertEqual((got.values, got.steps, got.first_zero),
                                             (want.values, want.steps, want.first_zero))
                            if stop is not None:
                                date = plan.run_bounded(values, horizon, stop)
                                self.assertEqual(date.status == 'FOUND', want.first_zero is not None)
                                if date.status == 'FOUND':
                                    self.assertEqual(date.steps, want.first_zero)
                        if stop is not None:
                            date = plan.first_zero_global(values, stop)
                            self.assertIsNotNone(date)
                            if want.first_zero is not None:
                                self.assertEqual((date.status, date.steps), ('FOUND', want.first_zero))
                            elif date.status == 'FOUND':
                                self.assertGreater(date.steps, 257)

    def test_composed_readers_materialize_within_budget(self):
        for pid, stage, values in COMPOSED_CASES:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_next(stage), 3)
                self.assertTrue(plan._next.date_only)
                got = plan._next.try_full(values, 257)
                self.assertIsNotNone(got)
                self.assertGreater(got.stats['jumped_passes'], 0)
                self.assertEqual(got.values, literal(rows, values, 257).values)

    def test_composed_readers_limit_states_and_keep_exact_dates(self):
        horizon = 257
        limit = 64
        for pid, stage, values in COMPOSED_CASES:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                values = tuple(min(value, (1 << limit)-1) for value in values)
                plan = GenericPlan(rows, width)
                self.assertEqual(plan.prepare_next(stage), 3)
                expected = literal(rows, values, horizon)
                self.assertGreater(max(value.bit_length() for value in expected.values), limit)
                with numeric_budget(limit):
                    self.assertIsNone(plan._next.try_full(values, horizon))
                    with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                        plan.run(values, horizon)
                    for stop in range(width):
                        with self.subTest(stop=stop):
                            want = literal(rows, values, horizon, stop).first_zero
                            date = plan._next.run_bounded(values, horizon, stop)
                            if want is None:
                                self.assertIn(date.status, ('UP_TO', 'NEVER'))
                            else:
                                self.assertEqual((date.status, date.steps), ('FOUND', want))
                    if pid in (COMPOSED_CASES[2][0], COMPOSED_CASES[3][0]):
                        result = plan._next.try_full(values, 64)
                        self.assertEqual(result.values, literal(rows, values, 64).values)

    def test_composed_growing_advance_honors_an_internal_cap(self):
        pid, stage, values = COMPOSED_CASES[0]
        rows, width = program(pid)
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(stage), 3)
        expected = literal(rows, values, 257).values
        self.assertEqual(plan._next.try_full(values, 257).values, expected)
        cap = max(value.bit_length() for value in values)
        with patch('l0_linear.CONSOLE_BITS', cap):
            self.assertIsNone(plan._next.try_full(values, 257))
            self.assertEqual(plan.run(values, 257).values, expected)

    def test_composed_readers_separate_huge_dates_and_state(self):
        horizon = 1 << 1024
        pid, stage, values = COMPOSED_CASES[0]
        rows, width = program(pid)
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(stage), 3)
        expected = affine_suffix(rows, values, horizon)
        self.assertEqual(plan.run(values, horizon).values, expected)

        pid, stage, values = COMPOSED_CASES[2]
        rows, width = program(pid)
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(stage), 3)
        self.assertIsNone(plan._next.try_full(values, horizon))
        self.assertEqual(plan.first_zero_global(values, 0).status, 'NEVER')
        date = plan.run_bounded(values, horizon, 0)
        self.assertEqual((date.status, date.steps), ('UP_TO', horizon))

    def test_failed_state_probe_prefers_the_calendar_and_keeps_fallback(self):
        probe, calendar = GenericPlan._probe_phase, GenericPlan._next_run
        order = []

        def record_probe(self, *args, **kwargs):
            result = probe(self, *args, **kwargs)
            order.append(('probe', result.complete))
            return result

        def record_calendar(self, *args, **kwargs):
            result = calendar(self, *args, **kwargs)
            order.append(('calendar', result is not None))
            return result

        pid, stage, values = COMPOSED_CASES[0]
        rows, width = program(pid)
        horizon = 1 << 1024
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(stage), 3)
        expected = affine_suffix(rows, values, horizon)

        with patch.object(GenericPlan, '_probe_phase', record_probe), patch.object(
                GenericPlan, '_next_run', record_calendar):
            self.assertEqual(plan.run(values, horizon).values, expected)
            self.assertEqual(order, [('probe', False), ('calendar', True)])
            order.clear()
            self.assertEqual(plan.run(values, horizon).values, expected)
            self.assertEqual(order, [('calendar', True)])

            rows, width = program(18446744073676221285)
            values, horizon = (1,)*width, 1 << 14
            plan = GenericPlan(rows, width, limits=Limits(work=14))
            self.assertEqual(plan.prepare_next(2, 1), 3)
            order.clear()
            self.assertEqual(plan.run(values, horizon).values, literal(rows, values, horizon).values)
            self.assertEqual(order, [('probe', False), ('calendar', False)])
            order.clear()
            result = plan.run(values, horizon, 0)
            self.assertEqual((result.steps, result.first_zero, result.values),
                             (1, 1, literal(rows, values, 1).values))
            self.assertEqual(order, [('calendar', False), ('probe', True)])

    def test_huge_horizon_crossing(self):
        plan = GenericPlan(CROSSING, 4)
        self.assertEqual(plan.prepare_next(), 3)
        self.assertEqual(plan.next_stage, 1)
        horizon = 1 << 4096
        self.assertEqual(plan.run(CROSSING_VALUES, horizon).values, CROSSING_RESULT)
        self.assertEqual(plan.run_bounded(CROSSING_VALUES, 7999, 1).status, 'UP_TO')
        self.assertEqual(plan.first_zero_global(CROSSING_VALUES, 1).steps, 8000)
        self.assertEqual(plan.first_zero_global(CROSSING_VALUES, 0).status, 'NEVER')

    def test_two_root_exit_and_huge_fixed_suffix(self):
        plan = GenericPlan(FIBONACCI, 5)
        self.assertEqual(plan.prepare_next(3), 3)
        turns, horizon = 5000, 1 << 4096
        values, expected = fibonacci_example(turns)
        self.assertEqual(plan.run(values, horizon).values, expected)
        self.assertEqual(plan.run_bounded(values, turns-1, 2).status, 'UP_TO')
        self.assertEqual(plan.first_zero_global(values, 2).steps, turns)
        self.assertEqual(plan.first_zero_global(values, 0).status, 'NEVER')

    def test_atomic_validation_and_old_snapshot_merge(self):
        rows, width = program(CASES[2][0])
        cold = GenericPlan(rows, width).export()
        plan = GenericPlan(rows, width, ledger=Ledger())
        self.assertEqual(plan.prepare_next(2), 1)
        saved = plan.export()
        self.assertEqual((saved[0], saved[-1]), (7, (2, plan.next_depth, 1)))
        merged = merge_snapshots(cold, saved, program=rows, width=width)
        self.assertEqual(merged, merge_snapshots(saved, cold, program=rows, width=width))
        self.assertEqual(GenericPlan.restore(rows, width, merged, ledger=Ledger()).export()[-1], saved[-1])
        ledger = Ledger()
        fresh = GenericPlan(rows, width, ledger=ledger)
        for recipe in ((0, 1, 1), (2, 3, 1), (2, plan.next_depth, 2)):
            with self.assertRaises(ValueError):
                fresh.load((*saved[:-1], recipe))
            self.assertEqual((ledger.nodes, ledger.bytes, fresh.export()), (0, 0, cold))
        fresh.load(saved)
        self.assertEqual(fresh.export(), saved)
        self.assertEqual(GenericPlan(rows, width, ledger=Ledger(0, 0)).prepare_next(2), 0)


class NextCalendarNative(unittest.TestCase):
    def test_short_date_readers_use_one_packed_chunk(self):
        for stage, pid in enumerate(SHORT_DATE_READERS, 4):
            with self.subTest(stage=stage):
                rows, width = program(pid)
                values = tuple(3*v+1 for v in range(width))
                admitted, before, state, after = native_session(rows, width, (
                    'N 0 0', 'S', request(64, None, 0, values), 'S'))
                self.assertEqual((admitted['stage'], admitted['kind']), (stage, 3))
                self.assertEqual(state, (1, 64, *literal(rows, values, 64).values))
                self.assertEqual(after['literal_passes']-before['literal_passes'], 64)
                self.assertEqual(after['ledger_bytes'], before['ledger_bytes'])
    def test_short_mixed_state_uses_one_chunk_without_cooking(self):
        pid, stage, values = COMPOSED_CASES[3]
        rows, width = program(pid)
        horizon = 128
        expected = literal(rows, values, horizon)
        admitted, before, state, after = native_session(rows, width, (
            f'N {stage} 2', 'S', request(horizon, None, 0, values), 'S'))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(state, (1, horizon, *expected.values))
        self.assertEqual(after['literal_passes']-before['literal_passes'], horizon)
        self.assertEqual((after['ledger_nodes'], after['ledger_bytes'], after['jumped_passes']),
                         (before['ledger_nodes'], before['ledger_bytes'], before['jumped_passes']))

    def test_algebra_admission_skips_impossible_quadratic_work(self):
        cases = ((18446744073683985655, 1), (18446744073687185283, 2), (18446744073691384341, 2))
        for pid, depth in cases:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                values = tuple(range(1, width+1))
                horizon, stop = 257, rows[0][0][0]
                expected = literal(rows, values, horizon, stop)
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_next(), 3)
                self.assertEqual(plan.export()[-1], (3, depth, 3))
                admitted, state, date = native_session(rows, width, (
                    'N 0 0', request(horizon, stop, 0, values), request(horizon, stop, 1, values)))
                self.assertEqual((admitted['stage'], admitted['depth'], admitted['kind']), (3, depth, 3))
                self.assertEqual(state[1:], (expected.steps, *expected.values))
                self.assertEqual(date[0] == 0, expected.first_zero is not None)
                if expected.first_zero is not None:
                    self.assertEqual(date[1], expected.first_zero)
                reopened, snapshot = native_wire(rows, values, horizon, stop, plan.export())
                self.assertEqual(reopened, state)
                self.assertEqual(GenericPlan.restore(rows, width, snapshot, ledger=Ledger()).export()[-1], (3, depth, 3))

    def test_native_automatic_snapshot_rechecks_its_own_recipe(self):
        for pid, stage, kind in (CASES[0], CASES[2], CASES[4], CASES[6]):
            with self.subTest(stage=stage):
                rows, width = program(pid)
                admitted, restored = native_session(rows, width, ('N 0 0', 'V'))
                self.assertEqual((admitted['stage'], admitted['kind']), (stage, kind))
                self.assertEqual((restored['stage'], restored['depth']), (stage, admitted['depth']))

        # The two-policy graph is already flat and the cubic reader admits it.
        # Keeping its label prevents automatic cooking from trying depth 3
        # when explicit restoration of a depth-3 plan would reject it.
        rows, width = program(18446744073676170543)
        automatic, restored = native_session(rows, width, ('N 0 0', 'V'))
        self.assertEqual((automatic['kind'], restored['stage'], restored['depth']), (3, 6, 2))
        forced, = native_session(rows, width, ('N 4 3',))
        self.assertEqual(forced['kind'], 0)

    def test_native_rechecks_snapshot_kind(self):
        rows, width = program(CASES[2][0])
        plan = GenericPlan(rows, width, ledger=Ledger())
        self.assertEqual(plan.prepare_next(2), 1)
        saved = plan.export()
        forged = (*saved[:-1], (2, plan.next_depth, 2))
        with self.assertRaisesRegex(AssertionError, 'next calendar failed'):
            native_wire(rows, (1,)*width, 257, None, forged)

    def test_native_and_wire(self):
        for pid, stage, kind in ALL_CASES:
            with self.subTest(pid=pid, stage=stage):
                rows, width = program(pid)
                values = COMPOSED_VALUES.get(pid, tuple(range(1, width+1)))
                queries = [(horizon, stop) for horizon in (65, 257) for stop in (None, *range(width))]
                replies = native_session(rows, width, [f'N {stage} 0',
                    *(request(horizon, stop, 0, values) for horizon, stop in queries),
                    *(request(0, stop, 2, values) for stop in range(width))], timeout=45)
                self.assertEqual((replies[0]['stage'], replies[0]['kind']), (stage, kind))
                for (horizon, stop), got in zip(queries, replies[1:]):
                    want = literal(rows, values, horizon, stop)
                    self.assertEqual(got[1:], (want.steps, *want.values))
                    self.assertEqual(got[0] == 0, want.first_zero is not None)
                for stop, got in enumerate(replies[1+len(queries):]):
                    want = literal(rows, values, 257, stop)
                    self.assertNotEqual(got[0], 3)
                    if want.first_zero is not None:
                        self.assertEqual(got, (0, want.first_zero))
                    elif got[0] == 0:
                        self.assertGreater(got[1], 257)
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_next(stage), kind)
                got, returned = native_wire(rows, values, 257, None, plan.export())
                want = literal(rows, values, 257)
                self.assertEqual(got[1:], (want.steps, *want.values))
                self.assertEqual((returned[0], returned[-1]), (7, (stage, replies[0]['depth'], kind)))
                restored = GenericPlan.restore(rows, width, returned, ledger=Ledger())
                self.assertEqual(restored.export()[-1], returned[-1])
                self.assertEqual(restored.run(values, 257).values, want.values)

    def test_native_composed_readers_separate_huge_dates_and_state(self):
        horizon = 1 << 1024
        pid, stage, values = COMPOSED_CASES[0]
        rows, width = program(pid)
        admitted, state = native_session(rows, width, (f'N {stage} 3', request(horizon, None, 0, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(state, (1, horizon, *affine_suffix(rows, values, horizon)))

        pid, stage, values = COMPOSED_CASES[2]
        rows, width = program(pid)
        admitted, bounded, global_date = native_session(rows, width, (
            f'N {stage} 3', request(horizon, 0, 1, values), request(0, 0, 2, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(bounded, (1, horizon))
        self.assertEqual(global_date[0], 2)

    def test_history_terminal_geometric_preserves_never(self):
        rows, width = program(18446744073676009549)
        big = 1 << 65
        values = (big, 2, 7, 1, big, big, 1000, big, 0, big)
        stops = (0, 1, 2)
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(4, 3), 3)
        admitted, *dates = native_session(rows, width, ('N 4 3',
            *(request(65, stop, 1, values) for stop in stops)))
        self.assertEqual((admitted['stage'], admitted['depth'], admitted['kind']), (4, 3, 3))
        for stop, native in zip(stops, dates, strict=True):
            answer = plan.run_bounded(values, 65, stop)
            self.assertEqual((answer.status, answer.steps), ('NEVER', 2))
            self.assertEqual(native, (2, 2))

    def test_native_huge_horizon_crossing(self):
        horizon = 1 << 4096
        replies = native_session(CROSSING, 4, ('N 0 0',
            request(horizon, None, 0, CROSSING_VALUES), request(7999, 1, 1, CROSSING_VALUES),
            request(0, 1, 2, CROSSING_VALUES), request(0, 0, 2, CROSSING_VALUES)))
        self.assertEqual(replies[0]['stage'], 1)
        self.assertEqual(replies[1], (1, horizon, *CROSSING_RESULT))
        self.assertEqual(replies[2:4], [(1, 7999), (0, 8000)])
        self.assertEqual(replies[4][0], 2)

    def test_native_two_root_exit(self):
        turns, horizon = 5000, 1 << 4096
        values, expected = fibonacci_example(turns)
        replies = native_session(FIBONACCI, 5, ('N 3 0', request(horizon, None, 0, values),
            request(turns-1, 2, 1, values), request(0, 2, 2, values), request(0, 0, 2, values)))
        self.assertEqual(replies[0]['stage'], 3)
        self.assertEqual(replies[1], (1, horizon, *expected))
        self.assertEqual(replies[2:4], [(1, turns-1), (0, turns)])
        self.assertEqual(replies[4][0], 2)

    def test_sqlite_shared_word_roundtrip(self):
        from test_d0_sqlite import Native

        fixtures = (CASES[0], CASES[2], CASES[4], *ALL_CASES[6:])
        with tempfile.TemporaryDirectory() as temporary:
            db = Path(temporary)/'next.sqlite3'
            pool = Pool()
            for pid, stage, kind in fixtures:
                rows, _ = program(pid)
                word = next(part.word for part in pool.analyze(pid, L0).parts if part.word.program == rows)
                self.assertIs(word.generic(), word.generic())
                self.assertEqual(word.generic().prepare_next(stage), kind)
            pool.save(db)
            with Native() as native:
                native.request('load '+str(db))
                for pid, _, _ in fixtures:
                    rows, width = program(pid)
                    values = COMPOSED_VALUES.get(pid, tuple(range(1, width+1)))
                    meta = native.request(f'analyze {pid} 0 - - -')
                    got = native.request(f"applyl0 {meta['id']} 257 {width} "+' '.join(map(str, values)))
                    self.assertEqual(tuple(got['values']), literal(rows, values, 257).values)
                    if pid in COMPOSED_VALUES:
                        consumed = sorted({v for sources, _, _ in rows for v in sources if values[v]})
                        dates = tuple((v, literal(rows, values, 257, v).first_zero) for v in consumed)
                        stop, expected = next(((v, date) for v, date in dates if date is not None), dates[0])
                        answer = native.request(f"firstzeroglobal {meta['id']} {stop} {width} "+' '.join(map(str, values)))
                        self.assertEqual(answer['status'], 'NEVER' if expected is None else 'FOUND')
                        if expected is not None:
                            self.assertEqual(answer['steps'], expected)
                native.request('save '+str(db))
            restored = Pool(db)
            for pid, stage, kind in fixtures:
                rows, _ = program(pid)
                plan = next(part.word.generic() for part in restored.analyze(pid, L0).parts
                            if part.word.program == rows)
                self.assertEqual((plan.export()[0], plan.next_stage, plan.prepare_next()), (7, stage, kind))
                if pid in COMPOSED_VALUES:
                    values = COMPOSED_VALUES[pid]
                    for stop in range(len(values)):
                        want = literal(rows, values, 257, stop)
                        got = plan.run(values, 257, stop)
                        self.assertEqual((got.values, got.steps, got.first_zero),
                                         (want.values, want.steps, want.first_zero))


if __name__ == '__main__':
    unittest.main()
