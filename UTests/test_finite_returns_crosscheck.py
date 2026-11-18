"""Independent literal observations plus Python/native certificate parity."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
import collections
import json
from pathlib import Path
import random
import re
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest

from d0 import Pool
from finite_returns import Plan, recognition
from native_test_paths import native_executable
from test_finite_returns import literal, monomial_word, multi_word, return_role_cases

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'build'/'plan_finite_returns'


def directed_cases():
    rng = random.Random(491773)
    for _ in range(120):
        rows, n = monomial_word(*(rng.randrange(1, 6) for _ in range(4)))
        rotation = rng.randrange(len(rows))
        rows = rows[rotation:] + rows[:rotation]
        yield rows, n, tuple(rng.randrange(20) for _ in range(n)), rng.randrange(180)
    for bits in (128, 1024, 4096):
        rows, n = monomial_word(3, 5, 1, 2)
        yield rows, n, (1 << bits, 1) + (0,) * (n-2), (1 << 2000) + 117
    for _ in range(80):
        rows, n = multi_word(rng.randrange(1, 4), rng.randrange(100))
        yield rows, n, tuple(rng.randrange(20) for _ in range(n)), rng.randrange(180)
    euclidean = (((0, 1), (), (2, 3)), ((0,), (), (1,)), ((2,), (), (0,)))
    guarded = (((0, 1), (), (2, 3)), ((2,), (), (0, 4)),
               ((3,), (4,), (1,)), ((5,), (), (4,)))
    for rows, n in ((euclidean, 4), (guarded, 6)):
        for _ in range(30):
            yield rows, n, tuple(rng.randrange(10) for _ in range(n)), rng.randrange(200)


def write_fixtures(directory):
    rng=random.Random(775018)
    directory.mkdir(parents=True, exist_ok=True)
    lines=[];snapshots=[];counts=collections.Counter();queries=0;literal_steps=0

    def tree_text(value):
        if value is None:return 'N '
        if isinstance(value,int):return f'I {value} '
        return f'T {len(value)} '+''.join(map(tree_text,value))

    def add(rows,n,x,T):
        nonlocal queries,literal_steps
        rows=tuple(tuple(tuple(role) for role in row) for row in rows)
        proof=recognition(rows,n)
        kind=0 if proof is None else proof.kind
        snapshots.append(tree_text(None if proof is None else proof.snapshot()))
        counts[kind]+=1
        lines.append(f'{n} {len(rows)} {kind} {int(proof is not None)}')
        lines.extend(' '.join(str(x) for role in row for x in (len(role),*role)) for row in rows)
        if proof is None:return
        word=SimpleNamespace(program=rows, width=n, pool=Pool())
        plan=Plan(word,proof)
        values=plan._apply(x,T)
        zeros=tuple(plan._first_zero(x,i) for i in range(n))
        if T<300:
            state=tuple(x);first=[0 if not v else None for v in state]
            for k in range(1,T+1):
                state=literal(rows,state);literal_steps+=1
                for i,v in enumerate(state):
                    if not v and first[i] is None:first[i]=k
            assert state==values,(rows,x,T,state,values)
            assert tuple(first)==tuple(t if t is not None and t<=T else None for t in zeros)
        lines.extend((' '.join(map(str,x)),str(T),' '.join(map(str,values)),
                      ' '.join('-' if t is None else str(t) for t in zeros)))
        queries+=1

    for case in directed_cases():add(*case)
    initial = (5, 18, 0, 0, 0, 0, 0, 1, 0)
    for rows, expected in return_role_cases():
        proof = recognition(rows, len(initial))
        assert (None if proof is None else proof.kind) == expected
        add(rows, len(initial), initial, 12)
    # This clock lasts 2**2048 passes while an unrelated observer grows
    # exponentially. A termination query must never materialize that growth.
    rows=(((6,),(),(0,1)),((7,),(),(2,3)),((8,),(),(10,11)),
          ((10,),(),(4,5)),((11,),(),(4,5)),((2,3),(),(7,9)),
          ((9,),(),(0,12)),((0,1),(),(6,12)),((4,5),(),(8,12)))
    huge=(0,(1<<2048)+117,1,1,(1<<4096)+1,(1<<4096)+1)+(0,)*7
    add(rows,13,huge,0)
    # Comparable kernels with two ages in the same bank exercise the FIR
    # scalar clock through the public Plan, rather than its isolated helper.
    n=6
    rows=[((0,1),(),(2,3)),((2,),(),(4,5))]
    def chain(source,target,age):
        nonlocal n
        stages=[source]+list(range(n,n+age-1));n+=age-1
        rows.extend(((stages[j],),(),(target if j==age-1 else stages[j+1],))
                    for j in range(age-1,-1,-1))
    chain(4,0,4);chain(5,0,5);chain(3,1,5)
    assert recognition(rows,n).kind==1
    add(rows,n,(3,(1<<2048)+117)+(1,)*(n-2),257)
    # Random syntax includes guarded ordinary cycles, competing consumers,
    # shared banks, readonly/mutable conditions, and rejected programs.
    for _ in range(12000):
        n=rng.randrange(3,13);m=rng.randrange(1,12);rows=[]
        for pc in range(m):
            role_sizes=[rng.choice((1,1,1,2)),rng.choice((0,0,0,1,2)),rng.randrange(3)]
            while sum(role_sizes)>n:
                role=1 if role_sizes[1] else 2
                role_sizes[role]-=1
            variables=rng.sample(range(n),sum(role_sizes));start=0;row=[]
            for count in role_sizes:row.append(tuple(sorted(variables[start:start+count])));start+=count
            rows.append(tuple(row))
        add(rows,n,tuple(rng.randrange(8) for _ in range(n)),rng.randrange(80))
    (directory/'crosscheck.txt').write_bytes(('\n'.join(lines)+'\n').encode('ascii'))
    (directory/'crosscheck_specs.txt').write_bytes(('\n'.join(snapshots)+'\n').encode('ascii'))
    return dict(counts=counts, queries=queries, literal_steps=literal_steps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixtures-only', action='store_true')
    parser.add_argument('--output-dir', type=Path, default=OUT)
    parser.add_argument('--native-exe', type=Path)
    args = parser.parse_args()
    begin = time.perf_counter()
    report = write_fixtures(args.output_dir)
    if not args.fixtures_only:
        native = args.native_exe
        if native is None:
            native = native_executable(
                'test_finite_returns_native', legacy='plan_prefix_activity/test_finite_returns_native')
        result = subprocess.run([str(native.resolve()), str(args.output_dir/'crosscheck.txt')],
                                text=True, capture_output=True, check=True)
        report.update(seconds=time.perf_counter()-begin, native=result.stdout.strip())
        (args.output_dir/'crosscheck.json').write_text(json.dumps(report, indent=2)+'\n', encoding='ascii')
    print(json.dumps(report,indent=2))


class NativeReturnCrosscheck(unittest.TestCase):
    @staticmethod
    def executable(name, legacy=None):
        path = native_executable(name, legacy=legacy)
        if not path.is_file():
            raise unittest.SkipTest(f'compile {name} first')
        return path

    @classmethod
    def fixtures(cls):
        directory = getattr(cls, '_fixture_directory', None)
        if directory is None:
            OUT.parent.mkdir(exist_ok=True)
            temp = TemporaryDirectory(dir=OUT.parent, prefix='return-fixtures-')
            cls.addClassCleanup(temp.cleanup)
            directory = Path(temp.name)
            report = write_fixtures(directory)
            if not {0, 1, 2, 3, 4} <= report['counts'].keys():
                raise AssertionError('missing recognition families in native fixture')
            cls._fixture_report = report
            cls._fixture_directory = directory
        return directory / 'crosscheck.txt', directory / 'crosscheck_specs.txt'

    def run_native(self, path, *args):
        result = subprocess.run([str(path), *map(str, args)], text=True,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_positive_fir(self):
        executable = self.executable('test_positive_fir_native')
        result = json.loads(self.run_native(executable))
        self.assertEqual(result, {'status': 'PASS', 'cases': 600, 'checks': 26401})

    def test_return_arithmetic(self):
        executable = self.executable(
            'test_finite_returns_native', legacy='plan_prefix_activity/test_finite_returns_native')
        fixture, _ = self.fixtures()
        output = self.run_native(executable, fixture)
        report = self._fixture_report
        words = sum(report['counts'].values())
        self.assertRegex(output, rf'^PASS returns C\+\+/GMP {words} words {report["queries"]} states [1-9]\d* first-zero [1-9]\d* FIR')

    def test_return_cache_codec(self):
        executable = self.executable(
            'test_finite_returns_sqlite', legacy='plan_prefix_activity/test_finite_returns_sqlite')
        fixture, specs = self.fixtures()
        output = self.run_native(executable, fixture, specs)
        report = self._fixture_report
        words = sum(count for kind, count in report['counts'].items() if kind)
        self.assertRegex(output, rf'^PASS native return cache records {words} words {report["queries"]} requests')
        self.assertRegex(output, r' [1-9]\d* FIR profiles rebuilt after load, slots')
        self.assertEqual(set(map(int, re.findall(r' (\d+):[1-9]\d*', output))),
                         set(range(120, 130)))

    def test_return_cache_codec_rejects_bad_fixtures(self):
        executable = self.executable(
            'test_finite_returns_sqlite', legacy='plan_prefix_activity/test_finite_returns_sqlite')
        OUT.parent.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=OUT.parent, prefix='return-invalid-') as temp:
            folder = Path(temp)
            empty, truncated, missing = (folder / name for name in ('empty', 'truncated', 'missing'))
            empty.touch()
            truncated.write_text('3 1 0 0\n2 0 1 0\n', encoding='ascii')
            rejected = folder / 'rejected'
            rejected.write_text('1 1 0 0\n1 0 0 0\n', encoding='ascii')
            for files in ((missing,), (empty,), (truncated,), (rejected, missing), (rejected, empty)):
                with self.subTest(files=files):
                    result = subprocess.run([str(executable), *map(str, files)], text=True,
                                            capture_output=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertNotIn('PASS', result.stdout)


if __name__=='__main__':main()
