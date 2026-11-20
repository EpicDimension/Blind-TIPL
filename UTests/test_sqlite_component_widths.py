"""The SQLite readers reject widths unsupported by their word or recipe."""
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
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_binary import tree_pack, tree_unpack
from native_test_paths import BUILD
from pid import Call, Limits, encode
from test_d0_sqlite import Native, fingerprint


WRONG_WIDTH = 1 << 18
FLAT = Limits(max_depth=0)
DELTA = (((0, 1), (), (2,)),)
NESTED = (Call(((0,), (), (1,)), (((2,), (), (3,)),)),)
CASES = (
    (6, DELTA, FLAT, (3, 5, 7), (0, 2, 10)),
    (7, DELTA, FLAT, (3, 5, 7), (0, 2, 10)),
    (8, NESTED, Limits(), (3, 5, 7, 11), (0, 8, 0, 18)),
)


class ComponentWidthTests(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=BUILD, prefix='component-width-')
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def fixture(self, kind, rows, limits):
        pid, _ = encode(rows, limits=limits)
        good = self.folder/f'good-{kind}.sqlite3'
        forged = self.folder/f'forged-{kind}.sqlite3'
        pool = Pool()
        pool.analyze(pid, limits)
        pool.save(good)
        shutil.copyfile(good, forged)
        with closing(sqlite3.connect(forged)) as db, db:
            (entry,) = db.execute('SELECT id,data FROM d0_objects WHERE kind=?', (kind,)).fetchall()
            owner, previous = entry
            version, _, syntax = tree_unpack(previous)
            changed = tree_pack((version, WRONG_WIDTH, syntax))
            db.execute('UPDATE d0_objects SET data=?,hash=? WHERE id=?',
                       (changed, fingerprint(changed), owner))
        return pid, good, forged

    def test_python_rejects_forged_width_before_dense_coordinates(self):
        def checked_range(*args):
            if args == (WRONG_WIDTH,):
                raise AssertionError('enumerated all coordinates of an invalid width')
            return range(*args)

        for kind, rows, limits, values, answer in CASES:
            pid, good, forged = self.fixture(kind, rows, limits)
            error = 'missing coordinates' if kind == 7 else 'word variables must fill its width'
            for selected in (False, True):
                with self.subTest(kind=kind, selected=selected):
                    programs = [(pid, limits)] if selected else None
                    pool = Pool()
                    before = pool.stats()
                    with patch('components.range', checked_range, create=True):
                        with self.assertRaisesRegex(ValueError, error):
                            pool.load(forged, programs=programs)
                    self.assertEqual(pool.stats(), before)
                    pool.load(good, programs=programs)
                    self.assertEqual(pool.analyze(pid, limits).evaluate(values, 5, stop_variable=0).values,
                                     answer)

    def test_gmp_rejects_forged_width_and_allows_reopening(self):
        for kind, rows, limits, values, answer in CASES:
            pid, good, forged = self.fixture(kind, rows, limits)
            error = ('component recipe width exceeds its mapped coordinates' if kind == 7 else
                     'component word width exceeds its event operands')
            request = f'{pid} {"0" if limits == FLAT else "-"} - - -'
            for selected in (False, True):
                with self.subTest(kind=kind, selected=selected), Native() as native:
                    command = 'loadselectedlearned 1 ' + request if selected else 'load'
                    before = native.request('stats')
                    rejected = native.request(f'{command} {json.dumps(forged.as_posix())}', allow_error=True)
                    self.assertEqual(rejected, {'error': error, 'error_kind': 'invalid_cache_data'})
                    self.assertEqual(native.request('stats'), before)
                    native.request(f'{command} {json.dumps(good.as_posix())}')
                    identifier = native.request('analyze ' + request)['id']
                    vector = ' '.join(map(str, (len(values), *values)))
                    self.assertEqual(native.request(f'evaluatel0 {identifier} 5 0 {vector}'),
                                     {'values': list(answer), 'steps': 1, 'first_zero': 1,
                                      'terminated': True})


if __name__ == '__main__':
    unittest.main()
