"""Service-local writer for a durable SQLite request store."""

from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from sqlite3 import Connection
from threading import Condition, Thread
from time import perf_counter_ns

from .trace import TRACE


@dataclass(slots=True)
class _Write:
    op: str
    run: Callable[[Connection], object]
    details: dict | None
    queued: int | None
    reply: Future = field(default_factory=Future)


class SQLiteWriter:
    def __init__(self, connect):
        self.connect = connect
        self.pending = deque()
        self.available = Condition()
        self.ready = Future()
        self.closed = False
        self.failure = None
        self.thread = Thread(target=self._serve, name='pid-sqlite-writer')

    def __enter__(self):
        self.thread.start()
        self.ready.result()
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        with self.available:
            self.closed = True
            self.available.notify_all()
        self.thread.join()

    def write(self, op, run, details):
        queued = perf_counter_ns() if TRACE is not None else None
        item = _Write(op, run, details, queued)
        with self.available:
            self.available.wait_for(lambda: self.closed or len(self.pending) < 256)
            if self.closed:
                raise RuntimeError('the PID queue writer is closed') from self.failure
            self.pending.append(item)
            self.available.notify_all()
        return item.reply.result()

    def _serve(self):
        batch = []
        try:
            with self.connect() as db:
                self.ready.set_result(None)
                while True:
                    with self.available:
                        self.available.wait_for(lambda: self.closed or self.pending)
                        if not self.pending:
                            break
                        batch = [self.pending.popleft() for _ in range(min(16, len(self.pending)))]
                        self.available.notify_all()
                    self._commit(db, batch)
                    batch.clear()
        except BaseException as error:
            if not self.ready.done():
                self.ready.set_exception(error)
            with self.available:
                self.failure = error
                self.closed = True
                batch.extend(self.pending)
                self.pending.clear()
                self.available.notify_all()
            for item in batch:
                if not item.reply.done():
                    item.reply.set_exception(error)

    @staticmethod
    def _commit(db, batch):
        timing = {} if TRACE is not None else None
        replies = []
        try:
            with db:
                if timing is not None:
                    timing['begin_ns'] = perf_counter_ns()
                db.execute('BEGIN IMMEDIATE')
                if timing is not None:
                    timing['acquired_ns'] = perf_counter_ns()
                for item in batch:
                    db.execute('SAVEPOINT pid_request')
                    try:
                        result = item.run(db)
                    except Exception as error:
                        db.execute('ROLLBACK TO pid_request')
                        replies.append((None, error))
                    else:
                        replies.append((result, None))
                    db.execute('RELEASE pid_request')
                if timing is not None:
                    timing['commit_ns'] = perf_counter_ns()
        except Exception as error:
            replies = [(None, error)] * len(batch)

        if TRACE is not None:
            completed = perf_counter_ns()
            for item, (_, error) in zip(batch, replies, strict=True):
                TRACE.event('sqlite.write', ns=completed, op=item.op, batch=len(batch),
                            start_ns=item.queued, queued_ns=item.queued,
                            outcome='aborted' if error is not None else 'committed',
                            **(item.details or {}), **timing)
        for item, (result, error) in zip(batch, replies, strict=True):
            if error is None:
                item.reply.set_result(result)
            else:
                item.reply.set_exception(error)
