"""Child embeddings in identity and projected hierarchy recipes."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from components import Word, _SpineWord
from d0 import Pool
from pid import Call
from test_d0_sqlite import BUILD, Native
from test_hierarchy import fixture, literal_hierarchy, native_query


def guarded_chain(depth, outer_counter=()):
    guard, source, target = range(depth, depth+3)
    body = (((source,), (guard,), (target,)),)
    for timer in reversed(range(depth)):
        counter = outer_counter if timer == 0 else ()
        body = (Call(((timer,), (guard,), counter), body),)
    return fixture(body, (*([1]*depth), 1, 13, 3, 0))


class ChildMapTests(unittest.TestCase):
    def test_deep_views_share_identity_and_preserve_sqlite_bytes(self):
        depth = 70
        pid, program, values, names = guarded_chain(depth)
        cousin_pid, _, _, _ = guarded_chain(depth, (depth+3,))
        pool = Pool()
        root, cousin = pool.analyze(pid), pool.analyze(cousin_pid)
        child, other = root.child(0, 0), cousin.child(0, 0)
        self.assertIs(child.analysis.recipe, other.analysis.recipe)
        self.assertNotEqual(child.local_to_global, other.local_to_global)
        view = child.analysis.parts[0].word
        self.assertIsInstance(view, _SpineWord)
        self.assertEqual(root.prepare_children(depth), depth-1)
        self.assertEqual(cousin.prepare_children(depth), 0)
        self.assertIs(view._view.tape, child.analysis.child(0, 0).analysis.parts[0].word._view.tape)
        with self.assertRaises(AttributeError):
            Word.program.__get__(view)

        stop, horizon = names.index(depth+1), (1 << 96)+3
        expected = literal_hierarchy(program, values, 1, stop)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            db, reread = (Path(folder)/filename for filename in ('views.sqlite3', 'reread.sqlite3'))
            pool.save(db)
            with self.assertRaises(AttributeError):
                Word.program.__get__(view)
            restored = Pool().load(db, programs=[pid, cousin_pid])
            a, b = restored.analyze(pid), restored.analyze(cousin_pid)
            self.assertEqual(a.prepare_children(depth), 0)
            first = a.child(0, 0).analysis
            self.assertIs(first.recipe, b.child(0, 0).analysis.recipe)
            self.assertIsInstance(first.parts[0].word, _SpineWord)
            restored.save(reread)
            def identities(file):
                with closing(sqlite3.connect(file)) as connection:
                    return set(connection.execute('SELECT data FROM d0_objects WHERE kind=8'))
            self.assertEqual(identities(db), identities(reread))
            result = a.evaluate(values, horizon, stop_variable=stop)
            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)

    def check_navigation(self, root, depth):
        links = len(root.pool._child_plans)
        for _ in range(depth):
            word = root.parts[0].word
            child = root.child(0, 0)
            self.assertEqual(child.header, word.program[0][1])
            self.assertIs(type(child.local_to_global), tuple)
            self.assertEqual(child.local_to_global[:3], (2, 1, 3))
            if root.width > 16:
                self.assertIs(child.local_to_global, root.pool._child_plans[word, 0][1])
                self.assertIs(child.header, word.program[0][1])
            root = child.analysis
        self.assertEqual(len(root.pool._child_plans), links)

    def test_shared_map_keeps_permuted_child_coordinates(self):
        depth = 24
        pid, program, values, names = guarded_chain(depth)
        pool = Pool()
        root = pool.analyze(pid)
        self.assertEqual(root.prepare_children(depth), depth)
        self.check_navigation(root, depth)
        self.assertEqual(root.child(0, 0).project(values), (1, 1)+values[3:])
        other_pid, _, _, _ = guarded_chain(depth, (depth+3,))
        other = pool.analyze(other_pid)
        self.assertIs(root.child(0, 0).analysis.recipe, other.child(0, 0).analysis.recipe)
        self.assertNotEqual(root.child(0, 0).local_to_global, other.child(0, 0).local_to_global)
        stop = names.index(depth+1)
        result = root.evaluate(values, (1<<96)+3, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         literal_hierarchy(program, values, 1, stop))

    def test_projection_keeps_part_coordinates_and_header(self):
        body = (((5,), (1,), (6,)), ((6,), (), (7,)))
        program = (((0,), (1,), (2,)), Call(((3,), (1,), (4,)), body))
        pid, program, values, _ = fixture(program, (2, 1, 3, 1, 5, 6, 7, 8))
        root = Pool().analyze(pid)
        child = root.child(1, 0)
        word = root.parts[1].word
        self.assertEqual(root.parts[1].local_to_global, (3, 1, 4, 5, 6, 7))
        self.assertEqual(root.pool._child_plans[word, 0][1], (3, 1, 4, 5))
        self.assertEqual(child.local_to_global, (5, 1, 6, 7))
        self.assertEqual(child.header, ((3,), (1,), (4,)))
        self.assertEqual(child.project(values), (6, 1, 7, 8))
        self.assertEqual(root.apply(values), literal_hierarchy(program, values, 1)[0])

    def test_mixed_child_map_cross_reopen(self):
        depth = 70
        pid, program, values, names = guarded_chain(depth)
        root = Pool().analyze(pid)
        self.assertEqual(root.prepare_children(depth), depth)
        stop = names.index(depth+1)
        expected, elapsed, date, terminated = literal_hierarchy(program, values, 1, stop)
        horizon = (1<<96)+3
        with Native() as native, tempfile.TemporaryDirectory(dir=BUILD) as folder:
            db = Path(folder)/'links.sqlite3'
            root.pool.save(db)
            native.request(f'load "{db.as_posix()}"')
            identifier = current = native.request(f'analyze {pid}')['id']
            before = native.request('stats')['child_analyses']
            for width in range(root.width, root.width-depth, -1):
                child = native.request(f'child {current} 0 0')
                self.assertEqual(child['map'], [2, 1, *range(3, width)])
                current = child['id']
            self.assertEqual(native.request('stats')['child_analyses'], before)
            output = native_query(native, 'evaluatel0', identifier, values, horizon, stop)
            self.assertEqual((tuple(output['values']), output['steps'], output['first_zero'],
                              output['terminated']), (expected, elapsed, date, terminated))
            native.request(f'save "{db.as_posix()}"')
            restored = Pool().load(db, programs=[pid])
            self.assertEqual(len(restored._child_plans), depth)
            restored_root = restored.analyze(pid)
            self.check_navigation(restored_root, depth)
            result = restored_root.evaluate(values, horizon, stop_variable=stop)
            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                             (expected, elapsed, date, terminated))
