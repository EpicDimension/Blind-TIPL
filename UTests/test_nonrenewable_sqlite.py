"""Complete and partial nonrenewable knowledge survives fresh pools/processes."""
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
import nonrenewable
from d0 import Pool
from native_test_paths import test_subprocess_env
from pid import Call
from test_d0_guarded_sqlite import cached_product_only, numerical_objects, plan_entries
from test_d0_sqlite import Native, database
from test_l0_sqlite import snapshot
from test_nonrenewable import (CASCADE, CUT_GUARD, L0, PURE, SOURCE_ERASED,
                               UNSUPPORTED, background, literal, mask, periodic_case,
                               prepared)


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE/"build"


def observed_periodic_case():
    raw, values, cycles = periodic_case()
    positions, scratch = cycles[0]
    # The scratch is zero at every boundary.  This harmless ordinary prefix
    # makes the event observe a genuine nonzero instruction cut, rather than
    # cut zero, whose positivity is now read directly without a cached entry.
    return (((scratch,), (), (positions[0],)),)+raw, values, cycles


def queries():
    cases = [(PURE, {0: 5, 1: 9, 2: 8}),
             (CASCADE, {0: 5, 1: 9, 2: 4, 3: 7, 4: 11}),
             (CASCADE, {0: 5, 1: 10, 2: 4, 3: 7, 4: 11}),
             (SOURCE_ERASED, {0: 9, 1: 5, 2: 1, 3: 2, 4: 0}),
             (CUT_GUARD, {0: 5, 1: 9, 2: 1, 3: 0, 4: 0}),
             periodic_case()[:2], periodic_case((4, 6), (3, 0))[:2],
             observed_periodic_case()[:2]]
    result = []
    for raw, original in cases:
        plan, _, values, _ = prepared(raw, original)
        result.append((plan.pid, values))
    return tuple(result)


def knowledge(pool, items=None):
    answers = []
    for number, values in queries() if items is None else items:
        plan = pool.analyze(number, limits=L0)
        events = []
        for part in plan.parts:
            if part.family == "delta":
                selected = tuple(values[v] for v in part.local_to_global)
                events.append(part.solver().first_event(mask(selected)))
        answers.append((tuple(events), plan.apply(values, 31),
                        tuple(plan.first_zero(values, v) for v in range(plan.width))))
    return answers


def durable(pool):
    names = ("matrices", "supports", "nodes", "successor_computations", "matrix_products",
             "words", "recipes", "analyses", "child_plans", "nonrenewable", "event_hits", "event_observations")
    return {name: pool.stats()[name] for name in names}


def corruptions(source):
    import d0_binary as binary
    for mode in ("background_map", "background_none", "missing_background", "word_reference", "event_pc",
                 "event_tag", "wide_mask", "observation_cut", "observation_value"):
        target = source.with_name(mode+".sqlite3")
        shutil.copyfile(source, target)
        with database(target) as connection:
            if mode in ("background_map", "background_none", "missing_background", "word_reference"):
                owner, payload = next((owner, bytes(data)) for owner, data in connection.execute(
                    "SELECT id,data FROM d0_objects WHERE kind=9") if binary.tree_unpack(bytes(data))[2] is not None)
                record = list(binary.tree_unpack(payload))
                if mode == "background_map":
                    mapping = record[3]
                    record[3] = mapping[1:2]+mapping[:1]+mapping[2:]
                elif mode == "background_none":
                    record[3] = None
                elif mode == "missing_background":
                    record[2] = 10**9
                else:
                    record[1] = 10**9
                data = binary.tree_pack(tuple(record))
                connection.execute("UPDATE d0_objects SET data=?,hash=? WHERE id=?",
                                   (data, binary.fingerprint(data), owner))
            elif mode.startswith("observation"):
                owner, key, value = connection.execute("SELECT owner,key,value FROM d0_entries WHERE slot=84 LIMIT 1").fetchone()
                if mode == "observation_value":
                    connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=84 AND key=?",
                                       (binary.tree_pack(2), owner, key))
                else:
                    decoded = list(binary.tree_unpack(bytes(key)))
                    decoded[0] = 10**9
                    connection.execute("UPDATE d0_entries SET key=? WHERE owner=? AND slot=84 AND key=?",
                                       (binary.tree_pack(tuple(decoded)), owner, key))
            else:
                owner, key, value = connection.execute("SELECT owner,key,value FROM d0_entries WHERE slot=83 LIMIT 1").fetchone()
                if mode == "wide_mask":
                    connection.execute("UPDATE d0_entries SET key=? WHERE owner=? AND slot=83 AND key=?",
                                       (binary.natural(1 << 10000), owner, key))
                else:
                    value = (1, 0, 10**9) if mode == "event_pc" else (3,)
                    connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=83 AND key=?",
                                       (binary.tree_pack(value), owner, key))
        yield mode, target


class _SnapshotCase(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=BUILD, prefix="nonrenewable sqlite ")
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name)/"knowledge.sqlite3"


class NonrenewableSQLiteTests(_SnapshotCase):
    def test_nonrenewable_child_without_pid_survives_three_saved_parent_links(self):
        raw = (Call(((100,), (), ()), (Call(((101,), (), ()), (
            Call(((102,), (), ()), PURE),)),)),)
        pool = Pool()
        root, _, values, _ = prepared(raw, {0: 5, 1: 9, 2: 8, 100: 0, 101: 0, 102: 0}, pool, None)
        initial, plan = values, root
        mappings = []
        for _ in range(3):
            child = plan.child(0, 0)
            mappings.append((child.local_to_global, child.header))
            values, plan = child.project(values), child.analysis
        self.assertIsNone(plan.pid)
        self.assertEqual(plan.apply(values, 10**100), (0, 4, 13))
        self.assertEqual(plan.first_zero(values, 0), 1)
        pool.save(self.path)
        with patch("components._split", side_effect=AssertionError("saved NR child split")), \
                patch("components._normalize", side_effect=AssertionError("saved NR child renamed")), \
                patch.object(nonrenewable.EventPlan, "_find_event", side_effect=AssertionError("saved NR event replay")):
            repeated = Pool().load(self.path).analyze(root.pid)
            values = initial
            for mapping, header in mappings:
                child = repeated.child(0, 0)
                self.assertEqual((child.local_to_global, child.header), (mapping, header))
                values, repeated = child.project(values), child.analysis
            self.assertEqual(repeated.apply(values, 10**100), (0, 4, 13))
            self.assertEqual(repeated.first_zero(values, 0), 1)
    def test_malformed_background_and_event_records_load_atomically(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        for mode, bad in corruptions(self.path):
            restored = Pool()
            before = durable(restored)
            with self.subTest(mode=mode), self.assertRaises((ValueError, RuntimeError)), \
                    patch("components._split", side_effect=AssertionError("invalid snapshot recompiled")), \
                    patch("components._normalize", side_effect=AssertionError("invalid snapshot renamed")):
                restored.load(bad)
            self.assertEqual(durable(restored), before)
            self.assertEqual(knowledge(restored.load(self.path)), expected)
    def test_fresh_process_recovers_event_and_numeric_knowledge_without_replay(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        script = r'''
import json,sys
from unittest.mock import patch
import components,d0,d0_guarded,nonrenewable
from test_nonrenewable_sqlite import queries,knowledge,durable
from test_d0_guarded_sqlite import cached_product_only
items=queries()
def forbidden(*a,**kw):raise AssertionError('persisted NR knowledge recomputed')
with patch.object(components,'_materialized_events',forbidden),patch.object(components,'_normalize',forbidden),patch.object(components,'_split',forbidden),patch.object(d0.Pool,'_cook_rows',forbidden),patch.object(nonrenewable.EventPlan,'_find_event',forbidden),patch.object(nonrenewable.EventPlan,'guide',forbidden),patch.object(d0.Support,'successor',forbidden),patch.object(d0_guarded.Flow,'successor',forbidden),patch.object(d0._Matrix,'product',cached_product_only):
 pool=d0.Pool().load(sys.argv[1]);before=durable(pool)
 with patch('sqlite3.connect',forbidden),patch.object(d0_guarded.Flow,'_state',forbidden):
  answers=knowledge(pool,items)
 assert durable(pool)==before,(before,durable(pool))
 print(json.dumps(answers))
'''
        result = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)],
                                cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr[-6500:])
        self.assertEqual(json.loads(result.stdout), json.loads(json.dumps(expected)))

    def test_unvisited_supported_words_and_unsupported_words_stay_lazy(self):
        pool = Pool()
        plan, _, _, _ = prepared(PURE, {0: 5, 1: 9, 2: 8}, pool)
        other, _, _, _ = prepared(UNSUPPORTED, {0: 5, 1: 9, 2: 8}, pool)
        self.assertTrue(plan.complete)
        self.assertFalse(other.complete)
        self.assertEqual(len(pool._nonrenewable), 0)
        pool.save(self.path)
        restored = Pool().load(self.path)
        self.assertEqual(len(restored._nonrenewable), 0)
        self.assertEqual(restored.analyze(plan.pid, L0).apply((5, 9, 8), 10**100), (0, 4, 13))
        self.assertFalse(restored.analyze(other.pid, L0).complete)

    def test_next_partial_chain_resumes_without_recomputing_the_known_suffix(self):
        raw, original, _ = periodic_case()
        pool = Pool()
        plan, program, values, _ = prepared(raw, original, pool)
        solver = plan.parts[0].solver()
        initial = mask(values)
        following = mask(literal(tuple(row for row in program if len(row[0]) == 1), values, 1))
        solver.hits[initial], solver.hits[following] = (2, following), (1, 13, 0)
        pool.save(self.path)
        with patch.object(nonrenewable.EventPlan, "_find_event", side_effect=AssertionError("known NEXT recomputed")):
            restored = Pool().load(self.path)
            repeated = restored.analyze(plan.pid, L0).parts[0].solver()
            self.assertEqual(repeated.first_event(initial, 14), None)
            self.assertEqual(repeated.first_event(initial), (14, 0))
        self.assertEqual(repeated.hits[initial], (1, 14, 0))
        restored.save(self.path)
        self.assertEqual(Pool().load(self.path).analyze(plan.pid, L0).parts[0].solver().hits[initial], (1, 14, 0))
        # A completely explored NEXT cycle proves Never, not a finite delay.
        cycle = Pool()
        cyclic, _, selected, _ = prepared((((0, 1), (2,), (3,)),), {0: 5, 1: 9, 2: 0, 3: 8}, cycle)
        state = mask(selected)
        cyclic.parts[0].solver().hits[state] = (2, state)
        target = self.path.with_name("next cycle.sqlite3")
        cycle.save(target)
        with patch.object(nonrenewable.EventPlan, "_find_event", side_effect=AssertionError("known cycle replayed")):
            repeated = Pool().load(target).analyze(cyclic.pid, L0).parts[0].solver()
            self.assertIsNone(repeated.first_event(state))
            self.assertEqual(repeated.hits[state], (0,))

    def test_partial_and_exact_knowledge_merge_in_both_orders(self):
        raw, original, _ = periodic_case()
        for reverse in (False, True):
            target = self.path.with_name(f"merge{reverse}.sqlite3")
            partial, complete = Pool(), Pool()
            a, program, values, _ = prepared(raw, original, partial)
            b, _, _, _ = prepared(raw, original, complete)
            initial = mask(values)
            following = mask(literal(tuple(row for row in program if len(row[0]) == 1), values, 1))
            a.parts[0].solver().hits[initial] = (2, following)
            self.assertEqual(b.parts[0].solver().first_event(initial), (14, 0))
            for pool in ((complete, partial) if reverse else (partial, complete)):
                pool.save(target)
            solver = Pool().load(target).analyze(a.pid, L0).parts[0].solver()
            self.assertEqual(solver.hits[initial], (1, 14, 0))

    def test_contradictory_next_and_immediate_event_cannot_partially_merge(self):
        raw, original, _ = periodic_case()
        partial, immediate = Pool(), Pool()
        a, program, values, _ = prepared(raw, original, partial)
        b, _, _, _ = prepared(raw, original, immediate)
        initial = mask(values)
        following = mask(literal(tuple(row for row in program if len(row[0]) == 1), values, 1))
        a.parts[0].solver().hits[initial] = (2, following)
        b.parts[0].solver().hits[initial] = (1, 0, 0)
        for reverse in (False, True):
            path = self.path.with_name(f"contradiction{reverse}.sqlite3")
            old, new = (immediate, partial) if reverse else (partial, immediate)
            old.save(path)
            before = snapshot(path)
            with self.assertRaises((ValueError, RuntimeError)):
                new.save(path)
            self.assertEqual(snapshot(path), before)

    def test_wire_records_and_new_file_keep_empty_background_and_typed_plans(self):
        import d0_binary as binary
        pool = Pool()
        expected = knowledge(pool)
        pool.from_matrix(((2, 1), (0, 2))).power(31)
        pool.save(self.path)
        with database(self.path) as connection:
            identities = [binary.tree_unpack(bytes(data)) for data, in connection.execute(
                "SELECT data FROM d0_objects WHERE kind=9")]
            self.assertTrue(any(identity[2] is None and identity[3] == () for identity in identities))
            self.assertTrue(any(identity[2] is not None and identity[3] for identity in identities))
            self.assertGreater(connection.execute("SELECT count(*) FROM d0_entries WHERE slot=84").fetchone()[0], 0)
        target = self.path.with_name("new file.sqlite3")
        restored = Pool().load(self.path)
        before = durable(restored)
        with patch.object(nonrenewable.EventPlan, "_find_event", side_effect=AssertionError("event replay")):
            self.assertEqual(knowledge(restored), expected)
        self.assertEqual(durable(restored), before)
        restored.save(target)
        self.assertEqual(numerical_objects(target), numerical_objects(self.path))
        self.assertEqual(plan_entries(target, (7, 8, 32, 64, 65)), plan_entries(self.path, (7, 8, 32, 64, 65)))

    def test_failed_event_save_rolls_back_and_pool_remains_usable(self):
        pool = Pool()
        prepared(PURE, {0: 5, 1: 9, 2: 8}, pool)
        pool.save(self.path)
        before = snapshot(self.path)
        with database(self.path) as connection:
            connection.execute("CREATE TRIGGER deny_nr BEFORE INSERT ON d0_entries WHEN NEW.slot=83 "
                               "BEGIN SELECT RAISE(ABORT,'intentional event failure'); END")
        expected = knowledge(pool)
        with self.assertRaises((ValueError, RuntimeError, sqlite3.Error)):
            pool.save(self.path)
        self.assertEqual(snapshot(self.path), before)
        self.assertEqual(knowledge(pool), expected)

    def test_saved_observations_resume_a_not_yet_cached_event_answer(self):
        raw, original, _ = observed_periodic_case()
        pool = Pool()
        plan, _, values, _ = prepared(raw, original, pool)
        solver = plan.parts[0].solver()
        self.assertEqual(solver.first_event(mask(values)), (14, 1))
        self.assertTrue(solver.observations)
        solver.hits.clear()
        pool.save(self.path)
        restored = Pool().load(self.path)
        repeated = restored.analyze(plan.pid, L0).parts[0].solver()
        before = dict(repeated.observations)
        with patch.object(nonrenewable, "_boolean", side_effect=AssertionError("saved CUT recomputed")), \
                patch.object(d0.Support, "successor", side_effect=AssertionError("saved path replayed")):
            self.assertEqual(repeated.first_event(mask(values)), (14, 1))
        self.assertEqual(repeated.observations, before)


def native_knowledge(native, items=None):
    answers = []
    for number, values in queries() if items is None else items:
        meta = native.request(f"analyze {number} 0 - - -")
        events = []
        for part in meta["parts"]:
            if part["family"] == "delta":
                selected = tuple(values[v] for v in part["map"])
                event = native.request(f"firstevent {part['word_id']} {mask(selected)}")["event"]
                events.append(None if event is None else tuple(event))
        output = native.request(f"applyl0 {meta['id']} 31 {len(values)} "+" ".join(map(str, values)))["values"]
        zeros = tuple(native.request(f"firstzeroknown {meta['id']} {v} {len(values)} "+
                                     " ".join(map(str, values)))["step"] for v in range(len(values)))
        answers.append((tuple(events), tuple(output), zeros))
    return answers


def assert_native_warm(before, after):
    for name in ("compiles", "successor_computations", "matrix_products", "symbolic_states", "symbolic_advances",
                 "nonrenewable", "event_hits", "event_observations"):
        if name in before and before[name] != after[name]:
            raise AssertionError((name, before[name], after[name]))


class NativeNonrenewableSQLiteTests(_SnapshotCase):
    def test_child_body_event_plan_survives_cross_backend_new_file(self):
        raw = (Call(((100,), (), ()), (Call(((101,), (), ()), (
            Call(((102,), (), ()), PURE),)),)),)
        pool = Pool()
        root, _, values, _ = prepared(raw, {0: 5, 1: 9, 2: 8, 100: 0, 101: 0, 102: 0}, pool, None)
        initial, plan = values, root
        for _ in range(3):
            child = plan.child(0, 0)
            values, plan = child.project(values), child.analysis
        self.assertEqual(plan.apply(values, 10**100), (0, 4, 13))
        pool.save(self.path)
        target = self.path.with_name("native child copy.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            meta = native.request(f"analyze {root.pid}")
            values = initial
            before = native.request("stats")
            for _ in range(3):
                meta = native.request(f"child {meta['id']} 0 0")
                values = tuple(values[v] for v in meta["map"])
            output = native.request(f"applyl0 {meta['id']} {10**100} {len(values)} "+" ".join(map(str, values)))
            self.assertEqual(output["values"], [0, 4, 13])
            assert_native_warm(before, native.request("stats"))
            native.request("save "+json.dumps(target.as_posix()))
        repeated = Pool().load(target).analyze(root.pid)
        values = initial
        with patch("components._split", side_effect=AssertionError("copied child split")):
            for _ in range(3):
                child = repeated.child(0, 0)
                values, repeated = child.project(values), child.analysis
            self.assertEqual(repeated.apply(values, 10**100), (0, 4, 13))

    def test_python_to_native_to_new_file_preserves_all_event_and_foreign_plans(self):
        pool = Pool()
        expected = knowledge(pool)
        matrix = ((2, 1, 0, 0), (0, 2, 0, 0), (0, 0, 1, 1), (0, 0, 0, 1))
        pool.from_matrix(matrix).apply((0, 0, 2, 3), 31)
        pool.save(self.path)
        objects, plans = numerical_objects(self.path), plan_entries(self.path, (7, 8, 32))
        target = self.path.with_name("native new file.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            before = native.request("stats")
            self.assertEqual(native_knowledge(native), expected)
            assert_native_warm(before, native.request("stats"))
            native.request("save "+json.dumps(target.as_posix()))
        self.assertTrue(objects.issubset(numerical_objects(target)))
        self.assertTrue(plans.issubset(plan_entries(target, (7, 8, 32))))
        with patch.object(nonrenewable.EventPlan, "_find_event", side_effect=AssertionError("copied event lost")):
            self.assertEqual(knowledge(Pool().load(target)), expected)

    def test_native_to_python_to_new_file_preserves_all_event_and_foreign_plans(self):
        with Native() as native:
            expected = native_knowledge(native)
            matrix = ((2, 1, 0, 0), (0, 2, 0, 0), (0, 0, 1, 1), (0, 0, 0, 1))
            identifier = native.matrix(matrix)
            native.apply(identifier, (0, 0, 2, 3), 31)
            native.request("save "+json.dumps(self.path.as_posix()))
        objects, plans = numerical_objects(self.path), plan_entries(self.path, (7, 8, 64, 65))
        pool = Pool().load(self.path)
        before = durable(pool)
        with patch.object(nonrenewable.EventPlan, "_find_event", side_effect=AssertionError("imported event replay")):
            self.assertEqual(knowledge(pool), expected)
        self.assertEqual(durable(pool), before)
        target = self.path.with_name("python new file.sqlite3")
        pool.save(target)
        self.assertTrue(objects.issubset(numerical_objects(target)))
        self.assertTrue(plans.issubset(plan_entries(target, (7, 8, 64, 65))))

    def test_partial_next_chain_survives_native_copy_and_merges_exact_answer(self):
        raw, original, _ = periodic_case()
        pool = Pool()
        plan, program, values, _ = prepared(raw, original, pool)
        solver = plan.parts[0].solver()
        initial = mask(values)
        following = mask(literal(tuple(row for row in program if len(row[0]) == 1), values, 1))
        solver.hits[initial], solver.hits[following] = (2, following), (1, 13, 0)
        pool.save(self.path)
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            meta = native.request(f"analyze {plan.pid} 0 - - -")
            self.assertEqual(native.request(f"firstevent {meta['parts'][0]['word_id']} {initial}")["event"], [14, 0])
            native.request("save "+json.dumps(self.path.as_posix()))
        restored = Pool().load(self.path).analyze(plan.pid, L0).parts[0].solver()
        self.assertEqual(restored.hits[initial], (1, 14, 0))
        cycle = Pool()
        cyclic, _, selected, _ = prepared((((0, 1), (2,), (3,)),), {0: 5, 1: 9, 2: 0, 3: 8}, cycle)
        state = mask(selected)
        cyclic.parts[0].solver().hits[state] = (2, state)
        target = self.path.with_name("native next cycle.sqlite3")
        cycle.save(target)
        with Native() as native:
            native.request("load "+json.dumps(target.as_posix()))
            meta = native.request(f"analyze {cyclic.pid} 0 - - -")
            self.assertIsNone(native.request(f"firstevent {meta['parts'][0]['word_id']} {state}")["event"])
            native.request("save "+json.dumps(target.as_posix()))
        repeated = Pool().load(target).analyze(cyclic.pid, L0).parts[0].solver()
        self.assertEqual(repeated.hits[state], (0,))

    def test_malformed_event_background_and_observations_load_atomically(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        for mode, bad in corruptions(self.path):
            with self.subTest(mode=mode), Native() as native:
                before = native.request("stats")
                self.assertIn("error", native.request("load "+json.dumps(bad.as_posix()), allow_error=True))
                self.assertEqual(native.request("stats"), before)
                native.request("load "+json.dumps(self.path.as_posix()))
                self.assertEqual(native_knowledge(native), expected)


if __name__ == "__main__":
    unittest.main()
