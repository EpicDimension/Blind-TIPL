"""Optional execution adapters for compiled PID programs."""

from contextlib import contextmanager
from importlib.util import find_spec
import json
from itertools import chain, groupby
from pathlib import Path
from struct import Struct, error as StructError
import subprocess
from threading import Thread
from weakref import finalize

from pid import DEFAULT_MAX_INSTRUCTIONS, instruction_budget
from lifetime import WorkerIOTimeout, ipc_deadline, ipc_timeout, reap_worker

from .decimal_io import _natural, format_decimal, parse_decimal


_DEFAULT_BITS = 1 << 20
_DEFAULT_METADATA_BITS = 1 << 20
_DEFAULT_STATE_BITS = 1 << 20
_MAX_WIDTH = 1 << 18
# Compiler wire v1. The frame length excludes its four-byte prefix.
_WIRE_WIDTH = 8
# Leave room for the supervisor's recovery envelope.
_WIRE_MAX_BYTES = (128 << 20)-64
_REQUEST_PAYLOAD_BYTES = 4 << 20
_BOUNDED_WIRE_BYTES = _REQUEST_PAYLOAD_BYTES + 1  # Include the tag.
_WIRE_SIZE = Struct("<I")
_WIRE_WIDE_APPLY = Struct("<IBQB")
_WIRE_APPLY = tuple(Struct("<IB" + "Q"*(width+1)) for width in range(_WIRE_WIDTH+1))
_WIRE_STATE = tuple(Struct("<" + "Q"*width) for width in range(_WIRE_WIDTH+1))
# Compiler batch v1 shares the outer framing. Each row has its own tag and size.
_WIRE_BATCH = Struct("<IBQIB")
_WIRE_BATCH_ROW = Struct("<IB")
_WIRE_PROJECT = Struct("<IBQII")
_PROJECT_MIN_OMITTED_BYTES = 1024


def _response_integer(text):
    if text.startswith("-"):
        return -parse_decimal(text[1:])
    return parse_decimal(text)


class EvaluationError(RuntimeError):
    """The requested engine could not evaluate a compiled program."""

    _source_location = None

    def _at_source(self, token):
        self.source_name, self.line, self.column = token.source_name, token.line, token.column
        self._source_location = token.location

    def __str__(self):
        message = super().__str__()
        return message if self._source_location is None else f"{self._source_location}: {message}"


class WorkerExited(EvaluationError):
    """The worker session stopped before completing a request."""


class WorkerMemoryError(EvaluationError):
    """A worker ran out of memory during a request."""


class CacheDataRejected(EvaluationError):
    """A native load rejected the contents of a recognized cache record."""


def _pack_apply(identifier, values, max_bytes):
    width = len(values)
    layout = _WIRE_APPLY[width]
    try:
        return layout.pack(layout.size-4, ord("U"), identifier, *values)
    except StructError:
        sizes = tuple((value.bit_length()+7)//8 for value in values)
        size = _WIRE_WIDE_APPLY.size-4+4*width+sum(sizes)
        if size > max_bytes:
            raise EvaluationError("La entrada supera el límite de transporte de GMP.")
        packet = bytearray(_WIRE_WIDE_APPLY.pack(size, ord("L"), identifier, width))
        for value, length in zip(values, sizes):
            packet.extend(_WIRE_SIZE.pack(length))
            packet.extend(value.to_bytes(length, "little"))
        return packet


def _check_input(pid, values):
    if not _natural(pid) or pid == 0:
        raise EvaluationError("El PID debe ser un entero positivo.")
    if not all(map(_natural, values)):
        raise EvaluationError("Los valores iniciales deben ser enteros no negativos.")


def _check_output(values, width, engine):
    if not isinstance(values, (tuple, list)) or len(values) != width or not all(map(_natural, values)):
        raise EvaluationError(f"{engine} devolvió un vector de estado inválido.")
    return tuple(values)


def _budget(max_instructions, max_bits):
    if (max_instructions is None) != (max_bits is None):
        raise ValueError("disable both evaluation limits together")
    for value in (max_instructions, max_bits):
        if value is not None and (type(value) is not int or value < 1):
            raise ValueError("evaluation limits must be positive integers")


def _state_fits(values, max_bits, *, zeros=0):
    # A larger explicit quota must permit at least one full-sized coordinate.
    remaining = max(_DEFAULT_STATE_BITS, max_bits)-zeros
    for value in values:
        bits = value.bit_length() or 1
        if bits > max_bits or bits > remaining:
            return False
        remaining -= bits
    return remaining >= 0


def _check_input_size(width, values, max_bits, *, pid=None, zeros=0):
    if max_bits is not None and (width > _MAX_WIDTH
                                 or (pid is not None
                                     and pid.bit_length() > max(_DEFAULT_METADATA_BITS, max_bits))
                                 or not _state_fits(values, max_bits, zeros=zeros)):
        raise EvaluationError("La entrada supera el presupuesto del intérprete.")


def _check_size(pid, values, max_bits):
    _check_input_size(len(values), values, max_bits, pid=pid)


def _check_compiled_input(width, constants, max_bits, *, pid=None):
    values = tuple(value for _, value in constants)
    if not all(map(_natural, values)):
        raise EvaluationError("Los valores iniciales deben ser enteros no negativos.")
    _check_input_size(width, values, max_bits, pid=pid, zeros=width-len(values))


def _check_result_size(values, max_bits):
    if max_bits is not None and not _state_fits(values, max_bits):
        raise EvaluationError("El resultado supera el presupuesto del intérprete.")


def _checked_rows(requests, max_bits):
    for pid, values in requests:
        values = tuple(values)
        try:
            _check_input(pid, values)
            _check_size(pid, values, max_bits)
        except EvaluationError as error:
            yield pid, error
        else:
            yield pid, values


def _bounded_blocks(rows, charge):
    from pid_worker import BLOCK_BYTES, BLOCK_ROWS

    block = []
    occupied = 32  # Top-level message metadata.
    for row in rows:
        size = charge(row)
        if block and (len(block) == BLOCK_ROWS or occupied+size > BLOCK_BYTES):
            yield block
            block = []
            occupied = 32
        block.append(row)
        occupied += size
    if block:
        yield block


def _text_apply_blocks(rows):
    def charge(values):
        # Decimal digits are <= bit_length for nonnegative operands.
        return 128+sum(1+max(1, value.bit_length()) for value in values)

    return _bounded_blocks(rows, charge)


def _batch_layout(width):
    return _WIRE_STATE[width] if width <= _WIRE_WIDTH else Struct(f"<{width}Q")


def _binary_blocks(rows, width, max_bytes, max_rows):
    header = _WIRE_BATCH.size-_WIRE_SIZE.size
    compact_size = 1+width*8
    wide_size = 1+width*_WIRE_SIZE.size
    payload_limit = max_bytes-header-_WIRE_SIZE.size
    plan = []
    occupied = header
    for values in rows:
        lengths = None
        size = compact_size
        if size > payload_limit or any(value.bit_length() > 64 for value in values):
            size = wide_size
            if size <= payload_limit:
                lengths = tuple((value.bit_length()+7)//8 for value in values)
                size += sum(lengths)
        row_bytes = _WIRE_SIZE.size+size
        if plan and (occupied+row_bytes > max_bytes or len(plan) == max_rows):
            yield plan
            plan = []
            occupied = header
        if size > payload_limit:
            # The block cap is independent of the limit of a single apply.
            yield [(values, 0, None)]
        else:
            plan.append((values, size, lengths))
            occupied += row_bytes
    if plan:
        yield plan


def _pack_binary_block(identifier, width, rows):
    total = _WIRE_BATCH.size+sum(_WIRE_SIZE.size+size for _, size, _ in rows)
    packet = bytearray(total)
    _WIRE_BATCH.pack_into(packet, 0, total-_WIRE_SIZE.size, ord('B'), identifier, width, len(rows))
    layout = _batch_layout(width)
    cursor = _WIRE_BATCH.size
    for values, size, lengths in rows:
        _WIRE_BATCH_ROW.pack_into(packet, cursor, size, ord('U') if lengths is None else ord('L'))
        cursor += _WIRE_BATCH_ROW.size
        if lengths is None:
            layout.pack_into(packet, cursor, *values)
            cursor += layout.size
        else:
            for length, value in zip(lengths, values):
                _WIRE_SIZE.pack_into(packet, cursor, length)
                cursor += _WIRE_SIZE.size
                end = cursor+length
                packet[cursor:end] = value.to_bytes(length, 'little')
                cursor = end
    return packet


def _pack_projected(identifier, values, indices, max_bytes):
    width = len(values)
    lengths = None
    if any(value.bit_length() > 64 for value in values):
        lengths = tuple((value.bit_length()+7)//8 for value in values)
    operands = 8*width if lengths is None else 4*width+sum(lengths)
    tag_at = _WIRE_PROJECT.size+4*len(indices)
    size = tag_at+1+operands
    if size-_WIRE_SIZE.size > max_bytes:
        return None
    packet = bytearray(size)
    _WIRE_PROJECT.pack_into(packet, 0, size-_WIRE_SIZE.size, ord('P'), identifier, width, len(indices))
    for offset, at in enumerate(indices):
        _WIRE_SIZE.pack_into(packet, _WIRE_PROJECT.size+4*offset, at)
    packet[tag_at] = ord('U') if lengths is None else ord('L')
    cursor = tag_at+1
    if lengths is None:
        _batch_layout(width).pack_into(packet, cursor, *values)
    else:
        for length, value in zip(lengths, values):
            _WIRE_SIZE.pack_into(packet, cursor, length)
            cursor += 4
            packet[cursor:cursor+length] = value.to_bytes(length, 'little')
            cursor += length
    return packet


def _unpack_magnitudes(data, cursor, width):
    values = []
    total = len(data)
    unpack_size = _WIRE_SIZE.unpack_from
    from_bytes = int.from_bytes
    for _ in range(width):
        if total-cursor < _WIRE_SIZE.size:
            return None
        size, = unpack_size(data, cursor)
        cursor += _WIRE_SIZE.size
        end = cursor+size
        if end > total or size and data[end-1] == 0:
            return None
        values.append(from_bytes(data[cursor:end], 'little'))
        cursor = end
    return tuple(values) if cursor == total else None


class PythonEvaluator:
    """Evaluate one root pass using a reusable Python engine pool.

    The optional timeout is in seconds per subprocess frame.
    """

    def __init__(self, *, max_instructions=DEFAULT_MAX_INSTRUCTIONS, max_bits=_DEFAULT_BITS,
                 isolated=None, timeout=None):
        _budget(max_instructions, max_bits)
        self.max_instructions = max_instructions
        self.max_bits = max_bits
        self.timeout = ipc_timeout(timeout)
        self._pool = None
        self._worker = None
        self._worker_close = None
        if isolated is None:
            isolated = self.timeout is not None or find_spec("gmpy2") is not None
        if self.timeout is not None and not isolated:
            raise ValueError("IPC timeout requires an isolated Python worker")
        self._isolated = isolated

    def close(self):
        self._pool = None
        if self._worker_close is not None:
            self._worker_close()
            self._worker_close = self._worker = None

    @contextmanager
    def session(self):
        try:
            yield self
        finally:
            self.close()

    def _check_compiled_input(self, width, constants, *, pid=None):
        _check_compiled_input(width, constants, self.max_bits, pid=pid)

    def apply(self, pid: int, values: tuple[int, ...]) -> tuple[int, ...]:
        _check_input(pid, values)
        _check_size(pid, values, self.max_bits)
        if self._isolated:
            from pid_worker import WorkerOutOfMemory, WorkerStopped

            try:
                result = self._get_worker().call("apply", pid, tuple(values))
                return _check_output(result, len(values), "Python")
            except WorkerOutOfMemory as error:
                raise WorkerMemoryError(f"Python: {error}") from error
            except WorkerStopped as error:
                raise WorkerExited(f"Python: {error}") from error
            except (ValueError, RuntimeError) as error:
                raise EvaluationError(f"Python: {error}") from error
        return self._apply(pid, values)

    def _get_worker(self):
        from pid_worker import PythonWorker

        if self._worker is None:
            self._worker = PythonWorker("compiler", (self.max_instructions, self.max_bits),
                                        timeout=self.timeout)
            self._worker_close = finalize(self, self._worker.close)
        return self._worker

    def apply_many(self, requests):
        """Yield a state or EvaluationError for each independent (PID, values) pair."""
        from contextlib import closing
        from pid_worker import WorkerOutOfMemory, WorkerStopped

        def charge(row):
            pid, values = row
            return 32+sum(12+2*((value.bit_length()+14)//15) for value in (pid, *values))

        rows = _checked_rows(requests, self.max_bits)
        for valid, group in groupby(rows, key=lambda row: not isinstance(row[1], EvaluationError)):
            if not valid:
                for _, error in group:
                    yield error
                continue
            if not self._isolated:
                for pid, values in group:
                    try:
                        yield self._apply(pid, values)
                    except EvaluationError as error:
                        yield error
                continue
            for block in _bounded_blocks(group, charge):
                if len(block) == 1:
                    try:
                        yield self.apply(*block[0])
                    except EvaluationError as error:
                        yield error
                    continue
                with closing(self._get_worker().request_many('apply', block)) as results:
                    for (_, values), result in zip(block, results):
                        if isinstance(result, WorkerOutOfMemory):
                            yield WorkerMemoryError(f"Python: {result}")
                        elif isinstance(result, WorkerStopped):
                            yield WorkerExited(f"Python: {result}")
                        elif isinstance(result, Exception):
                            yield EvaluationError(f"Python: {result}")
                        else:
                            try:
                                state = _check_output(result, len(values), "Python")
                            except EvaluationError as error:
                                yield error
                            else:
                                yield state

    def _apply(self, pid, values):
        try:
            from d0_small_power import MATRIX_BITS, numeric_budget

            if self._pool is None:
                from d0 import Pool

                self._pool = Pool()
            with (instruction_budget(self.max_instructions),
                  numeric_budget(self.max_bits or 0, aggregate_bits=MATRIX_BITS)):
                state = self._pool.analyze(pid).apply(values, 1)
        except (ImportError, TypeError, ValueError, ArithmeticError, RuntimeError) as error:
            raise EvaluationError(f"Python: {error}") from error
        result = _check_output(state, len(values), "Python")
        _check_result_size(result, self.max_bits)
        return result


class _CompilerWorker:
    def __init__(self, options, memory, recent=()):
        self.memory = memory
        _budget(*options)
        self.max_bits = options[1]
        from d0 import Pool
        from d0_journal import Journal
        from d0_sqlite import checkpoint, checkpoint_pending
        from pid import Limits

        self.checkpoint = checkpoint
        self.checkpoint_pending = checkpoint_pending
        self.pool = Pool()
        self.pool._journal = Journal(True)
        self.limits = Limits()
        self.recent = recent
        self.restoring = memory.present
        self.resident = {}

    def _recover(self, pid):
        if pid in self.resident:
            return self.resident[pid]
        from d0_journal import Journal
        from d0_sqlite import recover_recent

        recent, self.recent = self.recent, ()
        pool = recover_recent(self.memory, pid, recent, self.limits)
        if pool is not None and (pid, self.limits) in pool._analyses:
            pool._journal = Journal(True)
            pool._journal.database = pool._checkpoint_database
            pool._journal.runtime_saved = getattr(pool, '_checkpoint_runtime', False)
            for root, limits in pool._analyses:
                if limits == self.limits:
                    self.resident.setdefault(root, pool)
            return pool
        self.resident[pid] = self.pool
        return self.pool

    def apply(self, pid, values):
        from d0_small_power import MATRIX_BITS, numeric_budget

        pool = self._recover(pid) if self.restoring else self.pool
        bits = self.max_bits
        try:
            with numeric_budget(bits or 0, aggregate_bits=MATRIX_BITS):
                analysis = pool._analyses.get((pid, self.limits))
                if analysis is None:
                    analysis = pool.analyze(pid, self.limits)
                state = analysis.apply(values, 1)
        except (ImportError, TypeError, ValueError, ArithmeticError, RuntimeError) as error:
            raise EvaluationError(str(error)) from error
        result = _check_output(state, len(values), "Python")
        _check_result_size(result, bits)
        if self.checkpoint_pending(pool):
            self.memory.checkpoint(self.checkpoint, pool)
        return result

    def request(self, action, args):
        if action != "apply":
            raise ValueError("invalid Python compiler operation")
        yield True, self.apply(*args), None


class GmpEvaluator:
    """Evaluate one root pass via the technical protocol of a GMP engine.

    The optional timeout is in seconds per IPC frame (or legacy line).
    """

    _creationflags = 0

    def __init__(self, executable, *, max_instructions=DEFAULT_MAX_INSTRUCTIONS, max_bits=_DEFAULT_BITS,
                 timeout=None):
        _budget(max_instructions, max_bits)
        self.executable = Path(executable).expanduser().resolve()
        self.max_instructions = max_instructions
        self.max_bits = max_bits
        self.timeout = ipc_timeout(timeout)
        self._process = None
        self._diagnostics = None
        self._in_session = False
        self._analyses = {}
        self._batch_supported = None
        self._binary_batch = None
        self._projection_supported = None

    def _command_line(self):
        options = []
        if self.max_bits is None:
            options.append("--unbounded")
        else:
            if self.max_bits != _DEFAULT_BITS:
                options.extend(("--max-bits", format_decimal(self.max_bits)))
            if self.max_instructions != DEFAULT_MAX_INSTRUCTIONS:
                options.extend(("--max-instructions", format_decimal(self.max_instructions)))
        return [str(self.executable), *options, "--batch"]

    @staticmethod
    def _request(process, command, operation):
        GmpEvaluator._send_request(process, command, operation)
        return GmpEvaluator._read_reply(process, operation)

    @staticmethod
    def _send_request(process, command, operation, *, block=False):
        wire = command.encode("utf-8", "replace")
        payload_limit = getattr(process, "_pid_request_payload_limit", None)
        if payload_limit is not None and len(wire) > payload_limit:
            raise EvaluationError("La entrada supera el límite de transporte de GMP.")
        if getattr(process, "_pid_compiler_wire", False):
            size = len(wire)+1
            if size > _WIRE_MAX_BYTES:
                raise EvaluationError("La entrada supera el límite de transporte de GMP.")
            data = _WIRE_SIZE.pack(size) + (b"M" if block else b"T") + wire
        else:
            data = wire+b"\n"
        GmpEvaluator._send_bytes(process, data, operation)

    @staticmethod
    def _transfer(process, operation, action, *args):
        timeout = getattr(process, "_pid_io_timeout", None)
        if timeout is None:
            return action(*args)
        try:
            with ipc_deadline(process, timeout):
                return action(*args)
        except WorkerIOTimeout as error:
            raise WorkerExited(f"Se agotó el plazo de comunicación con GMP durante {operation}.") from error

    @staticmethod
    def _write_packet(stream, data):
        stream.write(data)
        stream.flush()

    @staticmethod
    def _send_bytes(process, data, operation):
        try:
            GmpEvaluator._transfer(process, operation, GmpEvaluator._write_packet, process.stdin, data)
        except (OSError, ValueError) as error:
            raise WorkerExited(f"GMP terminó durante {operation}.") from error

    @staticmethod
    def _take_frame(stream):
        header = stream.read(_WIRE_SIZE.size)
        if len(header) != _WIRE_SIZE.size:
            raise EOFError
        size, = _WIRE_SIZE.unpack(header)
        if not 0 < size <= _WIRE_MAX_BYTES:
            raise ValueError("invalid GMP frame length")
        data = stream.read(size)
        if len(data) != size:
            raise EOFError
        return data

    @staticmethod
    def _read_frame(process, operation):
        try:
            return GmpEvaluator._transfer(process, operation, GmpEvaluator._take_frame, process.stdout)
        except (OSError, EOFError, ValueError, MemoryError) as error:
            raise WorkerExited(f"GMP terminó durante {operation}.") from error

    @staticmethod
    def _read_line(process, operation):
        try:
            line = GmpEvaluator._transfer(process, operation, process.stdout.readline)
        except (OSError, ValueError) as error:
            raise WorkerExited(f"GMP terminó durante {operation}.") from error
        if not line.endswith(b"\n" if isinstance(line, bytes) else "\n"):
            raise WorkerExited(f"GMP terminó durante {operation}.")
        return line

    @staticmethod
    def _decode_reply(line, operation):
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        try:
            try:
                response = json.loads(line)
            except json.JSONDecodeError:
                raise
            except ValueError:
                # CPython caps built-in decimal conversion. The private
                # fallback keeps large integers exact without changing that cap.
                response = json.loads(line, parse_int=_response_integer)
        except ValueError as error:
            raise WorkerExited(f"Respuesta inválida de GMP durante {operation}: {line[:200].strip()}") from error
        if not isinstance(response, dict):
            raise WorkerExited(f"Respuesta inválida de GMP durante {operation}.")
        if "error" in response:
            error = response["error"]
            if error == "GMP worker ran out of memory":
                raise WorkerMemoryError(f"GMP ({operation}): {error}")
            if (operation in ("load", "loadselected", "loadselectedlearned")
                    and response.get("error_kind") == "invalid_cache_data"):
                raise CacheDataRejected(f"GMP ({operation}): {error}")
            if error == "compiler result bit budget exceeded":
                raise EvaluationError("El resultado supera el presupuesto del intérprete.")
            # Older supervisors put the fatal recovery limit in the error
            # text, including on uncertain saves and batch preparation.
            legacy = (error.removeprefix("cannot prepare GMP batch: ")
                           .removesuffix("; the SQLite save may have committed")
                      if isinstance(error, str) else None)
            if (response.get("error_kind") in ("recovery_journal_full", "recovery_identifier_limit")
                    or legacy in ("GMP recovery journal is full", "GMP recovery identifier limit exceeded")):
                raise WorkerExited(f"GMP ({operation}): {error}")
            raise EvaluationError(f"GMP ({operation}): {error}")
        return response

    @staticmethod
    def _read_control(process, operation):
        if getattr(process, "_pid_compiler_wire", False):
            data = GmpEvaluator._read_frame(process, operation)
            if data[0] != ord("J"):
                raise WorkerExited(f"Respuesta inválida de GMP durante {operation}.")
            return data[1:]
        return GmpEvaluator._read_line(process, operation)

    @staticmethod
    def _read_reply(process, operation):
        line = GmpEvaluator._read_control(process, operation)
        return GmpEvaluator._decode_reply(line, operation)

    @staticmethod
    def _read_binary_state(process, operation, width):
        data = GmpEvaluator._read_frame(process, operation)
        tag = data[0]
        if tag == ord("U"):
            layout = _WIRE_STATE[width]
            if len(data) == 1+layout.size:
                return layout.unpack_from(data, 1)
        elif tag == ord("L") and len(data) >= 2 and data[1] == width:
            values = _unpack_magnitudes(data, 2, width)
            if values is not None:
                return values
        elif tag == ord("J"):
            GmpEvaluator._decode_reply(data[1:], operation)
        raise WorkerExited(f"Respuesta inválida de GMP durante {operation}.")

    @staticmethod
    def _read_binary_batch_state(process, width, operation="applymany"):
        data = GmpEvaluator._read_frame(process, operation)
        tag = data[0]
        if tag == ord('U') and len(data) == 1+width*8:
            return _batch_layout(width).unpack_from(data, 1)
        if tag == ord('W'):
            values = _unpack_magnitudes(data, 1, width)
            if values is not None:
                return values
        if tag == ord('J'):
            GmpEvaluator._decode_reply(data[1:], operation)
        raise WorkerExited(f"Respuesta inválida de GMP durante {operation}.")

    def _start(self):
        process = subprocess.Popen(
            self._command_line(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=self._creationflags,
        )
        self._process = process
        # Drain a separate pipe even while an engine is busy or has crashed.
        # Stderr is diagnostic only and cannot become a successful JSON frame.
        tail = bytearray()

        def drain():
            with process.stderr as stream:
                try:
                    while chunk := stream.read1(4096):
                        tail.extend(chunk)
                        del tail[:-4096]
                except OSError:
                    pass

        try:
            reader = Thread(target=drain, daemon=True)
            reader.start()
            self._diagnostics = reader, tail
            process._pid_compiler_wire = False
            if self.timeout is not None:
                process._pid_io_timeout = self.timeout
            process._pid_request_payload_limit = None if self.max_bits is None else _REQUEST_PAYLOAD_BYTES
            try:
                reply = self._request(process, "compilerwire 1", "compilerwire")
            except EvaluationError as error:
                if str(error) != "GMP (compilerwire): unknown operation":
                    raise
                self._batch_supported = None
            else:
                if type(reply.get("compilerwire")) is not int or reply["compilerwire"] != 1:
                    raise WorkerExited("Versión incompatible del protocolo de GMP.")
                process._pid_compiler_wire = True
                self._batch_supported = True
        except BaseException:
            self._close(failed=True)
            raise

    def _close(self, *, failed=False):
        process, self._process = self._process, None
        diagnostics, self._diagnostics = self._diagnostics, None
        self._analyses.clear()
        self._binary_batch = None
        self._projection_supported = None
        if process is None:
            return None, ""
        status = reap_worker(process, force=failed)
        if diagnostics is None:
            process.stderr.close()
            return status, ""
        reader, tail = diagnostics
        reader.join(timeout=1)
        if status is None:
            return -1, "GMP no terminó en el plazo de cierre."
        return status, tail.decode("utf-8", "replace").strip()

    @contextmanager
    def session(self):
        """Keep the native process and cooked PIDs across evaluations."""
        if self._in_session:
            raise EvaluationError("La sesión GMP ya está activa.")
        self._in_session = True
        try:
            self._start()
            try:
                yield self
            except BaseException:
                self._close(failed=True)
                raise
            else:
                status, diagnostic = self._close()
                if status:
                    raise WorkerExited(f"GMP terminó con código {status}. {diagnostic}".rstrip())
        except OSError as error:
            raise EvaluationError(f"GMP: {error}") from error
        finally:
            self._in_session = False

    def _prepare(self, pid, width):
        if self._process is None:
            self._start()
        analysis = self._analyses.get(pid)
        if analysis is None:
            reply = self._request(self._process, f"analyze {format_decimal(pid)}", "analyze")
            identifier, observed_width = reply.get("id"), reply.get("width")
            if (not _natural(identifier) or not _natural(observed_width)
                    or self._process._pid_compiler_wire and identifier.bit_length() > 64):
                raise EvaluationError("GMP devolvió un análisis inválido.")
            analysis = self._analyses[pid] = identifier, observed_width
        identifier, observed_width = analysis
        if observed_width != width:
            raise EvaluationError("El vector inicial no tiene la anchura del PID.")
        return identifier

    @staticmethod
    def _apply_command(identifier, values):
        return " ".join(("applyl0", format_decimal(identifier), "1", str(len(values)),
                         *map(format_decimal, values)))

    def _state_reply(self, reply, width):
        result = _check_output(reply.get("values"), width, "GMP")
        _check_result_size(result, self.max_bits)
        return result

    def _transport_error(self, error):
        _, diagnostic = self._close(failed=True)
        return WorkerExited(f"{error} {diagnostic}") if diagnostic else error

    def _wide_scalar_packet(self, identifier, values):
        # Above the default bit budget the JSON response can hit different
        # transport limits. Keep that route for relaxed limits.
        width = len(values)
        if (width > _MAX_WIDTH or self._binary_batch is False or
                self.max_bits is None or self.max_bits > _DEFAULT_BITS):
            return None
        from pid_worker import BLOCK_BYTES

        plan = next(_binary_blocks((values,), width, min(BLOCK_BYTES, _BOUNDED_WIRE_BYTES), 1))
        if plan[0][1] and self._supports_batch(binary=True) and self._binary_batch:
            return _pack_binary_block(identifier, width, plan)
        return None

    def _apply(self, pid, values, projection=None):
        try:
            width = len(values)
            identifier = self._prepare(pid, width)
            process = self._process
            if projection is not None and process._pid_compiler_wire and self._projection_supported is not False:
                max_bytes = _WIRE_MAX_BYTES if self.max_bits is None else _BOUNDED_WIRE_BYTES
                packet = _pack_projected(identifier, values, projection, max_bytes)
                if packet is not None and self._supports_projection(process):
                    self._send_bytes(process, packet, "applyprojected")
                    state = self._read_binary_batch_state(process, len(projection), "applyprojected")
                    _check_result_size(state, self.max_bits)
                    return state
            if process._pid_compiler_wire and width <= _WIRE_WIDTH:
                max_bytes = _WIRE_MAX_BYTES if self.max_bits is None else _BOUNDED_WIRE_BYTES
                self._send_bytes(process, _pack_apply(identifier, values, max_bytes), "applyl0")
                state = self._read_binary_state(process, "applyl0", width)
                _check_result_size(state, self.max_bits)
            elif process._pid_compiler_wire and (packet := self._wide_scalar_packet(identifier, values)) is not None:
                self._send_bytes(process, packet, "applyl0")
                state = self._read_binary_batch_state(process, width, "applyl0")
                _check_result_size(state, self.max_bits)
            else:
                command = self._apply_command(identifier, values)
                state = self._state_reply(self._request(process, command, "applyl0"), width)
            return state if projection is None else tuple(state[i] for i in projection)
        except WorkerExited as error:
            failure = self._transport_error(error)
            if failure is error:
                raise
            raise failure from error
        except OSError as error:
            raise EvaluationError(f"GMP: {error}") from error
        except KeyboardInterrupt:
            self._close(failed=True)
            raise

    def _supports_projection(self, process):
        if self._projection_supported is None:
            try:
                reply = self._request(process, "compilerproject 1", "compilerproject")
            except EvaluationError as error:
                if str(error) != "GMP (compilerproject): unknown operation":
                    raise
                self._projection_supported = False
            else:
                if type(reply.get("compilerproject")) is not int or reply["compilerproject"] != 1:
                    raise WorkerExited("Versión incompatible de la proyección binaria de GMP.")
                self._projection_supported = True
        return self._projection_supported

    def _apply_projected(self, pid, values, indices):
        # This is an input-side estimate. Require substantial omitted
        # magnitudes before trying the additional transport capability.
        width = len(values)
        wide_text_budget = width > _WIRE_WIDTH and (self.max_bits is None or self.max_bits > _DEFAULT_BITS)
        if (width > _MAX_WIDTH or wide_text_budget or
                any(type(at) is not int or not 0 <= at < width for at in indices)):
            state = self.apply(pid, values)
            return tuple(state[at] for at in indices)
        selected = set(indices)
        omitted = 0
        for at, value in enumerate(values):
            if type(value) is not int:
                state = self.apply(pid, values)
                return tuple(state[i] for i in indices)
            bits = value.bit_length()
            if at not in selected and bits > 64:
                omitted += (bits+7)//8
                if omitted >= _PROJECT_MIN_OMITTED_BYTES:
                    break
        else:
            state = self.apply(pid, values)
            return tuple(state[at] for at in indices)
        _check_input(pid, values)
        _check_size(pid, values, self.max_bits)
        # Send one copy of each coordinate. Rebuild repetitions in Python
        # without charging multiple copies against the response frame.
        unique = tuple(dict.fromkeys(indices))
        if self._in_session:
            state = self._apply(pid, values, unique)
        else:
            with self.session():
                state = self._apply(pid, values, unique)
        if len(unique) == len(indices):
            return state
        selected_values = dict(zip(unique, state))
        return tuple(selected_values[at] for at in indices)

    def _supports_batch(self, *, binary=False):
        if self._process is None:
            self._start()
        if binary and self._process._pid_compiler_wire and self._binary_batch is None:
            try:
                reply = self._request(self._process, "compilerbatch 1", "compilerbatch")
            except EvaluationError as error:
                if str(error) != "GMP (compilerbatch): unknown operation":
                    raise
                self._binary_batch = False
            else:
                if type(reply.get("compilerbatch")) is not int or reply["compilerbatch"] != 1:
                    raise WorkerExited("Versión incompatible del lote binario de GMP.")
                self._binary_batch = True
        if self._batch_supported is None:
            try:
                reply = self._request(self._process, "applymany 0", "applymany")
            except WorkerExited:
                raise
            except EvaluationError as error:
                if not str(error).endswith("unknown operation"):
                    raise
                self._batch_supported = False
            else:
                self._batch_supported = reply.get("applymany") is True
        return self._batch_supported

    def _apply_value(self, pid, values):
        try:
            return self._apply(pid, values)
        except EvaluationError as error:
            return error

    def _read_block(self, count, width, *, binary=False):
        process = self._process
        try:
            while count:
                try:
                    if binary:
                        result = self._read_binary_batch_state(process, width)
                        _check_result_size(result, self.max_bits)
                    else:
                        reply = self._read_reply(process, "applymany")
                        result = self._state_reply(reply, width)
                except WorkerExited:
                    count = 0
                    raise
                except EvaluationError as error:
                    result = error
                count -= 1
                yield result
        except KeyboardInterrupt:
            count = 0
            self._close(failed=True)
            raise
        finally:
            # The process may still be writing replies after early iterator
            # close. Drain without accumulating large state vectors.
            while count:
                try:
                    if binary:
                        frame = self._read_frame(process, "applymany")
                        line = frame[1:] if frame.startswith(b"J") else b""
                    else:
                        line = self._read_control(process, "applymany")
                    key = b'"error"' if isinstance(line, bytes) else '"error"'
                    if key in line:
                        self._decode_reply(line, "applymany")
                except WorkerExited:
                    self._close(failed=True)
                    break
                except EvaluationError:
                    pass
                except KeyboardInterrupt:
                    self._close(failed=True)
                    raise
                count -= 1

    def _apply_block(self, pid, width, pending, *, binary_rows=None):
        from contextlib import closing

        if len(pending) < 2 and binary_rows is None:
            for values in pending:
                yield self._apply_value(pid, values)
            return

        completed = 0
        try:
            for attempt in range(2):
                try:
                    supported = self._supports_batch(binary=binary_rows is not None)
                    identifier = self._prepare(pid, width) if supported else None
                    break
                except WorkerExited as error:
                    failure = self._transport_error(error)
                    if attempt:
                        failure = WorkerExited(f"No se pudo preparar el lote de GMP: {failure}")
                        yield from (failure for _ in pending)
                        return
            if identifier is None:
                for values in pending:
                    yield self._apply_value(pid, values)
                return
            if binary_rows is not None and not self._binary_batch:
                # The fallback has a different encoding and byte budget.
                for block in _text_apply_blocks(pending):
                    yield from self._apply_block(pid, width, block)
                return
            # A broken write can still deliver rows to the peer. Only a reply
            # confirms a row; rows from this frame cannot be replayed.
            if binary_rows is not None:
                self._send_bytes(self._process, _pack_binary_block(identifier, width, binary_rows), "applymany")
                results = self._read_block(len(pending), width, binary=True)
            else:
                messages = [self._apply_command(identifier, row) for row in pending]
                command = "\n".join((f"applymany {len(messages)}", *messages))
                self._send_request(self._process, command, "applymany", block=True)
                results = self._read_block(len(pending), width)
            with closing(results) as replies:
                for result in replies:
                    completed += 1
                    yield result
        except WorkerExited as error:
            failure = self._transport_error(error)
            yield from (failure for _ in range(completed, len(pending)))
        except (EvaluationError, OSError) as error:
            failure = error if isinstance(error, EvaluationError) else EvaluationError(str(error))
            yield from (failure for _ in range(completed, len(pending)))
        except KeyboardInterrupt:
            self._close(failed=True)
            raise

    def _apply_groups(self, requests):
        from pid_worker import BLOCK_BYTES, BLOCK_ROWS

        frame_limit = _WIRE_MAX_BYTES if self.max_bits is None else _BOUNDED_WIRE_BYTES
        max_binary_bytes = min(BLOCK_BYTES, frame_limit)

        def key(row):
            pid, values = row
            return (pid, len(values)) if not isinstance(values, EvaluationError) else (None, None)

        for (pid, width), group in groupby(_checked_rows(requests, self.max_bits), key=key):
            rows = (values for _, values in group)
            if pid is None:
                yield from rows
                continue
            if (width <= _MAX_WIDTH and self._binary_batch is not False and
                    (self._process is None or self._process._pid_compiler_wire)):
                first = next(rows)
                second = next(rows, None)
                if second is None:
                    yield self._apply_value(pid, first)
                    continue
                rows = chain((first, second), rows)
                del first, second
                for plan in _binary_blocks(rows, width, max_binary_bytes, BLOCK_ROWS):
                    if not plan[0][1]:
                        yield self._apply_value(pid, plan[0][0])
                    else:
                        yield from self._apply_block(pid, width, [row[0] for row in plan], binary_rows=plan)
            else:
                for block in _text_apply_blocks(rows):
                    yield from self._apply_block(pid, width, block)

    def apply_many(self, requests):
        """Yield a state or EvaluationError for each independent (PID, values) pair."""
        if self._in_session:
            yield from self._apply_groups(requests)
        else:
            with self.session():
                yield from self._apply_groups(requests)

    def _check_compiled_input(self, width, constants, *, pid=None):
        _check_compiled_input(width, constants, self.max_bits, pid=pid)

    def apply(self, pid: int, values: tuple[int, ...]) -> tuple[int, ...]:
        _check_input(pid, values)
        _check_size(pid, values, self.max_bits)
        if self._in_session:
            return self._apply(pid, values)
        with self.session():
            return self._apply(pid, values)
