"""Exact structural partition and clock parity between Python and portable GMP."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
from tempfile import TemporaryFile
import unittest

from l0_classify import classify_control, graph_class
from native_test_paths import BUILD, native_executable, native_timeout
from test_l0_total_regression import random_cases



class SparseHistory(unittest.TestCase):
    def test_wide_sparse_cycles_match_the_canonical_bitset_order(self):
        edges = [(v+1,) for v in range(159)]+[()]
        edges[2], edges[19] = (19, 20), (2, 36)
        edges[55], edges[67], edges[75] = (67, 75), (55,), (67,)
        edges[96], edges[159] = (96, 97), (156,)
        masks = tuple(sum(1 << target for target in row) for row in edges)

        # Add many one-way edges to an acyclic sink without changing any
        # existing component or cycle. The dense graph uses bitset closure.
        dense = tuple(row | sum(1 << target for target in range(120, 156)) if v < 120 else row
                      for v, row in enumerate(masks))
        expected = graph_class(dense)
        self.assertEqual(graph_class(masks), expected)
        self.assertEqual(expected[0], 'CLOSED_NONFLAT')
        self.assertIn((2, 19), expected[2])
        self.assertIn((96,), expected[2])
        self.assertEqual(expected[3], ((55, 67, 75),))


def description(report):
    return [report.label, report.reason or '', report.names,
            [(r.matrix, tuple(sorted(r.cone.inequalities)), r.cone.equalities,
              tuple(sorted(r.postwrite)), r.decisions) for r in report.regions],
            report.adjacency, report.components, report.cycles,
            report.complex_cycles,
            [(int(r.admitted), r.warm, r.period) for r in report.recipes]]


def request(case):
    parts = [len(case.values), len(case.rows)]
    for row in case.rows:
        for role in row:
            parts.extend((len(role), *role))
    return ' '.join(map(str, parts))+'\n'


class NativeControl(unittest.TestCase):
    def check_reply(self, case, line):
        got = json.loads(line)
        expected = json.loads(json.dumps(description(classify_control(case.rows, len(case.values)))))
        if got[0] == expected[0] == 'DEFERRED':
            # Object sizes differ between Python and GMP. Both discard the
            # partial graph, but may exhaust different budgets first.
            got[1] = expected[1]
        self.assertEqual(got, expected, (case.rows, len(case.values)))

    def run_shard(self, exe, cases, offset):
        label = f'native control shard {offset}'
        try:
            # A Windows stdin pipe can block before communicate checks its timeout.
            with TemporaryFile(dir=BUILD) as source:
                source.writelines(request(case).encode('ascii') for case in cases)
                source.seek(0)
                run = subprocess.run([str(exe)], stdin=source, capture_output=True,
                                     timeout=native_timeout(60))
        except subprocess.TimeoutExpired as error:
            complete = (error.stdout or b'').count(b'\n')
            pending = f'case {offset+2*complete}' if complete < len(cases) else 'process exit'
            stderr = (error.stderr or b'').decode(errors='replace')
            self.fail(f'{label} timed out after {error.timeout}s with '
                      f'{complete}/{len(cases)} replies, pending {pending}\n{stderr}')
        self.assertEqual(run.returncode, 0, (label, run.stderr))
        self.assertEqual(run.stderr, b'', label)
        replies = run.stdout.decode('ascii').splitlines(keepends=True)
        self.assertEqual(len(replies), len(cases), label)
        self.assertTrue(all(line.endswith('\n') for line in replies), f'{label}: incomplete reply')
        return replies

    def check_windows(self, exe, cases):
        BUILD.mkdir(exist_ok=True)
        replies = ['']*len(cases)
        with ThreadPoolExecutor(max_workers=2) as pool:
            shards = [pool.submit(self.run_shard, exe, cases[offset::2], offset)
                      for offset in range(min(2, len(cases)))]
            for offset, shard in enumerate(shards):
                replies[offset::2] = shard.result()
        for case, line in zip(cases, replies, strict=True):
            self.check_reply(case, line)

    def test_exact_graph_and_clocks(self):
        exe = native_executable('test_l0_control_native', variable='L0_CONTROL_EXE',
                                legacy='l0_control_native/test_l0_control_native')
        if not exe.is_file():
            self.skipTest('build_l0_control.ps1 first')
        count = int(os.environ.get('L0_CONTROL_CASES', 500))
        cases = random_cases(202610212301, count)
        if os.name == 'nt':
            self.check_windows(exe, list(cases))
            return
        process = subprocess.Popen([str(exe)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding='ascii', bufsize=1)
        try:
            for case in cases:
                process.stdin.write(request(case))
                process.stdin.flush()
                line = process.stdout.readline()
                self.assertTrue(line, 'native control process exited')
                self.check_reply(case, line)
        finally:
            process.stdin.close()
            process.stdin = None
            output, error = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, error)
            self.assertEqual(output, '')
            self.assertEqual(error, '')


if __name__ == '__main__':
    unittest.main()
