"""Regressions for short evaluation that preserves durable child learning."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from sqlite3 import connect

from d0 import Pool
from d0_journal import Journal
from d0_sqlite import checkpoint
from pid import Call
from test_hierarchy import fixture, literal_hierarchy


class PersistibleShortTests(unittest.TestCase):
    def test_leaf_and_unit_timer_are_pure_but_replenished_timer_learns(self):
        child = (((3,), (), (4,)), ((4,), (), (5,)))
        call = Call(((0,), (), (1,)), child)
        leaf = Call(((0,), (), (1,)), (((2,), (), (3,)),))
        cases = (
            ((leaf,), (2, 7, 11, 13), True),
            ((call,), (1, 0, 0, 2, 0, 0), True),
            ((((2,), (), (0,)), call), (1, 0, 1, 2, 0, 0), False),
        )
        build = Path(__file__).resolve().parents[1]
        if build.name != 'short-learned':
            build = build/'build'
        build.mkdir(exist_ok=True)
        for raw, entry, short in cases:
            pid, program, values, _ = fixture(raw, entry)
            for journal in (None, Journal(True)):
                with self.subTest(pid=pid, persistent=journal is not None):
                    pool = Pool()
                    pool._journal = journal
                    plan = pool.analyze(pid)
                    word, = (p.word for p in plan.parts if p.word.calls)
                    with tempfile.TemporaryDirectory(dir=build) as folder:
                        path = Path(folder)/'cache.sqlite'
                        if journal is not None:
                            checkpoint(pool, path)
                        self.assertEqual(plan.apply(values, 1), literal_hierarchy(program, values, 1)[0])
                        self.assertEqual(bool(word._hierarchy_short), short)
                        self.assertEqual(bool(word._hierarchy), not short)
                        self.assertEqual(len(pool._child_plans), 0 if short else 1)
                        for stop in range(len(values)):
                            result = plan.evaluate(values, 1, stop_variable=stop)
                            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                             literal_hierarchy(program, values, 1, stop))
                        if journal is None:
                            pool.save(path)
                        else:
                            saved = checkpoint(pool, path)
                            self.assertEqual(bool(saved['written_bytes']), not short)
                            self.assertEqual(checkpoint(pool, path)['written_bytes'], 0)
                        with closing(connect(path)) as db:
                            self.assertEqual(db.execute('SELECT count(*) FROM d0_entries WHERE slot=82').fetchone(),
                                             (0 if short else 1,))
                        restored = Pool().load(path, programs=[pid])
                        self.assertEqual(len(restored._child_plans), len(pool._child_plans))
                        self.assertEqual(restored.analyze(pid).apply(values, 1), literal_hierarchy(program, values, 1)[0])


if __name__ == '__main__':
    unittest.main()
