"""Script execution in a persistent, supervised slot process."""

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import fields, is_dataclass, replace
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

from compiler.backends import (CacheDataRejected, EvaluationError, GmpEvaluator, PythonEvaluator,
                               WorkerExited, WorkerMemoryError)
from compiler.decimal_io import format_decimal
from compiler.script import _execute, _validate, _work_limit, run_script
from lifetime import watch_parent
from pid import _INSTRUCTION_BUDGET

from .protocol import OUTPUT_BYTES, REQUEST_BYTES, bundle_path, encode, validate_bundle
from .trace import JOB_OVERHEAD, TRACE, trace_identifier


_SLOT_OOM_FRAME = encode({"stdout": "", "stderr": "compiler: ran out of memory\n",
                          "returncode": 2, "reason": "oom"}) + b"\n"


class _SlotStartupError(EvaluationError):
    """The evaluator failed before any script operation was sent."""


class CachedGmpEvaluator(GmpEvaluator):
    """Keep the compiler wire and the engine's native recovery journal alive."""

    _creationflags = getattr(subprocess, "DETACHED_PROCESS", 0)

    def __init__(self, executable, *, checkpoint=None, cache_catalog=None, seed=None, **options):
        super().__init__(executable, **options)
        self._in_session = True
        self.checkpoint = checkpoint
        self._cache_catalog = cache_catalog
        self._seed = seed
        self._service_checkpoint = True
        self._may_checkpoint = True
        self._checkpoint_used = False

    def _restore_seed(self):
        if self.checkpoint is None:
            return
        from .cache import CacheCatalog, quarantine_orphan_sidecars, was_seed_rejected

        # The slot's ownership lock covers the absent file and its sidecars.
        quarantine = quarantine_orphan_sidecars(self.checkpoint)
        if quarantine is not None:
            logging.warning("quarantined orphan slot sidecars at %s", quarantine)
        if self._seed and not self.checkpoint.exists():
            try:
                if was_seed_rejected(self.checkpoint, self._seed):
                    logging.warning("skipping previously rejected seed %s for %s", self._seed, self.checkpoint)
                    return
                CacheCatalog(self._cache_catalog, max_bytes=1 << 30).materialize(self._seed, self.checkpoint)
            except (OSError, ValueError):
                logging.exception("cannot materialize seed; starting with a cold slot")

    def _database(self, operation):
        # This operand is service configuration, never a script parameter.
        path = str(self.checkpoint)
        if any(char in path for char in ('"', '\r', '\n')):
            raise ValueError("invalid checkpoint path")
        try:
            return self._request(self._process, f'{operation} "{path}"', operation)
        except (WorkerExited, OSError):
            self._close(failed=True)
            raise

    def _start(self):
        try:
            self._start_restored()
        except (WorkerMemoryError, WorkerExited):
            raise
        except (OSError, ValueError, RuntimeError) as error:
            raise _SlotStartupError("GMP slot failed to start") from error

    def _start_restored(self):
        from .cache import CacheCatalog, recover_private_checkpoint

        self._may_checkpoint = True
        for attempt in range(2):
            super()._start()
            try:
                if self.checkpoint is not None and self.checkpoint.is_file():
                    self._database("load")
                return
            except CacheDataRejected:
                self._close(failed=True)
                rejected_seed = None
                if self._seed is not None:
                    try:
                        # A different process may have installed the seed. Only
                        # mark the digest if the private standalone image matches.
                        catalog = CacheCatalog(self._cache_catalog, max_bytes=1 << 30)
                        if catalog.matches_checkpoint(self._seed, self.checkpoint):
                            rejected_seed = self._seed
                    except (OSError, ValueError):
                        logging.exception("cannot confirm the digest of the rejected slot checkpoint")
                _, directory = recover_private_checkpoint(self.checkpoint, rejected=True,
                                                           rejected_seed=rejected_seed)
                if directory is None:
                    raise
                logging.warning("quarantined rejected slot checkpoint at %s", directory)
                # The configured seed may contain the same rejected record.
                super()._start()
                return
            except WorkerExited:
                # No script operation has been sent. A cold worker can serve
                # the job while leaving the checkpoint it could not load intact.
                self._may_checkpoint = False
                logging.warning("GMP worker exited while loading the checkpoint; starting without it")
                super()._start()
                return
            except BaseException as error:
                self._close(failed=True)
                if attempt or type(error) is not EvaluationError:
                    raise
                retry, quarantine = recover_private_checkpoint(self.checkpoint)
                if not retry:
                    raise
                if quarantine is not None:
                    logging.warning("quarantined invalid slot checkpoint at %s", quarantine)
                    self._restore_seed()

    def _prepare(self, pid, width):
        identifier = super()._prepare(pid, width)
        self._checkpoint_used = True
        return identifier

    def save(self):
        if self.checkpoint is None or self._process is None or not self._may_checkpoint:
            return None
        if self._service_checkpoint:
            try:
                result = self._database("servicecheckpoint")
            except EvaluationError as error:
                if str(error) != "GMP (servicecheckpoint): unknown operation":
                    raise
                self._service_checkpoint = False
            else:
                if type(result.get("saved")) is not bool:
                    raise EvaluationError("GMP devolvió un checkpoint inválido.")
                return result
        result = self._database("save")
        if result.get("saved") is not True:
            raise EvaluationError("GMP no confirmó el guardado.")
        return result

    def close(self):
        self._close()


class TracedGmpEvaluator(CachedGmpEvaluator):
    trace_job = None

    def _request(self, process, command, operation):
        with TRACE.span("gmp.request", job=self.trace_job, op=operation):
            return super()._request(process, command, operation)

    def _apply(self, pid, values, projection=None):
        with TRACE.span("gmp.apply", job=self.trace_job):
            return super()._apply(pid, values, projection)

    def _read_block(self, count, width, *, binary=False):
        with TRACE.span("gmp.batch_replies", job=self.trace_job, rows=count):
            yield from super()._read_block(count, width, binary=binary)


@contextmanager
def own_checkpoint(path):
    """Exclude a second service slot with the same persistent identity."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0, os.SEEK_END)
            if lock.tell() == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


_BUNDLE_PARSE_BYTES = 1 << 20


class _BundleParseCache:
    """Own one validated expression graph for an exact, freshly staged bundle."""

    __slots__ = ("key", "expressions")

    def __init__(self):
        self.key = self.expressions = None

    def _fits(self, value):
        pending, seen, size = [value], set(), sys.getsizeof(self)
        while pending:
            item = pending.pop()
            identity = id(item)
            if identity in seen:
                continue
            seen.add(identity)
            size += sys.getsizeof(item)
            if size > _BUNDLE_PARSE_BYTES:
                return False
            if isinstance(item, tuple):
                pending.extend(item)
            elif is_dataclass(item):
                pending.extend(getattr(item, field.name) for field in fields(item))
        return True

    def run(self, bundle, evaluator, root, entry, source):
        if _INSTRUCTION_BUDGET.get() is not None:
            return run_script(source, evaluator, path=entry, optimize=bundle["optimize"])
        work_limit = _work_limit(evaluator)
        key = bundle["entry"], bundle["optimize"], work_limit, tuple(sorted(bundle["files"].items()))
        if key != self.key:
            # Evict before parsing the replacement. Syntax/import failures and
            # allocation failures cannot publish a partial validation.
            self.key = self.expressions = None
            expressions = _validate(source, entry, work_limit=work_limit)
            relative = tuple(replace(expression, start=replace(
                expression.start, source_name=Path(expression.start.source_name).relative_to(root).as_posix()))
                for expression in expressions)
            if not self._fits((key, relative)):
                return _execute(expressions, evaluator, bundle["optimize"])
            self.key, self.expressions = key, relative
        expressions = tuple(replace(expression, start=replace(
            expression.start, source_name=str(root / expression.start.source_name)))
            for expression in self.expressions)
        return _execute(expressions, evaluator, bundle["optimize"])


def run_bundle(payload, evaluator, *, work_dir=None, _parse_cache=None):
    """Use the CLI compiler, import resolver and decimal conversion."""
    output = []
    try:
        bundle = validate_bundle(payload)
        remaining = OUTPUT_BYTES
        with TemporaryDirectory(dir=work_dir) as scratch:
            root = Path(scratch).resolve()
            try:
                for name, source in bundle["files"].items():
                    path = root / bundle_path(name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(source.encode("utf-8"))
                entry = root / bundle_path(bundle["entry"])
                source = entry.read_text(encoding="utf-8-sig")
                results = (run_script(source, evaluator, path=entry, optimize=bundle["optimize"])
                           if _parse_cache is None else _parse_cache.run(bundle, evaluator, root, entry, source))
                for values in results:
                    line = []
                    for value in values:
                        remaining -= 1
                        if remaining < 0 or value.bit_length() * 3 // 10 > remaining + 1:
                            raise ValueError("script output exceeds the service limit")
                        cell = format_decimal(value)
                        remaining -= len(cell)
                        line.append(cell)
                    remaining -= not line
                    if remaining < 0:
                        raise ValueError("script output exceeds the service limit")
                    output.append(" ".join(line) + "\n")
            except (_SlotStartupError, CacheDataRejected, WorkerExited):
                logging.exception("script evaluator unavailable")
                return {"stdout": "".join(output), "stderr": "pid-service: worker unavailable\n",
                        "returncode": 2, "reason": "worker_lost"}
            except WorkerMemoryError:
                logging.exception("script evaluator ran out of memory")
                return {"stdout": "".join(output), "stderr": "compiler: ran out of memory\n",
                        "returncode": 2, "reason": "oom"}
            except (ValueError, OSError, RuntimeError) as error:
                # The staged root changes on every run. Keep the compiler's path
                # and location within the supplied bundle in its diagnostics.
                diagnostic = str(error).replace(str(root) + os.sep, "")
                return {"stdout": "".join(output), "stderr": f"compiler: {diagnostic}\n",
                        "returncode": 2, "reason": "script"}
        return {"stdout": "".join(output), "stderr": "", "returncode": 0}
    except MemoryError:
        return {"stdout": "", "stderr": "compiler: ran out of memory\n", "returncode": 2, "reason": "oom"}


def _serve_slot(evaluator, args):
    parsed = _BundleParseCache()
    dirty = 0
    checkpoint_source = None
    job = None

    def flush():
        """True when retiring this slot needs no further checkpoint attempt."""
        nonlocal dirty
        if not dirty:
            return True
        try:
            with TRACE.span("slot.checkpoint", job=job) if TRACE else nullcontext():
                # A missing evaluator or a protected cold session returns None.
                # Both may retire without replacing the last confirmed file.
                evaluator.save()
        except (WorkerExited, OSError):
            # The process was invalidated. Only its last confirmed checkpoint remains.
            dirty = 0
            logging.exception("GMP slot lost its worker while checkpointing")
            return True
        except (ValueError, RuntimeError, MemoryError):
            logging.exception("cannot checkpoint the GMP slot")
            return False
        dirty = 0
        return True

    try:
        limit = REQUEST_BYTES + (JOB_OVERHEAD if TRACE else 0)
        while line := sys.stdin.buffer.readline(limit + 2):
            if not line.endswith(b"\n") or len(line) > limit + 1:
                raise ValueError("invalid slot request")
            try:
                payload = json.loads(line)
            except MemoryError:
                sys.stdout.buffer.write(_SLOT_OOM_FRAME)
                sys.stdout.buffer.flush()
                continue
            if isinstance(payload, dict) and len(payload) == 1 and payload.get("checkpoint") is True:
                answer = {"checkpoint": flush()}
            else:
                if args.checkpoint:
                    evaluator._checkpoint_used = False
                if TRACE and isinstance(payload, dict):
                    job = trace_identifier(payload.pop("trace_job", None))
                    if isinstance(evaluator, TracedGmpEvaluator):
                        evaluator.trace_job = job
                with TRACE.span("slot.run_bundle", job=job) if TRACE else nullcontext():
                    answer = run_bundle(payload, evaluator, work_dir=args.work_dir, _parse_cache=parsed)
                if args.checkpoint:
                    source = evaluator._process if getattr(evaluator, "_may_checkpoint", False) else None
                    if source is not checkpoint_source:
                        checkpoint_source, dirty = source, 0
                    if source is not None and evaluator._checkpoint_used:
                        dirty += 1
                        if dirty >= args.checkpoint_every:
                            flush()
                if TRACE:
                    job = None
                    if isinstance(evaluator, TracedGmpEvaluator):
                        evaluator.trace_job = None
            try:
                frame = encode(answer) + b"\n"
            except MemoryError:
                frame = _SLOT_OOM_FRAME
            del answer
            sys.stdout.buffer.write(frame)
            sys.stdout.buffer.flush()
            del frame
    finally:
        try:
            if dirty:
                flush()
        finally:
            evaluator.close()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--parent", type=int, required=True)
    parser.add_argument("--gmp")
    parser.add_argument("--ipc-timeout", type=float, required=True)
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--cache-catalog", type=Path)
    parser.add_argument("--seed")
    parser.add_argument("--checkpoint-every", type=int, required=True)
    parser.add_argument("--memory-mb", type=int)
    parser.add_argument("--work-dir", type=Path)
    args = parser.parse_args(argv)
    if args.seed is not None and args.checkpoint is None:
        parser.error("--seed requires --checkpoint")
    if sys.platform == "linux":
        watch_parent(args.parent)
    if os.name != "nt" and args.memory_mb:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = args.memory_mb << 20
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    if sys.platform != "win32":
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    owner = own_checkpoint(args.checkpoint) if args.checkpoint else nullcontext()
    with owner:
        if args.gmp:
            native = TracedGmpEvaluator if TRACE else CachedGmpEvaluator
            evaluator = native(args.gmp, checkpoint=args.checkpoint, timeout=args.ipc_timeout,
                               cache_catalog=args.cache_catalog, seed=args.seed)
            evaluator._restore_seed()
        else:
            evaluator = PythonEvaluator(timeout=args.ipc_timeout)
        _serve_slot(evaluator, args)


if __name__ == "__main__":
    main()
