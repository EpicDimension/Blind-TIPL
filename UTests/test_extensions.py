"""Reached-domain reductions, pair phases and optional calendars across SQLite."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import random
import shutil
import sqlite3
import tempfile
import unittest

from d0 import Pool
from d0_journal import Journal
from d0_sqlite import checkpoint
from pid import Limits, encode
from test_d0_sqlite import Native, database
from test_pair_phases import literal

L0 = Limits(max_depth=0)


class ExtensionPersistence(unittest.TestCase):
    def test_single_pass_does_not_allocate_pair_phases(self):
        pool = Pool()
        analysis = pool.analyze(196501, L0)
        word = analysis.parts[0].word
        self.assertEqual(word._strategy, 'pair')
        values = tuple(range(1, analysis.width+1))
        self.assertEqual(analysis.apply(values, 1), literal(word.program, values))
        self.assertNotIn(word, getattr(pool, '_extension_plans', ()))

    def test_pair_and_reached_tail_snapshot(self):
        rng = random.Random(5074)
        for pid, strategy in ((154142, 'prefix'), (196501, 'pair')):
            pool = Pool(); analysis = pool.analyze(pid, L0)
            word = analysis.recipe.parts[0].word
            self.assertEqual(word._strategy, strategy)
            for _ in range(25):
                values = tuple(rng.randrange(30) for _ in range(analysis.width))
                states = [values]
                for _ in range(55):
                    states.append(literal(word.program, states[-1]))
                for t in (0, 1, 2, 5, 55):
                    self.assertEqual(analysis.apply(values, t), states[t])
                for var in range(analysis.width):
                    result = analysis.first_zero(values, var)
                    first = next((i for i, state in enumerate(states) if not state[var]), None)
                    if first is not None or result is None:
                        self.assertEqual(result, first)
                    else:
                        self.assertGreater(result, 55)
            with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as root:
                path = Path(root)/'plans.sqlite'
                pool.save(path)
                with database(path) as db:
                    self.assertEqual(db.execute("SELECT value FROM d0_meta WHERE key='format'").fetchone()[0], 'pid-d0-sqlite-v2')
                    self.assertTrue(db.execute('SELECT count(*) FROM d0_objects WHERE kind=16').fetchone()[0])
                restored = Pool(); restored.load(path)
                again = restored.analyze(pid, L0)
                self.assertEqual(again.apply(values, 10**50), analysis.apply(values, 10**50))
                self.assertEqual(restored.save(path)['written_entries'], 0)

    def test_activity_snapshot_and_missing_universe(self):
        pool = Pool(); analysis = pool.analyze(3551, L0)
        word = analysis.recipe.parts[0].word
        queries = word.activity()
        with self.assertRaises((ValueError, LookupError)):
            queries.last_supply((1 << word.width)-1, 0)
        prepared = word.prepare()
        for mask in range(1 << word.width):
            prepared.trajectory(mask)
            for var in range(word.width):
                queries.last_supply(mask, var)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as root:
            path = Path(root)/'activity.sqlite'; pool.save(path)
            restored = Pool(); restored.load(path)
            again = restored.analyze(3551, L0).recipe.parts[0].word.activity()
            self.assertEqual(again.snapshot(), queries.snapshot())
            self.assertEqual(restored.save(path)['written_entries'], 0)

    def test_pair_checkpoint_preserves_edges_and_blocks(self):
        pool = Pool()
        pool._journal = Journal(True)
        analysis = pool.analyze(196501, L0)
        word = analysis.parts[0].word
        values = (1, 2, 3)
        history = [values]
        for _ in range(55):
            history.append(literal(word.program, history[-1]))
        stop = next((t for t, state in enumerate(history) if not state[1]), None)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as root:
            path = Path(root)/'pair.sqlite'
            self.assertEqual(analysis.apply(values, 55), history[-1])
            self.assertFalse(checkpoint(pool, path)['fallback'])
            with database(path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM d0_objects WHERE kind=14').fetchone(), (0,))
                self.assertEqual(db.execute('SELECT DISTINCT slot FROM d0_entries WHERE slot IN (110,111) ORDER BY slot')
                                 .fetchall(), [(110,), (111,)])
            restored = Pool().load(path, programs=((196501, L0),))
            reopened = restored.analyze(196501, L0)
            self.assertEqual(reopened.apply(values, 55), history[-1])
            evaluated = reopened.evaluate(values, 55, stop_variable=1)
            self.assertEqual(evaluated.first_zero, stop)
            self.assertEqual(evaluated.values, history[-1] if stop is None else history[stop])
            self.assertEqual(analysis.apply(values, 55), history[-1])
            warm = checkpoint(pool, path)
            self.assertFalse(warm['fallback'])
            self.assertEqual(warm['written_bytes'], 0)
            self.assertEqual(pool.save(path)['written_entries'], 0)

    def test_held_activity_checkpoint_records_mutation_and_retries(self):
        pool = Pool()
        pool._journal = Journal(True)
        word = pool.analyze(3551, L0).parts[0].word
        word.prepare().trajectory(14)
        activity = word.activity()
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as root:
            path = Path(root)/'activity.sqlite'
            self.assertFalse(checkpoint(pool, path)['fallback'])
            initial = Pool().load(path, programs=((3551, L0),)).analyze(3551, L0).parts[0].word.activity()
            self.assertEqual(initial.snapshot(), (1, (), ()))
            self.assertEqual(activity.last_supply(14, 4), (1, 1))
            with database(path) as db:
                db.execute("CREATE TRIGGER fail_activity BEFORE INSERT ON d0_entries WHEN NEW.slot=112 "
                           "BEGIN SELECT RAISE(ABORT,'activity retry'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'activity retry'):
                checkpoint(pool, path)
            with database(path) as db:
                db.execute('DROP TRIGGER fail_activity')
            persisted = checkpoint(pool, path)
            self.assertFalse(persisted['fallback'])
            self.assertEqual(persisted['written_entries'], 1)
            reopened = Pool().load(path, programs=((3551, L0),)).analyze(3551, L0).parts[0].word.activity()
            self.assertEqual(reopened.snapshot(), activity.snapshot())
            self.assertEqual(activity.last_supply(14, 4), (1, 1))
            warm = checkpoint(pool, path)
            self.assertFalse(warm['fallback'])
            self.assertEqual(warm['written_bytes'], 0)
            self.assertEqual(pool.save(path)['written_entries'], 0)

    def test_prefix_native_interchange(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as root:
            path = Path(root)/'prefix.sqlite'
            pool = Pool()
            pool._journal = Journal(True)
            analysis = pool.analyze(154142, L0)
            values = (19, 7, 11)
            expected = analysis.apply(values, 10**30)
            stopped = analysis.evaluate(values, 10**30, stop_variable=1)
            cold = checkpoint(pool, path)
            self.assertFalse(cold['fallback'])
            self.assertGreater(cold['written_bytes'], 0)
            self.assertEqual(analysis.apply(values, 10**30), expected)
            self.assertEqual(checkpoint(pool, path)['written_bytes'], 0)
            with Native() as native:
                self.assertEqual(native.request(f'loadselectedlearned 1 154142 0 - - - {path}')['loaded'], 1)
                plan = native.request('analyze 154142 0 - - -')
                self.assertTrue(plan['complete'])
                out = native.request(f'applyl0 {plan["id"]} {10**30} 3 19 7 11')
                self.assertEqual(tuple(out['values']), expected)
                out = native.request(f'evaluatel0 {plan["id"]} {10**30} 1 3 19 7 11')
                self.assertEqual((tuple(out['values']), out['steps'], out['first_zero'], out['terminated']),
                                 (stopped.values, stopped.steps, stopped.first_zero, stopped.terminated))
                native.request('save '+str(path))
            restored = Pool(); restored.load(path)
            self.assertEqual(restored.analyze(154142, L0).apply(values, 10**30), expected)

    def test_activity_native_interchange(self):
        drain = encode((((0,), (), (1,)), ((1,), (), ())), limits=L0)[0]
        pool, cases = Pool(), {}
        for pid in (3551, drain):
            word = pool.analyze(pid, L0).recipe.parts[0].word
            query, mask = word.activity(), (1 << word.width)-1
            for entry in (0, mask):
                word.prepare().trajectory(entry)
                query.cycle_activity(entry)
                for variable in range(word.width):
                    query.last_supply(entry, variable)
            cases[pid] = word.width, mask, query
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as root:
            path = Path(root)/'activity.sqlite'; pool.save(path)
            def activity_blobs():
                with database(path) as db:
                    return db.execute('SELECT value FROM d0_entries WHERE slot=112 ORDER BY owner').fetchall()

            original = activity_blobs()
            self.assertEqual(len(original), len(cases))
            selected = f'loadselectedlearned 2 3551 0 - - - {drain} 0 - - -'
            for command in ('load', selected):
                with self.subTest(command=command), Native() as native:
                    native.request(f'{command} {path}')
                    for pid, (width, mask, query) in cases.items():
                        analysis = native.request(f'analyze {pid} 0 - - -')
                        wid = analysis['parts'][0]['word_id']
                        for entry in (0, mask):
                            self.assertEqual(native.request(f'activitycycle {wid} {entry}')['activity'],
                                             query.cycle_activity(entry))
                            for variable in range(width):
                                result = native.request(f'activitysupply {wid} {entry} {variable}')
                                expected = query.last_supply(entry, variable)
                                self.assertEqual(result['infinite'], expected is None)
                                if expected is not None:
                                    self.assertEqual(tuple(result['supply']), expected)
                    native.request(f'save {path}')
                self.assertEqual(activity_blobs(), original)
            restored = Pool(); restored.load(path)
            for pid, (_, _, query) in cases.items():
                other = restored.analyze(pid, L0).recipe.parts[0].word.activity()
                self.assertEqual(other.snapshot(), query.snapshot())


    def test_activity_native_rejects_missing_or_invalid_entry_atomically(self):
        pid = 3551
        pool = Pool()
        word = pool.analyze(pid, L0).parts[0].word
        mask = (1 << word.width)-1
        word.prepare().trajectory(mask)
        active = word.activity().cycle_activity(mask)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as root:
            good = Path(root)/'activity.sqlite'
            pool.save(good)
            selected = f'loadselectedlearned 1 {pid} 0 - - -'
            for update, message in (
                ("DELETE FROM d0_entries WHERE slot=112", "activity snapshot missing"),
                ("UPDATE d0_entries SET key=x'00' WHERE slot=112", "invalid activity entry"),
            ):
                bad = good.with_name(message.replace(' ', '-')+'.sqlite')
                shutil.copyfile(good, bad)
                with database(bad) as db:
                    self.assertEqual(db.execute(update).rowcount, 1)
                for command in ('load', selected):
                    with self.subTest(command=command, message=message), Native('--in-process') as native:
                        before = native.request('stats')
                        response = native.request(f'{command} {bad}', allow_error=True)
                        self.assertIn(message, response['error'])
                        self.assertEqual(native.request('stats'), before)
                        native.request(f'{command} {good}')
                        wid = native.request(f'analyze {pid} 0 - - -')['parts'][0]['word_id']
                        self.assertEqual(native.request(f'activitycycle {wid} {mask}'), {'activity': active})


if __name__ == '__main__':
    unittest.main()
