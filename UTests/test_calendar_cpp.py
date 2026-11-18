"""Ordered sparse-calendar conformance against the original instruction stream."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from pathlib import Path
import random
import tempfile
import unittest

from pid import Limits, decode, encode
from test_d0_sqlite import Native
from test_finite_delta import literal, zero_times

HERE = Path(__file__).resolve().parents[1]
L0 = Limits(max_depth=0)


def prepare(raw, original):
    number, labels = encode(raw, limits=L0)
    program = decode(number, limits=L0)
    values = tuple(original.get(v, 0) for v, _ in sorted(labels.items(), key=lambda p: p[1]))
    return number, program, values, labels


def fixtures():
    n = 70
    raw = tuple(((2*i, 2*i+1), (), (2*n,)) for i in range(n))
    yield raw, {**{2*i+1: (1 << 257)+i for i in range(n)}, 0: 11}
    # Forward cascade: starts sparse but almost every row becomes enabled.
    raw = tuple(((i,), (), (i+1,)) for i in range(n))+(((n, n+1), (), (n+2,)),)
    yield raw, {0: (1 << 521)+3, n+1: 17}
    # Reverse cascade: new sources belong to the following complete pass.
    raw = (((0, 1), (), (2,)),)+tuple(((v,), (), (0 if v == 3 else v-1,)) for v in range(3, n+3))
    yield raw, {1: (1 << 257)+7, n+2: 29}
    # Mutable guard activation precedes a later reader with a positive source.
    raw = (((0, 1), (), (2,)), ((3,), (), (4,)), ((5,), (4,), (6,)))
    raw += tuple(((20+i,), (4,), (6,)) for i in range(n))
    yield raw, {0: 3, 1: 9, 3: 1, 5: 17, 20+n-1: 19}
    # A zero at an instruction cut can be refilled before the pass boundary.
    raw = (((0, 1), (), (2,)), ((3,), (), (0,)))
    raw += tuple(((20+i,), (), (3,)) for i in range(n))
    yield raw, {0: 1, 1: 2, 3: 1, 20+n-1: 7}


class NativeCalendarTests(unittest.TestCase):
    def check_case(self, native, raw, original):
        pid, program, values, labels = prepare(raw, original)
        info = native.request(f"analyze {pid} 0 - - -")
        self.assertTrue(info["complete"])
        vectors = (values, tuple((1 << 521)+i+1 if v else 0 for i, v in enumerate(values)))
        for vector in vectors:
            encoded = str(len(vector))+" "+" ".join(map(str, vector))
            zeros = zero_times(program, vector)
            horizons = {0, 1, 2, 7, 71, 73}
            horizons.update(t+d for t in zeros if t is not None for d in (-1, 0, 1) if t+d >= 0)
            for t in sorted(horizons):
                self.assertEqual(tuple(native.request(f"applyl0 {info['id']} {t} {encoded}")["values"]), literal(program, vector, t))
            for variable in range(len(vector)):
                self.assertEqual(native.request(f"firstzeroknown {info['id']} {variable} {encoded}")["step"], zeros[variable])
        return info, values

    def test_long_sparse_dense_and_instruction_cuts(self):
        with Native() as native:
            for raw, original in fixtures():
                with self.subTest(rows=len(raw)):
                    self.check_case(native, raw, original)

    def test_random_acyclic_sources_and_mutable_guards(self):
        rng = random.Random(17712420)
        with Native() as native:
            for _ in range(18):
                raw = []
                for pc in range(72):
                    source = rng.randrange(14)
                    pool = list(range(source+1, 17))
                    second = rng.choice(pool) if len(pool)>1 and rng.randrange(3)==0 else None
                    sources = (source,) if second is None else (source, second)
                    available = [v for v in pool if v > max(sources)]
                    targets = tuple(sorted(rng.sample(available, min(len(available), rng.randrange(3)))))
                    guards = tuple(sorted(rng.sample([v for v in range(19) if v not in sources+targets], rng.randrange(3))))
                    raw.append((sources, guards, targets))
                initial = {v: rng.randrange(5) if rng.randrange(4)==0 else 0 for v in range(19)}
                self.check_case(native, tuple(raw), initial)

    def test_sqlite_rebuilds_only_derived_calendar(self):
        build = HERE/"build"; build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix="calendar cpp ") as folder:
            path = Path(folder)/"state.sqlite3"
            raw, original = next(fixtures())
            with Native() as native:
                self.check_case(native, raw, original)
                native.request("save "+str(path))
            with Native() as native:
                native.request("load "+str(path))
                self.check_case(native, raw, original)


if __name__ == "__main__":
    unittest.main()
