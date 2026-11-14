"""Optional execution adapters for compiled PID programs."""

from contextlib import contextmanager
from importlib.util import find_spec
import json
from itertools import groupby
from pathlib import Path
from struct import Struct, error as StructError
import subprocess
from threading import Thread
from weakref import finalize

from pid import DEFAULT_MAX_INSTRUCTIONS, instruction_budget

from .decimal_io import format_decimal, parse_decimal


_DEFAULT_BITS = 1 << 20
_MAX_WIDTH = 1 << 18
# Compiler wire v1. The frame length excludes its four-byte prefix.
_WIRE_WIDTH = 8
# Leave room for the supervisor's recovery envelope.
_WIRE_MAX_BYTES = (128 << 20)-64
_WIRE_SIZE = Struct("<I")
_WIRE_WIDE_APPLY = Struct("<IBQB")
_WIRE_APPLY = tuple(Struct("<IB" + "Q"*(width+1)) for width in range(_WIRE_WIDTH+1))
_WIRE_STATE = tuple(Struct("<" + "Q"*width) for width in range(_WIRE_WIDTH+1))


def _response_integer(text):
    if text.startswith("-"):
        return -parse_decimal(text[1:])
    return parse_decimal(text)


class EvaluationError(RuntimeError):
    """The requested engine could not evaluate a compiled program."""


class WorkerExited(EvaluationError):
    """The native transport stopped before completing a request."""


class WorkerMemoryError(EvaluationError):
    """The native supervisor recovered after an allocation failure."""


def _pack_apply(identifier, values):
    width = len(values)
    layout = _WIRE_APPLY[width]
    try:
        return layout.pack(layout.size-4, ord("U"), identifier, *values)
    except StructError:
        sizes = tuple((value.bit_length()+7)//8 for value in values)
        size = _WIRE_WIDE_APPLY.size-4+4*width+sum(sizes)
        if size > _WIRE_MAX_BYTES:
            raise EvaluationError("La entrada supera el límite de transporte de GMP.")
        packet = bytearray(_WIRE_WIDE_APPLY.pack(size, ord("L"), identifier, width))
        for value, length in zip(values, sizes):
            packet.extend(_WIRE_SIZE.pack(length))
            packet.extend(value.to_bytes(length, "little"))
        return packet


def _natural(value):
    return type(value) is int and value >= 0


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


def _check_size(pid, values, max_bits):
    if max_bits is None:
        return
    if len(values) > _MAX_WIDTH or pid.bit_length() > _DEFAULT_BITS:
        raise EvaluationError("La entrada supera el presupuesto del intérprete.")
    remaining = _DEFAULT_BITS
    for value in values:
        bits = value.bit_length() or 1
        if bits > max_bits or bits > remaining:
            raise EvaluationError("La entrada supera el presupuesto del intérprete.")
        remaining -= bits


def _check_result_size(values, max_bits):
    if max_bits is not None:
        from d0_small_power import check_output_bits

        try:
            check_output_bits(values, max_bits)
        except RuntimeError as error:
            raise EvaluationError("El resultado supera el presupuesto del intérprete.") from error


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


class PythonEvaluator:
    """Evaluate one root pass using a reusable Python engine pool."""

    def __init__(self, *, max_instructions=DEFAULT_MAX_INSTRUCTIONS, max_bits=_DEFAULT_BITS,
                 isolated=None):
        _budget(max_instructions, max_bits)
        self.max_instructions = max_instructions
        self.max_bits = max_bits
        self._pool = None
        self._worker = None
        self._worker_close = None
        self._isolated = find_spec("gmpy2") is not None if isolated is None else isolated

    def close(self):
        if self._worker_close is not None:
            self._worker_close()
            self._worker_close = self._worker = None

    @contextmanager
    def session(self):
        try:
            yield self
        finally:
            self.close()
            self._pool = None

    def apply(self, pid: int, values: tuple[int, ...]) -> tuple[int, ...]:
        _check_input(pid, values)
        _check_size(pid, values, self.max_bits)
        if self._isolated:
            from pid_worker import WorkerStopped

            try:
                result = self._get_worker().call("apply", pid, tuple(values))
                return _check_output(result, len(values), "Python")
            except WorkerStopped as error:
                raise WorkerExited(f"Python: {error}") from error
            except (ValueError, RuntimeError) as error:
                raise EvaluationError(f"Python: {error}") from error
        return self._apply(pid, values)

    def _get_worker(self):
        from pid_worker import PythonWorker

        if self._worker is None:
            self._worker = PythonWorker("compiler", (self.max_instructions, self.max_bits))
            self._worker_close = finalize(self, self._worker.close)
        return self._worker

    def apply_many(self, requests):
        """Yield a state or EvaluationError for each independent (PID, values) pair."""
        from contextlib import closing
        from pid_worker import WorkerStopped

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
                        if isinstance(result, WorkerStopped):
                            yield WorkerExited(f"Python: {result}")
                        elif isinstance(result, Exception):
                            yield EvaluationError(f"Python: {result}")
                        else:
                            yield _check_output(result, len(values), "Python")

    def _apply(self, pid, values):
        try:
            from d0_small_power import numeric_budget

            if self._pool is None:
                from d0 import Pool

                self._pool = Pool()
            with instruction_budget(self.max_instructions), numeric_budget(self.max_bits or 0):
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
        from d0_small_power import numeric_budget
        from d0_sqlite import checkpoint, checkpoint_pending
        from pid import Limits

        self.checkpoint = checkpoint
        self.checkpoint_pending = checkpoint_pending
        self.numeric_budget = numeric_budget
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
        pool = self._recover(pid) if self.restoring else self.pool
        bits = self.max_bits
        try:
            with self.numeric_budget(bits or 0):
                analysis = pool._analyses.get((pid, self.limits))
                if analysis is None:
                    analysis = pool.analyze(pid, self.limits)
                state = analysis.apply(values, 1)
        except (ImportError, TypeError, ValueError, ArithmeticError, RuntimeError) as error:
            raise EvaluationError(f"Python: {error}") from error
        result = _check_output(state, len(values), "Python")
        _check_result_size(result, bits)
        if self.checkpoint_pending(pool):
            self.checkpoint(pool, None, _memory=self.memory)
        return result

    def request(self, action, args):
        if action != "apply":
            raise ValueError("invalid Python compiler operation")
        yield True, self.apply(*args), None


class GmpEvaluator:
    """Evaluate one root pass via the technical protocol of a GMP engine."""

    def __init__(self, executable, *, max_instructions=DEFAULT_MAX_INSTRUCTIONS, max_bits=_DEFAULT_BITS):
        _budget(max_instructions, max_bits)
        self.executable = Path(executable).expanduser().resolve()
        self.max_instructions = max_instructions
        self.max_bits = max_bits
        self._process = None
        self._diagnostics = None
        self._in_session = False
        self._analyses = {}
        self._batch_supported = None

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
        if getattr(process, "_pid_compiler_wire", False):
            size = len(wire)+1
            if size > _WIRE_MAX_BYTES:
                raise EvaluationError("La entrada supera el límite de transporte de GMP.")
            data = _WIRE_SIZE.pack(size) + (b"M" if block else b"T") + wire
        else:
            data = wire+b"\n"
        GmpEvaluator._send_bytes(process, data, operation)

    @staticmethod
    def _send_bytes(process, data, operation):
        try:
            process.stdin.write(data)
            process.stdin.flush()
        except (OSError, ValueError) as error:
            raise WorkerExited(f"GMP terminó durante {operation}.") from error

    @staticmethod
    def _read_frame(process, operation):
        try:
            header = process.stdout.read(_WIRE_SIZE.size)
            if len(header) != _WIRE_SIZE.size:
                raise EOFError
            size, = _WIRE_SIZE.unpack(header)
            if not 0 < size <= _WIRE_MAX_BYTES:
                raise ValueError("invalid GMP frame length")
            data = process.stdout.read(size)
            if len(data) != size:
                raise EOFError
            return data
        except (OSError, EOFError, ValueError, MemoryError) as error:
            raise WorkerExited(f"GMP terminó durante {operation}.") from error

    @staticmethod
    def _read_line(process, operation):
        try:
            line = process.stdout.readline()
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
            if response["error"] == "GMP worker ran out of memory":
                raise WorkerMemoryError(f"GMP ({operation}): {response['error']}")
            raise EvaluationError(f"GMP ({operation}): {response['error']}")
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
            cursor = 2
            values = []
            view = memoryview(data)
            for _ in range(width):
                if len(data)-cursor < _WIRE_SIZE.size:
                    break
                size, = _WIRE_SIZE.unpack_from(data, cursor)
                cursor += _WIRE_SIZE.size
                end = cursor+size
                if end > len(data) or size and data[end-1] == 0:
                    break
                values.append(int.from_bytes(view[cursor:end], "little"))
                cursor = end
            if len(values) == width and cursor == len(data):
                return tuple(values)
        elif tag == ord("J"):
            GmpEvaluator._decode_reply(data[1:], operation)
        raise WorkerExited(f"Respuesta inválida de GMP durante {operation}.")

    def _start(self):
        process = subprocess.Popen(
            self._command_line(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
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

        reader = Thread(target=drain, daemon=True)
        reader.start()
        self._diagnostics = reader, tail
        self._process = process
        process._pid_compiler_wire = False
        try:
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
        if process is None:
            return None, ""
        if failed and process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        try:
            process.stdin.close()
        except OSError:
            pass
        process.stdout.close()
        status = process.wait()
        reader, tail = diagnostics
        reader.join(timeout=1)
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

    def _apply(self, pid, values):
        try:
            width = len(values)
            identifier = self._prepare(pid, width)
            process = self._process
            if process._pid_compiler_wire and width <= _WIRE_WIDTH:
                self._send_bytes(process, _pack_apply(identifier, values), "applyl0")
                state = self._read_binary_state(process, "applyl0", width)
                _check_result_size(state, self.max_bits)
                return state
            command = self._apply_command(identifier, values)
            return self._state_reply(self._request(process, command, "applyl0"), width)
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

    def _supports_batch(self):
        if self._process is None:
            self._start()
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

    def _read_block(self, count, width):
        process = self._process
        try:
            while count:
                try:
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
                    self._read_control(process, "applymany")
                except WorkerExited:
                    self._close(failed=True)
                    break
                except KeyboardInterrupt:
                    self._close(failed=True)
                    raise
                count -= 1

    def _apply_block(self, pid, width, pending):
        from contextlib import closing

        cursor = 0
        while cursor < len(pending):
            if len(pending)-cursor == 1:
                yield self._apply_value(pid, pending[cursor])
                return
            try:
                if not self._supports_batch():
                    for values in pending[cursor:]:
                        yield self._apply_value(pid, values)
                    return
                identifier = self._prepare(pid, width)
                messages = [self._apply_command(identifier, row) for row in pending[cursor:]]
                command = "\n".join((f"applymany {len(messages)}", *messages))
                self._send_request(self._process, command, "applymany", block=True)
                with closing(self._read_block(len(messages), width)) as replies:
                    for result in replies:
                        cursor += 1
                        yield result
            except WorkerExited as error:
                cursor += 1
                yield self._transport_error(error)
            except (EvaluationError, OSError) as error:
                yield from (error if isinstance(error, EvaluationError) else EvaluationError(str(error))
                            for _ in pending[cursor:])
                return
            except KeyboardInterrupt:
                self._close(failed=True)
                raise

    def _apply_groups(self, requests):
        def key(row):
            pid, values = row
            return (pid, len(values)) if not isinstance(values, EvaluationError) else (None, None)

        def charge(values):
            # Decimal digits are <= bit_length for nonnegative operands.
            return 128+sum(1+max(1, value.bit_length()) for value in values)

        for (pid, width), group in groupby(_checked_rows(requests, self.max_bits), key=key):
            rows = (values for _, values in group)
            if pid is None:
                yield from rows
                continue
            for block in _bounded_blocks(rows, charge):
                yield from self._apply_block(pid, width, block)

    def apply_many(self, requests):
        """Yield a state or EvaluationError for each independent (PID, values) pair."""
        if self._in_session:
            yield from self._apply_groups(requests)
        else:
            with self.session():
                yield from self._apply_groups(requests)

    def apply(self, pid: int, values: tuple[int, ...]) -> tuple[int, ...]:
        _check_input(pid, values)
        _check_size(pid, values, self.max_bits)
        if self._in_session:
            return self._apply(pid, values)
        with self.session():
            return self._apply(pid, values)
