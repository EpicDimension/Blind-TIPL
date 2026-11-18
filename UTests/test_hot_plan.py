"""Independent rank-one readers and weighted functional resource clocks."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
from pathlib import Path
import tempfile
import unittest

from d0 import Pool


class HotPlanTests(unittest.TestCase):
    def test_weighted_full_resource_word_and_sqlite_native(self):
        from d0_synthesis import synthesize
        from test_resources import prepared, literal as word_literal, L0
        from test_d0_sqlite import Native
        matrix = tuple(tuple((2 if i == 0 else 1) if j == (i+1)%4 else 0
                             for j in range(5)) for i in range(4))+((1, 0, 0, 0, 0),)
        witness = synthesize(matrix)
        reserve = witness.dimension
        rows = (((4, reserve), (), ()),)+witness.program
        fuel = (1 << 2048)+17
        initial = {i: int(i < 5) for i in range(reserve+1)}
        initial[reserve] = fuel
        plan, program, values, labels = prepared(rows, initial)
        for count in (0, 1, 2, 7, 80):
            self.assertEqual(plan.apply(values, count), word_literal(program, values, count))
        def spent(count):
            if count < 2:
                return count
            q, r = divmod(count-2, 4)
            return 2+8*((1 << q)-1)+r*(1 << (q+1))
        low, high = 1, 4*(fuel.bit_length()+1)+2
        while low < high:
            middle = (low+high)//2
            if spent(middle) >= fuel:
                high = middle
            else:
                low = middle+1
        self.assertEqual(plan.first_zero(values, labels[reserve]), low)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
            path = Path(folder)/'hot_plan.sqlite'
            plan.pool.save(path)
            restored = Pool(path).analyze(plan.pid, L0)
            self.assertEqual(restored.first_zero(values, labels[reserve]), low)
            with Native() as native:
                native.request('load '+str(path))
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                text = str(len(values))+' '+' '.join(map(str, values))
                self.assertEqual(native.request(f'firstzeroknown {identifier} {labels[reserve]} {text}')['step'], low)
                for count in (7, 80):
                    self.assertEqual(tuple(native.request(f'applyl0 {identifier} {count} {text}')['values']),
                                     word_literal(program, values, count))




    def test_rank_reader_primitive_integer_factor_and_annihilator(self):
        rng = random.Random(17711779)
        for n in (5, 8, 16, 32):
            for _ in range(25):
                u = tuple(rng.randrange(4) for _ in range(n))
                v = tuple(rng.randrange(4) for _ in range(n))
                m = Pool()._matrix(tuple(tuple(a*b for b in v) for a in u))
                values = tuple(rng.randrange(5) for _ in range(n))
                first = tuple(a*sum(b*x for b, x in zip(v, values)) for a in u)
                trace = sum(a*b for a, b in zip(u, v))
                for t in (1, 2, 7, 31):
                    self.assertEqual(m.apply(values, t), tuple(x*pow(trace, t-1) for x in first))
        pool = Pool()
        m = pool._matrix(((2, 0, 0, 0, 0, 0, 0, 0),)*8)
        before = pool.stats()['power_misses']
        self.assertEqual(m.apply((0, 1, 1, 1, 1, 1, 1, 1), 1 << 4096), (0,)*8)
        self.assertEqual(pool.stats()['power_misses'], before)


if __name__ == '__main__':
    unittest.main()
