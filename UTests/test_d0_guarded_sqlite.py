"""Complete guarded-cache snapshots, branch continuation and native exchange."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import gc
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
from pid import decode, encode
from test_d0_guarded import (CYCLE_RAW, DOUBLE_RAW, L0D0, MUTABLE_RAW,
                            WITNESS_RAW, cook_raw, first_zero, literal, mask_of,
                            matrix_tuple, on_face, remap, selected_matrix)
from test_d0_sqlite import Native, database, n, snapshot as uniform_snapshot, u


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
UNIFORM = ((2, 1, 0), (0, 2, 0), (0, 0, 1))
CASES = ((CYCLE_RAW, ((5, 0, 0, 1, 0, 0), (0, 5, 0, 0, 1, 0))),
         (MUTABLE_RAW, ((5, 0, 1, 7), (5, 0, 0, 7))),
         (DOUBLE_RAW, ((5, 0, 7, 0, 1, 0), (5, 0, 7, 0, 1, 1))),
         (WITNESS_RAW, ((0, 0, 1, 5), (0, 0, 0, 5))))
_PRODUCT = d0._Matrix.product


def snapshot(path):
    result = uniform_snapshot(path)
    with database(path) as connection:
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='d0_guard_programs'").fetchone():
            result["d0_guard_programs"] = connection.execute(
                "SELECT * FROM d0_guard_programs ORDER BY 1,2").fetchall()
    return result


def numerical_objects(path):
    with database(path) as connection:
        return {bytes(row[0]) for row in connection.execute(
            "SELECT data FROM d0_objects WHERE kind=1")}


def plan_entries(path, slots):
    """Compare SQL-ID-bearing plans by mathematical objects, across files."""
    import d0_binary as binary
    with database(path) as connection:
        matrices = {identifier: bytes(data) for identifier, data in connection.execute(
            "SELECT id,data FROM d0_objects WHERE kind=1")}
        records = connection.execute("SELECT owner,slot,key,value FROM d0_entries").fetchall()
    result = set()
    for owner, slot, key, value in records:
        if slot not in slots:
            continue
        key, value = bytes(key), bytes(value)
        reader = binary.Reader(value)
        if slot == 7:
            other = binary.Reader(key)
            key = matrices[other.u()]
            other.end()
            value = matrices[reader.u()]
        elif slot == 8:
            value = matrices[reader.u()]
        elif slot in (32, 65):
            indices = tuple(reader.u() for _ in range(reader.u()))
            value = indices, matrices[reader.u()]
        elif slot == 64:
            value = reader.n()
        else:
            raise AssertionError("plan decoder requires a documented slot")
        reader.end()
        result.add((matrices[owner], slot, key, value))
    return result


def cached_product_only(left, right):
    if (not left.is_identity and not right.is_identity and
            not left.is_zero and not right.is_zero and
            (left.identity, right.identity) not in left.pool._products):
        raise AssertionError("persisted matrix product was recalculated")
    return _PRODUCT(left, right)


def knowledge(pool):
    """Replay exactly the same public requests, for warming and recovery."""
    answers = []
    for raw, inputs in CASES:
        engine, program, labels = cook_raw(pool, raw)
        for original in inputs:
            values = remap(original, labels)
            mask = mask_of(values)
            engine.matrix_for(mask)
            engine.power_for(mask, 31)
            route = engine.trajectory(mask)
            zeros = tuple(engine.first_zero(mask, i) for i in range(engine.width))
            result = tuple(engine.apply(values, 31))
            if result != literal(program, values, 31):
                raise AssertionError("guarded snapshot oracle changed")
            stopped = engine.evaluate(values, 31, stop_variable=0)
            answers.append((result, tuple(route.states), tuple(route.prefix),
                            tuple(route.cycle), route.phase, zeros,
                            tuple(stopped.values), stopped.steps,
                            stopped.first_zero, stopped.terminated))
    uniform = pool.from_matrix(UNIFORM)
    uniform.power(31)
    uniform.trajectory(1)
    answers.append(tuple(uniform.apply((3, 5, 7), 31)))
    return answers


def no_recalculation(before, after):
    for name in ("successor_computations", "matrix_products", "symbolic_states",
                 "symbolic_advances", "guard_states", "guard_expansions"):
        if name in before and after[name] != before[name]:
            raise AssertionError((name, before[name], after[name]))
    for name in before:
        if name.startswith("guard") and not name.endswith("hits"):
            if after[name] != before[name]:
                raise AssertionError((name, before[name], after[name]))


def branch_shape(flow):
    """Mathematical snapshot, replacing local matrix IDs with exact blobs."""
    snap = flow.snapshot(lambda matrix: bytes(matrix.blob))
    _, root, rows, facts, states, resolved, cycles, nodes, zeros, products, aliases = snap
    def state_key(index):
        pc, rid, fid = states[index][:3]
        return pc, rows[rid], facts[fid]
    def ordered(values):
        return tuple(sorted(values, key=repr))
    return (None if root is None else state_key(root),
            ordered((state_key(i), None if s[3] is None else state_key(s[3]),
                     None if s[4] is None else state_key(s[4]), s[5], s[6])
                    for i, s in enumerate(states)),
            ordered((mask, state_key(index)) for mask, index in resolved),
            ordered(cycles),
            ordered((m, nxt, distance, cycles[cid], phase)
                    for m, nxt, distance, cid, phase in nodes),
            ordered(zeros), ordered(products),
            ordered((pc, rows[rid], facts[fid], state_key(index))
                    for pc, rid, fid, index in aliases))


class _CacheTestCase(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=BUILD, prefix="guard sqlite ")
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "knowledge.sqlite3"


class GuardedWireTests(unittest.TestCase):
    def test_independent_generic_tree_and_integer_vectors(self):
        import d0_binary as binary
        fixtures = ((None, b"\0"), (0, b"\1\0"), (-1, b"\2\0"),
                    (1, b"\1\1\1"), (-2, b"\2\1\1"),
                    (256, b"\1\2\0\1"), (-257, b"\2\2\0\1"),
                    ((), b"\3\0"),
                    ((0, -1, None, ()), b"\3\4\1\0\2\0\0\3\0"))
        for value, payload in fixtures:
            self.assertEqual(binary.tree_pack(value), payload)
            self.assertEqual(binary.tree_unpack(payload), value)
        values = (0, 1, 127, 128, 255, 256, 16383, 16384,
                  2**32-1, 2**32, 2**64-1, 2**64, 2**2048+1)
        for value in values:
            self.assertEqual(binary.uint(value), u(value))
            self.assertEqual(binary.natural(value), n(value))
            reader = binary.Reader(u(value)+n(value))
            self.assertEqual((reader.u(), reader.n()), (value, value))
            reader.end()
            for signed in (value, -value-1):
                payload = n(2*signed if signed >= 0 else -2*signed-1)
                self.assertEqual(binary.signed(signed), payload)
                reader = binary.Reader(payload)
                self.assertEqual(reader.s(), signed)
                reader.end()

    def test_generic_tree_handles_deep_and_wide_values_iteratively(self):
        import d0_binary as binary
        depth, leaf = 5000, 7
        value = leaf
        for _ in range(depth):
            value = (value,)
        payload = b"\3\1"*depth+b"\1\1\7"
        self.assertEqual(binary.tree_pack(value), payload)
        decoded = binary.tree_unpack(payload)
        self.assertEqual(binary.tree_pack(decoded), payload)
        for _ in range(depth):
            self.assertIsInstance(decoded, tuple)
            self.assertEqual(len(decoded), 1)
            decoded = decoded[0]
        self.assertEqual(decoded, leaf)
        wide = (None,)*300
        payload = b"\3\xac\2"+b"\0"*300
        self.assertEqual(binary.tree_pack(wide), payload)
        self.assertEqual(binary.tree_unpack(payload), wide)

    def test_malformed_primitive_encodings_are_rejected(self):
        import d0_binary as binary
        malformed = (b"", b"\4", b"\1", b"\1\x80", b"\1\x80\0",
                     b"\3\x81\0\0", b"\1\1", b"\1\1\0",
                     b"\1\2\1\0", b"\3\2\0", b"\0\0", b"\3\0\0",
                     b"\1\0\0", b"\3"+u(2**256))
        for payload in malformed:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                binary.tree_unpack(payload)
        for payload in (b"", b"\x80", b"\x80\0", b"\x81\0"):
            with self.assertRaises(ValueError):
                binary.Reader(payload).u()
        for payload in (b"\1", b"\1\0", b"\2\1\0"):
            with self.assertRaises(ValueError):
                binary.Reader(payload).n()
        for value in ([], {}, 1.5, "x", b"x"):
            with self.assertRaises(TypeError):
                binary.tree_pack(value)


class GuardedSQLiteTests(_CacheTestCase):
    def test_complete_pool_recovers_in_fresh_process_without_recomputation(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        script = r'''
import json,sys
from unittest.mock import patch
import d0,d0_guarded
from test_d0_guarded_sqlite import knowledge,no_recalculation,cached_product_only
def forbidden(*args,**kwargs): raise AssertionError("persisted work was recalculated")
with patch.object(d0,"_materialized_events",forbidden), patch.object(d0.Support,"successor",forbidden), patch.object(d0_guarded.Flow,"successor",forbidden), patch.object(d0._Matrix,"product",cached_product_only):
    pool=d0.Pool().load(sys.argv[1]); before=pool.stats()
    with patch("sqlite3.connect",forbidden), patch.object(d0_guarded.Facts,"status",forbidden), patch.object(d0_guarded.Flow,"_state",forbidden):
        answers=knowledge(pool)
    no_recalculation(before,pool.stats())
    print(json.dumps(dict(answers=answers,stats=pool.stats())))
'''
        result = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)],
                                cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr[-6000:])
        actual = json.loads(result.stdout)
        self.assertEqual(actual["answers"], json.loads(json.dumps(expected)))

    def test_partial_dag_pending_branch_aliases_and_lazy_matrices(self):
        pool = Pool()
        engine, program, labels = cook_raw(pool, DOUBLE_RAW)
        values = remap((5, 0, 7, 0, 1, 0), labels)
        mask = mask_of(values)
        # A Boolean query resolves its face, retaining untouched alternatives.
        engine.trajectory(mask)
        self.assertEqual(engine.flow.stats()['aliases'], 0)
        self.assertTrue(any(child is None for state in engine.flow._states.values()
                            if state.pc < len(program) for child in state.children))
        self.assertTrue(any(state.pc == len(program) and state._matrix is None
                            for state in engine.flow._states.values()))
        alias_pid = encode(DOUBLE_RAW)[0]
        alias = pool.cook(alias_pid)
        self.assertIs(alias.flow, engine.flow)
        before = branch_shape(engine.flow)
        pool.save(self.path)
        restored = Pool().load(self.path)
        recovered, _, _ = cook_raw(restored, DOUBLE_RAW)
        self.assertIs(recovered.flow, restored.cook(alias_pid).flow)
        self.assertEqual(branch_shape(recovered.flow), before)
        with patch.object(type(recovered.flow), "_state",
                          side_effect=AssertionError("resolved path expanded again")):
            recovered.trajectory(mask)
        # Dense materialization stays lazy; the pending true face now expands.
        true_values = remap((5, 0, 7, 0, 1, 1), labels)
        state_count = len(recovered.flow._states)
        self.assertEqual(tuple(recovered.apply(true_values, 7)),
                         literal(program, true_values, 7))
        self.assertGreater(len(recovered.flow._states), state_count)
        self.assertEqual(tuple(recovered.apply(values, 7)), literal(program, values, 7))
        restored.save(self.path)
        again = Pool().load(self.path)
        repeated, _, _ = cook_raw(again, DOUBLE_RAW)
        self.assertEqual(branch_shape(repeated.flow), branch_shape(recovered.flow))

    def test_merge_complementary_branches_without_losing_pending_knowledge(self):
        first, second = Pool(), Pool()
        a, program, labels = cook_raw(first, DOUBLE_RAW)
        b, _, _ = cook_raw(second, DOUBLE_RAW)
        masks = [mask_of(remap(values, labels)) for values in
                 ((5, 0, 7, 0, 1, 0), (5, 0, 7, 0, 1, 1))]
        for engine, mask in zip((a, b), masks):
            engine.matrix_for(mask)
            engine.trajectory(mask)
            engine.power_for(mask, 31)
        first.save(self.path)
        independent = self.path.with_name("second.sqlite3")
        second.save(independent)
        # Merge a separately recovered snapshot, not just two live sessions.
        Pool().load(independent).save(self.path)
        recovered = Pool().load(self.path)
        engine, _, _ = cook_raw(recovered, DOUBLE_RAW)
        before = recovered.stats()
        dag_before = len(engine.flow._states)
        with patch.object(d0._Matrix, "product", cached_product_only):
            for mask in masks:
                self.assertEqual(on_face(engine.matrix_for(mask), mask),
                                 on_face(selected_matrix(program, mask), mask))
                engine.trajectory(mask)
                engine.power_for(mask, 31)
        no_recalculation(before, recovered.stats())
        self.assertEqual(len(engine.flow._states), dag_before)

    def test_snapshots_keep_unresolved_root_and_all_prepared_roots(self):
        pool = Pool()
        engine, _, _ = cook_raw(pool, CYCLE_RAW)
        self.assertFalse(engine.flow._resolved)
        unresolved = branch_shape(engine.flow)
        uniform = pool.from_matrix(UNIFORM)
        uniform.power(17)
        original = pool.stats()
        pool.save(self.path)
        restored = Pool().load(self.path)
        recovered, _, _ = cook_raw(restored, CYCLE_RAW)
        self.assertFalse(recovered.flow._resolved)
        self.assertEqual(branch_shape(recovered.flow), unresolved)
        self.assertEqual(restored.stats()["matrices"], original["matrices"])
        with patch.object(d0._Matrix, "product", side_effect=AssertionError("lost prepared root")):
            self.assertEqual(matrix_tuple(restored.from_matrix(UNIFORM).power(17)),
                             matrix_tuple(uniform.power(17)))
        before = snapshot(self.path)
        restored.save(self.path)
        self.assertEqual(snapshot(self.path), before)

    def test_all_arrays_remain_owned_after_connection_and_input_buffers_die(self):
        pool = Pool()
        expected = knowledge(pool)
        pool.save(self.path)
        restored = Pool().load(self.path)
        gc.collect()
        # Exercise closed-connection storage lifetime and unchanged save.
        with patch("sqlite3.connect", side_effect=AssertionError("SQL in hot query")):
            self.assertEqual(knowledge(restored), expected)
        restored.save(self.path)
        self.assertEqual(knowledge(Pool().load(self.path)), expected)

    def test_guarded_transaction_failure_is_atomic(self):
        pool = Pool()
        cook_raw(pool, DOUBLE_RAW)
        pool.save(self.path)
        before = snapshot(self.path)
        with database(self.path) as connection:
            connection.execute("CREATE TRIGGER deny_guard_entries BEFORE INSERT ON d0_entries "
                               "BEGIN SELECT RAISE(ABORT,'intentional guard write failure'); END")
        knowledge(pool)
        with self.assertRaises((sqlite3.Error, ValueError, RuntimeError)):
            pool.save(self.path)
        self.assertEqual(snapshot(self.path), before)
        self.assertTrue(knowledge(pool))

    def test_malformed_guard_graph_is_rejected_atomically(self):
        import d0_binary as binary
        pool = Pool()
        knowledge(pool)
        pool.save(self.path)
        for mode in ("cycle_child", "phase", "matrix_ref", "certificate"):
            path = self.path.with_name(mode+".sqlite3")
            shutil.copyfile(self.path, path)
            with database(path) as connection:
                owner, data = connection.execute(
                    "SELECT owner,value FROM d0_entries WHERE slot=80 LIMIT 1").fetchone()
                snap = list(binary.tree_unpack(bytes(data)))
                if mode in ("cycle_child", "matrix_ref", "certificate"):
                    states = list(snap[4])
                    index = snap[1] if mode == "cycle_child" else next(
                        i for i, state in enumerate(states) if state[5] is not None)
                    record = list(states[index])
                    if mode == "cycle_child":
                        record[3] = index
                    elif mode == "matrix_ref":
                        record[5] = 10**9
                    else:
                        record[6] = 2
                    states[index] = tuple(record)
                    snap[4] = tuple(states)
                else:
                    nodes = list(snap[7])
                    record = list(nodes[0])
                    record[4] = len(snap[6][record[3]])
                    nodes[0] = tuple(record)
                    snap[7] = tuple(nodes)
                connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=80",
                                   (binary.tree_pack(tuple(snap)), owner))
            restored = Pool()
            before = restored.stats()
            with self.subTest(mode=mode), self.assertRaises((ValueError, RuntimeError, KeyError)):
                restored.load(path)
            self.assertEqual(restored.stats(), before)

    def test_guard_identity_hash_collisions_do_not_merge_programs(self):
        import d0_binary as binary
        with patch.object(binary, "fingerprint", return_value=b"\x42"*8):
            pool = Pool()
            expected = knowledge(pool)
            pool.save(self.path)
            restored = Pool().load(self.path)
            self.assertEqual(knowledge(restored), expected)
            self.assertEqual(restored.stats()["guarded"], len(CASES))


class NativeGuardedSQLiteTests(_CacheTestCase):
    def test_exact_short_state_writes_independent_guarded_parts(self):
        from test_hierarchy import native_query
        from test_l0_total_regression import literal as stopped_literal

        raw = (((0,), (4,), (1,)), ((2,), (4,), (3,)), ((1,), (4,), (0,)),
               ((3,), (4,), (2,)), ((5,), (), (6,)), ((6,), (4,), (7,)))
        pid, names = encode(raw, index_to_name=True)
        rows = decode(pid)
        inputs = ((2, 5, 2, 5, 1, 3, 4, 0), (2, 5, 0, 0, 0, 3, 0, 4),
                  (1 << 112, 0, 4, 9, 1, 1 << 70, 0, 3), (0,)*8)
        inputs = [tuple(values[i] for i in names) for values in inputs]
        pool = Pool()
        root = pool.analyze(pid)
        self.assertGreater(len(root.parts), 1)
        pool.save(self.path)
        target = self.path.with_name('multipart state.sqlite3')
        with Native() as native:
            native.request(f'load {self.path}')
            identifier = native.request(f'analyze {pid} - - - -')['id']
            for horizon in (1, 16, 1, 0, 1):
                for values in inputs:
                    actual = native_query(native, 'applyl0', identifier, values, horizon)
                    self.assertEqual(tuple(actual['values']), literal(rows, values, horizon))
                    for stop in range(len(values)):
                        want = stopped_literal(rows, values, horizon, stop)
                        date = first_zero(rows, mask_of(values), stop)
                        actual = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
                        self.assertEqual((tuple(actual['values']), actual['steps'], actual['first_zero'],
                                          actual['terminated']),
                                         (want.values, want.steps, date, date is not None and date <= horizon))
            native.request(f'save {target}')
        restored = Pool(target).analyze(pid)
        for values in inputs:
            self.assertEqual(restored.apply(values, 16), literal(rows, values, 16))

    def test_sparse_guard_one_pass_at_native_sum_boundaries(self):
        from test_hierarchy import native_query

        # One face adds two coordinates to one result. The other leaves
        # them intact. Moving the guard at the end delays the first zero.
        body = (((0,), (4,), (2,)), ((0,), (3,), (2,)), ((1,), (3,), (2,)),
                ((3,), (), (4,)))
        pid, names = encode(body, index_to_name=True)
        rows = decode(pid)
        variable = names.index(0)
        inputs = tuple(tuple((a, b, 1, guard, 0)[v] for v in names)
                       for a, b in ((2, 3), ((1 << 63)-1, (1 << 63)-1),
                                    (1 << 63, 1 << 63), (1 << 112, 19))
                       for guard in (1, 0))
        pool = Pool()
        root = pool.analyze(pid)
        root.apply(inputs[0], 1)
        pool.save(self.path)
        native_path = self.path.with_name('guard_bound_native.sqlite3')
        with Native() as native:
            native.request('load '+json.dumps(self.path.as_posix()))
            handle = native.request(f'analyze {pid} - - - -')['id']
            before = native.request('stats')
            for _ in range(2):
                for values in inputs:
                    state = literal(rows, values)
                    exact = native_query(native, 'evaluatel0', handle, values, 1, variable)
                    self.assertEqual(tuple(exact['values']), state)
                    date = first_zero(rows, mask_of(values), variable)
                    self.assertEqual(exact['first_zero'], date)
                    self.assertEqual(exact['terminated'], date == 1)
            after = native.request('stats')
            self.assertEqual(after['matrices'], before['matrices'])
            native.request('save '+json.dumps(native_path.as_posix()))
        restored = Pool().load(native_path, programs=[pid]).analyze(pid)
        for values in inputs:
            for steps in (1, 16):
                self.assertEqual(restored.apply(values, steps), literal(rows, values, steps))

    def test_invariance_certificate_merges_preserve_the_stronger_proof(self):
        import d0_binary as binary
        pool = Pool()
        engine, _, _ = cook_raw(pool, (((0,), (1,), (2,)),))
        for values in ((5, 1, 0), (5, 0, 0)):
            engine.apply(values, 31)
        pool.save(self.path)
        unproved = self.path.with_name("unproved.sqlite3")
        shutil.copyfile(self.path, unproved)
        with database(unproved) as connection:
            rows = connection.execute("SELECT owner,value FROM d0_entries WHERE slot=80").fetchall()
            changed = 0
            for owner, data in rows:
                snap = list(binary.tree_unpack(bytes(data)))
                states = []
                for state in snap[4]:
                    record = list(state)
                    if record[6] == 1:
                        record[6] = 0  # A failed sufficient proof is conservative.
                        changed += 1
                    states.append(tuple(record))
                snap[4] = tuple(states)
                connection.execute("UPDATE d0_entries SET value=? WHERE owner=? AND slot=80",
                                   (binary.tree_pack(tuple(snap)), owner))
        self.assertGreater(changed, 0)
        for load_proved in (False, True):
            source = self.path.with_name(f"source_{load_proved}.sqlite3")
            target = self.path.with_name(f"target_{load_proved}.sqlite3")
            shutil.copyfile(self.path if load_proved else unproved, source)
            shutil.copyfile(unproved if load_proved else self.path, target)
            with Native() as native:
                native.request("load "+json.dumps(source.as_posix()))
                native.request("save "+json.dumps(target.as_posix()))
            restored = Pool().load(target)
            recovered, _, _ = cook_raw(restored, (((0,), (1,), (2,)),))
            certificates = [state.certificate for state in recovered.flow._states.values()
                            if state.certificate is not None]
            self.assertEqual(len(certificates), changed)
            self.assertTrue(all(value == 1 for value in certificates))

    def test_partial_dag_cross_backend_keeps_pending_branches_and_aliases(self):
        pool = Pool()
        engine, program, labels = cook_raw(pool, DOUBLE_RAW)
        values = remap((5, 0, 7, 0, 1, 0), labels)
        engine.trajectory(mask_of(values))
        alias_pid = encode(DOUBLE_RAW)[0]
        pool.cook(alias_pid)
        original = branch_shape(engine.flow)
        pool.save(self.path)
        target = self.path.with_name("native partial.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            native.request("save "+json.dumps(target.as_posix()))
        recovered = Pool().load(target)
        partial, _, _ = cook_raw(recovered, DOUBLE_RAW)
        self.assertIs(partial.flow, recovered.cook(alias_pid).flow)
        self.assertEqual(branch_shape(partial.flow), original)
        pending = remap((5, 0, 7, 0, 1, 1), labels)
        self.assertEqual(tuple(partial.apply(pending, 7)), literal(program, pending, 7))

    def test_python_extension_preserves_legacy_aliases(self):
        number, labels = encode(DOUBLE_RAW, limits=L0D0)
        first = remap((5, 0, 7, 0, 1, 0), labels)
        second = remap((5, 0, 7, 0, 1, 1), labels)
        with Native() as native:
            handle = native.request(f'cook {number} 0 0 - -')['id']
            native.request(f'trajectory {handle} {mask_of(first)}')
            native.request('save '+json.dumps(self.path.as_posix()))

        pool = Pool().load(self.path)
        engine, program, _ = cook_raw(pool, DOUBLE_RAW)
        aliases = branch_shape(engine.flow)[-1]
        self.assertTrue(aliases)
        self.assertNotIn(mask_of(second), engine.flow.resolved)
        stop = labels[0]
        answer = engine.evaluate(second, 7, stop_variable=stop)
        self.assertEqual((tuple(answer.values), answer.steps, answer.first_zero, answer.terminated),
                         (literal(program, second), 1, 1, True))
        self.assertEqual(branch_shape(engine.flow)[-1], aliases)
        pool.save(self.path)

        with Native() as native:
            native.request('load '+json.dumps(self.path.as_posix()))
            handle = native.request(f'cook {number} 0 0 - -')['id']
            entry = ' '.join(map(str, second))
            stopped = native.request(f'evaluate {handle} 7 {stop} {len(second)} {entry}')
        self.assertEqual((tuple(stopped['values']), stopped['steps'], stopped['first_zero'],
                          stopped['terminated']), (tuple(answer.values), 1, 1, True))
        recovered, _, _ = cook_raw(Pool().load(self.path), DOUBLE_RAW)
        self.assertEqual(branch_shape(recovered.flow)[-1], aliases)

    def test_initial_zero_stop_snapshot_has_no_unresolved_zero_orphans(self):
        number, labels = encode(CYCLE_RAW, limits=L0D0)
        values = remap((5, 0, 0, 1, 0, 0), labels)
        with Native() as native:
            handle = native.request(f"cook {number} 0 0 - -")["id"]
            before = native.request("stats")
            result = native.request(f"evaluate {handle} {10**100} {labels[1]} {len(values)} "+
                                    " ".join(map(str, values)))
            self.assertEqual(result["values"], list(values))
            self.assertEqual((result["steps"], result["first_zero"], result["terminated"]),
                             (0, 0, True))
            after = native.request("stats")
            for key in ("nodes", "successor_computations", "symbolic_states", "symbolic_advances"):
                self.assertEqual(after[key], before[key], key)
            native.request("save "+json.dumps(self.path.as_posix()))
        restored = Pool().load(self.path)
        engine, _, _ = cook_raw(restored, CYCLE_RAW)
        self.assertFalse(engine.flow._resolved)
        self.assertFalse(engine.flow.nodes)
        self.assertEqual(tuple(engine.evaluate(values, 7, stop_variable=labels[1]).values), values)

    def test_complementary_snapshots_merge_across_backends(self):
        pool = Pool()
        engine, program, labels = cook_raw(pool, DOUBLE_RAW)
        false = remap((5, 0, 7, 0, 1, 0), labels)
        true = remap((5, 0, 7, 0, 1, 1), labels)
        for values in (false,):
            mask = mask_of(values)
            engine.trajectory(mask)
            engine.power_for(mask, 31)
        pool.save(self.path)
        native_path = self.path.with_name("independent native.sqlite3")
        number = encode(DOUBLE_RAW, limits=L0D0)[0]
        with Native() as native:
            handle = native.request(f"cook {number} 0 0 - -")["id"]
            native.request(f"trajectory {handle} {mask_of(true)}")
            native.request(f"powerfor {handle} {mask_of(true)} 31")
            native.request("save "+json.dumps(native_path.as_posix()))
        Pool().load(native_path).save(self.path)
        restored = Pool().load(self.path)
        merged, _, _ = cook_raw(restored, DOUBLE_RAW)
        states = len(merged.flow._states)
        before = restored.stats()
        with patch.object(type(merged.flow), "_state",
                          side_effect=AssertionError("merged branch was forgotten")), \
                patch.object(d0._Matrix, "product", cached_product_only):
            for values in (false, true):
                self.assertEqual(tuple(merged.apply(values, 31)), literal(program, values, 31))
                merged.power_for(mask_of(values), 31)
        no_recalculation(before, restored.stats())
        self.assertEqual(len(merged.flow._states), states)

    def test_python_to_native_then_new_file_retains_entire_pool(self):
        pool = Pool()
        expected = knowledge(pool)
        # Produce a Python projection slot which the native backend ignores.
        projection = ((2, 1, 0, 0), (0, 2, 0, 0),
                      (0, 0, 1, 1), (0, 0, 0, 1))
        pool.from_matrix(projection).apply((0, 0, 2, 3), 31)
        pool.save(self.path)
        with database(self.path) as connection:
            extras = connection.execute("SELECT owner,slot,key,value FROM d0_entries WHERE slot=32").fetchall()
        self.assertTrue(extras)
        original_objects = numerical_objects(self.path)
        original_plans = plan_entries(self.path, (7, 8, 32))
        target = self.path.with_name("native new file.sqlite3")
        with Native() as native:
            native.request("load "+json.dumps(self.path.as_posix()))
            before = native.request("stats")
            for raw, inputs in CASES:
                pid, labels = encode(raw, limits=L0D0)
                handle = native.request(f"cook {pid} 0 0 - -")["id"]
                for original in inputs:
                    values = remap(original, labels)
                    mask = mask_of(values)
                    self.assertEqual(native.apply(handle, values, 31),
                                     literal(decode_program(pid), values, 31))
                    native.request(f"matrixfor {handle} {mask}")
                    native.request(f"powerfor {handle} {mask} 31")
                    native.request(f"trajectory {handle} {mask}")
                    for variable in range(len(values)):
                        native.request(f"firstzero {handle} {mask} {variable}")
            after = native.request("stats")
            for name in ("compiles", "successor_computations", "matrix_products"):
                self.assertEqual(after[name], before[name], name)
            native.request("save "+json.dumps(target.as_posix()))
        self.assertEqual(knowledge(Pool().load(target)), expected)
        self.assertTrue(original_objects.issubset(numerical_objects(target)))
        self.assertTrue(original_plans.issubset(plan_entries(target, (7, 8, 32))))
        with database(target) as connection:
            self.assertEqual(len(connection.execute("SELECT * FROM d0_entries WHERE slot=32").fetchall()),
                             len(extras))

    def test_native_to_python_then_new_file_retains_backend_extras(self):
        with Native() as native:
            for raw, inputs in CASES:
                pid, labels = encode(raw, limits=L0D0)
                handle = native.request(f"cook {pid} 0 0 - -")["id"]
                for original in inputs:
                    values = remap(original, labels)
                    mask = mask_of(values)
                    native.apply(handle, values, 31)
                    native.request(f"matrixfor {handle} {mask}")
                    native.request(f"powerfor {handle} {mask} 31")
                    native.request(f"trajectory {handle} {mask}")
                    for variable in range(len(values)):
                        native.request(f"firstzero {handle} {mask} {variable}")
            handle = native.matrix(UNIFORM)
            native.apply(handle, (3, 5, 7), 31)
            native.request(f"power {handle} 31")
            native.request(f"trajectory {handle} 1")
            native.request("save "+json.dumps(self.path.as_posix()))
        with database(self.path) as connection:
            extras = connection.execute("SELECT * FROM d0_entries WHERE slot IN (64,65)").fetchall()
        self.assertTrue(extras)
        original_objects = numerical_objects(self.path)
        original_plans = plan_entries(self.path, (7, 8, 64, 65))
        pool = Pool().load(self.path)
        before = pool.stats()
        expected = knowledge(pool)
        no_recalculation(before, pool.stats())
        target = self.path.with_name("python new file.sqlite3")
        pool.save(target)
        with database(target) as connection:
            self.assertEqual(len(connection.execute("SELECT * FROM d0_entries WHERE slot IN (64,65)").fetchall()),
                             len(extras))
        self.assertEqual(knowledge(Pool().load(target)), expected)
        self.assertTrue(original_objects.issubset(numerical_objects(target)))
        self.assertTrue(original_plans.issubset(plan_entries(target, (7, 8, 64, 65))))


def decode_program(pid):
    from pid import decode
    return decode(pid, limits=L0D0)


if __name__ == "__main__":
    unittest.main()
