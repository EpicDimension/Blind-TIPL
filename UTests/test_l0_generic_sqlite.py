"""Whole-Pool persistence, proof sharing and continuation of new L0 knowledge."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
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
BUILD = Path(__file__).resolve().parents[1]/'build'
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
    def test_resident_proof_index_reuses_base_and_publishes_after_commit(self):
        from sys import getsizeof
        from d0_journal import Journal, runtime_bytes
        from d0_sqlite import _ResidentProofs, _WriteImages, checkpoint, checkpoint_pending, load_resident
        from l0_words import _pack_proofs, _proof_records

        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'shared-writer.sqlite3'
            seed, (a, b) = seed_proof_roots(path)
            for factor in range(26, 225):
                admit_negative(seed._l0_ledger, factor)
            seed.save(path)
            nodes, size, records = _proof_records(seed._l0_ledger.snapshot())
            cache, images = _ResidentProofs(), _WriteImages()
            first = load_resident(path, (a, L0), _proof_cache=cache, _images=images)
            second = load_resident(path, (b, L0), _proof_cache=cache, _images=images)
            self.assertIs(first._l0_ledger.base, second._l0_ledger.base)
            self.assertIs(images.proof[2].base, cache.base)
            self.assertIs(images.proof[1], cache.key[2])
            self.assertEqual(cache.retained_bytes_with(images), cache.retained_bytes +
                             images.retained_bytes - runtime_bytes(cache.base) -
                             sum(map(getsizeof, cache.key[1:])) - cache.tail.retained_bytes())
            initial = images.proof
            self.assertIs(initial[3], cache.tail)

            for pool in (first, second):
                pool._journal = Journal(True)
                pool._journal.database = pool._checkpoint_database
                pool._journal.runtime_saved = True
            self.assertFalse(checkpoint_pending(first))
            key = admit_negative(first._l0_ledger, 300)
            self.assertFalse(first._journal)
            self.assertTrue(checkpoint_pending(first))
            records[key] = ()
            expected = tree_pack(_pack_proofs(nodes, size, records))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TRIGGER reject_proof BEFORE INSERT ON l0_runtime "
                           "WHEN NEW.key='proofs' BEGIN SELECT RAISE(ABORT,'test rollback'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'test rollback'):
                checkpoint(first, path, _images=images)
            self.assertIs(images.proof, initial)
            self.assertEqual(initial[2].records, {})
            self.assertEqual(first._journal.proofs_saved, 0)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('DROP TRIGGER reject_proof')
            from l0_words import _ProofIndex
            with patch.object(_ProofIndex, 'snapshot', side_effect=AssertionError('expected v2 tail append')):
                with patch('l0_words._proof_records', wraps=_proof_records) as parse:
                    checkpoint(first, path, _images=images)
                    self.assertEqual(parse.call_count, 1)
            self.assertEqual(images.proof[1], expected)
            self.assertFalse(checkpoint_pending(first))
            self.assertIs(images.proof[2].base, cache.base)
            self.assertEqual(images.proof[2].records, {key: ()})

            next_key = admit_negative(first._l0_ledger, 303)
            records[next_key] = ()
            with patch.object(_ProofIndex, 'snapshot', side_effect=AssertionError('expected v2 tail append')):
                with patch('l0_words._proof_records', wraps=_proof_records) as parse:
                    checkpoint(first, path, _images=images)
                    self.assertEqual(parse.call_count, 1)
            self.assertIs(images.proof[2].base, cache.base)
            self.assertEqual(images.proof[2].records, {key: (), next_key: ()})
            self.assertIs(images.proof[0], cache.key[1])
            self.assertEqual(images.proof[1], tree_pack(_pack_proofs(nodes, size, records)))
            self.assertEqual(images.retained_bytes, images.retained_bytes_with(cache.base) +
                             runtime_bytes(cache.base))
            confirmed = images.proof

            other = admit_negative(second._l0_ledger, 301)
            records[other] = ()
            foreign = admit_negative(seed._l0_ledger, 302)
            records[foreign] = ()
            _, _, foreign_records = _proof_records(seed._l0_ledger.snapshot())
            foreign_records[key] = foreign_records[next_key] = ()
            conflict = {**foreign_records, other: (0, 1, 1, ((1, 1),), ((0, 0),))}
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'",
                           (tree_pack(_pack_proofs(nodes, size, conflict)),))
            with self.assertRaisesRegex(ValueError, 'conflicting shared L0 clock proofs'):
                checkpoint(second, path, _images=images)
            self.assertIs(images.proof, confirmed)
            self.assertEqual(second._journal.proofs_saved, 0)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'",
                           (tree_pack(_pack_proofs(nodes, size, foreign_records)),))
            with patch('l0_words._proof_records', wraps=_proof_records) as parse:
                checkpoint(second, path, _images=images)
                self.assertEqual(parse.call_count, 2)
            expected = tree_pack(_pack_proofs(nodes, size, records))
            self.assertEqual(images.proof[1], expected)
            self.assertIsNone(images.proof[2].base)
            reopened = load_resident(path, (b, L0), _proof_cache=cache, _images=images)
            self.assertEqual(reopened._l0_ledger.snapshot(), tree_unpack(expected))
            self.assertIs(images.proof[2].base, reopened._l0_ledger.base)
            self.assertEqual(images.proof[2].records, {})
            for stop in (None, 0, 2):
                self.assertEqual(reopened.analyze(b, L0).evaluate((7, 3, 0), 1000, stop_variable=stop),
                                 seed.analyze(b, L0).evaluate((7, 3, 0), 1000, stop_variable=stop))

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
        from l0_clocks import certify
        from l0_words import _proof_records

        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'revisions.sqlite3'
            seed, (a, b) = seed_proof_roots(path)
            cache = _ResidentProofs()
            first = load_resident(path, (a, L0), _proof_cache=cache)
            original = first._l0_ledger.base
            key = admit_negative(seed._l0_ledger, 100)
            removed = (((25, 0), (0, 26)), (1, 1), 64)
            self.assertIn(removed, original.proofs)
            nodes, size, proofs = _proof_records(seed._l0_ledger.snapshot())
            del proofs[removed]
            legacy = (1, nodes, size, tuple((*k, v) for k, v in proofs.items()))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'", (tree_pack(legacy),))
            with patch('l0_words.certify', wraps=certify) as verify:
                second = load_resident(path, (b, L0), _proof_cache=cache)
                verify.assert_called_once_with(*key[:2], max_bits=key[2])
            refreshed = second._l0_ledger.base
            self.assertIsNot(original, refreshed)
            self.assertNotIn(key, original.proofs)
            self.assertIsNone(refreshed.proofs[key])
            self.assertNotIn(removed, refreshed.proofs)
            for retained, proof in original.proofs.items():
                if retained != removed:
                    self.assertIs(refreshed.proofs[retained], proof)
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
            with patch('l0_words.certify', wraps=certify) as verify:
                third = load_resident(path, (a, L0), _proof_cache=cache)
                self.assertGreater(verify.call_count, 20)
            self.assertEqual(cache.key[1:], stable[0][1:])
            self.assertIsNot(third._l0_ledger.base, second._l0_ledger.base)

            with closing(sqlite3.connect(path)) as db, db:
                db.executemany("UPDATE l0_runtime SET value=? WHERE key=?", (
                    (tree_pack((1, nodes, size+1)), 'ledger'),
                    (tree_pack((1, nodes, size+1, legacy[3])), 'proofs'),
                ))
            with patch('l0_words.certify', wraps=certify) as verify:
                changed_profile = load_resident(path, (a, L0), _proof_cache=cache)
                self.assertGreater(verify.call_count, 20)
            self.assertEqual(changed_profile._l0_ledger.max_bytes, size+1)

    @static_routes
    def test_proof_generations_share_one_bounded_delta(self):
        from d0_journal import restored_bytes
        from d0_sqlite import _ResidentProofs, load_resident
        from l0_clocks import certify
        from l0_words import Ledger
        from test_d0_sqlite import Native

        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'generations.sqlite3'
            seed, (a, b) = seed_proof_roots(path)
            for factor in range(26, 280):
                admit_negative(seed._l0_ledger, factor)
            seed.save(path)
            cache = _ResidentProofs()
            first = load_resident(path, (a, L0), _proof_cache=cache)
            anchor = first._l0_ledger.base
            shared = {}
            initial_bytes = restored_bytes(first, shared)

            def publish():
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'",
                               (tree_pack(seed._l0_ledger.snapshot()),))
                return load_resident(path, (b, L0), _proof_cache=cache)

            key = admit_negative(seed._l0_ledger, 280)
            with patch('l0_words.certify', wraps=certify) as verify:
                second = publish()
                verify.assert_called_once_with(*key[:2], max_bits=key[2])
            generation = second._l0_ledger.base
            self.assertIs(generation.anchor, anchor)
            self.assertIs(generation.proofs.anchor, anchor.proofs)
            self.assertNotIn(key, anchor.proofs)
            self.assertIn(key, generation.proofs)
            self.assertLess(restored_bytes(second, shared), initial_bytes//3)
            self.assertEqual(second._l0_ledger.snapshot(), seed._l0_ledger.snapshot())
            with Native() as native:
                native.request('load '+str(path))
                identifier = native.request(f'analyze {b} 0 - - -')['id']
                answer = native.request(f'evaluatel0 {identifier} 1000 2 3 7 3 0')
            want = second.analyze(b, L0).evaluate((7, 3, 0), 1000, stop_variable=2)
            self.assertEqual((tuple(answer['values']), answer['steps'], answer['first_zero']),
                             (want.values, want.steps, want.first_zero))

            for factor in range(281, 312):
                admit_negative(seed._l0_ledger, factor)
            third = publish()
            self.assertIs(third._l0_ledger.base.anchor, anchor)
            self.assertEqual(len(third._l0_ledger.base.proofs)-len(anchor.proofs), 32)
            self.assertEqual(len(generation.proofs)-len(anchor.proofs), 1)
            restored_bytes(third, shared)
            self.assertEqual(len(shared), 3)

            # A fresh anchor replaces the full layer rather than adding
            # a second parent lookup after enough additions.
            admit_negative(seed._l0_ledger, 312)
            fourth = publish()
            self.assertIsNone(fourth._l0_ledger.base.anchor)
            self.assertEqual(fourth._l0_ledger.snapshot(), seed._l0_ledger.snapshot())

            # The loaded profile counts the whole union, not just new proofs.
            snapshot = seed._l0_ledger.snapshot()
            size = fourth._l0_ledger.base.bytes-1
            previous = Ledger.validate_base(snapshot[1], size,
                                            (snapshot[0], snapshot[1], size, *third._l0_ledger.snapshot()[3:]))
            with self.assertRaisesRegex(ValueError, 'shared L0 proofs exceed memory budget'):
                Ledger.validate_base(snapshot[1], size, (snapshot[0], snapshot[1], size, *snapshot[3:]), previous)

    @static_routes
    def test_historical_gmp_budget_miss_reopens_and_resaves(self):
        from l0_clocks import certify
        from l0_words import _pack_proofs, _proof_records
        from test_d0_sqlite import Native

        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'historical.sqlite3'
            seed, (pid, _) = seed_proof_roots(path)
            original = seed.analyze(pid, L0).evaluate((7, 3, 0), 1000, stop_variable=2)
            nodes, size, records = _proof_records(seed._l0_ledger.snapshot())
            for factor, budget in ((590, 64), (1 << 70, 2048)):
                matrix = tuple(tuple((factor if j == 0 else 1) if i == j else 0 for j in range(6))
                               for i in range(6))
                reader = (1, 0, 0, 0, 0, 0)
                self.assertIsNotNone(certify(matrix, reader, max_bits=budget))
                records[matrix, reader, budget] = ()
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'",
                           (tree_pack(_pack_proofs(nodes, size, records)),))
            restored = Pool(path)
            self.assertEqual(_proof_records(restored._l0_ledger.snapshot())[2], records)
            self.assertEqual(restored.analyze(pid, L0).evaluate((7, 3, 0), 1000, stop_variable=2), original)
            restored.save(path)
            with Native() as native:
                native.request('load '+str(path))
                identifier = native.request(f'analyze {pid} 0 - - -')['id']
                answer = native.request(f'evaluatel0 {identifier} 1000 2 3 7 3 0')
                self.assertEqual((tuple(answer['values']), answer['steps'], answer['first_zero']),
                                 (original.values, original.steps, original.first_zero))
                native.request('save '+str(path))
            self.assertEqual(_proof_records(Pool(path)._l0_ledger.snapshot())[2], records)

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


class ClockRestoreBoundaryTests(unittest.TestCase):
    # Check both historic and current wire tables on the widened path.
    cases = (((1 << 20), 1), ((1 << 20)+1, 1), ((1 << 20)+1, 2))

    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=BUILD, prefix='proof boundary ')
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def fixture(self, reconstructed_bits, version, *, corrupt=False):
        from l0_clocks import certify
        from l0_words import _pack_proofs, _proof_records

        path = self.folder/f'input-{reconstructed_bits}-{version}.sqlite3'
        pool, (pid, _) = seed_proof_roots(path)
        nodes, size, records = _proof_records(pool._l0_ledger.snapshot())
        # For r=[2] or [4], b=r, d=r(m-1), (r m² - r m)=m d.
        # The reconstructed second pass crosses the old native cap. No encoded
        # integer reaches it, and the historical discovery profile is smaller.
        old_check = 1 << 20
        m = 1 << (old_check//2-1)
        reader = (1 << (reconstructed_bits-old_check+1),)
        self.assertEqual((reader[0]*m*m).bit_length(), reconstructed_bits)
        key = ((m,),), reader, 20
        self.assertIsNone(certify(*key[:2], max_bits=key[2]))
        encoded = 0, 1, m + corrupt, (reader,), ((reader[0]*(m-1),),)
        self.assertLess(encoded[-1][0][0].bit_length(), old_check)
        records[key] = encoded
        # The transient at coordinates 3 and 0 disappears before the
        # two remaining signed phases are repeated with factor 6.
        phases = ((0, 0, 0, 0), (0, 0, 2, 0), (0, 3, 0, 0), (1, 0, 0, 0))
        records[phases, (0, -1, 0, 1), 20] = (
            4, 2, 6, ((0, -36, 0, 0), (0, 0, -72, 0)),
            ((0, -180, 0, 0), (0, 0, -360, 0)))
        if version == 1:
            snapshot = (1, nodes, size, tuple((*k, value) for k, value in records.items()))
        else:
            snapshot = _pack_proofs(nodes, size, records)
        with closing(sqlite3.connect(path)) as db, db:
            update = db.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'",
                                (tree_pack(snapshot),))
            self.assertEqual(update.rowcount, 1)
        return path, pid, records

    def check_python(self, path, pid, records):
        from l0_words import _proof_records

        pool = Pool().load(path, programs=[(pid, L0)], learned=True)
        self.assertEqual(pool.stats()['analyses'], 1)
        loaded = _proof_records(pool._l0_ledger.snapshot())[2]
        self.assertTrue(loaded == records, 'historical shared proof records differ')
        analysis = pool.analyze(pid, L0)
        result = analysis.evaluate((7, 3, 5), 1000, stop_variable=2)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         ((12, 8, 0), 1, 1, True))
        return pool

    def test_python_accepts_structural_identities_across_native_boundary(self):
        for count, version in self.cases:
            with self.subTest(reconstructed_bits=count, version=version):
                self.check_python(*self.fixture(count, version))

    def test_native_full_and_selected_reopen_preserve_wide_historical_proofs(self):
        from test_d0_sqlite import Native

        for count, version in self.cases:
            with self.subTest(reconstructed_bits=count, version=version):
                path, pid, records = self.fixture(count, version)
                for selected in (False, True):
                    with self.subTest(selected=selected):
                        target = path.with_name(f'native-{count}-{version}-{selected}.sqlite3')
                        command = f'loadselectedlearned 1 {pid} 0 - - -' if selected else 'load'
                        loaded = 1 if selected else True
                        with Native() as native:
                            self.assertEqual(native.request(f'{command} "{path}"')['loaded'], loaded)
                            identifier = native.request(f'analyze {pid} 0 - - -')['id']
                            evaluated = native.request(f'evaluatel0 {identifier} 1000 2 3 7 3 5')
                            self.assertEqual(evaluated, {'values': [12, 8, 0], 'steps': 1,
                                                         'first_zero': 1, 'terminated': True})
                            date = native.request(f'firstzerountil {identifier} 1 2 3 7 3 5')
                            self.assertEqual(date, {'status': 'FOUND', 'steps': 1})
                            self.assertEqual(native.request(f'save "{target}"'), {'saved': True})
                        reopened = self.check_python(target, pid, records)
                        reopened.save(target)
                        with Native() as native:
                            self.assertEqual(native.request(f'{command} "{target}"')['loaded'],
                                             loaded)

    def test_native_and_python_still_reject_false_wide_identities(self):
        from test_d0_sqlite import Native

        path, pid, _ = self.fixture((1 << 20)+1, 2, corrupt=True)
        with self.assertRaisesRegex(ValueError, 'invalid structural L0 clock identity'):
            Pool().load(path, programs=[(pid, L0)], learned=True)
        with Native() as native:
            result = native.request(f'load "{path}"', allow_error=True)
            self.assertEqual(result, {'error': 'global clock identity fails'})


if __name__ == '__main__':
    unittest.main()
