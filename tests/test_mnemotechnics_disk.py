"""Tests for RAM LRU accounting, structural sharing across sublanguages, and SQLite WAL persistence."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import blind_a4 as ba


class MnemotechnicsAndDiskTests(unittest.TestCase):
    def test_ir_sharing_across_sublanguages(self) -> None:
        with ba.Pool() as pool:
            p_l0 = pool.analyze(343, limits=ba.Limits(max_depth=0))
            p_can = pool.analyze(507)
            self.assertEqual(p_l0.ir_hash, p_can.ir_hash)

            res1 = p_l0.evaluate((5,), steps=3, stop_variable=0)
            res2 = p_can.evaluate((5,), steps=3, stop_variable=0)
            self.assertEqual(res1, res2)

            stats = pool.stats()
            # Same underlying IR and matrix reused
            self.assertEqual(stats["ir_entries"], 1)
            self.assertGreaterEqual(stats["matrix_hits"], 1)

    def test_ram_lru_budget_enforced(self) -> None:
        with ba.Pool(max_ram_bytes=4096) as pool:
            for pid in range(1, 120):
                pool.analyze(pid, limits=ba.Limits(max_depth=0))
            st = pool.stats()
            self.assertGreater(st["evictions"], 0)
            self.assertLessEqual(st["tracked_bytes"], 4096 + 1024)

    def test_sqlite_wal_save_and_cold_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "mnemo.sqlite"
            with ba.Pool() as p1:
                a = p1.analyze(7)
                r1 = a.evaluate((3, 4), steps=2, stop_variable=0)
                b = p1.analyze(1771, limits=ba.Limits(max_depth=0))
                r2 = b.evaluate((17, 5, 2, 1)[: b.width], steps=30, stop_variable=0)
                saved = p1.save(db_path)
                self.assertGreaterEqual(saved["written"], 2)

            # Cold second pool loads disk cache and gets identical results
            with ba.Pool() as p2:
                loaded = p2.load(db_path)
                self.assertGreaterEqual(loaded["loaded"], 2)
                st = p2.stats()
                self.assertGreaterEqual(st["disk_loads"], 1)

                a2 = p2.analyze(7)
                self.assertEqual(a2.evaluate((3, 4), steps=2, stop_variable=0), r1)
                b2 = p2.analyze(1771, limits=ba.Limits(max_depth=0))
                self.assertEqual(b2.evaluate((17, 5, 2, 1)[: b2.width], steps=30, stop_variable=0), r2)


if __name__ == "__main__":
    unittest.main()
