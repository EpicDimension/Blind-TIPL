"""Interactive one-pass evaluation of canonical PID programs."""

import argparse
from collections import deque
from contextlib import contextmanager
import gc
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
from time import perf_counter_ns

import d0
import d0_small_power
from components import analyze
from d0_journal import Journal, restored_bytes
from pid import Limits, clear_alphabet_cache


_SPACE = ' \t\n\r\v\f'
_NUMBER = re.compile(r'[0-9]+')
_FIELD = re.compile(r'([0-9]+)(?:-([0-9]+))?')
_ZERO = '0.0000 KB, 0.0000 ms'
_RESTART = object()


def _input(line, width):
    values, marked, sweep = [], [], None
    for token in re.split(r'[ \t\n\r\v\f]+', line):
        if len(values) == width:
            return None
        if token.startswith('(') and token.endswith(')'):
            token = token[1:-1]
            marked.append(len(values))
        match = _FIELD.fullmatch(token)
        if match is None:
            return None
        start, last = match.groups()
        value = int(start)
        if last is not None:
            end = int(last)
            if sweep is not None or end < value:
                return None
            sweep = len(values), value, end
        values.append(value if last is None else 0)
    values.extend([0]*(width-len(values)))
    if sweep is None:
        return (values, marked, None) if any(values) else None
    coordinate, first, last = sweep
    if not any(values) and not first:
        first = 1
    return (values, marked, (coordinate, first, last)) if first <= last else None


class _Terminal:
    def __init__(self):
        self.tty = sys.stdin.isatty() and sys.stdout.isatty()

    def read(self, prompt, history):
        if not self.tty:
            print(prompt, end='', flush=True)
            line = sys.stdin.readline()
            return line if line else None
        if os.name == 'nt':
            import msvcrt

            def key():
                c = msvcrt.getwch()
                if c in ('\x00', '\xe0'):
                    return {'H': 'up', 'P': 'down', 'K': 'left', 'M': 'right',
                            'G': 'home', 'O': 'end', 'S': 'delete'}.get(msvcrt.getwch(), '')
                return c

            return self._edit(prompt, history, key)
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        original = termios.tcgetattr(fd)

        def key():
            c = os.read(fd, 1).decode('latin1')
            if c != '\x1b':
                return c or '\x04'
            sequence = ''
            for _ in range(3):
                if not select.select([fd], [], [], 0.035)[0]:
                    break
                byte = os.read(fd, 1)
                if not byte:
                    break
                sequence += byte.decode('latin1')
                if sequence[-1].isalpha() or sequence[-1] == '~':
                    break
            return {'[A': 'up', '[B': 'down', '[C': 'right', '[D': 'left', '[H': 'home',
                    '[F': 'end', '[3~': 'delete', 'OA': 'up', 'OB': 'down', 'OC': 'right',
                    'OD': 'left', 'OH': 'home', 'OF': 'end'}.get(sequence, '')

        try:
            tty.setcbreak(fd, termios.TCSANOW)
            return self._edit(prompt, history, key)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, original)

    @staticmethod
    def _edit(prompt, history, key):
        line, draft, cursor, index, shown = '', '', 0, len(history), 0
        print(prompt, end='', flush=True)
        while True:
            c = key()
            if c in ('\n', '\r', '\x04', '\x1a'):
                print(flush=True)
                return line if c in ('\n', '\r') else None
            if c == 'up' and index:
                if index == len(history):
                    draft = line
                index -= 1
                line = history[index]
                cursor = len(line)
            elif c == 'down' and index < len(history):
                index += 1
                line = draft if index == len(history) else history[index]
                cursor = len(line)
            elif c in ('left', 'right'):
                cursor = max(0, min(len(line), cursor + (1 if c == 'right' else -1)))
            elif c in ('home', '\x01'):
                cursor = 0
            elif c in ('end', '\x05'):
                cursor = len(line)
            elif c in ('\x08', '\x7f') and cursor:
                line = line[:cursor-1]+line[cursor:]
                cursor -= 1
            elif c == 'delete':
                line = line[:cursor]+line[cursor+1:]
            elif c == '\x15':
                line, cursor = '', 0
            elif len(c) == 1 and (c.isprintable() or c == '\t'):
                line = line[:cursor]+c+line[cursor:]
                cursor += 1
            else:
                continue
            print('\r'+prompt+line+' '*max(0, shown-len(line))+'\r'+prompt+line[:cursor],
                  end='', flush=True)
            shown = len(line)


class _BatchOutput:
    __slots__ = ('lines', 'size')

    def __init__(self):
        self.lines, self.size = [], 0

    def write(self, line):
        size = len(line)+1
        if self.size+size > 16384:
            self.flush()
            if size > 16384:
                print(line, flush=True)
                return
        self.lines.append(line+'\n')
        self.size += size
        if len(self.lines) == 32:
            self.flush()

    def flush(self):
        if self.lines:
            sys.stdout.write(''.join(self.lines))
            sys.stdout.flush()
            self.lines.clear()
            self.size = 0


def _report(size, elapsed, output=None):
    line = f'{max(0, size)/1000:.4f} KB, {elapsed/1_000_000:.4f} ms'
    if output is None:
        print(line, flush=True)
    else:
        output.write(line)


@contextmanager
def _console_interrupt(stop, enabled):
    if not enabled or os.name != 'nt' or not sys.stdin.isatty():
        yield
        return
    from ctypes import POINTER, WINFUNCTYPE, WinDLL, byref, c_void_p
    from ctypes.wintypes import BOOL, DWORD, HANDLE

    kernel = WinDLL('kernel32')
    kernel.GetStdHandle.argtypes = (DWORD,)
    kernel.GetStdHandle.restype = HANDLE
    kernel.GetConsoleMode.argtypes = (HANDLE, POINTER(DWORD))
    kernel.SetConsoleMode.argtypes = (HANDLE, DWORD)
    kernel.SetConsoleCtrlHandler.argtypes = (c_void_p, BOOL)

    @WINFUNCTYPE(BOOL, DWORD)
    def handler(event):
        if event in (0, 1):  # CTRL_C_EVENT or CTRL_BREAK_EVENT
            stop(None, None)
            return True
        return False

    handle, mode = kernel.GetStdHandle(-10), DWORD()
    installed = kernel.SetConsoleCtrlHandler(handler, True)
    changed = False
    if installed:
        kernel.SetConsoleCtrlHandler(None, False)
        if kernel.GetConsoleMode(handle, byref(mode)) and not mode.value & 1:
            changed = kernel.SetConsoleMode(handle, mode.value | 1)  # ENABLE_PROCESSED_INPUT
    try:
        yield
    finally:
        if changed:
            kernel.SetConsoleMode(handle, mode.value)
        if installed:
            kernel.SetConsoleCtrlHandler(handler, False)


class _Session:
    def __init__(self, path, *, batch=False):
        self.pool = d0.Pool()
        self.pool._journal = Journal(path is not None)
        self.current_pool = None
        self.path = path
        self.limits = Limits()
        self.resident = {}
        self.selection_bytes = 0
        self.hydrated = None
        self.connection = None
        if path is not None:
            from d0_sqlite import _CacheConnection, _ResidentProofs, _WriteImages, load_resident
            self.load_resident = load_resident
            self.proof_cache = _ResidentProofs()
            self.shared_proofs = {}
            self.write_images = _WriteImages()
            if batch:
                self.connection = _CacheConnection(path)

    def select(self, pid):
        self.selection_bytes, self.hydrated = 0, None
        key = pid, self.limits
        known = self.resident.get(pid)
        if known is not None:
            self.current_pool, analysis = known
            return analysis
        if self.path is not None:
            before = self.proof_cache.retained_bytes_with(self.write_images, self.shared_proofs)
            try:
                candidate = self.load_resident(self.path, key, _proof_cache=self.proof_cache,
                                               connection=self.connection, _images=self.write_images)
            except BaseException:
                self.close()
                raise
        else:
            candidate = None
        if candidate is not None:
            result = candidate._analyses.get(key) or candidate._programs.get(key)
            if result is not None:
                if not self.resident:
                    self.pool = candidate
                self.current_pool = candidate
                self.resident[pid] = candidate, result
                candidate._journal = Journal(True)
                candidate._journal.database = candidate._checkpoint_database
                candidate._journal.runtime_saved = getattr(candidate, '_checkpoint_runtime', False)
                self.hydrated = candidate
                self.selection_bytes = self.proof_cache.retained_bytes_with(
                    self.write_images, self.shared_proofs)-before
                return result
        journal = self.pool._journal
        before = journal.begin_measurement()
        try:
            result = analyze(self.pool, pid, self.limits)
        except ValueError:
            return None
        finally:
            self.selection_bytes = journal.end_measurement(before)
        self.current_pool = self.pool
        self.resident[pid] = self.pool, result
        return result

    def selected_bytes(self):
        if self.hydrated is not None:
            candidate, self.hydrated = self.hydrated, None
            size = restored_bytes(candidate, self.shared_proofs)
            candidate._journal.retained = size
            return max(0, size+self.selection_bytes)
        return self.selection_bytes

    def leave(self, *, final=False):
        if self.path is None:
            print(_ZERO, flush=True)
        else:
            from d0_sqlite import checkpoint
            start = perf_counter_ns()
            try:
                saved = checkpoint(self.current_pool, self.path, connection=self.connection,
                                   _images=self.write_images)['written_bytes']
                if self.connection is not None:
                    self.connection.finish_batch_pid(final=final)
            except BaseException:
                self.close()
                raise
            _report(saved, perf_counter_ns()-start)

    def close(self):
        if self.connection is not None:
            self.connection.close()


def _evaluate(analysis, parsed, output=None):
    values, marked, sweep = parsed
    elapsed = 0
    interrupted = ran = False

    def stop(_signal, _frame):
        nonlocal interrupted
        interrupted = True

    previous = signal.signal(signal.SIGINT, stop)
    inputs = (None,) if sweep is None else range(sweep[1], sweep[2]+1)
    limit = d0_small_power._INTEGER_BITS.set(d0_small_power.CONSOLE_BITS)
    journal = analysis.pool._journal
    before = journal.begin_measurement()
    try:
        with _console_interrupt(stop, sweep is not None):
            for value in inputs:
                if interrupted:
                    break
                if sweep is not None:
                    values[sweep[0]] = value
                start = perf_counter_ns()
                result = analysis.apply(values)
                elapsed += perf_counter_ns()-start
                if sum(v.bit_length() or 1 for v in result) > d0_small_power.CONSOLE_BITS:
                    raise RuntimeError(d0_small_power.LIMIT_ERROR)
                line = ' '.join(f'({v})' if i in marked else str(v) for i, v in enumerate(result))
                if output is None:
                    print(line, flush=True)
                else:
                    output.write(line)
                del result
                ran = True
            if sweep is not None:
                values[sweep[0]] = 0
    finally:
        growth = journal.end_measurement(before)
        d0_small_power._INTEGER_BITS.reset(limit)
        signal.signal(signal.SIGINT, previous)
    if ran:
        _report(growth, elapsed, output)
    if output is not None:
        output.flush()
    return ran


def _remember(history, entry):
    try:
        history.remove(entry)
    except ValueError:
        pass
    history.append(entry)


def _clear_runtime_caches():
    clear_alphabet_cache()
    if (extended := sys.modules.get('l0_extended')) is not None:
        extended.clear_algebra_cache()
    d0.clear_matrix_backend_cache()
    d0_small_power.clear_gmp_cache()
    # Cached analyses and matrices can hold references back to their pool.
    gc.collect()


def _run_session(path, terminal, batch, can_restart):
    session = _Session(path, batch=batch is not None)
    output = _BatchOutput() if batch is not None else None
    try:
        return _run_session_loop(session, terminal, batch, can_restart, output)
    finally:
        try:
            if output is not None:
                output.flush()
        finally:
            session.close()


def _run_session_loop(session, terminal, batch, can_restart, output):
    pids, entries = deque(maxlen=64), deque(maxlen=32)
    active = None
    while True:
        prompt = '0> ' if active is None else f'{active.width}> '
        try:
            if batch is None:
                raw = terminal.read(prompt, pids if active is None else entries)
            else:
                raw = batch.readline() or None
                if raw is not None:
                    raw = raw.removesuffix('\n').removesuffix('\r')
                output.write(prompt+(raw or ''))
        except KeyboardInterrupt:
            if output is not None:
                output.flush()
            print(flush=True)
            continue
        line = '' if raw is None else raw.strip(_SPACE)
        if not line or line == '0':
            if output is not None:
                output.flush()
            if active is None:
                if batch is None or raw is None:
                    return 0
                if can_restart:
                    return _RESTART
                continue
            try:
                session.leave(final=raw is None)
            except KeyboardInterrupt:
                print('SQLite: guardado interrumpido', file=sys.stderr, flush=True)
                if raw is None:
                    return 1
                continue
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                print(f'SQLite: {error}', file=sys.stderr, flush=True)
                if raw is None:
                    return 1
                continue
            active = None
            if raw is None and batch is None:
                return 0
            continue
        if active is None:
            if _NUMBER.fullmatch(line) is None or not (selected := int(line)):
                continue
            if output is not None:
                output.flush()
            start = perf_counter_ns()
            try:
                active = session.select(selected)
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                print(str(error), file=sys.stderr, flush=True)
                continue
            if active is None:
                continue
            elapsed = perf_counter_ns()-start
            _report(session.selected_bytes(), elapsed)
            _remember(pids, str(selected))
            can_restart = True
            continue
        parsed = _input(line, active.width)
        if parsed is None:
            continue
        try:
            if _evaluate(active, parsed, output):
                _remember(entries, line)
        except (OSError, ValueError, RuntimeError) as error:
            if output is not None:
                output.flush()
            print(str(error), file=sys.stderr, flush=True)
        finally:
            del parsed


def _run(path, batch=None, db_argument=None):
    terminal = _Terminal() if batch is None else None
    status = _run_session(path, terminal, batch, True)
    while status is _RESTART:
        _clear_runtime_caches()
        command = '> console.py'
        if db_argument is not None:
            shown = f'"{db_argument}"' if any(c in _SPACE for c in db_argument) else db_argument
            command += f' --db {shown}'
        print(command, flush=True)
        status = _run_session(path, terminal, batch, False)
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(prog='console.py', add_help=False, allow_abbrev=False)
    parser.add_argument('--db', action='append', default=[], metavar='PATH')
    parser.add_argument('--batch', action='append', default=[], metavar='FILE')
    args = parser.parse_args(argv)
    for option, values in (('--db', args.db), ('--batch', args.batch)):
        if len(values) > 1 or values == ['']:
            parser.error(f'{option} requires one non-empty filename')
    db_argument = args.db[0] if args.db else None
    path = Path(db_argument) if db_argument is not None else None
    if hasattr(sys, 'set_int_max_str_digits'):
        sys.set_int_max_str_digits(0)
    # Load the evaluator before measuring program preparation or cache growth.
    import hierarchy
    if not args.batch:
        return _run(path)
    try:
        with open(args.batch[0], encoding='utf-8-sig', newline='\n') as batch:
            return _run(path, batch, db_argument)
    except (OSError, UnicodeError) as error:
        print(f'Batch: {error}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
