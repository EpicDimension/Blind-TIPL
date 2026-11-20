"""Guard object structure and foreign-owner compatibility in the native loader."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool
from d0_binary import fingerprint, tree_pack, tree_unpack
from pid import encode
from test_d0_sqlite import Native, database
from test_hierarchy import native_query


ROWS = (((0,), (1, 2), (3, 4)),)
PID = encode(ROWS)[0]
VALUES = (5, 1, 1, 0, 0)


class NativeGuardStructure(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        directory = TemporaryDirectory(dir=build)
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def seed(self, name):
        path = self.directory/name
        pool = Pool()
        pool.cook(PID).apply(VALUES, 2)
        pool.analyze(PID).evaluate(VALUES, 2, stop_variable=0)
        pool.save(path)
        return path

    def check_guard(self, native):
        handle = native.request(f'analyze {PID} - - - -')['id']
        result = native_query(native, 'evaluatel0', handle, VALUES, 2, 0)
        self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                          result['terminated']), ((0, 1, 1, 5, 5), 1, 1, True))

    def test_guard_shape_is_checked_for_every_load(self):
        good = self.seed('valid.sqlite')
        malformed = (
            (6, ROWS, 'invalid guarded program width'),
            (5, (((0,), (1,), (3, 4)),), 'invalid guarded program width'),
            (3, (((0,), (), (1, 2)),), 'guarded program has no guard'),
        )
        for n, (width, rows, message) in enumerate(malformed):
            path = self.seed(f'inconsistent-{n}.sqlite')
            with database(path) as connection:
                objects = connection.execute('SELECT id,data FROM d0_objects WHERE kind=5').fetchall()
                self.assertTrue(objects)
                for owner, identity in objects:
                    version, _, _ = tree_unpack(identity)
                    payload = tree_pack((version, width, rows))
                    connection.execute('UPDATE d0_objects SET hash=?,data=? WHERE id=?',
                                       (fingerprint(payload), payload, owner))
            for request in ('load', f'loadselected 1 {PID} - - - -',
                            f'loadselectedlearned 1 {PID} - - - -'):
                with self.subTest(width=width, request=request), Native('--in-process') as native:
                    rejected = native.request(f'{request} {path}', allow_error=True)
                    self.assertIn(message, rejected['error'])
                    self.assertEqual(native.request('stats')['handles'], 0)
                    native.request(f'{request} {good}')
                    self.check_guard(native)

    def test_native_keeps_foreign_owners_and_rejects_incompatible_links(self):
        path = self.seed('foreign.sqlite')
        with database(path) as connection:
            owner = connection.execute('SELECT max(id)+1 FROM d0_objects').fetchone()[0]
            object_row = (owner, 99, b'foreign digest', b'foreign data')
            entry_row = (owner, 140, b'foreign key', b'foreign entry')
            connection.execute('INSERT INTO d0_objects VALUES(?,?,?,?)', object_row)
            connection.execute('INSERT INTO d0_entries VALUES(?,?,?,?)', entry_row)
        with Native('--in-process') as native:
            native.request(f'load {path}')
            self.check_guard(native)
            native.request(f'save {path}')
        learned_request = f'loadselectedlearned 1 {PID} - - - - {path}'
        with Native('--in-process') as native:
            native.request(learned_request)
            self.check_guard(native)
        with database(path) as connection:
            self.assertEqual(connection.execute('SELECT * FROM d0_objects WHERE id=?',
                                                (owner,)).fetchone(), object_row)
            self.assertEqual(connection.execute('SELECT * FROM d0_entries WHERE owner=?',
                                                (owner,)).fetchone(), entry_row)
            guard, snapshot = connection.execute(
                'SELECT owner,value FROM d0_entries WHERE slot=80').fetchone()
            record = list(tree_unpack(snapshot))
            states = list(record[4])
            leaf = next(i for i, state in enumerate(states) if state[5] is not None)
            states[leaf] = states[leaf][:5]+(owner,)+states[leaf][6:]
            record[4] = tuple(states)
            connection.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=80',
                               (tree_pack(tuple(record)), guard))
        with Native('--in-process') as native:
            error = native.request(learned_request, allow_error=True)
            self.assertEqual(error, {'error': 'invalid selected learned object'})
            self.assertEqual(native.request('stats')['handles'], 0)
        with database(path) as connection:
            connection.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=80',
                               (snapshot, guard))
            orphan = owner+1
            connection.execute('INSERT INTO d0_entries VALUES(?,?,?,?)',
                               (orphan, 140, b'', b''))
        with Native('--in-process') as native:
            self.assertIn('error', native.request(f'load {path}', allow_error=True))
            self.assertEqual(native.request('stats')['handles'], 0)
        with database(path) as connection:
            connection.execute('DELETE FROM d0_entries WHERE owner=?', (orphan,))
            connection.execute('UPDATE d0_guard_programs SET value=?', (owner,))
        with Native('--in-process') as native:
            self.assertIn('missing guarded prepared program',
                          native.request(f'load {path}', allow_error=True)['error'])
            self.assertEqual(native.request(f'loadselected 1 {PID} - - - - {path}', allow_error=True),
                             {'error': 'invalid selected structural object'})

    def test_learned_guard_identity_precedes_snapshot_parsing(self):
        path = self.seed('identity-before-snapshot.sqlite')
        with database(path) as connection:
            self.assertGreater(connection.execute(
                'UPDATE d0_entries SET value=? WHERE slot=80', (b'\x03',)).rowcount, 0)
            payload = tree_pack((1, 6, ROWS))
            self.assertGreater(connection.execute(
                'UPDATE d0_objects SET hash=?,data=? WHERE kind=5',
                (fingerprint(payload), payload)).rowcount, 0)
        with Native('--in-process') as native:
            error = native.request(f'loadselectedlearned 1 {PID} - - - - {path}', allow_error=True)
            self.assertIn('invalid guarded program width', error['error'])
            self.assertEqual(native.request('stats')['handles'], 0)

    def test_native_query_budget_does_not_restrict_restored_guard(self):
        rows = (((0,), (1,), (2, 3)), ((2,), (), (0,)), ((3,), (), (0,)))
        pid = encode(rows)[0]
        values = (1, 1, 0, 0)
        pool = Pool()
        self.assertEqual(pool.cook(pid).apply(values, 12), (4096, 1, 0, 0))
        path = self.directory/'guard-budget.sqlite'
        pool.save(path)
        for request in ('load', f'loadselectedlearned 1 {pid} - - - -'):
            with self.subTest(request=request), Native('--in-process', '--max-bits', '8') as native:
                native.request(f'{request} {path}')
                handle = native.request(f'analyze {pid} - - - -')['id']
                result = native_query(native, 'evaluatel0', handle, values, 1, 1)
                self.assertEqual(tuple(result['values']), (2, 1, 0, 0))
                refused = native.request(f'evaluatel0 {handle} 12 1 4 1 1 0 0', allow_error=True)
                self.assertIn('limite numerico', refused['error'])


if __name__ == '__main__':
    unittest.main()
