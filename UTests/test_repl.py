"""Public interactive console contract for Python and the GMP executable."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import ExitStack, closing, nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from d0 import Pool
from native_test_paths import native_executable
from pid import Limits, decode, encode
from test_hierarchy import NESTED_GUARD, fixture, literal_hierarchy


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE/'build'
MOVE = 7
ROTATE_ROWS = (((0,), (), (1,)), ((2,), (), (0,)), ((1,), (), (2,)))
ROTATE = encode(ROTATE_ROWS*11)[0]
PROMPT = re.compile(r'([0-9]+)> ')
METRIC = re.compile(r'[0-9]+\.[0-9]{4} KB, [0-9]+\.[0-9]{4} ms')
ZERO_METRIC = '0.0000 KB, 0.0000 ms'


def python_command():
    return [sys.executable, '-B', '-m', 'console']


def native_command(name='console', variable='D0_CONSOLE_EXE'):
    path = native_executable(name, variable=variable, require_override=True,
                             legacy_variable='D0_REPL_EXE' if name == 'console' else None)
    if not path.is_file():
        override = f' or set {variable}' if variable else ''
        raise unittest.SkipTest(f'compile the GMP {name} executable{override}')
    return [str(path)]


def run_console(command, source='', folder=HERE, db=None, batch=None):
    args = command + ([] if db is None else ['--db', str(db)])
    if batch is not None:
        args.extend(('--batch', str(batch)))
    environ = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, (str(HERE), os.environ.get('PYTHONPATH')))),
                   PYTHONIOENCODING='utf-8')
    return subprocess.run(args, input=source, capture_output=True, cwd=folder, env=environ,
                          text=True, encoding='utf-8', timeout=30)


def interrupt_batch(process):
    if os.name != 'nt':
        os.killpg(process.pid, signal.SIGINT)
        return
    command = '''
import ctypes
from ctypes import wintypes
import sys
from time import sleep

k = ctypes.WinDLL('kernel32', use_last_error=True)
k.FreeConsole()
if not k.AttachConsole(int(sys.argv[1])):
    raise ctypes.WinError(ctypes.get_last_error())

@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
def ignore_break(event):
    return event == 1

if not k.SetConsoleCtrlHandler(ignore_break, True):
    raise ctypes.WinError(ctypes.get_last_error())
if not k.GenerateConsoleCtrlEvent(1, 0):
    raise ctypes.WinError(ctypes.get_last_error())
sleep(.1)
'''
    result = subprocess.run((sys.executable, '-B', '-c', command, str(process.pid)),
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
                            capture_output=True, encoding='utf-8')
    if result.returncode:
        raise RuntimeError(f'Windows control event helper exited {result.returncode}\n{result.stderr}')


def transcript(output):
    fields = PROMPT.split(output)
    if fields[0].strip():
        raise AssertionError(f'unexpected output before first prompt: {fields[0]!r}')
    return [(int(width), content.strip().splitlines())
            for width, content in zip(fields[1::2], fields[2::2])]


class Terminal:
    def __init__(self, command):
        import pty
        import selectors
        import termios

        self.master, slave = pty.openpty()
        try:
            self.initial = termios.tcgetattr(slave)
            self.child = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave, cwd=HERE)
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        self.reader = selectors.DefaultSelector()
        self.reader.register(self.master, selectors.EVENT_READ)
        self.pending = b''

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.child.poll() is None:
            self.child.kill()
        self.child.wait(timeout=5)
        self.reader.close()
        if self.master is not None:
            os.close(self.master)

    def hangup(self):
        self.reader.unregister(self.master)
        os.close(self.master)
        self.master = None

    def expect(self, token):
        deadline = monotonic()+5
        while token not in self.pending:
            remaining = deadline-monotonic()
            if remaining <= 0 or not self.reader.select(remaining):
                raise AssertionError(f'terminal did not emit {token!r}: {self.pending[-4000:]!r}')
            try:
                data = os.read(self.master, 4096)
            except OSError as error:
                raise AssertionError(f'terminal closed before {token!r}: {self.pending[-4000:]!r}') from error
            if not data:
                raise AssertionError(f'terminal closed before {token!r}: {self.pending[-4000:]!r}')
            self.pending += data
        self.pending = self.pending[self.pending.index(token)+len(token):]

    def enter(self, line, token=None):
        os.write(self.master, line+b'\n')
        if token is not None:
            self.expect(token)


@unittest.skipUnless(hasattr(os, 'openpty'), 'requires an accessible POSIX pseudo-terminal')
class PosixTerminalTests(unittest.TestCase):
    @staticmethod
    def driver():
        return native_command('test_console_terminal_native', None)

    def test_open_oversized_frame_is_rejected_before_delimiter(self):
        from selectors import DefaultSelector, EVENT_READ

        with subprocess.Popen([*self.driver(), '--frames'], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as process, DefaultSelector() as ready:
            try:
                process.stdin.write(b'x'*9)
                process.stdin.flush()
                ready.register(process.stdout, EVENT_READ)
                self.assertTrue(ready.select(timeout=5))
                self.assertEqual(process.stdout.readline(), b'rejected\n')
                remaining, _ = process.communicate(b' discarded\nnext\n', timeout=5)
                self.assertEqual((process.returncode, remaining), (0, b'next\n'))
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(5)

    def test_interrupted_read_and_escape(self):
        import termios

        with Terminal(self.driver()) as terminal:
            terminal.expect(b'test> ')
            sleep(0.05)
            os.kill(terminal.child.pid, signal.SIGWINCH)
            terminal.expect(b'!')
            # Interruption while an escape is incomplete must leave the overall wait bounded.
            os.write(terminal.master, b'\x1b[')
            os.kill(terminal.child.pid, signal.SIGWINCH)
            terminal.expect(b'!')
            sleep(0.06)
            terminal.enter(b'\x1b[A', b'line=history, delivered=1')
            self.assertEqual(terminal.child.wait(timeout=5), 0)
            self.assertEqual(termios.tcgetattr(terminal.master), terminal.initial)

    def test_hangup_ends_input(self):
        for command, prompt in ((self.driver(), b'test> '), (python_command(), b'0> ')):
            with self.subTest(command=command), Terminal(command) as terminal:
                terminal.expect(prompt)
                terminal.hangup()
                self.assertEqual(terminal.child.wait(timeout=5), 0)

    def test_termination_restores_terminal(self):
        import termios

        wrapper = (
            'import os, resource, signal, sys; '
            'resource.setrlimit(resource.RLIMIT_CORE, (0, 0)); '
            'signum = int(sys.argv[1]); '
            'signal.signal(signum, signal.SIG_DFL); '
            'signal.pthread_sigmask(signal.SIG_UNBLOCK, (signum,)); '
            'os.execv(sys.argv[2], sys.argv[2:])'
        )
        termination = (signal.SIGHUP, signal.SIGQUIT, signal.SIGTERM)
        for shell, signals in ((native_command(), (*termination, signal.SIGINT)),
                               (python_command(), termination)):
            for sig in signals:
                # Exercise the console with a default, unblocked signal.
                command = [sys.executable, '-c', wrapper, str(int(sig)), *shell]
                with self.subTest(command=shell, signal=sig), Terminal(command) as terminal:
                    terminal.expect(b'0> ')
                    self.assertFalse(termios.tcgetattr(terminal.master)[3] & termios.ICANON)
                    os.kill(terminal.child.pid, sig)
                    self.assertEqual(terminal.child.wait(timeout=5), -sig)
                    self.assertEqual(termios.tcgetattr(terminal.master), terminal.initial)

    def test_ignored_signal_stays_ignored(self):
        wrapper = (
            'import os, signal, sys; '
            'signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            'signal.signal(signal.SIGINT, signal.SIG_IGN); '
            'os.execv(sys.argv[1], sys.argv[1:])'
        )
        python_probe = '''
import console
import signal

edit = console._Terminal._edit
def check(*args):
    assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
    return edit(*args)

console._Terminal._edit = staticmethod(check)
raise SystemExit(console.main())
'''
        for shell in (native_command(), [sys.executable, '-B', '-c', python_probe]):
            command = [sys.executable, '-c', wrapper, *shell]
            with self.subTest(shell=shell), Terminal(command) as terminal:
                terminal.expect(b'0> ')
                os.kill(terminal.child.pid, signal.SIGTERM)
                os.kill(terminal.child.pid, signal.SIGINT)
                terminal.enter(b'7', b'2> ')
                terminal.enter(b'3 4', b'0 7\r\n')
                terminal.enter(b'0', b'0> ')
                terminal.enter(b'0')
                self.assertEqual(terminal.child.wait(timeout=5), 0)


class ConsoleContract:
    def test_interrupted_batch_keeps_only_confirmed_rows_and_reopens_sqlite(self):
        BUILD.mkdir(exist_ok=True)
        if os.name == 'nt':
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            platform = dict(creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup)
        else:
            platform = dict(start_new_session=True)
        for stalled in ('5 0', '(5-5) 0'):
            with self.subTest(stalled=stalled), tempfile.TemporaryDirectory(dir=BUILD) as directory, ExitStack() as stack:
                folder = Path(directory)
                script, database = folder/'script.txt', folder/'cache.sqlite'
                script.write_text(f'7\n3 4\n{stalled}\n9 0\n0\n7\n42 1\n0\n', encoding='utf-8')
                lock = None
                if stalled == '5 0':
                    Pool().save(database)
                    lock = stack.enter_context(closing(sqlite3.connect(database)))
                    lock.execute('BEGIN IMMEDIATE')
                env = dict(os.environ, PID_TEST_WORKER_REQUEST=stalled,
                           PID_TEST_WORKER_BOUNDARY='await_interrupt', PYTHONIOENCODING='utf-8')
                with subprocess.Popen([*self.command, '--batch', str(script), '--db', str(database)],
                                      cwd=HERE, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, encoding='utf-8', **platform) as process:
                    transcript_lines = []
                    seen = Event()

                    def read():
                        for line in process.stdout:
                            transcript_lines.append(line.removesuffix('\n'))
                            if line == '0 7\n':
                                seen.set()

                    reader = Thread(target=read, daemon=True)
                    reader.start()
                    try:
                        self.assertTrue(seen.wait(15), transcript_lines)
                        sleep(.1)
                        self.assertIsNone(process.poll())
                        if lock is not None:
                            lock.rollback()
                        interrupt_batch(process)
                        self.assertEqual(process.wait(10), 130)
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.wait(10)
                        reader.join(5)
                    self.assertFalse(reader.is_alive())
                    self.assertEqual(process.stderr.read(), '')
                self.assertEqual([line for line in transcript_lines if not METRIC.fullmatch(line)],
                                 ['0> 7', '2> 3 4', '0 7'])
                restored = Pool().load(database, programs=[MOVE]).analyze(MOVE)
                self.assertIn(3, restored.parts[0].word.prepared.support.nodes)
                self.assertNotIn(1, restored.parts[0].word.prepared.support.nodes)
                state = restored.evaluate((3, 4), 8, stop_variable=0)
                self.assertEqual((state.values, state.steps, state.first_zero), ((0, 7), 1, 1))

    def assert_console(self, source, *, db=None, folder=HERE, command=None):
        result = run_console(self.command if command is None else command, source, folder, db)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return transcript(result.stdout)

    def assert_event(self, event, prompt, rows=(), *, metric=False, zero=False):
        width, lines = event
        self.assertEqual(width, prompt)
        if metric:
            self.assertTrue(lines, event)
            value = lines[-1]
            lines = lines[:-1]
            self.assertRegex(value, rf'^{METRIC.pattern}$')
            if zero:
                self.assertEqual(value, ZERO_METRIC)
        self.assertEqual(lines, list(rows))

    def test_prompts_invalid_zero_padding_and_return(self):
        events = self.assert_console('\n'.join((
            'bad pid', '-7', str(MOVE), '0 0', '000', 'bad state', '1 2 3',
            '(0)', '2 3', '4', '(0) 7', '0', '0', '')))
        self.assertEqual(len(events), 13, events)
        for event in events[:2]:
            self.assert_event(event, 0)
        self.assert_event(events[2], 0, metric=True)
        for event in events[3:8]:
            self.assert_event(event, 2)
        self.assert_event(events[8], 2, ('0 5',), metric=True)
        self.assert_event(events[9], 2, ('0 4',), metric=True)
        self.assert_event(events[10], 2, ('(0) 7',), metric=True)
        self.assert_event(events[11], 2, metric=True, zero=True)
        self.assert_event(events[12], 0)

    def test_inclusive_range_highlights_and_skips_all_zero_sample(self):
        events = self.assert_console('\n'.join((
            str(MOVE), '3-1', '1-2 3-4', '(2-3', '0 (0-0)', '(0-2) 3',
            '0 (0-2)', '1-1 (2)', '', '', '')))
        self.assertEqual(len(events), 10, events)
        self.assert_event(events[0], 0, metric=True)
        for event in events[1:5]:
            self.assert_event(event, 2)
        self.assert_event(events[5], 2, ('(0) 3', '(0) 4', '(0) 5'), metric=True)
        self.assert_event(events[6], 2, ('0 (1)', '0 (2)'), metric=True)
        self.assert_event(events[7], 2, ('0 (3)',), metric=True)
        self.assert_event(events[8], 2, metric=True, zero=True)
        self.assert_event(events[9], 0)

    def test_literal_single_pass_without_external_stop_and_arbitrary_precision(self):
        huge = (1 << 160)+17
        entry = (huge, 0, 9)
        state, _, _, _ = literal_hierarchy(decode(ROTATE), entry, 1)
        second, _, _, _ = literal_hierarchy(decode(ROTATE), entry, 2)
        self.assertNotEqual(state, entry)
        self.assertNotEqual(state, second)
        events = self.assert_console(f'{ROTATE}\n{huge} 0 9\n\n\n')
        self.assertEqual(len(events), 4, events)
        self.assert_event(events[0], 0, metric=True)
        self.assert_event(events[1], 3, (' '.join(map(str, state)),), metric=True)
        self.assert_event(events[2], 3, metric=True, zero=True)
        self.assert_event(events[3], 0)
        long_decimal = '1'+'0'*4500
        events = self.assert_console(f'{MOVE}\n{long_decimal}\n0\n0\n')
        self.assert_event(events[1], 2, (f'0 {long_decimal}',), metric=True)

        pid, body, entry, _ = fixture(NESTED_GUARD, (4, 2, 1, 3, 1, 0))
        state, _, _, _ = literal_hierarchy(body, entry, 1)
        source = ' '.join(map(str, entry))
        events = self.assert_console(f'{pid}\n{source}\n0\n0\n')
        self.assert_event(events[1], len(entry), (' '.join(map(str, state)),), metric=True)

    def test_eof_at_root_and_no_database_by_default(self):
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            folder = Path(directory)
            self.assertEqual(self.assert_console('', folder=folder), [(0, [])])
            self.assertEqual(self.assert_console('\n', folder=folder), [(0, [])])
            events = self.assert_console(f'{MOVE}\n3 4\n', folder=folder)
            self.assert_event(events[0], 0, metric=True)
            self.assert_event(events[1], 2, ('0 7',), metric=True)
            self.assertEqual(list(folder.iterdir()), [])

    def test_oversized_line_cannot_exit_or_restart_console(self):
        limit = 4 << 20
        padding = ' '*limit
        pipe_input = f'0{padding}\n{padding[:-1]}{MOVE}\n0{padding}\n3 4\n0\n0\n'
        del padding
        events = self.assert_console(pipe_input)
        del pipe_input
        self.assertEqual(len(events), 4)
        self.assert_event(events[0], 0, metric=True)
        self.assert_event(events[1], 2, ('0 7',), metric=True)
        self.assert_event(events[2], 2, metric=True, zero=True)
        self.assert_event(events[3], 0)

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            folder = Path(directory)
            batch = folder/'entries.txt'
            padding = ' '*limit
            with batch.open('w', encoding='utf-8-sig', newline='') as source:
                source.writelines(('0', padding, f'\r\n{MOVE}\r\n2 3\r\n0', padding, '\r\n',
                                   'é'*(limit//2+1), '\n3 4\r\n0', padding))
            del padding
            result = run_console(self.command, folder=folder, batch=batch.name)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            lines = ['<metric>' if METRIC.fullmatch(line) and line != ZERO_METRIC else line
                     for line in result.stdout.splitlines()]
            self.assertEqual(lines, [
                '0> 7', '<metric>', '2> 2 3', '0 5', '<metric>', '2> 3 4', '0 7', '<metric>',
                '2> ', ZERO_METRIC, '0> ',
            ])

    def test_quantities_over_bit_limit_are_ignored_and_zero_padding_is_valid(self):
        excessive = '1'+'0'*350000
        padded = '0'*350000+'5'
        events = self.assert_console(f'{MOVE}\n{excessive}\n1-{excessive}\n({padded}) 2\n0\n0\n')
        self.assertEqual(len(events), 6)
        self.assert_event(events[0], 0, metric=True)
        self.assert_event(events[1], 2)
        self.assert_event(events[2], 2)
        self.assert_event(events[3], 2, ('(0) 7',), metric=True)
        self.assert_event(events[4], 2, metric=True, zero=True)
        self.assert_event(events[5], 0)

    def test_state_quantity_exact_bit_boundary(self):
        from compiler.decimal_io import format_decimal
        from d0_small_power import CONSOLE_BITS

        maximal = 1 << CONSOLE_BITS
        below, above = format_decimal(maximal-1), format_decimal(maximal)
        self.assertEqual(len(above), len(below))
        # PID 1 consumes the entire input. Output size cannot affect this test.
        events = self.assert_console(f'1\n{below}\n{above}\n0\n0\n')
        self.assertEqual(len(events), 5)
        self.assert_event(events[0], 0, metric=True)
        self.assert_event(events[1], 1, ('0',), metric=True)
        self.assert_event(events[2], 1)
        self.assert_event(events[3], 1, metric=True, zero=True)
        self.assert_event(events[4], 0)

    def test_eof_persists_the_active_pid_without_explicit_return(self):
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            path = Path(directory)/'active.sqlite'
            events = self.assert_console(f'{MOVE}\n3 4\n', db=path)
            self.assert_event(events[1], 2, ('0 7',), metric=True)
            restored = Pool().load(path)
            self.assertEqual(set(restored._analyses), {(MOVE, Limits())})
            self.assertGreater(restored.stats()['prepared'], 0)

    def test_batch_echoes_input_and_restarts_once_per_group(self):
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            folder = Path(directory)
            batch = folder/'entries with spaces.txt'
            source = ('\r\n0\r\nPID inválido\r\n0\r\n 0007 \t\r\ninvalid\r\n0 0\r\n'
                      ' (2-3) 4 \r\n\r\n0\r\n\r\n 0 \t\r\n7\r\n3 4')
            batch.write_bytes(source.encode('utf-8-sig'))
            result = run_console(self.command, 'this must not be read from stdin\n', folder=folder, batch=batch.name)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, '')
            lines = [('<metric>' if METRIC.fullmatch(line) and line != ZERO_METRIC else line)
                     for line in result.stdout.splitlines()]
            restart = f'> {self.console_name}'
            self.assertEqual(lines, [
                '0> ', restart, '0> 0', '0> PID inválido', '0> 0',
                '0>  0007 \t', '<metric>', '2> invalid', '2> 0 0',
                '2>  (2-3) 4 ', '(0) 6', '(0) 7', '<metric>',
                '2> ', ZERO_METRIC, '0> 0', restart, '0> ', '0>  0 \t',
                '0> 7', '<metric>', '2> 3 4', '0 7', '<metric>', '2> ', ZERO_METRIC, '0> ',
            ])
            self.assertEqual(list(folder.iterdir()), [batch])

            batch.write_bytes(b'')
            result = run_console(self.command, '7\n3 4\n', folder=folder, batch=batch.name)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '0> \n', ''))

            batch.write_bytes(b'7\n0\n')
            result = run_console(self.command, folder=folder, batch=batch.name)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            lines = result.stdout.splitlines()
            self.assertEqual(lines[:1]+lines[2:], ['0> 7', '2> 0', ZERO_METRIC, '0> '])
            self.assertRegex(lines[1], rf'^{METRIC.pattern}$')

    def test_batch_benchmarks_cold_resident_and_sqlite_reload(self):
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            folder = Path(directory)
            batch, db = folder/'script.txt', folder/'relative cache.sqlite'
            batch.write_bytes(b'7\n3 4\n\n7\n3 4\n\n0\n\n0\n7\n5 0')
            command = [*self.command, '--batch', batch.name, '--db', db.name]
            result = run_console(command, folder=folder)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, '')
            lines = result.stdout.splitlines()
            restart = f'> {self.console_name} --db "{db.name}"'
            self.assertEqual([line for line in lines if not METRIC.fullmatch(line)], [
                '0> 7', '2> 3 4', '0 7', '2> ', '0> 7', '2> 3 4', '0 7', '2> ',
                '0> 0', restart, '0> ', '0> 0', '0> 7', '2> 5 0', '0 5', '2> ', '0> ',
            ])
            metrics = [float(line.split()[0]) for line in lines if METRIC.fullmatch(line)]
            self.assertEqual(len(metrics), 9, lines)
            self.assertGreater(metrics[0], metrics[3], lines)
            self.assertGreater(metrics[6], metrics[3], lines)
            self.assertGreater(metrics[2], 0, lines)
            self.assertGreater(metrics[8], 0, lines)
            restored = Pool().load(db)
            self.assertEqual(set(restored._analyses), {(MOVE, Limits())})
            support = restored.analyze(MOVE).parts[0].word.prepared.support
            self.assertTrue({1, 3} <= support.nodes.keys(), support.nodes.keys())

    def test_batch_transcript_crosses_output_flush_boundaries(self):
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            folder = Path(directory)
            batch = folder/'entries.txt'
            batch.write_text('7\n'+'ignorado\n'*34+'(1-65) 2\n\n0\n7\n2 3', encoding='utf-8')
            result = run_console(self.command, folder=folder, batch=batch.name)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            lines = [('metric' if METRIC.fullmatch(line) and line != ZERO_METRIC else line)
                     for line in result.stdout.splitlines()]
            self.assertEqual(lines, ['0> 7', 'metric', *(['2> ignorado']*34), '2> (1-65) 2',
                                     *(f'(0) {i+2}' for i in range(1, 66)), 'metric', '2> ', ZERO_METRIC,
                                     '0> 0', f'> {self.console_name}', '0> 7', 'metric', '2> 2 3',
                                     '0 5', 'metric', '2> ', ZERO_METRIC, '0> '])

    def test_batch_failed_eof_save_does_not_echo_root_exit(self):
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            folder = Path(directory)
            batch = folder/'script.txt'
            batch.write_bytes(b'7\n3 4')
            result = run_console(self.command, folder=folder, batch=batch.name,
                                 db=Path('missing')/'cache.sqlite')
            self.assertEqual(result.returncode, 1)
            self.assertIn('SQLite:', result.stderr)
            lines = result.stdout.splitlines()
            self.assertEqual([line for line in lines if not METRIC.fullmatch(line)],
                             ['0> 7', '2> 3 4', '0 7', '2> '])
            self.assertEqual(sum(bool(METRIC.fullmatch(line)) for line in lines), 2)

    def test_large_scalar_power_keeps_the_console_and_checkpoint_alive(self):
        pid = 22512575
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            folder = Path(directory)
            batch, db = folder/'script.txt', folder/'cache.sqlite'
            batch.write_bytes(b'7\n3 4\n\n22512575\n1000000000000 1\n5 1')
            result = run_console(self.command, folder=folder, batch=batch.name, db=db.name)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('supera el limite numerico', result.stderr)
            self.assertEqual([line for line in result.stdout.splitlines() if not METRIC.fullmatch(line)], [
                '0> 7', '2> 3 4', '0 7', '2> ', '0> 22512575', '4> 1000000000000 1',
                '4> 5 1', '0 32 0 0', '4> ', '0> ',
            ])
            restored = Pool().load(db)
            self.assertEqual(set(restored._analyses), {(MOVE, Limits()), (pid, Limits())})
            self.assertEqual(restored.analyze(pid).apply((5, 1, 0, 0)), (0, 32, 0, 0))

    def test_public_console_rejects_legacy_options_and_missing_batch_file(self):
        for options in (('--batch',), ('--db',), ('--interactive',), ('stats',),
                        ('--db', 'a', '--db', 'b'), ('--batch', 'a', '--batch', 'b')):
            with self.subTest(options=options):
                result = run_console([*self.command, *options])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertTrue(result.stderr)

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            result = run_console(self.command, folder=Path(directory), batch='missing.txt')
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(result.stdout, '')
            self.assertTrue(result.stderr)

    @unittest.skipUnless(hasattr(os, 'openpty'), 'requires an accessible POSIX pseudo-terminal')
    def test_terminal_history_is_global_and_preserves_editing(self):
        up, down, left = b'\x1b[A', b'\x1b[B', b'\x1b[D'
        state, _, _, _ = literal_hierarchy(decode(ROTATE), (9, 0, 0), 1)
        rotated = (' '.join(map(str, state))+'\r\n').encode('ascii')
        rotate_pid = str(ROTATE).encode('ascii')
        with Terminal(self.command) as terminal:
            terminal.expect(b'0> ')
            terminal.enter(b'7', b'2> ')
            for number in range(1, 33):
                terminal.enter(str(number).encode('ascii'), f'0 {number}\r\n'.encode('ascii'))
            terminal.enter(b' 2 ', b'0 2\r\n')
            terminal.enter(b'0', b'0> ')
            terminal.enter(rotate_pid, b'3> ')
            terminal.enter(b'9', rotated)
            terminal.enter(b'0', b'0> ')
            terminal.enter(b'7', b'2> ')
            terminal.enter(up, b'0 9\r\n')
            terminal.enter(b'33-34', b'0 34\r\n')
            terminal.expect(b'2> ')
            terminal.enter(b'0 (0-0)', b'2> ')
            terminal.enter(up*64, b'0 3\r\n')
            terminal.enter(b'91'+up+down, b'0 91\r\n')
            terminal.enter(b'14'+left+b'2', b'0 124\r\n')
            terminal.enter(b'0', b'0> ')
            terminal.enter(b'0')
            self.assertEqual(terminal.child.wait(timeout=5), 0)

        pids = (ROTATE, MOVE, *(pid for pid in range(2, 66) if pid != MOVE))
        pool = Pool()
        with Terminal(self.command) as terminal:
            terminal.expect(b'0> ')
            for pid in pids:
                width = pool.analyze(pid).width
                terminal.enter(str(pid).encode('ascii'), f'{width}> '.encode('ascii'))
                terminal.enter(b'0', b'0> ')
            terminal.enter(up*70, b'2> ')
            terminal.enter(b'0', b'0> ')
            terminal.enter(b'0')
            self.assertEqual(terminal.child.wait(timeout=5), 0)


class PythonReplTests(ConsoleContract, unittest.TestCase):
    def test_ctrl_c_at_selection_and_evaluation_returns_to_the_right_prompt(self):
        import console

        session = console._ManagedSession(None, batch=False)
        replies = iter((
            ('select_decimal', True, (7, (2, 0, 0))),
            ('select_decimal', False, (7, (2, 0, 0))),
            ('evaluate', True, ('0 7', 0, 0)),
            ('evaluate', False, ('0 11', 0, 0)),
            ('leave', False, (0, 0)),
        ))
        prompts, dropped = [], []
        woken = Event()
        lines = iter(('7', '7', '3 4', '5 6', '0', '0'))

        def call(action, *args):
            expected, interrupted, result = next(replies)
            self.assertEqual(action, expected)
            if interrupted:
                woken.clear()
                signal.raise_signal(signal.SIGINT)
                self.assertTrue(woken.wait(2), 'interrupt did not wake the simulated pipe reader')
            return result

        def read(prompt, history):
            prompts.append(prompt)
            return next(lines)

        session.worker = SimpleNamespace(process=SimpleNamespace(kill=woken.set), call=call,
                                         drop=lambda: dropped.append(True))
        terminal = SimpleNamespace(tty=False, read=read)
        with (patch.object(console, '_console_interrupt', side_effect=lambda *a, **kw: nullcontext()),
              redirect_stdout(io.StringIO()) as out, session.interrupts()):
            self.assertEqual(console._run_session_loop(session, terminal, None, False, None), 0)
        self.assertEqual(prompts, ['0> ', '0> ', '2> ', '2> ', '2> ', '0> '])
        self.assertEqual(len(dropped), 2)
        self.assertIn('0 11', out.getvalue().splitlines())
        self.assertNotIn('0 7', out.getvalue().splitlines())

    def test_ctrl_c_character_cancels_the_terminal_draft(self):
        from console import _Terminal

        keys = iter(('3', '\x03', '4', '\n'))
        with redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                _Terminal._edit('2> ', (), lambda: next(keys))
            self.assertEqual(_Terminal._edit('2> ', (), lambda: next(keys)), '4')

    def test_worker_watch_observes_an_interrupt_received_during_setup(self):
        import console

        session = console._ManagedSession(None, batch=False)
        killed = Event()
        session.worker = SimpleNamespace(process=SimpleNamespace(kill=killed.set))
        session._stop_evaluation(None, None)
        with patch.object(console, '_console_interrupt', return_value=nullcontext()), session._watch_worker():
            self.assertTrue(killed.wait(2))

    def test_win32_callback_is_retired_before_the_next_request(self):
        import console

        handlers, stopped = [], []

        def register(handler, install):
            if handler is not None:
                if install:
                    handlers.append(handler)
                else:
                    handlers.remove(handler)
            return True

        kernel = SimpleNamespace(GetStdHandle=lambda _: 0, GetConsoleMode=lambda *_: False,
                                 SetConsoleCtrlHandler=register)
        with (patch.object(console.os, 'name', 'nt'),
              patch.object(console, '_win32_console_api', return_value=(kernel, lambda callback: callback))):
            for request in ('first', 'second'):
                stop = lambda *_, target=request: stopped.append(target)
                with console._console_interrupt(stop, True, redirected=True):
                    handler, = handlers
                    self.assertFalse(handler(2))
                    self.assertTrue(handler(0))
                self.assertEqual(handlers, [])
            self.assertEqual(stopped, ['first', 'second'])

    def test_interrupted_sweep_keeps_its_confirmed_row_and_one_metric(self):
        import console

        session = console._ManagedSession(None, batch=False)
        session.pid = 7

        def request(*args):
            yield '0 7'
            yield (0, 0)
            signal.raise_signal(signal.SIGINT)
            yield '0 8'

        session.worker = SimpleNamespace(process=None, request=request, drop=lambda: None)
        with (patch.object(console, '_console_interrupt', side_effect=lambda *a, **kw: nullcontext()),
              redirect_stdout(io.StringIO()) as out, session.interrupts()):
            with self.assertRaises(KeyboardInterrupt):
                session.evaluate(console._Selected(7, 2), '3-4 4', None)
        self.assertEqual(out.getvalue().splitlines(), ['0 7', ZERO_METRIC])

    def test_ctrl_c_keeps_the_accepted_recovery_rows_with_their_disk_debt(self):
        import console

        class InterruptingConnection:
            def __init__(self, connection, stage):
                self.connection, self.stage = connection, stage

            def __getattr__(self, name):
                return getattr(self.connection, name)

            def execute(self, sql, parameters=()):
                if self.stage == 'insert' and sql.startswith('INSERT'):
                    signal.raise_signal(signal.SIGINT)
                return self.connection.execute(sql, parameters)

            def commit(self):
                self.connection.commit()
                if self.stage == 'commit':
                    signal.raise_signal(signal.SIGINT)

        for stage in ('insert', 'commit'):
            with self.subTest(stage=stage), patch.object(console, 'os', SimpleNamespace(name='posix')):
                session = console._ManagedSession('unused.sqlite', batch=False)
                self.addCleanup(session.worker.close)
                cache = session.worker.cache
                connection = cache.connection
                connection.execute('CREATE TABLE confirmed (value INTEGER)')
                cache._connection = InterruptingConnection(connection, stage)
                reply = (True, '0 7', [('INSERT INTO confirmed VALUES (?)', (7,))], 7, None)
                with session.interrupts(), self.assertRaises(KeyboardInterrupt):
                    with session._interactive_request():
                        session.worker._reply(reply)
                self.assertEqual(connection.execute('SELECT value FROM confirmed').fetchall(), [(7,)])
                self.assertTrue(cache.present)
                self.assertEqual(session.worker.pending_disk, {7})

    def test_console_uses_local_decimal_conversion(self):
        import console

        if hasattr(sys, 'get_int_max_str_digits'):
            before = sys.get_int_max_str_digits()
            with patch.object(console, '_run', return_value=0):
                self.assertEqual(console.main([]), 0)
            self.assertEqual(sys.get_int_max_str_digits(), before)

        with patch.object(console, 'CONSOLE_BITS', 8):
            self.assertEqual(console._input('000255', 1), ([255], [], None))
            self.assertIsNone(console._input('256', 1))
            self.assertEqual(console._input('(000254-255)', 1), ([0], [0], (0, 254, 255)))
            self.assertIsNone(console._input('255-256', 1))
        decimal = '1'+'3'*4500
        with patch.dict(os.environ, {'PYTHONINTMAXSTRDIGITS': '640'}):
            events = self.assert_console(f'{MOVE}\n({decimal})\n0\n0\n')
        self.assert_event(events[1], 2, (f'(0) {decimal}',), metric=True)

        # The managed subprocess also supports the technical JSON worker. Test
        # the local path directly to exercise decimal_io with the normal limit.
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(console._run(None, io.StringIO(f'{MOVE}\n({decimal})')), 0)
        self.assertIn(f'(0) {decimal}\n', output.getvalue())

    def test_managed_console_selects_large_decimal_pid_without_supervisor_conversion(self):
        import console
        from compiler.decimal_io import format_decimal
        from pid import encode

        pid, _ = encode((((0,), (), (1,)),) * 2100)
        digits = format_decimal(pid)
        self.assertGreater(len(digits), 4300)

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'large-pid.sqlite'
            out = io.StringIO()
            batch = io.StringIO(f'000{digits}\n3 4\n5 6\n0\n')
            with (patch.object(console, 'parse_decimal', side_effect=AssertionError('supervisor conversion')),
                  redirect_stdout(out)):
                self.assertEqual(console._run(path, batch, managed=True), 0)
            self.assertEqual([line for line in out.getvalue().splitlines() if line in ('0 7', '0 11')],
                             ['0 7', '0 11'])
            restored = Pool().load(path, programs=(pid,)).analyze(pid)
            self.assertEqual(restored.apply((3, 4)), (0, 7))

    command = python_command()
    console_name = 'console.py'

    def test_no_arguments_selects_interactive_python(self):
        events = self.assert_console('0\n')
        self.assertEqual(events, [(0, [])])

    def test_posix_calculation_preserves_inherited_sigint(self):
        import console
        from d0_journal import Journal

        def apply(values):
            self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
            return (0, sum(values))

        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            with patch.object(console.os, 'name', 'posix'):
                with self.subTest(mode='supervised'):
                    session = object.__new__(console._ManagedSession)
                    with session.interrupts():
                        self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
                with self.subTest(mode='direct'), redirect_stdout(io.StringIO()) as out:
                    analysis = SimpleNamespace(pool=SimpleNamespace(_journal=Journal(False)),
                                               apply=apply)
                    self.assertTrue(console._evaluate(analysis, ([3, 4], (), None)))
                    self.assertTrue(out.getvalue().startswith('0 7\n'))
        finally:
            signal.signal(signal.SIGINT, previous)

    def test_batch_restart_releases_shared_python_caches(self):
        import console
        import d0
        import d0_small_power
        import l0_extended
        import pid

        run_session = console._run_session
        restarts = []

        def check_session(path, terminal, batch, can_restart):
            if can_restart:
                pid._alphabet(2, False, False)
                l0_extended.algebra_parameters(1, 1)
                self.assertGreater(pid._alphabet.cache_info().currsize, 0)
                self.assertGreater(l0_extended.algebra_parameters.cache_info().currsize, 0)
            else:
                self.assertEqual(pid._alphabet.cache_info().currsize, 0)
                self.assertEqual(l0_extended.algebra_parameters.cache_info().currsize, 0)
                self.assertIsNone(d0._MPZ_ARRAY)
                self.assertIsNone(d0_small_power._MPZ)
                restarts.append(True)
            return run_session(path, terminal, batch, can_restart)

        batch = io.StringIO(f'{MOVE}\n3 4\n\n0\n{MOVE}\n3 4')
        with patch.object(d0, '_MPZ_ARRAY', False), patch.object(d0_small_power, '_MPZ', False), \
                patch.object(console, '_run_session', side_effect=check_session), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(console._run(None, batch), 0)

        self.assertEqual(len(restarts), 1)
        self.assertEqual(out.getvalue().splitlines().count('0 7'), 2)

    def test_reselect_keeps_analysis_and_loads_only_new_pid(self):
        from console import _Session
        import d0_sqlite

        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            path = Path(directory)/'two roots.sqlite'
            seed = Pool()
            seed.analyze(MOVE).apply((3, 4))
            seed.analyze(ROTATE).apply((3, 5, 7))
            seed.save(path)

            calls = []
            original = d0_sqlite.load_resident

            def load(source, request, **internal):
                calls.append((source, request))
                return original(source, request, **internal)

            with patch.object(d0_sqlite, 'load_resident', load):
                session = _Session(path)
                first = session.select(MOVE)
                first_pool = session.current_pool
                second = session.select(ROTATE)
                self.assertIsNot(session.current_pool, first_pool)
                self.assertEqual(first.apply((3, 4)), (0, 7))
                self.assertEqual(second.width, 3)
                self.assertIs(session.select(MOVE), first)
                self.assertIs(session.current_pool, first_pool)

            self.assertEqual(calls, [(path, (MOVE, Limits())), (path, (ROTATE, Limits()))])

    def test_history_views_cap_entries_and_pid_choices(self):
        from console import _Session, _run

        class ScriptedTerminal:
            def __init__(self, lines):
                self.lines = iter(lines)
                self.views = []

            def read(self, prompt, history):
                line = next(self.lines)
                self.views.append((prompt, tuple(history), line))
                return line

        rotate_pid = str(ROTATE)
        entries = tuple(map(str, range(1, 33)))
        scripted = ScriptedTerminal((
            '0007', *entries, ' 2 ', '0', rotate_pid, '9', '0', '7', '33-34', '0 (0-0)', '0',
            rotate_pid, '0', '0'))
        session = _Session(None)
        pool = session.pool
        with patch('console._Terminal', return_value=scripted), \
                patch('console._Session', return_value=session), redirect_stdout(io.StringIO()):
            self.assertEqual(_run(None), 0)

        views = scripted.views
        ignored = next(i for i, (_, _, line) in enumerate(views) if line == '0 (0-0)')
        expected = (*(number for number in entries[2:] if number != '9'), '2', '9', '33-34')
        self.assertEqual(views[ignored], ('2> ', expected, '0 (0-0)'))
        self.assertEqual(views[ignored+1], ('2> ', expected, '0'))
        self.assertEqual(views[ignored+2], ('0> ', (rotate_pid, '7'), rotate_pid))
        self.assertEqual(views[ignored+3], ('3> ', expected, '0'))
        self.assertEqual(views[-1], ('0> ', ('7', rotate_pid), '0'))
        self.assertIs(session.pool, pool)
        self.assertEqual(set(pool._analyses), {(MOVE, Limits()), (ROTATE, Limits())})

        selections = tuple(line for pid in range(2, 67) for line in (str(pid), '0'))
        scripted = ScriptedTerminal((*selections, '0003', '0', '0'))
        with patch('console._Terminal', return_value=scripted), redirect_stdout(io.StringIO()):
            self.assertEqual(_run(None), 0)
        self.assertEqual(scripted.views[-1], ('0> ', (*map(str, range(4, 67)), '3'), '0'))


class NativeReplTests(ConsoleContract, unittest.TestCase):
    console_name = 'console.exe'

    @classmethod
    def setUpClass(cls):
        cls.command = native_command()

    def test_numbering_modes_keep_distinct_sqlite_entries_across_batch_restart(self):
        pid = 22  # A canonical call, an L0 delta, and a D0 transfer.
        modes = {None: Limits(), '-L0': Limits(max_depth=0), '-D0': Limits(max_deltas=0)}
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            folder = Path(directory)
            db = folder/'cache.sqlite'
            batch = folder/'entries.txt'
            canonical = Pool()
            canonical.analyze(pid).apply((2, 3, 4, 5), 1)
            canonical.save(db)
            for option, limits in modes.items():
                with self.subTest(option=option):
                    width = Pool().analyze(pid, limits).width
                    values = tuple(range(2, width + 2))
                    tree = decode(pid, limits=limits)
                    state = literal_hierarchy(tree, values, 1)[0]
                    row = ' '.join(map(str, values))
                    rendered = ' '.join(map(str, state))
                    batch.write_text(f'{pid}\n{row}\n0\n0\n{pid}\n{row}', encoding='ascii')
                    command = self.command if option is None else [*self.command, option]
                    result = run_console(command, folder=folder, db=db.name, batch=batch.name)
                    self.assertEqual((result.returncode, result.stderr), (0, ''), result.stdout)
                    invocation = ' '.join([self.console_name] + ([] if option is None else [option]))
                    output = result.stdout.splitlines()
                    metrics = [line for line in output if METRIC.fullmatch(line)]
                    lines = [line for line in output if not METRIC.fullmatch(line)]
                    self.assertEqual(lines, [f'0> {pid}', f'{width}> {row}', rendered, f'{width}> 0',
                                             '0> 0', f'> {invocation} --db {db.name}', f'0> {pid}',
                                             f'{width}> {row}', rendered, f'{width}> ', '0> '])
                    self.assertTrue(metrics[-1].startswith('0.0000 KB, '), output)
            restored = Pool().load(db)
            self.assertEqual(set(restored._analyses), {(pid, limits) for limits in modes.values()})
            for limits in modes.values():
                analysis = restored.analyze(pid, limits)
                values = tuple(range(2, analysis.width + 2))
                actual = analysis.evaluate(values, 5, stop_variable=0)
                self.assertEqual((actual.values, actual.steps, actual.first_zero, actual.terminated),
                                 literal_hierarchy(decode(pid, limits=limits), values, 5, 0))

    def test_d0_nested_calls_restore_numbering_after_worker_oom(self):
        limits = Limits(max_deltas=0)
        pid, names = encode(NESTED_GUARD, limits=limits, index_to_name=True)
        given = (5, 7, 2, 2, 0, 0)
        values = tuple(given[v] for v in names)
        row = ' '.join(map(str, values))
        failed = row.replace('5', '6', 1)
        state = ' '.join(map(str, literal_hierarchy(decode(pid, limits=limits), values, 1)[0]))
        with patch.dict(os.environ, PID_TEST_WORKER_REQUEST=failed,
                        PID_TEST_WORKER_BOUNDARY='before_request'):
            result = run_console([*self.command, '-D0'], f'{pid}\n{row}\n{failed}\n{row}\n0\n0\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.splitlines(), ['GMP worker ran out of memory'])
        self.assertEqual(result.stdout.count(f'> {state}\n'), 2, result.stdout)

    def test_numbering_flags_are_mutually_exclusive(self):
        result = run_console([*self.command, '-D0', '-L0'])
        self.assertEqual((result.returncode, result.stdout), (2, ''))
        self.assertIn('[-D0 | -L0]', result.stderr)

    def assert_json_batch(self, command):
        process = run_console(command, 'stats\nanalyze 7\n')
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, '')
        stats, analysis = map(json.loads, process.stdout.splitlines())
        self.assertEqual(stats['analyses'], 0)
        self.assertEqual(analysis['width'], 2)

    def test_d0_explicit_batch_retains_json_protocol(self):
        self.assert_json_batch([*native_command('d0', 'D0_ENGINE_EXE'), '--batch'])

    def test_d0_piped_default_retains_json_protocol(self):
        self.assert_json_batch(native_command('d0', 'D0_ENGINE_EXE'))

    def test_batch_crosses_checkpoint_window_restarts_and_saves_at_eof(self):
        pids = list(range(2, 39))
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            path = Path(directory)/'cache.sqlite'
            batch = path.with_suffix('.txt')
            expected = {}
            lines = []
            for pid in pids:
                width = Pool().analyze(pid).width
                values = tuple(range(1, width + 1))
                expected[pid] = values
                lines.extend((str(pid), ' '.join(map(str, values)), '0'))
            lines.insert(32 * 3, '0')
            batch.write_text('\n'.join(lines[:-1]), encoding='ascii')
            result = run_console(self.command, folder=Path(directory), db=path, batch=batch)
            self.assertEqual((result.returncode, result.stderr), (0, ''), result.stdout)
            self.assertEqual(result.stdout.count('> console.exe --db'), 1)
            self.assertTrue(result.stdout.endswith('0> \n'), result.stdout)
            with ExitStack() as cleanup:
                connection = sqlite3.connect(path)
                cleanup.callback(connection.close)
                self.assertEqual(connection.execute('PRAGMA quick_check').fetchone(), ('ok',))
                self.assertEqual(connection.execute('PRAGMA journal_mode').fetchone(), ('delete',))
            restored = Pool().load(path)
            self.assertEqual(set(restored._analyses), {(pid, Limits()) for pid in pids})
            for pid, values in expected.items():
                actual = restored.analyze(pid).evaluate(values, 5, stop_variable=0)
                self.assertEqual((actual.values, actual.steps, actual.first_zero, actual.terminated),
                                 literal_hierarchy(decode(pid), values, 5, 0))

    def test_eof_saves_both_pids_and_two_way_sqlite_exchange(self):
        BUILD.mkdir(exist_ok=True)
        for writer, reader in ((python_command(), self.command), (self.command, python_command())):
            with self.subTest(writer=writer[0]), tempfile.TemporaryDirectory(dir=BUILD) as directory:
                path = Path(directory)/'interactive cache.sqlite'
                events = self.assert_console(f'{MOVE}\n3 4\n0\n{ROTATE}\n3 5 7\n', db=path, command=writer)
                self.assert_event(events[0], 0, metric=True)
                self.assert_event(events[1], 2, ('0 7',), metric=True)
                self.assert_event(events[2], 2, metric=True)
                self.assert_event(events[3], 0, metric=True)
                state, _, _, _ = literal_hierarchy(decode(ROTATE), (3, 5, 7), 1)
                self.assert_event(events[4], 3, (' '.join(map(str, state)),), metric=True)
                restored = Pool().load(path)
                self.assertEqual(set(restored._analyses), {(MOVE, Limits()), (ROTATE, Limits())})
                learned = restored.stats()['prepared']
                self.assertGreater(learned, 0)
                novel = (8, 4, 2)
                expected, _, _, _ = literal_hierarchy(decode(ROTATE), novel, 1)
                events = self.assert_console(f'{ROTATE}\n8 4 2\n', db=path, command=reader)
                self.assert_event(events[1], 3, (' '.join(map(str, expected)),), metric=True)
                after = Pool().load(path)
                self.assertEqual(set(after._analyses), set(restored._analyses))
                self.assertGreaterEqual(after.stats()['prepared'], learned)

    def assert_concurrent_checkpoints(self, path, requests):
        def read(process, expected, ready, output):
            for line in process.stdout:
                output.append(line)
                if line.rstrip('\r\n').endswith('> '+expected):
                    ready.set()

        with ExitStack() as cleanup:
            writers = []
            for command, source, expected in requests:
                process = cleanup.enter_context(subprocess.Popen(
                    [*command, '--db', str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, cwd=HERE, text=True, encoding='utf-8'))
                cleanup.callback(lambda p=process: p.kill() if p.poll() is None else None)
                ready, output = Event(), []
                thread = Thread(target=read, args=(process, expected, ready, output), daemon=True)
                thread.start()
                process.stdin.write(source)
                process.stdin.flush()
                writers.append((process, ready, output, thread))

            # Both evaluations finish with stdin still open, so both writers hold
            # their original snapshots when the checkpoints begin.
            for _, ready, output, _ in writers:
                self.assertTrue(ready.wait(10), ''.join(output))
            for process, _, _, _ in writers:
                process.stdin.close()
            for process, _, output, thread in writers:
                status = process.wait(timeout=15)
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                error = process.stderr.read()
                self.assertEqual(status, 0, ''.join(output)+error)
                self.assertEqual(error, '')

    def test_concurrent_pids_preserve_both_writers(self):
        state, _, _, _ = literal_hierarchy(decode(ROTATE), (3, 5, 7), 1)
        requests = ((python_command(), f'{MOVE}\n3 4\n', '0 7'),
                    (self.command, f'{ROTATE}\n3 5 7\n', ' '.join(map(str, state))))
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as directory:
            path = Path(directory)/'shared.sqlite'
            Pool().save(path)
            self.assert_concurrent_checkpoints(path, requests)
            restored = Pool().load(path)
            self.assertEqual(set(restored._analyses), {(MOVE, Limits()), (ROTATE, Limits())})

    def test_concurrent_same_pid_merges_both_input_masks(self):
        requests = ((python_command(), f'{MOVE}\n3 4\n', '0 7'),
                    (self.command, f'{MOVE}\n9 0\n', '0 9'))
        BUILD.mkdir(exist_ok=True)
        for journal in ('delete', 'wal'):
            with self.subTest(journal=journal), tempfile.TemporaryDirectory(dir=BUILD) as directory:
                path = Path(directory)/'shared.sqlite'
                seed = Pool()
                seed.analyze(MOVE)
                seed.save(path)
                with ExitStack() as cleanup:
                    database = sqlite3.connect(path)
                    cleanup.callback(database.close)
                    self.assertEqual(database.execute(f'PRAGMA journal_mode={journal}').fetchone(), (journal,))
                self.assert_concurrent_checkpoints(path, requests)
                restored = Pool().load(path)
                support = restored.analyze(MOVE).parts[0].word.prepared.support
                self.assertTrue({1, 3} <= support.nodes.keys(), support.nodes.keys())


if __name__ == '__main__':
    unittest.main()
