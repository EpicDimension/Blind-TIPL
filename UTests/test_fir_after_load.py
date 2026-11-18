"""Derived FIR profiles rebuild after real SQLite recovery in both backends."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import tempfile
import unittest

from d0 import Pool
from pid import encode,Limits
from test_d0_sqlite import Native
from test_positive_fir import return_word

HERE=Path(__file__).resolve().parents[1]
L0=Limits(max_depth=0)


def profiles(plan):
    return [clock for mode in plan.modes.values()
            for clock in (mode._fir or {}).values() if clock]


class FIRAfterLoad(unittest.TestCase):
    def test_real_sqlite_python_native_python_recovery(self):
        for h in (4,8):
            rows,n=return_word(h)
            number,labels=encode(rows,limits=L0)
            original=(2,10031)+(1,)*(n-2)
            order=sorted(labels,key=labels.get)
            values=tuple(original[v] for v in order)
            variables=(labels[0],labels[1])
            pool=Pool();analysis=pool.analyze(number,L0)
            self.assertEqual(analysis.parts[0].word._strategy,'return')
            for var in variables:self.assertIsNone(analysis.first_zero(values,var))
            expected=analysis.apply(values,257)
            self.assertTrue(profiles(analysis.parts[0].solver()))
            with tempfile.TemporaryDirectory(dir=HERE/'build') as td:
                path=Path(td)/'python.sqlite3';native_path=Path(td)/'native.sqlite3'
                pool.save(path)
                loaded=Pool(path);restored=loaded.analyze(number,L0)
                plan=restored.parts[0].solver()
                self.assertFalse(profiles(plan))
                for var in variables:self.assertIsNone(restored.first_zero(values,var))
                self.assertTrue(profiles(plan))
                self.assertEqual(restored.apply(values,257),expected)
                with Native() as native:
                    native.request(f'load {path}')
                    ident=native.request(f'analyze {number} 0 - - -')['id']
                    text=str(n)+' '+' '.join(map(str,values))
                    self.assertEqual(tuple(native.request(f'applyl0 {ident} 257 {text}')['values']),expected)
                    for var in variables:self.assertIsNone(native.request(f'firstzeroknown {ident} {var} {text}')['step'])
                    native.request(f'save {native_path}')
                again=Pool(native_path);last=again.analyze(number,L0)
                self.assertFalse(profiles(last.parts[0].solver()))
                for var in variables:self.assertIsNone(last.first_zero(values,var))
                self.assertTrue(profiles(last.parts[0].solver()))
                self.assertEqual(last.apply(values,257),expected)


if __name__=='__main__':unittest.main()
