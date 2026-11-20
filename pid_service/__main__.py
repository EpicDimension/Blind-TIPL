"""Start the local PID service or send it jobs as a CLI client."""

import argparse
from contextlib import contextmanager, nullcontext
import json
import logging
from math import isfinite
import os
from pathlib import Path
import signal
import ssl
import sqlite3
import sys
from threading import Lock, Thread
from time import monotonic, sleep

from .client import Client
from .protocol import encode, identifier, is_terminal, job_id_segment, validate_bundle
from .runtime import WorkerOptions, Workers


def tokens(path):
    if path is not None:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict) or not value:
            raise ValueError("token file must map project names to bearer tokens")
        return value
    token = os.environ.get("PID_SERVICE_TOKEN")
    if not token:
        raise ValueError("set PID_SERVICE_TOKEN or supply --tokens")
    return {"default": token}


def options(args):
    executable = Path(args.gmp).resolve(strict=True) if args.gmp else None
    if args.bundled_gmp:
        from pid_system._gmp import bundled_gmp_executable

        executable = bundled_gmp_executable()
    persisted = bool(executable and args.cache_dir)
    if args.idle_seconds is not None and not persisted:
        raise ValueError("--idle-seconds requires a persistent GMP cache")
    seeds = {}
    if args.cache_seeds:
        if not (persisted and args.cache_catalog):
            raise ValueError("cache seeds require GMP, --cache-dir and --cache-catalog")
        seeds = json.loads(Path(args.cache_seeds).read_text(encoding="utf-8-sig"))
        if not isinstance(seeds, dict):
            raise ValueError("cache seeds must map project names to SHA-256 digests")
        for project, digest in seeds.items():
            identifier(project)
            if not isinstance(digest, str) or len(digest) != 64 or set(digest) - set("0123456789abcdef"):
                raise ValueError("cache seeds must map project names to SHA-256 digests")
    return WorkerOptions(gmp=str(executable) if executable is not None else None,
                         cache_dir=Path(args.cache_dir).resolve() if args.cache_dir else None,
                         cache_catalog=Path(args.cache_catalog).resolve() if args.cache_catalog else None,
                         cache_seeds=seeds,
                         work_dir=Path(args.work_dir).resolve(strict=True) if args.work_dir else None,
                         max_jobs=args.max_jobs, checkpoint_every=args.checkpoint_every,
                         job_timeout=args.job_timeout, ipc_timeout=args.ipc_timeout,
                         lease_seconds=args.lease_seconds, memory_mb=args.slot_memory_mb,
                         idle_seconds=(args.idle_seconds or 60) if persisted else None)


def tls_context(cert, key):
    if bool(cert) != bool(key):
        raise ValueError("configure both --tls-cert and --tls-key")
    if not cert:
        return None
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.options |= getattr(ssl, "OP_NO_RENEGOTIATION", 0)
    tls.load_cert_chain(cert, key)
    return tls


@contextmanager
def on_stop(callback):
    once = Lock()
    previous = {}

    def stop(*_):
        if once.acquire(blocking=False):
            callback()

    try:
        for name in ("SIGINT", "SIGTERM", "SIGUSR1", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is not None:
                previous[sig] = signal.signal(sig, stop)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def serve(args):
    from .server import Gateway, validate_address
    from .store import SQLiteStore

    tls = tls_context(args.tls_cert, args.tls_key)
    validate_address(args.host, args.port, tls)
    writer = nullcontext()
    readers = nullcontext()
    read_result = None
    if args.mariadb_config:
        from .mariadb import MariaDBStore

        with open(args.mariadb_config, encoding="utf-8-sig") as config:
            settings = json.load(config)
        if not isinstance(settings, dict):
            raise ValueError("--mariadb-config must contain a JSON object")
        try:
            store = MariaDBStore(**settings)
        except TypeError as error:
            raise ValueError("invalid MariaDB connection options in --mariadb-config") from error
    else:
        store = SQLiteStore(args.db)
        readers = store.readers()
        read_result = store.get_result_for_http
        if os.environ.get('PID_SERVICE_QUEUE_WRITER') != '0':
            writer = store.writer()
    node = Workers(store, args.slots, args.worker_id, options(args))
    result_grace = 0 if os.environ.get('PID_SERVICE_LOCAL_RESULT') == '0' else .05
    with writer, readers, Gateway((args.host, args.port), store, tokens(args.tokens), max_pending=args.max_pending,
                         max_requests=args.max_requests, tls=tls, wake=node.wake,
                         result_grace=result_grace, read_result=read_result) as gateway:
        def drain():
            gateway.begin_drain()
            node.begin_drain()
            gateway.shutdown()

        with on_stop(lambda: Thread(target=drain, daemon=True).start()):
            node.on_finished = gateway.results.publish
            node.start()
            host, port = gateway.server_address
            print(f"{'https' if tls else 'http'}://{host}:{port}", flush=True)
            try:
                gateway.serve_forever(poll_interval=0.15)
            finally:
                gateway.begin_drain()
                node.begin_drain()
                deadline = monotonic() + args.drain_seconds
                try:
                    # serve_forever has released its selector. Accepted requests
                    # own separate sockets and can finish sending their replies.
                    gateway.server_close()
                    if not gateway.drain_writes(args.drain_seconds):
                        logging.warning("gateway drain expired with write responses still in flight")
                finally:
                    node.close(max(0, deadline - monotonic()))
    return 0


def _read_bundle(file, includes, optimize):
    entry = Path(file).resolve(strict=True)
    files = {entry.name: entry.read_text(encoding="utf-8-sig")}
    for name in includes:
        source = (entry.parent / name).resolve(strict=True)
        relative = source.relative_to(entry.parent).as_posix()
        files[relative] = source.read_text(encoding="utf-8-sig")
    return validate_bundle({"entry": entry.name, "files": files, "optimize": optimize})


def command(args):
    token = os.environ.get("PID_SERVICE_TOKEN")
    if not token:
        raise ValueError("set PID_SERVICE_TOKEN")
    client = Client(args.url, token)
    if args.action in ("run", "submit"):
        job = client.submit(_read_bundle(args.file, args.include, args.optimize), key=args.key)
    else:
        job_id = job_id_segment(args.id)
        job = getattr(client, args.action)(job_id)
    if args.action == "run":
        job_id = job["id"]
        deadline = monotonic() + args.wait
        with client.read_session():
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0 and not is_terminal(job["state"]):
                    raise RuntimeError(f"wait expired for job {job_id}")
                wait_ms = 0 if is_terminal(job["state"]) else min(500, int(remaining * 1000))
                job = client.result(job_id, wait_ms=wait_ms)
                if is_terminal(job["state"]):
                    sys.stdout.write(job["stdout"])
                    sys.stderr.write(job["stderr"])
                    return job["returncode"]
                sleep(0.025)
    print(encode(job).decode("ascii"))
    return 0


def cache_command(args):
    from .cache import CacheCatalog

    catalog = CacheCatalog(args.catalog, max_bytes=1 << 30)
    if args.cache_action == "publish":
        print(catalog.publish(args.source))
    elif args.cache_action == "ingest":
        print(catalog.ingest(args.digest, args.source))
    elif args.cache_action == "materialize":
        print(catalog.materialize(args.digest, args.destination))
    else:
        print(catalog.artifact_path(args.digest))
    return 0


def positive_integer(value):
    number = int(value)
    if not 1 <= number <= 1_000_000:
        raise argparse.ArgumentTypeError("expected a positive integer in range")
    return number


def duration(value):
    number = float(value)
    if not isfinite(number) or not 0 < number <= 86_400:
        raise argparse.ArgumentTypeError("invalid duration in seconds")
    return number


def execution_options(parser):
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--gmp", metavar="EXE")
    backend.add_argument("--bundled-gmp", action="store_true", help="use the GMP executable from this wheel")
    parser.add_argument("--slots", type=int, default=1)
    parser.add_argument("--cache-dir")
    parser.add_argument("--cache-catalog")
    parser.add_argument("--cache-seeds")
    parser.add_argument("--work-dir")
    parser.add_argument("--slot-memory-mb", type=positive_integer)
    parser.add_argument("--max-jobs", type=positive_integer, default=256)
    parser.add_argument("--idle-seconds", type=duration, help="park idle slots with a persistent GMP cache")
    parser.add_argument("--checkpoint-every", type=positive_integer, default=16)
    parser.add_argument("--job-timeout", type=duration, default=120)
    parser.add_argument("--ipc-timeout", type=duration, default=60)
    parser.add_argument("--lease-seconds", type=duration, default=15)
    parser.add_argument("--drain-seconds", type=duration, default=10)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pid-service")
    parser.add_argument("--verbose", action="store_true")
    modes = parser.add_subparsers(dest="action", required=True)
    gateway = modes.add_parser("serve")
    storage = gateway.add_mutually_exclusive_group(required=True)
    storage.add_argument("--db")
    storage.add_argument("--mariadb-config")
    gateway.add_argument("--host", default="127.0.0.1")
    gateway.add_argument("--port", type=int, default=8080)
    gateway.add_argument("--tokens")
    gateway.add_argument("--tls-cert")
    gateway.add_argument("--tls-key")
    gateway.add_argument("--max-pending", type=positive_integer, default=256)
    gateway.add_argument("--max-requests", type=positive_integer, default=64)
    gateway.add_argument("--worker-id", default="local")
    execution_options(gateway)
    cache = modes.add_parser("cache")
    cache.add_argument("--catalog", required=True)
    operations = cache.add_subparsers(dest="cache_action", required=True)
    operations.add_parser("publish").add_argument("source")
    ingest = operations.add_parser("ingest")
    ingest.add_argument("digest")
    ingest.add_argument("source")
    materialize = operations.add_parser("materialize")
    materialize.add_argument("digest")
    materialize.add_argument("destination")
    operations.add_parser("verify").add_argument("digest")
    backup = modes.add_parser("backup")
    backup.add_argument("--db", required=True)
    backup.add_argument("destination")
    mcp = modes.add_parser("mcp", help="serve MCP over stdio for an existing PID service")
    mcp.add_argument("--url", default="http://127.0.0.1:8080")
    for action in ("submit", "run", "job", "result", "cancel"):
        form = modes.add_parser(action)
        form.add_argument("--url", default="http://127.0.0.1:8080")
        if action in ("submit", "run"):
            form.add_argument("file")
            form.add_argument("--include", action="append", default=[])
            form.add_argument("--key")
            form.add_argument("--no-optimize", dest="optimize", action="store_false")
            if action == "run":
                form.add_argument("--wait", type=duration, default=600)
        else:
            form.add_argument("id")
    args = parser.parse_args(argv)
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    try:
        if args.action == "serve":
            if not 5 <= args.lease_seconds <= 300:
                raise ValueError("invalid lease duration")
            identifier(args.worker_id)
            if not 1 <= args.slots <= 1024:
                raise ValueError("invalid slot count")
            if len(args.worker_id) > 122:
                raise ValueError("worker ID is too long")
            return serve(args)
        if args.action == "cache":
            return cache_command(args)
        if args.action == "backup":
            from .backup import backup_queue

            print(backup_queue(args.db, args.destination))
            return 0
        if args.action == "mcp":
            from .mcp import run_mcp

            token = os.environ.get("PID_SERVICE_TOKEN")
            if not token:
                raise ValueError("set PID_SERVICE_TOKEN")
            return run_mcp(args.url, token)
        return command(args)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        parser.exit(2, f"pid-service: {error}\n")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(main())
