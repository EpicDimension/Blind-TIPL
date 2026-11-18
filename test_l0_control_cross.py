"""Exact structural partition and clock parity between Python and portable GMP."""
import json
import os
import subprocess
import unittest

from l0_classify import classify_control, graph_class
from native_test_paths import native_executable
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


class NativeControl(unittest.TestCase):
    def test_exact_graph_and_clocks(self):
        exe = native_executable('test_l0_control_native', variable='L0_CONTROL_EXE',
                                legacy='l0_control_native/test_l0_control_native')
        if not exe.is_file():
            self.skipTest('build_l0_control.ps1 first')
        process = subprocess.Popen([str(exe)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding='ascii', bufsize=1)
        try:
            count = int(os.environ.get('L0_CONTROL_CASES', 500))
            for case in random_cases(202610212301, count):
                parts = [len(case.values), len(case.rows)]
                for row in case.rows:
                    for role in row:
                        parts.extend((len(role), *role))
                process.stdin.write(' '.join(map(str, parts))+'\n')
                process.stdin.flush()
                line = process.stdout.readline()
                self.assertTrue(line, 'native control process exited')
                got = json.loads(line)
                expected = json.loads(json.dumps(description(classify_control(
                    case.rows, len(case.values)))))
                if got[0] == expected[0] == 'DEFERRED':
                    # Object sizes differ between Python and GMP. Both discard
                    # the whole partial graph; the first exhausted budget may differ.
                    got[1] = expected[1]
                self.assertEqual(got, expected, (case.rows, len(case.values)))
        finally:
            process.stdin.close()
            process.stdin = None
            output, error = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, error)
            self.assertEqual(output, '')
            self.assertEqual(error, '')


if __name__ == '__main__':
    unittest.main()
