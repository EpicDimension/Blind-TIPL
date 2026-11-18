"""Finite-delta certificates, event knowledge and sparse Q operators in SQLite."""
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
from d0 import Pool
from native_test_paths import test_subprocess_env
from test_d0_guarded_sqlite import cached_product_only, numerical_objects
from test_d0_sqlite import Native, database, snapshot
from test_finite_delta import L0, cases, first_event, mask, periodic_case, prepared, step
from test_hot_d0_sqlite import all_facts as old_facts


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE/"build"


def queries():
    fixtures = list(cases())
    raw, original = periodic_case(guard_delta=True)
    (position,), _, (scratch,) = raw[2]
    # Force a real within-pass observation.  The zero boundary scratch keeps
    # the trajectory unchanged while the ordinary prefix advances its cut.
    fixtures.append(("observed_cut", (((scratch,), (), (position,)),)+raw, original))
    return tuple((plan.pid, values) for _, raw, original in fixtures
                 for plan, _, values, _ in (prepared(raw, original),))


def knowledge(pool, items=None):
    answers = []
    for number, values in queries() if items is None else items:
        plan = pool.analyze(number, L0)
        events = []
        for part in plan.parts:
            if part.family == "delta":
                local = tuple(values[v] for v in part.local_to_global)
                events.append(part.solver().first_event(mask(local)))
        outputs = tuple(plan.apply(values, count) for count in (0, 1, 2, 14, 15, 16, 31))
        zeros = tuple(plan.first_zero(values, variable) for variable in range(plan.width))
        answers.append((tuple(events), outputs, zeros))
    return answers


def native_knowledge(native, items=None):
    answers = []
    for number, values in queries() if items is None else items:
        description = native.request(f"analyze {number} 0 - - -")
        events = []
        for part in description["parts"]:
            if part["family"] == "delta":
                local = tuple(values[v] for v in part["map"])
                result = native.request(f"firstevent {part['word_id']} {mask(local)}")["event"]
                events.append(None if result is None else tuple(result))
        text = f"{len(values)} "+" ".join(map(str, values))
        outputs = tuple(tuple(native.request(f"applyl0 {description['id']} {count} {text}")["values"])
                        for count in (0, 1, 2, 14, 15, 16, 31))
        zeros = tuple(native.request(f"firstzeroknown {description['id']} {v} {text}")["step"]
                      for v in range(len(values)))
        answers.append((tuple(events), outputs, zeros))
    return answers


def inventory(pool):
    counts = pool.stats()
    stable = ("matrices", "supports", "nodes", "successor_computations", "matrix_products", "words",
              "recipes", "analyses", "finite_delta", "finite_delta_plans", "finite_delta_hits",
              "finite_delta_observations", "finite_delta_projections", "finite_delta_operators", "finite_delta_endpoints")
    result = {key: counts[key] for key in stable if key in counts}
    result["plans"] = tuple(sorted((plan.width, plan.finite, plan.resources,
        tuple(sorted(plan.hits.items())), tuple(sorted(plan.observations.items())),
        tuple(sorted((key, op.width, op.rows) for key, op in plan.projections.items())),
        tuple(sorted(plan.endpoints.items())))
        for plan in getattr(pool, "_finite_delta", {}).values()))
    return result


def all_facts(path):
    """Extend the complete old typed-reference inventory with kinds11/12/slot96."""
    with database(path) as connection:
        objects = {identifier: (kind, bytes(data)) for identifier, kind, data in
                   connection.execute("SELECT id,kind,data FROM d0_objects")}
    def reference(identifier):
        kind, data = objects[identifier]
        if kind in (7, 9, 10, 11):
            record = binary.tree_unpack(data)
            if kind == 7:
                result = record[0], record[1], tuple((reference(word), mapping) for word, mapping in record[2])
            else:
                result = (record[0], reference(record[1]), None if record[2] is None else reference(record[2]))+record[3:]
            return kind, result
        if kind in (3, 4):
            reader = binary.Reader(data)
            if kind == 3:
                width, count = reader.u(), reader.u()
                result = width, tuple(reader.u() for _ in range(count)), reference(reader.u()), reference(reader.u())
            else:
                support, count = reference(reader.u()), reader.u()
                result = support, tuple(reader.n() for _ in range(count))
            reader.end(); return kind, result
        return kind, data
    replacement = {data: reference(identifier) for identifier, (kind, data) in objects.items() if kind == 11}
    def replace(value):
        if isinstance(value, tuple):
            if len(value) == 2 and value[0] == 11 and isinstance(value[1], bytes):
                return replacement[value[1]]
            return tuple(replace(item) for item in value)
        if isinstance(value, frozenset):
            return frozenset(replace(item) for item in value)
        return value
    result = set()
    for fact in old_facts(path):
        fact = replace(fact)
        if len(fact) == 4 and fact[1] == 96:
            reader = binary.Reader(fact[3]); op = reference(reader.u()); reader.end()
            fact = fact[:3]+(op,)
        result.add(fact)
    return result


def missing_after_independent_merge(source, target):
    before, after = all_facts(source), all_facts(target)
    lost = before-after
    # Independent cooking may populate a previously empty guarded graph.
    # Its empty slot80 carries no learned rows, states, edges or answers.
    return {fact for fact in lost if not (len(fact) == 4 and fact[1] == 80 and
        fact[3][:2] == (1, None) and all(value == frozenset() for value in fact[3][2:]) and
        any(len(other) == 4 and other[:3] == fact[:3] for other in after))}


def corruptions(source):
    modes = ("plan_word", "plan_background", "plan_map", "plan_finite_empty", "plan_finite_duplicate",
             "operator_width", "operator_duplicate", "operator_row", "operator_column", "operator_coefficient",
             "event_tag", "event_pc", "event_mask", "event_next", "projection_ref", "projection_zero_delay",
             "observation_cut", "observation_variable", "observation_mask", "observation_value",
             "endpoint_mask", "endpoint_value", "endpoint_Qbits", "endpoint_without_projection")
    for mode in modes:
        path = source.with_name(mode+".sqlite3"); shutil.copyfile(source, path)
        with database(path) as connection:
            if mode.startswith("plan"):
                owner, value = connection.execute("SELECT id,data FROM d0_objects WHERE kind=11 LIMIT 1").fetchone()
                record = list(binary.tree_unpack(bytes(value)))
                if mode == "plan_word": record[1] = 10**9
                elif mode == "plan_background": record[2] = 10**9
                elif mode == "plan_map": record[3] = None
                elif mode == "plan_finite_empty": record[4] = ()
                else: record[4] += record[4][:1]
                value = binary.tree_pack(tuple(record))
                connection.execute("UPDATE d0_objects SET data=?,hash=? WHERE id=?",
                                   (value, binary.fingerprint(value), owner))
            elif mode.startswith("operator"):
                records = connection.execute("SELECT id,data FROM d0_objects WHERE kind=12").fetchall()
                owner, value = next(row for row in records if
                    (any(terms for _, terms in binary.tree_unpack(bytes(row[1]))[2])
                     if mode in ("operator_column", "operator_coefficient") else
                     binary.tree_unpack(bytes(row[1]))[2]))
                record = list(binary.tree_unpack(bytes(value))); rows = list(record[2])
                if mode == "operator_width": record[1] += 1
                elif mode == "operator_duplicate": rows += rows[:1]
                elif mode == "operator_row": rows[0] = (10**9, rows[0][1])
                else:
                    index = next(i for i, row in enumerate(rows) if row[1])
                    row, entries = rows[index]
                    rows[index] = row, (((10**9, 1),) if mode == "operator_column" else ((entries[0][0], 0),))
                record[2] = tuple(rows); value = binary.tree_pack(tuple(record))
                connection.execute("UPDATE d0_objects SET data=?,hash=? WHERE id=?",
                                   (value, binary.fingerprint(value), owner))
            elif mode == "projection_zero_delay":
                for owner, key, value in connection.execute("SELECT owner,key,value FROM d0_entries WHERE slot=96"):
                    reader = binary.Reader(bytes(value)); operator = reader.u(); reader.end()
                    data, = connection.execute("SELECT data FROM d0_objects WHERE id=?", (operator,)).fetchone()
                    if binary.tree_unpack(bytes(data))[2]:
                        break
                value, = connection.execute("SELECT value FROM d0_entries WHERE owner=? AND slot=95 AND key=?", (owner, key)).fetchone()
                _, _, pc = binary.tree_unpack(bytes(value))
                connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=95 AND key=?",
                    (binary.tree_pack((1, 0, pc)), owner, key))
            elif mode.startswith("endpoint"):
                owner, key, value = connection.execute("SELECT owner,key,value FROM d0_entries WHERE slot=98 LIMIT 1").fetchone()
                if mode == "endpoint_without_projection":
                    connection.execute("DELETE FROM d0_entries WHERE owner=? AND slot=96 AND key=?", (owner, key))
                elif mode == "endpoint_mask":
                    connection.execute("UPDATE d0_entries SET key=? WHERE owner=? AND slot=98 AND key=?",
                        (binary.natural(1 << 10000), owner, key))
                else:
                    reader = binary.Reader(bytes(value)); endpoint = reader.n(); reader.end()
                    if mode == "endpoint_value":
                        endpoint = 1 << 10000
                    else:
                        from test_finite_delta import certificate
                        data, = connection.execute("SELECT data FROM d0_objects WHERE id=?", (owner,)).fetchone()
                        word = binary.tree_unpack(bytes(data))[1]
                        data, = connection.execute("SELECT data FROM d0_objects WHERE id=?", (word,)).fetchone()
                        resources = certificate(binary.tree_unpack(bytes(data))[2])[1]
                        endpoint ^= 1 << resources[0]
                    connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=98 AND key=?",
                        (binary.natural(endpoint), owner, key))
            else:
                slot = 95 if mode.startswith("event") else 96 if mode.startswith("projection") else 97
                owner, key, value = connection.execute("SELECT owner,key,value FROM d0_entries WHERE slot=? LIMIT 1", (slot,)).fetchone()
                if mode == "event_mask":
                    connection.execute("UPDATE d0_entries SET key=? WHERE owner=? AND slot=95 AND key=?",
                                       (binary.natural(1 << 10000), owner, key))
                elif mode.startswith("observation") and mode != "observation_value":
                    record = list(binary.tree_unpack(bytes(key)))
                    record[{"observation_cut": 0, "observation_variable": 1, "observation_mask": 2}[mode]] = 1 << 10000
                    connection.execute("UPDATE d0_entries SET key=? WHERE owner=? AND slot=97 AND key=?",
                                       (binary.tree_pack(tuple(record)), owner, key))
                else:
                    value = (binary.uint(10**9) if mode == "projection_ref" else
                        binary.tree_pack((3,) if mode == "event_tag" else (1, 0, 10**9) if mode == "event_pc" else
                                         (2, 1 << 10000) if mode == "event_next" else 2))
                    connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=? AND key=?",
                                       (value, owner, slot, key))
        yield mode, path


class _Snapshot(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=BUILD, prefix="finite delta ")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/"knowledge.sqlite3"


class FiniteDeltaSQLiteTests(_Snapshot):
    def test_partial_NEXT_and_exact_events_merge_in_both_orders(self):
        import finite_delta
        raw, original = periodic_case(guard_delta=True, empty_source=True)
        partial, complete = Pool(), Pool()
        a, _, values, _ = prepared(raw, original, partial)
        b, _, _, _ = prepared(raw, original, complete)
        part, = a.parts; solver = part.solver()
        local = tuple(values[v] for v in part.local_to_global); initial = mask(local)
        self.assertIsNone(solver.first_event(initial, 1))
        self.assertEqual(solver.hits[initial][0], 2)
        ordinary = tuple(row for row in part.word.program if len(row[0]) == 1)
        following = mask(step(ordinary, tuple(int(bool(v)) for v in local))[0])
        self.assertEqual(solver.first_event(following), (13, 0))
        partial.save(self.path)
        restored = Pool().load(self.path).analyze(a.pid, L0).parts[0].solver()
        with patch.object(finite_delta.FiniteDeltaPlan, "_find_event", side_effect=AssertionError("known NEXT suffix searched")):
            self.assertEqual(restored.first_event(initial), (14, 0))
        self.assertEqual(b.parts[0].solver().first_event(initial), (14, 0))
        for reverse in (False, True):
            target = self.path.with_name(f"merge{reverse}.sqlite3")
            for pool in ((complete, partial) if reverse else (partial, complete)):
                pool.save(target)
            self.assertEqual(Pool().load(target).analyze(a.pid, L0).parts[0].solver().hits[initial], (1, 14, 0))

    def test_new_file_and_fresh_process_keep_hot_events_and_operators(self):
        pool, items = Pool(), queries(); expected = knowledge(pool, items); pool.save(self.path)
        script = r'''
import json,sys
from unittest.mock import patch
import components,d0,finite_d0,finite_delta,nonrenewable
from test_d0_guarded_sqlite import cached_product_only
from test_finite_delta_sqlite import L0,knowledge,inventory,queries
items=queries()
def forbidden(*a,**kw):raise AssertionError('persisted finite-delta work replayed')
with patch.object(components,'_split',forbidden),patch.object(components,'_normalize',forbidden),patch.object(d0.Pool,'_cook_rows',forbidden):
 pool=d0.Pool().load(sys.argv[1]);before=inventory(pool)
 with patch('sqlite3.connect',forbidden),patch.object(finite_delta.FiniteDeltaPlan,'_find_event',forbidden),patch.object(finite_delta.FiniteDeltaPlan,'_leaf_rows',forbidden),patch.object(finite_delta.FiniteDeltaPlan,'_project_matrix',forbidden),patch.object(d0._Matrix,'product',cached_product_only):
  actual=knowledge(pool,items)
  with patch.object(finite_d0.FinitePlan,'_link',forbidden):
   for number,values in items:
    plan=pool.analyze(number,L0)
    for variable in range(plan.width):plan.first_zero(values,variable)
 assert inventory(pool)==before,(before,inventory(pool))
 print(json.dumps(actual))
'''
        result = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)],
            cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-10000:])
        self.assertEqual(json.loads(result.stdout), json.loads(json.dumps(expected)))
        restored = Pool().load(self.path); before = inventory(restored)
        self.assertEqual(knowledge(restored), expected); self.assertEqual(inventory(restored), before)
        target = self.path.with_name("new file.sqlite3"); restored.save(target)
        self.assertLessEqual(all_facts(self.path), all_facts(target))

    def test_wire_certificates_sparse_operators_and_records_are_present(self):
        from finite_delta import get_operator
        pool = Pool(); knowledge(pool)
        unused = get_operator(pool, 3, ((1, ()),))
        pool.save(self.path)
        with database(self.path) as connection:
            plans = [binary.tree_unpack(bytes(data)) for data, in connection.execute("SELECT data FROM d0_objects WHERE kind=11")]
            operators = [binary.tree_unpack(bytes(data)) for data, in connection.execute("SELECT data FROM d0_objects WHERE kind=12")]
            self.assertTrue(plans); self.assertTrue(operators)
            self.assertTrue(all(len(plan) == 5 and plan[0] == 1 and plan[4] for plan in plans))
            self.assertTrue(all(len(op) == 3 and op[0] == 1 and op[1] >= 2 for op in operators))
            slots = {slot for slot, in connection.execute("SELECT DISTINCT slot FROM d0_entries")}
            self.assertTrue({95, 96, 97, 98} <= slots)
        restored = Pool().load(self.path)
        self.assertIn((unused.width, unused.rows), restored._finite_delta_ops)

    def test_corrupt_certificates_operators_events_and_observations_fail_atomically(self):
        pool = Pool(); knowledge(pool); pool.save(self.path)
        for mode, path in corruptions(self.path):
            target = Pool(); before = inventory(target)
            with self.subTest(mode=mode), self.assertRaises((ValueError, RuntimeError)):
                target.load(path)
            self.assertEqual(inventory(target), before)
            target.load(self.path)

    def test_each_new_entry_slot_rolls_back_on_failed_save(self):
        for slot in (95, 96, 97, 98):
            target = self.path.with_name(f"rollback{slot}.sqlite3")
            pool = Pool(); pool.save(target); before = snapshot(target)
            with database(target) as connection:
                connection.execute(f"CREATE TRIGGER deny_finite_delta BEFORE INSERT ON d0_entries WHEN NEW.slot={slot} "
                    "BEGIN SELECT RAISE(ABORT,'intentional finite delta failure'); END")
            expected = knowledge(pool)
            with self.assertRaises((ValueError, RuntimeError, sqlite3.Error)):
                pool.save(target)
            self.assertEqual(snapshot(target), before); self.assertEqual(knowledge(pool), expected)


class NativeFiniteDeltaSQLiteTests(_Snapshot):
    def test_independent_backends_merge_canonical_zero_column_Q_operators(self):
        raw = (((0, 1), (), (2,)), ((3,), (1,), (0,)), ((4,), (), (1,)))
        original = {0: 1, 1: 0, 2: 0, 3: 2, 4: 3}
        python_path = self.path.with_name("independent Python.sqlite3")
        native_path = self.path.with_name("independent native.sqlite3")
        pool = Pool(); plan, program, values, labels = prepared(raw, original, pool)
        self.assertEqual(plan.first_zero(values, labels[0]), 3)
        pool.save(python_path)
        text = f"{len(values)} "+" ".join(map(str, values))
        with Native() as native:
            meta = native.request(f"analyze {plan.pid} 0 - - -")
            self.assertEqual(native.request(f"firstzeroknown {meta['id']} {labels[0]} {text}")["step"], 3)
            native.request("save "+json.dumps(native_path.as_posix()))
        def operator_blobs(path):
            with database(path) as connection:
                return {bytes(data) for data, in connection.execute("SELECT data FROM d0_objects WHERE kind=12")}
        self.assertEqual(operator_blobs(python_path), operator_blobs(native_path))
        for reverse in (False, True):
            target = self.path.with_name(f"independent merge{reverse}.sqlite3")
            if reverse:
                shutil.copyfile(native_path, target); pool.save(target)
            else:
                pool.save(target)
                with Native() as native:
                    meta = native.request(f"analyze {plan.pid} 0 - - -")
                    self.assertEqual(native.request(f"firstzeroknown {meta['id']} {labels[0]} {text}")["step"], 3)
                    native.request("save "+json.dumps(target.as_posix()))
            self.assertFalse(missing_after_independent_merge(python_path, target))
            self.assertFalse(missing_after_independent_merge(native_path, target))
            repeated = Pool().load(target).analyze(plan.pid, L0)
            self.assertEqual(repeated.first_zero(values, labels[0]), 3)

    def test_python_native_new_file_preserves_every_prior_fact(self):
        pool = Pool(); expected = knowledge(pool); pool.save(self.path)
        target = self.path.with_name("native copy.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            native.request("save "+json.dumps(target.as_posix()))
            self.assertFalse(all_facts(self.path)-all_facts(target), "native save lost typed cache facts")
            before = native.request("stats")
            self.assertEqual(native_knowledge(native), expected)
            after = native.request("stats")
            for field in ("matrix_products", "successor_computations", "event_searches",
                          "finite_delta_plans", "finite_delta_hits", "finite_delta_observations",
                          "finite_delta_projections", "finite_delta_operators", "finite_delta_endpoints"):
                self.assertEqual(after[field], before[field], field)
            native.request("save "+json.dumps(target.as_posix()))
        restored = Pool().load(target); before = inventory(restored)
        self.assertEqual(knowledge(restored), expected); self.assertEqual(inventory(restored), before)

    def test_native_python_new_file_keeps_hot_sparse_knowledge(self):
        target = self.path.with_name("python copy.sqlite3")
        with Native() as native:
            expected = native_knowledge(native); native.request("save "+json.dumps(self.path.as_posix()))
        restored = Pool().load(self.path); restored.save(target)
        self.assertFalse(all_facts(self.path)-all_facts(target), "Python save lost typed cache facts")
        before = inventory(restored)
        import finite_delta
        with patch.object(finite_delta.FiniteDeltaPlan, "_find_event", side_effect=AssertionError("saved event replayed")), \
                patch.object(finite_delta.FiniteDeltaPlan, "_leaf_rows", side_effect=AssertionError("saved Q operator rebuilt")), \
                patch.object(finite_delta.FiniteDeltaPlan, "_project_matrix", side_effect=AssertionError("saved Q product rebuilt")), \
                patch.object(d0._Matrix, "product", cached_product_only):
            self.assertEqual(knowledge(restored), expected)
        after = inventory(restored)
        # Native applies sparse D0 rows directly; Python may materialize two
        # saved guarded leaves once. All quantitative/event knowledge is exact.
        self.assertEqual({k: v for k, v in after.items() if k != "matrices"},
                         {k: v for k, v in before.items() if k != "matrices"})
        self.assertEqual(knowledge(restored), expected); self.assertEqual(inventory(restored), after)
        restored.save(target)
        with Native() as native:
            native.request("load "+json.dumps(target.as_posix()))
            self.assertEqual(native_knowledge(native), expected)

    def test_native_rejects_each_corruption_without_poisoning_empty_engine(self):
        pool = Pool(); knowledge(pool); pool.save(self.path)
        for mode, path in corruptions(self.path):
            with self.subTest(mode=mode), Native() as native:
                before = native.request("stats")
                self.assertIn("error", native.request("load "+json.dumps(path.as_posix()), allow_error=True))
                self.assertEqual(native.request("stats"), before)
                native.request("load "+json.dumps(self.path.as_posix()))


if __name__ == "__main__":
    unittest.main()
