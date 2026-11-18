"""Local support certificates reject poisoned SQLite dates and Boolean edges."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import d0
from d0 import Pool
from d0_binary import Reader, tree_pack, tree_unpack
from test_d0_sqlite import Native, database, fingerprint, n, u


HERE = Path(__file__).resolve().parents[1]
CHAIN = ((0, 0, 0), (1, 0, 0), (0, 1, 0))
IDENTITY = ((1, 0), (0, 1))


class SupportCertificateTests(unittest.TestCase):
    def setUp(self):
        build = HERE/'build'
        build.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=build, prefix='support-integrity-')
        self.folder = Path(self.temporary.name)
        self.good = self.folder/'valid.sqlite3'
        pool = Pool()
        prepared = pool.from_matrix(CHAIN)
        # Exercise the persisted trajectory and its local date certificates.
        # The ancestral reader can answer a cold query without creating them.
        prepared.trajectory(7)
        self.assertEqual(prepared.first_zero(7, 2), 3)
        pool.save(self.good)

    def tearDown(self):
        target = self.folder.resolve()
        root = (HERE/'build').resolve()
        self.assertTrue(target.is_relative_to(root) and target != root)
        self.temporary.cleanup()

    def copy(self, name):
        path = self.folder/(name+'.sqlite3')
        shutil.copy2(self.good, path)
        return path

    def assert_hashes(self, path):
        with database(path) as db:
            for data, digest in db.execute('SELECT data,hash FROM d0_objects'):
                self.assertEqual(fingerprint(bytes(data)), bytes(digest))

    def reject_atomically(self, path):
        self.assert_hashes(path)
        pool = Pool()
        before = pool.stats(), dict(pool.__dict__)
        with self.assertRaises(ValueError):
            pool.load(path)
        self.assertEqual((pool.stats(), pool.__dict__), before)
        pool.load(self.good)
        prepared = next(iter(pool._prepared.values()))
        self.assertEqual(prepared.first_zero(7, 2), 3)

    def corruptions(self):
        cases = []
        for name, value in (('wrong-date', b'\1'+n(2)), ('false-never', b'\0')):
            path = self.copy(name)
            with database(path) as db:
                changed = db.execute('UPDATE d0_entries SET value=? WHERE slot=6 AND key=?',
                                     (value, u(2)+n(7)))
                self.assertEqual(changed.rowcount, 1)
            cases.append(path)
        path = self.copy('missing-positive-suffix')
        with database(path) as db:
            changed = db.execute('DELETE FROM d0_entries WHERE slot=6 AND key=?', (u(2)+n(6),))
            self.assertEqual(changed.rowcount, 1)
        cases.append(path)
        path = self.copy('positive-without-node')
        with database(path) as db:
            changed = db.execute('DELETE FROM d0_entries WHERE slot=5 AND key=?', (n(7),))
            self.assertEqual(changed.rowcount, 1)
        cases.append(path)
        path = self.copy('false-never-entire-positive-chain')
        with database(path) as db:
            changed = db.execute('UPDATE d0_entries SET value=? WHERE slot=6', (b'\0',))
            self.assertGreater(changed.rowcount, 1)
        cases.append(path)
        return cases

    def forged_edge(self):
        path = self.folder/'forged-boolean-edge.sqlite3'
        pool = Pool()
        prepared = pool.from_matrix(IDENTITY)
        prepared.trajectory(1)
        prepared.trajectory(3)
        pool.save(path)
        with database(path) as db:
            owner, value = db.execute('SELECT owner,value FROM d0_entries WHERE slot=5 AND key=?',
                                     (n(1),)).fetchone()
            reader = Reader(bytes(value))
            self.assertEqual((reader.n(), reader.u()), (1, 0))
            cycle, phase = reader.u(), reader.u()
            reader.end()
            # Still a locally consistent tail into the old fixed point1, but
            # identity's true successor of3 is3. Every object hash stays valid.
            db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=5 AND key=?',
                       (n(1)+u(1)+u(cycle)+u(phase), owner, n(3)))
        return path

    def test_dates_never_and_positive_suffixes_are_certified(self):
        for path in self.corruptions():
            with self.subTest(path=path.name):
                self.reject_atomically(path)

    def test_boolean_successor_is_checked_even_with_consistent_routes(self):
        self.reject_atomically(self.forged_edge())

    def test_initial_zero_legacy_record_needs_no_node_or_orbit_recalculation(self):
        with database(self.good) as db:
            owner = db.execute('SELECT owner FROM d0_entries WHERE slot=6 LIMIT 1').fetchone()[0]
            db.execute('INSERT INTO d0_entries VALUES(?,?,?,?)', (owner, 6, u(2)+n(2), b'\1'+n(0)))
        with patch.object(d0.Support, '_populate', side_effect=AssertionError('orbit recomputed')), \
                patch.object(d0.Support, 'successor', side_effect=AssertionError('cached successor trusted')), \
                patch.object(d0._Matrix, 'product', side_effect=AssertionError('matrix product on LOAD')):
            restored = Pool(self.good)
            prepared = next(iter(restored._prepared.values()))
            self.assertNotIn(2, prepared.support.nodes)
            self.assertEqual(prepared.first_zero(2, 2), 0)
            self.assertEqual(prepared.first_zero(7, 2), 3)

    def test_valid_never_cycle_loads_without_rewalking_it(self):
        path = self.folder/'valid-never.sqlite3'
        pool = Pool()
        self.assertIsNone(pool.from_matrix(IDENTITY).first_zero(3, 0))
        pool.save(path)
        with patch.object(d0.Support, '_populate', side_effect=AssertionError('orbit recomputed')), \
                patch.object(d0.Support, 'successor', side_effect=AssertionError('cached successor trusted')):
            prepared = next(iter(Pool(path)._prepared.values()))
            self.assertIsNone(prepared.first_zero(3, 0))

    def guarded_fixture(self):
        from d0_guarded import Flow
        rows = (((2,), (3,), ()), ((1,), (3,), (2,)), ((0,), (3,), (1,)))
        pool = Pool()
        flow = Flow(pool, rows, 4)
        pool._guard_flows[rows, 4] = flow
        self.assertEqual(flow.first_zero(15, 2), 3)
        self.assertIsNone(flow.first_zero(15, 3))
        path = self.folder/'valid-guarded.sqlite3'
        pool.save(path)
        return path

    def guarded_corruptions(self):
        good = self.guarded_fixture()
        paths = []
        for mode in ('wrong-date', 'false-never', 'missing-suffix', 'forged-edge'):
            path = self.folder/('guarded-'+mode+'.sqlite3')
            shutil.copy2(good, path)
            with database(path) as db:
                owner, data = db.execute('SELECT owner,value FROM d0_entries WHERE slot=80').fetchone()
                snapshot = list(tree_unpack(bytes(data)))
                if mode == 'forged-edge':
                    snapshot[7] = tuple((m, 12, 2, cid, phase) if m == 15 else
                                        (m, successor, distance, cid, phase)
                                        for m, successor, distance, cid, phase in snapshot[7])
                else:
                    zeros = []
                    for m, variable, answer in snapshot[8]:
                        if mode == 'missing-suffix' and (m, variable) == (14, 2):
                            continue
                        if (m, variable) == (15, 2):
                            answer = 2 if mode == 'wrong-date' else None if mode == 'false-never' else answer
                        zeros.append((m, variable, answer))
                    snapshot[8] = tuple(zeros)
                db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=80',
                           (tree_pack(tuple(snapshot)), owner))
            paths.append(path)
        return paths

    def test_guarded_successors_dates_and_never_are_locally_certified(self):
        for path in self.guarded_corruptions():
            with self.subTest(path=path.name):
                self.reject_atomically(path)

    def test_guarded_legacy_zero_and_cached_dates_need_no_orbit_recomputation(self):
        from d0_guarded import Flow
        path = self.guarded_fixture()
        with database(path) as db:
            owner, data = db.execute('SELECT owner,value FROM d0_entries WHERE slot=80').fetchone()
            snapshot = list(tree_unpack(bytes(data)))
            snapshot[8] += ((2, 2, 0),)
            db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=80',
                       (tree_pack(tuple(snapshot)), owner))
        with patch.object(d0.Support, '_populate', side_effect=AssertionError('orbit recomputed')), \
                patch.object(Flow, 'successor', side_effect=AssertionError('cached successor trusted')), \
                patch.object(d0._Matrix, 'product', side_effect=AssertionError('matrix product on LOAD')):
            restored = Pool(path)
            flow = next(iter(restored._guard_flows.values()))
            self.assertNotIn(2, flow.nodes)
            self.assertEqual(flow.first_zero(2, 2), 0)
            self.assertEqual(flow.first_zero(15, 2), 3)
            self.assertIsNone(flow.first_zero(15, 3))

    def test_native_bad_load_preserves_empty_engine_and_then_loads_valid_cache(self):
        for path in (*self.corruptions(), self.forged_edge(), *self.guarded_corruptions()):
            self.assert_hashes(path)
            with self.subTest(path=path.name), Native() as native:
                before = native.request('stats')
                error = native.request('load '+json.dumps(path.as_posix()), allow_error=True)
                self.assertIn('error', error)
                self.assertNotIn('empty engine', error['error'])
                after = native.request('stats')
                for key in ('handles', 'matrices', 'supports', 'nodes'):
                    self.assertEqual(before[key], 0)
                    self.assertEqual(before[key], after[key])
                native.request('load '+json.dumps(self.good.as_posix()))
                handle = native.matrix(CHAIN)
                self.assertEqual(native.request(f'firstzero {handle} 7 2')['step'], 3)

    def opaque_fixture(self, selected):
        path = self.folder/f'future-{selected}.sqlite3'
        pool = Pool()
        pool.analyze(7)
        pool.save(path)
        kind = 18
        data = b'\x00\xfffuture object\x00'
        digest = fingerprint(data)
        with database(path) as db:
            owner = db.execute('INSERT INTO d0_objects(kind,hash,data) VALUES(?,?,?)',
                               (kind, digest, data)).lastrowid
            entries = ((owner, 1, b'\x00node\xff', b'\xff\x00future value'),
                       (owner, 1000, b'\x00', b'\x01\x00\xff'))
            db.executemany('INSERT INTO d0_entries VALUES(?,?,?,?)', entries)
        return path, (owner, kind, digest, data), entries

    def assert_opaque_records(self, path, future, entries, bindings):
        with database(path) as db:
            self.assertEqual(db.execute('SELECT id,kind,hash,data FROM d0_objects WHERE kind>17').fetchall(),
                             [future])
            self.assertEqual(db.execute('SELECT owner,slot,key,value FROM d0_entries WHERE owner=? '
                                        'ORDER BY slot,key', (future[0],)).fetchall(), list(entries))
            self.assertEqual(db.execute('SELECT count(*) FROM l0_programs').fetchone(), (bindings,))

    def read_python_with_opaque_records(self, path, selected, pids):
        pool = Pool().load(path, programs=pids if selected else None, learned=True)
        self.assertEqual(pool.stats()['analyses'], len(pids))
        state = pool.analyze(7).evaluate((3, 4), 1 << 96, stop_variable=0)
        self.assertEqual((state.values, state.steps, state.first_zero, state.terminated),
                         ((0, 7), 1, 1, True))
        return pool

    def read_native_with_opaque_records(self, native, path, selected, pids):
        quoted = json.dumps(path.as_posix())
        if selected:
            roots = ' '.join(f'{pid} - - - -' for pid in pids)
            self.assertEqual(native.request(f'loadselectedlearned {len(pids)} {roots} {quoted}')['loaded'],
                             len(pids))
        else:
            self.assertIs(native.request(f'load {quoted}')['loaded'], True)
        before = native.request('stats')
        ids = {pid: native.request(f'analyze {pid}')['id'] for pid in pids}
        after = native.request('stats')
        self.assertEqual((after['analyses'], after['analysis_hits']),
                         (before['analyses'], before['analysis_hits']+len(pids)))
        identifier = ids[7]
        self.assertEqual(native.request(f'evaluatel0 {identifier} {1 << 96} 0 2 3 4'),
                         {'values': [0, 7], 'steps': 1, 'first_zero': 1, 'terminated': True})

    def test_python_checkpoints_preserve_opaque_future_records(self):
        for selected in (False, True):
            with self.subTest(selected=selected):
                path, future, entries = self.opaque_fixture(selected)
                pool = self.read_python_with_opaque_records(path, selected, (7,))
                pool.analyze(1)
                pool.save(path)
                self.assert_opaque_records(path, future, entries, 2)
                self.read_python_with_opaque_records(path, selected, (7, 1))

    def test_cross_checkpoints_preserve_opaque_future_records(self):
        for selected in (False, True):
            with self.subTest(selected=selected), Native() as native:
                path, future, entries = self.opaque_fixture(selected)
                self.read_native_with_opaque_records(native, path, selected, (7,))
                native.request('analyze 3')
                self.assertEqual(native.request(f'save {json.dumps(path.as_posix())}'), {'saved': True})
                self.assert_opaque_records(path, future, entries, 2)

                pool = self.read_python_with_opaque_records(path, selected, (7, 3))
                pool.analyze(1)
                pool.save(path)
                self.assert_opaque_records(path, future, entries, 3)
                with Native() as reopened:
                    self.read_native_with_opaque_records(reopened, path, selected, (7, 3, 1))


if __name__ == '__main__':
    unittest.main()
