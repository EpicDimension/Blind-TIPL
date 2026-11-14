"""Interactive one-pass evaluation of canonical PID programs."""

import argparse
from collections import deque
from contextlib import contextmanager
import gc
from importlib.util import find_spec
from io import StringIO
import os
from pathlib import Path
import re
import signal
import sqlite3
from stat import S_ISREG
import sys
from time import perf_counter_ns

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
        from components import analyze
        from d0 import Pool
        from d0_journal import Journal
        from pid import Limits

        self.analyze = analyze
        self.pool = Pool()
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
                from d0_journal import Journal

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
        from d0_small_power import CONSOLE_BITS, numeric_budget
        from pid import InstructionLimitError, instruction_budget

        try:
            with instruction_budget(), numeric_budget(CONSOLE_BITS):
                result = self.analyze(self.pool, pid, self.limits)
        except InstructionLimitError:
            raise
        except ValueError:
            return None
        finally:
            self.selection_bytes = journal.end_measurement(before)
        self.current_pool = self.pool
        self.resident[pid] = self.pool, result
        return result

    def selected_bytes(self):
        if self.hydrated is not None:
            from d0_journal import restored_bytes

            candidate, self.hydrated = self.hydrated, None
            size = restored_bytes(candidate, self.shared_proofs)
            candidate._journal.retained = size
            return max(0, size+self.selection_bytes)
        return self.selection_bytes

    def save(self, *, known_file=None):
        from d0_sqlite import checkpoint

        return checkpoint(self.current_pool, self.path, connection=self.connection,
                          _images=self.write_images, _known_file=known_file)['written_bytes']

    def leave(self, *, final=False):
        if self.path is None:
            print(_ZERO, flush=True)
        else:
            start = perf_counter_ns()
            try:
                saved = self.save()
                if self.connection is not None:
                    self.connection.finish_batch_pid(final=final)
            except BaseException:
                self.close()
                raise
            _report(saved, perf_counter_ns()-start)

    def close(self):
        if self.connection is not None:
            self.connection.close()


class _ConsoleWorker(_Session):
    """Run the GMP-assisted portions of the console in a disposable process."""

    def __init__(self, options, memory, pending_disk, recent=()):
        import hierarchy
        from d0_journal import Journal
        from d0_small_power import CONSOLE_BITS, check_output_bits, numeric_budget
        path, self.batch = options
        super().__init__(path, batch=self.batch)
        self._numeric_budget, self._check_output_bits = numeric_budget, check_output_bits
        self._console_bits = CONSOLE_BITS
        self.memory = memory
        self.pending_disk = pending_disk
        self.recent = recent if path is None else ()
        self.pool._journal = Journal(True)
        if path is None:
            from d0_sqlite import _ResidentProofs, _WriteImages, load_resident

            self.load_resident = load_resident
            self.proof_cache = _ResidentProofs()
            self.shared_proofs = {}
            self.write_images = _WriteImages()
        self.pending_bytes = self.pending_time = 0
        self.pending_pools = {}

    def _select(self, pid):
        if pid in self.resident:
            return self.select(pid)
        if self.memory.present and (self.path is None or pid in self.pending_disk):
            if self.recent:
                from d0_sqlite import recover_recent

                recent, self.recent = self.recent, ()
                candidate = recover_recent(self.memory, pid, recent, self.limits)
            else:
                candidate = self.load_resident(None, (pid, self.limits), _memory=self.memory)
            if candidate is not None:
                result = self._adopt_pool(candidate, pid)
                if result is not None:
                    return result
        return self.select(pid)

    def _adopt_pool(self, pool, pid):
        from d0_journal import Journal
        from d0_sqlite import _MEMORY_CACHE

        key = pid, self.limits
        result = pool._analyses.get(key) or pool._programs.get(key)
        if result is None:
            return None
        pool._journal = Journal(True)
        pool._journal.database = _MEMORY_CACHE if self.path is None else None
        pool._journal.runtime_saved = self.path is None and getattr(pool, '_checkpoint_runtime', False)
        self.current_pool = pool
        self.resident[pid] = pool, result
        if self.path is None:
            for plans in (pool._analyses, pool._programs):
                for (root, limits), plan in plans.items():
                    if limits == self.limits:
                        self.resident.setdefault(root, (pool, plan))
        self.selection_bytes = 0
        self.hydrated = pool
        if self.path is not None:
            self.pending_pools[pool] = {pid}
            pool._journal.fallback()
        return result

    def _save(self, pid, fallback=True):
        from d0_sqlite import _MEMORY_CACHE, checkpoint, save

        pool, journal = self.current_pool, self.current_pool._journal
        if self.path is None:
            checkpoint(pool, None, _memory=self.memory)
            return None
        start = perf_counter_ns()
        try:
            saved = self.save(known_file=self.file_at_request)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            if not fallback:
                raise
            # Keep the file journal intact for retry. The separate RAM
            # transaction provides the recovery point while disk is unavailable.
            saved_file, runtime, proofs = journal.database, journal.runtime_saved, journal.proofs_saved
            journal.runtime_saved, journal.proofs_saved = False, 0
            first_pending = pool not in self.pending_pools
            try:
                save(pool, None, _journal=journal, _memory=self.memory, _force=first_pending)
            finally:
                journal.database, journal.runtime_saved, journal.proofs_saved = saved_file, runtime, proofs
            self.pending_disk.add(pid)
            self.pending_pools.setdefault(pool, set()).add(pid)
            return pid
        self.pending_bytes += saved
        self.pending_time += perf_counter_ns()-start
        written = self.pending_pools.pop(pool, set())
        self.pending_disk.difference_update(written)
        # File journals never treat the fallback image as the file identity.
        if journal.database is _MEMORY_CACHE:
            raise RuntimeError('invalid console checkpoint destination')
        return tuple(written) if written else None

    def confirm_recovery_debt(self):
        # The complete reply acknowledges the durable transaction. A killed
        # worker never changes the supervisor's last accepted backup.
        if self.path is not None and not self.pending_disk:
            self.memory.close()

    def _save_evaluated(self, pid, pool, *, sweep):
        # Selection and exit still check file identity and republish facts if
        # the caller has replaced the database since the last checkpoint.
        from d0_sqlite import checkpoint_pending

        if (not checkpoint_pending(pool)
                and (self.path is None or (pool._journal.database is not None
                                           and pool not in self.pending_pools))):
            return None
        if self.path is not None:
            if sweep and self.file_at_request is None:
                # Reuse only a known identity for later dirty rows.
                from d0_sqlite import _database_identity

                self.file_at_request = _database_identity(self.path)
        return self._save(pid)

    def _leave(self, pid, final):
        if self.path is None:
            return (0, 0), self._save(pid)
        try:
            debt = self._save(pid, fallback=False)
            if self.connection is not None:
                self.connection.finish_batch_pid(final=final)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            self.close()
            raise RuntimeError(f'SQLite: {error}') from error
        metrics = self.pending_bytes, self.pending_time
        self.pending_bytes = self.pending_time = 0
        return metrics, debt

    def request(self, action, args):
        pid, *arguments = args
        self.file_at_request = None
        start = perf_counter_ns()
        analysis = self._select(pid)
        if analysis is None:
            yield True, None, None
            return
        if action == 'select':
            elapsed = perf_counter_ns()-start
            size = self.selected_bytes()
            yield True, (analysis.width, size, elapsed), self._save(pid)
        elif action == 'leave':
            result, debt = self._leave(pid, *arguments)
            yield True, result, debt
        elif action == 'evaluate':
            values = _input(arguments[0], analysis.width)
            if values is not None:
                yield from self._evaluate(pid, analysis, values)
            else:
                yield True, None, None
        else:
            raise ValueError('invalid console worker operation')

    def _evaluate(self, pid, analysis, parsed):
        values, marked, sweep = parsed
        inputs = (None,) if sweep is None else range(sweep[1], sweep[2]+1)
        elapsed = 0
        pool = analysis.pool
        journal = pool._journal
        before = journal.begin_measurement()
        with self._numeric_budget(self._console_bits):
            for value in inputs:
                if sweep is not None:
                    values[sweep[0]] = value
                start = perf_counter_ns()
                result = analysis.apply(values)
                elapsed += perf_counter_ns()-start
                self._check_output_bits(result, self._console_bits)
                line = ' '.join(f'({v})' if i in marked else str(v) for i, v in enumerate(result))
                debt = self._save_evaluated(pid, pool, sweep=sweep is not None)
                if sweep is None:
                    yield True, (line, journal.end_measurement(before), elapsed), debt
                    return
                yield False, line, debt
        yield True, (journal.end_measurement(before), elapsed), None


class _Selected:
    __slots__ = ('pid', 'width')

    def __init__(self, pid, width):
        self.pid, self.width = pid, width


class _ManagedSession:
    def __init__(self, path, *, batch):
        from pid_worker import PythonWorker

        self.worker = PythonWorker('console', (None if path is None else str(path), batch))
        self.pid = self.metrics = None
        self.evaluating = self.interrupted = False

    @contextmanager
    def interrupts(self):
        def interrupt(signum, frame):
            if self.evaluating:
                self.interrupted = True
            elif callable(previous):
                previous(signum, frame)

        previous = signal.signal(signal.SIGINT, interrupt)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, previous)

    def select(self, pid):
        result = self.worker.call('select', pid)
        if result is None:
            return None
        width, *self.metrics = result
        self.pid = pid
        return _Selected(pid, width)

    def selected_bytes(self):
        return self.metrics[0]

    def select_time(self, elapsed):
        return self.metrics[1]

    @staticmethod
    def _write_evaluation(item, output):
        if item is None:
            return False
        line, size, elapsed = item
        if output is None:
            print(line, flush=True)
        else:
            output.write(line)
        _report(size, elapsed, output)
        return True

    def evaluate(self, _analysis, line, output):
        from contextlib import closing

        self.evaluating, self.interrupted = True, False
        try:
            if '-' not in line:
                seen = self._write_evaluation(
                    self.worker.call('evaluate', self.pid, line), output)
            else:
                seen = False
                elapsed = 0

                def stop(_signum, _frame):
                    self.interrupted = True

                request = self.worker.request('evaluate', self.pid, line)
                with closing(request), _console_interrupt(stop, True):
                    for item in request:
                        if isinstance(item, str):
                            if output is None:
                                print(item, flush=True)
                            else:
                                output.write(item)
                            seen = True
                        elif item is not None:
                            if len(item) == 3:
                                seen = self._write_evaluation(item, output)
                                elapsed = item[2]
                            else:
                                size, elapsed = item
                                _report(size, elapsed, output)
                        if self.interrupted:
                            break
                if self.interrupted and seen and not elapsed:
                    _report(0, 0, output)
        finally:
            self.evaluating = False
        if output is not None:
            output.flush()
        return seen

    def evaluate_many(self, rows, prompt, output):
        from contextlib import closing

        cursor = 0
        while cursor < len(rows):
            self.evaluating, self.interrupted = True, False
            requests = tuple((self.pid, line) for _, line in rows[cursor:])
            try:
                with closing(self.worker.request_many('evaluate', requests)) as replies:
                    for item in replies:
                        raw, _ = rows[cursor]
                        cursor += 1
                        output.write(prompt+raw)
                        if isinstance(item, Exception):
                            output.flush()
                            print(str(item), file=sys.stderr, flush=True)
                        else:
                            self._write_evaluation(item, output)
                            if cursor == 1:
                                output.flush()
                        if self.interrupted:
                            # As with an interrupted range, preserve the
                            # rows already published and restart the worker.
                            break
            finally:
                self.evaluating = False
                output.flush()

    def leave(self, *, final=False):
        _report(*self.worker.call('leave', self.pid, final))
        self.pid = None

    def close(self):
        self.worker.close()


def _evaluate(analysis, parsed, output=None):
    from d0_small_power import CONSOLE_BITS, LIMIT_ERROR, _INTEGER_BITS

    values, marked, sweep = parsed
    elapsed = 0
    interrupted = ran = False

    def stop(_signal, _frame):
        nonlocal interrupted
        interrupted = True

    previous = signal.signal(signal.SIGINT, stop)
    inputs = (None,) if sweep is None else range(sweep[1], sweep[2]+1)
    limit = _INTEGER_BITS.set(CONSOLE_BITS)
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
                if sum(v.bit_length() or 1 for v in result) > CONSOLE_BITS:
                    raise RuntimeError(LIMIT_ERROR)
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
        _INTEGER_BITS.reset(limit)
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
    if (codec := sys.modules.get('pid')) is not None:
        codec.clear_alphabet_cache()
    if (extended := sys.modules.get('l0_extended')) is not None:
        extended.clear_algebra_cache()
    if (engine := sys.modules.get('d0')) is not None:
        engine.clear_matrix_backend_cache()
    if (small_power := sys.modules.get('d0_small_power')) is not None:
        small_power.clear_gmp_cache()
    # Cached analyses and matrices can hold references back to their pool.
    gc.collect()


def _run_session(path, terminal, batch, can_restart):
    session = _Session(path, batch=batch is not None)
    return _session_loop(session, terminal, batch, can_restart)


def _run_managed_session(path, terminal, batch, can_restart):
    session = _ManagedSession(path, batch=batch is not None)
    return _session_loop(session, terminal, batch, can_restart)


def _session_loop(session, terminal, batch, can_restart):
    output = _BatchOutput() if batch is not None else None
    try:
        if isinstance(session, _ManagedSession):
            with session.interrupts():
                return _run_session_loop(session, terminal, batch, can_restart, output)
        return _run_session_loop(session, terminal, batch, can_restart, output)
    finally:
        try:
            if output is not None:
                output.flush()
        finally:
            session.close()


def _read_batch_line(batch):
    raw = batch.readline() or None
    return None if raw is None else raw.removesuffix('\n').removesuffix('\r')


def _can_read_ahead(batch):
    if isinstance(batch, StringIO):
        return True
    try:
        return S_ISREG(os.fstat(batch.fileno()).st_mode)
    except (AttributeError, OSError, ValueError):
        return False


def _run_session_loop(session, terminal, batch, can_restart, output):
    managed = isinstance(session, _ManagedSession)
    group_input = managed and batch is not None and _can_read_ahead(batch)
    if group_input:
        from pid_worker import BLOCK_BYTES, BLOCK_ROWS

    record_history = terminal is not None and getattr(terminal, 'tty', True)
    pids, entries = deque(maxlen=64), deque(maxlen=32)
    active = None
    no_line = object()
    buffered = no_line
    read_error = None
    while True:
        if read_error is not None:
            # Match the sequential path: the _session_loop finally handler
            # flushes the accepted prefix and closes the worker.
            raise read_error
        prompt = '0> ' if active is None else f'{active.width}> '
        try:
            if batch is None:
                raw = terminal.read(prompt, pids if active is None else entries)
            else:
                raw = _read_batch_line(batch) if buffered is no_line else buffered
                buffered = no_line
        except KeyboardInterrupt:
            if output is not None:
                output.flush()
            print(flush=True)
            continue
        line = '' if raw is None else raw.strip(_SPACE)
        if batch is not None:
            if group_input and active is not None and line and line != '0' and '-' not in line:
                # Bound serialized requests, even for very large PIDs or quoted Unicode.
                pid_bytes = 64+2*((active.pid.bit_length()+14)//15)
                size = pid_bytes+4*len(line)
                if size < BLOCK_BYTES:
                    rows = [(raw, line)]
                    while len(rows) < BLOCK_ROWS:
                        try:
                            buffered = _read_batch_line(batch)
                        except (OSError, UnicodeError) as error:
                            read_error = error
                            break
                        candidate = buffered.strip(_SPACE) if buffered is not None else ''
                        charge = pid_bytes+4*len(candidate)
                        if (not candidate or candidate == '0' or '-' in candidate
                                or size+charge >= BLOCK_BYTES):
                            break
                        rows.append((buffered, candidate))
                        size += charge
                        buffered = no_line
                    if len(rows) > 1:
                        session.evaluate_many(rows, prompt, output)
                        continue
            output.write(prompt+(raw or ''))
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
            elapsed = session.select_time(perf_counter_ns()-start) if managed else perf_counter_ns()-start
            _report(session.selected_bytes(), elapsed)
            if record_history:
                _remember(pids, str(selected))
            can_restart = True
            continue
        parsed = line if managed else _input(line, active.width)
        if parsed is None:
            continue
        try:
            evaluate = session.evaluate if managed else _evaluate
            if evaluate(active, parsed, output) and record_history:
                _remember(entries, line)
        except (OSError, ValueError, RuntimeError) as error:
            if output is not None:
                output.flush()
            print(str(error), file=sys.stderr, flush=True)
        finally:
            del parsed


def _run(path, batch=None, db_argument=None, *, managed=False):
    terminal = _Terminal() if batch is None else None
    run_session = _run_managed_session if managed else _run_session
    status = run_session(path, terminal, batch, True)
    while status is _RESTART:
        _clear_runtime_caches()
        command = '> console.py'
        if db_argument is not None:
            shown = f'"{db_argument}"' if any(c in _SPACE for c in db_argument) else db_argument
            command += f' --db {shown}'
        print(command, flush=True)
        status = run_session(path, terminal, batch, False)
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
    managed = find_spec('gmpy2') is not None
    if not managed:
        # Load the evaluator before measuring preparation or cache growth.
        import hierarchy
    if not args.batch:
        return _run(path, managed=managed)
    try:
        with open(args.batch[0], encoding='utf-8-sig', newline='\n') as batch:
            return _run(path, batch, db_argument, managed=managed)
    except (OSError, UnicodeError) as error:
        print(f'Batch: {error}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
