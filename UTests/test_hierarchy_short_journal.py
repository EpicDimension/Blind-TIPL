"""Regression checks only for promoting the short tape and its Journal owner."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from d0 import Pool
from d0_journal import Journal, restored_bytes
from pid import Call
from test_hierarchy import SWAP, fixture, literal_hierarchy


class ShortHierarchyJournalTests(unittest.TestCase):
    def test_private_chain_preserves_child_links_in_saved_pool(self):
        rows = (((8,), (), (9,)),)
        for level in reversed(range(8)):
            rows = (Call(((level,), (), ()), rows),)
        pid, program, values, _ = fixture(rows, (1,)*10)
        expected = literal_hierarchy(program, values, 1)[0]
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        for journal in (None, Journal(True)):
            with self.subTest(persistent=journal is not None):
                pool = Pool()
                pool._journal = journal
                self.assertEqual(pool.analyze(pid).apply(values, 1), expected)
                self.assertGreater(pool.stats()['child_plans'], 0)
                with TemporaryDirectory(dir=build) as folder:
                    path = Path(folder)/'chain.sqlite'
                    pool.save(path)
                    restored = Pool().load(path, programs=[pid])
                    self.assertEqual(restored.stats()['child_plans'], pool.stats()['child_plans'])
                    self.assertEqual(restored.analyze(pid).apply(values, 1), expected)

    def test_large_pass_promotes_without_double_accounting(self):
        pid, rows, values, _ = fixture(SWAP, (2, 4, 1, 8))
        short = literal_hierarchy(rows, values, 1)[0]
        long = literal_hierarchy(rows, values, 64)[0]
        for timing in ('same-owner', 'replace-empty', 'replace-snapshot'):
            with self.subTest(timing=timing):
                pool = Pool()
                pool._journal = Journal(False)
                plan = pool.analyze(pid)
                word, = (part.word for part in plan.parts if part.word.calls)
                self.assertEqual(plan.apply(values, 1), short)
                self.assertIsNone(word._hierarchy)
                self.assertTrue(word._hierarchy_short)
                if timing != 'same-owner':
                    pool._journal = Journal(True)
                    if timing == 'replace-snapshot':
                        pool._journal.retained = restored_bytes(pool)

                self.assertEqual(plan.apply(values, 64), long)
                self.assertIsNotNone(word._hierarchy)
                self.assertIsNone(word._hierarchy_short)
                if timing == 'same-owner':
                    control = Pool()
                    control._journal = Journal(False)
                    self.assertEqual(control.analyze(pid).apply(values, 64), long)
                    self.assertEqual(pool._journal.retained, control._journal.retained)
                else:
                    self.assertEqual(pool._journal.retained, restored_bytes(pool))
                self.assertEqual(plan.apply(values, 1), short)


if __name__ == '__main__':
    unittest.main()
