"""Exact structural partition and clock parity between Python and portable GMP."""
import json
import os
from pathlib import Path
import subprocess
import unittest

from l0_classify import classify_control
from test_l0_total_regression import random_cases

HERE = Path(__file__).resolve().parent


def description(report):
    return [report.label, report.reason or '', report.names,
            [(r.matrix, tuple(sorted(r.cone.inequalities)), r.cone.equalities,
              tuple(sorted(r.postwrite)), r.decisions) for r in report.regions],
            report.adjacency, report.components, report.cycles,
            report.complex_cycles,
            [(int(r.admitted), r.warm, r.period) for r in report.recipes]]


class NativeControl(unittest.TestCase):
    def test_exact_graph_and_clocks(self):
        exe = Path(os.environ.get('L0_CONTROL_EXE',
                   HERE/'build/l0_control_native/test_l0_control_native.exe'))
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
