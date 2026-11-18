"""Cross-language persistence of finite reserves, cuts, and pair sign modes."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
import d0_binary as binary
from native_test_paths import test_subprocess_env
from test_d0_sqlite import Native, snapshot
from test_resources import directed, first_zeros, literal, prepared, L0

HERE = Path(__file__).resolve().parents[1]


def fixtures():
    result = []
    for name, raw, initial in directed():
        plan, program, values, _ = prepared(raw, initial)
        result.append((name, plan.pid, program, values))
    # Exactly the same positivity mask, all three invariant-difference signs.
    raw = (((0, 1), (), (2,)), ((2,), (0,), (3,)), ((2,), (1,), (4,)), ((3,), (), (0, 1)), ((4,), (), (0, 1)))
    for i, (a, b) in enumerate(((2, 7), (5, 5), (9, 3))):
        plan, program, values, _ = prepared(raw, {0: a, 1: b, 2: 1, 3: 2, 4: 3})
        result.append(('pair_mode_'+str(i), plan.pid, program, values))
    return result


def knowledge(pool, items):
    answers = []
    for name, number, program, values in items:
        plan = pool.analyze(number, L0)
        assert plan.complete, name
        outputs = tuple(plan.apply(values, t) for t in (1, 2, 17, 31))
        zeros = tuple(plan.first_zero(values, i) for i in range(len(values)))
        assert outputs == tuple(literal(program, values, t) for t in (1, 2, 17, 31)), name
        assert zeros == first_zeros(program, values), name
        answers.append((outputs, zeros))
    return tuple(answers)


def native_knowledge(native, items):
    answers = []
    for name, number, program, values in items:
        meta = native.request(f'analyze {number} 0 - - -')
        assert meta['complete'], name
        text = f'{len(values)} '+ ' '.join(map(str, values))
        outputs = tuple(tuple(native.request(f"applyl0 {meta['id']} {t} {text}")['values']) for t in (1, 2, 17, 31))
        zeros = tuple(native.request(f"firstzeroknown {meta['id']} {i} {text}")['step'] for i in range(len(values)))
        assert outputs == tuple(literal(program, values, t) for t in (1, 2, 17, 31)), name
        assert zeros == first_zeros(program, values), name
        answers.append((outputs, zeros))
    return tuple(answers)


class ResourceSQLiteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=HERE/'build')
        self.path = Path(self.temp.name)/'resources.sqlite3'
        self.items = fixtures()

    def tearDown(self):
        self.temp.cleanup()

    def assert_integrity(self):
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            kinds = dict(db.execute('SELECT kind,COUNT(*) FROM d0_objects GROUP BY kind'))
            self.assertGreater(kinds.get(13, 0), 0)
            self.assertGreater(kinds.get(14, 0), 0)
            self.assertGreater(kinds.get(15, 0), 0)
            slots = dict(db.execute('SELECT slot,COUNT(*) FROM d0_entries GROUP BY slot'))
            self.assertGreater(slots.get(100, 0), 0)
            self.assertGreater(slots.get(101, 0), 0)

    def test_python_snapshot_reuses_recipes_without_sqlite_on_queries(self):
        pool = Pool()
        expected = knowledge(pool, self.items)
        pool.save(self.path)
        self.assert_integrity()
        with patch('components._split', side_effect=AssertionError('saved recipe recooked')):
            restored = Pool(self.path)
            with patch('sqlite3.connect', side_effect=AssertionError('query accessed SQLite')):
                self.assertEqual(knowledge(restored, self.items), expected)
        restored.save(self.path)
        self.assert_integrity()

    def test_python_cpp_python_and_cpp_python_cpp_roundtrips(self):
        pool = Pool()
        expected = knowledge(pool, self.items)
        pool.save(self.path)
        with Native() as native:
            native.request(f'load {self.path}')
            self.assertEqual(native_knowledge(native, self.items), expected)
            native.request(f'save {self.path}')
        restored = Pool(self.path)
        self.assertEqual(knowledge(restored, self.items), expected)
        restored.save(self.path)
        self.assert_integrity()
        other = self.path.with_name('native_first.sqlite3')
        with Native() as native:
            self.assertEqual(native_knowledge(native, self.items), expected)
            native.request(f'save {other}')
        self.assertEqual(knowledge(Pool(other), self.items), expected)
        pool = Pool(other)
        knowledge(pool, self.items)
        pool.save(other)
        with Native() as native:
            native.request(f'load {other}')
            self.assertEqual(native_knowledge(native, self.items), expected)

    def test_fresh_python_process_restores_all_modes_and_quantities(self):
        pool = Pool()
        expected = knowledge(pool, self.items)
        pool.save(self.path)
        script = '''import json,sys
from d0 import Pool
from test_resources_sqlite import fixtures,knowledge
from unittest.mock import patch
items=fixtures()
with patch('components._split',side_effect=AssertionError('recooked saved reduction')):
 p=Pool(sys.argv[1])
 with patch('sqlite3.connect',side_effect=AssertionError('query SQLite access')):
  print(json.dumps(knowledge(p,items)))
'''
        result = subprocess.run([sys.executable, '-B', '-c', script, str(self.path)],
            cwd=HERE, env=test_subprocess_env(), text=True, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), json.loads(json.dumps(expected)))

    def test_deep_exact_operator_powers_survive_both_backends(self):
        from resources import get_operator
        pool = Pool()
        operator = get_operator(pool, pool._identity(1), (((0, 1),),))
        self.assertEqual(operator.square(1200).dot((3,)), ((3,), (3 << 1200,)))
        pool.save(self.path)
        with Native() as native:
            native.request(f'load {self.path}')
            native.request(f'save {self.path}')
        restored = Pool(self.path)
        operator = get_operator(restored, restored._identity(1), (((0, 1),),))
        before = restored.stats()
        self.assertEqual(operator.square(1200).dot((3,)), ((3,), (3 << 1200,)))
        self.assertEqual(restored.stats()['resource_operators'], before['resource_operators'])
        self.assertEqual(restored.stats()['resource_powers'], before['resource_powers'])

    def resource_key_fixture(self):
        from d0_journal import Journal
        from d0_sqlite import checkpoint
        from pid import encode

        rows = (((0,), (), (1,)), ((1, 2), (), (0,)))
        pid = encode(rows, limits=L0)[0]
        pool = Pool()
        pool._journal = Journal(True)
        plan = pool.analyze(pid, L0).parts[0].solver()
        active = 1 << plan.resources[0]
        mask = 1 | active
        plan._edge(mask)
        plan._block(active, (mask,))
        for phase in (0, active):
            plan._block(phase, ())
        self.assertFalse(checkpoint(pool, self.path)['fallback'])
        self.assertEqual(checkpoint(pool, self.path)['facts_visited'], 0)
        return pool, plan, pid, active, mask

    def resource_keys(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {
                slot: {binary.tree_unpack(key) for (key,) in
                       db.execute('SELECT key FROM d0_entries WHERE slot=?', (slot,))}
                for slot in (101, 103)
            }

    def test_resource_runtime_keys_keep_incremental_and_full_sqlite_wire(self):
        pool, plan, pid, active, mask = self.resource_key_fixture()
        self.assertEqual(set(plan.edges), {mask})
        self.assertEqual(set(plan.blocks), {(mask,), 0, active})
        keys = {101: {(active, mask)}, 103: {(active, (mask,)), (0, ()), (active, ())}}
        self.assertEqual(self.resource_keys(), keys)
        pool.save(self.path)
        self.assertEqual(self.resource_keys(), keys)

        restored = Pool(self.path)
        analysis = restored.analyze(pid, L0)
        saved = analysis.parts[0].solver()
        self.assertEqual(set(saved.edges), {mask})
        self.assertEqual(set(saved.blocks), {(mask,), 0, active})
        self.assertEqual(analysis.apply((1, 0, 10), 7), (1, 0, 3))
        self.assertEqual(analysis.first_zero((1, 0, 10), 2), 10)

    def test_resource_phase_is_checked_on_both_wire_keys(self):
        _, _, pid, active, mask = self.resource_key_fixture()
        with Native() as native:
            native.request(f'load {self.path}')
            meta = native.request(f'analyze {pid} 0 - - -')
            identifier = meta['id']
            self.assertEqual(native.request(f'applyl0 {identifier} 7 3 1 0 10')['values'], [1, 0, 3])
            self.assertEqual(native.request(f'firstzeroknown {identifier} 2 3 1 0 10')['step'], 10)
            native.request(f'save {self.path}')
        self.assertIn((active, ()), self.resource_keys()[103])
        reopened = Pool(self.path).analyze(pid, L0)
        self.assertEqual(reopened.apply((1, 0, 10), 7), (1, 0, 3))

        for slot, original, invalid in ((101, (active, mask), (0, mask)),
                                        (103, (active, (mask,)), (0, (mask,))),
                                        (103, (active, ()), (mask, ()))):
            with self.subTest(slot=slot, key=original):
                bad = self.path.with_name(f'wrong-phase-{slot}-{bool(original[1])}.sqlite')
                shutil.copyfile(self.path, bad)
                with closing(sqlite3.connect(bad)) as db:
                    changed = db.execute('UPDATE d0_entries SET key=? WHERE slot=? AND key=?',
                                         (binary.tree_pack(invalid), slot, binary.tree_pack(original)))
                    self.assertEqual(changed.rowcount, 1)
                    db.commit()
                with self.assertRaises(ValueError):
                    Pool(bad)
                with Native() as native:
                    retained = native.matrix(((2,),))
                    self.assertIn('error', native.request(f'load {bad}', allow_error=True))
                    self.assertEqual(native.apply(retained, (3,), 3), (24,))

    def test_corrupt_resource_certificate_is_rejected_by_both_backends(self):
        pool = Pool()
        knowledge(pool, self.items)
        pool.save(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            owner, payload = db.execute('SELECT id,data FROM d0_objects WHERE kind=14 LIMIT 1').fetchone()
            record = list(binary.tree_unpack(payload))
            record[2] = ()  # A resource cover cannot be empty if deltas remain.
            corrupted = binary.tree_pack(tuple(record))
            db.execute('UPDATE d0_objects SET data=?,hash=? WHERE id=?', (corrupted, binary.fingerprint(corrupted), owner))
            db.commit()
        victim = Pool()
        existing = victim.from_matrix(((2,),))
        with self.assertRaises(ValueError):
            victim.load(self.path)
        self.assertEqual(existing.apply((3,), 3), (24,))
        with Native() as native:
            handle = native.matrix(((2,),))
            self.assertIn('error', native.request(f'load {self.path}', allow_error=True))
            self.assertEqual(native.apply(handle, (3,), 3), (24,))

        # A syntactically valid empty resource certificate must not attach to a
        # D0 word. Both readers enforce the owner/strategy relationship.
        wrong_owner_path = self.path.with_name('wrong_owner.sqlite3')
        ordinary = Pool()
        prepared((((0,), (), (1,)),), {0: 3, 1: 0}, ordinary)
        ordinary.save(wrong_owner_path)
        with closing(sqlite3.connect(wrong_owner_path)) as db:
            word_id, = db.execute('SELECT id FROM d0_objects WHERE kind=6').fetchone()
            next_id = db.execute('SELECT MAX(id)+1 FROM d0_objects').fetchone()[0]
            payload = binary.tree_pack((1, word_id, (), (0, 0)))
            db.execute('INSERT INTO d0_objects(id,kind,hash,data) VALUES(?,?,?,?)',
                       (next_id, 14, binary.fingerprint(payload), payload))
            db.commit()
        with self.assertRaises(ValueError):
            Pool(wrong_owner_path)
        with Native() as native:
            self.assertIn('error', native.request(f'load {wrong_owner_path}', allow_error=True))


if __name__ == '__main__':
    unittest.main()
