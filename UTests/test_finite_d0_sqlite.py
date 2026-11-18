"""Finite D0 knowledge survives full SQLite checkpoints and backend exchange."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import hashlib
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
import finite_d0
from components import Pending
from d0 import Pool
from native_test_paths import test_subprocess_env
from test_d0_guarded import literal, mask_of, matrix_tuple, on_face
from test_d0_guarded_sqlite import cached_product_only, numerical_objects, plan_entries
from test_d0_sqlite import Native, database
from test_finite_d0 import (CHAIN, COMPETING, CUT, FROZEN, L0D0, boolean_pass, cook_case,
                            nonrenewable_case, periodic_case)
from test_l0_sqlite import snapshot
from test_nonrenewable import L0, prepared


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE/"build"


def queries():
    result = []
    cases = [(CHAIN, {0: 2, 1: 0, 2: 3, 3: 5, 4: 7, 7: 1}),
             (COMPETING, {0: 2, 1: 0, 2: 3, 3: 7, 4: 1, 5: 1, 6: 1}),
             (CUT, {0: 2, 1: 0, 2: 0, 3: 3, 4: 7, 5: 0}),
             ((FROZEN[0], ((3,), (4,), (1, 5))),
              {0: 2**129+3, 1: 0, 2: 0, 3: 5, 4: 0, 5: 0}),
             periodic_case()[:2], periodic_case((4, 6), (3, 0))[:2]]
    raw, initial, cycles = periodic_case()
    positions, scratch = cycles[0]
    # Preserve a nonzero ordinary cut in the finite event guide.  Cut-zero
    # answers intentionally no longer allocate observation cache entries.
    cases.append(((((scratch,), (), (positions[0],)),)+raw, initial))
    for raw, original in cases:
        engine, _, values, _ = cook_case(raw, original)
        result.append((engine.pid, values))
    return tuple(result)


def knowledge(pool, items=None):
    answers = []
    for pid, values in queries() if items is None else items:
        engine = pool.cook(pid, L0D0)
        analysis = pool.analyze(pid, L0D0)
        if len(analysis.parts) != 1:
            raise AssertionError("snapshot fixture must preserve whole-word instruction IDs")
        initial = mask_of(values)
        output = engine.apply(values, 31)
        mask = engine.mask_after(initial, 31)
        power = on_face(matrix_tuple(engine.power_for(initial, 31)), initial)
        zeros, supplies = [], []
        for variable in range(engine.width):
            zeros.append(engine.first_zero(initial, variable))
            if engine.supply_finite(variable):
                supplies.append(engine.last_supply(initial, variable))
            else:
                supplies.append(None)
        answers.append((output, mask, power, tuple(zeros), tuple(supplies)))
    return answers


def durable(pool):
    report = pool.stats()
    # Runtime lookup hits are deliberately excluded from durable knowledge.
    keep = ("matrices", "supports", "nodes", "successor_computations", "matrix_products",
            "words", "recipes", "analyses", "child_plans", "nonrenewable", "event_hits",
            "event_observations", "finite_plans", "finite_hits", "finite_observations",
            "finite_links", "finite_prefixes", "finite_supplies", "finite")
    result = {name: report[name] for name in keep if name in report}
    result["finite_inventory"] = tuple(sorted((plan.word.width, len(plan.finite), len(plan.hits),
        len(plan.observations), len(plan.links), len(plan.prefixes), len(plan.supplies))
        for plan in pool._finite.values()))
    return result


def assert_native_warm(before, after):
    for name in ("compiles", "successor_computations", "matrix_products", "symbolic_states",
                 "symbolic_advances", "finite_plans", "finite_hits", "finite_observations",
                 "finite_links", "finite_prefixes", "finite_supplies"):
        if name in before and before[name] != after[name]:
            raise AssertionError((name, before[name], after[name]))


def native_knowledge(native, items=None):
    answers = []
    for pid, values in queries() if items is None else items:
        description = native.request(f"cook {pid} 0 0 - -")
        handle, initial = description["id"], mask_of(values)
        output = native.apply(handle, values, 31)
        observed = native.request(f"mask {handle} {initial} 31")["mask"]
        power = on_face(native.request(f"powerfor {handle} {initial} 31")["matrix"], initial)
        zeros = tuple(native.request(f"firstzero {handle} {initial} {v}")["step"] for v in range(len(values)))
        meta = native.request(f"analyze {pid} 0 0 - -")
        supplies = [None]*len(values)
        for part in meta["parts"]:
            word = part["word_id"]
            selected = sum(1 << i for i, v in enumerate(part["map"]) if initial & (1 << v))
            for local, global_variable in enumerate(part["map"]):
                if native.request(f"supplyfinite {word} {local}")["finite"]:
                    # Local words can renumber pcs.  Compare against the whole
                    # cooked flow only for these connected fixtures.
                    answer = native.request(f"lastsupply {word} {selected} {local}")["supply"]
                    supplies[global_variable] = tuple(answer)
        answers.append((output, observed, power, zeros, tuple(supplies)))
    return answers


def nr_query():
    raw, initial = nonrenewable_case()
    plan, _, values, _ = prepared(raw, initial)
    return plan.pid, values


def nr_knowledge(pool):
    pid, values = nr_query()
    plan = pool.analyze(pid, L0)
    solver = plan.parts[0].solver()
    event = solver.first_event(mask_of(values))
    output = plan.apply(values, 31)
    zeros = tuple(plan.first_zero(values, v) for v in range(plan.width))
    return event, output, zeros


def nr_native_knowledge(native):
    pid, values = nr_query()
    meta = native.request(f"analyze {pid} 0 - - -")
    event = native.request(f"firstevent {meta['parts'][0]['word_id']} {mask_of(values)}")["event"]
    output = native.request(f"applyl0 {meta['id']} 31 {len(values)} "+" ".join(map(str, values)))["values"]
    zeros = tuple(native.request(f"firstzeroknown {meta['id']} {v} {len(values)} "+
                                " ".join(map(str, values)))["step"] for v in range(len(values)))
    return None if event is None else tuple(event), tuple(output), zeros


def corruptions(source):
    for mode in ("map_none", "wrong_word", "finite_empty", "finite_repeated", "event_pc",
                 "event_tag", "observation_cut", "observation_value", "link_mask", "prefix_matrix",
                 "supply_pc", "supply_mask"):
        target = source.with_name(mode+".sqlite3")
        shutil.copyfile(source, target)
        with database(target) as connection:
            if mode in ("map_none", "wrong_word", "finite_empty", "finite_repeated"):
                owner, payload = connection.execute("SELECT id,data FROM d0_objects WHERE kind=10 LIMIT 1").fetchone()
                record = list(binary.tree_unpack(bytes(payload)))
                if mode == "map_none":
                    record[3] = None
                elif mode == "wrong_word":
                    record[1] = 10**9
                elif mode == "finite_empty":
                    record[4] = ()
                else:
                    record[4] = record[4]+record[4][:1]
                data = binary.tree_pack(tuple(record))
                connection.execute("UPDATE d0_objects SET data=?,hash=? WHERE id=?",
                                   (data, binary.fingerprint(data), owner))
            else:
                slot = {"event_pc": 85, "event_tag": 85, "observation_cut": 86, "observation_value": 86,
                        "link_mask": 87, "prefix_matrix": 88, "supply_pc": 89, "supply_mask": 89}[mode]
                owner, key, value = connection.execute(
                    "SELECT owner,key,value FROM d0_entries WHERE slot=? LIMIT 1", (slot,)).fetchone()
                if mode == "event_pc":
                    replacement = binary.tree_pack((1, 0, 10**9))
                elif mode == "event_tag":
                    replacement = binary.tree_pack((3,))
                elif mode == "observation_value":
                    replacement = binary.tree_pack(2)
                elif mode == "prefix_matrix":
                    decoded = list(binary.tree_unpack(bytes(value)))
                    decoded[2] = 10**9
                    replacement = binary.tree_pack(tuple(decoded))
                elif mode == "link_mask":
                    decoded = list(binary.tree_unpack(bytes(value)))
                    decoded[1] = 1 << 10000
                    replacement = binary.tree_pack(tuple(decoded))
                elif mode == "supply_pc":
                    replacement = binary.tree_pack((1, 10**9))
                else:
                    decoded = list(binary.tree_unpack(bytes(key)))
                    decoded[0] = 10**9 if mode == "observation_cut" else 1 << 10000
                    connection.execute("UPDATE d0_entries SET key=? WHERE owner=? AND slot=? AND key=?",
                        (binary.tree_pack(tuple(decoded)), owner, slot, key))
                    continue
                connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=? AND key=?",
                                   (replacement, owner, slot, key))
        yield mode, target


class _Snapshot(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=BUILD, prefix="finite D0 snapshot ")
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/"knowledge.sqlite3"


class FiniteD0SQLiteTests(_Snapshot):
    def test_nonrenewable_piecewise_background_restores_without_event_replay(self):
        import nonrenewable
        pool = Pool()
        expected = nr_knowledge(pool)
        self.assertEqual(expected[0], (15, 0))
        self.assertTrue(pool._finite)
        pool.save(self.path)
        repeated = Pool().load(self.path)
        before = durable(repeated)
        with patch.object(nonrenewable.EventPlan, "_find_event", side_effect=AssertionError("saved NR Pieces event replayed")), \
                patch.object(finite_d0.FinitePlan, "_link_matrix", side_effect=AssertionError("saved finite NR matrix replayed")):
            self.assertEqual(nr_knowledge(repeated), expected)
        self.assertEqual(durable(repeated), before)

    def test_fresh_process_keeps_all_knowledge_and_hot_execution_needs_no_replay(self):
        pool, items = Pool(), queries()
        expected = knowledge(pool, items)
        pool.save(self.path)
        script = r'''
import json,sys
from unittest.mock import patch
import components,d0,d0_guarded,finite_d0
from test_d0_guarded_sqlite import cached_product_only
from test_finite_d0_sqlite import durable,knowledge,queries
items=queries()
def forbidden(*a,**kw):raise AssertionError('persisted finite D0 work replayed')
with patch.object(components,'_split',forbidden),patch.object(components,'_normalize',forbidden),patch.object(d0.Pool,'_cook_rows',forbidden),patch.object(finite_d0.FinitePlan,'_find_event',forbidden),patch.object(finite_d0.FinitePlan,'_link_matrix',forbidden),patch.object(d0.Support,'successor',forbidden),patch.object(d0_guarded.Flow,'successor',forbidden),patch.object(d0._Matrix,'product',cached_product_only):
 pool=d0.Pool().load(sys.argv[1]);before=durable(pool)
 with patch('sqlite3.connect',forbidden),patch.object(finite_d0.FinitePlan,'guide',forbidden):
  actual=knowledge(pool,items)
 assert durable(pool)==before,(before,durable(pool))
 print(json.dumps(actual))
'''
        result = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)],
            cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-8000:])
        self.assertEqual(json.loads(result.stdout), json.loads(json.dumps(expected)))

    def test_wire_records_and_resave_keep_foreign_numeric_plans(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.from_matrix(((2, 1), (0, 2))).power(31)
        pool.save(self.path)
        with database(self.path) as connection:
            records = [binary.tree_unpack(bytes(data)) for data, in connection.execute("SELECT data FROM d0_objects WHERE kind=10")]
            self.assertTrue(records)
            self.assertTrue(all(len(row) == 5 and row[0] == 1 and row[4] for row in records))
            slots = {slot for slot, in connection.execute("SELECT DISTINCT slot FROM d0_entries WHERE slot>=85")}
            self.assertTrue({85, 86, 87, 88, 89} <= slots)
        restored = Pool().load(self.path)
        before = durable(restored)
        self.assertEqual(knowledge(restored), expected)
        self.assertEqual(durable(restored), before)
        target = self.path.with_name("new file.sqlite3")
        restored.save(target)
        self.assertEqual(numerical_objects(target), numerical_objects(self.path))
        self.assertEqual(plan_entries(target, (7, 8, 32, 64, 65)), plan_entries(self.path, (7, 8, 32, 64, 65)))
        # A horizon-limited NEXT row and an exact later suffix must survive
        # SQLite without converting the partial answer into a false NEVER.
        raw, original, _ = periodic_case()
        partial, complete = Pool(), Pool()
        a, program, values, _ = cook_case(raw, original, partial)
        b, _, _, _ = cook_case(raw, original, complete)
        initial, following = mask_of(values), boolean_pass(program, mask_of(values))
        self.assertIsNone(a.finite_plan().first_event(initial, 1))
        self.assertEqual(a.finite_plan().first_event(following), (13, 0))
        partial_path = self.path.with_name("partial NEXT.sqlite3")
        partial.save(partial_path)
        repeated = Pool().load(partial_path).cook(a.pid, L0D0).finite_plan()
        with patch.object(finite_d0.FinitePlan, "_find_event", side_effect=AssertionError("known NEXT suffix replayed")):
            self.assertEqual(repeated.first_event(initial), (14, 0))
        self.assertEqual(b.finite_plan().first_event(initial), (14, 0))
        for reverse in (False, True):
            merged = self.path.with_name(f"merged NEXT {reverse}.sqlite3")
            for pool in ((complete, partial) if reverse else (partial, complete)):
                pool.save(merged)
            self.assertEqual(Pool().load(merged).cook(a.pid, L0D0).finite_plan().hits[initial], (1, 14, 0))

    def test_malformed_finite_plans_fail_atomically(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        for mode, bad in corruptions(self.path):
            repeated = Pool()
            before = durable(repeated)
            with self.subTest(mode=mode), self.assertRaises((ValueError, RuntimeError)), \
                    patch("components._split", side_effect=AssertionError("invalid finite snapshot split")):
                repeated.load(bad)
            self.assertEqual(durable(repeated), before)
            self.assertEqual(knowledge(repeated.load(self.path)), expected)

    def test_failed_save_rolls_back_and_keeps_ram_usable(self):
        pool = Pool()
        pool.save(self.path)
        before = snapshot(self.path)
        with database(self.path) as connection:
            connection.execute("CREATE TRIGGER deny_finite BEFORE INSERT ON d0_entries WHEN NEW.slot=85 "
                               "BEGIN SELECT RAISE(ABORT,'intentional finite failure'); END")
        expected = knowledge(pool)
        with self.assertRaises((ValueError, RuntimeError, sqlite3.Error)):
            pool.save(self.path)
        self.assertEqual(snapshot(self.path), before)
        self.assertEqual(knowledge(pool), expected)


class NativeFiniteD0SQLiteTests(_Snapshot):
    def test_nonrenewable_piecewise_background_roundtrips_both_backends(self):
        pool = Pool()
        expected = nr_knowledge(pool)
        pool.save(self.path)
        copied = self.path.with_name("native NR Pieces copy.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            before = native.request("stats")
            self.assertEqual(nr_native_knowledge(native), expected)
            assert_native_warm(before, native.request("stats"))
            native.request("save "+json.dumps(copied.as_posix()))
        repeated = Pool().load(copied)
        before = durable(repeated)
        self.assertEqual(nr_knowledge(repeated), expected)
        self.assertEqual(durable(repeated), before)
        with Native() as native:
            native_expected = nr_native_knowledge(native)
            native.request("save "+json.dumps(copied.as_posix()))
        self.assertEqual(native_expected, expected)
        self.assertEqual(nr_knowledge(Pool().load(copied)), expected)

    def test_python_native_new_file_preserves_known_answers(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        target = self.path.with_name("native copy.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            before = native.request("stats")
            # Full typed numerical output is compared independently of local
            # word pc renumbering used by supply queries.
            actual = native_knowledge(native)
            self.assertEqual([row[:4] for row in actual], [row[:4] for row in expected])
            assert_native_warm(before, native.request("stats"))
            native.request("save "+json.dumps(target.as_posix()))
        repeated = Pool().load(target)
        self.assertEqual(knowledge(repeated), expected)

    def test_native_python_new_file_preserves_hot_numerical_knowledge(self):
        target = self.path.with_name("python copy.sqlite3")
        with Native() as native:
            expected = native_knowledge(native)
            native.request("save "+json.dumps(self.path.as_posix()))
        pool = Pool().load(self.path)
        before = durable(pool)
        actual = knowledge(pool)
        self.assertEqual([row[:4] for row in actual], [row[:4] for row in expected])
        self.assertEqual(durable(pool), before)
        pool.save(target)
        self.assertEqual(knowledge(Pool().load(target)), actual)

    def test_native_rejects_malformed_finite_records_atomically(self):
        pool = Pool()
        knowledge(pool)
        pool.save(self.path)
        for mode, bad in corruptions(self.path):
            with self.subTest(mode=mode), Native() as native:
                before = native.request("stats")
                self.assertIn("error", native.request("load "+json.dumps(bad.as_posix()), allow_error=True))
                self.assertEqual(native.request("stats"), before)
                native.request("load "+json.dumps(self.path.as_posix()))
                self.assertTrue(native_knowledge(native))


if __name__ == "__main__":
    unittest.main()
