"""Independent census classification, compact-map, and cut-zero checks."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
from contextlib import closing
from pathlib import Path
import random
import sqlite3
import subprocess
import tempfile
import unittest

import census_l0 as census
from native_test_paths import native_executable
from pid import Limits, decode, encode


HERE = Path(__file__).resolve().parents[1]
NATIVE = native_executable('census_l0')


def literal(program, values, steps):
    values = list(values)
    for _ in range(steps):
        for source, guard, target in program:
            if all(values[v] for v in guard):
                amount = min(values[v] for v in source)
                for v in source:
                    values[v] -= amount
                for v in target:
                    values[v] += amount
    return tuple(values)


@unittest.skipUnless(NATIVE.is_file(), "census_l0 native driver not compiled")
class CensusTests(unittest.TestCase):
    def test_known_families_and_boundary(self):
        pids = [1, 1771, 1879, 2402, 2420, 4693, 5990, 145609,
                (1 << 24)-1, 1 << 24, (1 << 32)-(1 << 24), (1 << 32)-1]
        records = census.inspect_native(NATIVE, pids)
        self.assertEqual(records, [census.reference(pid) for pid in pids])
        by_pid = {record["pid"]: record for record in records}
        self.assertEqual(by_pid[1771]["components"]["resources"], 1)
        self.assertEqual(by_pid[4693]["components"]["reduced"], 1)
        self.assertEqual(by_pid[5990]["components"]["reduced"], 1)
        self.assertEqual(by_pid[145609]["components"]["reduced"], 1)

    def test_finite_reserve_is_broader_than_both_source_closure(self):
        # e -> b; delta(a,b) -> c; c -> a. b has one finite producer,
        # while a circulates. The full delta is outside the both-source closure.
        program = (((0,), (), (1,)), ((2, 1), (), (3,)), ((3,), (), (2,)))
        pid, _ = encode(program, limits=Limits(max_depth=0))
        expected = census.reference(pid)
        self.assertEqual(expected["components"]["resources"], 1)
        self.assertEqual(expected["code"], 2)
        self.assertEqual(census.inspect_native(NATIVE, [pid])[0], expected)

    def test_external_cycle_does_not_imply_delta_self_feedback(self):
        program = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2, 3), (), (4,)))
        pid, _ = encode(program, limits=Limits(max_depth=0))
        record = census.inspect_native(NATIVE, [pid])[0]
        self.assertEqual(record["components"]["resources"], 1)
        self.assertEqual(record, census.reference(pid))

    def test_maps_count_tail_slots_and_sqlite_one_byte_queries(self):
        with tempfile.TemporaryDirectory(dir=HERE/"build") as temp:
            temp = Path(temp)
            database = temp/"census.sqlite3"
            for start, stop in ((1, 10002), ((1 << 32)-4097, 1 << 32)):
                report_path, map_path = temp/"report.json", temp/"map.bin"
                subprocess.run([str(NATIVE), str(start), str(stop),
                    str(report_path), str(map_path)], check=True, capture_output=True)
                report = json.loads(report_path.read_text())
                mapping = map_path.read_bytes()
                census.check_report(report, mapping)
                census.store(database, report, mapping)
                rng = random.Random(start)
                for pid in [start, stop-1]+[rng.randrange(start, stop) for _ in range(50)]:
                    code = census.reference(pid)["code"]
                    expected = "complete" if code < 3 else "partial" if code == 3 else "pending"
                    self.assertEqual(census.query(database, pid)["status"], expected)
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM census_l0_ranges").fetchone()[0], 2)
            with self.assertRaisesRegex(ValueError, "outside"):
                census.query(database, 1 << 24)

    def test_cut_zero_removal_preserves_arithmetic_with_guards(self):
        rng = random.Random(2420145609)
        count = 0
        for _ in range(2000):
            pid = rng.randrange(1, 1 << 32)
            program = decode(pid, limits=Limits(max_depth=0))
            reduced, _ = census.remove_dead_rows(program)
            if reduced == program:
                continue
            width = max(v for row in program for role in row for v in role)+1
            for _ in range(8):
                values = [rng.randrange(0, 6) for _ in range(width)]
                self.assertEqual(literal(program, values, 5), literal(reduced, values, 5))
                count += 1
        self.assertGreater(count, 100)

    def test_census_coexists_with_an_initialized_engine_snapshot(self):
        from d0 import Pool
        with tempfile.TemporaryDirectory(dir=HERE/"build") as temp:
            temp = Path(temp)
            database = temp/"shared.sqlite3"
            pool = Pool()
            self.assertEqual(pool.from_matrix(((2, 1), (0, 1))).apply((3, 5), 5), (251, 5))
            pool.save(database)  # Engine initializes its own format first.
            report_path, map_path = temp/"report.json", temp/"map.bin"
            subprocess.run([str(NATIVE), "1", "4097", str(report_path), str(map_path)],
                check=True, capture_output=True)
            report, mapping = json.loads(report_path.read_text()), map_path.read_bytes()
            census.store(database, report, mapping)
            before = census.query(database, 1771)
            restored = Pool(database)
            self.assertEqual(restored.from_matrix(((2, 1), (0, 1))).apply((3, 5), 5), (251, 5))
            restored.save(database)
            self.assertEqual(census.query(database, 1771), before)
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute("SELECT map_2bit FROM census_l0_ranges").fetchone()[0], mapping)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")


if __name__ == "__main__":
    unittest.main()
