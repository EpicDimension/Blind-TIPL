"""Optional execution adapters for compiled PID programs."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess

from .decimal_io import format_decimal, parse_decimal


class EvaluationError(RuntimeError):
    """The requested engine could not evaluate a compiled program."""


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


class PythonEvaluator:
    """Evaluate one root pass using a reusable Python engine pool."""

    def __init__(self):
        self._pool = None

    def apply(self, pid: int, values: tuple[int, ...]) -> tuple[int, ...]:
        _check_input(pid, values)
        try:
            if self._pool is None:
                from d0 import Pool

                self._pool = Pool()
            state = self._pool.analyze(pid).apply(values, 1)
        except (ImportError, TypeError, ValueError, ArithmeticError, RuntimeError) as error:
            raise EvaluationError(f"Python: {error}") from error
        return _check_output(state, len(values), "Python")


class GmpEvaluator:
    """Evaluate one root pass via the technical protocol of a GMP engine."""

    def __init__(self, executable):
        self.executable = Path(executable).expanduser().resolve()
        self._process = None
        self._analyses = {}

    @staticmethod
    def _request(process, command, operation):
        process.stdin.write(command + "\n")
        process.stdin.flush()
        line = process.stdout.readline()
        if not line:
            raise EvaluationError(f"GMP terminó durante {operation}.")
        try:
            response = json.loads(line, parse_int=parse_decimal)
        except ValueError as error:
            raise EvaluationError(f"Respuesta inválida de GMP durante {operation}: {line[:200].strip()}") from error
        if not isinstance(response, dict):
            raise EvaluationError(f"Respuesta inválida de GMP durante {operation}.")
        if "error" in response:
            raise EvaluationError(f"GMP ({operation}): {response['error']}")
        return response

    @contextmanager
    def session(self):
        """Keep the native process and cooked PIDs across evaluations."""
        if self._process is not None:
            raise EvaluationError("La sesión GMP ya está activa.")
        try:
            with subprocess.Popen(
                [str(self.executable), "--batch"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
                errors="replace",
            ) as process:
                self._process = process
                try:
                    yield self
                except BaseException:
                    if process.poll() is None:
                        process.kill()
                    raise
                else:
                    process.stdin.close()
                    if process.wait() != 0:
                        raise EvaluationError(f"GMP terminó con código {process.returncode}.")
                finally:
                    self._process = None
                    self._analyses.clear()
        except OSError as error:
            raise EvaluationError(f"GMP: {error}") from error

    def _apply(self, pid, values):
        width = len(values)
        process = self._process
        analysis = self._analyses.get(pid)
        try:
            if analysis is None:
                reply = self._request(process, f"analyze {format_decimal(pid)}", "analyze")
                identifier, observed_width = reply.get("id"), reply.get("width")
                if not _natural(identifier) or not _natural(observed_width):
                    raise EvaluationError("GMP devolvió un análisis inválido.")
                analysis = self._analyses[pid] = identifier, observed_width
            identifier, observed_width = analysis
            if observed_width != width:
                raise EvaluationError("El vector inicial no tiene la anchura del PID.")
            command = " ".join(("applyl0", format_decimal(identifier), "1", str(width),
                                *map(format_decimal, values)))
            reply = self._request(process, command, "applyl0")
            return _check_output(reply.get("values"), width, "GMP")
        except OSError as error:
            raise EvaluationError(f"GMP: {error}") from error

    def apply(self, pid: int, values: tuple[int, ...]) -> tuple[int, ...]:
        _check_input(pid, values)
        if self._process is not None:
            return self._apply(pid, values)
        with self.session():
            return self._apply(pid, values)
