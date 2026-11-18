"""Public L0 dominant readers at each history depth."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_binary import tree_pack, tree_unpack
from d0_journal import Journal
from d0_small_power import numeric_budget
from d0_sqlite import checkpoint
from l0_generic import GenericPlan
from l0_words import Ledger
from native_test_paths import BUILD
from test_d0_sqlite import Native, database
from test_l0_calendar_progress import native_session, request
from test_l0_four import L0, program
from test_l0_generic_wire import native as native_wire
from test_l0_total_regression import literal


LARGE = 1 << 65
MIXED, PAIR, TRIPLE, REAL = (18446744073676070300, 18446744073676170543,
                            18446744073676019129, 18446744073676103041)
QUARTIC = 18446744073698874013
QUARTIC_VALUES = (5, 5, 8, 1, 8, (1 << 64)+2, 2, 2, 1, 7, 3)
CASES = (
    (MIXED, 1, ((LARGE, 1, 2, 1, 0, 2), (5, 1, 5, 0, LARGE, 2))),
    (PAIR, 2, ((3, 2, 89, 1, 0, 2, 1, LARGE, 2),)),
    (TRIPLE, 3, ((0, LARGE, 3, 1, LARGE, 1, 1, 5, 89, 0),)),
    (REAL, 3, ((0, LARGE, 0, 5, 89, 3, LARGE, 3, 3, 0),)),
    (QUARTIC, 3, (QUARTIC_VALUES,)),
)


def queries(rows, entries):
    width = len(entries[0])
    for entry in (*entries, tuple(v % 7 for v in range(width))):
        for horizon in (1, 65, 257):
            for stop in (None, *range(width)):
                yield entry, horizon, stop, literal(rows, entry, horizon, stop)


def dates(rows, entries):
    for entry in entries:
        for stop in range(len(entry)):
            yield entry, stop, literal(rows, entry, 257, stop).first_zero


def large_crossing():
    rows, width = program(REAL)
    seed = 1 << 3500
    values = (0, seed, 0, 5, 89, 3, seed, 3, 3, 0)
    expected = literal(rows, values, 7000, 6)
    assert expected.first_zero == 2994
    return rows, width, values, expected


def reject_reader_write(sql):
    sql.execute("CREATE TRIGGER reject_reader BEFORE INSERT ON l0_runtime "
                "WHEN NEW.key GLOB 'reader:v1:*' "
                "BEGIN SELECT RAISE(ABORT,'intentional reader write failure'); END")


def quartic_checkpoint(path):
    pool = Pool()
    pool._journal = Journal(True)
    part, = (p for p in pool.analyze(QUARTIC, L0).parts if p.word.family == 'delta')
    plan = part.word.generic()
    if plan.prepare_next(6, 3) != 3:
        raise AssertionError('quartic plan should be available')
    checkpoint(pool, path)
    with database(path) as sql:
        owner, = sql.execute("SELECT owner FROM d0_entries WHERE slot=140").fetchone()
    return pool, part.word, owner, tree_pack(plan.export())


def store_invalid_priority(path, owner, legacy):
    key = f'reader:v1:{owner}'
    invalid = tree_pack((1, 1, 3))
    with database(path) as sql:
        sql.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=140", (legacy, owner))
        sql.execute("UPDATE l0_runtime SET value=? WHERE key=?", (invalid, key))
    return key, invalid


def fixed_pair():
    rows, width = program(PAIR)
    values = CASES[1][2][0]
    state = literal(rows, values, 257).values
    assert literal(rows, state, 1).values == state
    return rows, width, values, state


class DominantIntegration(unittest.TestCase):
    def test_loaded_next_declines_growing_reconstruction_under_a_tight_date_budget(self):
        rows, width = program(QUARTIC)
        expected = literal(rows, QUARTIC_VALUES, 257, 5)
        self.assertEqual(expected.first_zero, 77)
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as temporary:
            path = Path(temporary)/'date-budget.sqlite3'
            quartic_checkpoint(path)
            loaded = Pool()
            loaded.load(path, programs=((QUARTIC, L0),), learned=True)
            part, = (p for p in loaded.analyze(QUARTIC, L0).parts if p.word.family == 'delta')
            local_values = tuple(QUARTIC_VALUES[i] for i in part.local_to_global)
            plan = GenericPlan(rows, width)
            self.assertEqual(plan.prepare_next(6, 3), 3)
            restored = part.word.generic()
            self.assertEqual(restored.next_stage, 6)
            for candidate, values, stop, positive in (
                    (plan, QUARTIC_VALUES, 5, 0),
                    (restored, local_values, part.local_to_global.index(5), part.local_to_global.index(0))):
                unrestricted = candidate._next.run_bounded(values, 257, stop)
                self.assertEqual((unrestricted.status, unrestricted.steps), ('FOUND', 77))
                with numeric_budget(80):
                    self.assertIsNone(candidate._next.run_bounded(values, 257, stop))
                    self.assertIsNone(candidate._next.first_zero_global(values, stop))
                    actual = candidate.run_bounded(values, 257, stop)
                    self.assertEqual((actual.status, actual.steps), ('FOUND', expected.first_zero))
                    actual = candidate.run_bounded(values, 257, positive)
                    self.assertEqual((actual.status, actual.steps), ('UP_TO', 257))
                self.assertEqual(candidate._next.first_zero_global(values, stop).steps, 77)

    def test_states_and_every_stop(self):
        for pid, depth, entries in CASES:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                plan = GenericPlan(rows, width, ledger=Ledger())
                self.assertEqual(plan.prepare_next(), 3)
                self.assertEqual((plan.next_stage, plan.next_depth), (6, depth))
                for values in entries:
                    state = plan._next.try_full(values, 257)
                    self.assertIsNotNone(state)
                    self.assertGreater(state.stats['jumped_passes'], 0)
                for entry, horizon, stop, expected in queries(rows, entries):
                    actual = plan.run(entry, horizon, stop)
                    self.assertEqual((actual.values, actual.steps, actual.first_zero),
                                     (expected.values, expected.steps, expected.first_zero))
                    if stop is not None:
                        date = plan.run_bounded(entry, horizon, stop)
                        self.assertEqual(date.status == 'FOUND', expected.first_zero is not None)
                        if date.status == 'FOUND':
                            self.assertEqual(date.steps, expected.first_zero)
                for entry, stop, expected in dates(rows, entries):
                    actual = plan.first_zero_global(entry, stop)
                    self.assertEqual(actual.status, 'NEVER' if expected is None else 'FOUND')
                    if expected is not None:
                        self.assertEqual(actual.steps, expected)

    def test_large_crossing_and_distinct_state_budget(self):
        horizon = 1 << 1024
        rows, width, values, expected = large_crossing()
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(6, 3), 3)
        date = expected.first_zero
        before = plan.run_bounded(values, date-1, 6)
        self.assertEqual((before.status, before.steps), ('UP_TO', date-1))
        self.assertEqual(plan.run_bounded(values, horizon, 6).steps, date)
        self.assertEqual(plan.first_zero_global(values, 6).steps, date)
        actual = plan.run(values, horizon, 6)
        self.assertEqual((actual.values, actual.steps, actual.first_zero), (expected.values, date, date))

        rows, width, values, expected = fixed_pair()
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(6, 2), 3)
        self.assertEqual(plan.run(values, horizon).values, expected)

        rows, width = program(MIXED)
        values = CASES[0][2][0]
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(6, 1), 3)
        self.assertIsNone(plan._next.try_full(values, horizon))
        bounded = plan.run_bounded(values, horizon, 0)
        self.assertEqual(bounded.status, 'NEVER')
        self.assertEqual(plan.first_zero_global(values, 0).status, 'NEVER')


    def test_sqlite_compatible_base_selected_and_historical_selector(self):
        requests = ((MIXED, L0), (QUARTIC, L0))
        pool = Pool()
        pool._journal = Journal(True)
        by_recipe = {}
        for (pid, limits), depth in zip(requests, (1, 3)):
            part, = (p for p in pool.analyze(pid, limits).parts if p.word.family == 'delta')
            plan = part.word.generic()
            self.assertEqual(plan.prepare_next(6, depth), 3)
            by_recipe[(6, depth, 3)] = plan.export()

        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as temporary:
            path = Path(temporary)/'selected.sqlite3'
            result = checkpoint(pool, path)
            self.assertFalse(result['fallback'])
            self.assertEqual(checkpoint(pool, path)['written_bytes'], 0)
            with database(path) as sql:
                entries = dict(sql.execute("SELECT owner,value FROM d0_entries WHERE slot=140"))
                selectors = {int(key.rsplit(':', 1)[1]): tree_unpack(value)
                             for key, value in sql.execute(
                                 "SELECT key,value FROM l0_runtime WHERE key LIKE 'reader:v1:%'")}
                self.assertEqual(set(selectors.values()), set(by_recipe))
                self.assertEqual(set(entries), set(selectors))
                self.assertTrue(all(tree_unpack(blob)[0] in (4, 5, 6) for blob in entries.values()))

                # An older writer can put a v7 selector in slot 140.
                owner, = (owner for owner, recipe in selectors.items() if recipe == (6, 1, 3))
                sql.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=140",
                            (tree_pack(by_recipe[6, 1, 3]), owner))
                sql.execute("DELETE FROM l0_runtime WHERE key=?", (f'reader:v1:{owner}',))

            structure = Pool()
            structure.load(path, programs=(requests[0],), learned=False)
            self.assertFalse(getattr(structure, '_l0_generic', {}))
            learned = Pool()
            learned.load(path, programs=(requests[0],), learned=True)
            plan, = learned._l0_generic.values()
            self.assertEqual(plan.export()[-1], (6, 1, 3))
            with database(path) as sql:
                reject_reader_write(sql)
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'intentional reader write failure'):
                learned.save(path)
            with database(path) as sql:
                blob, = sql.execute("SELECT value FROM d0_entries WHERE owner=? AND slot=140", (owner,)).fetchone()
                self.assertEqual(tree_unpack(blob), by_recipe[6, 1, 3])
                self.assertIsNone(sql.execute("SELECT value FROM l0_runtime WHERE key=?",
                                              (f'reader:v1:{owner}',)).fetchone())
                sql.execute("DROP TRIGGER reject_reader")
            learned.save(path)
            with database(path) as sql:
                blob, = sql.execute("SELECT value FROM d0_entries WHERE owner=? AND slot=140", (owner,)).fetchone()
                self.assertIn(tree_unpack(blob)[0], (4, 5, 6))
                blob, = sql.execute("SELECT value FROM l0_runtime WHERE key=?", (f'reader:v1:{owner}',)).fetchone()
                self.assertEqual(tree_unpack(blob), (6, 1, 3))
                # A malformed optional recipe may not become a certified plan.
                sql.execute("UPDATE l0_runtime SET value=? WHERE key=?",
                            (tree_pack((6, 1, 1)), f'reader:v1:{owner}'))

            other = Pool()
            other.load(path, programs=(requests[1],), learned=True)
            self.assertEqual(next(iter(other._l0_generic.values())).export()[-1], (6, 3, 3))
            with self.assertRaises(ValueError):
                Pool(path)


    def test_checkpoint_rejects_an_uncertifiable_prior_reader(self):
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as temporary:
            path = Path(temporary)/'prior.sqlite3'
            pool, word, owner, legacy = quartic_checkpoint(path)
            pool._journal.generic(word)
            with patch.object(GenericPlan, 'prepare_next', side_effect=AssertionError('same selector recooked')):
                self.assertEqual(checkpoint(pool, path)['written_bytes'], 0)

            key, invalid = store_invalid_priority(path, owner, legacy)
            pool._journal.generic(word)
            with self.assertRaisesRegex(ValueError, 'uncertified SQLite L0 reader selector'):
                checkpoint(pool, path)
            self.assertIn(word, pool._journal.generic_words)
            with database(path) as sql:
                self.assertEqual(sql.execute("SELECT value FROM l0_runtime WHERE key=?", (key,)).fetchone(),
                                 (invalid,))
                self.assertEqual(sql.execute("SELECT value FROM d0_entries WHERE owner=? AND slot=140",
                                             (owner,)).fetchone(), (legacy,))
                sql.execute("UPDATE l0_runtime SET value=? WHERE key=?", (tree_pack((6, 3, 3)), key))
            self.assertGreater(checkpoint(pool, path)['written_bytes'], 0)
            plan, = Pool(path)._l0_generic.values()
            self.assertEqual(plan.export()[-1], (6, 3, 3))


class DominantIntegrationNative(unittest.TestCase):
    def test_states_stop_and_wire(self):
        for pid, depth, entries in CASES:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                cases = tuple(queries(rows, entries))
                global_cases = tuple(dates(rows, entries))
                commands = ['N 0 0']
                commands.extend(request(t, stop, 0, entry) for entry, t, stop, _ in cases)
                commands.extend(request(t, stop, 1, entry) for entry, t, stop, _ in cases if stop is not None)
                commands.extend(request(0, stop, 2, entry) for entry, stop, _ in global_cases)
                admitted, *replies = native_session(rows, width, commands)
                self.assertEqual((admitted['stage'], admitted['depth'], admitted['kind']), (6, depth, 3))
                results = iter(replies)
                for _, _, _, expected in cases:
                    state = next(results)
                    self.assertEqual(state[1:], (expected.steps, *expected.values))
                    self.assertEqual(state[0] == 0, expected.first_zero is not None)
                for _, _, stop, expected in cases:
                    if stop is not None:
                        date = next(results)
                        self.assertEqual(date[0] == 0, expected.first_zero is not None)
                        if date[0] == 0:
                            self.assertEqual(date[1], expected.first_zero)
                for _, _, expected in global_cases:
                    date = next(results)
                    self.assertEqual(date[0], 2 if expected is None else 0)
                    if expected is not None:
                        self.assertEqual(date[1], expected)

                plan = GenericPlan(rows, width)
                self.assertEqual(plan.prepare_next(6, depth), 3)
                values = entries[0]
                actual, snapshot = native_wire(rows, values, 257, None, plan.export())
                expected = literal(rows, values, 257)
                self.assertEqual(actual[1:], (expected.steps, *expected.values))
                self.assertEqual((snapshot[0], snapshot[-1]), (7, (6, depth, 3)))
                restored = GenericPlan.restore(rows, width, snapshot)
                self.assertEqual(restored.run(values, 257).values, expected.values)

    def test_large_crossing_and_date_without_materialization(self):
        horizon = 1 << 1024
        rows, width, values, expected = large_crossing()
        date = expected.first_zero
        admitted, state, before, bounded, global_date = native_session(rows, width, (
            'N 6 3', request(horizon, 6, 0, values), request(date-1, 6, 1, values),
            request(horizon, 6, 1, values), request(0, 6, 2, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(state, (0, date, *expected.values))
        self.assertEqual((before, bounded, global_date), ((1, date-1), (0, date), (0, date)))

        rows, width, values, expected = fixed_pair()
        admitted, state = native_session(rows, width, ('N 6 2', request(horizon, None, 0, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(state, (1, horizon, *expected))

        rows, width = program(MIXED)
        values = CASES[0][2][0]
        admitted, bounded, global_date = native_session(rows, width, (
            'N 6 1', request(horizon, 0, 1, values), request(0, 0, 2, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(bounded[0], 2)
        self.assertEqual(global_date[0], 2)

    def test_bounded_keeps_fixed_and_terminal_proofs(self):
        rows, width, _, fixed = fixed_pair()
        fixtures = [(rows, width, 2, fixed, 4), (rows, width, 2, fixed, 5)]
        for pid, depth, values, stop in ((MIXED, 1, CASES[0][2][0], 0), (TRIPLE, 3, CASES[2][2][0], 2)):
            rows, width = program(pid)
            fixtures.append((rows, width, depth, values, stop))
        for rows, width, depth, values, stop in fixtures:
            with self.subTest(depth=depth, stop=stop):
                plan = GenericPlan(rows, width)
                self.assertEqual(plan.prepare_next(6, depth), 3)
                self.assertEqual(plan.run_bounded(values, 64, stop).status, 'NEVER')
                admitted, bounded, global_date = native_session(rows, width, (
                    f'N 6 {depth}', request(64, stop, 1, values), request(0, stop, 2, values)))
                self.assertEqual(admitted['kind'], 3)
                self.assertEqual((bounded[0], global_date[0]), (2, 2))

    def test_never_proof_at_end_of_the_warm_prefix(self):
        cases = ((MIXED, 1, CASES[0][2][1], 0, 69), (REAL, 3, CASES[3][2][0], 7, 66))
        for pid, depth, values, stop, boundary in cases:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                plan = GenericPlan(rows, width)
                self.assertEqual(plan.prepare_next(6, depth), 3)
                horizons = range(boundary-1, boundary+2)
                want = ('UP_TO', 'NEVER', 'NEVER')
                self.assertEqual(tuple(plan.run_bounded(values, t, stop).status for t in horizons), want)
                admitted, *dates = native_session(rows, width, (
                    f'N 6 {depth}', *(request(t, stop, 1, values) for t in horizons)))
                self.assertEqual(admitted['kind'], 3)
                self.assertEqual(tuple(date[0] for date in dates), (1, 2, 2))

    def test_doubling_reader_beyond_64_bits(self):
        rows, width = program(3692920345440595106767363)
        scale = (1 << 8192)+17
        values = (0, 3*scale, 2*scale, 5*scale, 0, 0, 0)
        horizon = 1 << 96
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(6, 1), 3)
        self.assertEqual(plan.run_bounded(values, horizon, 2).status, 'NEVER')
        admitted, bounded = native_session(rows, width, ('N 6 1', request(horizon, 2, 1, values)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual(bounded[0], 2)

    def test_quartic_crossing_after_warm_prefix(self):
        rows, width = program(QUARTIC)
        expected = literal(rows, QUARTIC_VALUES, 257, 5)
        self.assertEqual(expected.first_zero, 77)
        horizon = 1 << 96
        plan = GenericPlan(rows, width)
        self.assertEqual(plan.prepare_next(6, 3), 3)
        self.assertEqual(plan.run_bounded(QUARTIC_VALUES, 76, 5).status, 'UP_TO')
        result = plan.run(QUARTIC_VALUES, horizon, 5)
        self.assertEqual((result.values, result.steps, result.first_zero), (expected.values, 77, 77))
        admitted, before, stopped, date = native_session(rows, width, (
            'N 6 3', request(76, 5, 1, QUARTIC_VALUES), request(horizon, 5, 0, QUARTIC_VALUES),
            request(0, 5, 2, QUARTIC_VALUES)))
        self.assertEqual(admitted['kind'], 3)
        self.assertEqual((before, stopped, date), ((1, 76), (0, 77, *expected.values), (0, 77)))

    def test_native_save_rejects_an_uncertifiable_prior_reader(self):
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as temporary:
            path = Path(temporary)/'prior.sqlite3'
            _, _, owner, legacy = quartic_checkpoint(path)
            with Native() as native:
                native.request(f'loadselectedlearned 1 {QUARTIC} 0 - - - {path}')
                key, invalid = store_invalid_priority(path, owner, legacy)
                error = native.request(f'save {path}', allow_error=True)
                self.assertIn('uncertified SQLite L0 reader selector', error['error'])
                with database(path) as sql:
                    self.assertEqual(sql.execute("SELECT value FROM l0_runtime WHERE key=?", (key,)).fetchone(),
                                     (invalid,))
                    self.assertEqual(sql.execute("SELECT value FROM d0_entries WHERE owner=? AND slot=140",
                                                 (owner,)).fetchone(), (legacy,))
                    sql.execute("UPDATE l0_runtime SET value=? WHERE key=?", (tree_pack((6, 3, 3)), key))
                native.request(f'save {path}')
                identifier = native.request(f'analyze {QUARTIC} 0 - - -')['id']
                args = ' '.join(map(str, QUARTIC_VALUES))
                result = native.request(f'evaluatel0 {identifier} 257 5 {len(QUARTIC_VALUES)} {args}')
                self.assertEqual(result['first_zero'], 77)
            plan, = Pool(path)._l0_generic.values()
            self.assertEqual(plan.export()[-1], (6, 3, 3))

    def test_sqlite_cross_reopen(self):
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD) as temporary:
            python_db = Path(temporary)/'python.sqlite3'
            native_db = Path(temporary)/'gmp.sqlite3'
            pool = Pool()
            for pid, depth, _ in CASES:
                part, = (p for p in pool.analyze(pid, L0).parts if p.word.family == 'delta')
                self.assertEqual(part.word.generic().prepare_next(6, depth), 3)
            pool.save(python_db)
            with Native() as native:
                native.request(f'load {python_db}')
                for pid, _, entries in CASES:
                    rows, width = program(pid)
                    values = entries[0]
                    identifier = native.request(f'analyze {pid} 0 - - -')['id']
                    stop = next(v for v, value in enumerate(values)
                                if value and literal(rows, values, 257, v).first_zero is not None)
                    expected = literal(rows, values, 257, stop)
                    args = ' '.join(map(str, values))
                    state = native.request(f'evaluatel0 {identifier} 257 {stop} {width} {args}')
                    self.assertEqual((tuple(state['values']), state['steps'], state['first_zero']),
                                     (expected.values, expected.steps, expected.first_zero))
                    date = native.request(f'firstzeroglobal {identifier} {stop} {width} {args}')
                    self.assertEqual((date['status'], date['steps']), ('FOUND', expected.first_zero))
                native.request(f'save {python_db}')
                native.request(f'save {native_db}')

            legacy_part, = (p for p in pool.analyze(MIXED, L0).parts if p.word.family == 'delta')
            legacy = tree_pack(legacy_part.word.generic().export())
            with database(python_db) as sql:
                owner, = sql.execute("SELECT id FROM d0_objects WHERE kind=6 AND data=?",
                                     (tree_pack(legacy_part.word.object_identity),)).fetchone()
                key = f'reader:v1:{owner}'
                sql.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=140", (legacy, owner))
                sql.execute("DELETE FROM l0_runtime WHERE key=?", (key,))
                reject_reader_write(sql)
            with Native() as native:
                native.request(f'loadselectedlearned 1 {MIXED} 0 - - - {python_db}')
                error = native.request(f'save {python_db}', allow_error=True)
                self.assertIn('intentional reader write failure', error['error'])
                with database(python_db) as sql:
                    blob, = sql.execute("SELECT value FROM d0_entries WHERE owner=? AND slot=140", (owner,)).fetchone()
                    self.assertEqual(blob, legacy)
                    self.assertIsNone(sql.execute("SELECT value FROM l0_runtime WHERE key=?", (key,)).fetchone())
                    sql.execute("DROP TRIGGER reject_reader")
                native.request(f'save {python_db}')
            for db in (python_db, native_db):
                with database(db) as sql:
                    self.assertTrue(all(tree_unpack(blob)[0] in (4, 5, 6)
                                        for blob, in sql.execute("SELECT value FROM d0_entries WHERE slot=140")))
                    selectors = [tree_unpack(blob) for blob, in sql.execute(
                        "SELECT value FROM l0_runtime WHERE key LIKE 'reader:v1:%'")]
                    self.assertEqual(sorted(selectors), sorted((6, depth, 3) for _, depth, _ in CASES))
                restored = Pool(db)
                for pid, depth, entries in CASES:
                    analysis = restored.analyze(pid, L0)
                    part, = (p for p in analysis.parts if p.word.family == 'delta')
                    plan = part.word.generic()
                    self.assertEqual(plan.export()[-1], (6, depth, 3))
                    for values in entries:
                        rows, _ = program(pid)
                        expected = literal(rows, values, 257)
                        self.assertEqual(analysis.apply(values, 257), expected.values)


if __name__ == '__main__':
    unittest.main()
