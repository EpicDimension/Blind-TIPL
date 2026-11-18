"""Boundary checks for invariant faces composed with original-PC calendars."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from random import Random
import unittest
from unittest.mock import patch

from l0_generic import GenericPlan
from l0_linear import _Cycle
from l0_words import Ledger
from test_l0_calendar_progress import native_session, request
from test_l0_four import program
from test_l0_total_regression import literal


CASES = (
    (18446744073694814354, 3, 1),
    (18446744073693425755, 3, 2),
    (18446744073708707138, 1, 3),
    (18446744073689625075, 2, 3),
    (18446744073698842009, 3, 3),
    (18446744073698932742, 1, 3),
    (18446744073698813698, 3, 3),
)


class ComposedFace(unittest.TestCase):
    def _check(self, use_native):
        rng = Random(1881)
        for pid, depth, kind in CASES:
            with self.subTest(pid=pid):
                rows, width = program(pid)
                plan = GenericPlan(rows, width, ledger=Ledger())
                before = plan.export()
                self.assertEqual(plan.prepare_composed_face(), kind)
                self.assertEqual((plan._face.depth, plan._face.prefix), (depth, 1))
                self.assertEqual(plan.export(), before)
                requests = ['J']
                expected = []
                for _ in range(2):
                    values = tuple(rng.choice((0, 1, 2, 27, 1 << 96)) for _ in range(width))
                    for stop in (None, *range(width)):
                        for horizon in (0, 1, 2, 64, 257):
                            want = literal(rows, values, horizon, stop)
                            got = plan.run(values, horizon, stop)
                            self.assertEqual((got.values, got.steps, got.first_zero),
                                             (want.values, want.steps, want.first_zero))
                            requests.append(request(horizon, stop, 0, values))
                            expected.append((0, got))
                            if stop is not None:
                                date = plan.run_bounded(values, horizon, stop)
                                self.assertEqual(date.status == 'FOUND', want.first_zero is not None)
                                if date.status == 'FOUND':
                                    self.assertEqual(date.steps, want.first_zero)
                                requests.append(request(horizon, stop, 1, values))
                                expected.append((1, date))
                        if stop is not None:
                            date = plan.first_zero_global(values, stop)
                            self.assertIsNotNone(date)
                            if want.first_zero is not None:
                                self.assertEqual((date.status, date.steps), ('FOUND', want.first_zero))
                            elif date.status == 'FOUND':
                                self.assertGreater(date.steps, 257)
                            requests.append(request(0, stop, 2, values))
                            expected.append((2, date))
                large = 1 << 96
                values = tuple(1 << 2048 if v == 2 else v+1 for v in range(width))
                if kind < 3:
                    requests.append(request(large, None, 0, values))
                    expected.append((0, plan.run(values, large)))
                for stop in range(width):
                    requests.append(request(large, stop, 1, values))
                    expected.append((1, plan.run_bounded(values, large, stop)))
                if not use_native:
                    continue
                admitted, *answers = native_session(rows, width, requests)
                self.assertEqual(admitted['kind'], kind)
                for answer, (mode, want) in zip(answers, expected, strict=True):
                    code, steps, *values = answer
                    if mode == 0:
                        self.assertEqual((tuple(values), steps, code == 0),
                                         (want.values, want.steps, want.first_zero is not None))
                    elif mode == 1:
                        self.assertEqual(code == 0, want.status == 'FOUND')
                        if code == 0:
                            self.assertEqual(steps, want.steps)
                    else:
                        self.assertEqual(code, 0 if want.status == 'FOUND' else 2)
                        if code == 0:
                            self.assertEqual(steps, want.steps)

    def test_python_original_passes_and_stop(self):
        self._check(False)

    def test_gmp_original_passes_and_stop(self):
        self._check(True)

    def test_date_only_face_does_not_materialize_geometric_growth(self):
        from d0 import Pool
        from test_l0_four import L0

        values = (2, 1, 5, 7, 0, 2, 7)
        analysis = Pool().analyze(18446744073693308665, L0)
        word, = (part.word for part in analysis.parts if part.word.width == len(values))
        rows, width = word.program, word.width
        horizon = (1 << 96)+3
        plan = GenericPlan(rows, width, ledger=Ledger())
        self.assertEqual(plan.prepare_composed_face(), 3)
        with patch.object(_Cycle, 'advance_core', side_effect=AssertionError('unneeded geometric state')):
            date = plan.run_bounded(values, horizon, 0)
        self.assertEqual((date.status, date.steps), ('NEVER', horizon))
        recipe, native = native_session(rows, width, ['J', request(horizon, 0, 1, values)])
        self.assertEqual(recipe['kind'], 3)
        self.assertEqual(native, (2, horizon))

    def test_ready_face_keeps_the_never_proof(self):
        rows, width = program(18446744073701997458)
        values = (31, 31, 5, 0, 3, 1)
        plan = GenericPlan(rows, width, ledger=Ledger())
        self.assertEqual(plan.prepare_composed_face(), 3)
        date = plan.run_bounded(values, 64, 0)
        self.assertEqual((date.status, date.steps, date.certificate), ('NEVER', 64, 'invariant-face'))
        recipe, native = native_session(rows, width, ['J', request(64, 0, 1, values)])
        self.assertEqual(recipe['kind'], 3)
        self.assertEqual(native, (2, 64))

    def test_structure_recipes_roundtrip_sqlite_between_engines(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from d0 import Pool
        from test_d0_sqlite import Native
        from test_hierarchy import native_query
        from test_l0_four import L0

        cases = ((18446744073707363266, 'guards'), (18446744073694814354, 'face'),
                 (18446744073693309541, 'four'))
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=build, prefix='structure-sqlite-') as folder:
            for pid, route in cases:
                with self.subTest(route=route):
                    pool = Pool()
                    analysis = pool.analyze(pid, L0)
                    part, = (part for part in analysis.parts if not part.word.supported)
                    plan = part.word.generic()
                    before = plan.export()
                    if route == 'guards':
                        local = (1 << 66, 1, 1, 3, 1 << 66, 1 << 66, 13, 1, 1, 13, 3)
                        self.assertTrue(plan.prepare_guards(local))
                    elif route == 'face':
                        self.assertTrue(plan.prepare_composed_face())
                    else:
                        self.assertTrue(plan.prepare_history_four())
                    self.assertEqual(plan.export(), before)
                    values = tuple(range(1, analysis.width+1))
                    stop = part.local_to_global[plan.consumed[0]]
                    want = analysis.evaluate(values, 257, stop_variable=stop)
                    path = Path(folder)/(route+'.sqlite')
                    pool.save(path)
                    expected = want.values, want.steps, want.first_zero, want.terminated
                    with Native() as native:
                        self.assertEqual(native.request(f'loadselectedlearned 1 {pid} 0 - - - {path}')['loaded'], 1)
                        identifier = native.request(f'analyze {pid} 0 - - -')['id']
                        got = native_query(native, 'evaluatel0', identifier, values, 257, stop)
                        self.assertEqual((tuple(got['values']), got['steps'], got['first_zero'], got['terminated']), expected)
                        self.assertTrue(native.request(f'save {path}')['saved'])
                    loaded = Pool().load(path, programs=[(pid, L0)]).analyze(pid, L0)
                    got = loaded.evaluate(values, 257, stop_variable=stop)
                    self.assertEqual((got.values, got.steps, got.first_zero, got.terminated), expected)


if __name__ == '__main__':
    unittest.main()
