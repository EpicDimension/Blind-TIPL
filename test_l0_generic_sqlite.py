"""Whole-Pool persistence, proof sharing and continuation of new L0 knowledge."""
from pathlib import Path
from contextlib import closing
from shutil import copyfile
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from test_l0_generic import static_routes
from d0_binary import tree_pack, tree_unpack
from pid import Limits, encode


L0 = Limits(max_depth=0)
BUILD = Path(__file__).resolve().parent/'build'
RECURRENT = (((0, 1), (), (2,)), ((2,), (), (0, 1)))
DEAD = (((0, 1), (), (2,)), ((3,), (), (4, 5)),
        ((4,), (), (3,)), ((5,), (), (3,)),
        ((3,), (1,), ()), ((2,), (), (1,)))


def seed_proof_roots(path):
    pool = Pool()
    pids = []
    for rows in (RECURRENT, RECURRENT+(((2,), (), (0,)),)):
        pid, _ = encode(rows, limits=L0)
        pids.append(pid)
        plan = pool.analyze(pid, L0).parts[0].word.generic()
        plan.run((7, 3, 0), 1000)
    ledger = pool._l0_ledger
    for factor in range(2, 26):
        admit_negative(ledger, factor)
    pool.save(path)
    return pool, pids


def admit_negative(ledger, factor):
    from l0_words import proof_cost
    reader = (1, 1)
    key = ((factor, 0), (0, factor+1)), reader, 64
    if not ledger.reserve(0, proof_cost(None, reader)):
        raise AssertionError('test proof budget exhausted')
    ledger.admit_proof(key, None)
    return key


class SessionTests(unittest.TestCase):
    @static_routes
    def test_selected_roots_share_validated_proof_base_and_own_admissions(self):
        from d0_journal import restored_bytes
        from d0_sqlite import _ResidentProofs, load_resident
        from l0_words import Ledger

        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'shared.sqlite3'
            seed, pids = seed_proof_roots(path)
            cache = _ResidentProofs()
            with patch.object(Ledger, 'restore_snapshot', autospec=True,
                              side_effect=Ledger.restore_snapshot) as verify:
                first, second = (load_resident(path, (pid, L0), _proof_cache=cache) for pid in pids)
                self.assertEqual(verify.call_count, 1)

            left, right = first._l0_ledger, second._l0_ledger
            self.assertIs(left.base, right.base)
            self.assertIsNot(left.local_proofs, right.local_proofs)
            self.assertTrue(any(proof is None for proof in left.base.proofs.values()))
            self.assertTrue(any(proof is not None for proof in left.base.proofs.values()))
            self.assertEqual((left.proof_count, right.proof_count), (0, 0))
            self.assertGreaterEqual(left.bytes, left.base.bytes)
            self.assertGreaterEqual(right.bytes, right.base.bytes)

            shared_memory = {}
            restored_bytes(first, shared_memory)
            self.assertGreater(restored_bytes(second), restored_bytes(second, shared_memory))
            self.assertEqual(len(shared_memory), 1)
            for pool, pid in zip((first, second), pids):
                reference = seed.analyze(pid, L0).parts[0].word.generic()
                mounted = pool.analyze(pid, L0).parts[0].word.generic()
                for stop in (None, 0, 2):
                    want = reference.run((7, 3, 0), 1000, stop)
                    got = mounted.run((7, 3, 0), 1000, stop)
                    self.assertEqual((got.values, got.steps, got.first_zero, got.status),
                                     (want.values, want.steps, want.first_zero, want.status))
                    self.assertEqual(got.stats.get('proofs', 0), 0)

            key = admit_negative(left, 100)
            self.assertIsNone(left.proofs[key])
            self.assertNotIn(key, right.proofs)
            self.assertNotIn(key, left.base.proofs)
            target = Path(folder)/'export.sqlite3'
            first.save(target)
            self.assertEqual(Pool(target)._l0_ledger.snapshot(), left.snapshot())

    @static_routes
    def test_selected_roots_revalidate_changes_and_keep_previous_base_after_error(self):
        from d0_sqlite import _ResidentProofs, load_resident
        from l0_words import Ledger, _proof_records

        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'revisions.sqlite3'
            seed, (a, b) = seed_proof_roots(path)
            cache = _ResidentProofs()
            first = load_resident(path, (a, L0), _proof_cache=cache)
            key = admit_negative(seed._l0_ledger, 100)
            nodes, size, proofs = _proof_records(seed._l0_ledger.snapshot())
            legacy = (1, nodes, size, tuple((*k, v) for k, v in proofs.items()))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'", (tree_pack(legacy),))
            with patch.object(Ledger, 'restore_snapshot', autospec=True,
                              side_effect=Ledger.restore_snapshot) as verify:
                second = load_resident(path, (b, L0), _proof_cache=cache)
                self.assertEqual(verify.call_count, 1)
            self.assertIsNot(first._l0_ledger.base, second._l0_ledger.base)
            self.assertNotIn(key, first._l0_ledger.proofs)
            self.assertIsNone(second._l0_ledger.proofs[key])
            stable = cache.key, cache.base
            replacement = Path(folder)/'replacement.sqlite3'
            copyfile(path, replacement)

            positive = next(k for k, v in proofs.items() if v)
            proofs[positive] = ()
            malformed = (1, nodes, size, tuple((*k, v) for k, v in proofs.items()))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'", (tree_pack(malformed),))
            with self.assertRaisesRegex(ValueError, 'invalid negative L0 clock'):
                load_resident(path, (a, L0), _proof_cache=cache)
            self.assertEqual((cache.key, cache.base), stable)

            replacement.replace(path)
            with patch.object(Ledger, 'restore_snapshot', autospec=True,
                              side_effect=Ledger.restore_snapshot) as verify:
                third = load_resident(path, (a, L0), _proof_cache=cache)
                self.assertEqual(verify.call_count, 1)
            self.assertEqual(cache.key[1:], stable[0][1:])
            self.assertIsNot(third._l0_ledger.base, second._l0_ledger.base)

    def test_bounded_d0_reuses_the_existing_support_before_and_after_load(self):
        rows = (((1,), (), (2,)), ((0,), (), (1,)))
        pid, names = encode(rows, limits=L0)
        pool = Pool()
        analysis = pool.analyze(pid, L0)
        values = [0]*analysis.width
        for variable, value in enumerate((7, 5, 1)):
            values[names[variable]] = value
        self.assertEqual(analysis.first_zero(values, names[1]), 2)
        self.assertIsNone(analysis.first_zero(values, names[2]))
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'d0.sqlite3'
            pool.save(path)
            for target_pool in (pool, Pool(path)):
                target = target_pool.analyze(pid, L0)
                for horizon, variable, status, date in ((1, 1, 'UP_TO', 1),
                                                        (2, 1, 'FOUND', 2),
                                                        (1000, 2, 'NEVER', 0)):
                    result = target.first_zero_until(values, horizon, names[variable])
                    self.assertEqual((result.status, result.steps), (status, date))
                self.assertEqual(target_pool.stats()['generic_plans'], 0)
            from test_d0_sqlite import Native
            with Native() as native:
                if 'generic_plans' not in native.request('stats'):
                    self.skipTest('compile the new total L0 engine')
                native.request('load '+str(path))
                meta = native.request(f'analyze {pid} 0 - - -')
                for horizon, variable, status in ((1, 1, 'UP_TO'), (2, 1, 'FOUND'),
                                                   (1000, 2, 'NEVER')):
                    result = native.request(f"firstzerountil {meta['id']} {horizon} "
                                            f'{names[variable]} {len(values)} '+
                                            ' '.join(map(str, values)))
                    self.assertEqual(result['status'], status)
                self.assertEqual(native.request('stats')['generic_plans'], 0)

    def test_python_native_python_session_preserves_flat_and_shared_proofs(self):
        from test_d0_sqlite import Native
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'cross.sqlite3'
            pid, names = encode(RECURRENT, limits=L0)
            pool = Pool()
            analysis = pool.analyze(pid, L0)
            part = analysis.parts[0]
            values = [0]*analysis.width
            values[names[0]], values[names[1]] = 7, 3
            local = tuple(values[v] for v in part.local_to_global)
            plan = part.word.generic()
            plan.run(local, 1000)
            self.assertTrue(plan.prepare_flat(force=True))
            plan.run(local, 1000)
            pool.save(path)
            with Native() as native:
                if 'generic_plans' not in native.request('stats'):
                    self.skipTest('compile the new total L0 engine')
                native.request('load '+str(path))
                meta = native.request(f'analyze {pid} 0 - - -')
                zero = native.request(f"firstzerountil {meta['id']} 1000 {names[0]} {len(values)} "+
                                      ' '.join(map(str, values)))
                self.assertEqual(zero['status'], 'NEVER')
                before = native.request('stats')
                native.request('save '+str(path))
                self.assertEqual(native.request('stats'), before)
            restored = Pool(path)
            target = restored.analyze(pid, L0).parts[0].word.generic()
            self.assertTrue(target.prepare_flat())
            self.assertEqual(target.run(local, 1000).values, local)
            self.assertEqual(target.run(local, 1000).stats.get('proofs', 0), 0)

    def test_native_complete_dispatch_and_sqlite_for_huge_dead_intermediate(self):
        from test_d0_sqlite import Native
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'native.sqlite3'
            pid, names = encode(DEAD, limits=L0)
            pool = Pool()
            analysis = pool.analyze(pid, L0)
            count = (1 << 4096)+31337
            values = [0]*analysis.width
            values[names[0]], values[names[1]], values[names[3]] = count, 1, 1
            expected = [0]*analysis.width
            expected[names[1]] = 1
            with Native() as native:
                if 'generic_plans' not in native.request('stats'):
                    self.skipTest('compile the new total L0 engine')
                meta = native.request(f'analyze {pid} 0 - - -')
                result = native.request(f"applyl0 {meta['id']} {count+1} {len(values)} "+
                                        ' '.join(map(str, values)))
                self.assertEqual(result['values'], expected)
                native.request('save '+str(path))
            restored = Pool(path).analyze(pid, L0)
            self.assertEqual(restored.apply(values, count+1), tuple(expected))

    @static_routes
    def test_shared_proofs_restore_before_all_plans_and_do_not_recook(self):
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'session.sqlite3'
            pool = Pool()
            analyses = []
            for rows in (RECURRENT, RECURRENT+(((2,), (), (0,)),)):
                pid, _ = encode(rows, limits=L0)
                analysis = pool.analyze(pid, L0)
                analyses.append(analysis)
                for values in ((7, 3, 0), (3, 7, 0)):
                    analysis.parts[0].word.generic().run(values, 1000)
            proofs = len(pool._l0_ledger.proofs)
            self.assertGreater(proofs, 0)
            pool.save(path)
            restored = Pool(path)
            self.assertEqual(len(restored._l0_ledger.proofs), proofs)
            for analysis in analyses:
                target = restored.analyze(analysis.pid, L0)
                self.assertEqual(target.complete, analysis.complete)
                for values in ((7, 3, 0), (3, 7, 0)):
                    expected = analysis.parts[0].word.generic().run(values, 1000)
                    actual = target.parts[0].word.generic().run(values, 1000)
                    self.assertEqual(actual.values, expected.values)
                    self.assertEqual(actual.stats['proofs'], 0)
            restored.save(path)
            self.assertEqual(Pool(path).stats()['generic_plans'], 2)

    @static_routes
    def test_calendar_and_dead_big_modes_survive_a_whole_pool_roundtrip(self):
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'calendar.sqlite3'
            pid, names = encode(DEAD, limits=L0)
            pool = Pool()
            analysis = pool.analyze(pid, L0)
            word = analysis.parts[0].word
            count = (1 << 512)+31337
            values = [0]*analysis.width
            values[names[0]], values[names[1]], values[names[3]] = count, 1, 1
            part = analysis.parts[0]
            local = tuple(values[v] for v in part.local_to_global)
            plan = word.generic()
            expected = plan.run(local, count+1)
            wanted = [0]*word.width
            wanted[part.local_to_global.index(names[1])] = 1
            self.assertEqual(expected.values, tuple(wanted))
            self.assertLess(expected.stats['literal_passes'], 100)
            pool.save(path)
            restored = Pool(path)
            target = restored.analyze(pid, L0).parts[0].word.generic()
            result = target.run(local, count+1)
            self.assertEqual(result.values, expected.values)
            self.assertEqual(result.stats['proofs'], 0)
            restored.save(path)
            self.assertEqual(Pool(path).analyze(pid, L0).parts[0].word.generic().run(local, count+1).values,
                             expected.values)

    def test_complete_dispatch_erases_huge_intermediate_before_materializing(self):
        pid, names = encode(DEAD, limits=L0)
        analysis = Pool().analyze(pid, L0)
        self.assertTrue(analysis.complete)
        count = (1 << 4096)+31337
        values = [0]*analysis.width
        values[names[0]], values[names[1]], values[names[3]] = count, 1, 1
        expected = [0]*analysis.width
        expected[names[1]] = 1
        self.assertEqual(analysis.apply(values, count+1), tuple(expected))
        result = analysis.evaluate(values, count+3, stop_variable=names[3])
        self.assertEqual(result.values, tuple(expected))
        self.assertEqual(result.steps, count+1)

    @static_routes
    def test_incremental_sessions_merge_both_original_pc_branches(self):
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'merge.sqlite3'
            pid, _ = encode(RECURRENT, limits=L0)
            for values in ((7, 3, 0), (3, 7, 0)):
                pool = Pool()
                analysis = pool.analyze(pid, L0)
                analysis.parts[0].word.generic().run(values, 1000)
                pool.save(path)
            restored = Pool(path).analyze(pid, L0).parts[0].word.generic()
            self.assertEqual(len(restored.store.leaves), 2)
            for values in ((7, 3, 0), (3, 7, 0)):
                result = restored.run(values, 1000)
                self.assertEqual(result.values, values)
                self.assertEqual(result.stats['proofs'], 0)

    def test_invalid_bounds_or_generic_owner_key_are_rejected_atomically(self):
        for bad_key in (False, True):
            with self.subTest(bad_key=bad_key), tempfile.TemporaryDirectory(dir=BUILD) as folder:
                path = Path(folder)/'bad.sqlite3'
                pid, _ = encode(RECURRENT, limits=L0)
                pool = Pool()
                plan = pool.analyze(pid, L0).parts[0].word.generic()
                plan.run((7, 3, 0), 1000)
                plan.certificate()
                pool.save(path)
                with closing(sqlite3.connect(path)) as db, db:
                    if bad_key:
                        db.execute("UPDATE d0_entries SET key=? WHERE slot=140", (b'bad',))
                    else:
                        owner, blob = db.execute('SELECT owner,value FROM d0_entries WHERE slot=140').fetchone()
                        record = tree_unpack(blob)
                        bad = (3, record[1], (2, 1, (0,)*plan.width, 2), record[3])
                        db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=140',
                                   (tree_pack(bad), owner))
                empty = Pool()
                with self.assertRaises(ValueError):
                    empty.load(path)
                self.assertEqual(empty.stats()['words'], 0)
                self.assertFalse(hasattr(empty, '_l0_generic'))


if __name__ == '__main__':
    unittest.main()
