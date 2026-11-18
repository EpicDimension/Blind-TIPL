"""Public Python/GMP snapshots, shared supports and corrupted certificates."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import tempfile
import unittest

import d0_binary as binary
from d0 import Pool
from benchmark_feedback_plan import fixtures, prepare, L0
from test_d0_sqlite import Native, database

HERE = Path(__file__).resolve().parents[1]


def cases():
    for name, strategy, raw, initial, t, stop in fixtures():
        if strategy in ('prefix', 'pair', 'return'):
            number, program, values, labels = prepare(raw, initial)
            yield name, number, values, t


def warm(pool, items):
    answers = []
    for name, pid, values, t in items:
        plan = pool.analyze(pid, L0)
        answers.append((plan.apply(values, t), tuple(plan.first_zero(values, v) for v in range(len(values)))))
    return answers


def native_answers(native, items):
    answers = []
    for name, pid, values, t in items:
        plan = native.request(f'analyze {pid} 0 - - -')
        if not plan['complete']:
            raise AssertionError((name, 'pending native recipe'))
        text = str(len(values))+' '+' '.join(map(str, values)); identifier = plan['id']
        result = tuple(native.request(f'applyl0 {identifier} {t} {text}')['values'])
        zeros = tuple(native.request(f'firstzeroknown {identifier} {v} {text}')['step'] for v in range(len(values)))
        answers.append((result, zeros))
    return answers


class FeedbackSQLite(unittest.TestCase):
    def test_full_snapshot_both_directions_and_new_file(self):
        items = tuple(cases()); pool = Pool(); expected = warm(pool, items)
        with tempfile.TemporaryDirectory(dir=HERE/'build') as root:
            root = Path(root); first, second = root/'python.sqlite', root/'native.sqlite'
            pool.save(first)
            with Native() as native:
                native.request('load '+str(first))
                self.assertEqual(native_answers(native, items), expected)
                before = native.request('stats')
                native.request('save '+str(second))
                after = native.request('stats')
                for key in ('matrices', 'supports', 'nodes', 'words', 'recipes', 'resource_operators'):
                    self.assertEqual(after[key], before[key], ('save grows RAM', key))
                native.request('save '+str(first))
            for path in (first, second):
                restored = Pool(); restored.load(path)
                self.assertEqual(warm(restored, items), expected)
                for plan in getattr(restored, '_extension_plans', {}).values():
                    self.assertIs(plan.word.pool, restored)
                restored.save(path)
                self.assertEqual(restored.save(path)['written_entries'], 0)
            with Native() as native:
                self.assertEqual(native_answers(native, items), expected)
                before = native.request('stats')
                native.request('save '+str(second))
                after = native.request('stats')
                for key in ('matrices', 'supports', 'nodes', 'words', 'recipes', 'resource_operators'):
                    self.assertEqual(after[key], before[key], ('first save grows RAM', key))
            restored = Pool(); restored.load(second)
            self.assertEqual(warm(restored, items), expected)

    def test_corrupt_shared_support_and_certificate_are_atomic(self):
        items = tuple(cases()); pool = Pool(); warm(pool, items)
        with tempfile.TemporaryDirectory(dir=HERE/'build') as root:
            for what in ('support', 'certificate'):
                with self.subTest(what=what):
                    path = Path(root)/(what+'.sqlite'); pool.save(path)
                    with database(path) as db:
                        if what == 'support':
                            owner, key, payload = db.execute('SELECT owner,key,value FROM d0_entries WHERE slot=129 LIMIT 1').fetchone()
                            columns = binary.tree_unpack(payload)
                            changed = (columns[0] ^ 1,)+columns[1:]
                            db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=129 AND key=?', (binary.tree_pack(changed), owner, key))
                        else:
                            owner, payload = next((i, b) for i, b in db.execute('SELECT id,data FROM d0_objects WHERE kind=16') if binary.tree_unpack(b)[2] == 3)
                            version, wid, tag, spec = binary.tree_unpack(payload)
                            # Width stays well formed but disagrees with the Word.
                            changed = (spec[0], spec[1], spec[2]+1, spec[3], spec[4])
                            payload = binary.tree_pack((version, wid, tag, changed))
                            db.execute('UPDATE d0_objects SET data=?,hash=? WHERE id=?', (payload, binary.fingerprint(payload), owner))
                    empty = Pool()
                    with self.assertRaises(ValueError):
                        empty.load(path)
                    self.assertEqual(empty.stats()['words'], 0)
                    with Native() as native:
                        result = native.request('load '+str(path), allow_error=True)
                        self.assertIn('error', result)
                        self.assertEqual(native.request('stats')['words'], 0)


if __name__ == '__main__':
    unittest.main()
