"""Hot structural summaries survive SQLite without repeating their work."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import d0
import d0_binary as binary
import d0_hot
import finite_d0
from d0 import Pool
from native_test_paths import test_subprocess_env
from test_d0_guarded import literal, mask_of
from test_d0_guarded_sqlite import cached_product_only, numerical_objects, plan_entries
from test_d0_sqlite import Native, database, snapshot
from test_finite_d0 import L0D0, cook_case
from test_finite_d0_sqlite import assert_native_warm, durable
from test_hot_d0 import (DENSE_FINITE, FANOUT_PREFIX, GROWING, NILPOTENT,
                         TRANSIENT, cases)


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE/"build"
MATRICES = (TRANSIENT, NILPOTENT, GROWING, FANOUT_PREFIX)
PARTIAL = ((0, 0, 0), (2, 0, 0), (0, 3, 1))
COUNTS = (0, 1, 2, 3, 14, 31, 143)


def programs():
    result = []
    for name, raw, original in cases()+[("dense", DENSE_FINITE, {0: 2, 1: 3, 2: 5, 3: 7, 4: 1})]:
        engine, _, values, _ = cook_case(raw, original)
        result.append((name, engine.pid, values))
    return tuple(result)


def hot_knowledge(pool, items=None):
    answers = []
    for raw in MATRICES:
        engine = pool.from_matrix(raw)
        values = tuple(2**129+i for i in range(len(raw)))
        answers.append(tuple(engine.apply(values, count) for count in COUNTS))
    for name, pid, values in programs() if items is None else items:
        engine = pool.cook(pid, L0D0)
        initial = mask_of(values)
        # Populate cached answers before long numeric queries, just as a
        # termination-aware client does.
        zeros = tuple(engine.first_zero(initial, v) for v in range(engine.width))
        counts = COUNTS if name == "dense" else COUNTS+(10**100+23,)
        answers.append((zeros, tuple(engine.apply(values, count) for count in counts)))
    d0_hot.transient(pool._matrix(PARTIAL), 1)
    return answers


def native_knowledge(native, items=None):
    answers = []
    for raw in MATRICES:
        handle = native.matrix(raw)
        values = tuple(2**129+i for i in range(len(raw)))
        answers.append(tuple(native.apply(handle, values, count) for count in COUNTS))
    for name, pid, values in programs() if items is None else items:
        handle = native.request(f"cook {pid} 0 0 - -")["id"]
        initial = mask_of(values)
        zeros = tuple(native.request(f"firstzero {handle} {initial} {v}")["step"]
                      for v in range(len(values)))
        counts = COUNTS if name == "dense" else COUNTS+(10**100+23,)
        answers.append((zeros, tuple(native.apply(handle, values, count) for count in counts)))
    return answers


def hot_inventory(pool):
    result = durable(pool)
    result["transient"] = tuple(sorted((matrix.size, data[0], len(data[1]), data[3] is not None)
        for matrix in pool._matrices.values() if (data := matrix.transient) is not None and data[0]))
    result["fusion"] = tuple(sorted((plan.width, len(plan.fusions),
        sum(value is not None for value in plan.fusions.values()), len(plan.zeros))
        for plan in pool._finite.values()))
    return result


def hot_entries(path):
    with database(path) as connection:
        objects = {identifier: (kind, bytes(data)) for identifier, kind, data in
                   connection.execute("SELECT id,kind,data FROM d0_objects")}
        records = connection.execute("SELECT owner,slot,key,value FROM d0_entries WHERE slot IN (90,91,94)").fetchall()
    result = set()
    for owner, slot, key, value in records:
        record = binary.tree_unpack(bytes(value))
        if slot == 90:
            version, length, indices, kernel, rows = record
            owner = objects[owner]
            record = version, length, indices, None if kernel is None else objects[kernel], rows
        else:
            word = binary.tree_unpack(objects[owner][1])[1]
            owner = objects[word]
            if slot == 91 and record is not None:
                version, entries, pred = record
                record = version, tuple((part, mask, active, objects[matrix])
                    for part, mask, active, matrix in entries), pred
        result.add((owner, slot, bytes(key), record))
    return result


def all_facts(path):
    """Normalize every typed reference, including guarded graph table indices."""
    with database(path) as connection:
        objects = {identifier: (kind, bytes(data)) for identifier, kind, data in
                   connection.execute("SELECT id,kind,data FROM d0_objects")}
        records = connection.execute("SELECT owner,slot,key,value FROM d0_entries").fetchall()
        tables = {name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        bindings = [(name, bytes(key), identifier) for name in
            ("d0_programs", "d0_guard_programs", "l0_programs") if name in tables
            for key, identifier in connection.execute("SELECT key,value FROM "+name)]
    def reference(identifier):
        kind, data = objects[identifier]
        reader = binary.Reader(data)
        if kind == 3:
            width, count = reader.u(), reader.u()
            result = width, tuple(reader.u() for _ in range(count)), reference(reader.u()), reference(reader.u())
            reader.end()
        elif kind == 4:
            support, count = reference(reader.u()), reader.u()
            result = support, tuple(reader.n() for _ in range(count)); reader.end()
        elif kind == 7:
            version, width, parts = binary.tree_unpack(data)
            result = version, width, tuple((reference(word), mapping) for word, mapping in parts)
        elif kind in (9, 10):
            record = binary.tree_unpack(data)
            result = (record[0], reference(record[1]), None if record[2] is None else reference(record[2]))+record[3:]
        else:
            result = data
        return kind, result
    def uint_reference(data):
        reader = binary.Reader(data); result = reference(reader.u()); reader.end(); return result
    facts = {(reference(identifier), "object") for identifier in objects}
    facts.update((name, key, reference(identifier)) for name, key, identifier in bindings)
    for owner, slot, key, value in records:
        key, value = bytes(key), bytes(value)
        if slot in (1, 2, 7, 8, 81):
            if slot == 7: key = uint_reference(key)
            value = uint_reference(value)
        elif slot == 5:
            reader = binary.Reader(value)
            value = reader.n(), reader.u(), reference(reader.u()), reader.u(); reader.end()
        elif slot in (32, 65):
            reader = binary.Reader(value)
            value = tuple(reader.u() for _ in range(reader.u())), reference(reader.u()); reader.end()
        elif slot == 80:
            version, root, rows, regions, states, resolved, cycles, nodes, zeros, products, aliases = binary.tree_unpack(value)
            identities = tuple((s[0], rows[s[1]], regions[s[2]]) for s in states)
            value = (version, None if root is None else identities[root], frozenset(rows), frozenset(regions),
                frozenset((identities[i], None if s[3] is None else identities[s[3]],
                    None if s[4] is None else identities[s[4]], None if s[5] is None else reference(s[5]), s[6])
                    for i, s in enumerate(states)), frozenset((mask, identities[state]) for mask, state in resolved),
                frozenset(cycles), frozenset((mask, successor, distance, cycles[cycle], phase)
                    for mask, successor, distance, cycle, phase in nodes), frozenset(zeros),
                frozenset((mask, steps, reference(matrix)) for mask, steps, matrix in products),
                frozenset((pc, rows[row], regions[region], identities[target]) for pc, row, region, target in aliases))
        elif slot == 82:
            version, entries = binary.tree_unpack(value)
            value = version, tuple((index, reference(recipe), mapping) for index, recipe, mapping in entries)
        elif slot == 88:
            count, mask, matrix = binary.tree_unpack(value); value = count, mask, reference(matrix)
        elif slot == 90:
            version, count, indices, matrix, rows = binary.tree_unpack(value)
            value = version, count, indices, None if matrix is None else reference(matrix), rows
        elif slot == 91:
            record = binary.tree_unpack(value)
            value = None if record is None else (record[0], tuple((part, mask, indices, reference(matrix))
                for part, mask, indices, matrix in record[1]), record[2])
        facts.add((reference(owner), slot, key, value))
    return facts


def structural_inventory(pool):
    result = hot_inventory(pool)
    result.pop("matrices")
    return result


def assert_hot_native_warm(before, after, numeric=False, adapting=False):
    assert_native_warm(before, after)
    fields = ("finite_fusions", "finite_zeros", "gather_graphs")
    if not adapting:
        fields += ("transient_plans", "transient_rows")
    for name in fields+(("matrices",) if numeric else ()):
        if before[name] != after[name]:
            raise AssertionError((name, before[name], after[name]))


def broken_records(source):
    """Only malformed structure; restoration need not recompute numeric proofs."""
    modes = ("transient_tag", "transient_depth", "transient_indices", "transient_kernel",
             "transient_partial", "transient_row_empty", "transient_column", "transient_coefficient",
             "fusion_tag", "fusion_part", "fusion_local", "fusion_active", "fusion_matrix",
             "fusion_pred_width", "fusion_pred_source", "fusion_pred_fanout",
             "zero_mask", "zero_variable", "zero_negative", "zero_false_initial")
    for mode in modes:
        target = source.with_name(mode+".sqlite3")
        shutil.copyfile(source, target)
        with database(target) as connection:
            slot = 90 if mode.startswith("transient") else 91 if mode.startswith("fusion") else 94
            records = connection.execute("SELECT owner,key,value FROM d0_entries WHERE slot=?", (slot,)).fetchall()
            if slot == 90:
                owner, key, value = next(row for row in records
                    if (record := binary.tree_unpack(bytes(row[2])))[2] and record[4] is not None)
            elif slot == 91:
                owner, key, value = next(row for row in records
                    if (record := binary.tree_unpack(bytes(row[2]))) is not None and record[1])
            else:
                owner, key, value = records[0]
            record = binary.tree_unpack(bytes(value))
            if mode.startswith("transient"):
                record = list(record)
                if mode == "transient_tag": record[0] = 2
                elif mode == "transient_depth": record[1] += 1
                elif mode == "transient_indices": record[2] = record[2]+record[2][:1]
                elif mode == "transient_kernel": record[3] = 10**9
                elif mode == "transient_partial": record[4] = None
                else:
                    rows = list(record[4])
                    if mode == "transient_row_empty": rows[0] = ()
                    elif mode == "transient_column": rows[0] = ((10**9, 1),)
                    else: rows[0] = ((rows[0][0][0], 0),)
                    record[4] = tuple(rows)
                replacement = tuple(record)
            elif mode.startswith("fusion"):
                record = list(record)
                if mode == "fusion_tag": record[0] = 2
                elif mode.startswith("fusion_pred"):
                    predecessor = list(record[2])
                    if mode == "fusion_pred_width": predecessor.append(-1)
                    elif mode == "fusion_pred_source": predecessor[0] = len(predecessor)
                    else: predecessor[0] = predecessor[1] = 0
                    record[2] = tuple(predecessor)
                else:
                    blocks = list(record[1]); block = list(blocks[0])
                    if mode == "fusion_part": block[0] = 10**9
                    elif mode == "fusion_local": block[1] = 1 << 10000
                    elif mode == "fusion_active": block[2] = (10**9,)
                    else: block[3] = 10**9
                    blocks[0] = tuple(block); record[1] = tuple(blocks)
                replacement = tuple(record)
            else:
                decoded = list(binary.tree_unpack(bytes(key)))
                if mode in ("zero_mask", "zero_variable"):
                    decoded[0 if mode == "zero_mask" else 1] = 1 << 10000
                    connection.execute("UPDATE d0_entries SET key=? WHERE owner=? AND slot=? AND key=?",
                                       (binary.tree_pack(tuple(decoded)), owner, slot, key))
                else:
                    replacement = -1 if mode == "zero_negative" else 0
            if mode not in ("zero_mask", "zero_variable"):
                connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=? AND key=?",
                                   (binary.tree_pack(replacement), owner, slot, key))
        yield mode, target


class _Snapshot(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=BUILD, prefix="hot SQLite ")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/"knowledge.sqlite3"


class HotD0SQLiteTests(_Snapshot):
    def test_restored_fusions_serve_new_horizons_without_query_operators(self):
        pool, requests = Pool(), []
        for name, raw, original in cases():
            if name not in ("CRT3_5", "CRT11_13", "NEVER"):
                continue
            engine, program, values, _ = cook_case(raw, original, pool)
            engine.apply(values, 10**100+23)
            requests.append((engine.pid, program, values))
        pool.save(self.path)
        restored = Pool().load(self.path); before = hot_inventory(restored)
        with patch.object(d0._Matrix, "power", side_effect=AssertionError("restored fusion built query powers")), \
                patch.object(d0._Matrix, "product", side_effect=AssertionError("restored fusion composed query matrices")), \
                patch.object(finite_d0.FinitePlan, "_find_event", side_effect=AssertionError("restored fusion replayed event")), \
                patch.object(finite_d0.FinitePlan, "_link_matrix", side_effect=AssertionError("restored fusion replayed prefix")):
            for pid, program, values in requests:
                engine = restored.cook(pid, L0D0)
                for count in range(200, 240):
                    self.assertEqual(engine.apply(values, count), literal(program, values, count))
        self.assertEqual(hot_inventory(restored), before)

    def test_fresh_process_hot_queries_need_no_products_events_or_compilation(self):
        pool, items = Pool(), programs()
        expected = hot_knowledge(pool, items)
        pool.save(self.path)
        script = r'''
import json,sys
from unittest.mock import patch
import components,d0,d0_guarded,finite_d0
from test_d0_guarded_sqlite import cached_product_only
from test_hot_d0_sqlite import hot_knowledge,hot_inventory,programs
items=programs()
def forbidden(*a,**kw): raise AssertionError('saved hot work replayed')
with patch.object(components,'_split',forbidden),patch.object(components,'_normalize',forbidden),patch.object(d0.Pool,'_cook_rows',forbidden),patch.object(finite_d0.FinitePlan,'_find_event',forbidden),patch.object(finite_d0.FinitePlan,'_link_matrix',forbidden),patch.object(d0.Support,'successor',forbidden),patch.object(d0_guarded.Flow,'successor',forbidden),patch.object(d0._Matrix,'product',cached_product_only):
 pool=d0.Pool().load(sys.argv[1]); before=hot_inventory(pool)
 with patch('sqlite3.connect',forbidden): actual=hot_knowledge(pool,items)
 assert hot_inventory(pool)==before,(before,hot_inventory(pool))
 print(json.dumps(actual))
'''
        result = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)],
            cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-10000:])
        self.assertEqual(json.loads(result.stdout), json.loads(json.dumps(expected)))

    def test_wire_carries_complete_partial_nilpotent_fusion_and_zero_records(self):
        pool = Pool(); expected = hot_knowledge(pool)
        pool.save(self.path)
        with database(self.path) as connection:
            records = [binary.tree_unpack(bytes(value)) for value, in connection.execute(
                "SELECT value FROM d0_entries WHERE slot=90")]
            self.assertTrue(any(row[2] and row[3] is None and row[4] is None for row in records))
            self.assertTrue(any(not row[2] and row[3] is None and row[4] == () for row in records))
            self.assertTrue(any(row[2] and row[3] is not None and row[4] for row in records))
            fusions = [binary.tree_unpack(bytes(value)) for value, in connection.execute(
                "SELECT value FROM d0_entries WHERE slot=91")]
            self.assertIn(None, fusions)
            self.assertTrue(any(value is not None for value in fusions))
            self.assertGreater(connection.execute("SELECT count(*) FROM d0_entries WHERE slot=94").fetchone()[0], 0)
        restored = Pool().load(self.path); before = hot_inventory(restored)
        self.assertEqual(hot_knowledge(restored), expected)
        self.assertEqual(hot_inventory(restored), before)
        target = self.path.with_name("copy.sqlite3"); restored.save(target)
        self.assertEqual(numerical_objects(target), numerical_objects(self.path))
        self.assertEqual(plan_entries(target, (7, 8, 32, 64, 65)),
                         plan_entries(self.path, (7, 8, 32, 64, 65)))
        self.assertEqual(hot_entries(target), hot_entries(self.path))

    def test_partial_transient_merges_without_downgrading_numeric_prefix(self):
        partial, complete = Pool(), Pool()
        d0_hot.transient(partial._matrix(PARTIAL), 1)
        expected = complete.from_matrix(PARTIAL).apply((2, 3, 5), 31)
        for reverse in (False, True):
            target = self.path.with_name(f"merge{reverse}.sqlite3")
            for pool in ((complete, partial) if reverse else (partial, complete)):
                pool.save(target)
            restored = Pool().load(target)
            matrix = restored._matrix(PARTIAL)
            self.assertIsNotNone(matrix.transient[3])
            with patch.object(d0._Matrix, "product", cached_product_only):
                self.assertEqual(restored.from_matrix(PARTIAL).apply((2, 3, 5), 31), expected)

    def test_malformed_hot_records_fail_atomically_and_ram_stays_usable(self):
        pool = Pool(); expected = hot_knowledge(pool); pool.save(self.path)
        for name, path in broken_records(self.path):
            repeated = Pool(); before = hot_inventory(repeated)
            with self.subTest(mode=name), self.assertRaises((ValueError, RuntimeError)):
                repeated.load(path)
            self.assertEqual(hot_inventory(repeated), before)
            self.assertEqual(hot_knowledge(repeated.load(self.path)), expected)

    def test_failed_save_rolls_back_each_new_slot(self):
        for slot in (90, 91, 94):
            with self.subTest(slot=slot):
                target = self.path.with_name(f"rollback{slot}.sqlite3")
                pool = Pool(); pool.save(target); before = snapshot(target)
                with database(target) as connection:
                    connection.execute(f"CREATE TRIGGER deny_hot BEFORE INSERT ON d0_entries WHEN NEW.slot={slot} "
                        "BEGIN SELECT RAISE(ABORT,'intentional hot failure'); END")
                expected = hot_knowledge(pool)
                with self.assertRaises((ValueError, RuntimeError, sqlite3.Error)):
                    pool.save(target)
                self.assertEqual(snapshot(target), before)
                self.assertEqual(hot_knowledge(pool), expected)


class NativeHotD0SQLiteTests(_Snapshot):
    def test_python_native_new_file_keeps_hot_queries_and_knowledge(self):
        pool = Pool(); expected = hot_knowledge(pool); pool.save(self.path)
        target = self.path.with_name("native copy.sqlite3")
        copied = self.path.with_name("before replay.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            native.request("save "+json.dumps(copied.as_posix()))
            self.assertLessEqual(all_facts(self.path), all_facts(copied))
            before = native.request("stats")
            self.assertEqual(native_knowledge(native), expected)
            assert_hot_native_warm(before, native.request("stats"), adapting=True)
            stable = native.request("stats")
            self.assertEqual(native_knowledge(native), expected)
            assert_hot_native_warm(stable, native.request("stats"), numeric=True)
            native.request("save "+json.dumps(target.as_posix()))
        restored = Pool().load(target); before = hot_inventory(restored)
        self.assertEqual(hot_knowledge(restored), expected)
        self.assertEqual(hot_inventory(restored), before)
        # Native 2x2 powers are full matrices; Python retains two coefficients.
        # Changing backend may add that representation, while all prior facts
        # and the exact hot summaries remain present.
        self.assertLessEqual(numerical_objects(self.path), numerical_objects(target))
        self.assertLessEqual(hot_entries(self.path), hot_entries(target))

    def test_native_python_new_file_keeps_both_hot_cache_formats(self):
        target = self.path.with_name("python copy.sqlite3")
        with Native() as native:
            expected = native_knowledge(native)
            native.request("save "+json.dumps(self.path.as_posix()))
        restored = Pool().load(self.path)
        # PARTIAL is intentionally Python-only and may be added once here.
        d0_hot.transient(restored._matrix(PARTIAL), 1)
        restored.save(target)
        self.assertLessEqual(all_facts(self.path), all_facts(target))
        before = structural_inventory(restored)
        self.assertEqual(hot_knowledge(restored), expected)
        self.assertEqual(structural_inventory(restored), before)
        # Native T=1 directly applies sparse instruction rows. Python may
        # intern their whole-word matrix once from the saved symbolic leaf.
        stable = hot_inventory(restored)
        with patch.object(finite_d0.FinitePlan, "_find_event", side_effect=AssertionError("event replayed")), \
                patch.object(finite_d0.FinitePlan, "_link_matrix", side_effect=AssertionError("prefix replayed")), \
                patch.object(d0._Matrix, "product", cached_product_only):
            self.assertEqual(hot_knowledge(restored), expected)
        self.assertEqual(hot_inventory(restored), stable)
        final = self.path.with_name("adapted python copy.sqlite3"); restored.save(final)
        self.assertEqual(hot_entries(final), hot_entries(target))
        with Native() as native:
            native.request("load "+json.dumps(final.as_posix()))
            before = native.request("stats")
            self.assertEqual(native_knowledge(native), expected)
            assert_hot_native_warm(before, native.request("stats"), numeric=True)

    def test_native_malformed_hot_records_fail_atomically(self):
        pool = Pool(); hot_knowledge(pool); pool.save(self.path)
        for name, path in broken_records(self.path):
            with self.subTest(mode=name), Native() as native:
                before = native.request("stats")
                answer = native.request("load "+json.dumps(path.as_posix()), allow_error=True)
                self.assertIn("error", answer)
                self.assertEqual(native.request("stats"), before)
                native.request("load "+json.dumps(self.path.as_posix()))


if __name__ == "__main__":
    unittest.main()
