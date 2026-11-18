"""Restore and admission boundaries for the original-PC L0 caches."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from d0_journal import Journal
from d0_small_power import CONSOLE_BITS, numeric_budget
from l0_bounds import Certificate
from l0_clocks import Clock
from l0_generic import GenericPlan, Result, _replay_live, _replay_slice
from l0_words import Ledger, Limits, _RejectedClocks, _pack_proofs
from test_l0_four import QUADRATIC, program
from test_l0_linear import FLAT
from test_l0_next import COMPOSED_CASES


ROWS = (((0, 1), (), (2,)), ((2,), (), (0,)))


class ReplayBudgetTests(unittest.TestCase):
    def test_slice_uses_the_request_quota_below_and_above_the_default(self):
        rows = (((1,), (), (2, 3)), ((2,), (), (1,)), ((3,), (), (1,)))
        initial = (1, 1, 0, 0)
        sliced = ((0,), (1, 2, 3), ())
        with numeric_budget(32):
            self.assertIsNone(_replay_slice(rows, initial, 1, 100, Limits(), sliced))
        with numeric_budget(CONSOLE_BITS + 16):
            self.assertEqual(_replay_slice(rows, initial, 1, CONSOLE_BITS+1, Limits(), sliced),
                             [1, 1 << (CONSOLE_BITS+1), 0, 0])

    def test_intermediate_replay_observes_the_quota_with_or_without_a_clock(self):
        growth = ((2, 0, 0), (0, 1, 0), (0, 0, 1))
        copy = ((0, 0, 0), (1, 0, 0), (0, 0, 1))
        clock = Clock(0, 1, 2, ((1, 0, 0),), ((1, 0, 0),))
        for outputs in ((), (clock,)):
            with self.subTest(clock=bool(outputs)), numeric_budget(32):
                with patch('l0_clocks.scalar_power', side_effect=AssertionError('unchecked clock power')):
                    recipes = ((growth, 1 << 96, outputs), (copy, 1, ()))
                    self.assertIsNone(_replay_live((1, 0), (0, None), recipes, 1))
            with self.subTest(clock=bool(outputs)), numeric_budget(CONSOLE_BITS+16):
                recipes = ((growth, CONSOLE_BITS+1, outputs), (copy, 1, ()))
                self.assertEqual(_replay_live((1, 0), (0, None), recipes, 1),
                                 (0, 1 << (CONSOLE_BITS+1)))


class RejectedClockAccountingTests(unittest.TestCase):
    def test_l0_02_fifo_charge_does_not_release_borrowed_matrix(self):
        rejected = _RejectedClocks(8 << 20)
        wide = ((1 << 84000,),)
        key = wide, (1,), 0
        journal = Journal(False)
        for i in range(32):
            fresh = key if not i else (((i,),), (1,), i)
            journal.generic(None, rejected.remember(fresh), persisted=False)
        before, logical = rejected.retained_bytes, rejected.bytes
        added = rejected.remember((((43,),), (1,), 43))
        journal.generic(None, added, persisted=False)
        self.assertNotIn(key, rejected.entries)
        self.assertLess(rejected.bytes, logical-10000)
        self.assertEqual(wide[0][0].bit_length(), 84001)
        self.assertEqual(journal.retained, rejected.retained_bytes)
        self.assertEqual(added, rejected.retained_bytes-before)
        self.assertGreater(added, -1000)

    def test_l0_02_eviction_can_release_an_owned_reader(self):
        rejected = _RejectedClocks(8 << 20)
        wide = (0,)*16
        rejected.remember(((wide,)*16, wide, 0), owns_row=True)
        for i in range(1, 32):
            rejected.remember((((i,),), (1,), i), owns_row=True)
        before = rejected.retained_bytes
        freed = rejected.remember((((43,),), (1,), 43), owns_row=True)
        self.assertEqual(rejected.retained_bytes-before, freed)
        self.assertLess(freed, 0)

    def test_l0_02_historical_budget_miss_remains_profile_specific(self):
        matrix, reader = ((2,),), (1,)
        old = (matrix, reader, 8)
        proof = 0, 1, 2, ((1,),), ((1,),)
        new = (matrix, reader, 64)
        records = {old: (), new: proof}
        ledger = Ledger()
        snapshot = _pack_proofs(ledger.max_nodes, ledger.max_bytes, records)
        ledger.restore_snapshot(snapshot)
        self.assertIsNone(ledger.proofs[old])
        self.assertIsNotNone(ledger.proofs[new])
        self.assertEqual(ledger.snapshot(), snapshot)
        self.assertFalse(ledger.rejected_clocks.entries)


class ClockRestoreProfileTests(unittest.TestCase):
    def test_l0_03_rejects_oversized_wire_rows_before_reconstruction(self):
        factor = 1 << (1 << 20)
        reader = (1,)
        key = ((factor,),), reader, 20
        encoded = 0, 1, factor, (reader,), ((factor-1,),)
        for version in (1, 2):
            with self.subTest(version=version):
                ledger = Ledger()
                record = ((1, ledger.max_nodes, ledger.max_bytes, ((*key, encoded),))
                          if version == 1 else _pack_proofs(ledger.max_nodes, ledger.max_bytes, {key: encoded}))
                with self.assertRaisesRegex(ValueError, 'proof row exceeds bit profile'):
                    ledger.restore_snapshot(record)
                self.assertEqual((ledger.nodes, ledger.bytes, ledger.proofs), (0, 0, {}))

    def test_l0_03_rejects_matrix_wider_than_native_proof_profile(self):
        reader = (0,)*17
        key = (reader,)*17, reader, 20
        encoded = 0, 1, 0, (reader,), (reader,)
        ledger = Ledger()
        for snapshot in ((1, ledger.max_nodes, ledger.max_bytes, ((*key, encoded),)),
                         _pack_proofs(ledger.max_nodes, ledger.max_bytes, {key: encoded})):
            with self.assertRaisesRegex(ValueError, 'invalid shared L0 (clock row|clock matrix|matrix references)'):
                ledger.restore_snapshot(snapshot)
        self.assertEqual((ledger.nodes, ledger.bytes, ledger.proofs), (0, 0, {}))


class LedgerStageTests(unittest.TestCase):
    def test_l0_05_mount_preserves_private_staged_dates_and_rejections(self):
        base = Ledger.validate_base(32, 16384, None)
        left, right = Ledger.from_base(base), Ledger.from_base(base)
        first = ((1,),), (1,), 100
        second = ((2,),), (1,), 100
        self.assertTrue(left.reserve_date(300))
        left.rejected_clocks.remember(first)
        staged = left.stage()
        self.assertIs(staged.base, base)
        self.assertEqual(staged.date_cache_bytes, 300)
        self.assertIn(first, staged.rejected_clocks.entries)
        self.assertTrue(staged.reserve_date(500))
        added = staged.rejected_clocks.remember(second)
        self.assertEqual(left.date_cache_bytes, 300)
        self.assertNotIn(second, left.rejected_clocks.entries)
        self.assertEqual(left.commit_stage(staged), 500+added)
        self.assertEqual(left.date_cache_bytes, 800)
        self.assertIn(second, left.rejected_clocks.entries)
        self.assertEqual(right.date_cache_bytes, 0)
        self.assertFalse(right.rejected_clocks.entries)
        self.assertEqual(left.snapshot(), right.snapshot())
        self.assertFalse(left.reserve_date(left.max_bytes))

    def test_l0_05_restore_preserves_charged_emission_reader(self):
        ledger = Ledger()
        plan = GenericPlan((((0,), (), (1,)),), 2, ledger=ledger)
        snapshot = plan.export()
        plan._after_emission((0, 5), 128, 1)
        cached, charge = plan._emission_date, ledger.date_cache_bytes
        self.assertIsNotNone(cached)
        self.assertGreater(charge, 0)
        plan.load(snapshot)
        self.assertIs(plan._emission_date, cached)
        self.assertEqual(ledger.date_cache_bytes, charge)


class PreparationBudgetTests(unittest.TestCase):
    def test_l0_12_owned_preparations_respect_standalone_limits(self):
        new_rows, new_width = program(COMPOSED_CASES[0][0])
        quadratic, quadratic_width = program(QUADRATIC[0])
        fixtures = ((ROWS, 3, 'prepare_flat', ()), (FLAT, 9, 'prepare_linear', ()),
                    (quadratic, quadratic_width, 'prepare_extended', (1, 2)),
                    (new_rows, new_width, 'prepare_next', (4, 3)),
                    (ROWS, 3, 'prepare_phase', (1,)))
        for rows, width, method, args in fixtures:
            with self.subTest(method=method):
                self.assertTrue(getattr(GenericPlan(rows, width), method)(*args))
                self.assertFalse(getattr(GenericPlan(rows, width, limits=Limits(bytes=64)), method)(*args))
                if method != 'prepare_phase':
                    self.assertFalse(getattr(GenericPlan(rows, width, limits=Limits(nodes=1)), method)(*args))


class PrefixAccountingTests(unittest.TestCase):
    def check_guard_handoff(self, *, abstract, exterior=0):
        calls = []
        horizon = 1 << 16
        initial = (1, 100, 0, exterior)
        cert = Certificate('TOTAL_FLOW', (1, 1, 1, 0), 'test') if abstract else None
        plan = GenericPlan(ROWS, 4, limits=Limits(nodes=0, bytes=0))
        if abstract:
            plan._calendar = SimpleNamespace(hits=0, proof_calls=0, declined=0)

        def guard(plan, values, remaining, stop, dates, *, cook=False):
            if not cook:
                return None
            calls.append((values, remaining))
            date = values[stop]
            return Result((1, 0, 0, exterior), date, date, 'FOUND', {'jumped_passes': date})

        def calendar(plan, abstract, threshold, stop, remaining, stats, preferred):
            plan._calendar.hits += 1
            plan._calendar.proof_calls += 2
            plan._calendar.declined += 3
            stats['calendar_lookaheads'] += 1
            return None

        with (patch.object(GenericPlan, 'dynamic', False),
              patch.object(GenericPlan, 'certificate', return_value=cert),
              patch.object(GenericPlan, '_accelerator_pending', return_value=False),
              patch.object(GenericPlan, '_guard_run', guard),
              patch.object(GenericPlan, '_calendar_candidate', calendar)):
            answer = plan.run(initial, horizon, stop=1)
        self.assertEqual((answer.status, answer.steps, answer.first_zero, answer.values),
                         ('FOUND', 100, 100, (1, 0, 0, exterior)))
        if exterior:
            self.assertEqual(calls, [(initial, horizon)])
            self.assertEqual(answer.stats['probe_literal_passes'], 32)
            self.assertEqual((plan.literal_passes, plan.jumped_passes), (0, 100))
        else:
            self.assertEqual(calls, [((1, 68, 0, 0), horizon-32)])
            self.assertEqual((plan.literal_passes, plan.jumped_passes), (32, 68))
        self.assertEqual(plan.literal_passes+plan.jumped_passes, 100)
        if abstract:
            self.assertEqual(tuple(answer.stats[key] for key in ('hits', 'proofs', 'declined', 'calendar_lookaheads')),
                             (2, 4, 6, 2))

    def test_l0_13_literal_handoff_counts_and_reuses_exact_prefix(self):
        self.check_guard_handoff(abstract=False)

    def test_l0_13_abstract_handoff_preserves_calendar_and_separates_probes(self):
        self.check_guard_handoff(abstract=True)
        self.check_guard_handoff(abstract=True, exterior=1 << 200)


if __name__ == '__main__':
    unittest.main()
