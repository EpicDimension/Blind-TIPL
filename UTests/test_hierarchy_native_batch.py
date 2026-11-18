"""Adversarial peers for the reusable hierarchy-native test transport."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import test_hierarchy_clocks as clocks


_PEER = r"""
import json
from pathlib import Path
import sys
from time import sleep

steps = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
path = Path(sys.argv[2])
with path.open('a', encoding='utf-8') as log:
    for step in steps:
        line = sys.stdin.readline()
        if not line:
            break
        log.write(line)
        log.flush()
        expected = step.get('expect')
        if expected is not None and line.rstrip('\r\n') != expected:
            print('unexpected command ' + repr(line), file=sys.stderr, flush=True)
            sys.exit(31)
        if 'stderr' in step:
            sys.stderr.write(step['stderr'])
            sys.stderr.flush()
        if 'delay' in step:
            sleep(step['delay'])
        if 'exit' in step:
            sys.exit(step['exit'])
        if 'raw' in step:
            sys.stdout.write(step['raw'])
            sys.stdout.flush()
        elif 'reply' in step:
            print(json.dumps(step['reply']), flush=True)
        if 'exit_after' in step:
            sys.exit(step['exit_after'])
    for line in sys.stdin:
        log.write(line)
        log.flush()
        print('unexpected extra command ' + repr(line), file=sys.stderr, flush=True)
        sys.exit(32)
"""


class NativeHierarchyBatchTests(unittest.TestCase):
    def owner(self):
        owner = unittest.TestCase()
        self.addCleanup(owner.doCleanups)
        return owner

    @contextmanager
    def peers(self, scripts):
        directory = Path(clocks.HERE) / 'build'
        directory.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=directory, prefix='hierarchy-native-peer-') as folder:
            folder = Path(folder)
            scripts = iter(scripts)
            processes = []
            logs = []
            popen = subprocess.Popen

            def start(_command, **options):
                steps = next(scripts)
                log = folder / f'commands-{len(processes)}.txt'
                config = folder / f'config-{len(processes)}.json'
                config.write_text(json.dumps(steps), encoding='utf-8')
                process = popen(
                    [sys.executable, '-B', '-u', '-c', _PEER, str(config), str(log)],
                    **options,
                )
                processes.append(process)
                logs.append(log)
                return process

            with (patch.object(clocks, 'native_executable', return_value=Path(sys.executable)),
                  patch.object(clocks.subprocess, 'Popen', side_effect=start) as started):
                try:
                    yield processes, logs, started
                finally:
                    for process in processes:
                        if process.poll() is None:
                            process.kill()
                        process.wait(timeout=5)
                        for stream in (process.stdin, process.stdout, process.stderr):
                            if stream is not None and not stream.closed:
                                stream.close()

    def assert_commands(self, path, commands):
        self.assertEqual(path.read_text(encoding='utf-8').splitlines(), commands)

    def test_reuses_one_process_and_uses_every_returned_analysis_id(self):
        owner = self.owner()
        scripts = [[
            {'expect': 'analyze 11 - - - -', 'reply': {'id': 17}},
            {'expect': 'firstzerountil 17 40 1 2 3 4',
             'reply': {'status': 'UP_TO', 'steps': 40}},
            {'expect': 'analyze 23 - - - -', 'reply': {'id': 93}},
            {'expect': 'applyl0 93 41 2 5 6', 'reply': {'values': [0, 11]}},
            {'expect': 'evaluatel0 93 42 0 2 5 6',
             'reply': {'values': [0, 11], 'steps': 1, 'first_zero': 1, 'terminated': True}},
            {'expect': 'analyze 11 - - - -', 'reply': {'id': 17}},
            {'expect': 'applyl0 17 43 2 7 8', 'reply': {'values': [0, 15]}},
        ]]
        with self.peers(scripts) as (processes, logs, started):
            first = clocks.large_native(11, (3, 4), (99, 4), (clocks.Query(40, 4),), test=owner)
            self.assertEqual(first, [{'status': 'UP_TO', 'steps': 40}])
            second = clocks.large_native(23, (5, 6), (99, 4), (
                clocks.Query(41, None, (0, 11)), clocks.Query(42, 99, (0, 11)),
            ), test=owner)
            self.assertEqual(second[0], {'values': [0, 11]})
            self.assertEqual(second[1]['steps'], 1)
            last = clocks.large_native(11, (7, 8), (99, 4),
                                       (clocks.Query(43, None, (0, 15)),), test=owner)
            self.assertEqual(last, [{'values': [0, 15]}])
            started.assert_called_once()
            self.assertIsNone(processes[0].poll())
            self.assertTrue(owner.doCleanups())
            self.assertEqual(processes[0].poll(), 0)
            self.assert_commands(logs[0], [row['expect'] for row in scripts[0]])

    def test_standalone_calls_close_each_process(self):
        scripts = [
            [{'expect': 'analyze 11 - - - -', 'reply': {'id': 12}},
             {'expect': 'applyl0 12 2 2 3 4', 'reply': {'values': [0, 7]}}],
            [{'expect': 'analyze 23 - - - -', 'reply': {'id': 77}},
             {'expect': 'applyl0 77 3 2 3 4', 'reply': {'values': [0, 7]}}],
        ]
        with self.peers(scripts) as (processes, logs, started):
            for pid, horizon in ((11, 2), (23, 3)):
                self.assertEqual(clocks.large_native(pid, (3, 4), (0, 1),
                                 (clocks.Query(horizon, None, (0, 7)),)), [{'values': [0, 7]}])
            self.assertEqual(started.call_count, 2)
            self.assertEqual([process.poll() for process in processes], [0, 0])
            for log, script in zip(logs, scripts, strict=True):
                self.assert_commands(log, [row['expect'] for row in script])

    def test_malformed_reply_invalidates_the_process_without_replaying_queries(self):
        owner = self.owner()
        scripts = [
            [{'expect': 'analyze 101 - - - -', 'reply': {'id': 36}},
             {'expect': 'applyl0 36 5 2 3 4', 'reply': {'values': [0, 7]}},
             {'expect': 'firstzerountil 36 6 1 2 3 4',
              'raw': 'malformed\n', 'stderr': 'CURRENT-QUERY-DIAGNOSTIC\n'}],
            [{'expect': 'analyze 103 - - - -', 'reply': {'id': 91}},
             {'expect': 'applyl0 91 7 2 5 6', 'reply': {'values': [0, 11]}}],
        ]
        with self.peers(scripts) as (processes, logs, started):
            with self.assertRaises(AssertionError) as raised:
                clocks.large_native(101, (3, 4), (0, 1), (
                    clocks.Query(5, None, (0, 7)), clocks.Query(6, 1),
                    clocks.Query(999, None, (0, 7)),
                ), test=owner)
            self.assertIn('101', str(raised.exception))
            self.assertIn('query 1', str(raised.exception))
            self.assertIn('CURRENT-QUERY-DIAGNOSTIC', str(raised.exception))
            self.assertIsNotNone(processes[0].poll())
            self.assertEqual(clocks.large_native(103, (5, 6), (0, 1),
                             (clocks.Query(7, None, (0, 11)),), test=owner), [{'values': [0, 11]}])
            self.assertEqual(started.call_count, 2)
            self.assertTrue(owner.doCleanups())
            for log, script in zip(logs, scripts, strict=True):
                self.assert_commands(log, [row['expect'] for row in script])

    def test_crashed_peer_reports_the_current_pid_and_restarts_only_for_the_next_pid(self):
        owner = self.owner()
        scripts = [
            [{'expect': 'analyze 107 - - - -', 'reply': {'id': 28}},
             {'expect': 'applyl0 28 8 2 3 4', 'exit': 73, 'stderr': 'ENGINE-CRASH\n'}],
            [{'expect': 'analyze 109 - - - -', 'reply': {'id': 63}},
             {'expect': 'firstzerountil 63 9 0 2 3 4',
              'reply': {'status': 'FOUND', 'steps': 1}}],
        ]
        with self.peers(scripts) as (processes, logs, started):
            with self.assertRaises(AssertionError) as raised:
                clocks.large_native(107, (3, 4), (0, 1),
                                    (clocks.Query(8, None, (0, 7)),), test=owner)
            self.assertIn('107', str(raised.exception))
            self.assertIn('query 0', str(raised.exception))
            self.assertIn('ENGINE-CRASH', str(raised.exception))
            self.assertIsNotNone(processes[0].poll())
            self.assertEqual(clocks.large_native(109, (3, 4), (0, 1),
                             (clocks.Query(9, 0),), test=owner), [{'status': 'FOUND', 'steps': 1}])
            self.assertTrue(owner.doCleanups())
            self.assertEqual(started.call_count, 2)
            for log, script in zip(logs, scripts, strict=True):
                self.assert_commands(log, [row['expect'] for row in script])

    def test_partial_line_timeout_reaps_the_peer_and_the_next_pid_can_run(self):
        owner = self.owner()
        scripts = [
            [{'expect': 'analyze 2 - - - -', 'reply': {'id': 0}},
             {'expect': 'analyze 113 - - - -', 'reply': {'id': 84}},
             {'expect': 'applyl0 84 10 2 3 4', 'raw': '{"values":['},
             {'expect': None, 'delay': 30}],
            [{'expect': 'analyze 127 - - - -', 'reply': {'id': 2}},
             {'expect': 'applyl0 2 11 2 5 6', 'reply': {'values': [0, 11]}}],
        ]
        with self.peers(scripts) as (processes, logs, started):
            # Readiness uses the normal deadline so Python startup does not
            # consume the short interval that measures an incomplete reply.
            self.assertEqual(clocks.large_native(2, (3, 4), (0, 1), (), test=owner), [])
            with patch.object(clocks, '_NATIVE_TIMEOUT', 0.3):
                with self.assertRaises(AssertionError) as raised:
                    clocks.large_native(113, (3, 4), (0, 1),
                                        (clocks.Query(10, None, (0, 7)),), test=owner)
            self.assertIn('113', str(raised.exception))
            self.assertIn('query 0', str(raised.exception))
            self.assertIsNotNone(processes[0].poll())
            self.assertEqual(clocks.large_native(127, (5, 6), (0, 1),
                             (clocks.Query(11, None, (0, 11)),), test=owner), [{'values': [0, 11]}])
            self.assertTrue(owner.doCleanups())
            self.assertEqual(started.call_count, 2)
            self.assert_commands(logs[0], ['analyze 2 - - - -', 'analyze 113 - - - -',
                                          'applyl0 84 10 2 3 4'])
            self.assert_commands(logs[1], [row['expect'] for row in scripts[1]])

    def test_pid_deadline_covers_the_whole_query_group(self):
        owner = self.owner()
        script = [
            {'expect': 'analyze 2 - - - -', 'reply': {'id': 0}},
            {'expect': 'analyze 131 - - - -', 'reply': {'id': 5}},
            {'expect': 'applyl0 5 1 2 3 4', 'reply': {'values': [0, 7]}, 'delay': 0.15},
            {'expect': 'applyl0 5 2 2 3 4', 'reply': {'values': [0, 7]}, 'delay': 0.15},
            {'expect': 'applyl0 5 3 2 3 4', 'reply': {'values': [0, 7]}, 'delay': 0.15},
        ]
        with self.peers([script]) as (processes, logs, started):
            self.assertEqual(clocks.large_native(2, (3, 4), (0, 1), (), test=owner), [])
            with patch.object(clocks, '_NATIVE_TIMEOUT', 0.4):
                with self.assertRaises(AssertionError) as raised:
                    clocks.large_native(131, (3, 4), (0, 1),
                                        tuple(clocks.Query(n, None, (0, 7)) for n in (1, 2, 3)), test=owner)
            self.assertIn('131', str(raised.exception))
            self.assertIsNotNone(processes[0].poll())
            started.assert_called_once()
            self.assert_commands(logs[0], [row['expect'] for row in script])

    def test_non_object_query_response_retires_the_peer(self):
        owner = self.owner()
        script = [
            {'expect': 'analyze 137 - - - -', 'reply': {'id': 4}},
            {'expect': 'applyl0 4 12 2 3 4', 'reply': [0, 7]},
        ]
        with self.peers([script]) as (processes, logs, _started):
            with self.assertRaises(AssertionError) as raised:
                clocks.large_native(137, (3, 4), (0, 1),
                                    (clocks.Query(12, None, (0, 7)),), test=owner)
            self.assertIn('137', str(raised.exception))
            self.assertIn('query 0', str(raised.exception))
            self.assertIsNotNone(processes[0].poll())
            self.assert_commands(logs[0], [row['expect'] for row in script])

    def test_stderr_backpressure_does_not_block_a_query_and_diagnostics_reset_per_pid(self):
        owner = self.owner()
        scripts = [[
            {'expect': 'analyze 149 - - - -', 'reply': {'id': 11}},
            {'expect': 'applyl0 11 1 2 3 4', 'reply': {'values': [0, 7]},
             'stderr': 'PRIOR-PID-DIAGNOSTIC-' + 'x' * (256 << 10) + '\n'},
            {'expect': 'analyze 151 - - - -', 'reply': {'id': 81}},
            {'expect': 'applyl0 81 2 2 3 4', 'reply': {'error': 'CURRENT-ERROR'},
             'stderr': 'CURRENT-PID-DIAGNOSTIC\n'},
        ]]
        with self.peers(scripts) as (processes, logs, started):
            self.assertEqual(clocks.large_native(149, (3, 4), (0, 1),
                             (clocks.Query(1, None, (0, 7)),), test=owner), [{'values': [0, 7]}])
            with self.assertRaises(AssertionError) as raised:
                clocks.large_native(151, (3, 4), (0, 1),
                                    (clocks.Query(2, None, (0, 7)),), test=owner)
            diagnostic = str(raised.exception)
            self.assertIn('151', diagnostic)
            self.assertIn('CURRENT-ERROR', diagnostic)
            self.assertIn('CURRENT-PID-DIAGNOSTIC', diagnostic)
            self.assertNotIn('PRIOR-PID-DIAGNOSTIC', diagnostic)
            self.assertIsNotNone(processes[0].poll())
            started.assert_called_once()
            self.assert_commands(logs[0], [row['expect'] for row in scripts[0]])

    def test_cleanup_rejects_a_nonzero_exit_after_the_final_valid_reply(self):
        script = [
            {'expect': 'analyze 157 - - - -', 'reply': {'id': 9}},
            {'expect': 'applyl0 9 1 2 3 4', 'reply': {'values': [0, 7]},
             'stderr': 'EXIT-DIAGNOSTIC\n', 'exit_after': 74},
        ]
        with self.peers([script]) as (processes, logs, started):
            with self.assertRaises(AssertionError) as raised:
                clocks.large_native(157, (3, 4), (0, 1),
                                    (clocks.Query(1, None, (0, 7)),))
            self.assertIn('157', str(raised.exception))
            self.assertIn('74', str(raised.exception))
            self.assertIn('EXIT-DIAGNOSTIC', str(raised.exception))
            self.assertEqual(processes[0].poll(), 74)
            started.assert_called_once()
            self.assert_commands(logs[0], [row['expect'] for row in script])

    def test_standalone_cleanup_rejects_trailing_output(self):
        script = [
            {'expect': 'analyze 163 - - - -', 'reply': {'id': 13}},
            {'expect': 'applyl0 13 1 2 3 4', 'raw': '{"values":[0,7]}\nEXTRA\n'},
        ]
        with self.peers([script]) as (processes, logs, started):
            with self.assertRaises(AssertionError) as raised:
                clocks.large_native(163, (3, 4), (0, 1),
                                    (clocks.Query(1, None, (0, 7)),))
            self.assertIn('163', str(raised.exception))
            self.assertIn('EXTRA', str(raised.exception))
            self.assertEqual(processes[0].poll(), 0)
            started.assert_called_once()
            self.assert_commands(logs[0], [row['expect'] for row in script])

    def test_testcase_cleanup_records_a_late_protocol_failure(self):
        script = [
            {'expect': 'analyze 167 - - - -', 'reply': {'id': 21}},
            {'expect': 'applyl0 21 1 2 3 4', 'raw': '{"values":[0,7]}\nLATE-EXTRA\n'},
        ]

        class Calculation(unittest.TestCase):
            def runTest(case):
                clocks.large_native(167, (3, 4), (0, 1),
                                    (clocks.Query(1, None, (0, 7)),), test=case)

        with self.peers([script]) as (processes, logs, started):
            result = unittest.TestResult()
            Calculation().run(result)
            self.assertEqual(result.testsRun, 1)
            self.assertEqual(result.errors, [])
            self.assertEqual(len(result.failures), 1)
            diagnostic = result.failures[0][1]
            self.assertIn('167', diagnostic)
            self.assertIn('LATE-EXTRA', diagnostic)
            self.assertEqual(processes[0].poll(), 0)
            started.assert_called_once()
            self.assert_commands(logs[0], [row['expect'] for row in script])

    def test_each_pid_receives_a_fresh_deadline_with_the_same_process(self):
        owner = self.owner()
        script = [
            {'expect': 'analyze 2 - - - -', 'reply': {'id': 0}},
            {'expect': 'analyze 173 - - - -', 'reply': {'id': 14}},
            {'expect': 'applyl0 14 1 2 3 4', 'reply': {'values': [0, 7]}, 'delay': 0.17},
            {'expect': 'analyze 179 - - - -', 'reply': {'id': 16}},
            {'expect': 'applyl0 16 1 2 3 4', 'reply': {'values': [0, 7]}, 'delay': 0.17},
        ]
        with self.peers([script]) as (processes, logs, started):
            self.assertEqual(clocks.large_native(2, (3, 4), (0, 1), (), test=owner), [])
            with patch.object(clocks, '_NATIVE_TIMEOUT', 0.3):
                for pid in (173, 179):
                    self.assertEqual(clocks.large_native(pid, (3, 4), (0, 1),
                                     (clocks.Query(1, None, (0, 7)),), test=owner), [{'values': [0, 7]}])
            self.assertIsNone(processes[0].poll())
            self.assertTrue(owner.doCleanups())
            self.assertEqual(processes[0].poll(), 0)
            started.assert_called_once()
            self.assert_commands(logs[0], [row['expect'] for row in script])

    def test_invalid_analysis_id_never_submits_a_query(self):
        for identifier in (True, -1, '7', None):
            with self.subTest(identifier=identifier):
                owner = self.owner()
                script = [{'expect': 'analyze 139 - - - -', 'reply': {'id': identifier}}]
                with self.peers([script]) as (processes, logs, _started):
                    with self.assertRaises(AssertionError) as raised:
                        clocks.large_native(139, (3, 4), (0, 1),
                                            (clocks.Query(13, None, (0, 7)),), test=owner)
                    self.assertIn('139', str(raised.exception))
                    self.assertIsNotNone(processes[0].poll())
                    self.assert_commands(logs[0], ['analyze 139 - - - -'])


if __name__ == '__main__':
    unittest.main()
