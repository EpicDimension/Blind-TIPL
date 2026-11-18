"""Guarded compiler snapshots prove their symbolic origin, not just their shape."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
from pathlib import Path
import random
import shutil
import tempfile
import unittest
from unittest.mock import patch

import d0
from d0 import Pool
from d0_binary import tree_pack, tree_unpack
from d0_guarded import Facts, Flow, _clean
from pid import Limits, encode
from test_d0_guarded_sqlite import branch_shape
from test_d0_sqlite import Native, database, fingerprint


HERE = Path(__file__).resolve().parents[1]
WORD = (((0,), (1,), (2,)), ((1,), (), ()))


def snapshot(flow):
    return flow.snapshot(lambda _: (_ for _ in ()).throw(AssertionError('numeric matrix')))


def restored(word, width, wire):
    with patch.object(d0._Matrix, 'product', side_effect=AssertionError('numeric product on LOAD')), \
            patch.object(Pool, '_matrix', side_effect=AssertionError('matrix cooking on LOAD')):
        return Flow.restore(Pool(), (1, width, word), wire,
                            lambda _: (_ for _ in ()).throw(AssertionError('matrix decode')))


class GuardedCompilerIntegrityTests(unittest.TestCase):
    def fixture(self):
        flow = Flow(Pool(), WORD, 3)
        flow.resolve(7)
        flow.resolve(1)
        return flow, snapshot(flow)

    def corruptions(self):
        flow, wire = self.fixture()
        cases = []
        # A structurally valid leaf with unrestricted facts is not the input
        # identity of this program. Formerly it was accepted as the root.
        bad = (1, 0, (((), (), ()),), ((0, (), ()),),
               ((len(WORD), 0, 0, None, None, None, None),),
               (), (), (), (), (), ())
        cases.append(('false-root', bad))

        root = wire[1]
        yes = wire[4][root][4]
        no = wire[4][root][3]
        row_id, fact_id = wire[4][yes][1:3]

        # Keep the branch/facts consistent and change only the numeric symbolic
        # transformation. Hashes, dimensions and sparse ordering remain valid.
        bad = list(wire)
        rows = list(bad[2])
        row = list(rows[row_id])
        row[2] = tuple((j, c+1) for j, c in row[2])
        rows[row_id] = tuple(row)
        bad[2] = tuple(rows)
        bad[10] = ()
        cases.append(('false-child-rows', tuple(bad)))

        # A child may not arbitrarily narrow its parent's branch, even with
        # freshly cleaned rows and canonical, satisfiable Facts.
        bad = list(wire)
        facts = list(bad[3])
        f = Facts(*facts[fact_id]).refine(zeros=4)
        self.assertIsNotNone(f)
        facts[fact_id] = (f.zeros, f.positive, f.negative)
        bad[3] = tuple(facts)
        rows = list(bad[2])
        rows[row_id] = _clean(rows[row_id], f.zeros)
        bad[2] = tuple(rows)
        bad[5] = tuple((m, s) for m, s in bad[5] if s != yes)
        bad[10] = ()
        cases.append(('stronger-child-facts', tuple(bad)))

        # Every persisted state was produced on an actual branch from root.
        bad = list(wire)
        table = list(bad[4])
        record = list(table[root])
        record[3] = None
        table[root] = tuple(record)
        bad[4] = tuple(table)
        bad[5] = tuple((m, s) for m, s in bad[5] if s != no)
        bad[10] = ()
        cases.append(('orphan-state', tuple(bad)))

        # Aliases memoize pre-normalization inputs and need independent replay.
        bad = list(wire)
        rows = list(bad[2])
        extra = list(rows[row_id])
        extra[2] = ((2, 9),)
        rows.append(tuple(extra))
        bad[2] = tuple(rows)
        bad[10] += ((len(WORD), len(rows)-1, fact_id, yes),)
        cases.append(('false-alias', tuple(bad)))

        # The first guard is written later, so this positive face is not
        # invariant under another pass. Its persisted positive proof is false.
        self.assertFalse(flow._invariant(flow._resolved[7]))
        bad = list(wire)
        table = list(bad[4])
        record = list(table[yes])
        record[6] = 1
        table[yes] = tuple(record)
        bad[4] = tuple(table)
        cases.append(('false-invariance', tuple(bad)))
        return cases

    def test_root_edges_facts_aliases_reachability_and_invariance_are_replayed(self):
        for name, wire in self.corruptions():
            with self.subTest(name=name), self.assertRaises(ValueError):
                restored(WORD, 3, wire)

    def test_canonical_root_can_skip_unconditional_instructions(self):
        word = (((0,), (), (1,)), ((1,), (2,), (3,)))
        flow = Flow(Pool(), word, 4)
        flow.resolve(15)
        wire = snapshot(flow)
        self.assertEqual(wire[4][wire[1]][0], 1)
        loaded = restored(word, 4, wire)
        self.assertEqual(snapshot(loaded), wire)
        self.assertEqual(loaded.revision, 0)

    def test_open_branches_continue_and_restore_does_not_change_knowledge(self):
        flow = Flow(Pool(), WORD, 3,
                    prefix=(0, tuple(((i, 1),) for i in range(3))))
        for warm in (False, True):
            if warm:
                flow.resolve(7)
            wire = snapshot(flow)
            loaded = restored(WORD, 3, wire)
            self.assertEqual(snapshot(loaded), wire)
            self.assertEqual(loaded.revision, 0)
            for mask in range(8):
                self.assertEqual(loaded.resolve(mask).rows, flow.resolve(mask).rows)

    def test_cold_root_allows_legacy_initial_zero_without_compiler_data(self):
        flow = Flow(Pool(), WORD, 3)
        wire = list(snapshot(flow))
        wire[8] = ((2, 0, 0),)
        loaded = restored(WORD, 3, tuple(wire))
        self.assertIsNone(loaded.root)
        self.assertEqual(loaded.first_zero(2, 0), 0)
        wire[2] = (tuple(((i, 1),) for i in range(3)),)
        with self.assertRaises(ValueError):
            restored(WORD, 3, tuple(wire))

    def test_conservative_negative_certificate_is_compatible(self):
        word = (((0,), (1,), (2,)),)
        flow = Flow(Pool(), word, 3)
        leaf = flow.resolve(7)
        self.assertTrue(flow._invariant(leaf))
        wire = list(snapshot(flow))
        states = list(wire[4])
        states[wire[5][0][1]] = states[wire[5][0][1]][:6]+(0,)
        wire[4] = tuple(states)
        loaded = restored(word, 3, tuple(wire))
        self.assertEqual(snapshot(loaded), tuple(wire))

    def test_random_open_compilers_restore_then_complete_every_input_face(self):
        rng = random.Random(202610220338)
        for case in range(100):
            width = rng.randrange(2, 7)
            word = []
            for _ in range(rng.randrange(1, 13)):
                variables = list(range(width))
                rng.shuffle(variables)
                source = (variables.pop(),)
                guards = tuple(variables.pop() for _ in range(rng.randrange(min(2, len(variables))+1)))
                targets = tuple(variables.pop() for _ in range(rng.randrange(min(2, len(variables))+1)))
                word.append((source, guards, targets))
            word = tuple(word)
            flow = Flow(Pool(), word, width)
            for _ in range(3):
                flow.resolve(rng.randrange(1 << width))
                for state in flow.states.values():
                    if state.pc == len(word):
                        flow._invariant(state)
                wire = snapshot(flow)
                before, stats = branch_shape(flow), flow.stats()
                flow = restored(word, width, wire)
                self.assertEqual(branch_shape(flow), before, case)
                self.assertEqual(flow.stats(), stats, case)
                self.assertEqual(flow.revision, 0)
            for mask in range(1 << width):
                values = tuple(rng.randrange(1, 9) if mask & (1 << i) else 0 for i in range(width))
                wanted = list(values)
                for (source,), guards, targets in word:
                    if all(wanted[g] for g in guards):
                        amount, wanted[source] = wanted[source], 0
                        for target in targets:
                            wanted[target] += amount
                actual = tuple(sum(values[j]*c for j, c in row)
                               for row in flow.resolve(mask).rows)
                self.assertEqual(actual, tuple(wanted), (case, mask))


class GuardedCompilerSqliteIntegrityTests(GuardedCompilerIntegrityTests):
    def setUp(self):
        build = HERE/'build'
        build.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=build, prefix='guard-compiler-integrity-')
        self.folder = Path(self.temporary.name)
        self.good = self.folder/'valid.sqlite3'
        pool = Pool()
        flow = Flow(pool, WORD, 3)
        pool._guard_flows[WORD, 3] = flow
        flow.resolve(7)
        flow.resolve(1)
        pool.save(self.good)

    def tearDown(self):
        target = self.folder.resolve()
        root = (HERE/'build').resolve()
        self.assertTrue(target.is_relative_to(root) and target != root)
        self.temporary.cleanup()

    def forged_files(self):
        for name, wire in self.corruptions():
            path = self.folder/(name+'.sqlite3')
            shutil.copy2(self.good, path)
            with database(path) as db:
                db.execute('UPDATE d0_entries SET value=? WHERE slot=80', (tree_pack(wire),))
                for data, digest in db.execute('SELECT data,hash FROM d0_objects'):
                    self.assertEqual(fingerprint(bytes(data)), bytes(digest))
            yield name, path

    def test_python_sqlite_load_is_atomic_after_semantic_corruption(self):
        for name, path in self.forged_files():
            pool = Pool()
            before = pool.stats(), dict(pool.__dict__)
            with self.subTest(name=name), self.assertRaises(ValueError):
                pool.load(path)
            self.assertEqual((pool.stats(), pool.__dict__), before)
            pool.load(self.good)
            loaded = next(iter(pool._guard_flows.values()))
            self.assertEqual(loaded.resolve(7).rows, self.fixture()[0].resolve(7).rows)

    def test_native_sqlite_load_is_atomic_after_semantic_corruption(self):
        for name, path in self.forged_files():
            with self.subTest(name=name), Native() as native:
                error = native.request('load '+json.dumps(path.as_posix()), allow_error=True)
                self.assertIn('error', error)
                self.assertNotIn('empty engine', error['error'])
                stats = native.request('stats')
                for key in ('handles', 'matrices', 'supports', 'nodes'):
                    self.assertEqual(stats[key], 0)
                native.request('load '+json.dumps(self.good.as_posix()))


class GuardedIdentityTests(unittest.TestCase):
    pid = encode(WORD)[0]
    request = (pid, Limits())
    values = (5, 1, 0)

    @staticmethod
    def change_width(connection, width):
        for owner, data in connection.execute('SELECT id,data FROM d0_objects WHERE kind=5').fetchall():
            version, _, rows = tree_unpack(data)
            changed = tree_pack((version, width, rows))
            connection.execute('UPDATE d0_objects SET data=?, hash=? WHERE id=?',
                               (changed, fingerprint(changed), owner))

    def evaluate(self, pool):
        result = pool.analyze(self.pid).evaluate(self.values, 5, stop_variable=0)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         ((0, 0, 5), 1, 1, True))

    def test_guard_identity_precedes_flow_and_matrices_on_every_disk_load(self):
        build = HERE/'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix='guard-identity-') as directory:
            reference = Path(directory)/'valid.sqlite3'
            inconsistent = Path(directory)/'inconsistent.sqlite3'
            pool = Pool()
            self.evaluate(pool)
            pool.save(reference)
            shutil.copy2(reference, inconsistent)
            with database(inconsistent) as connection:
                self.change_width(connection, 4)
            for programs in (None, [self.request]):
                for learned in (False, True):
                    with self.subTest(programs=programs, learned=learned):
                        fresh = Pool()
                        before = fresh.stats()
                        with patch.object(Flow, '_init_word', side_effect=AssertionError('constructed guard flow')), \
                                patch.object(Pool, '_matrix_from_blob', side_effect=AssertionError('loaded matrix')):
                            with self.assertRaisesRegex(ValueError, 'fill its width'):
                                fresh.load(inconsistent, programs=programs, learned=learned)
                        self.assertEqual(fresh.stats(), before)
                        self.evaluate(fresh.load(reference, programs=programs, learned=learned))

    def test_recovery_uses_the_same_guard_identity_validation(self):
        from contextlib import closing
        from d0_journal import Journal
        from d0_sqlite import checkpoint, recover_recent
        from pid_worker import CacheWrites

        pool = Pool()
        pool._journal = Journal(True)
        self.evaluate(pool)
        with closing(CacheWrites()) as cache:
            checkpoint(pool, None, _memory=cache)
            self.evaluate(recover_recent(cache, self.pid, (), self.request[1]))
            self.change_width(cache.connection, 4)
            with patch.object(Flow, '_init_word', side_effect=AssertionError('constructed guard flow')):
                with self.assertRaisesRegex(ValueError, 'fill its width'):
                    recover_recent(cache, self.pid, (), self.request[1])
            self.assertFalse(cache.in_transaction)

    def test_persisted_guard_budget_is_separate_from_query_budget(self):
        from d0_small_power import LIMIT_ERROR, numeric_budget

        rows = (((0,), (1,), (2, 3)), ((2,), (), (0,)), ((3,), (), (0,)))
        pid = encode(rows)[0]
        values = (1, 1, 0, 0)
        pool = Pool()
        self.assertEqual(pool.cook(pid).apply(values, 12), (4096, 1, 0, 0))
        build = HERE/'build'
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix='guard-budget-') as directory:
            reference = Path(directory)/'valid.sqlite3'
            pool.save(reference)
            for programs in (None, [pid]):
                with self.subTest(programs=programs), numeric_budget(8):
                    restored = Pool().load(reference, programs=programs).cook(pid)
                    self.assertEqual(restored.apply(values, 1), (2, 1, 0, 0))
                    with self.assertRaisesRegex(RuntimeError, LIMIT_ERROR):
                        restored.apply(values, 12)


if __name__ == '__main__':
    unittest.main()
