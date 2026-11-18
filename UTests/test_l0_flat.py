"""Closed flat executor: all guards, all STOP phases and exact reconstruction."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import product
import random
import unittest
from unittest.mock import patch

from l0_flat import FlatPlan, FlatUnavailable
from test_l0_total_regression import cases, literal, random_cases


class FlatExecutorTests(unittest.TestCase):
    def assert_case(self, plan, rows, values, horizon, stop):
        expected = literal(rows, values, horizon, stop)
        got = plan.run(values, horizon, stop)
        self.assertEqual((got.values, got.steps, got.first_zero),
                         (expected.values, expected.steps, expected.first_zero),
                         (rows, values, horizon, stop))
        if stop is not None:
            bounded = plan.run_bounded(values, horizon, stop)
            if expected.status == 'FOUND':
                self.assertEqual((bounded.status, bounded.steps), ('FOUND', expected.steps))
            else:
                self.assertIn(bounded.status, ('UP_TO', 'NEVER'))

    def test_directed_cases_and_every_stop_variable(self):
        admitted = 0
        for case in cases():
            try:
                plan = FlatPlan(case.rows, len(case.values))
            except FlatUnavailable:
                continue
            admitted += 1
            for horizon in (0, 1, 2, 17, 129):
                for stop in (None, *range(len(case.values))):
                    self.assert_case(plan, case.rows, case.values, horizon, stop)
        self.assertGreater(admitted, 5)

    def test_all_small_inputs_shared_plan_and_same_masks(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = FlatPlan(rows, 3)
        for values in product(range(5), repeat=3):
            for stop in (None, 0, 1, 2):
                self.assert_case(plan, rows, values, 37, stop)

    def test_random_words_all_requested_stops(self):
        admitted = 0
        for case in random_cases(202610212329, 1000):
            try:
                plan = FlatPlan(case.rows, len(case.values))
            except FlatUnavailable:
                continue
            admitted += 1
            self.assert_case(plan, case.rows, case.values, case.horizon, case.stop)
            self.assert_case(plan, case.rows, tuple((i+1)*v for i, v in enumerate(case.values)),
                             129, len(case.values)-1)
        self.assertGreater(admitted, 100)

    def test_dead_exponential_observer_is_never_materialized(self):
        # x doubles until the final critical pass and is then erased. A
        # 4097-bit number of passes cannot be traversed or materialized.
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)),
                ((4,), (), (3,)), ((5,), (), (3,)),
                ((3,), (1,), ()), ((2,), (), (1,)))
        count = (1 << 4096)+31337
        plan = FlatPlan(rows, 6)
        values = (count, 1, 0, 1, 0, 0)
        zero = plan.run_bounded(values, count+3, 3)
        self.assertEqual((zero.status, zero.steps), ('FOUND', count+1))
        result = plan.run(values, count+3, 3)
        self.assertEqual(result.values, (0, 1, 0, 0, 0, 0))
        self.assertEqual(result.steps, count+1)
        self.assertLess(result.stats.get('literal_passes', 0), 100)

    def test_literal_probe_does_not_touch_a_huge_dead_exterior_value(self):
        rows = (((0, 1), (), (2,)), ((3,), (), (4, 5)),
                ((4,), (), (3,)), ((5,), (), (3,)),
                ((3,), (1,), ()), ((2,), (), (1,)))
        count = (1 << 32)+13
        plan = FlatPlan(rows, 6)
        def forbidden(*args, **kwargs):
            raise AssertionError('numeric probe touched a large exterior observer')
        with patch('l0_generic.one_pass', forbidden):
            values = (count, 1, 0, 1 << 20000, 0, 0)
            zero = plan.run_bounded(values, count+3, 3)
            self.assertEqual((zero.status, zero.steps), ('FOUND', count+1))
            result = plan.run(values, count+3, 3)
            self.assertEqual((result.values, result.steps), ((0, 1, 0, 0, 0, 0), count+1))

    def test_query_horizon_does_not_become_never_under_rate_budget(self):
        from l0_bounds import Certificate
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)),
                ((3,), (), (5,)), ((4,), (), (3,)), ((5,), (), (4,)))
        cert = Certificate('TOTAL_FLOW', (1, 1, 2, 0, 0, 0), 'rate')
        # The zero-weight pair rotates, with BIG sources. Repeating their
        # horizon-scoped flags is not an exact numeric-core cycle proof.
        plan = FlatPlan(rows, 6, certificate=cert)
        for horizon in (1, 17, 129):
            # This arithmetic lies outside the direct exact-value window.
            result = plan.run_bounded((1, 1, 0, 2 << 70000, 3 << 70000, 0), horizon, 0)
            self.assertEqual(result.status, 'UP_TO')

    def test_exact_numeric_fixed_point_is_an_independent_unbounded_proof(self):
        from l0_bounds import Certificate
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)))
        plan = FlatPlan(rows, 3, certificate=Certificate('TOTAL_FLOW', (1, 1, 2), 'rate'))
        result = plan.run_bounded((1, 1, 0), 129, 0)
        self.assertEqual((result.status, result.certificate), ('NEVER', 'exact-fixed-point'))

    def test_direct_stop_reuses_the_already_proved_phase(self):
        import l0_flat

        rows = (((3,), (), ()), ((0, 2), (1,), (3,)),
                ((1, 2), (3,), (0,)), ((3,), (), (1,)))
        plan = FlatPlan(rows, 4)
        for fuel, date, reads in ((500, 100, 4), (505, 101, 2), (506, 102, 3)):
            values = (2, 3, fuel, 0)
            expected = literal(rows, values, 4096, 2)
            with self.subTest(fuel=fuel), patch('l0_flat.scalar_zero', wraps=l0_flat.scalar_zero) as reader:
                result = plan.run_bounded(values, 4096, 2)
                self.assertEqual((result.status, result.steps), ('FOUND', date))
                self.assertEqual(result.stats['literal_passes']+result.stats['jumped_passes'], date)
                self.assertEqual(reader.call_count, reads)
            state = plan.run(values, 4096, 2)
            self.assertEqual((state.values, state.steps, state.first_zero),
                             (expected.values, date, date))

    def test_scoped_budget_exact_source_cycle_proves_never(self):
        from l0_bounds import Certificate
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)),
                ((3,), (), (5, 6)), ((4,), (), (3,)), ((5,), (), (4,)))
        # The two sources rotate and keep adding to a pure observer. The
        # observer is BIG, but every source is exact, so a repeated source
        # state proves the unbounded cycle despite the weaker rate budget.
        certificate = Certificate('TOTAL_FLOW', (1, 1, 2, 1, 1, 1, 0), 'rate')
        plan = FlatPlan(rows, 7, certificate=certificate)
        values = (1, 1, 0, 2, 3, 0, 1 << 20000)
        for horizon in (129, (1 << 4096)+101):
            result = plan.run_bounded(values, horizon, 0)
            self.assertEqual((result.status, result.certificate), ('NEVER', 'closed-flat-calendar'))
        result = plan.run(values, 129, 0)
        self.assertEqual(result.status, 'NEVER')
        self.assertEqual(result.values, literal(rows, values, 129, 0).values)

    def test_snapshot_rebuilds_before_hot_queries(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = FlatPlan(rows, 3)
        plan.run((1, 1000, 0), 129, 1)
        copy = FlatPlan.restore(rows, 3, plan.export())
        self.assertEqual(copy.describe(), plan.describe())
        self.assert_case(copy, rows, (1, 1000, 0), 129, 1)

    def test_loaded_hot_queries_do_not_recertify_original_clocks(self):
        # A one-pass delayed pulse requires a nilpotent warm-up. A T=1
        # recovery must use the cached short modular recipe, not retry clocks.
        rows = (((1, 2), (), (3,)), ((0,), (), (1,)))
        plan = FlatPlan(rows, 4)
        for horizon in (1, 7, 129):
            plan.run((1, 0, 1000, 0), horizon, 2)
        copy = FlatPlan.restore(rows, 4, plan.export())
        def forbidden(*args, **kwargs):
            raise AssertionError('a loaded clock was recertified in a query')
        with patch('l0_flat.certify', forbidden), patch('l0_calendar.infer_clock', forbidden):
            for scale in range(1, 17):
                for horizon in (1, 7, 129):
                    self.assert_case(copy, rows, (scale, 0, scale*1000, 0), horizon, 2)

    def test_wide_full_matrix_declines_before_any_dense_construction(self):
        def forbidden(*args, **kwargs):
            raise AssertionError('wide preflight must run before matrix cooking')
        with patch('l0_flat.classify_control', forbidden), patch('l0_flat.compile_policies', forbidden):
            for width in (257, 65537):
                with self.assertRaises(FlatUnavailable):
                    FlatPlan((((width-1,), (), (0,)),), width)

    def test_runtime_discards_diagnostic_control_graph_after_certification(self):
        from l0_classify import classify_control
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        report = classify_control(rows, 3)
        plan = FlatPlan(rows, 3, control=report)
        self.assertEqual(tuple(region.decisions for region in plan.control.regions),
                         tuple(region.decisions for region in report.regions))
        self.assertFalse(hasattr(plan.control, 'adjacency'))
        self.assertFalse(hasattr(plan.control, 'recipes'))
        self.assertFalse(hasattr(plan.control.regions[0], 'matrix'))
        self.assertTrue(report.regions[0].matrix)
        self.assertTrue(report.all_clocks)
        self.assert_case(plan, rows, (1, 1000, 0), 129, 1)
        copy = FlatPlan.restore(rows, 3, plan.export())
        self.assert_case(copy, rows, (1, 1000, 0), 129, 1)

    def test_natural_inputs_match_generic_boolean_contract(self):
        import numpy as np
        plan = FlatPlan((((0,), (), (1,)),), 2)
        for run in (plan.run, plan.run_bounded):
            for boolean in (True, False, np.bool_(True), np.bool_(False)):
                for label, args in (('value', ((boolean, 0), 1, 0)),
                                    ('horizon', ((1, 0), boolean, 0)),
                                    ('termination variable', ((1, 0), 1, boolean))):
                    with self.subTest(method=run.__name__, label=label, boolean=repr(boolean)):
                        with self.assertRaisesRegex(ValueError, label + ' must be a natural integer'):
                            run(*args)
        args = ((np.uint64(7), np.uint64(0)), np.uint64(1), np.uint32(0))
        result = plan.run(*args)
        self.assertEqual((result.values, result.first_zero), ((0, 7), 1))
        zero = plan.run_bounded(*args)
        self.assertEqual((zero.status, zero.steps), ('FOUND', 1))

    def test_compact_predicates_choose_exact_original_policies(self):
        from l0_words import compile_leaf
        rng = random.Random(202610220501)
        compact = 0
        for case in random_cases(202610220502, 300):
            try:
                plan = FlatPlan(case.rows, len(case.values))
            except FlatUnavailable:
                continue
            for _ in range(20):
                values = tuple(None if rng.randrange(4) == 0 else rng.randrange(18)
                               for _ in plan.names)
                witness = tuple(18 if value is None else value for value in values)
                leaf = compile_leaf(plan.projected, len(plan.names), witness)
                actual = plan.control.regions[plan._find(values, 17)].decisions
                self.assertEqual(actual, leaf.decisions)
            compact += sum(type(node[0]) is int for node in plan.nodes)
        self.assertGreater(compact, 50)

    def test_zero_optional_ledger_does_not_recook_declined_output_clocks(self):
        from l0_words import Ledger
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 3)))
        ledger = Ledger(nodes=0, bytes=0)
        plan = FlatPlan(rows, 4, ledger=ledger)
        def forbidden(*args, **kwargs):
            raise AssertionError('output clock declined by ledger was recertified')
        with patch('l0_flat.certify', forbidden):
            for scale in range(1, 9):
                got = plan.run((scale, 200*scale, 0, 0), 129, 1)
                self.assertEqual((got.values, got.steps),
                                 ((scale, 71*scale, 0, 129*scale), 129))
        self.assertEqual((ledger.nodes, ledger.bytes), (0, 0))
        self.assertFalse(plan._scalar_full)
        self.assertFalse(plan._cycle_full)
        self.assertTrue(any(plan._blocked_cycle))
        snapshot = plan.export()
        copy = FlatPlan.restore(rows, 4, snapshot)
        with patch('l0_flat.certify', forbidden):
            self.assert_case(copy, rows, (3, 600, 0, 0), 129, 1)

    def test_direct_clocks_need_no_horizon_ghost_or_new_certificates(self):
        from l0_bounds import Certificate
        from l0_words import Ledger
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 3)))
        plan = FlatPlan(rows, 4, ledger=Ledger(nodes=0, bytes=0))
        def forbidden(*args, **kwargs):
            raise AssertionError('direct execution cooked a proof or a horizon ghost')
        with patch.object(Certificate, 'initial', forbidden), patch('l0_flat.certify', forbidden), \
                patch('l0_calendar.infer_clock', forbidden):
            result = plan.run((3, 1000, 0, 0), 129, 1)
            self.assertEqual((result.values, result.steps), ((3, 613, 0, 387), 129))
            self.assertEqual(result.stats.get('direct_execution'), 1)
            zero = plan.run_bounded((3, 1000, 0, 0), 400, 1)
            self.assertEqual((zero.status, zero.steps), ('FOUND', 334))
            self.assertEqual(zero.stats.get('direct_execution'), 1)
        self.assertEqual(plan._ledger.bytes, 0)

    def test_empty_core_and_unused_values_preserve_full_state(self):
        plan = FlatPlan((), 17)
        values = tuple(range(1, 18))
        result = plan.run(values, 129)
        self.assertEqual((result.values, result.steps), (values, 129))
        self.assertEqual(result.stats.get('direct_execution'), 1)
        result = plan.run(values, 129, 16)
        self.assertEqual((result.values, result.steps, result.status), (values, 129, 'NEVER'))

    def test_direct_unbounded_stop_proof_does_not_recover_expanding_outputs(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)),
                ((3,), (), (4, 5)), ((4,), (), (3,)), ((5,), (), (3,)))
        plan = FlatPlan(rows, 6)
        values = (1, 1, 0, 1, 0, 0)
        # The source component doubles while the requested STOP is positive
        # forever. Bounded answers need the proof, not its final coordinates.
        with patch('l0_flat.scalar_sum', side_effect=AssertionError('unused output recovered')):
            result = plan.run_bounded(values, 4096, 0)
        self.assertEqual((result.status, result.steps), ('NEVER', 4096))
        self.assertEqual(result.stats.get('direct_execution'), 1)
        self.assertEqual(plan.run(values, 129, 0).values, (1, 1, 0, 1 << 129, 0, 0))

    def test_bind_shares_immutable_metadata_after_unchanged_reservation(self):
        from l0_generic import _retained_size
        from l0_words import Ledger
        rows = (((0, 1), (), (2,)), ((2,), (), (0, 1)),
                ((3, 4), (), (5,)), ((5,), (), (3, 4)))
        plan = FlatPlan(rows, 6)
        snapshot = plan.export()
        before = _retained_size(plan)
        ledger = Ledger(bytes=before)
        self.assertTrue(ledger.reserve(0, before))
        plan.bind_ledger(ledger)
        self.assertEqual(ledger.bytes, before)
        self.assertEqual(plan.export(), snapshot)
        self.assertLess(_retained_size(plan, (ledger,)), before)
        seen, repeated = {}, 0
        for cycle in plan.cycles:
            for action in cycle.word.actions:
                if action in seen:
                    self.assertIs(action, seen[action])
                    repeated += 1
                seen[action] = action
            for choices in cycle.policies:
                self.assertIs(type(choices), bytes)
                self.assertTrue(all(choice in (0, 1) for choice in choices))
            for clock in cycle.outputs:
                self.assertTrue(all(type(value) is int for row in clock.bases+clock.drifts for value in row))
        self.assertGreater(repeated, 0)
        self.assert_case(plan, rows, (3, 5, 0, 7, 11, 0), 129, 1)

    def test_direct_window_retains_ghost_for_large_arithmetic(self):
        rows = (((0, 1), (), (2,)), ((2,), (), (0,)))
        plan = FlatPlan(rows, 3)
        self.assertTrue(plan._direct_selected((1, 1000, 0), 4096))
        self.assertFalse(plan._direct_selected((1, 1000, 0), 4097))
        self.assertFalse(plan._direct_selected((1, 1 << 65536, 0), 129))
        count = (1 << 4096)+101
        result = plan.run((1, count, 0), count+5, 1)
        self.assertEqual((result.values, result.steps, result.status), ((1, 0, 0), count, 'FOUND'))
        self.assertFalse(result.stats.get('direct_execution'))


if __name__ == '__main__':
    unittest.main()
