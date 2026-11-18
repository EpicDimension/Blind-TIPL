"""Cold native admission regressions for the structural-prefix hot path."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest

from d0 import Pool
from pid import Limits
from test_d0_sqlite import Native


class NativeCoexistenceAdmission(unittest.TestCase):
    def test_nonpruning_prefix_returns_cleanly(self):
        # The first core is delta(a,b)->c; a->(b,c); c->a.  All three
        # instructions survive the structural prefix (keep=7).  Its original
        # MSVC/O2 path crashed while testing whether that mask pruned anything.
        pool = Pool()
        with Native() as native:
            for number in (1039958, 5535814):
                expected = pool.analyze(number, Limits(max_depth=0))
                actual = native.request(f'analyze {number} 0 - - -')
                self.assertEqual(actual['width'], expected.width)
                self.assertEqual(actual['complete'], expected.complete)


if __name__ == '__main__':
    unittest.main()
