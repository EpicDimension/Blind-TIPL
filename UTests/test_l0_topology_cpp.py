"""The diagnostic topology is identical in Python and portable C++17."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
import subprocess
import unittest

from l0_topology import describe_topology
from native_test_paths import native_executable
from test_l0_total_regression import cases, random_cases

NATIVE = native_executable('test_l0_topology_native',
                           legacy='implementation_l0_20261021/validation/topology_native/test_l0_topology_native')


def request(rows, width):
    data = [width, len(rows)]
    for row in rows:
        for role in row:
            data.append(len(role))
            data.extend(role)
    return ' '.join(map(str, data))+'\n'


@unittest.skipUnless(NATIVE.is_file(), 'build topology native test first')
class NativeTopologyTests(unittest.TestCase):
    def test_same_canonical_map_for_random_words_and_wide_indices(self):
        words = [(case.rows, len(case.values)) for case in (*cases(), *random_cases(202610220022, 3000))]
        words += [((), 0), ((), 5), ((((256, 65536), (1,), (255, 65535)),
                                      ((255,), (), (256,))), 65537)]
        native = subprocess.run([str(NATIVE)], input=''.join(request(*word) for word in words),
                                text=True, capture_output=True, check=True, timeout=120)
        self.assertEqual(len(native.stdout.splitlines()), len(words))
        for line, (rows, width) in zip(native.stdout.splitlines(), words):
            expected = json.loads(json.dumps(describe_topology(rows, width)))
            self.assertEqual(json.loads(line), expected, (rows, width))

    def test_invalid_roles_are_rejected(self):
        words = [((((0,), (), (0,)),), 1), ((((1,), (), ()),), 1),
                 ((((), (), ()),), 0), ((((0, 1), (1,), ()),), 2)]
        native = subprocess.run([str(NATIVE)], input=''.join(request(*word) for word in words),
                                text=True, capture_output=True, check=True, timeout=20)
        self.assertEqual([json.loads(line) for line in native.stdout.splitlines()],
                         [{'invalid': True}]*len(words))


if __name__ == '__main__':
    unittest.main()
