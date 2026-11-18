"""Complete component recipes and explicit child plans across SQLite backends."""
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
from d0 import Pool
from native_test_paths import test_subprocess_env
from pid import Call, encode
from test_d0_guarded_sqlite import (branch_shape, cached_product_only,
                                  numerical_objects, plan_entries)
from test_d0_sqlite import Native, database
from test_l0_components import (ALL_D0_RAW, L0, MIXED_RAW, READONLY_RAW, TREE_RAW,
                                analyzed, mask_of, normalized, project, remap)


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"


def requests():
    cases = ((MIXED_RAW, L0, {0: 5, 1: 0, 2: 9, 3: 4, 4: 2, 6: 1}),
             (READONLY_RAW, L0, {0: 5, 1: 0, 2: 1, 3: 9, 4: 4, 5: 2}),
             (ALL_D0_RAW, L0, {0: 2, 1: 3, 2: 0, 10: 5, 11: 7, 12: 11, 13: 0}),
             (TREE_RAW, None, {v: (1 if v == 13 else v+2)
                              for v in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 14, 15, 16)}))
    return tuple((number, limits, remap(values, labels), bool(raw == TREE_RAW))
                 for raw, limits, values in cases
                 for number, _, labels in (normalized(raw, limits),))


def projection_result(result):
    return tuple(result.indices), tuple(result.values), result.width, result.steps, result.complete


def word_identity(word):
    return word.kind, word.width, word.program


def recipe_identity(plan):
    return plan.width, tuple((word_identity(part.word), tuple(part.local_to_global))
                             for part in plan.parts)


def recipe_state(plan):
    result = []
    for part in plan.parts:
        prepared = part.word.prepared
        if prepared is None:
            state = None
        elif hasattr(prepared, "flow"):
            state = "guarded", branch_shape(prepared.flow)
        else:
            state = "uniform", prepared.width, tuple(prepared.active), bytes(prepared.kernel.blob)
        result.append((word_identity(part.word), tuple(part.local_to_global), state))
    return plan.width, tuple(result), tuple(plan.parameters), tuple(plan.routes), plan.complete


def warm_plan(plan, values):
    result = projection_result(plan.apply_d0(values, 31))
    for part in plan.parts:
        if part.family != "D0":
            continue
        engine = part.prepare()
        local = project(values, part.local_to_global)
        mask = mask_of(local)
        engine.power_for(mask, 31)
        engine.trajectory(mask)
        universe = engine.universe(mask)
        _ = universe.initial_matrix, universe.cycle_matrix
        for variable in part.word.owned:
            engine.first_zero(mask, variable)
    return result


def knowledge(pool, prepared=None):
    answers = []
    for number, limits, values, children in requests() if prepared is None else prepared:
        plan = pool.analyze(number, limits=limits)
        answers.append(warm_plan(plan, values))
        if children:
            for _ in range(3):
                index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
                child = plan.child(index, 0)
                values = tuple(child.project(values))
                plan = child.analysis
                answers.append((tuple(child.local_to_global), child.header, warm_plan(plan, values)))
    return answers


def snapshot(path):
    with database(path) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {table: connection.execute("SELECT * FROM "+table+" ORDER BY "+
                    ("1,2" if table.endswith("programs") else "1,2,3")).fetchall()
                for table in ("d0_objects", "d0_entries", "d0_programs", "d0_guard_programs", "l0_programs")
                if table in tables}


def no_new_knowledge(before, after):
    for name in ("matrices", "supports", "nodes", "successor_computations", "matrix_products",
                 "words", "recipes", "analyses", "child_plans", "symbolic_states", "symbolic_advances"):
        if name in before and before[name] != after[name]:
            raise AssertionError((name, before[name], after[name]))


def namespace_key(number, bounds):
    import d0_binary as binary
    mask = sum(1 << i for i, bound in enumerate(bounds) if bound is not None)
    return (binary.natural(number)+binary.uint(mask)+
            b"".join(binary.uint(bound) for bound in bounds if bound is not None))


def structural_fixture(path):
    pool = Pool()
    expected = knowledge(pool)
    # Removing this body's only instruction leaves all mentioned variables in
    # the header, so a width check alone cannot detect the empty CALL body.
    emptyable = (Call(((0,), (1,), ()), (((1,), (), ()),)),)
    number, _, _ = normalized(emptyable, limits=None)
    pool.analyze(number)
    pool.save(path)
    return expected


def structural_corruptions(source):
    """Well-formed binary records with invalid structural relationships."""
    import d0_binary as binary
    for mode in ("recipe_hole", "recipe_empty", "child_body", "empty_call",
                 "limits_depth", "limits_deltas", "limits_variables", "limits_children"):
        target = source.with_name(mode+".sqlite3")
        shutil.copyfile(source, target)
        with database(target) as connection:
            if mode.startswith("limits_"):
                is_tree = mode in ("limits_depth", "limits_children")
                number = requests()[3 if is_tree else 0][0]
                old = (None, None, None, None) if is_tree else (0, None, None, None)
                bounds = {"limits_depth": (0, None, None, None),
                          "limits_deltas": (0, 0, None, None),
                          "limits_variables": (0, None, 1, None),
                          "limits_children": (None, None, None, 0)}[mode]
                connection.execute("UPDATE l0_programs SET key=? WHERE key=?",
                                   (namespace_key(number, bounds), namespace_key(number, old)))
            else:
                if mode == "child_body":
                    payload = connection.execute("SELECT value FROM d0_entries WHERE slot=82 LIMIT 1").fetchone()[0]
                    _, entries = binary.tree_unpack(bytes(payload))
                    owner = entries[0][1]
                    payload = connection.execute("SELECT data FROM d0_objects WHERE id=?", (owner,)).fetchone()[0]
                elif mode == "empty_call":
                    owner, payload = next((owner, payload) for owner, payload in connection.execute(
                        "SELECT id,data FROM d0_objects WHERE kind=8")
                        if len(binary.tree_unpack(bytes(payload))[2]) == 3)
                else:
                    owner, payload = connection.execute("SELECT id,data FROM d0_objects WHERE kind=7 LIMIT 1").fetchone()
                identity = list(binary.tree_unpack(bytes(payload)))
                if mode == "recipe_hole":
                    identity[1] += 1
                elif mode == "recipe_empty":
                    identity[2] = ()
                elif mode == "empty_call":
                    identity[2] = identity[2][:1]+identity[2][2:]
                else:
                    parts = list(identity[2])
                    word, mapping = parts[0]
                    parts[0] = word, mapping[1:2]+mapping[:1]+mapping[2:]
                    identity[2] = tuple(parts)
                data = binary.tree_pack(tuple(identity))
                connection.execute("UPDATE d0_objects SET data=?,hash=? WHERE id=?",
                                   (data, binary.fingerprint(data), owner))
        yield mode, target


class _CacheTestCase(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=BUILD, prefix="component sqlite ")
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name)/"knowledge.sqlite3"


class ComponentSQLiteTests(_CacheTestCase):
    def test_structural_relationship_corruption_loads_atomically(self):
        expected = structural_fixture(self.path)
        for mode, path in structural_corruptions(self.path):
            pool = Pool()
            before = pool.stats()
            with self.subTest(mode=mode), self.assertRaises((ValueError, RuntimeError)):
                pool.load(path)
            self.assertEqual(pool.stats(), before)
            self.assertEqual(knowledge(pool.load(self.path)), expected)

    def test_fresh_process_recovers_recipes_children_and_math_without_replay(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        script = r'''
import json,sys
from unittest.mock import patch
import components,d0,d0_guarded
from test_l0_sqlite import knowledge,requests,no_new_knowledge
from test_d0_guarded_sqlite import cached_product_only
prepared=requests()
def forbidden(*args,**kwargs): raise AssertionError("persisted component work replayed")
with patch.object(components,"_materialized_events",forbidden),patch.object(components,"_split",forbidden),patch.object(components,"_normalize",forbidden),patch.object(d0,"_materialized_events",forbidden),patch.object(d0.Support,"successor",forbidden),patch.object(d0_guarded.Flow,"successor",forbidden),patch.object(d0._Matrix,"product",cached_product_only):
 pool=d0.Pool().load(sys.argv[1]);before=pool.stats()
 with patch("sqlite3.connect",forbidden),patch.object(d0_guarded.Flow,"_state",forbidden),patch.object(d0_guarded.Facts,"status",forbidden):
  answers=knowledge(pool,prepared)
 no_new_knowledge(before,pool.stats())
 print(json.dumps(dict(answers=answers,stats=pool.stats())))
'''
        result = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)],
                                cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr[-7000:])
        self.assertEqual(json.loads(result.stdout)["answers"], json.loads(json.dumps(expected)))

    def test_unprepared_words_and_partial_guard_dag_remain_lazy(self):
        pool = Pool()
        plan, _, labels = analyzed(pool, MIXED_RAW)
        # Resolve one guarded face, preserving unvisited branches and deltas.
        part = next(part for part in plan.parts if part.family == "D0")
        values = remap({0: 5, 1: 0, 2: 9, 3: 4, 4: 2, 6: 0}, labels)
        engine = part.prepare()
        engine.trajectory(mask_of(project(values, part.local_to_global)))
        unprepared, _, _ = analyzed(pool, ALL_D0_RAW)
        self.assertTrue(all(part.word.prepared is None for part in unprepared.parts))
        original = recipe_state(plan)
        pool.save(self.path)
        restored = Pool().load(self.path)
        repeated, _, _ = analyzed(restored, MIXED_RAW)
        self.assertEqual(recipe_state(repeated), original)
        untouched, _, _ = analyzed(restored, ALL_D0_RAW)
        self.assertTrue(all(part.word.prepared is None for part in untouched.parts))
        self.assertFalse(repeated.complete)
        active = list(values)
        active[labels[6]] = 1
        self.assertTrue(repeated.apply_d0(tuple(active), 7).indices)

    def test_component_words_and_prepared_roots_survive_alias_namespaces(self):
        pool = Pool()
        a, _, _ = analyzed(pool, MIXED_RAW, L0)
        b, _, _ = analyzed(pool, MIXED_RAW, None)
        self.assertIs(a.recipe, b.recipe)
        self.assertIs(a.parts[0].word, b.parts[0].word)
        knowledge(pool)
        pool.from_matrix(((2, 1), (3, 4))).power(31)
        pool.save(self.path)
        restored = Pool().load(self.path)
        aa, _, _ = analyzed(restored, MIXED_RAW, L0)
        bb, _, _ = analyzed(restored, MIXED_RAW, None)
        self.assertIs(aa.recipe, bb.recipe)
        self.assertIs(aa.parts[0].word, bb.parts[0].word)
        with patch.object(d0._Matrix, "product", cached_product_only):
            restored.from_matrix(((2, 1), (3, 4))).power(31)

    def test_child_links_and_pending_body_words_survive_new_file(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        with database(self.path) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM d0_entries WHERE slot=82").fetchone()[0], 3)
        restored = Pool().load(self.path)
        target = self.path.with_name("new file.sqlite3")
        restored.save(target)
        with database(target) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM d0_entries WHERE slot=82").fetchone()[0], 3)
        with patch("components._split", side_effect=AssertionError("child re-split")), \
                patch("components._normalize", side_effect=AssertionError("child renormalized")):
            self.assertEqual(knowledge(Pool().load(target)), expected)

    def test_merging_independently_prepared_parts_and_child_links(self):
        first, second = Pool(), Pool()
        a, _, labels = analyzed(first, ALL_D0_RAW)
        b, _, _ = analyzed(second, ALL_D0_RAW)
        values = remap({0: 2, 1: 3, 2: 0, 10: 5, 11: 7, 12: 11, 13: 0}, labels)
        for plan, index in ((a, 0), (b, 1)):
            part = plan.parts[index]
            engine = part.prepare()
            local = project(values, part.local_to_global)
            engine.apply(local, 31)
            engine.power_for(mask_of(local), 31)
        first.save(self.path)
        independent = self.path.with_name("independent.sqlite3")
        second.save(independent)
        Pool().load(independent).save(self.path)
        restored = Pool().load(self.path)
        plan, _, _ = analyzed(restored, ALL_D0_RAW)
        self.assertTrue(all(part.word.prepared is not None for part in plan.parts))
        before = restored.stats()
        with patch.object(d0._Matrix, "product", cached_product_only):
            plan.apply(values, 31)
        no_new_knowledge(before, restored.stats())

    def test_component_save_failure_rolls_back_all_parent_and_child_data(self):
        pool = Pool()
        analyzed(pool, MIXED_RAW)
        pool.save(self.path)
        before = snapshot(self.path)
        with database(self.path) as connection:
            connection.execute("CREATE TRIGGER deny_component_entries BEFORE INSERT ON d0_entries "
                               "BEGIN SELECT RAISE(ABORT,'intentional component write failure'); END")
        knowledge(pool)
        with self.assertRaises((ValueError, RuntimeError, sqlite3.Error)):
            pool.save(self.path)
        self.assertEqual(snapshot(self.path), before)
        self.assertTrue(knowledge(pool))

    def test_independently_discovered_sibling_child_links_merge_without_reanalysis(self):
        raw = (Call(((0,), (), ()), (
                    ((2,), (99,), (3,)),
                    Call(((4,), (), ()), (((6,), (), (7,)),)),
                )),
               Call(((10,), (), ()), (((3,), (99,), (11,)),
                                      ((12, 13), (), (14,)))))
        number, _, _ = normalized(raw, limits=None)
        expected = []
        for child_index in (0, 1):
            pool = Pool()
            plan = pool.analyze(number)
            index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
            child = plan.child(index, child_index)
            values = tuple(1+i for i in range(plan.width))
            result = warm_plan(child.analysis, child.project(values))
            expected.append((child.local_to_global, child.header, result))
            pool.save(self.path)
        with patch("components._split", side_effect=AssertionError("merged child re-split")), \
                patch("components._normalize", side_effect=AssertionError("merged child renamed")), \
                patch.object(d0._Matrix, "product", cached_product_only):
            pool = Pool().load(self.path)
            plan = pool.analyze(number)
            index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
            before = pool.stats()
            actual = []
            for child_index in (0, 1):
                child = plan.child(index, child_index)
                actual.append((child.local_to_global, child.header,
                               warm_plan(child.analysis, child.project(values))))
            self.assertEqual(actual, expected)
            no_new_knowledge(before, pool.stats())

    def test_malformed_maps_children_and_call_words_load_atomically(self):
        import d0_binary as binary
        pool = Pool()
        knowledge(pool)
        pool.save(self.path)
        for mode in ("duplicate_map", "missing_word", "missing_prepared",
                     "child_index", "child_map", "unbalanced_call", "ancestor_access"):
            path = self.path.with_name(mode+".sqlite3")
            shutil.copyfile(self.path, path)
            with database(path) as connection:
                if mode in ("duplicate_map", "missing_word"):
                    owner, payload = connection.execute(
                        "SELECT id,data FROM d0_objects WHERE kind=7 LIMIT 1").fetchone()
                    identity = list(binary.tree_unpack(bytes(payload)))
                    parts = list(identity[2])
                    wid, mapping = parts[0]
                    if mode == "duplicate_map":
                        mapping = (mapping[0],)*len(mapping)
                    else:
                        wid = 10**9
                    parts[0] = wid, mapping
                    identity[2] = tuple(parts)
                    data = binary.tree_pack(tuple(identity))
                    connection.execute("UPDATE d0_objects SET data=?,hash=? WHERE id=?",
                                       (data, binary.fingerprint(data), owner))
                elif mode == "missing_prepared":
                    connection.execute("UPDATE d0_entries SET value=? WHERE slot=81",
                                       (binary.uint(10**9),))
                elif mode in ("child_index", "child_map"):
                    owner, payload = connection.execute(
                        "SELECT owner,value FROM d0_entries WHERE slot=82 LIMIT 1").fetchone()
                    version, entries = binary.tree_unpack(bytes(payload))
                    entries = list(entries)
                    index, recipe, mapping = entries[0]
                    if mode == "child_index":
                        index = 10**6
                    else:
                        mapping = mapping[1:2]+mapping[:1]+mapping[2:]
                    entries[0] = index, recipe, mapping
                    connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=82",
                                       (binary.tree_pack((version, tuple(entries))), owner))
                else:
                    owner, payload = connection.execute(
                        "SELECT id,data FROM d0_objects WHERE kind=8 LIMIT 1").fetchone()
                    identity = list(binary.tree_unpack(bytes(payload)))
                    events = list(identity[2])
                    if mode == "unbalanced_call":
                        events.pop()
                    else:
                        timer = events[0][1][0][0]
                        index = next(i for i, (tag, row) in enumerate(events) if tag == 0)
                        row = events[index][1]
                        events[index] = 0, ((timer,), row[1], row[2])
                    identity[2] = tuple(events)
                    data = binary.tree_pack(tuple(identity))
                    connection.execute("UPDATE d0_objects SET data=?,hash=? WHERE id=?",
                                       (data, binary.fingerprint(data), owner))
            restored = Pool()
            before = restored.stats()
            with self.subTest(mode=mode), self.assertRaises((ValueError, RuntimeError)):
                restored.load(path)
            self.assertEqual(restored.stats(), before)


def native_plan_knowledge(native, meta, values):
    output = native.request(f"applyd0 {meta['id']} 31 {len(values)} "+" ".join(map(str, values)))
    # Descriptor refresh is an intern lookup, not a PID decode or child build.
    for index, part in enumerate(meta["parts"]):
        if part["family"] != "D0":
            continue
        identifier = part["prepared_id"]
        if identifier is None:
            # applyd0 has prepared it; analyze/child callers refresh descriptor.
            continue
        local = project(values, part["map"])
        mask = mask_of(local)
        native.request(f"powerfor {identifier} {mask} 31")
        native.request(f"trajectory {identifier} {mask}")
        native.request(f"initial {identifier} {mask}")
        native.request(f"cycle {identifier} {mask}")
        for variable in part["owned_local"]:
            native.request(f"firstzero {identifier} {mask} {variable}")
    return tuple(output["indices"]), tuple(output["values"]), output["width"], output["steps"], output["complete"]


def native_knowledge(native, prepared=None):
    answers = []
    for number, limits, values, children in requests() if prepared is None else prepared:
        command = f"analyze {number}"+(" 0 - - -" if limits is L0 or limits == L0 else "")
        meta = native.request(command)
        native_plan_knowledge(native, meta, values)
        meta = native.request(command)
        answers.append(native_plan_knowledge(native, meta, values))
        if children:
            for _ in range(3):
                index = next(i for i, part in enumerate(meta["parts"]) if part["family"] == "call")
                command = f"child {meta['id']} {index} 0"
                child = native.request(command)
                values = project(values, child["map"])
                native_plan_knowledge(native, child, values)
                child = native.request(command)
                meta = child
                answers.append((tuple(child["map"]), tuple(tuple(role) for role in child["header"]),
                                native_plan_knowledge(native, meta, values)))
    return answers


class NativeComponentSQLiteTests(_CacheTestCase):
    def test_hierarchical_evaluation_roundtrips_through_both_engines(self):
        from test_hierarchy import CHILD_GROUPS, fixture, literal_hierarchy, native_query

        pid, program, values, names = fixture(CHILD_GROUPS, (5, 3, 4, 1, 0, 2, 0, 0))
        variable = names.index(1)
        expected = literal_hierarchy(program, values, 4, variable)
        pool = Pool()
        analysis = pool.analyze(pid)
        call_index = next(i for i, part in enumerate(analysis.parts) if part.family == 'call')
        self.assertEqual(pool.stats()['child_plans'], 0)
        self.assertEqual(analysis.evaluate(values, 4, stop_variable=variable).values, expected[0])
        self.assertEqual(pool.stats()['child_plans'], 1)
        body = analysis.child(call_index, 0)
        pool.save(self.path)
        target = self.path.with_name('hierarchy native.sqlite3')
        with Native() as native:
            native.request('load '+json.dumps(self.path.as_posix()))
            info = native.request(f'analyze {pid} - - - -')
            self.assertTrue(info['available'])
            before = native.request('stats')
            result = native_query(native, 'evaluatel0', info['id'], values, 4, variable)
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                              result['terminated']), expected)
            after = native.request('stats')
            self.assertEqual(after['child_analyses'], before['child_analyses'])
            self.assertGreater(after['child_hits'], before['child_hits'])
            native.request('save '+json.dumps(target.as_posix()))
        with patch('components._split', side_effect=AssertionError('saved child recipe rebuilt')):
            reopened = Pool().load(target).analyze(pid)
            changed = tuple(value+1 if name == 1 else value for name, value in zip(names, values))
            result = reopened.evaluate(changed, 4, stop_variable=variable)
            self.assertEqual(reopened.child(call_index, 0).local_to_global, body.local_to_global)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         literal_hierarchy(program, changed, 4, variable))

    def test_shared_accumulator_clock_after_snapshot(self):
        from test_hierarchy import native_query, shared_sinks_case

        pid, values, expected, horizon, stop = shared_sinks_case(nested=True)
        pool = Pool()
        result = pool.analyze(pid).evaluate(values, horizon, stop_variable=stop)
        self.assertEqual((result.values, result.first_zero), (expected, horizon))
        pool.save(self.path)
        copy = self.path.with_name('clock native.sqlite3')
        with Native() as native:
            native.request('load '+json.dumps(self.path.as_posix()))
            analysis = native.request(f'analyze {pid} - - - -')
            native_result = native_query(native, 'evaluatel0', analysis['id'], values, horizon, stop)
            self.assertEqual((tuple(native_result['values']), native_result['first_zero']),
                             (expected, horizon))
            native.request('save '+json.dumps(copy.as_posix()))
        restored = Pool().load(copy).analyze(pid)
        result = restored.evaluate(values, horizon, stop_variable=stop)
        self.assertEqual((result.values, result.first_zero), (expected, horizon))

    def test_corrupt_structural_relationships_do_not_poison_empty_engine(self):
        expected = structural_fixture(self.path)
        for mode, path in structural_corruptions(self.path):
            with self.subTest(mode=mode), Native() as native:
                before = native.request("stats")
                result = native.request("load "+json.dumps(path.as_posix()), allow_error=True)
                self.assertIn("error", result)
                self.assertEqual(native.request("stats"), before)
                native.request("load "+json.dumps(self.path.as_posix()))
                self.assertEqual(native_knowledge(native), expected)

    def test_native_merges_independently_explored_direct_child_links(self):
        raw = (Call(((0,), (), ()), (
                    ((2,), (99,), (3,)),
                    Call(((4,), (), ()), (((6,), (), (7,)),)),
                )),
               Call(((10,), (), ()), (((3,), (99,), (11,)),
                                      ((12, 13), (), (14,)))))
        number, _, _ = normalized(raw, limits=None)
        independent = self.path.with_name("independent child.sqlite3")
        expected = []
        for child_index, path in enumerate((self.path, independent)):
            pool = Pool()
            plan = pool.analyze(number)
            index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
            child = plan.child(index, child_index)
            values = tuple(1+i for i in range(plan.width))
            expected.append((child.local_to_global, child.header,
                             warm_plan(child.analysis, child.project(values))))
            pool.save(path)
        with Native() as native:
            native.request("load "+json.dumps(independent.as_posix()))
            native.request("save "+json.dumps(self.path.as_posix()))
        with patch("components._split", side_effect=AssertionError("native child merge re-split")), \
                patch("components._normalize", side_effect=AssertionError("native child merge renamed")), \
                patch.object(d0._Matrix, "product", cached_product_only):
            pool = Pool().load(self.path)
            plan = pool.analyze(number)
            index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
            before = pool.stats()
            actual = []
            for child_index in (0, 1):
                child = plan.child(index, child_index)
                actual.append((child.local_to_global, child.header,
                               warm_plan(child.analysis, child.project(values))))
            self.assertEqual(actual, expected)
            no_new_knowledge(before, pool.stats())

    def test_python_to_native_to_new_file_keeps_component_and_child_knowledge(self):
        pool = Pool()
        expected = knowledge(pool)
        projection = ((2, 1, 0, 0), (0, 2, 0, 0),
                      (0, 0, 1, 1), (0, 0, 0, 1))
        pool.from_matrix(projection).apply((0, 0, 2, 3), 31)
        pool.save(self.path)
        matrices = numerical_objects(self.path)
        plans = plan_entries(self.path, (7, 8, 32))
        target = self.path.with_name("native new file.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            before = native.request("stats")
            self.assertEqual(native_knowledge(native), expected)
            after = native.request("stats")
            for name in ("compiles", "successor_computations", "matrix_products", "symbolic_states", "symbolic_advances"):
                self.assertEqual(after[name], before[name], name)
            native.request("save "+json.dumps(target.as_posix()))
        self.assertTrue(matrices.issubset(numerical_objects(target)))
        self.assertTrue(plans.issubset(plan_entries(target, (7, 8, 32))))
        with patch("components._split", side_effect=AssertionError("saved child recipe rebuilt")):
            self.assertEqual(knowledge(Pool().load(target)), expected)

    def test_native_to_python_to_new_file_keeps_component_and_child_knowledge(self):
        with Native() as native:
            expected = native_knowledge(native)
            matrix = ((2, 1, 0, 0), (0, 2, 0, 0),
                      (0, 0, 1, 1), (0, 0, 0, 1))
            identifier = native.matrix(matrix)
            native.apply(identifier, (0, 0, 2, 3), 31)
            native.request("save "+json.dumps(self.path.as_posix()))
        matrices = numerical_objects(self.path)
        plans = plan_entries(self.path, (7, 8, 64, 65))
        restored = Pool().load(self.path)
        before = restored.stats()
        self.assertEqual(knowledge(restored), expected)
        no_new_knowledge(before, restored.stats())
        target = self.path.with_name("python new file.sqlite3")
        restored.save(target)
        self.assertTrue(matrices.issubset(numerical_objects(target)))
        self.assertTrue(plans.issubset(plan_entries(target, (7, 8, 64, 65))))
        with patch("components._split", side_effect=AssertionError("saved child recipe rebuilt")):
            self.assertEqual(knowledge(Pool().load(target)), expected)

    def test_unprepared_child_recipes_stay_unprepared_across_native_copy(self):
        pool = Pool()
        number, _, _ = normalized(TREE_RAW, limits=None)
        plan = pool.analyze(number)
        index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
        child = plan.child(index, 0)
        before = recipe_state(child.analysis)
        pool.save(self.path)
        target = self.path.with_name("unprepared copy.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            counts = native.request("stats")
            native.request("save "+json.dumps(target.as_posix()))
            after = native.request("stats")
            for name in ("matrices", "nodes", "successor_computations", "matrix_products"):
                self.assertEqual(after[name], counts[name], name)
        restored = Pool().load(target)
        repeated = restored.analyze(number)
        index = next(i for i, part in enumerate(repeated.parts) if part.family == "call")
        with patch("components._split", side_effect=AssertionError("child re-split")):
            self.assertEqual(recipe_state(repeated.child(index, 0).analysis), before)


if __name__ == "__main__":
    unittest.main()
