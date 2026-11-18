"""Structural child reuse and selective SQLite recovery across engines."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from pid import Call, Limits, encode
from test_d0_sqlite import Native, database
from test_hierarchy import fixture, literal_hierarchy, native_query
from test_hot_d0 import cases as d0_cases
from test_nonrenewable import PURE


HERE = Path(__file__).resolve().parents[1]
DEFAULT = Limits()
L0D0 = Limits(max_depth=0, max_deltas=0)
BODY = (((7,), (), (8,)), ((8,), (10,), (9,)), ((9,), (), (7,)))
CHILD = Call(((0,), (), (3,)), BODY)
FIRST = (CHILD, ((5,), (), (0,)))
SECOND = (CHILD, ((3,), (), (5,)))
NESTED = (Call(((1,), (10,), (2,)), FIRST), ((2,), (), (1,)))
VALUES = {0: 5, 1: 2, 2: 1, 3: 1, 5: 3, 7: 11, 8: 0, 9: 2, 10: 1}


def recipe_child(plan):
    part = next(i for i, item in enumerate(plan.parts) if item.word.call_spans)
    return plan.child(part, 0)


def checks(raw, original, stop_name, horizon):
    pid, program, values, names = fixture(raw, original)
    stop = names.index(stop_name)
    return pid, values, horizon, stop, literal_hierarchy(program, values, horizon, stop)


def guarded_d0():
    _, raw, values = next(case for case in d0_cases() if case[0] == 'CRT11_13')
    return checks(raw, values, 1, 157)


class SQLiteLayersTests(unittest.TestCase):
    def setUp(self):
        build = HERE/'build'
        build.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=build, prefix='sqlite layers ')
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)/'knowledge.sqlite'

    def assert_evaluation(self, plan, case):
        _, values, horizon, stop, expected = case
        actual = plan.evaluate(values, horizon, stop_variable=stop)
        self.assertEqual((actual.values, actual.steps, actual.first_zero, actual.terminated), expected)

    def assert_native_evaluation(self, native, analysis, case):
        _, values, horizon, stop, expected = case
        actual = native_query(native, 'evaluatel0', analysis['id'], values, horizon, stop)
        self.assertEqual((tuple(actual['values']), actual['steps'], actual['first_zero'], actual['terminated']), expected)

    def test_child_budget_and_shared_body_after_restore(self):
        first, second, nested = (checks(raw, VALUES, 7, 9) for raw in (FIRST, SECOND, NESTED))
        pool = Pool()
        plan = pool.analyze(nested[0])
        self.assertEqual(plan.prepare_children(0), 0)
        self.assertEqual(plan.prepare_children(1), 1)
        self.assertEqual(plan.prepare_children(1), 0)
        self.assertEqual(plan.prepare_children(2), 1)
        self.assertEqual(plan.prepare_children(2), 0)
        self.assert_evaluation(plan, nested)

        left = pool.analyze(first[0])
        self.assertEqual(left.prepare_children(8), 0)
        pool.save(self.path)
        with patch('components._split_flat', side_effect=AssertionError('child body resplit')):
            restored = Pool().load(self.path, programs=[first[0]], learned=False)
            left = restored.analyze(first[0])
            right = restored.analyze(second[0])
            self.assertEqual(left.prepare_children(8), 0)
            self.assertEqual(right.prepare_children(8), 1)
            self.assertIs(recipe_child(left).analysis.recipe, recipe_child(right).analysis.recipe)
        self.assert_evaluation(left, first)
        self.assert_evaluation(right, second)

    def test_selective_load_preserves_pid_and_limits_and_controls_learning(self):
        case = guarded_d0()
        number = case[0]
        self.assertGreater(number, 2**64)
        pool = Pool()
        self.assert_evaluation(pool.analyze(number), case)
        pool.analyze(7)
        pool.analyze(7, L0D0)
        pool.save(self.path)

        for learned in (False, True):
            with self.subTest(learned=learned):
                with patch('components._materialized_events', side_effect=AssertionError('root decoded')):
                    restored = Pool().load(self.path, programs=[number, (7, L0D0), number], learned=learned)
                    plan = restored.analyze(number)
                    self.assertIsNotNone(restored.analyze(7, L0D0))
                self.assertEqual(set(restored._analyses), {(number, DEFAULT), (7, L0D0)})
                nodes = restored.stats()['nodes']
                self.assertEqual(bool(nodes), learned)
                self.assert_evaluation(plan, case)
                self.assertGreater(restored.stats()['nodes'], 0)
                if learned:
                    self.assertEqual(restored.stats()['nodes'], nodes)

        cooked = Pool().load(self.path, learned=False)
        self.assertEqual(set(cooked._analyses), {(number, DEFAULT), (7, DEFAULT), (7, L0D0)})
        self.assertEqual(cooked.stats()['nodes'], 0)
        empty = Pool().load(self.path, programs=[])
        self.assertEqual(empty.stats()['analyses'], 0)
        self.assertEqual(empty.stats()['nodes'], 0)

    def load_selected_tree_once(self, number, slot):
        import d0_binary as binary
        import d0_sqlite_selection as selection

        with database(self.path) as db:
            payload, = db.execute("SELECT value FROM d0_entries WHERE slot=?", (slot,)).fetchone()
        decodes = []
        decode_tree = binary.tree_unpack

        def counted(blob):
            if blob == payload:
                decodes.append(blob)
            return decode_tree(blob)

        with patch.object(binary, 'tree_unpack', counted), patch.object(selection, 'tree_unpack', counted):
            restored = Pool().load(self.path, programs=[number])
        self.assertEqual(len(decodes), 1)
        return restored, payload

    def test_selected_guard_tree_reaches_validation_once(self):
        case = guarded_d0()
        number = case[0]
        pool = Pool()
        self.assert_evaluation(pool.analyze(number), case)
        pool.save(self.path)
        restored, payload = self.load_selected_tree_once(number, 80)
        self.assert_evaluation(restored.analyze(number), case)
        with database(self.path) as db:
            db.execute("UPDATE d0_entries SET value=? WHERE slot=80", (payload.hex(),))
        with self.assertRaises(ValueError):
            Pool().load(self.path, programs=[number])

    def test_selected_power_tree_reaches_validation_once(self):
        from d0_binary import tree_pack, tree_unpack

        raw = (((0,), (), (1, 2)), ((1,), (), (0, 3)),
               ((2,), (), (1, 3)), ((3,), (), (0, 2)))
        number = encode(raw)[0]
        pool = Pool()
        expected = tuple(map(tuple, pool.cook(number).power(4096)))
        pool.save(self.path)
        restored, payload = self.load_selected_tree_once(number, 141)
        self.assertEqual(tuple(map(tuple, restored.cook(number).power(4096))), expected)
        version, modulus, basis, ladder = tree_unpack(payload)
        last = ladder[-1]
        corrupt = version, modulus, basis, ladder[:-1]+((last[0]+1, *last[1:]),)
        with database(self.path) as db:
            db.execute("UPDATE d0_entries SET value=? WHERE slot=141", (tree_pack(corrupt),))
        with self.assertRaises(ValueError):
            Pool().load(self.path, programs=[number])

    def test_external_writer_after_selective_snapshot_keeps_both_sets(self):
        old = guarded_d0()
        incoming = checks(NESTED, VALUES, 7, 9)
        pool = Pool()
        self.assert_evaluation(pool.analyze(old[0]), old)
        pool.save(self.path)
        snapshot = Pool().load(self.path, programs=[old[0]], learned=False)

        outside = Pool()
        incoming_plan = outside.analyze(incoming[0])
        self.assertEqual(incoming_plan.prepare_children(8), 2)
        self.assert_evaluation(incoming_plan, incoming)
        outside.save(self.path)
        with database(self.path) as db:
            before = db.execute('SELECT key,value FROM l0_programs ORDER BY key').fetchall()
            self.assertEqual(len(before), 2)
        snapshot.save(self.path)
        with database(self.path) as db:
            self.assertEqual(db.execute('SELECT key,value FROM l0_programs ORDER BY key').fetchall(), before)
        after = Pool().load(self.path)
        self.assertGreater(after.stats()['nodes'], 0)
        self.assertEqual(after.analyze(incoming[0]).prepare_children(8), 0)
        self.assert_evaluation(after.analyze(incoming[0]), incoming)
        self.assert_evaluation(after.analyze(old[0]), old)

    def test_python_and_native_selected_roots_and_links(self):
        wide = (*NESTED, ((7,), (10,), (8,)), ((8,), (), (7,)))
        chosen = checks(wide, VALUES, 7, 9)
        unrelated = guarded_d0()
        self.assertGreater(chosen[0], 2**64)
        pool = Pool()
        self.assertEqual(pool.analyze(chosen[0]).prepare_children(8), 2)
        self.assert_evaluation(pool.analyze(unrelated[0]), unrelated)
        pool.analyze(7)
        pool.analyze(7, L0D0)
        pool.save(self.path)
        target = self.path.with_name('native selection.sqlite')

        with Native() as native:
            self.assertEqual(native.request(f'loadselected 3 {chosen[0]} - - - - {chosen[0]} - - - - '
                                            f'7 0 0 - - {json.dumps(self.path.as_posix())}')['loaded'], 2)
            self.assertEqual(native.request('stats')['nodes'], 0)
            root = native.request(f'analyze {chosen[0]}')
            native.request('analyze 7 0 0 - -')
            self.assertEqual(native.request('stats')['analyses'], 0)
            self.assertEqual(native.request(f'preparechildren {root["id"]} 8')['prepared'], 0)
            self.assertEqual(native.request('stats')['child_analyses'], 0)
            self.assert_native_evaluation(native, root, chosen)
            native.request(f'save {json.dumps(target.as_posix())}')
            native.request(f'analyze {unrelated[0]}')
            native.request('analyze 7')
            self.assertEqual(native.request('stats')['analyses'], 2)

        restored = Pool().load(target)
        self.assertEqual(set(restored._analyses), {(chosen[0], DEFAULT), (7, L0D0)})
        plan = restored.analyze(chosen[0])
        self.assertEqual(plan.prepare_children(8), 0)
        self.assert_evaluation(plan, chosen)

    def test_native_selected_learning_crosses_back_to_python(self):
        chosen = guarded_d0()
        unrelated = checks(NESTED, VALUES, 7, 9)
        pool = Pool()
        self.assert_evaluation(pool.analyze(chosen[0]), chosen)
        pool.analyze(unrelated[0]).prepare_children(8)
        pool.save(self.path)
        target = self.path.with_name('native learned.sqlite')

        with Native() as native:
            self.assertEqual(native.request(f'loadselectedlearned 1 {chosen[0]} - - - - '
                                            f'{json.dumps(self.path.as_posix())}')['loaded'], 1)
            before = native.request('stats')
            self.assertGreater(before['nodes'], 0)
            root = native.request(f'analyze {chosen[0]}')
            self.assert_native_evaluation(native, root, chosen)
            after = native.request('stats')
            for key in ('nodes', 'analyses', 'successor_computations'):
                self.assertEqual(before[key], after[key], key)
            native.request(f'save {json.dumps(target.as_posix())}')

        restored = Pool().load(target, programs=[chosen[0]], learned=True)
        self.assertEqual(set(restored._analyses), {(chosen[0], DEFAULT)})
        nodes = restored.stats()['nodes']
        self.assertGreater(nodes, 0)
        self.assert_evaluation(restored.analyze(chosen[0]), chosen)
        self.assertEqual(restored.stats()['nodes'], nodes)

    def indexed_fixture(self):
        chosen = checks(PURE, {0: 5, 1: 9, 2: 8}, 0, 31)
        pool = Pool()
        self.assert_evaluation(pool.analyze(chosen[0]), chosen)
        for pid in range(1200, 1600):
            plan = pool.analyze(pid)
            plan.apply((1,)+(0,)*(plan.width-1))
        pool.save(self.path)
        with database(self.path) as connection:
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='d0_learned_owner_v1'").fetchone())
        return chosen

    def test_indexed_selection_uses_only_reachable_plan_headers(self):
        chosen = self.indexed_fixture()
        with patch('d0_sqlite_selection._plan_owner', side_effect=AssertionError('global plan scan')):
            indexed = Pool().load(self.path, programs=[chosen[0]])
        self.assertGreater(indexed.stats()['event_hits'], 0)
        self.assert_evaluation(indexed.analyze(chosen[0]), chosen)

        with database(self.path) as connection:
            connection.execute('DROP INDEX d0_learned_owner_v1')
        scanned = Pool().load(self.path, programs=[chosen[0]])
        self.assertEqual(scanned.stats()['event_hits'], indexed.stats()['event_hits'])
        self.assert_evaluation(scanned.analyze(chosen[0]), chosen)

    def test_indexed_cache_is_shared_by_both_sqlite_engines(self):
        with Native() as native:
            chosen = self.indexed_fixture()
            path = json.dumps(self.path.as_posix())
            command = f'loadselectedlearned 1 {chosen[0]} - - - - {path}'
            self.assertEqual(native.request(command)['loaded'], 1)
            self.assertGreater(native.request('stats')['event_hits'], 0)
            self.assert_native_evaluation(native, native.request(f'analyze {chosen[0]}'), chosen)
            with database(self.path) as connection:
                connection.execute('DROP INDEX d0_learned_owner_v1')
            native.request('analyze 7')
            native.request(f'save {path}')

        with database(self.path) as connection:
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='d0_learned_owner_v1'").fetchone())
            self.assertEqual(connection.execute('PRAGMA quick_check').fetchone(), ('ok',))
        self.assert_evaluation(Pool().load(self.path, programs=[chosen[0]]).analyze(chosen[0]), chosen)

        with database(self.path) as connection:
            connection.execute("UPDATE d0_objects SET data=X'00' WHERE id="
                               "(SELECT id FROM d0_objects WHERE kind=9 LIMIT 1)")
        with self.assertRaisesRegex(ValueError, 'invalid selected D0 plan header'):
            Pool().load(self.path, programs=[chosen[0]])
        with Native() as native:
            self.assertIn('invalid selected plan header', native.request(command, allow_error=True)['error'])


if __name__ == '__main__':
    unittest.main()
