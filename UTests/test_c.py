"""C/GMP conformance against the Python codec, using a handful of batches.

Run after compiling: python -B test_c.py -v
PID_C_EXE can select another compiler/sanitizer build. No historical modules
are imported, and expected trees come from public decode, not its event stream.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from decimal import Decimal
from itertools import product
import json
import random
import subprocess
import unittest

from native_test_paths import native_executable
from pid import Call, Limits, decode, encode, translate


U = lambda variable: ((variable,), (), ())


def bounds(limits):
    return " ".join("-" if value is None else str(value) for value in (
        limits.max_depth, limits.max_deltas,
        limits.max_variables, limits.max_children))


def tree_events(program):
    """Explicit structural closes, including the final EOF closes; no recursion."""
    result, stack = [], [iter(program)]
    while stack:
        item = next(stack[-1], None)
        if item is None:
            stack.pop()
            if stack:
                result.append([-1, None])
        elif isinstance(item, Call):
            result.append([1, [list(group) for group in item.header]])
            stack.append(iter(item.body))
        else:
            result.append([0, [list(group) for group in item]])
    return result


def decode_case(number, limits=Limits()):
    return (f"decode {number} {bounds(limits)}",
            tree_events(decode(number, limits=limits)))


def translate_case(number, source=Limits(), target=Limits()):
    try:
        expected = translate(number, source=source, target=target)
    except ValueError:
        expected = None
    return (f"translate {number} {bounds(source)} {bounds(target)}", expected)


class CConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = native_executable("pid", variable="PID_C_EXE", require_override=True)
        if not cls.executable.is_file():
            raise unittest.SkipTest("compile build/pid first, or set PID_C_EXE")

    def assert_batch(self, cases):
        cases = list(cases)
        self.assertTrue(cases)
        process = subprocess.run(
            [str(self.executable), "--batch"],
            input="".join(command + "\n" for command, _ in cases),
            capture_output=True, text=True, encoding="ascii", timeout=120)
        lines = process.stdout.splitlines()
        self.assertEqual(len(lines), len(cases), process.stderr[-4000:])
        for (command, expected), line in zip(cases, lines):
            with self.subTest(command=command[:160]):
                self.assertEqual(json.loads(line), expected)
        expected_status = int(any(expected is None for _, expected in cases))
        self.assertEqual(process.returncode, expected_status,
                         process.stderr[-4000:])
        if expected_status == 0:
            self.assertEqual(process.stderr, "")

    def test_all_small_limit_combinations(self):
        cases = []
        rng = random.Random(110391)
        for depth, deltas, variables, children in product(
                (None, 0, 1, 2), (None, 0, 1, 2),
                (None, 1, 2, 3, 4, 6), (None, 0, 1, 2)):
            limits = Limits(depth, deltas, variables, children)
            samples = list(range(1, 65))
            if variables != 1:
                samples += [rng.getrandbits(96) or 1 for _ in range(3)]
            for number in samples:
                cases.append(decode_case(number, limits))
        self.assert_batch(cases)

    def test_large_integer_decoding(self):
        namespaces = (
            Limits(), Limits(max_depth=0), Limits(max_deltas=0),
            Limits(max_depth=0, max_deltas=0),
            Limits(max_depth=1, max_children=1),
            Limits(max_depth=1, max_children=1, max_deltas=0),
            Limits(max_depth=2, max_deltas=1, max_variables=3),
            Limits(max_depth=3, max_children=2, max_variables=6),
            Limits(max_variables=2), Limits(max_variables=4),
            Limits(max_children=0, max_variables=3, max_deltas=2),
        )
        cases, rng = [], random.Random(503799)
        for limits in namespaces:
            for bits in (32, 64, 128, 256, 1024, 4096):
                samples = ((1 << bits) - 1, 1 << (bits - 1))
                samples += tuple(rng.getrandbits(bits) or 1 for _ in range(5))
                cases.extend(decode_case(number, limits) for number in samples)
        self.assert_batch(cases)

    def test_canonical_translation_and_roundtrips(self):
        cases, rng = [], random.Random(953021)
        namespaces = (
            Limits(), Limits(max_depth=0),
            Limits(max_depth=0, max_deltas=0),
            Limits(max_depth=0, max_deltas=2, max_variables=3),
            Limits(max_depth=1, max_children=1, max_deltas=0,
                   max_variables=3),
            Limits(max_depth=2, max_children=2, max_variables=5),
            Limits(max_depth=2, max_deltas=1, max_variables=3),
            Limits(max_variables=1), Limits(max_depth=1, max_variables=2),
            Limits(max_children=0, max_variables=4),
        )
        for limits in namespaces:
            samples = list(range(1, 201))
            if limits.max_variables != 1:
                samples += [rng.getrandbits(bits) or 1
                            for bits in (64, 256, 1024, 4096)
                            for _ in range(3)]
            for number in samples:
                canonical = translate(number, source=limits)
                cases.append(translate_case(number, limits))
                cases.append(translate_case(canonical, target=limits))
                cases.append(translate_case(number, limits, limits))
                cases.append(decode_case(canonical))
        self.assert_batch(cases)

    def test_cross_language_translations_and_rejections(self):
        namespaces = (
            Limits(), Limits(max_depth=0), Limits(max_deltas=0),
            Limits(max_children=1), Limits(max_variables=1),
            Limits(max_variables=2), Limits(max_variables=3),
            Limits(max_depth=1, max_children=1, max_deltas=0,
                   max_variables=3),
            Limits(max_depth=2, max_children=2, max_deltas=1,
                   max_variables=4),
        )
        cases, rng = [], random.Random(17911)
        for source, target in product(namespaces, repeat=2):
            samples = list(range(1, 49))
            if source.max_variables != 1:
                samples += [rng.getrandbits(128) or 1 for _ in range(3)]
            for number in samples:
                cases.append(translate_case(number, source, target))
        # A failed translation must not leave counters or scope for the next one.
        cases.extend((decode_case(415), translate_case(343, Limits(0)),
                      decode_case(1, Limits(max_variables=1))))
        self.assert_batch(cases)

    def test_eof_returns_scopes_and_global_budgets(self):
        inner = Call(U(1), (U(2),))
        programs = (
            (Call(U(0), (inner,)),),
            (Call(U(0), (U(1),)), U(2)),
            (Call(U(0), (inner, U(3))),),
            (Call(U(0), (inner,)), U(3)),
            (Call(U(0), (U(1),)), Call(U(0), (U(1),))),
            # The guard 1 remains accessible in both descendants. Controls
            # 3/4 become accessible again after the inner return, and 0/2
            # after the outer return. The deltas/children budgets are global.
            (Call(((0,), (1,), (2,)), (
                U(1),
                Call(((3,), (1,), (4,)), (
                    ((1, 5), (6,), (7, 8)),)),
                ((3,), (4,), ()),)),
             ((0,), (2,), ()),
             Call(U(0), (((1, 2), (), ()),))),
            # V2 admits a timer with guard but not timer+accumulator: the
            # latter would leave no variable for the nonempty child body.
            (Call(((0,), (1,), ()), (U(1),)),),
            (Call(((0,), (), (1,)), (U(2),)),),
        )
        targets = (
            Limits(), Limits(max_depth=0), Limits(max_depth=1),
            Limits(max_depth=2), Limits(max_children=0),
            Limits(max_children=1), Limits(max_children=2),
            Limits(max_children=3), Limits(max_deltas=0),
            Limits(max_deltas=1), Limits(max_deltas=2),
            Limits(max_variables=1), Limits(max_variables=2),
            Limits(max_variables=3), Limits(max_variables=9),
            Limits(max_depth=2, max_children=3, max_deltas=2,
                   max_variables=9),
        )
        cases = []
        for program in programs:
            number = encode(program)[0]
            cases.append(decode_case(number))
            for target in targets:
                cases.append(translate_case(number, target=target))
                try:
                    translated = translate(number, target=target)
                except ValueError:
                    continue
                cases.append(decode_case(translated, target))
                cases.append(translate_case(translated, source=target))
        self.assert_batch(cases)

    def test_deep_1500_eof_and_explicit_return_cascade(self):
        depth = 1500
        nested = (U(depth),)
        for variable in reversed(range(depth)):
            nested = (Call(U(variable), nested),)
        cases = []
        target = Limits(depth, 0, depth + 2, depth)
        for program in (nested, nested + (U(depth + 1),)):
            number = encode(program)[0]
            translated = translate(number, target=target)
            cases += [decode_case(number), translate_case(number, target=target),
                      decode_case(translated, target),
                      translate_case(translated, source=target),
                      translate_case(number, target=Limits(max_depth=depth - 1)),
                      translate_case(number, target=Limits(max_children=depth - 1)),
                      translate_case(number, target=Limits(max_variables=depth))]
        self.assert_batch(cases)

    def test_invalid_batch_requests_and_recovery(self):
        commands = (
            "decode 0", "decode -1", "decode nope", "decode 1.0",
            "decode", "unknown 1", "translate 0", "translate -3",
            "decode 1 0 0 0 0", "decode 1 -2 - - -",
            "decode 1 - - - -1", "decode 1 0 0 2",
            "decode 1 - - - - extra", "translate 1 0 0 2",
            "translate 1 - - - - 0 0 2", "translate 1 - - - - - - 0 -",
            "translate 1 - - - - - - - - extra",
            "translate 1 - - - - - - - - too many tokens",
            "decode 1 999999999999999999999999999999 - - -",
            "decode 1 - - 999999999999999999999999999999 -",
        )
        cases = []
        for command in commands:
            cases.append((command, None))
            cases.append(decode_case(415))
            cases.append(translate_case(343, Limits(max_depth=0)))
        self.assert_batch(cases)

    def test_embedded_nul_rejects_the_entire_batch_row(self):
        malformed = (
            b"\x00", b"\x00decode 1", b"decode\x00 1", b"decode 1\x00",
            b"translate 1\x00 " + b"9" * 16384,
            b"decode 1 --max-instructions 1\x00 --max-instructions 0",
        )
        commands = b"\r\n".join(command + b"\r\ndecode 1" for command in malformed)
        # An unterminated bad row still has one response at EOF.
        commands += b"\r\n \t\r\ntranslate 1\x00"
        process = subprocess.run(
            [str(self.executable), "--batch"], input=commands,
            capture_output=True, timeout=30,
        )
        self.assertEqual(process.returncode, 1)
        self.assertEqual([json.loads(line) for line in process.stdout.splitlines()],
                         [None, tree_events(decode(1))] * len(malformed) + [None])
        self.assertEqual(process.stderr.splitlines(),
                         [b"invalid command or limits"] * (len(malformed) + 1))

    def test_optional_instruction_limit(self):
        program = (Call(U(0), (Call(U(1), (U(2),)),)),)
        explicit_returns = program + (U(3),)
        nested = encode(program)[0]
        explicit = encode(explicit_returns)[0]
        cases = (
            ("decode 1 --max-instructions 0", None),
            (f"decode {nested} --max-instructions 2", None),
            (f"decode {nested} --max-instructions 3", tree_events(program)),
            (f"decode {explicit} --max-instructions 3", None),
            (f"decode {explicit} --max-instructions 4", tree_events(explicit_returns)),
            (f"decode 1 --max-instructions {1 << 200}", tree_events(decode(1))),
            ("decode 2 0 0 1 0 --max-instructions 2", tree_events((U(0), U(0)))),
            ("decode 1 --max-instructions -1", None),
            ("decode 1 --max-instructions", None),
            ("translate 1 --max-instructions 1", None),
            ("decode 1 --max-instructions 1", tree_events(decode(1))),
        )
        self.assert_batch(cases)
        process = subprocess.run(
            [str(self.executable), "decode", str(1 << 200), "-", "-", "1", "-",
             "--max-instructions", str((1 << 200) - 1)],
            capture_output=True, text=True, encoding="ascii", timeout=5)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(process.stdout, "null\n")
        self.assertEqual(process.stderr, "instruction limit exceeded\n")

    def test_zero_instruction_limit_precedes_decoding_in_every_namespace(self):
        large_pid = b"9" * 60000
        cases = (
            b"decode " + large_pid + b" - - 2 - --max-instructions 000",
            b"decode " + large_pid + b" --max-instructions 0",
            b"decode 0001 - - 1 - --max-instructions 0",
            b"decode 0000 --max-instructions 0",
            b"decode -1 --max-instructions 0",
            b"decode 1 --max-instructions 0001",
        )
        process = subprocess.run(
            [str(self.executable), "--batch"], input=b"\n".join(cases) + b"\n",
            capture_output=True, timeout=10,
        )
        self.assertEqual(process.returncode, 1)
        self.assertEqual([json.loads(line) for line in process.stdout.splitlines()],
                         [None] * 5 + [tree_events(decode(1))])
        self.assertEqual(process.stderr.splitlines(),
                         [b"instruction limit exceeded"] * 3 +
                         [b"invalid PID or limits", b"invalid command or limits"])

    def test_decode_across_staging_thresholds(self):
        # Each row and its separator take 16 bytes. Cross the first allocation,
        # subsequent growth steps and the spill boundary with the same row.
        self.assert_batch((f"decode {count} - - 1 -", tree_events((U(0),) * count))
                          for count in (512, 513, 1024, 1025, 2048, 2049, 4096, 4097, 8193))

    def test_decode_on_both_sides_of_maximum_memory_buffer(self):
        row = b"[0,[[0],[],[]]]"
        counts = (262144, 262145)
        commands = "".join(f"decode {count} - - 1 -\n" for count in counts) + "decode 1\n"
        process = subprocess.run([str(self.executable), "--batch"], input=commands.encode(),
                                 capture_output=True, check=True, timeout=15)
        self.assertEqual(process.stderr, b"")
        parts = process.stdout.splitlines()
        self.assertEqual(len(parts), len(counts) + 1)
        for count, data in zip(counts, parts):
            self.assertEqual(data, b"[" + (row + b",") * (count - 1) + row + b"]")
        self.assertEqual(parts[-1], b"[" + row + b"]")

    def test_staged_large_decode_and_late_failure(self):
        # The unrestricted space needs an actual decoding walk. At either
        # size the last row exceeds the budget, after staging earlier rows.
        cases = []
        for count in (1024, 4097):
            program = tuple(U(i) for i in range(count))
            number = str(Decimal(encode(program)[0]))
            cases.extend((
                (f"decode {number} --max-instructions {count - 1}", None),
                (f"decode {number} --max-instructions {count}", tree_events(program)),
                decode_case(1),
            ))
        self.assert_batch(cases)

    def test_single_command_defaults_and_errors(self):
        for arguments, expected in (
                (["decode", "415"], tree_events(decode(415))),
                (["translate", "343", "0", "-", "-", "-"], 507),
                (["translate", "507", "-", "-", "-", "-",
                  "0", "-", "-", "-"], 343),
                (["translate", "5633207"], 5633207),
                (["decode", "0"], None),
                (["translate", "415", "-", "-", "-", "-",
                  "0", "-", "-", "-"], None)):
            with self.subTest(arguments=arguments):
                process = subprocess.run(
                    [str(self.executable), *arguments],
                    capture_output=True, text=True, encoding="ascii", timeout=30)
                self.assertEqual(json.loads(process.stdout), expected)
                self.assertEqual(process.returncode, int(expected is None),
                                 process.stderr)


if __name__ == "__main__":
    unittest.main()
