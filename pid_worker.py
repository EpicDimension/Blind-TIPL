"""Private Python worker transport and recoverable SQLite cache in RAM."""

from contextlib import nullcontext
import errno
import marshal
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys

from lifetime import WorkerIOTimeout, ipc_deadline, ipc_timeout, reap_worker, start_worker, watch_parent


_SIZE = struct.Struct('<I')
# The high bit marks words instead of marshal. The remaining bits give the payload size.
# A compact request starts with the PID. A compact reply carries only the final state.
_COMPACT_FLAG = 1 << 31
_COMPACT_WIDTH = 8
_COMPACT_WORDS = tuple(struct.Struct('<'+'Q'*width) for width in range(_COMPACT_WIDTH+2))
_COMPACT_PACKETS = tuple(struct.Struct('<I'+'Q'*width) for width in range(_COMPACT_WIDTH+2))
_COMPACT_BYTES = _COMPACT_WORDS[-1].size
_COMPACT_APPLY = object()
_UNREAD = object()
_CACHE_BYTES = 64 << 20
_FRAME_BYTES = 2*_CACHE_BYTES+4096
_COPY_BYTES = 64 << 10
_RECENT_ROOTS = 8
_RECENT_PID_BITS = 4096
BLOCK_ROWS = 32
BLOCK_BYTES = 1 << 20
_NO_MEMORY = 'La copia de recuperación en RAM alcanzó su límite.'
_FRAME_ERROR = 'El mensaje del trabajador supera el límite de transporte.'
_RECOVERY_REJECTED = 'recovery rejected'
_EXIT_MEMORY = 71
_EXIT_FRAME = 73
_EXIT_SERIALIZATION = 74


class WorkerStopped(RuntimeError):
    """The worker stopped before delivering a complete response."""


class WorkerOutOfMemory(WorkerStopped):
    """The Python worker reported its memory exit status."""


class _FrameRejected(ValueError):
    pass


class _FrameTooLarge(_FrameRejected):
    pass


class _RecoveryRejected(Exception):
    """The worker mutated its evaluator but could not checkpoint the change."""


def _broken_pipe(error):
    # Windows pipe writes can report EINVAL after the child closes its end.
    return (isinstance(error, BrokenPipeError)
            or (os.name == 'nt' and isinstance(error, OSError) and error.errno == errno.EINVAL))


def _stopped(error, code):
    if code == _EXIT_MEMORY:
        return WorkerOutOfMemory('El trabajador Python se quedó sin memoria.')
    if code == _EXIT_FRAME:
        return WorkerStopped(_FRAME_ERROR)
    if code == _EXIT_SERIALIZATION:
        return WorkerStopped('El trabajador no pudo serializar la respuesta.')
    return error


def _worker_memory_limit(environment=None):
    if environment is None:
        environment = os.environ
    value = environment.get('PID_WORKER_MEMORY_MB')
    if value is None:
        if environment.get('PID_TEST_SANITIZED') == '1':
            return 0
        # Linux NumPy/BLAS may reserve substantial virtual memory for its
        # threads. Use the explicit address-space ceiling there.
        return 1024 << 20 if os.name == 'nt' else 0
    if not value.isascii() or not value.isdecimal() or len(value) > 16:
        raise ValueError('invalid PID_WORKER_MEMORY_MB')
    result = int(value) << 20
    if result > sys.maxsize:
        raise ValueError('invalid PID_WORKER_MEMORY_MB')
    return result


def _limit_worker():
    if os.name == 'nt':
        return
    limit = _worker_memory_limit()
    if limit:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


def _own_worker_windows(pid, limit):
    from ctypes import Structure, WinDLL, WinError, byref, c_size_t, get_last_error, sizeof
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LARGE_INTEGER, LPCWSTR, LPVOID, ULONG

    class Basic(Structure):
        _fields_ = [('process_time', LARGE_INTEGER), ('job_time', LARGE_INTEGER),
                    ('flags', DWORD), ('min_working_set', c_size_t), ('max_working_set', c_size_t),
                    ('active_processes', DWORD), ('affinity', c_size_t),
                    ('priority', DWORD), ('scheduling', DWORD)]

    class Extended(Structure):
        _fields_ = [('basic', Basic), ('counters', LARGE_INTEGER*6),
                    ('process_memory', c_size_t), ('job_memory', c_size_t),
                    ('peak_process', c_size_t), ('peak_job', c_size_t)]

    kernel = WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (LPVOID, LPCWSTR)
    kernel.CreateJobObjectW.restype = HANDLE
    kernel.SetInformationJobObject.argtypes = (HANDLE, ULONG, LPVOID, DWORD)
    kernel.SetInformationJobObject.restype = BOOL
    kernel.AssignProcessToJobObject.argtypes = (HANDLE, HANDLE)
    kernel.AssignProcessToJobObject.restype = BOOL
    kernel.OpenProcess.argtypes = (DWORD, BOOL, DWORD)
    kernel.OpenProcess.restype = HANDLE
    kernel.CloseHandle.argtypes = (HANDLE,)
    kernel.CloseHandle.restype = BOOL

    # A non-inheritable handle owned by the supervisor guarantees that its
    # abrupt exit kills the worker, even if the worker is busy evaluating.
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise WinError(get_last_error())
    try:
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if limit:
            limits.basic.flags |= 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
            limits.process_memory = limit
        if not kernel.SetInformationJobObject(job, 9, byref(limits), sizeof(limits)):
            raise WinError(get_last_error())
        child = kernel.OpenProcess(0x0101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not child:
            raise WinError(get_last_error())
        try:
            if not kernel.AssignProcessToJobObject(job, child):
                raise WinError(get_last_error())
        finally:
            kernel.CloseHandle(child)
    except BaseException:
        kernel.CloseHandle(job)
        raise
    return lambda: kernel.CloseHandle(job)


def _marshal_payload(frame, limit):
    try:
        data = marshal.dumps(frame, 4)
    except (TypeError, ValueError) as error:
        raise _FrameRejected('El trabajador no pudo serializar el mensaje.') from error
    if len(data) > min(limit, _FRAME_BYTES):
        raise _FrameTooLarge(_FRAME_ERROR)
    return data


def _write_payload(stream, data):
    stream.write(_SIZE.pack(len(data)))
    stream.write(data)
    stream.flush()


def _send(stream, frame, limit=None):
    _write_payload(stream, _marshal_payload(frame, _FRAME_BYTES if limit is None else limit))


def _block_payload(action, rows):
    while len(rows) > 1:
        try:
            return _marshal_payload(('block', (action, rows)), BLOCK_BYTES), len(rows)
        except _FrameRejected:
            # Try a smaller prefix before attributing a rejection to one row.
            rows = rows[:len(rows)//2]
    # A standalone row may cross the batching ceiling but still fit the
    # transport. Keep the block envelope so the worker enforces row semantics.
    return _marshal_payload(('block', (action, rows)), _FRAME_BYTES), 1


def _compact_packet(words):
    width = len(words)
    size = _COMPACT_WORDS[width].size
    if size > _FRAME_BYTES:
        return None
    try:
        return _COMPACT_PACKETS[width].pack(_COMPACT_FLAG | size, *words)
    except struct.error:
        return None  # A natural number that needs more than one word stays on marshal.


def _write_packet(stream, packet):
    stream.write(packet)
    stream.flush()


def _receive(stream, compact=None):
    try:
        head = stream.read(_SIZE.size)
        if len(head) != _SIZE.size:
            raise EOFError
        size, = _SIZE.unpack(head)
        if size & _COMPACT_FLAG:
            size ^= _COMPACT_FLAG
            if compact is None or size % 8 or size > _COMPACT_BYTES or size > _FRAME_BYTES:
                raise ValueError('invalid compact worker frame length')
            data = stream.read(size)
            if len(data) != size:
                raise EOFError
            return compact(_COMPACT_WORDS[size//8].unpack(data))
        if size > _FRAME_BYTES:
            raise ValueError('invalid worker frame length')
        data = stream.read(size)
        if len(data) != size:
            raise EOFError
        return marshal.loads(data)
    except (OSError, EOFError, ValueError, TypeError) as error:
        raise WorkerStopped('El trabajador Python terminó antes de confirmar la petición.') from error


def _compact_request(words):
    if not words or not words[0]:
        raise ValueError('invalid compact apply request')
    return _COMPACT_APPLY, (words[0], words[1:])


def _compact_response(words):
    if len(words) > _COMPACT_WIDTH:
        raise ValueError('invalid compact apply response')
    return True, words, (), None, None


def _child_environment():
    environment = os.environ.copy()
    if 'OMP_NUM_THREADS' not in environment:
        if 'GOTO_NUM_THREADS' not in environment:
            environment.setdefault('OPENBLAS_NUM_THREADS', '1')
        for variable in ('MKL_NUM_THREADS', 'BLIS_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS'):
            environment.setdefault(variable, '1')
    return environment


class MemoryCache:
    """Own confirmed canonical rows outside the process that evaluates programs."""

    def __init__(self, snapshot=None):
        self._connection = None
        self.present = False
        if snapshot is not None:
            kind, data = snapshot
            connection = self.connection
            try:
                if kind == 'pages':
                    connection.deserialize(data)
                    self._configure(connection)
                elif kind == 'sql':
                    connection.executescript(data)
                else:
                    raise ValueError('invalid worker cache image')
            except BaseException:
                self.close()
                raise
            self.present = True

    @staticmethod
    def _configure(connection):
        connection.execute('PRAGMA temp_store=MEMORY')
        page_size, = connection.execute('PRAGMA page_size').fetchone()
        connection.execute(f'PRAGMA max_page_count={_CACHE_BYTES//page_size}')

    @property
    def connection(self):
        if self._connection is None:
            connection = sqlite3.connect(':memory:', isolation_level=None)
            try:
                self._configure(connection)
            except BaseException:
                connection.close()
                raise
            self._connection = connection
        return self._connection

    def _pages(self):
        connection = self.connection
        if hasattr(connection, 'serialize') and hasattr(connection, 'deserialize'):
            try:
                return connection.serialize()
            except sqlite3.Error:
                pass

    def _send_dump(self, stream):
        for statement in self.connection.iterdump():
            _send(stream, statement)
        _send(stream, None)

    def snapshot(self):
        if self.present:
            if (pages := self._pages()) is not None:
                return 'pages', pages
            return 'sql', '\n'.join(self.connection.iterdump())
        return None

    def apply(self, statements):
        if not statements:
            return
        connection = self.connection
        connection.execute('BEGIN')
        try:
            for sql, parameters in statements:
                if isinstance(parameters, list):
                    connection.executemany(sql, parameters)
                else:
                    connection.execute(sql, parameters)
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        self.present = True

    def close(self):
        connection, self._connection = self._connection, None
        self.present = False
        if connection is not None:
            connection.close()


class CacheWrites(MemoryCache):
    """Expose the worker connection to the existing incremental SQLite writer."""

    def __init__(self, snapshot=None):
        super().__init__(snapshot)
        self.pending = []
        self.changed = []
        self.bytes = 0
        self.d0_write_schema = None

    def close(self):
        self.d0_write_schema = None
        super().close()

    @property
    def in_transaction(self):
        return self._connection is not None and self._connection.in_transaction

    def checkpoint(self, writer, pool, **options):
        try:
            return writer(pool, None, _memory=self, **options)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            # SQLite can roll back its rows, but the evaluator's in-process
            # caches have already changed. Only the supervisor can restore them.
            raise _RecoveryRejected(str(error)) from error

    def _mark(self, sql, parameters):
        rows = parameters if isinstance(parameters, list) else (parameters,)
        self.bytes += len(sql)+sum(16+sum(_parameter_bytes(value) for value in row) for row in rows)
        # The schema rows are canonical and the SQL connection also enforces
        # its own page ceiling. Limit staging independently of that ceiling.
        if self.bytes > _CACHE_BYTES:
            raise RuntimeError(_NO_MEMORY)
        self.pending.append((sql, parameters))

    def execute(self, sql, parameters=()):
        connection = self.connection
        ddl = sql.startswith('CREATE ')
        if ddl:
            schema = connection.execute('PRAGMA schema_version').fetchone()
        before = connection.total_changes
        result = connection.execute(sql, parameters)
        if (connection.total_changes != before
                or ddl and connection.execute('PRAGMA schema_version').fetchone() != schema):
            self._mark(sql, parameters)
        return result

    def executemany(self, sql, parameters):
        connection = self.connection
        parameters = list(parameters)
        before = connection.total_changes
        result = connection.executemany(sql, parameters)
        if connection.total_changes != before:
            self._mark(sql, parameters)
        return result

    def commit(self):
        self.connection.commit()
        if self.pending:
            self.changed = self.pending
            self.pending = []
            self.present = True
        self.bytes = 0

    def rollback(self):
        self.connection.rollback()
        self.pending.clear()
        self.bytes = 0

    def take(self):
        statements, self.changed = self.changed, []
        return statements


def _send_start(stream, options, cache, debt, recent=()):
    if not cache.present:
        _send(stream, (options, debt, recent, 'empty', 0))
        return
    if (pages := cache._pages()) is not None:
        if len(pages) > _CACHE_BYTES:
            raise _FrameTooLarge(_NO_MEMORY)
        _send(stream, (options, debt, recent, 'pages', len(pages)))
        view = memoryview(pages)
        for begin in range(0, len(view), _COPY_BYTES):
            stream.write(view[begin:begin+_COPY_BYTES])
        stream.flush()
        return
    _send(stream, (options, debt, recent, 'sql', 0))
    cache._send_dump(stream)


def _read_cache(stream, kind, size):
    if kind == 'pages' and type(size) is int and 0 < size <= _CACHE_BYTES:
        data = bytearray(size)
        view = memoryview(data)
        offset = 0
        while offset < size:
            read = stream.readinto(view[offset:offset+_COPY_BYTES])
            if not read:
                raise WorkerStopped('Imagen de recuperación incompleta.')
            offset += read
        return CacheWrites(('pages', data))
    if kind == 'empty' and size == 0:
        return CacheWrites()
    if kind == 'sql' and size == 0:
        cache = CacheWrites()
        try:
            while (statement := _receive(stream)) is not None:
                cache.connection.execute(statement)
            if cache.in_transaction:
                raise WorkerStopped('Imagen de recuperación sin confirmar.')
            cache.present = True
            return cache
        except BaseException:
            cache.close()
            raise
    raise WorkerStopped('Imagen de recuperación inválida.')


def _parameter_bytes(value):
    if isinstance(value, bytes):
        return 8+len(value)
    if isinstance(value, str):
        return 8+4*len(value)
    return 16  # SQLite integer, floating point, or NULL.


class PythonWorker:
    """One subprocess per active session, restarted only on a subsequent request."""

    def __init__(self, service, options, *, timeout=None):
        self._timeout = ipc_timeout(timeout)
        self.service = service
        self.options = options
        self._recovery = MemoryCache(), set()
        self._disk = service == 'console' and options[0] is not None
        self._recent = ()
        self.process = None
        self._close_job = None

    @property
    def cache(self):
        return self._recovery[0]

    @property
    def pending_disk(self):
        return self._recovery[1]

    def _start(self):
        windows = os.name == 'nt'
        options = ({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | (
            subprocess.CREATE_NO_WINDOW if self.service == 'console' and self.options[1] else 0)} if windows
                   else {'start_new_session': True})
        environment = _child_environment()
        limit = _worker_memory_limit(environment)
        args = [sys.executable, '-B', str(Path(__file__).resolve()), self.service]
        if sys.platform == 'linux':
            args.append(str(os.getpid()))
        self.process = start_worker(
            subprocess.Popen, args,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment, **options,
        )
        try:
            if windows:
                # The worker waits for startup data before loading its service.
                self._close_job = _own_worker_windows(self.process.pid, limit)
            if self._timeout is None:
                self._handshake()
            else:
                with ipc_deadline(self.process, self._timeout):
                    self._handshake()
        except (WorkerStopped, OSError) as error:
            graceful = _broken_pipe(error) or (isinstance(error, WorkerStopped) and error.__cause__ is not None)
            failure = _stopped(error, self.drop(graceful=graceful))
            if failure is error:
                raise
            raise failure from error
        except _FrameRejected as error:
            self.drop()
            raise WorkerStopped(str(error)) from error
        except BaseException:
            self.drop()
            raise

    def _handshake(self):
        _send_start(self.process.stdin, self.options, self.cache, tuple(self.pending_disk), self._recent)
        if _receive(self.process.stdout) != 'ready':
            raise WorkerStopped('El trabajador Python no pudo inicializarse.')

    def _accept_cache(self, statements, debt):
        if debt is not None and not isinstance(debt, tuple):
            # Keep a releasable claim even if Ctrl+C reaches the parent just
            # after SQLite commits. A failed transaction removes the claim.
            cache, previous = self._recovery
            self._recovery = cache, previous | {debt}
        else:
            previous = None
        if statements:
            try:
                self.cache.apply(statements)
            except sqlite3.Error as error:
                if previous is not None:
                    self._recovery = self.cache, previous
                raise WorkerStopped(f'La copia de recuperación no se confirmó: {error}') from error
            except MemoryError as error:
                if previous is not None:
                    self._recovery = self.cache, previous
                raise WorkerStopped('La copia de recuperación se quedó sin memoria.') from error
        if isinstance(debt, tuple):
            cache, pending = self._recovery
            pending = pending.difference(debt)
            if self._disk and not pending:
                self._recovery = MemoryCache(), pending
                cache.close()
            else:
                self._recovery = cache, pending

    def _submit(self, action, args, compact=False):
        if self.process is None:
            self._start()
        if compact:
            pid, values = args
            if type(pid) is int and pid > 0 and type(values) is tuple and len(values) <= _COMPACT_WIDTH:
                packet = _compact_packet((pid, *values))
                if packet is not None:
                    _write_packet(self.process.stdin, packet)
                    return True
        _send(self.process.stdin, (action, args))
        return False

    def _timed_reply(self, submit=None, *args):
        if self.process is None:
            self._start()
        with ipc_deadline(self.process, self._timeout):
            compact = submit(*args) if submit is not None else False
            message = _receive(self.process.stdout, _compact_response if compact else None)
        return self._reply(message)

    def _reply(self, message=_UNREAD, *, compact=False):
        if message is _UNREAD:
            message = _receive(self.process.stdout, _compact_response if compact else None)
        if (not isinstance(message, tuple) or len(message) != 5
                or type(message[0]) is not bool
                or (message[4] is not None and not isinstance(message[4], str))):
            if (isinstance(message, tuple) and len(message) == 2
                    and message[0] == _RECOVERY_REJECTED and isinstance(message[1], str)):
                raise WorkerStopped(f'La copia de recuperación no se confirmó: {message[1]}')
            raise WorkerStopped('Respuesta inválida del trabajador Python.')
        final, value, statements, debt, error = message
        if statements or debt is not None:
            self._accept_cache(statements, debt)
        return final, value, error

    def _remember_root(self, pid):
        recent = self._recent
        if (self._disk or recent and pid == recent[0] or type(pid) is not int or
                pid <= 0 or pid.bit_length() > _RECENT_PID_BITS):
            return
        self._recent = (pid, *(root for root in recent if root != pid))[:_RECENT_ROOTS]

    def _failure(self, error):
        graceful = isinstance(error, WorkerStopped) or _broken_pipe(error)
        failure = _stopped(error, self.drop(graceful=graceful))
        if isinstance(failure, WorkerStopped):
            return failure
        if isinstance(error, WorkerIOTimeout):
            return WorkerStopped(str(error))
        return WorkerStopped('La petición del trabajador Python quedó sin confirmar.')

    def call(self, action, *args):
        """Accept one final response, including its recovery data, before returning."""
        try:
            compact = self.service == 'compiler' and action == 'apply'
            if self._timeout is None:
                compact = self._submit(action, args, compact=compact)
                final, value, error = self._reply(compact=True) if compact else self._reply()
            else:
                final, value, error = self._timed_reply(self._submit, action, args, compact)
            if not final:
                raise WorkerStopped('Se esperaba una respuesta final del trabajador Python.')
        except (WorkerStopped, OSError, sqlite3.Error, MemoryError) as exc:
            failure = self._failure(exc)
            if failure is exc:
                raise
            raise failure from exc
        except KeyboardInterrupt:
            self.drop()
            raise
        if error is not None:
            raise RuntimeError(error)
        if value is not None and action in ('select', 'select_decimal', 'apply'):
            self._remember_root(value[0] if action == 'select_decimal' else args[0])
        return value

    def request(self, action, *args):
        accepted_final = False
        try:
            if self._timeout is None:
                self._submit(action, args)
                reply = self._reply
                response = reply()
            else:
                reply = self._timed_reply
                response = reply(self._submit, action, args)
            while True:
                accepted_final, value, error = response
                if error is not None:
                    raise RuntimeError(error)
                if accepted_final and value is not None and action in ('select', 'select_decimal', 'apply'):
                    self._remember_root(value[0] if action == 'select_decimal' else args[0])
                yield value
                if accepted_final:
                    return
                response = reply()
        except (WorkerStopped, OSError, sqlite3.Error, MemoryError) as exc:
            failure = self._failure(exc)
            if failure is exc:
                raise
            raise failure from exc
        except (KeyboardInterrupt, GeneratorExit):
            if not accepted_final:
                self.drop()
            raise

    def request_many(self, action, rows, cancelled=None):
        """Yield one accepted value or exception per row, in input order."""
        if not 0 < len(rows) <= BLOCK_ROWS:
            raise ValueError('invalid Python worker block size')
        cursor = submitted = 0
        try:
            while cursor < len(rows):
                try:
                    data, count = _block_payload(action, rows[cursor:])
                except _FrameRejected as error:
                    # This row cannot be sent even by itself. Nothing was
                    # submitted, so preserve the worker and move to the next.
                    rejection = type(error)(str(error))
                else:
                    rejection = None
                if rejection is not None:
                    cursor += 1
                    yield rejection
                    continue
                if self.process is None:
                    try:
                        try:
                            self._start()
                        except (WorkerStopped, OSError):
                            if cancelled is not None and cancelled():
                                raise
                            # No block reached stdin. Give the same rows one
                            # replacement handshake before assigning a failure.
                            self._start()
                    except ValueError as exc:
                        # Invalid startup options affect this row without
                        # submitting anything to a worker.
                        cursor += 1
                        yield exc
                        continue
                    except (WorkerStopped, OSError, sqlite3.Error, MemoryError) as exc:
                        cursor += 1
                        yield self._failure(exc)
                        continue
                submitted = cursor+count
                try:
                    timeout = self._timeout
                    if timeout is None:
                        _write_payload(self.process.stdin, data)
                        del data
                    while cursor < submitted:
                        if timeout is None:
                            final, value, error = self._reply()
                        else:
                            with ipc_deadline(self.process, timeout):
                                if cursor == submitted-count:
                                    _write_payload(self.process.stdin, data)
                                    del data
                                message = _receive(self.process.stdout)
                            final, value, error = self._reply(message)
                        if not final:
                            raise WorkerStopped('Se esperaba una respuesta final del trabajador Python.')
                        if error is None and value is not None and action == 'apply':
                            self._remember_root(rows[cursor][0])
                        cursor += 1
                        yield RuntimeError(error) if error is not None else value
                except (WorkerStopped, OSError, sqlite3.Error, MemoryError) as exc:
                    # The row with the lost response is consumed once. Only
                    # the subsequent inputs may be sent to the replacement.
                    cursor += 1
                    submitted = cursor
                    yield self._failure(exc)
        except (KeyboardInterrupt, GeneratorExit):
            if cursor < submitted:
                self.drop()
            raise

    def drop(self, *, graceful=False):
        process, self.process = self.process, None
        close_job, self._close_job = self._close_job, None
        try:
            if process is not None:
                return reap_worker(process, force=not graceful)
        finally:
            if close_job is not None:
                close_job()

    def close(self):
        self.drop(graceful=True)
        self.cache.close()


def _run_request(service, handler, memory, output, action, args, *, continuation=False):
    try:
        if action is _COMPACT_APPLY:
            value = handler.apply(*args)
            statements = memory.take()
            # Cache updates and widened results travel with the same completed
            # evaluation in the ordinary format.
            packet = None if statements else _compact_packet(value)
            if packet is None:
                _send(output, (True, value, statements, None, None))
            else:
                _write_packet(output, packet)
            return
        replies = (handler.request(action, args, continuation=True) if continuation
                   else handler.request(action, args))
        for final, value, debt in replies:
            _send(output, (final, value, memory.take(), debt, None))
            if service == 'console' and isinstance(debt, tuple):
                handler.confirm_recovery_debt()
    except (_FrameRejected, _RecoveryRejected, MemoryError):
        raise
    except (ValueError, RuntimeError, sqlite3.Error, OSError) as error:
        _send(output, (True, None, memory.take(), None, str(error)))


def _run_block(service, handler, memory, output, action, rows):
    for index, row in enumerate(rows):
        _run_request(service, handler, memory, output, action, row,
                     continuation=service == 'console' and index > 0)


def _serve(service, handler, memory, source, output):
    compact = _compact_request if service == 'compiler' else None
    while True:
        try:
            action, args = _receive(source, compact)
        except WorkerStopped:
            return
        except MemoryError:
            os._exit(_EXIT_MEMORY)
        try:
            if action == 'block':
                kind, rows = args
                expected = 'evaluate' if service == 'console' else 'apply'
                if (kind != expected or not 0 < len(rows) <= BLOCK_ROWS
                        or (kind == 'evaluate' and any('-' in row[1] for row in rows))):
                    raise _FrameRejected('invalid Python worker block')
                _run_block(service, handler, memory, output, kind, rows)
            else:
                _run_request(service, handler, memory, output, action, args)
        except _RecoveryRejected as error:
            _send(output, (_RECOVERY_REJECTED, str(error)))
            return
        except _FrameTooLarge:
            # The worker may already have committed its local SQLite
            # image. Resume from the supervisor's last confirmed image.
            os._exit(_EXIT_FRAME)
        except _FrameRejected:
            os._exit(_EXIT_SERIALIZATION)
        except MemoryError:
            os._exit(_EXIT_MEMORY)
        finally:
            del args
            rows = None


def _main(service):
    try:
        _limit_worker()
        options, disk, recent, kind, size = _receive(sys.stdin.buffer)
        memory = _read_cache(sys.stdin.buffer, kind, size)
    except WorkerStopped:
        return
    except MemoryError:
        os._exit(_EXIT_MEMORY)
    handler = None
    try:
        scope = nullcontext()
        if service == 'console':
            from console import _ConsoleWorker
            handler = _ConsoleWorker(options, memory, set(disk), recent)
        elif service == 'compiler':
            from compiler.backends import _CompilerWorker
            from pid import instruction_budget

            handler = _CompilerWorker(options, memory, recent)
            scope = instruction_budget(options[0])
        else:
            raise ValueError('invalid Python worker service')
        del recent, disk
        _send(sys.stdout.buffer, 'ready')
        with scope:
            _serve(service, handler, memory, sys.stdin.buffer, sys.stdout.buffer)
    except MemoryError:
        os._exit(_EXIT_MEMORY)
    finally:
        if service == 'console' and handler is not None:
            handler.close()
        memory.close()


if __name__ == '__main__':
    if sys.platform == 'linux' and len(sys.argv) == 3:
        watch_parent(int(sys.argv[2]))
    if hasattr(sys, 'set_int_max_str_digits'):
        sys.set_int_max_str_digits(0)
    _main(sys.argv[1])
