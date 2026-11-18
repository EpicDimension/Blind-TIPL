"""Measured ownership for immutable L0 calendars with mutable graph fallbacks."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from d0_binary import tree_pack
from d0_journal import Journal
from l0_generic import GenericPlan, _retained_size
from l0_words import Ledger
from test_l0_audit_budgets import ROWS
from test_l0_four import GEOMETRIC, QUADRATIC, program
from test_l0_late import PID as LATE_PID
from test_l0_linear import FLAT
from test_l0_next import COMPOSED_CASES


def walk_prepared(plan, slot, owner):
    return _retained_size(owner, (plan.program,))


class RetainedAccountingTests(unittest.TestCase):
    def fixtures(self):
        quadratic, quadratic_width = program(QUADRATIC[0])
        geometric, geometric_width = program(GEOMETRIC[0])
        next_pid, next_stage, _ = COMPOSED_CASES[0]
        next_depth = 3
        following, following_width = program(next_pid)
        late, late_width = program(LATE_PID)
        return (
            (FLAT, 9, 'prepare_linear', (), {'depth': 1}),
            (ROWS, 3, 'prepare_phase', (1,), {}),
            (quadratic, quadratic_width, 'prepare_extended', (1, 2), {}),
            (geometric, geometric_width, 'prepare_extended', (1, 3), {}),
            (following, following_width, 'prepare_next', (next_stage, next_depth), {}),
            (late, late_width, 'prepare_late', (), {}),
        )

    def assert_full_walk(self, plan):
        measured = plan.describe()
        with patch.object(GenericPlan, '_prepared_size', new=walk_prepared):
            self.assertEqual(measured, plan.describe())
        records = plan._prepared_sizes or {}
        for slot, (owner, size) in records.items():
            self.assertIs(getattr(plan, slot), owner)
            self.assertEqual(size, _retained_size(owner, (plan.program,)))
        actual_metadata = _retained_size(records, tuple(owner for owner, _ in records.values()))
        self.assertGreaterEqual(plan._prepared_accounting_bytes(), actual_metadata)
        return measured

    def test_static_owners_match_full_walk_before_and_after_queries(self):
        for rows, width, method, args, options in self.fixtures():
            with self.subTest(method=method, args=args):
                ledger = Ledger()
                plan = GenericPlan(rows, width, ledger=ledger)
                self.assertTrue(getattr(plan, method)(*args, **options))
                self.assert_full_walk(plan)
                for values in ((1,) * width, tuple(range(width))):
                    answer = plan.run(values, 17, 0)
                    self.assertEqual(len(answer.values), width)
                    self.assert_full_walk(plan)

    def test_restore_rebuilds_current_owner_accounting_and_wire(self):
        source = GenericPlan(FLAT, 9, ledger=Ledger())
        self.assertTrue(source.prepare_linear(depth=1))
        source.describe()
        snapshot = source.export()
        original = tree_pack(snapshot)
        target = GenericPlan(FLAT, 9, ledger=Ledger()).load(snapshot)
        self.assertEqual(source.describe(), target.describe())
        self.assertEqual(tree_pack(target.export()), original)
        self.assert_full_walk(target)
        self.assertIsNot(target._linear, source._linear)
        self.assertIs(target._prepared_sizes['_linear'][0], target._linear)

    def test_admission_still_measures_the_complete_calendar_at_quota(self):
        cooked = GenericPlan(FLAT, 9)
        self.assertTrue(cooked.prepare_linear(depth=1))
        size = _retained_size(cooked._linear, (cooked.program,))
        for cap, accepted in ((size - 1, False), (size, True)):
            with self.subTest(cap=cap):
                ledger = Ledger(bytes=cap)
                plan = GenericPlan(FLAT, 9, ledger=ledger)
                with patch('l0_generic._retained_size', wraps=_retained_size) as walk:
                    self.assertEqual(plan.prepare_linear(depth=1), accepted)
                self.assertTrue(any(call.args[0].__class__.__name__ == 'LinearFlatPlan'
                                    for call in walk.call_args_list))
                self.assertEqual(ledger.bytes, size if accepted else 0)
                if accepted:
                    self.assert_full_walk(plan)
                else:
                    self.assertIsNone(plan._prepared_sizes)

    def test_replaced_owner_uses_graph_measurement(self):
        plan = GenericPlan(FLAT, 9)
        self.assertTrue(plan.prepare_linear(depth=1))
        old = plan._linear
        rows, width = program(QUADRATIC[0])
        other = GenericPlan(rows, width)
        self.assertTrue(other.prepare_extended(1, 2))
        plan._linear = other._quadratic
        with patch('l0_generic._retained_size', wraps=_retained_size) as walk:
            self.assertEqual(plan._prepared_size('_linear', plan._linear),
                             _retained_size(plan._linear, (plan.program,)))
        self.assertTrue(walk.called)
        self.assertNotIn('_linear', plan._prepared_sizes)
        self.assertFalse(any(record[0] is old for record in plan._prepared_sizes.values()))

    def test_removed_owner_releases_its_accounting_record(self):
        for removed in (None, False):
            with self.subTest(removed=removed):
                plan = GenericPlan(FLAT, 9)
                self.assertTrue(plan.prepare_linear(depth=1))
                plan._linear = removed
                description = plan.describe()
                self.assertNotIn('_linear', plan._prepared_sizes)
                self.assertEqual(description['cache_bytes'], 0)
                self.assertGreaterEqual(description['program_bytes'], plan._prepared_accounting_bytes())

    def test_failed_accounting_cache_keeps_admission_and_journal(self):
        class FullAccountingCache(dict):
            def __setitem__(self, slot, value):
                raise MemoryError

        journal, ledger = Journal(True), Ledger()
        plan = GenericPlan(FLAT, 9, pool=SimpleNamespace(_journal=journal), ledger=ledger)
        plan._word = object()
        plan._prepared_sizes = FullAccountingCache()
        self.assertTrue(plan.prepare_linear(depth=1))
        self.assertIn(plan._word, journal.generic_words)
        self.assertNotIn('_linear', plan._prepared_sizes)
        size = _retained_size(plan._linear, (plan.program,))
        self.assertEqual((journal.retained, ledger.bytes), (size, size))
        with patch('l0_generic._retained_size', wraps=_retained_size) as walk:
            self.assertEqual(plan.describe()['cache_bytes'], size)
        self.assertTrue(any(call.args[0] is plan._linear for call in walk.call_args_list))

    def test_mutable_flat_and_emission_date_keep_full_walks(self):
        plan = GenericPlan(ROWS, 3, ledger=Ledger())
        self.assertTrue(plan.prepare_flat(force=True))
        plan.run((7, 3, 0), 129, 0)
        with patch('l0_generic._retained_size', wraps=_retained_size) as walk:
            plan.describe()
        self.assertTrue(any(call.args[0] is plan._flat for call in walk.call_args_list))

        emitter = GenericPlan((((0,), (), (1,)),), 2, ledger=Ledger())
        emitter._after_emission((0, 5), 128, 1)
        tail = emitter._emission_date
        before = _retained_size(tail)
        tail.date((0, 5), 1)
        self.assertGreaterEqual(_retained_size(tail), before)
        with patch('l0_generic._retained_size', wraps=_retained_size) as walk:
            emitter.describe()
        self.assertTrue(any(call.args[0] is tail for call in walk.call_args_list))
