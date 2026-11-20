"""Shared SQLite cache checks, including fresh-process and native recovery.

No historical implementation is imported.  Independent binary encoders below
check the documented wire format rather than round-tripping its own encoder.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import contextmanager
import importlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import d0
from d0 import Pool
from native_test_paths import native_executable, test_subprocess_env
from pid import Limits, encode
from test_d0 import first_zero_oracle, matrix_tuple, program_matrix, repeated


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
DENSE = ((2, 1, 1), (1, 1, 1), (1, 1, 2))
PAIR = ((1, 2), (3, 4))
CHAIN = ((0, 0, 0, 0), (1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0))
CYCLE = ((0, 0, 0, 0), (1, 0, 0, 1), (0, 1, 0, 0), (0, 0, 1, 0))
RAW = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (0,)))
PID = encode(RAW)[0]
RANK_DIAGONAL_PID = encode((((1,), (), ()), ((2,), (), ()), ((0,), (), (1, 2)),
                            ((1,), (), (0,)), ((2,), (), (0,)), ((2,), (1,), (0,))))[0]
RANK_DIAGONAL = ((0, 0, 0), (0, 0, 0), (0, 0, 2))
L0D0 = Limits(max_depth=0, max_deltas=0)


class RestoreCatalogTests(unittest.TestCase):
    def test_recipe_and_child_record_are_decoded_once(self):
        from collections import Counter

        import d0_binary
        import d0_sqlite_selection
        from d0_sqlite import load
        from pid import Call
        from test_hierarchy import fixture

        child = Call(((0,), (), (1,)), (((2,), (), ()),))
        pid, _, values, names = fixture((child,), {0: 3, 1: 2, 2: 5})
        observer = names.index(2)
        pool = Pool()
        plan = pool.analyze(pid)
        self.assertEqual(plan.prepare_children(), 1)
        expected = plan.evaluate(values, 7, stop_variable=observer)

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
            path = Path(tmp)/'trees.sqlite'
            pool.save(path)
            with database(path) as connection:
                blobs = Counter(value for value, in connection.execute(
                    'SELECT data FROM d0_objects WHERE kind=7 UNION ALL '
                    'SELECT value FROM d0_entries WHERE slot=82'))
            self.assertEqual(sum(blobs.values()), 3)
            decode = d0_binary.tree_unpack
            for programs in (None, (pid,)):
                for learned in (True, False):
                    with self.subTest(programs=programs, learned=learned):
                        calls = Counter()

                        def unpack(blob):
                            if blob in blobs:
                                calls[blob] += 1
                            return decode(blob)

                        with (patch.object(d0_binary, 'tree_unpack', unpack),
                              patch.object(d0_sqlite_selection, 'tree_unpack', unpack)):
                            restored = load(path, programs=programs, learned=learned)
                        self.assertEqual(calls, blobs)
                        result = restored.analyze(pid).evaluate(values, 7, stop_variable=observer)
                        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                                         (expected.values, expected.steps, expected.first_zero, expected.terminated))

    def test_selected_restore_uses_the_catalog_from_its_snapshot(self):
        from contextlib import closing
        from d0_sqlite import SqliteWindow, load, load_resident

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
            path = Path(tmp)/'catalog.sqlite'
            pool = Pool()
            expected = pool.analyze(7).evaluate((3, 4), 8, stop_variable=0)
            pool.save(path)
            with SqliteWindow(path) as window:
                connection = window.acquire(path, write=False)
                queries = []
                connection.set_trace_callback(queries.append)
                for learned in (False, True):
                    restored = load(path, programs=[7], learned=learned, connection=window)
                    result = restored.analyze(7).evaluate((3, 4), 8, stop_variable=0)
                    self.assertEqual((result.values, result.first_zero), (expected.values, expected.first_zero))
                catalogs = [query for query in queries if 'sqlite_master' in query and "type='table'" in query]
                self.assertEqual(len(catalogs), 2)

                # A subsequent transaction must validate the current metadata,
                # even though it uses the same connection and schema.
                with closing(sqlite3.connect(path, isolation_level=None)) as writer:
                    writer.execute("UPDATE d0_meta SET value='incompatible' WHERE key='enumeration'")
                with self.assertRaisesRegex(ValueError, 'incompatible D0 cache metadata'):
                    load_resident(path, (7, Limits()), connection=window)
                self.assertFalse(connection.in_transaction)

    def test_selected_and_full_validation_are_atomic(self):
        with tempfile.TemporaryDirectory(dir=BUILD if BUILD.is_dir() else HERE) as tmp:
            path = Path(tmp)/"structural.sqlite"
            seed = Pool()
            prepared = seed.cook(PID)
            seed.save(path)
            commands = ("load ", f"loadselectedlearned 1 {PID} - - - - ")
            for mutation in ("wide", "truncated", "sparse", "ladder", "coefficients", "hash"):
                # Both SQLite modes traverse the same prepared core for PID.
                damaged = path.with_name(mutation+".sqlite")
                with database(path) as original, database(damaged) as db:
                    original.backup(db)
                    matrix = db.execute(
                        "SELECT id FROM d0_objects WHERE kind=1 AND data=?", (prepared.kernel.blob,)).fetchone()[0]
                    if mutation in ("wide", "truncated", "sparse"):
                        payload = {
                            "wide": u(2049)+b"\1",
                            "truncated": u(64)+b"\6",
                            "sparse": u(64)+b"\10"+u(1)+u(64**2)+n(1),
                        }[mutation]
                        db.execute("UPDATE d0_objects SET data=?,hash=? WHERE id=?",
                                   (payload, fingerprint(payload), matrix))
                    elif mutation == "ladder":
                        db.execute("INSERT INTO d0_entries VALUES(?,?,?,?)", (matrix, 2, u(1 << 24), u(matrix)))
                    elif mutation == "coefficients":
                        db.execute("INSERT INTO d0_entries VALUES(?,?,?,?)", (matrix, 3, n(3), b"\0"+u(1 << 24)))
                    else:
                        db.execute("UPDATE d0_objects SET hash=X'0000000000000000' WHERE id=?", (matrix,))
                for programs in (None, (PID,)):
                    with self.subTest(mutation=mutation, programs=programs):
                        pool = Pool()
                        before = pool.stats()
                        with self.assertRaises(ValueError):
                            pool.load(damaged, programs=programs)
                        self.assertEqual(pool.stats(), before)
                        pool.load(path, programs=programs)
                        self.assertEqual(pool.cook(PID).apply((2, 3, 5), 1), prepared.apply((2, 3, 5), 1))
                if native_executable("d0", variable="D0_CPP_EXE").is_file():
                    with Native() as native:
                        for command in commands:
                            reply = native.request(command+json.dumps(damaged.as_posix()), allow_error=True)
                            self.assertIn("error", reply)
                            if mutation == "wide":
                                self.assertNotIn("error_kind", reply)
                            self.assertEqual(native.request("stats")["matrices"], 0)
                        native.request(commands[1]+json.dumps(path.as_posix()))
                        self.assertEqual(native.request(f"cook {PID}")["width"], 3)

    def test_restore_is_independent_of_numeric_query_quota(self):
        from d0_small_power import _INTEGER_BITS, numeric_budget

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
            seed = Pool()
            prepared = seed.from_matrix(((1 << 256, 1), (1, 0)))
            prepared.power(5)
            path = Path(tmp)/"unlimited.sqlite"
            seed.save(path)
            with numeric_budget(8):
                restored = Pool(path)
                self.assertEqual(_INTEGER_BITS.get(), 8)
                with self.assertRaisesRegex(RuntimeError, "limite numerico"):
                    restored.from_matrix(((1 << 256, 1), (1, 0))).apply((1, 1), 5)
            self.assertEqual(restored.from_matrix(((1 << 256, 1), (1, 0))).apply((1, 1), 5),
                             prepared.apply((1, 1), 5))

    def test_alternate_matrix_encodings_do_not_pass_canonical_validation(self):
        # The width-five one-bit matrix ties at four payload bytes, so the
        # dense encoding wins. A gratuitous larger integer word also loses.
        tied_sparse = b"\x05\x08\x01\x01\x01\x01"
        wide_word = b"\x01\x04\x02\x00"
        sparse_identity = b"\x01\x08\x01\x00\x01\x01"
        unnecessarily_dense = b"\x02\x06"+(1 << 40).to_bytes(8, "little")+b"\0"*24
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
            path = Path(tmp)/"noncanonical.sqlite"
            Pool().save(path)
            with database(path) as db:
                for bad, kind in ((tied_sparse, 1), (tied_sparse, 2), (wide_word, 1),
                                  (sparse_identity, 1), (unnecessarily_dense, 1)):
                    with self.subTest(kind=kind, bad=bad):
                        db.execute("DELETE FROM d0_objects")
                        db.execute("INSERT INTO d0_objects(kind,hash,data) VALUES(?,?,?)",
                                   (kind, fingerprint(bad), bad))
                        db.commit()
                        with self.assertRaisesRegex(ValueError, "noncanonical"):
                            Pool().load(path)
                        if native_executable("d0", variable="D0_CPP_EXE").is_file():
                            with Native() as native:
                                reply = native.request("load "+json.dumps(path.as_posix()), allow_error=True)
                                self.assertIn("noncanonical", reply["error"])


def u(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def n(value):
    payload = value.to_bytes((value.bit_length()+7)//8, "little")
    return u(len(payload))+payload


def fingerprint(payload):
    value = 14695981039346656037
    for byte in payload:
        value = ((value ^ byte)*1099511628211) & ((1 << 64)-1)
    return value.to_bytes(8, "little")


@contextmanager
def database(path):
    connection = sqlite3.connect(path)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def matrix_blob(matrix):
    size = len(matrix)
    flat = tuple(int(value) for row in matrix for value in row)
    maximum = max(flat, default=0)
    if maximum == 0:
        return u(size)+u(0)
    if all(value == int(i == j) for i, row in enumerate(matrix)
           for j, value in enumerate(row)):
        return u(size)+u(1)
    if maximum == 1:
        bits = sum(value << i for i, value in enumerate(flat))
        dense = u(size)+u(2)+bits.to_bytes((size*size+7)//8, "little")
    else:
        code, width = next(((code, width) for code, width in
                            ((3, 1), (4, 2), (5, 4), (6, 8))
                            if maximum < 1 << (8*width)), (7, None))
        payload = (b"".join(n(value) for value in flat) if width is None else
                   b"".join(value.to_bytes(width, "little") for value in flat))
        dense = u(size)+u(code)+payload
    nonzero = [(i, value) for i, value in enumerate(flat) if value]
    previous, chunks = -1, []
    for position, value in nonzero:
        chunks.append(u(position-previous-1)+n(value))
        previous = position
    sparse = u(size)+u(8)+u(len(nonzero))+b"".join(chunks)
    return sparse if len(sparse) < len(dense) else dense


def snapshot(path):
    with database(path) as connection:
        return {table: connection.execute("SELECT * FROM "+table+" ORDER BY "+
                                         ("1,2" if table == "d0_programs" else "1,2,3")).fetchall()
                for table in ("d0_objects", "d0_entries", "d0_programs")}


def coefficient_rows(path, matrix, steps):
    with database(path) as connection:
        return connection.execute(
            'SELECT e.value FROM d0_entries e JOIN d0_objects o ON o.id=e.owner '
            'WHERE o.kind=1 AND o.data=? AND e.slot=3 AND e.key=?',
            (matrix_blob(matrix), n(steps))).fetchall()


def warm(pool):
    program = pool.cook(PID)
    program.apply((2, 3, 5), 101)
    program.power(101)
    pool.cook(7)
    pool.cook(7, limits=L0D0)
    for matrix, values in ((DENSE, (2, 3, 5)), (PAIR, (7, 11))):
        engine = pool.from_matrix(matrix)
        engine.apply(values, 101)
        engine.power(101)
        engine.trajectory(1)
        for variable in range(len(matrix)):
            engine.first_zero(1, variable)
    pool.from_matrix(((3,),)).apply((11,), 101)
    pool.from_matrix(((2, 0, 0), (0, 3, 0), (0, 0, 5))).apply((0, 7, 0), 101)
    chain = pool.from_matrix(CHAIN)
    chain.trajectory(15)
    for variable in range(4):
        chain.first_zero(15, variable)
    cycle = pool.from_matrix(CYCLE)
    cycle.apply((2, 3, 5, 7), 101)
    cycle.trajectory(1)
    cycle.universe(1).initial_matrix
    cycle.universe(1).cycle_matrix
    return pool


def validate(pool):
    assert pool.cook(PID).apply((2, 3, 5), 101) == repeated(
        ((2, 1, 1), (0, 0, 0), (0, 0, 0)), (2, 3, 5), 101)
    assert pool.cook(7).width == 2
    assert pool.cook(7, limits=L0D0).width == 3
    for matrix, values in ((DENSE, (2, 3, 5)), (PAIR, (7, 11))):
        engine = pool.from_matrix(matrix)
        assert engine.apply(values, 101) == repeated(matrix, values, 101)
        for column in range(len(matrix)):
            basis = tuple(int(i == column) for i in range(len(matrix)))
            assert repeated(engine.power(101), basis, 1) == repeated(matrix, basis, 101)
        assert tuple(engine.trajectory(1).states) == (1, (1 << len(matrix))-1)
    assert pool.from_matrix(((3,),)).apply((11,), 101) == (11*3**101,)
    assert pool.from_matrix(((2, 0, 0), (0, 3, 0), (0, 0, 5))).apply((0, 7, 0), 101) == (0, 7*3**101, 0)
    chain = pool.from_matrix(CHAIN)
    assert chain.first_zero(15, 3) == 4
    assert tuple(chain.trajectory(15).states) == (15, 14, 12, 8, 0)
    cycle = pool.from_matrix(CYCLE)
    assert tuple(cycle.trajectory(1).states) == (1, 2, 4, 8)
    assert cycle.apply((2, 3, 5, 7), 101) == repeated(CYCLE, (2, 3, 5, 7), 101)
    return pool.stats()


class Native:
    def __init__(self, *options):
        executable = native_executable("d0", variable="D0_CPP_EXE")
        if not executable.is_file():
            raise unittest.SkipTest("compile C++/SQLite build/d0 first")
        self.process = subprocess.Popen([str(executable), *options, "--batch"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="ascii", bufsize=1, cwd=HERE)

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        self.process.stdin.close()
        self.process.stdin = None
        output, error = self.process.communicate(timeout=30)
        if kind is None and (output or error or self.process.returncode):
            raise AssertionError((self.process.returncode, output, error))

    def request(self, command, allow_error=False):
        self.process.stdin.write(command+"\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise AssertionError("native process stopped on "+command)
        result = json.loads(line)
        if not allow_error and (result is None or isinstance(result, dict) and "error" in result):
            raise AssertionError((command, result))
        return result

    def matrix(self, matrix):
        return self.request("matrix "+str(len(matrix))+" "+
                            " ".join(str(value) for row in matrix for value in row))["id"]

    def apply(self, identifier, values, horizon=101):
        result = self.request(f"apply {identifier} {horizon} {len(values)} "+
                              " ".join(map(str, values)))
        return tuple(result["values"])


class SQLiteD0Tests(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        if BUILD.resolve().parent != HERE:
            raise RuntimeError("test directory leaves the repository")
        self.temporary = tempfile.TemporaryDirectory(dir=BUILD, prefix="sqlite test ")
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "knowledge.sqlite3"

    def test_independent_wire_vectors_all_matrix_codes(self):
        fixtures = [((0,),), ((1, 0), (0, 1)),
                    ((0, 1, 0), (0, 0, 1), (1, 0, 0))]
        fixtures += [((value, value+1), (value+2, value+3))
                     for value in (2, 256, 65536, 2**32, 2**56, 2**64)]
        fixtures.append(tuple(tuple(2 if i == j else 0 for j in range(16))
                              for i in range(16)))
        pool = Pool()
        for matrix in fixtures:
            pool.from_matrix(matrix)
        pool.save(self.path)
        with database(self.path) as connection:
            objects = connection.execute("SELECT kind,hash,data FROM d0_objects").fetchall()
            metadata = dict(connection.execute("SELECT key,value FROM d0_meta"))
        self.assertEqual(metadata["format"], "pid-d0-sqlite-v1")
        self.assertEqual(metadata["enumeration"], "pid-tree-v1")
        matrices = {bytes(data) for kind, _, data in objects if kind == 1}
        for matrix in fixtures:
            # The scalar zero loses its globally zero row and column.
            reduced = () if matrix == ((0,),) else matrix
            self.assertIn(matrix_blob(reduced), matrices)
        for _, hashed, data in objects:
            self.assertEqual(bytes(hashed), fingerprint(bytes(data)))
        self.assertEqual({matrix_blob(m)[1] for m in fixtures}, set(range(9)))

    def test_wide_resource_reader_verifies_saved_matrix_and_debit(self):
        from d0_binary import matrix_pack, matrix_unpack, tree_pack, tree_unpack
        from test_resources import L0, periodic_resource, prepared

        rows, initial = periodic_resource((64,))
        initial[1] = 7
        plan, _, values, _ = prepared(rows, initial)
        self.assertGreaterEqual(plan.width, 32)
        expected = plan.apply(values, 7)
        plan.pool.save(self.path)

        for field in ('matrix coefficient', 'debit'):
            with self.subTest(field=field):
                damaged = Path(self.temporary.name)/f'{field}.sqlite'
                damaged.write_bytes(self.path.read_bytes())
                with database(damaged) as db:
                    wire, = db.execute('SELECT value FROM d0_entries WHERE slot=101 LIMIT 1').fetchone()
                    _, _, _, operator = tree_unpack(wire)
                    blob, = db.execute('SELECT data FROM d0_objects WHERE id=? AND kind=15',
                                       (operator,)).fetchone()
                    version, matrix, debits = tree_unpack(blob)
                    if field == 'matrix coefficient':
                        blob, = db.execute('SELECT data FROM d0_objects WHERE id=? AND kind=1',
                                           (matrix,)).fetchone()
                        rows = [list(row) for row in matrix_unpack(blob)]
                        row, column = next((row, column) for row, coefficients in enumerate(rows)
                                           for column, value in enumerate(coefficients) if value)
                        rows[row][column] += 1  # Preserve the nonzero count.
                        blob = matrix_pack(rows)
                        matrix = db.execute('INSERT INTO d0_objects(kind,hash,data) VALUES(1,?,?)',
                                            (fingerprint(blob), blob)).lastrowid
                    else:
                        first = ((0, 1),) if debits[0] != ((0, 1),) else ((0, 2),)
                        debits = first, *debits[1:]
                    blob = tree_pack((version, matrix, debits))
                    db.execute('UPDATE d0_objects SET hash=?,data=? WHERE id=?',
                               (fingerprint(blob), blob, operator))
                for selection in (None, ((plan.pid, L0),)):
                    with self.assertRaisesRegex(ValueError, 'resource edge differs from original cuts'):
                        Pool().load(damaged, programs=selection)
        self.assertEqual(Pool(self.path).analyze(plan.pid, L0).apply(values, 7), expected)

    def test_support_codec_keeps_canonical_blobs_in_both_directions(self):
        fixtures = (((0,),), ((1, 0), (0, 1)),
                    tuple(tuple((i+j) % 2 for j in range(8)) for i in range(8)),
                    tuple(tuple((i+j+1) % 2 for j in range(9)) for i in range(9)),
                    tuple(tuple(int(j == (i+1) % 33) for j in range(33)) for i in range(33)))
        expected = {matrix_blob(matrix) for matrix in fixtures}
        self.assertTrue({0, 1, 2, 8} <= {blob[1] for blob in expected})
        pool = Pool()
        for matrix in fixtures:
            pool.from_matrix(matrix)
        pool.save(self.path)
        native_path = self.path.with_name("native-supports.sqlite")
        with Native() as native:
            native.request(f"load {self.path}")
            for matrix in fixtures:
                identifier = native.matrix(matrix)
                values = (1,)*len(matrix)
                self.assertEqual(native.apply(identifier, values, 2), repeated(matrix, values, 2))
            native.request(f"save {native_path}")
        for path in (self.path, native_path):
            with database(path) as connection:
                found = {blob for blob, in connection.execute("SELECT data FROM d0_objects WHERE kind=2")}
            self.assertEqual(found, expected)
            recovered = Pool().load(path)
            for matrix in fixtures:
                values = (1,)*len(matrix)
                self.assertEqual(recovered.from_matrix(matrix).apply(values, 2),
                                 repeated(matrix, values, 2))

    def test_uniform_ancestor_dates_and_canonical_sqlite_cross_reopen(self):
        rows = (((0,), (), (1, 2)), ((1,), (), (0, 3)), ((4,), (), (1,)),
                ((3,), (), (0,)), ((2,), (), (1, 4)))
        limits = Limits(max_depth=0)
        pid, _ = encode(rows, limits=limits)
        matrix = program_matrix(rows)
        pool = Pool()
        analysis = pool.analyze(pid, limits)
        prepared = analysis.parts[0].word.prepare()
        finite, never = (0, 0, 3, 0, 5), (2, 0, 0, 0, 5)
        self.assertEqual(first_zero_oracle(matrix, 20, 4), 2)
        self.assertIsNone(first_zero_oracle(matrix, 17, 4))
        self.assertEqual(analysis.first_zero(finite, 4), 2)
        self.assertEqual(analysis.first_zero_until(finite, 1, 4).status, "UP_TO")
        # Make the never answer a canonical learned fact, alongside one
        # proof-derived answer with no forward graph.
        prepared.trajectory(17)
        self.assertIsNone(prepared.first_zero(17, 4))
        self.assertIsNone(prepared.support.zeros[17, 4])
        self.assertEqual(analysis.first_zero_until(never, 1, 4).status, "NEVER")
        pool.save(self.path)
        with database(self.path) as sql:
            self.assertGreater(sql.execute("SELECT count(*) FROM d0_entries WHERE slot=6").fetchone()[0], 0)
            self.assertFalse(sql.execute("SELECT 1 FROM d0_entries WHERE slot=6 AND key=?",
                                         (u(4)+n(20),)).fetchone())
        target = self.path.with_name("native ancestor.sqlite3")
        with Native() as native:
            native.request(f"loadselectedlearned 1 {pid} 0 - - - {self.path}")
            identifier = native.request(f"analyze {pid} 0 - - -")["id"]
            before = native.request("stats")
            for mask in range(1 << 5):
                values = tuple(i+1 if mask & (1 << i) else 0 for i in range(5))
                args = "5 "+" ".join(map(str, values))
                date = first_zero_oracle(matrix, mask, 4)
                global_result = native.request(f"firstzeroglobal {identifier} 4 {args}")
                self.assertEqual(global_result["status"], "NEVER" if date is None else "FOUND")
                if date is not None:
                    self.assertEqual(global_result["steps"], date)
            self.assertEqual(native.request("stats")["successor_computations"], before["successor_computations"])
            self.assertEqual(native.request(f"firstzerountil {identifier} 1 4 5 0 0 3 0 5"),
                             {"status": "UP_TO", "steps": 1})
            self.assertEqual(native.request(f"firstzerountil {identifier} 2 4 5 0 0 3 0 5"),
                             {"status": "FOUND", "steps": 2})
            self.assertEqual(native.request(f"firstzerountil {identifier} 1 4 5 2 0 0 0 5")["status"], "NEVER")
            result = native.request(f"evaluatel0 {identifier} 1 4 5 0 0 3 0 5")
            self.assertEqual((result["values"], result["first_zero"], result["terminated"]),
                             (list(repeated(matrix, finite, 1)), 2, False))
            native.request(f"save {target}")
        analysis = Pool(target).analyze(pid, limits)
        self.assertEqual(analysis.first_zero(finite, 4), 2)
        self.assertIsNone(analysis.first_zero(never, 4))
        self.assertIn((17, 4), analysis.parts[0].word.prepared.support.zeros)
        state = analysis.evaluate(finite, 1, stop_variable=4)
        self.assertEqual((state.first_zero, state.terminated), (2, False))

    def test_guarded_stop_bounds_survive_sqlite_without_fake_facts(self):
        from test_d0_guarded import BOUND_CASES

        limits = Limits(max_depth=0)
        pool = Pool()
        requests = []
        for pid, mask, stop, date in BOUND_CASES:
            a = pool.analyze(pid, limits)
            values = tuple(1 if mask & (1 << v) else 0 for v in range(a.width))
            before = a.first_zero_until(values, 1 << 96, stop)
            self.assertEqual(before.status, "NEVER" if date is None else "FOUND")
            if date is not None:
                self.assertEqual(before.steps, date)
            self.assertEqual(a.parts[0].word.prepared.support.zeros, {})
            requests.append((pid, values, stop, date))
        pool.save(self.path)
        native_path = self.path.with_name("guard bounds native.sqlite3")
        with Native() as native:
            native.request(f"load {self.path}")
            before = native.request("stats")
            for pid, values, stop, date in requests:
                identifier = native.request(f"analyze {pid} 0 - - -")["id"]
                args = " ".join(map(str, (len(values), *values)))
                result = native.request(f"firstzerountil {identifier} {1 << 96} {stop} {args}")
                self.assertEqual(result["status"], "NEVER" if date is None else "FOUND")
                if date is not None:
                    self.assertEqual(result["steps"], date)
            self.assertEqual(native.request("stats")["nodes"], before["nodes"])
            native.request(f"save {native_path}")
        reopened = Pool(native_path)
        for pid, values, stop, date in requests:
            result = reopened.analyze(pid, limits).first_zero_until(values, 1 << 96, stop)
            self.assertEqual(result.status, "NEVER" if date is None else "FOUND")
            if date is not None:
                self.assertEqual(result.steps, date)

    def test_native_uniform_wide_stop_reads_predecessors(self):
        width = 68
        rows = [[0]*width for _ in range(width)]
        for v in range(1,width):
            rows[v][v] = 1
        rows[0][65] = 1
        with Native() as native:
            handle = native.matrix(rows)
            for mask, date in ((1, 1), (1 | (1 << 65), None), ((1 << width)-1, None)):
                self.assertEqual(native.request(f"firstzero {handle} {mask} 0"), {"step": date})

    def test_recovery_in_new_process_forbids_recomputation(self):
        warm(Pool()).save(self.path)
        script = r'''
import json,sys
from unittest.mock import patch
import d0
from test_d0_sqlite import validate
def forbidden(*args, **kwargs): raise AssertionError("persisted work was recalculated")
with patch.object(d0,"_materialized_events",forbidden), patch.object(d0.Support,"successor",forbidden), patch.object(d0._Matrix,"product",forbidden), patch.object(d0,"pow",forbidden,create=True):
    pool=d0.Pool(); pool.load(sys.argv[1]); before=pool.stats(); after=validate(pool)
    assert after["successor_computations"]==before["successor_computations"]
    assert after["matrix_products"]==before["matrix_products"]
    print(json.dumps(after))
'''
        process = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)],
                                 cwd=HERE, env=test_subprocess_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(process.returncode, 0, process.stderr[-6000:])
        self.assertGreater(json.loads(process.stdout)["matrices"], 0)

    def test_saved_caches_are_shared_and_no_sql_is_needed_hot(self):
        warm(Pool()).save(self.path)
        pool = Pool().load(self.path)
        with patch("sqlite3.connect", side_effect=AssertionError("SQL in hot query")), \
                patch.object(d0, "_materialized_events", side_effect=AssertionError("decoded cached PID")):
            validate(pool)
        a = pool.from_matrix(DENSE)
        b = pool.from_matrix(((5, 6, 7), (8, 9, 10), (11, 12, 13)))
        self.assertEqual(a.support_id, b.support_id)
        before = pool.stats()["successor_computations"]
        b.trajectory(1)
        self.assertEqual(pool.stats()["successor_computations"], before)

    def test_program_namespaces_survive_independently(self):
        pool = Pool()
        pool.cook(7)
        pool.cook(7, limits=L0D0)
        pool.save(self.path)
        with database(self.path) as connection:
            keys = {bytes(row[0]) for row in connection.execute("SELECT key FROM d0_programs")}
        self.assertIn(n(7)+u(0), keys)
        self.assertIn(n(7)+u(3)+u(0)+u(0), keys)
        recovered = Pool(self.path)
        self.assertEqual(recovered.cook(7).width, 2)
        self.assertEqual(recovered.cook(7, limits=L0D0).width, 3)
        recovered.close()

    def test_save_merges_pools_and_preserves_other_tables(self):
        first, second = Pool(), Pool()
        first.from_matrix(DENSE).power(101)
        second.from_matrix(PAIR).power(17)
        first.save(self.path)
        with database(self.path) as connection:
            connection.execute("CREATE TABLE future_backend(payload BLOB)")
            connection.execute("INSERT INTO future_backend VALUES(?)", (b"\x00future\xff",))
        second.save(self.path)
        recovered = Pool().load(self.path)
        with patch.object(d0._Matrix, "product", side_effect=AssertionError("lost saved power")):
            recovered.from_matrix(DENSE).power(101)
            recovered.from_matrix(PAIR).power(17)
        with database(self.path) as connection:
            self.assertEqual(connection.execute("SELECT payload FROM future_backend").fetchall(),
                             [(b"\x00future\xff",)])
        before = snapshot(self.path)
        recovered.save(self.path)
        self.assertEqual(snapshot(self.path), before)

    def test_diagonal_partial_factors_merge(self):
        matrix = ((2, 0, 0), (0, 3, 0), (0, 0, 5))
        first, second = Pool(), Pool()
        first.from_matrix(matrix).apply((7, 0, 0), 101)
        second.from_matrix(matrix).apply((0, 11, 0), 101)
        first.save(self.path)
        second.save(self.path)
        recovered = Pool().load(self.path)
        with patch.object(d0, "pow", side_effect=AssertionError("lost diagonal factor"), create=True):
            self.assertEqual(recovered.from_matrix(matrix).apply((7, 11, 0), 101),
                             (7*2**101, 11*3**101, 0))

    def test_foreign_object_kinds_and_slots_are_preserved(self):
        warm(Pool()).save(self.path)
        payload = b"\x00future-object\xff"
        with database(self.path) as connection:
            identifier = connection.execute("SELECT max(id)+1000 FROM d0_objects").fetchone()[0]
            connection.execute("INSERT INTO d0_objects VALUES(?,?,?,?)",
                               (identifier, 99, b"future hash", payload))
            connection.executemany("INSERT INTO d0_entries VALUES(?,?,?,?)",
                                   ((identifier, slot, b"\x01", b"\xffforeign-entry\x00")
                                    for slot in (140, 141, 987)))
        before = snapshot(self.path)
        Pool().load(self.path).save(self.path)
        self.assertEqual(snapshot(self.path), before)

    def test_fingerprint_collisions_compare_full_content(self):
        binary = importlib.import_module("d0_binary")
        with patch.object(binary, "fingerprint", return_value=b"\x42"*8):
            first = Pool()
            first.from_matrix(DENSE)
            first.save(self.path)
            second = Pool()
            second.from_matrix(PAIR)
            second.save(self.path)
            recovered = Pool().load(self.path)
            self.assertEqual(matrix_tuple(recovered.from_matrix(DENSE).matrix), DENSE)
            self.assertEqual(matrix_tuple(recovered.from_matrix(PAIR).matrix), PAIR)

    def test_failed_write_rolls_back_entire_batch(self):
        warm(Pool()).save(self.path)
        with database(self.path) as connection:
            connection.execute("CREATE TRIGGER deny_entries BEFORE INSERT ON d0_entries "
                               "BEGIN SELECT RAISE(ABORT,'intentional write failure'); END")
        before = snapshot(self.path)
        fresh = Pool()
        fresh.from_matrix(((7, 8), (9, 10))).power(17)
        with self.assertRaises((sqlite3.Error, ValueError, RuntimeError)):
            fresh.save(self.path)
        self.assertEqual(snapshot(self.path), before)

    def test_incompatible_metadata_and_corrupt_blobs_load_atomically(self):
        for mode in ("format", "trailing", "truncated", "overlong_uleb"):
            path = self.path.with_name(mode+".sqlite3")
            pool = Pool()
            pool.from_matrix(DENSE)
            pool.save(path)
            with database(path) as connection:
                if mode == "format":
                    connection.execute("UPDATE d0_meta SET value='unsupported' WHERE key='format'")
                else:
                    identifier, data = connection.execute(
                        "SELECT id,data FROM d0_objects WHERE kind=1 LIMIT 1").fetchone()
                    data = bytes(data)
                    data = (data+b"\x00" if mode == "trailing" else b"" if mode == "truncated"
                            else bytes((data[0] | 128, 0))+data[1:])
                    connection.execute("UPDATE d0_objects SET hash=?,data=? WHERE id=?",
                                       (fingerprint(data), data, identifier))
            recovered = Pool()
            before = recovered.stats()
            with self.subTest(mode=mode), self.assertRaises((ValueError, RuntimeError, sqlite3.Error)):
                recovered.load(path)
            self.assertEqual(recovered.stats(), before)

    def test_load_requires_empty_pool_and_context_saves_clean_exit(self):
        with Pool(self.path) as pool:
            pool.cook(PID).apply((2, 3, 5), 101)
        recovered = Pool()
        recovered.load(self.path)
        self.assertEqual(recovered.cook(PID).width, 3)
        with self.assertRaises(ValueError):
            recovered.load(self.path)
        self.assertEqual(recovered.cook(PID).apply((2, 3, 5), 2), (24, 0, 0))

    def test_python_to_cpp_preserves_shared_knowledge(self):
        pool = warm(Pool())
        projected = ((2, 1, 0, 0), (0, 2, 0, 0),
                     (0, 0, 1, 1), (0, 0, 0, 1))
        pool.from_matrix(projected).apply((0, 0, 2, 3), 101)
        pool.save(self.path)
        with database(self.path) as connection:
            projections = connection.execute("SELECT * FROM d0_entries WHERE slot=32").fetchall()
        self.assertTrue(projections)
        with Native() as native:
            native.request('load '+json.dumps(self.path.as_posix()))
            before = native.request("stats")
            handle = native.request("cook "+str(PID))["id"]
            self.assertEqual(native.apply(handle, (2, 3, 5)),
                             repeated(((2, 1, 1), (0, 0, 0), (0, 0, 0)), (2, 3, 5), 101))
            self.assertEqual(native.request("cook 7")["width"], 2)
            self.assertEqual(native.request("cook 7 0 0 - -")["width"], 3)
            for matrix, values in ((DENSE, (2, 3, 5)), (PAIR, (7, 11))):
                handle = native.matrix(matrix)
                self.assertEqual(native.apply(handle, values), repeated(matrix, values, 101))
                native.request(f"trajectory {handle} 1")
                native.request(f"power {handle} 101")
            handle = native.matrix(CHAIN)
            self.assertEqual(native.request(f"firstzero {handle} 15 3")["step"], 4)
            handle = native.matrix(CYCLE)
            self.assertEqual(native.request(f"trajectory {handle} 1")["states"], [1, 2, 4, 8])
            self.assertEqual(native.apply(handle, (2, 3, 5, 7)), repeated(CYCLE, (2, 3, 5, 7), 101))
            after = native.request("stats")
            for key in ("compiles", "successor_computations", "matrix_products"):
                self.assertEqual(after[key], before[key], key)
            native.request('save '+json.dumps(self.path.as_posix()))
        with database(self.path) as connection:
            self.assertEqual(connection.execute("SELECT * FROM d0_entries WHERE slot=32").fetchall(),
                             projections)
        validate(Pool().load(self.path))

    def test_cpp_to_python_recovery_without_decode_or_products(self):
        with Native() as native:
            handle = native.request("cook "+str(PID))["id"]
            native.apply(handle, (2, 3, 5))
            native.request(f"power {handle} 101")
            native.request("cook 7")
            native.request("cook 7 0 0 - -")
            for matrix, values in ((DENSE, (2, 3, 5)), (PAIR, (7, 11))):
                handle = native.matrix(matrix)
                native.apply(handle, values)
                native.request(f"power {handle} 101")
                native.request(f"trajectory {handle} 1")
                for variable in range(len(matrix)):
                    native.request(f"firstzero {handle} 1 {variable}")
            handle = native.matrix(((3,),))
            native.apply(handle, (11,))
            handle = native.matrix(((2, 0, 0), (0, 3, 0), (0, 0, 5)))
            native.apply(handle, (0, 7, 0))
            handle = native.matrix(CHAIN)
            native.request(f"trajectory {handle} 15")
            for variable in range(4):
                native.request(f"firstzero {handle} 15 {variable}")
            handle = native.matrix(CYCLE)
            native.apply(handle, (2, 3, 5, 7))
            native.request(f"trajectory {handle} 1")
            native.request(f"initial {handle} 1")
            native.request(f"cycle {handle} 1")
            native.request('save '+json.dumps(self.path.as_posix()))
        def forbidden(*args, **kwargs):
            raise AssertionError("native persisted work was recalculated")
        with patch.object(d0, "_materialized_events", forbidden), \
                patch.object(d0.Support, "successor", forbidden), \
                patch.object(d0._Matrix, "product", forbidden):
            recovered = Pool().load(self.path)
            before = recovered.stats()
            after = validate(recovered)
            self.assertEqual(after["successor_computations"], before["successor_computations"])
            self.assertEqual(after["matrix_products"], before["matrix_products"])

    def test_python_rank_one_diagonal_keeps_its_vector_format(self):
        from d0_binary import vector

        pool = Pool()
        self.assertEqual(pool.cook(RANK_DIAGONAL_PID).apply((1, 2, 3), 13), (0, 0, 3*2**13))
        pool.save(self.path)
        expected = [(u(1)+vector((0, 0, 2**13)),)]
        self.assertEqual(coefficient_rows(self.path, RANK_DIAGONAL, 13), expected)
        copy = self.path.with_name('python-copy.sqlite3')
        Pool(self.path).save(copy)
        self.assertEqual(coefficient_rows(copy, RANK_DIAGONAL, 13), expected)

    def test_rank_one_merge_rejects_incomplete_cubic_coefficients_atomically(self):
        from d0_binary import vector

        matrix = ((1, 1, 1),)*3
        pool = Pool()
        pool.from_matrix(matrix).power(5)
        pool.save(self.path)
        scalar = u(0)+vector((81,))
        self.assertEqual(coefficient_rows(self.path, matrix, 5), [(scalar,)])
        for values in ((0, None, 27), (0, 0, None), (0, None, None), (None, 0, 27)):
            with self.subTest(values=values):
                with database(self.path) as db:
                    db.execute('UPDATE d0_entries SET value=? WHERE slot=3 AND key=?',
                               (u(3)+vector(values), n(5)))
                before = snapshot(self.path)
                with self.assertRaisesRegex(ValueError, 'rank-one coefficient recipe'):
                    pool.save(self.path)
                self.assertEqual(snapshot(self.path), before)
        with database(self.path) as db:
            db.execute('UPDATE d0_entries SET value=? WHERE slot=3 AND key=?',
                       (u(3)+vector((0, 0, 27)), n(5)))
        pool.save(self.path)
        self.assertEqual(matrix_tuple(Pool(self.path).from_matrix(matrix).power(5)), ((81,)*3,)*3)

    def test_rank_one_diagonal_scalar_survives_cross_engine_recovery(self):
        from d0_binary import vector

        pid, matrix = RANK_DIAGONAL_PID, RANK_DIAGONAL
        power = ((0, 0, 0), (0, 0, 0), (0, 0, 2**13))
        values = (1, 2, 3)
        expected = repeated(matrix, values, 13)
        scalar = u(0)+vector((2**12,))
        with Native('--in-process') as native:
            handle = native.request(f'cook {pid}')['id']
            self.assertEqual(matrix_tuple(native.request(f'matrixfor {handle} 7')['matrix']), matrix)
            self.assertEqual(native.apply(handle, values, 13), expected)
            self.assertEqual(matrix_tuple(native.request(f'powerfor {handle} 7 13')['matrix']), power)
            native.request('save '+json.dumps(self.path.as_posix()))

        self.assertEqual(coefficient_rows(self.path, matrix, 13), [(scalar,)])
        for selection in (None, (pid,)):
            with self.subTest(selection=selection):
                recovered = Pool().load(self.path, programs=selection)
                self.assertEqual(tuple(recovered._matrix(matrix).coefficients[13]), (0, 0, 2**13))
                cooked = recovered.cook(pid)
                self.assertEqual(cooked.apply(values, 13), expected)
                self.assertEqual(matrix_tuple(cooked.power_for(7, 13)), power)

        fresh = self.path.with_name('python.sqlite3')
        recovered.save(fresh)
        self.assertEqual(coefficient_rows(fresh, matrix, 13), [(scalar,)])
        learned = Pool()
        learned.cook(pid).apply(values, 13)
        learned.save(fresh)
        self.assertEqual(coefficient_rows(fresh, matrix, 13), [(scalar,)])
        with database(fresh) as connection:
            # Older Python snapshots may only know one coordinate. Merge the
            # compatible scalar back without dropping GMP's usable rank factor.
            connection.execute('UPDATE d0_entries SET value=? WHERE slot=3 AND key=? '
                               'AND owner=(SELECT id FROM d0_objects WHERE kind=1 AND data=?)',
                               (u(1)+vector((0, None, None)), n(13), matrix_blob(matrix)))
        recovered.save(fresh)
        self.assertEqual(coefficient_rows(fresh, matrix, 13), [(scalar,)])
        with Native('--in-process') as native:
            native.request('load '+json.dumps(fresh.as_posix()))
            handle = native.request(f'cook {pid}')['id']
            before = native.request('stats')['power_misses']
            self.assertEqual(native.apply(handle, values, 13), expected)
            self.assertEqual(matrix_tuple(native.request(f'powerfor {handle} 7 13')['matrix']), power)
            self.assertEqual(native.request('stats')['power_misses'], before)

    def test_rank_one_diagonal_scalar_rejects_invalid_records(self):
        from d0_binary import vector

        rank_one = ((0, 0, 0), (0, 2, 0), (0, 0, 0))
        rank_two = ((3, 0, 0), (0, 2, 0), (0, 0, 0))
        pool = Pool()
        for matrix in (rank_one, rank_two):
            pool._matrix(matrix)
        pool.save(self.path)
        for matrix, steps, coefficients in ((rank_two, 13, (1,)), (rank_one, 0, (1,)),
                                             (rank_one, 13, (-1,)), (rank_one, 13, (0,)),
                                             (rank_one, 13, (None,)), (rank_one, 13, (1, 2))):
            with self.subTest(matrix=matrix, steps=steps, coefficients=coefficients):
                with database(self.path) as connection:
                    connection.execute('DELETE FROM d0_entries WHERE slot=3')
                    connection.execute('INSERT INTO d0_entries SELECT id,3,?,? FROM d0_objects '
                                       'WHERE kind=1 AND data=?',
                                       (n(steps), u(0)+vector(coefficients), matrix_blob(matrix)))
                with self.assertRaises(ValueError):
                    Pool(self.path)

    def test_cpp_restores_power_target_also_used_as_a_base(self):
        from d0_binary import Reader

        # The square is referenced as a power before SQLite restoration
        # also promotes it to the base of its own cached powers.
        rows = ((1, 2, 4), (0, 1, 1), (1, 0, 0))
        values = (2, 3, 5)
        pool = Pool()
        matrix = pool.from_matrix(rows).kernel
        square = matrix.product(matrix)
        matrix.powers = {1: matrix, 2: square}
        square.power(3)
        pool.save(self.path)
        with database(self.path) as connection:
            owner, target = connection.execute(
                "SELECT owner,value FROM d0_entries WHERE slot=1 AND key=?", (n(2),)
            ).fetchone()
            target = Reader(target).u()
            self.assertLess(owner, target)
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM d0_entries WHERE owner=? AND slot=1 AND key=?", (target, n(1))
            ).fetchone())
        restored = self.path.with_name('native.sqlite3')
        with Native() as native:
            native.request('load '+json.dumps(self.path.as_posix()))
            handle = native.matrix(rows)
            self.assertEqual(native.apply(handle, values, 6), repeated(rows, values, 6))
            square_handle = native.matrix(tuple(map(tuple, square.array)))
            self.assertEqual(native.apply(square_handle, values, 3), repeated(rows, values, 6))
            native.request('save '+json.dumps(restored.as_posix()))
        self.assertEqual(Pool().load(restored).from_matrix(rows).apply(values, 6),
                         repeated(rows, values, 6))

    def test_cpp_dense_products_at_limb_and_budget_boundaries(self):
        matrices = [tuple(tuple((1 << bits)-1-(i*3+j)**2 for j in range(4))
                          for i in range(4)) for bits in (45, 63, 64)]
        squares = [tuple(tuple(sum(rows[i][k]*rows[k][j] for k in range(4))
                               for j in range(4)) for i in range(4)) for rows in matrices]
        with Native() as native:
            for matrix, square in zip(matrices, squares):
                handle = native.matrix(matrix)
                self.assertEqual(matrix_tuple(native.request(f'power {handle} 2')['matrix']), square)
            native.request('save '+json.dumps(self.path.as_posix()))
        pool = Pool().load(self.path)
        for matrix, square in zip(matrices, squares):
            self.assertEqual(matrix_tuple(pool.from_matrix(matrix).power(2)), square)
        with Native('--max-bits', '91') as native:
            handle = native.matrix(matrices[0])
            self.assertIn('error', native.request(f'power {handle} 2', allow_error=True))

    def test_cpp_restores_explicit_power_shared_with_a_binary_square(self):
        from d0_binary import Reader, uint

        rows = (((1 << 640)+1, 1, 1), (1, 1, 0), (0, 0, 1))
        pool = Pool()
        matrix = pool.from_matrix(rows).kernel
        square = matrix.product(matrix)
        matrix.powers = {1: matrix, 2: square}
        matrix.squares = [matrix, square]
        pool.save(self.path)
        with database(self.path) as connection:
            owner, target = connection.execute(
                'SELECT owner,value FROM d0_entries WHERE slot=1 AND key=?', (n(2),)
            ).fetchone()
            self.assertEqual(connection.execute(
                'SELECT value FROM d0_entries WHERE owner=? AND slot=2 AND key=?', (owner, uint(1))
            ).fetchone(), (target,))
            # Leave the shared target as a cache object, without an independent
            # record that causes it to be loaded as a base matrix.
            connection.execute('DELETE FROM d0_entries WHERE owner=?', (Reader(target).u(),))
        with Native() as native:
            native.request('load '+json.dumps(self.path.as_posix()))
            identifier = native.matrix(rows)
            before = native.request('stats')['power_misses']
            self.assertEqual(matrix_tuple(native.request(f'power {identifier} 2')['matrix']),
                             matrix_tuple(square.array))
            self.assertEqual(native.request('stats')['power_misses'], before)
            native.request('save '+json.dumps(self.path.as_posix()))
        self.assertEqual(Pool().load(self.path).from_matrix(rows).apply((2, 3, 5), 2),
                         repeated(rows, (2, 3, 5), 2))

    def test_cached_cyclic_powers_keep_exact_large_keys_across_reopen(self):
        def expected(steps):
            return tuple(tuple(int(j == ((i + steps) % 3 if i < 3 else i))
                               for j in range(4)) for i in range(4))

        matrix = expected(1)
        exponents = tuple((1 << bit) + offset
                          for bit in (63, 64, 123, 127, 128, 259, 511, 512, 1023)
                          for offset in (1, 2))
        with Native() as native:
            handle = native.matrix(matrix)
            before = native.request('stats')['power_misses']
            for steps in exponents + exponents[::-1]:
                power = native.request(f'power {handle} {steps}')['matrix']
                self.assertEqual(matrix_tuple(power), expected(steps))
            self.assertEqual(native.request('stats')['power_misses'] - before, len(exponents))
            native.request('save ' + json.dumps(self.path.as_posix()))

        pool = Pool().load(self.path)
        cooked = pool.from_matrix(matrix)
        for steps in exponents:
            self.assertEqual(matrix_tuple(cooked.power(steps)), expected(steps))
        pool.save(self.path)
        with Native() as native:
            native.request('load ' + json.dumps(self.path.as_posix()))
            handle = native.matrix(matrix)
            before = native.request('stats')['power_misses']
            for steps in exponents:
                self.assertEqual(matrix_tuple(native.request(f'power {handle} {steps}')['matrix']),
                                 expected(steps))
            self.assertEqual(native.request('stats')['power_misses'], before)

    def test_binary_square_indices_above_255_cross_backends(self):
        # ULEB128 byte order is not numeric order: U(256) sorts before U(129).
        # Width seven deliberately exercises the binary matrix ladder rather
        # than the compact characteristic-polynomial route for widths 4..6.
        matrix = tuple(tuple(int(j == ((i-1) % 3 if i < 3 else i))
                             for j in range(7)) for i in range(7))
        pool = Pool()
        pool.from_matrix(matrix).power((1 << 300)+1)
        pool.save(self.path)
        with Native() as native:
            native.request('load '+json.dumps(self.path.as_posix()))
            handle = native.matrix(matrix)
            power = native.request(f"power {handle} {(1 << 129)+1}")["matrix"]
            self.assertEqual(matrix_tuple(power),
                             tuple(tuple(int(i == j) for j in range(7)) for i in range(7)))

    def test_cpp_failed_save_rolls_back_and_engine_remains_usable(self):
        warm(Pool()).save(self.path)
        with database(self.path) as connection:
            connection.execute("CREATE TRIGGER deny_entries BEFORE INSERT ON d0_entries "
                               "BEGIN SELECT RAISE(ABORT,'intentional write failure'); END")
        before = snapshot(self.path)
        with Native() as native:
            matrix = ((7, 8), (9, 10))
            handle = native.matrix(matrix)
            native.request(f"power {handle} 17")
            error = native.request('save '+json.dumps(self.path.as_posix()), allow_error=True)
            self.assertIn("error", error)
            self.assertEqual(native.apply(handle, (3, 5), 17), repeated(matrix, (3, 5), 17))
        self.assertEqual(snapshot(self.path), before)

    def test_cpp_repeated_checkpoint_rechecks_other_writer(self):
        from d0_sqlite import _program_key

        save = 'save ' + json.dumps(self.path.as_posix())
        with Native() as native:
            program = native.request(f"cook {PID}")
            handle = program["id"]
            native.request(f"power {handle} 17")
            native.request(save)
            other = Pool()
            other.cook(7)
            other.from_matrix(PAIR).power(13)
            other.save(self.path)
            mixed = snapshot(self.path)
            native.request(save)
            self.assertEqual(snapshot(self.path), mixed)

            with database(self.path) as connection:
                target = connection.execute("SELECT value FROM d0_programs WHERE key=?",
                                            (_program_key(7, Limits()),)).fetchone()[0]
                connection.execute("UPDATE d0_programs SET value=? WHERE key=?",
                                   (target, _program_key(PID, Limits())))
            conflict = snapshot(self.path)
            native.matrix(((83, 2), (5, 19)))
            self.assertIn("conflicting cached PID binding", native.request(save, allow_error=True)["error"])
            self.assertEqual(snapshot(self.path), conflict)
            self.assertEqual(native.apply(handle, (2, 3, 5), 17),
                             repeated(program["matrix"], (2, 3, 5), 17))

    def test_cpp_prepares_bounded_links_and_recovers_shared_body(self):
        from pid import Call
        from test_hierarchy import fixture, literal_hierarchy, native_query

        body = (((7,), (), (8,)), ((8,), (10,), (9,)), ((9,), (), (7,)))
        child = Call(((0,), (), (3,)), body)
        first = (child, ((5,), (), (0,)))
        second = (child, ((3,), (), (5,)))
        nested = (Call(((1,), (10,), (2,)), first), ((2,), (), (1,)))
        first_pid, second_pid, nested_pid = (encode(raw)[0] for raw in (first, second, nested))
        _, program, values, names = fixture(nested, {0: 5, 1: 2, 2: 1, 3: 1, 5: 3, 7: 11, 8: 0, 9: 2, 10: 1})
        stop = names.index(7)
        path = json.dumps(self.path.as_posix())
        with Native() as native:
            root = native.request(f"analyze {nested_pid}")["id"]
            for budget, prepared in ((0, 0), (1, 1), (1, 0), (2, 1), (2, 0)):
                self.assertEqual(native.request(f"preparechildren {root} {budget}")["prepared"], prepared)
            first_id = native.request(f"analyze {first_pid}")["id"]
            native.request(f"preparechildren {first_id} 8")
            native.request(f"save {path}")

        with Native() as native:
            self.assertEqual(native.request(f"loadselected 1 {first_pid} - - - - {path}")["loaded"], 1)
            first_id = native.request(f"analyze {first_pid}")["id"]
            self.assertEqual(native.request(f"preparechildren {first_id} 8")["prepared"], 0)
            second_id = native.request(f"analyze {second_pid}")["id"]
            self.assertEqual(native.request(f"preparechildren {second_id} 8")["prepared"], 1)
            self.assertEqual(native.request("stats")["child_body_hits"], 1)

        with Native() as native:
            root = native.request(f"analyze {nested_pid}")["id"]
            actual = native_query(native, 'evaluatel0', root, values, 1, stop)
            self.assertEqual((tuple(actual['values']), actual['steps'], actual['first_zero'], actual['terminated']),
                             literal_hierarchy(program, values, 1, stop))
            self.assertEqual(native.request(f"preparechildren {root} 2")["prepared"], 0)

    def test_cpp_load_is_atomic_on_incompatible_file(self):
        warm(Pool()).save(self.path)
        bad = self.path.with_name("incompatible.sqlite3")
        warm(Pool()).save(bad)
        with database(bad) as connection:
            connection.execute("UPDATE d0_meta SET value='unsupported' WHERE key='format'")
        with Native() as native:
            for command in ('load ', f'loadselected 1 {PID} - - - - ',
                            f'loadselectedlearned 1 {PID} - - - - '):
                error = native.request(command+json.dumps(bad.as_posix()), allow_error=True)
                self.assertIn("error", error)
            stats = native.request("stats")
            for key in ("handles", "matrices", "supports", "nodes"):
                self.assertEqual(stats[key], 0)
            native.request('load '+json.dumps(self.path.as_posix()))
            self.assertEqual(native.request("cook "+str(PID))["width"], 3)


class SQLiteReadClassificationTests(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=BUILD, prefix="sqlite read class ")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "valid.sqlite3"
        pool = Pool()
        pool.cook(PID).power(13)
        pool.save(self.path)
        self.commands = ("load ", f"loadselected 1 {PID} - - - - ",
                         f"loadselectedlearned 1 {PID} - - - - ")

    @contextmanager
    def copy_of_cache(self):
        damaged = self.path.with_name("candidate.sqlite3")
        with database(self.path) as source, database(damaged) as target:
            source.backup(target)
            yield target
        with database(damaged) as target:
            self.assertEqual(target.execute("PRAGMA quick_check").fetchone(), ("ok",))

    def assert_read_failure(self, native, command, path, kind=None):
        from compiler.backends import CacheDataRejected, EvaluationError, GmpEvaluator

        reply = native.request(command + json.dumps(path.as_posix()), allow_error=True)
        self.assertIn("error", reply)
        self.assertEqual(reply.get("error_kind"), kind, reply)
        self.assertEqual(native.request("stats")["matrices"], 0)
        expected = CacheDataRejected if kind == "invalid_cache_data" else EvaluationError
        with self.assertRaises(expected) as observed:
            GmpEvaluator._decode_reply(json.dumps(reply), command.split()[0])
        self.assertIs(type(observed.exception), expected)
        return reply["error"]

    def test_known_missing_structural_dependency_is_typed_for_all_reads(self):
        with self.copy_of_cache() as copy:
            self.assertEqual(copy.execute("DELETE FROM d0_objects WHERE kind=2").rowcount, 1)
        damaged = self.path.with_name("candidate.sqlite3")
        for options in ((), ("--in-process",)):
            with self.subTest(options=options), Native(*options) as native:
                for command in self.commands:
                    self.assert_read_failure(native, command, damaged, "invalid_cache_data")
                self.assertEqual(native.request(self.commands[1] + json.dumps(self.path.as_posix()))["loaded"], 1)

    def test_missing_power_dependency_only_matters_to_reads_that_reuse_learning(self):
        with self.copy_of_cache() as copy:
            key, = copy.execute("SELECT value FROM d0_entries WHERE slot=1 AND key=?", (n(13),)).fetchone()
            self.assertEqual(len(key), 1)
            self.assertEqual(copy.execute("DELETE FROM d0_objects WHERE id=? AND kind=1", (key[0],)).rowcount, 1)
        damaged = self.path.with_name("candidate.sqlite3")
        with Native() as native:
            for command in (self.commands[0], self.commands[2]):
                self.assert_read_failure(native, command, damaged, "invalid_cache_data")
            self.assertEqual(native.request(self.commands[1] + json.dumps(damaged.as_posix()))["loaded"], 1)

    def test_text_in_known_learning_field_is_not_coerced_to_blob(self):
        with self.copy_of_cache() as copy:
            rows = copy.execute("UPDATE d0_entries SET value='nota' WHERE slot=1 AND key=?", (n(13),))
            self.assertEqual(rows.rowcount, 1)
        damaged = self.path.with_name("candidate.sqlite3")
        with Native() as native:
            for command in (self.commands[0], self.commands[2]):
                error = self.assert_read_failure(native, command, damaged, "invalid_cache_data")
                self.assertIn("non-BLOB", error)
            self.assertEqual(native.request(self.commands[1] + json.dumps(damaged.as_posix()))["loaded"], 1)

    def test_incompatible_format_and_missing_file_keep_their_ordinary_errors(self):
        with self.copy_of_cache() as copy:
            copy.execute("UPDATE d0_meta SET value='pid-d0-sqlite-future' WHERE key='format'")
        incompatible = self.path.with_name("candidate.sqlite3")
        missing = self.path.with_name("missing.sqlite3")
        with Native() as native:
            for command in self.commands:
                self.assertIn("incompatible", self.assert_read_failure(native, command, incompatible))
                self.assert_read_failure(native, command, missing)
            self.assertEqual(native.request(self.commands[1] + json.dumps(self.path.as_posix()))["loaded"], 1)

    def test_read_lock_keeps_its_transient_error(self):
        with Native("--in-process") as native:
            with database(self.path) as writer:
                writer.execute("BEGIN EXCLUSIVE")
                self.assertIn("locked", self.assert_read_failure(native, "load ", self.path))
            self.assertTrue(native.request("load " + json.dumps(self.path.as_posix()))["loaded"])

    def test_request_quota_is_distinct_from_known_invalid_cache_data(self):
        with Native("--in-process", "--max-bits", "3") as native:
            # The request's state budget permits restoring the existing snapshot.
            self.assertEqual(native.request(self.commands[2] + json.dumps(self.path.as_posix()))["loaded"], 1)
            identifier = native.matrix(((3,),))
            error = native.request(f"apply {identifier} 4 1 1", allow_error=True)
            self.assertIn("error", error)
            self.assertNotIn("error_kind", error)


if __name__ == "__main__":
    unittest.main()
