"""Exercise lazy compiler projection across binary and legacy sessions."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import ExitStack
import os
from pathlib import Path
from struct import Struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from compiler import compile_program
from compiler.backends import EvaluationError, GmpEvaluator, WorkerExited, WorkerMemoryError
from d0 import Pool
from native_test_paths import BUILD
from test_compiler_batch_client import peer
from test_compiler_batch_native import magnitudes
from test_compiler_differential import literal_pass
from test_compiler_wire import compact_state, frame, read_json
from test_request_budget import require_native


PROJECT = Struct('<BQII')
INDEX = Struct('<I')


def selection(identifier, width, indices, operand_bytes, *, count=None):
    return (PROJECT.pack(ord('P'), identifier, width, len(indices) if count is None else count)
            + b''.join(INDEX.pack(at) for at in indices) + operand_bytes)


def sum_program(size, outputs='total'):
    params = [f'v{i}' for i in range(size)]
    instructions = ' '.join(f'({name}||total,temp) (temp||{name})' for name in params)
    source = f'program $sum({",".join(params)}) {{ 0=[{outputs}] {instructions} }}'
    return compile_program(source)


class CompilerProjectionClient(unittest.TestCase):
    def test_compact_state_does_not_negotiate_projection(self):
        program = sum_program(6)
        values = program.initial_values((1,)*6)
        result = literal_pass(program.tree, values)
        script = f'''
assert read() == b'Tanalyze {program.pid}'
send(b'J{{"id":3,"width":{program.width}}}')
assert read() == compact(3, *{values!r})
send(compact(*{result!r}))
assert not source.read()
'''
        with peer(script) as (engine, _):
            self.assertEqual(program.evaluate(engine, (1,)*6), (6,))

    def test_old_framed_peer_rejects_capability_and_keeps_full_fallback(self):
        program = sum_program(7, 'total,v0,total')
        args = (1 << 4095,)*7
        initial = program.initial_values(args)
        literal = literal_pass(program.tree, initial)
        text = ' '.join(map(str, initial))
        values = ','.join(map(str, literal))
        script = f'''
assert read() == b'Tanalyze {program.pid}'
send(b'J{{"id":3,"width":{program.width}}}')
assert read() == b'Tcompilerproject 1'
send(b'J{{"error":"unknown operation"}}')
assert read() == b'Tcompilerbatch 1'
send(b'J{{"error":"unknown operation"}}')
for i in range(2):
    assert read() == b'Tapplyl0 3 1 {program.width} {text}'
    send(b'J{{"values":[{values}]}}')
assert not source.read()
'''
        with peer(script) as (engine, _):
            for _ in range(2):
                self.assertEqual(program.evaluate(engine, args), (sum(args), args[0], sum(args)))
            self.assertIs(engine._projection_supported, False)

    def test_wide_relaxed_limits_use_the_previous_text_path(self):
        program = sum_program(7)
        args = (1 << 4095,)*7
        initial = program.initial_values(args)
        literal = literal_pass(program.tree, initial)
        text = ' '.join(map(str, initial))
        values = ','.join(map(str, literal))
        script = f'''
assert read() == b'Tanalyze {program.pid}'
send(b'J{{"id":3,"width":{program.width}}}')
assert read() == b'Tapplyl0 3 1 {program.width} {text}'
send(b'J{{"values":[{values}]}}')
assert not source.read()
'''
        for limit in (None, (1 << 20)+1):
            with self.subTest(limit=limit), peer(script, unbounded=limit is None) as (engine, _):
                engine.max_bits = limit
                self.assertEqual(program.evaluate(engine, args), (sum(args),))
                self.assertIsNone(engine._projection_supported)

    def test_lost_projected_response_is_not_replayed(self):
        program = sum_program(6)
        args = (1 << 4095,)*6
        script = f'''
assert read() == b'Tanalyze {program.pid}'
send(b'J{{"id":3,"width":{program.width}}}')
assert read() == b'Tcompilerproject 1'
send(b'J{{"compilerproject":1}}')
packet = read()
tag, handle, width, count, at = struct.unpack_from('<cQIII',packet)
assert (tag, handle, width, count, at) == (b'P', 3, {program.width}, 1, {program.outputs[0]})
assert packet[21:22] == b'L'
assert take_magnitudes(packet[22:], width) == {program.initial_values(args)!r}
output.write(b'\\x15\\x00\\x00\\x00W')
output.flush()
'''
        with peer(script) as (engine, started):
            with self.assertRaises(WorkerExited):
                program.evaluate(engine, args)
            self.assertIsNone(engine._process)
        started.assert_called_once()


class CompilerProjectionNative(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = require_native()

    @staticmethod
    def control(engine, text):
        return engine._request(engine._process, text, text.split()[0])

    @staticmethod
    def apply(engine, identifier, values, outputs, **options):
        if any(value.bit_length() > 64 for value in values):
            operands = b'L'+magnitudes(*values)
        else:
            operands = b'U'+compact_state(*values)
        packet = frame(selection(identifier, len(values), outputs, operands, **options))
        engine._send_bytes(engine._process, packet, 'projection test')
        return engine._read_frame(engine._process, 'projection test')

    def test_program_with_large_inputs_uses_projection_and_keeps_full_api(self):
        program = sum_program(30, 'total,v0,total')
        args = tuple((1 << 4095)+at for at in range(30))
        values = program.initial_values(args)
        complete = literal_pass(program.tree, values)
        with GmpEvaluator(self.executable).session() as engine:
            self.assertIsNone(engine._projection_supported)
            self.assertEqual(program.evaluate(engine, args), (sum(args), args[0], sum(args)))
            self.assertIs(engine._projection_supported, True)
            self.assertEqual(engine.apply(program.pid, values), complete)
            self.assertEqual(list(engine.apply_many(((program.pid, values),)*2)), [complete]*2)

    def test_wire_order_repetition_empty_and_width_validation(self):
        with GmpEvaluator(self.executable).session() as engine:
            self.assertEqual(self.control(engine, 'compilerproject 1'), {'compilerproject': 1})
            identifier = engine._prepare(7, 2)
            value = 1 << 129
            self.assertEqual(self.apply(engine, identifier, (value, 17), (1, 0, 1)),
                             b'W'+magnitudes(value+17, 0, value+17))
            self.assertEqual(self.apply(engine, identifier, (value, 17), ()), b'U')
            for outputs, options in (((2,), {}), ((0,), {'count': 1 << 18 | 1})):
                self.assertIn('error', read_json(self.apply(engine, identifier, (3, 4), outputs, **options)))
            self.assertEqual(self.apply(engine, identifier, (3, 4), (1,)), b'U'+compact_state(7))

    def test_quota_of_hidden_state_and_whole_binary_response(self):
        with GmpEvaluator(self.executable, max_bits=3).session() as engine:
            self.control(engine, 'compilerproject 1')
            identifier = engine._prepare(7, 2)
            self.assertIn('error', read_json(self.apply(engine, identifier, (7, 7), ())))
            self.assertEqual(self.apply(engine, identifier, (2, 3), ()), b'U')

        class LimitedReply(GmpEvaluator):
            def _command_line(self):
                command = super()._command_line()
                return command[:-1]+['--max-response-bytes', '1024', command[-1]]

        with LimitedReply(self.executable).session() as engine:
            self.control(engine, 'compilerproject 1')
            identifier = engine._prepare(7, 2)
            error = read_json(self.apply(engine, identifier, (1 << 16384, 0), (0,)))
            self.assertEqual(error, {'error': 'response byte limit exceeded'})
            self.assertEqual(self.apply(engine, identifier, (3, 4), (1,)), b'U'+compact_state(7))

    def test_aggregate_quota_counts_hidden_values_and_zero_coordinates(self):
        program = compile_program('''program $duplicate(v0) {
            0=[v8] (v0||v1,v2) (v3) (v4) (v5) (v6) (v7) (v8)
        }''')
        with GmpEvaluator(self.executable).session() as engine:
            with self.assertRaisesRegex(EvaluationError, 'resultado supera el presupuesto'):
                engine.apply(program.pid, program.initial_values((1 << 600000,)))
            with self.assertRaisesRegex(EvaluationError, 'resultado supera el presupuesto'):
                program.evaluate(engine, (1 << 600000,))
            self.assertIs(engine._projection_supported, True)
            # The two duplicated magnitudes plus seven zero coordinates
            # fit exactly on the lower side of this boundary.
            good, bad = 1 << 524283, 1 << 524284
            self.assertEqual(program.evaluate(engine, (good,)), (0,))
            with self.assertRaisesRegex(EvaluationError, 'resultado supera el presupuesto'):
                program.evaluate(engine, (bad,))

    def test_raw_projection_keeps_a_64_bit_whole_state_quota(self):
        program = compile_program('''program $duplicate(v0) {
            0=[v8] (v0||v1,v2) (v3) (v4) (v5) (v6) (v7) (v8)
        }''')
        values = program.initial_values((1 << 600000,))
        with GmpEvaluator(self.executable, max_bits=1 << 32).session() as engine:
            self.control(engine, 'compilerproject 1')
            identifier = engine._prepare(program.pid, program.width)
            response = self.apply(engine, identifier, values, program.outputs)
            self.assertEqual(response, b'U' + compact_state(0))

    def test_partial_oom_exact_stop_and_crossed_sqlite(self):
        BUILD.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=BUILD, prefix='compiler-project-') as tmp, ExitStack() as stack:
            source = Path(tmp)/'Python.sqlite'
            target = Path(tmp)/'GMP.sqlite'
            pool = Pool()
            expected = pool.analyze(7).evaluate((3, 4), 1 << 96, stop_variable=0)
            pool.save(source)
            with patch.dict(os.environ, PID_TEST_WORKER_REQUEST='applyl0 0 1 2 9 1',
                            PID_TEST_WORKER_BOUNDARY='partial_response'):
                engine = stack.enter_context(GmpEvaluator(self.executable).session())
            self.control(engine, 'compilerproject 1')
            self.assertEqual(self.control(engine, f'loadselectedlearned 1 7 - - - - "{source}"'), {'loaded': 1})
            identifier = engine._prepare(7, 2)
            self.assertEqual(self.apply(engine, identifier, (3, 4), (1,)), b'U'+compact_state(7))
            failure = self.apply(engine, identifier, (9, 1), (1,))
            self.assertEqual(failure[:1], b'J')
            with self.assertRaises(WorkerMemoryError):
                engine._decode_reply(failure[1:], 'projection test')
            self.assertEqual(self.apply(engine, identifier, (5, 6), (1,)), b'U'+compact_state(11))
            stopped = self.control(engine, f'evaluatel0 {identifier} {1 << 96} 0 2 3 4')
            self.assertEqual(stopped, {'values': [0, 7], 'steps': 1, 'first_zero': 1, 'terminated': True})
            self.assertEqual(self.control(engine, 'stats')['successor_computations'], 0)
            self.assertEqual(self.control(engine, f'save "{target}"'), {'saved': True})
            reloaded = Pool().load(target, programs=[7]).analyze(7)
            self.assertEqual(reloaded.evaluate((3, 4), 1 << 96, stop_variable=0), expected)


if __name__ == '__main__':
    unittest.main()
