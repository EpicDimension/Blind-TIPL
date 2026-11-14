"""Independent PC, snapshot and SQLite checks for the four L0 routes."""
from pathlib import Path
from random import Random
import tempfile
import unittest

from d0 import Pool
from l0_generic import GenericPlan, merge_snapshots
from test_l0_generic import static_routes
from l0_words import Ledger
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
CROSSING = (((0, 1), (), (2, 3)), ((2,), (), (0,)), ((3,), (), (0,)))
CROSSING_VALUES = (1, (1 << 8000)-2, 0, 0)
CROSSING_RESULT = ((1 << 8000)-1, 0, 0, 0)
FIBONACCI = (((0, 2), (), (3, 4)), ((3,), (), (0,)), ((1,), (), (0,)), ((4,), (), (1,)))


def fibonacci_example(turns):
    current, following = 0, 1
    for _ in range(turns+2):
        current, following = following, current+following
    return (1, 0, current-2, 0, 0), (current-1, 0, 0, 0, 0)


class NextCalendar(unittest.TestCase):
    @static_routes
    def test_cold_full_state_leaves_the_scoped_abstract_evaluator(self):
        rows, width = program(18446744073709082767)
        values = (0, 1, 13, 0, 5, 5, (1 << 5000)+13, 1, 0, 0)
        horizon = 1 << 20
        plan = GenericPlan(rows, width)
        result = plan.run(values, horizon)
        self.assertEqual((plan.next_stage, result.steps), (1, horizon))
        self.assertLess(result.stats['literal_passes'], 32)
        self.assertEqual(result.values, plan.run(values, horizon).values)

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
        for pid, stage, kind in CASES:
            with self.subTest(pid=pid, stage=stage):
                rows, width = program(pid)
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_next(stage), kind)
                for values in (tuple(range(1, width+1)),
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
        self.assertEqual(GenericPlan.restore(rows, width, merged).export()[-1], saved[-1])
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
    def test_native_automatic_snapshot_rechecks_its_own_recipe(self):
        for pid, stage, kind in (CASES[0], CASES[2], CASES[4], CASES[6]):
            with self.subTest(stage=stage):
                rows, width = program(pid)
                admitted, restored = native_session(rows, width, ('N 0 0', 'V'))
                self.assertEqual((admitted['stage'], admitted['kind']), (stage, kind))
                self.assertEqual((restored['stage'], restored['depth']), (stage, admitted['depth']))

        # The two-policy graph is already flat, with unsupported readers.
        # Keeping its label prevents automatic cooking from trying depth 3
        # when explicit restoration of a depth-3 plan would reject it.
        rows, width = program(18446744073676170543)
        automatic, restored, forced = native_session(rows, width, ('N 0 0', 'V', 'N 4 3'))
        self.assertEqual((automatic['kind'], restored['stage'], forced['kind']), (0, 0, 0))

    def test_native_rechecks_snapshot_kind(self):
        rows, width = program(CASES[2][0])
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(2), 1)
        saved = plan.export()
        forged = (*saved[:-1], (2, plan.next_depth, 2))
        with self.assertRaisesRegex(AssertionError, 'next calendar failed'):
            native_wire(rows, (1,)*width, 257, None, forged)

    def test_native_and_wire(self):
        for pid, stage, kind in CASES:
            with self.subTest(pid=pid, stage=stage):
                rows, width = program(pid)
                values = tuple(range(1, width+1))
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
                plan = GenericPlan(rows, width)
                self.assertEqual(plan.prepare_next(stage), kind)
                got, returned = native_wire(rows, values, 257, None, plan.export())
                want = literal(rows, values, 257)
                self.assertEqual(got[1:], (want.steps, *want.values))
                self.assertEqual((returned[0], returned[-1]), (7, (stage, replies[0]['depth'], kind)))
                restored = GenericPlan.restore(rows, width, returned)
                self.assertEqual(restored.export()[-1], returned[-1])
                self.assertEqual(restored.run(values, 257).values, want.values)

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

        fixtures = (CASES[0], CASES[2], CASES[4], CASES[6])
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
                    values = tuple(range(1, width+1))
                    meta = native.request(f'analyze {pid} 0 - - -')
                    got = native.request(f"applyl0 {meta['id']} 257 {width} "+' '.join(map(str, values)))
                    self.assertEqual(tuple(got['values']), literal(rows, values, 257).values)
                native.request('save '+str(db))
            restored = Pool(db)
            for pid, stage, kind in fixtures:
                rows, _ = program(pid)
                plan = next(part.word.generic() for part in restored.analyze(pid, L0).parts
                            if part.word.program == rows)
                self.assertEqual((plan.export()[0], plan.next_stage, plan.prepare_next()), (7, stage, kind))


if __name__ == '__main__':
    unittest.main()
