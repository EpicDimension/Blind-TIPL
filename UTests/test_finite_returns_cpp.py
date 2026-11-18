"""Standalone GMP integer-envelope checks against the Python/literal oracles."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import random
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from d0 import Pool
from finite_returns import Plan, ReturnSpec
from native_test_paths import native_executable
from test_finite_returns import monomial_word, literal
from pid import encode, Limits

HERE = Path(__file__).resolve().parents[1]
EXE = native_executable('test_finite_returns_monomial',
                        legacy='plan_prefix_activity/test_finite_returns_monomial')


@unittest.skipUnless(EXE.is_file(), 'compile test_finite_returns_monomial.cpp first')
class MonomialGMP(unittest.TestCase):
    def test_integer_curves_full_readers_and_huge_t(self):
        rng = random.Random(981111)
        lines = []
        for case in range(68):
            if case < 60:
                p, q, a, b = (rng.randrange(1, 6) for _ in range(4))
            elif case < 62:
                p, q, a, b = 3, 5, 1, 2
            elif case < 64:
                p, q, a, b = 7, 11, 1, 2
            elif case < 66:
                p, q, a, b = 17, 19, 1, 2
            else:
                p, q, a, b = 2, 4, 2, 4
            rows, n = monomial_word(p, q, a, b)
            rotation = rng.randrange(len(rows))
            rows = rows[rotation:]+rows[:rotation]
            pc = next(j for j, row in enumerate(rows) if len(row[0]) == 2)
            plan = Plan(SimpleNamespace(program=rows, width=n, pool=Pool()),
                        ReturnSpec(2, n, rows, (pc, rows[pc][0], p, q, a, b)))
            if case < 60:
                values = tuple(rng.randrange(15) for _ in range(n))
                horizon = rng.randrange(181)
            elif case < 62:
                values = (1 << 4096, 1)+(0,)*(n-2)
                horizon = (1 << 2000)+117
            else:
                values = (tuple((7*i+3) % 17 for i in range(n)) if case % 2 == 0 else
                          (1 << 128, 1)+(0,)*(n-2))
                horizon = 257
            out = plan._apply(values, horizon)
            if case < 60 or case >= 62:
                expected = values
                for _ in range(horizon):
                    expected = literal(rows, expected)
                self.assertEqual(out, expected)
            first = tuple(plan._first_zero(values, i) for i in range(n))
            lines.append(' '.join(map(str, (n, len(rows), pc, p, q, a, b, 1))))
            for row in rows:
                lines.append(' '.join(str(v) for role in row for v in (len(role),)+role))
            lines.extend((' '.join(map(str, values)), str(horizon), ' '.join(map(str, out)),
                          ' '.join('-' if v is None else str(v) for v in first)))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'monomial.txt'
            path.write_text('\n'.join(lines)+'\n')
            result = subprocess.run([str(EXE), str(path)], capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            self.assertIn('PASS monomial C++/GMP 68 words', result.stdout)


class NativeComparable(unittest.TestCase):
    def test_bounded_monomial_date_after_fallback_and_cross_reopen(self):
        from test_d0_sqlite import Native

        rows, _ = monomial_word(17, 19, 1, 2)
        limits = Limits(max_depth=0)
        number, names = encode(rows, limits=limits, index_to_name=True)
        stop = names.index(0)
        dense = tuple((7*v+3) % 17 for v in names)
        sparse = tuple(1 << 128 if v == 0 else int(v == 1) for v in names)

        def payload(values):
            return ' '.join(map(str, (len(values), *values)))

        def check_native(native):
            identifier = native.request(f'analyze {number} 0 - - -')['id']
            native.request(f'applyl0 {identifier} 2 {payload(dense)}')
            for values, horizon, expected in (
                (dense, 257, ('NEVER', 257)),
                (sparse, 2432, ('UP_TO', 2432)),
                (sparse, 2433, ('FOUND', 2433)),
                (dense, 1 << 96, ('NEVER', 1 << 96)),
            ):
                date = native.request(f'firstzerountil {identifier} {horizon} {stop} {payload(values)}')
                self.assertEqual((date['status'], date['steps']), expected)

        with tempfile.TemporaryDirectory(dir=HERE/'build') as directory:
            first, second = (Path(directory)/leaf for leaf in ('python.sqlite', 'native.sqlite'))
            pool = Pool()
            plan = pool.analyze(number, limits)
            plan.apply(dense, 2)
            pool.save(first)
            with Native('--max-bits', '4096') as native:
                native.request(f'load "{first}"')
                check_native(native)
                native.request(f'save "{second}"')
            restored = Pool()
            restored.load(second)
            replay = restored.analyze(number, limits)
            self.assertEqual(replay.apply(dense, 2), plan.apply(dense, 2))
            for values, horizon, status in ((dense, 257, 'NEVER'), (sparse, 2433, 'FOUND')):
                date = replay.first_zero_until(values, horizon, stop)
                self.assertEqual((date.status, date.steps), (status, horizon))

        saturated_sink = tuple(255 if v == 7 else (7*v+3) % 17 for v in names)
        with Native('--max-bits', '8') as native:
            identifier = native.request(f'analyze {number} 0 - - -')['id']
            native.request(f'applyl0 {identifier} 2 {payload(dense)}')
            date = native.request(f'firstzerountil {identifier} 257 {stop} {payload(saturated_sink)}')
            self.assertEqual(date, {'status': 'NEVER', 'steps': 257})
            self.assertIn('error', native.request(
                f'applyl0 {identifier} 1 {payload(saturated_sink)}', allow_error=True))

    def test_monomial_date_can_use_larger_comparison_integers(self):
        from test_d0_sqlite import Native

        rows, width = monomial_word(3, 5, 2, 3)
        limits = Limits(max_depth=0)
        number, labels = encode(rows, limits=limits)
        initial = (1 << 4100, 1)+(0,)*(width-2)
        values = tuple(initial[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
        payload = ' '.join(map(str, (width, *values)))
        with Native('--max-bits', '4110') as native:
            meta = native.request(f'analyze {number} 0 - - -')
            for _ in range(2):
                result = native.request(f'firstzeroknown {meta["id"]} {labels[0]} {payload}')
                self.assertEqual(result['step'], 12941)

    def test_astronomical_zero_uses_private_return_solver(self):
        from test_d0_sqlite import Native
        # Separate arrival PCs prevent the direct producer-subset pair
        # certificate. The public classifier must select finite returns.
        rows = (((6,), (), (13, 14)), ((13,), (), (0,)), ((14,), (), (1,)),
                ((7,), (), (2, 3)), ((8,), (), (10, 11)), ((10,), (), (4, 5)),
                ((11,), (), (4, 5)), ((2, 3), (), (7, 9)), ((9,), (), (0, 12)),
                ((0, 1), (), (6, 12)), ((4, 5), (), (8, 12)))
        number, labels = encode(rows, limits=Limits(max_depth=0))
        gap, expanding = (1 << 2048)+117, (1 << 4096)+1
        initial = (0, gap, 1, 1, expanding, expanding)+(0,)*9
        values = tuple(initial[label] for label, _ in sorted(labels.items(), key=lambda item: item[1]))
        analysis = Pool().analyze(number, Limits(max_depth=0))
        self.assertEqual(tuple(part.word._strategy for part in analysis.parts), ('return',))
        self.assertEqual(analysis.first_zero(values, labels[1]), gap)
        with Native() as native:
            meta = native.request(f'analyze {number} 0 - - -')
            self.assertTrue(meta['complete'])
            text = str(len(values))+' '+' '.join(map(str, values))
            result = native.request(f'firstzeroknown {meta["id"]} {labels[1]} {text}')
            self.assertEqual(result['step'], gap)


if __name__ == '__main__':
    unittest.main()
