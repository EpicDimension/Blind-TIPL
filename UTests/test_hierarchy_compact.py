"""Navigation and execution of shared unary call suffixes."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import tempfile
from pathlib import Path
import unittest

from d0 import Pool
from pid import Call
from test_d0_sqlite import BUILD, Native
from test_hierarchy import fixture, literal_hierarchy, native_query


def counter_chain():
    depth = 17
    offsets = [0]
    for i in range(depth):
        offsets.append(offsets[-1]+1+(i % 2))
    leaf = offsets[-1]
    raw = (((leaf, leaf+1), (leaf+2,), (leaf+3,)),)
    for i in reversed(range(depth)):
        timer = offsets[i]
        raw = (Call(((timer,), (), (timer+1,) if i % 2 else ()), raw),)
    initial = []
    for i in range(depth):
        initial.append(1)
        if i % 2:
            initial.append(0)
    initial.extend((3, 5, 1, 0))
    pid, program, values, names = fixture(raw, initial)
    assert names == tuple(range(len(initial)))
    stop = names.index(leaf)
    return pid, values, stop, tuple(1+i % 2 for i in range(depth)), literal_hierarchy(program, values, 1, stop)[0]


class CompactHierarchyTests(unittest.TestCase):
    def check_python(self, root, values, stop, offsets, expected):
        plan, local = root, values
        for offset in offsets:
            child = plan.child(0, 0)
            self.assertEqual(child.header, ((0,), (), (1,) if offset == 2 else ()))
            self.assertEqual(child.local_to_global, tuple(range(offset, len(local))))
            local = child.project(local)
            plan = child.analysis
        self.assertEqual(plan.apply(local, 1), expected[-4:])
        result = root.evaluate(values, 1, stop_variable=stop)
        self.assertEqual((result.values, result.first_zero), (expected, 1))

    def test_mixed_chain_roundtrip(self):
        pid, values, stop, offsets, expected = counter_chain()
        pool = Pool()
        plan = pool.analyze(pid)
        self.check_python(plan, values, stop, offsets, expected)
        with Native() as native, tempfile.TemporaryDirectory(dir=BUILD) as folder:
            python_db = Path(folder)/'python.sqlite3'
            native_db = Path(folder)/'native.sqlite3'
            pool.save(python_db)
            native.request(f'load "{python_db.as_posix()}"')
            root = current = native.request(f'analyze {pid}')['id']
            before = native.request('stats')['child_analyses']
            width = len(values)
            for offset in offsets:
                child = native.request(f'child {current} 0 0')
                self.assertEqual(child['map'], list(range(offset, width)))
                width -= offset
                current = child['id']
            self.assertEqual(native.request('stats')['child_analyses'], before)
            output = native_query(native, 'evaluatel0', root, values, 1, stop)
            self.assertEqual((tuple(output['values']), output['first_zero']), (expected, 1))
            native.request(f'save "{native_db.as_posix()}"')
            restored = Pool().load(native_db)
            before = len(restored._child_plans)
            self.check_python(restored.analyze(pid), values, stop, offsets, expected)
            self.assertEqual(len(restored._child_plans), before)
