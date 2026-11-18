"""Bounded requests preserve exact results and leave resident facts usable."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from contextlib import contextmanager
import json
from pathlib import Path
from queue import Queue
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from compiler.backends import EvaluationError, GmpEvaluator, PythonEvaluator
from compiler.decimal_io import format_decimal
from d0 import Pool
from pid import Call, decode, encode
from native_test_paths import native_executable, native_timeout
from test_hierarchy import literal_hierarchy


def require_native():
    executable = native_executable("d0", variable="D0_CPP_EXE")
    if not executable.is_file():
        raise unittest.SkipTest("compile build/d0 first, or set D0_CPP_EXE")
    return executable


class CompilerBudgetTests(unittest.TestCase):
    def test_python_budget_preserves_resident_analysis(self):
        self.check_adapter(PythonEvaluator(max_instructions=3, max_bits=32))

    def test_gmp_budget_preserves_resident_analysis(self):
        evaluator = GmpEvaluator(require_native(), max_instructions=3, max_bits=32)
        with evaluator.session():
            self.check_adapter(evaluator)

    def test_compiler_applies_quota_to_each_materialized_integer(self):
        with PythonEvaluator(max_bits=9, isolated=False).session() as evaluator:
            self.assertEqual(evaluator.apply(7, (511, 0)), (0, 511))
            with self.assertRaises(EvaluationError):
                evaluator.apply(7, (512, 0))
            with self.assertRaises(EvaluationError):
                evaluator.apply(7, (511, 1))

    def test_compiler_explicit_quota_can_exceed_the_default(self):
        width = (1 << 20)+1
        with PythonEvaluator(max_bits=width, isolated=False).session() as evaluator:
            self.assertEqual(evaluator.apply(1, (1 << (width-1),)), (0,))

    def check_pid_metadata_quota(self, make):
        pid = encode((((0,), (), (1,)),) * 49)[0]
        higher = (1 << 20)+1
        too_long = 1 << (higher-1)
        with make(max_bits=4).session() as evaluator:
            self.assertGreater(pid.bit_length(), evaluator.max_bits)
            self.assertEqual(evaluator.apply(pid, (1, 2)), (0, 3))
            with self.assertRaisesRegex(EvaluationError, "presupuesto del intérprete"):
                evaluator.apply(too_long, (1,))
        with make(max_instructions=1, max_bits=higher).session() as evaluator:
            with self.assertRaisesRegex(EvaluationError, "instruction limit exceeded"):
                evaluator.apply(too_long, (1,))
            self.assertEqual(evaluator.apply(1, (2,)), (0,))

    def test_python_metadata_keeps_its_floor_and_allows_explicit_extension(self):
        self.check_pid_metadata_quota(lambda **caps: PythonEvaluator(isolated=False, **caps))

    def test_gmp_metadata_keeps_its_floor_and_allows_explicit_extension(self):
        executable = require_native()
        self.check_pid_metadata_quota(lambda **caps: GmpEvaluator(executable, **caps))

    def test_python_transport_timeout_selects_a_worker(self):
        with patch("compiler.backends.find_spec", return_value=None), PythonEvaluator(timeout=5).session() as evaluator:
            self.assertEqual(evaluator.apply(7, (3, 4)), (0, 7))
            self.assertIsNotNone(evaluator._worker.process)
        with self.assertRaisesRegex(ValueError, "isolated Python worker"):
            PythonEvaluator(isolated=False, timeout=5)

    def check_adapter(self, evaluator):
        self.assertEqual(evaluator.apply(7, (3, 4)), (0, 7))
        tree = (((0,), (), ()),) * 4
        with self.assertRaisesRegex(EvaluationError, "instruction limit exceeded"):
            evaluator.apply(encode(tree)[0], (1,))
        with self.assertRaises(EvaluationError):
            evaluator.apply(7, (1 << 32, 2))
        self.assertEqual(evaluator.apply(7, (9, 4)), (0, 13))


class ProtocolBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = require_native()

    def batch(self, commands, *options):
        result = subprocess.run(
            (self.executable, *map(str, options), "--batch"),
            input="\n".join(commands), capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        replies = tuple(map(json.loads, result.stdout.splitlines()))
        self.assertEqual(len(replies), len(commands))
        return replies

    def test_bit_quota_keeps_all_64_bits_across_supervisor(self):
        command = ("analyze 7", "applyl0 0 1 2 3 4")
        for limit in ((1 << 32) - 1, 1 << 32, (1 << 64) - 1):
            with self.subTest(limit=limit):
                self.assertEqual(self.batch(command, "--max-bits", limit)[1], {"values": [0, 7]})
        overflow = subprocess.run(
            (self.executable, "--max-bits", str(1 << 64), "--batch"), input=command[0],
            capture_output=True, text=True, timeout=15)
        self.assertNotEqual(overflow.returncode, 0)
        self.assertIn("index too large", overflow.stdout + overflow.stderr)

    def test_instructions_fibonacci_and_reuse(self):
        huge_pid = 10**30
        compact_horizon = 1 << 96
        replies = self.batch((
            "analyze 415",                # three instructions, implicit EOF returns
            f"analyze {huge_pid} - 1 1 2",
            f"cook {huge_pid} - 1 1 2",
            "matrix 2 1 1 1 0",
            "power 0 32",
            "power 0 735104831467",
            "power 0 5",
            "matrix 2 1 0 0 1",
            f"apply 1 {compact_horizon} 2 3 4",
            "analysis 0",
        ), "--max-instructions", 3, "--max-bits", 64)
        self.assertEqual(replies[0]["width"], 3)
        for answer in replies[1:3]:
            self.assertEqual(answer, {"error": "instruction limit exceeded"})
        self.assertEqual(replies[4]["matrix"], [[3524578, 2178309], [2178309, 1346269]])
        self.assertIn("limite numerico", replies[5]["error"])
        self.assertEqual(replies[6]["matrix"], [[8, 5], [5, 3]])
        self.assertEqual(replies[8]["values"], [3, 4])
        self.assertEqual(replies[9], replies[0])

    def test_dense_counts_and_response_size(self):
        replies = self.batch((
            "matrix 0",
            "matrix 1025",
            "matrix 2 1",
            "apply 0 0 1000000000000",
            "stats",
            "power 0 0",
        ), "--max-response-bytes", 120)
        self.assertEqual(replies[0]["width"], 0)
        self.assertEqual(replies[1], {"error": "input element limit exceeded"})
        self.assertEqual(replies[2], {"error": "missing argument"})
        self.assertEqual(replies[3], {"error": "input element limit exceeded"})
        self.assertEqual(replies[4], {"error": "response byte limit exceeded"})
        self.assertEqual(replies[5], {"matrix": []})

    def test_request_length_and_unbounded_mode(self):
        replies = self.batch((" " * 4095 + "analyze 1", " " * ((4 << 20) + 1), "analyze 1"))
        self.assertEqual(replies[0]["width"], 1)
        self.assertEqual(replies[1], {"error": "request byte limit exceeded"})
        self.assertEqual(replies[2]["width"], 1)
        self.assertEqual(self.batch(("analyze 4 - - 1 -",), "--unbounded")[0]["width"], 1)

    @contextmanager
    def live_batch(self, *options):
        with subprocess.Popen((self.executable, *options, "--batch"), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            output = Queue()

            def read_lines():
                for line in process.stdout:
                    output.put(line)

            def send(data):
                process.stdin.write(data)
                process.stdin.flush()

            def receive():
                return json.loads(output.get(timeout=native_timeout(8)))

            reader = Thread(target=read_lines, daemon=True)
            reader.start()
            try:
                yield send, receive
                process.stdin.close()
                self.assertEqual(process.wait(timeout=native_timeout(8)), 0)
                reader.join()
                self.assertTrue(output.empty())
                self.assertEqual(process.stderr.read(), b"")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                reader.join()

    def test_oversized_line_replies_before_newline_and_resumes_after_it(self):
        with self.live_batch() as (send, receive):
            send(b"x" * ((4 << 20) + 1))
            self.assertEqual(receive(), {"error": "request byte limit exceeded"})
            send(b"analyze 2\nanalyze 1\n")
            self.assertEqual(receive()["width"], 1)

    def test_oversized_block_row_replies_and_preserves_prefix_and_next_row(self):
        with self.live_batch("--unbounded") as (send, receive):
            prefix = b"applyl0 0 1 2 3 4"
            send(b"analyze 7\napplymany 2\n"+prefix+b"\n"+ b"x"*((1 << 20)-len(prefix)+1))
            self.assertEqual(receive()["id"], 0)
            self.assertEqual(receive(), {"values": [0, 7]})
            self.assertEqual(receive(), {"error": "worker block byte limit exceeded"})
            send(b"applyl0 0 1 2 100 100\napplyl0 0 1 2 9 4\n")
            self.assertEqual(receive(), {"values": [0, 13]})

    def test_explicit_metadata_extension_keeps_state_and_stop_quotas(self):
        higher = (1 << 20)+1
        horizon = format_decimal(1 << (higher-1))
        commands = ("analyze 7", f"evaluatel0 0 {horizon} 0 2 1 2")
        self.assertEqual(self.batch(commands)[1], {"error": "input integer bit limit exceeded"})
        self.assertEqual(self.batch(commands, "--max-bits", higher)[1],
                         {"values": [0, 3], "steps": 1, "first_zero": 1, "terminated": True})

    def test_small_numeric_limit_keeps_compact_horizon_and_stop(self):
        horizon = 1 << 96
        pid = encode((((0,), (), (1,)),))[0]
        replies = self.batch((
            f"analyze {pid}",
            f"evaluatel0 0 {horizon} 1 2 3 4",
            f"evaluatel0 0 {horizon} 0 2 3 4",
        ), "--max-bits", 64)
        self.assertEqual(replies[1], {"values": [0, 7], "steps": horizon,
                                      "first_zero": None, "terminated": False})
        self.assertEqual(replies[2], {"values": [0, 7], "steps": 1,
                                      "first_zero": 1, "terminated": True})

    def test_state_is_checked_before_queries_can_return_without_using_it(self):
        maximum = (1 << 32)-1
        oversized = 1 << 40
        replies = self.batch((
            "analyze 7",
            f"firstzeroknown 0 0 2 {maximum} 0",
            f"firstzeroknown 0 0 2 {oversized} 0",
            f"evaluatel0 0 1 1 2 {oversized} 0",
            f"applyl0 0 0 2 {oversized} 0",
            "firstzeroknown 0 0 2 3 4",
        ), "--max-bits", 32)
        self.assertEqual(replies[1], {"step": 1})
        for response in replies[2:5]:
            self.assertEqual(response, {"error": "input integer bit limit exceeded"})
        self.assertEqual(replies[5], {"step": 1})

    def test_mask_metadata_uses_response_byte_limit(self):
        prepared, trajectory, mask = self.batch(("matrix 2 1 0 0 1",
                                                  "trajectory 0 3",
                                                  "mask 0 3 1"), "--max-bits", 1)
        self.assertEqual(prepared["matrix"], [[1, 0], [0, 1]])
        self.assertEqual(prepared["support"], [1, 2])
        self.assertEqual(trajectory["states"], [3])
        self.assertEqual(trajectory["cycle"], [3])
        self.assertEqual(mask, {"mask": 3})

    def test_existing_sqlite_values_are_independent_of_request_limit(self):
        number, _ = encode((((0,), (), (1,)),))
        root = Path(__file__).resolve().parents[1] / "build"
        root.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=root, prefix="request-budget-") as tmp:
            original = Path(tmp) / "original.sqlite"
            copied = Path(tmp) / "copied.sqlite"
            pool = Pool()
            pool.from_matrix(((1 << 128,),))
            pool.analyze(number)
            pool.save(original)
            replies = self.batch((f'load "{original}"', "describe 0",
                                  f"analyze {number}",
                                  "evaluatel0 0 8 0 2 3 4",
                                  f'save "{copied}"'), "--max-bits", 64)
            self.assertTrue(replies[0].get("loaded"), replies[0])
            self.assertIn("limite numerico", replies[1]["error"])
            self.assertEqual(replies[2]["id"], 0)
            self.assertEqual(replies[3], {"values": [0, 7], "steps": 1,
                                          "first_zero": 1, "terminated": True})
            self.assertEqual(replies[4], {"saved": True})
            restored = Pool().load(copied)
            self.assertEqual(restored.from_matrix(((1 << 128,),)).apply((2,)), (1 << 129,))

    def test_sqlite_cross_reopen_after_budget_rejection(self):
        tree = (Call(((0,), (), ()), (((1,), (), (2,)),)),)
        number = encode(tree)[0]
        inputs = (3, 5, 7)
        state, steps, first, stopped = literal_hierarchy(decode(number), inputs, 8, 0)
        expected = {"values": list(state), "steps": steps,
                    "first_zero": first, "terminated": stopped}
        root = Path(__file__).resolve().parents[1] / "build"
        root.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=root, prefix="request-budget-") as tmp:
            path = Path(tmp) / "shared.sqlite"
            pool = Pool()
            pool.analyze(number).evaluate(inputs, 8, stop_variable=0)
            pool.save(path)
            with GmpEvaluator(self.executable, max_bits=64).session() as native:
                request = native._request
                process = native._process
                self.assertEqual(request(process, f'loadselectedlearned 1 {number} - - - - "{path}"', "load"),
                                 {"loaded": 1})
                identifier = request(process, f"analyze {number}", "analyze")["id"]
                matrix = request(process, "matrix 2 1 1 1 0", "matrix")["id"]
                with self.assertRaisesRegex(EvaluationError, "limite numerico"):
                    request(process, f"power {matrix} 735104831467", "power")
                self.assertEqual(request(process, f"evaluatel0 {identifier} 8 0 3 3 5 7", "STOP"),
                                 expected)
                self.assertEqual(request(process, f'save "{path}"', "save"), {"saved": True})
            result = Pool().load(path, programs=[number]).analyze(number).evaluate(
                inputs, 8, stop_variable=0)
            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                             (state, steps, first, stopped))
