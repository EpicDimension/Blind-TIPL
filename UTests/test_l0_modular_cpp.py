"""Independent scalar-residue parity, including huge exponents and gains."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
from random import Random
import subprocess
import unittest

from d0_binary import tree_pack
from native_test_paths import native_executable


EXE = native_executable('benchmark_l0_clocks_native', variable='L0_CLOCK_EXE',
                        legacy='l0_clocks_native/benchmark_l0_clocks_native')


def reference(gain, count, modulus):
    if not count:
        return 0
    if gain == 0:
        return 1 % modulus
    if gain == 1:
        return count % modulus
    return ((pow(gain, count, modulus*(gain-1))-1)//(gain-1)) % modulus


@unittest.skipUnless(EXE.exists(), 'build_l0_clocks.ps1 has not been run')
class ModularClockCpp(unittest.TestCase):
    def test_verification_matches_default_output_for_every_variant(self):
        data = ''.join(f'1 2048 {mode} 1 1 2' + (' 3' if mode >= 2 else '') + '\n'
                       for mode in range(6))
        ordinary = subprocess.run([str(EXE)], input=data, text=True,
                                  capture_output=True, timeout=10, check=False)
        compact = subprocess.run([str(EXE), "--verify"], input=data, text=True,
                                 capture_output=True, timeout=10, check=False)
        self.assertEqual((ordinary.returncode, ordinary.stderr), (0, ""))
        self.assertEqual((compact.returncode, compact.stderr), (0, ""))
        rows = [json.loads(line) for line in ordinary.stdout.splitlines()]
        self.assertEqual(len(rows), 6)
        self.assertEqual(compact.stdout.splitlines(), [row["wire"] for row in rows])
        for row in rows:
            self.assertEqual(row.keys(), {"ns", "repeats", "peak_extra_bytes", "wire"})
            self.assertEqual(row["repeats"], 1)
            self.assertGreaterEqual(row["ns"], 0)
            self.assertGreaterEqual(row["peak_extra_bytes"], 0)

    def test_verification_preserves_prefix_and_failure_diagnostic(self):
        data = '1 2048 5 1 3 7 17\n1 2048 4 1 3\n'
        ordinary = subprocess.run([str(EXE)], input=data, text=True,
                                  capture_output=True, timeout=10, check=False)
        compact = subprocess.run([str(EXE), "--verify"], input=data, text=True,
                                 capture_output=True, timeout=10, check=False)
        self.assertEqual((ordinary.returncode, ordinary.stderr),
                         (1, "truncated clock fixture\n"))
        self.assertEqual((compact.returncode, compact.stderr),
                         (ordinary.returncode, ordinary.stderr))
        row, = ordinary.stdout.splitlines()
        self.assertEqual(compact.stdout.splitlines(), [json.loads(row)["wire"]])

    def test_exact_residue_and_binary_kernel_parity(self):
        cases = [(gain, count, modulus) for gain in range(17)
                 for count in range(33) for modulus in range(1, 65)]
        rng = Random(202610222402)
        for index in range(5000):
            bits = rng.randrange(1, 257)
            modulus = (1 << bits) if index % 2 else rng.getrandbits(bits)+1
            cases.append((rng.getrandbits(rng.randrange(1, 257)),
                          rng.getrandbits(rng.randrange(1, 257)), modulus))
        for bits in (1, 2, 8, 16, 64, 257, 4097):
            for gain in (0, 1, 2, 3, 4, 6, 17, (1 << 2048)+2, (1 << 2048)+1):
                for count in (0, 1, bits-1, bits, bits+1, 1 << 8192,
                              (1 << 8192)+(1 << 4096)+123):
                    cases.append((gain, count, 1 << bits))
        data = ''.join(f'1 2048 {mode} 1 {gain} {count} {modulus}\n'
                       for gain, count, modulus in cases for mode in (4, 5))
        result = subprocess.run([str(EXE), "--verify"], input=data, text=True,
                                capture_output=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = result.stdout.splitlines()
        self.assertEqual(len(rows), 2*len(cases))
        for index, case in enumerate(cases):
            expected = tree_pack((reference(*case),)).hex()
            self.assertEqual(rows[2*index], expected, case)
            self.assertEqual(rows[2*index+1], expected, case)


if __name__ == '__main__':
    unittest.main()
