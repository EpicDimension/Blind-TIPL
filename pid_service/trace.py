"""Opt-in monotonic timing records for the local service benchmark."""

import atexit
from contextlib import contextmanager
import json
import logging
import os
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread, get_ident
from time import perf_counter_ns

from .protocol import IDENTIFIER_LENGTH, identifier


ENV = "PID_SERVICE_TRACE"
JOB_OVERHEAD = len(',"trace_job":""') + IDENTIFIER_LENGTH


def trace_identifier(value):
    try:
        return identifier(value)
    except ValueError:
        return None


class Trace:
    def __init__(self, prefix):
        self.pid = os.getpid()
        self.prefix = os.path.abspath(prefix)
        self.pending = Queue(maxsize=4096)
        self.stop = Event()
        self.dropped = 0
        self.lock = Lock()
        self.thread = Thread(target=self._write, daemon=True, name="pid-trace")
        self.thread.start()
        atexit.register(self.close)

    def event(self, name, *, ns=None, **fields):
        if self.stop.is_set():
            return
        record = {"event": name, "ns": perf_counter_ns() if ns is None else ns,
                  "pid": self.pid, "thread": get_ident(), **fields}
        with self.lock:
            if self.stop.is_set():
                return
            try:
                self.pending.put_nowait(record)
            except Full:
                self.dropped += 1

    @contextmanager
    def span(self, name, **fields):
        start = perf_counter_ns()
        try:
            yield
        finally:
            self.event(name, start_ns=start, **fields)

    def close(self):
        with self.lock:
            self.stop.set()
        self.thread.join(1)

    def _write(self):
        try:
            with open(f"{self.prefix}.{self.pid}.jsonl", "a", encoding="utf-8", newline="\n") as output:
                remaining = 1 << 19
                while remaining:
                    try:
                        record = self.pending.get(timeout=.05)
                    except Empty:
                        output.flush()
                        if self.stop.is_set() and self.pending.empty():
                            break
                    else:
                        output.write(json.dumps(record, separators=(",", ":")) + "\n")
                        remaining -= 1
                else:
                    with self.lock:
                        self.stop.set()
                        self.dropped += self.pending.qsize()
                with self.lock:
                    dropped = self.dropped
                output.write(json.dumps({"event": "trace.end", "pid": self.pid,
                                         "dropped": dropped, "ns": perf_counter_ns()}) + "\n")
        except (OSError, TypeError, ValueError):
            with self.lock:
                self.stop.set()
            logging.warning("cannot write PID service timings", exc_info=True)


TRACE = Trace(prefix) if (prefix := os.environ.get(ENV)) else None
