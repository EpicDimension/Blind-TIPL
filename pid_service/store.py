"""Durable PID service requests and fenced worker leases."""

from contextlib import closing, contextmanager
import json
import math
from pathlib import Path
import sqlite3
from threading import Condition, Thread
import time
from uuid import uuid4

from .result_pages import (decode_result_page, decode_result_ranges, encode_indexed_result,
                           index_existing_result, slice_result)
from .result_pages import json_object as _json_object
from .trace import TRACE, perf_counter_ns


class ConflictError(ValueError):
    """A project reused an idempotency key with a different payload."""


class CapacityError(RuntimeError):
    """The project already has its allowed number of pending requests."""


_FIELDS = ('id, project, state, payload, attempt, result, '
           'worker, lease_until, created_at, updated_at')
_STATUS_FIELDS = 'id, project, state, lease_until, created_at, updated_at'
_RESULT_FIELDS = _STATUS_FIELDS + ', result'
_ACTIVE = "state IN ('queued', 'running')"
_HTTP_RESULT_FIELDS = 'id, project, state, ' + ', '.join(
    f'CASE WHEN {_ACTIVE} THEN {name} END AS {name}'
    for name in ('lease_until', 'created_at', 'updated_at')
) + ', result'

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pid_service_requests (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    project TEXT NOT NULL,
    request_key TEXT,
    state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    payload TEXT NOT NULL,
    attempt TEXT,
    result TEXT,
    worker TEXT,
    lease_until REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (project, request_key),
    CHECK ((state = 'running' AND attempt IS NOT NULL AND worker IS NOT NULL AND lease_until IS NOT NULL)
        OR (state <> 'running' AND attempt IS NULL AND worker IS NULL AND lease_until IS NULL)),
    CHECK (result IS NULL OR state IN ('succeeded', 'failed'))
)
"""

_RESULT_INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS pid_service_result_index (
    job_id TEXT PRIMARY KEY NOT NULL REFERENCES pid_service_requests(id) ON DELETE CASCADE,
    page_index BLOB NOT NULL
) WITHOUT ROWID
"""


def _text(value, name):
    if not isinstance(value, str) or not value:
        raise ValueError(f'{name} must be a nonempty string')
    return value


def _job(row):
    if row is None:
        return None
    job = dict(row)
    job['payload'] = json.loads(job['payload'])
    if job['result'] is not None:
        job['result'] = json.loads(job['result'])
    return job


def _public_job(row):
    if row is None:
        return None
    job = dict(row)
    if job.get('result') is not None:
        job['result'] = json.loads(job['result'])
    return job


def _pending_limit(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError('max_pending must be a nonnegative integer or None')
    return value


def _claim_projects(projects, preferred_project):
    if isinstance(projects, str):
        raise ValueError('projects must be an iterable of project names')
    allowed = tuple(dict.fromkeys(_text(p, 'project') for p in projects))
    if preferred_project is not None:
        _text(preferred_project, 'preferred_project')
        if allowed and preferred_project not in allowed:
            preferred_project = None
    return allowed, preferred_project


def _lease_seconds(value):
    if type(value) not in (int, float):
        raise ValueError('lease_seconds must be a positive finite number')
    try:
        seconds = float(value)
    except OverflowError as error:
        raise ValueError('lease_seconds must be a positive finite number') from error
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError('lease_seconds must be a positive finite number')
    return seconds


def _deadline(now, seconds):
    expires = now + seconds
    if not math.isfinite(expires) or expires <= now:
        raise ValueError('lease deadline cannot be represented')
    return expires


class _Readers:
    """Reuse at most a few idle readers even with short-lived HTTP threads."""

    def __init__(self, path, connect, max_idle=8, idle_seconds=10):
        self._path = path
        self._connect = connect
        self._max_idle = max_idle
        self._lock = Condition()
        self._idle = []
        self._identity = None
        self._closed = False
        self._idle_seconds = idle_seconds
        self._reaper = Thread(target=self._expire, name='pid-sqlite-readers', daemon=True)
        self._reaper.start()

    def close(self):
        with self._lock:
            self._closed = True
            idle, self._idle = self._idle, []
            self._lock.notify_all()
        for db, _ in idle:
            db.close()
        self._reaper.join()

    def _expire(self):
        with self._lock:
            while not self._closed:
                now = time.monotonic()
                expired = [(db, deadline) for db, deadline in self._idle if deadline <= now]
                self._idle = [(db, deadline) for db, deadline in self._idle if deadline > now]
                for db, _ in expired:
                    db.close()
                timeout = min((deadline - now for _, deadline in self._idle), default=None)
                self._lock.wait(timeout)

    @contextmanager
    def borrow(self):
        identity = self._file_identity()
        with self._lock:
            obsolete = []
            if identity != self._identity:
                obsolete, self._idle = self._idle, []
                self._identity = identity
            db = self._idle.pop()[0] if self._idle else None
        for stale, _ in obsolete:
            stale.close()
        if db is None:
            db = self._connect(pooled=True)
            if identity != self._file_identity():
                identity = None
        try:
            yield db
            if db.in_transaction:
                db.rollback()
        except BaseException:
            db.close()
            raise
        else:
            with self._lock:
                if (not self._closed and identity is not None and identity == self._identity
                        and len(self._idle) < self._max_idle):
                    self._idle.append((db, time.monotonic() + self._idle_seconds))
                    self._lock.notify()
                    return
            db.close()

    def _file_identity(self):
        try:
            info = self._path.stat()
        except OSError:
            return None
        return (info.st_dev, info.st_ino) if info.st_ino else None


class SQLiteStore:
    """File-backed request store. Separate processes can open the same path.

    Claims and expiry are evaluated inside the write transaction. A lease is
    active strictly before its deadline. Every reclaim issues a new attempt.
    """

    def __init__(self, path, *, timeout=30, clock=time.time, wal=False):
        if str(path) == ':memory:':
            raise ValueError('SQLiteStore needs a durable database path')
        self.path = Path(path).absolute()
        # A reader may need to recover the journal of an interrupted writer.
        self._read_uri = self.path.as_uri() + '?mode=rw'
        self._timeout = timeout
        self._clock = clock
        self._writer = None
        self._readers = None
        if wal:
            with self._connection() as db:
                self._check_queue(db)
                mode, = db.execute('PRAGMA journal_mode=WAL').fetchone()
                if mode != 'wal':
                    raise ValueError('cannot use WAL for the PID request store')
        with self._write() as db:
            self._check_queue(db)
            db.execute(_SCHEMA)
            db.execute(_RESULT_INDEX_SCHEMA)
            self._encoding, = db.execute('PRAGMA encoding').fetchone()
            self._ascii_width = 1 if self._encoding == 'UTF-8' else 2
            db.execute(f'CREATE INDEX IF NOT EXISTS pid_service_active_seq '
                       f'ON pid_service_requests (seq) WHERE {_ACTIVE}')
            db.execute(f'CREATE INDEX IF NOT EXISTS pid_service_active_project '
                       f'ON pid_service_requests (project, seq) WHERE {_ACTIVE}')

    @staticmethod
    def _check_queue(db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='d0_meta'").fetchone():
            raise ValueError('request store requires a separate database from the D0 cache')

    @contextmanager
    def writer(self):
        from .sqlite_writer import SQLiteWriter

        if self._writer is not None:
            raise RuntimeError('the PID queue writer is already active')
        try:
            with SQLiteWriter(self._connection) as writer:
                self._writer = writer
                yield
        finally:
            self._writer = None

    def close(self):
        """Release owned idle readers and finish any queued writes."""
        if self._readers is not None:
            self._readers.close()
        if self._writer is not None:
            self._writer.close()

    @contextmanager
    def readers(self):
        """Share a bounded pool of readers while the service owns this queue."""
        if self._readers is not None:
            raise RuntimeError('the PID queue readers are already active')
        with closing(_Readers(self.path, self._open_reader)) as pool:
            self._readers = pool
            try:
                yield
            finally:
                self._readers = None

    @contextmanager
    def _connection(self, *, timeout=None):
        db = sqlite3.connect(self.path, timeout=self._timeout if timeout is None else timeout,
                             isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA synchronous=FULL')
            yield db
        finally:
            db.close()

    @contextmanager
    def _write(self, op='schema', *, details=None, timeout=None):
        connection = self._connection() if timeout is None else self._connection(timeout=timeout)
        if TRACE is None:
            with connection as db, db:
                db.execute('BEGIN IMMEDIATE')
                yield db
            return

        timing = {'start_ns': perf_counter_ns()}
        completed = None
        outcome = 'aborted'
        try:
            with connection as db:
                with db:
                    timing['begin_ns'] = perf_counter_ns()
                    db.execute('BEGIN IMMEDIATE')
                    timing['acquired_ns'] = perf_counter_ns()
                    try:
                        yield db
                    finally:
                        timing['commit_ns'] = perf_counter_ns()
                completed = perf_counter_ns()
                outcome = 'committed'
        finally:
            TRACE.event('sqlite.write', ns=completed, op=op, outcome=outcome, **(details or {}), **timing)

    def _transact(self, op, run, details):
        writer = self._writer
        if writer is not None:
            return writer.write(op, run, details)
        with self._write(op, details=details) as db:
            return run(db)

    @staticmethod
    def _get(db, project, id):
        return _job(db.execute(f'SELECT {_FIELDS} FROM pid_service_requests WHERE project=? AND id=?',
                               (project, id)).fetchone())

    def submit(self, project, key, payload, *, max_pending=None):
        _text(project, 'project')
        if key is not None:
            _text(key, 'key')
        encoded = _json_object(payload)
        limit = _pending_limit(max_pending)
        details = {} if TRACE is not None else None

        def write(db):
            if key is not None:
                row = db.execute(f'SELECT {_FIELDS} FROM pid_service_requests WHERE project=? AND request_key=?',
                                 (project, key)).fetchone()
                if row is not None:
                    if row['payload'] != encoded:
                        raise ConflictError('idempotency key has a different payload')
                    if details is not None:
                        details['job'] = row['id']
                    return _job(row)
            if limit is not None:
                pending, = db.execute(f'SELECT count(*) FROM pid_service_requests '
                                      f'WHERE project=? AND {_ACTIVE}', (project,)).fetchone()
                if pending >= limit:
                    raise CapacityError('project pending request limit reached')
            id = uuid4().hex
            if details is not None:
                details['job'] = id
            now = self._clock()
            db.execute("INSERT INTO pid_service_requests "
                       "(id, project, request_key, state, payload, created_at, updated_at) "
                       "VALUES (?, ?, ?, 'queued', ?, ?, ?)", (id, project, key, encoded, now, now))
            return self._get(db, project, id)

        return self._transact('submit', write, details)

    def get(self, project, id):
        start = perf_counter_ns() if TRACE is not None else None
        result = None
        try:
            with self._read_connection() as db:
                result = self._get(db, project, id)
            return result
        finally:
            if TRACE is not None:
                TRACE.event('sqlite.read', op='get', start_ns=start, job=result['id'] if result else None)

    def get_status(self, project, id, *, request=None):
        return self._read_public(project, id, _STATUS_FIELDS, 'get_status', request)

    def get_result(self, project, id, *, request=None):
        return self._read_public(project, id, _RESULT_FIELDS, 'get_result', request)

    def get_result_for_http(self, project, id, *, request=None):
        # Terminal HTTP replies use just identity, state and result. SQLite
        # would walk past the overflow pages to obtain the unused timestamps.
        row = self._read_public(project, id, _HTTP_RESULT_FIELDS, 'get_result', request)
        if row is not None and row['state'] in ('succeeded', 'failed', 'cancelled'):
            return {key: row[key] for key in ('id', 'project', 'state', 'result')}
        return row

    def _open_reader(self, *, pooled=False):
        db = sqlite3.connect(self._read_uri, uri=True, timeout=self._timeout, isolation_level=None,
                             check_same_thread=not pooled)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
        except BaseException:
            db.close()
            raise
        return db

    def _read_connection(self):
        pool = self._readers
        return closing(self._open_reader()) if pool is None else pool.borrow()

    def get_result_page(self, project, id, *, stdout_offset, stderr_offset, limit, request=None,
                        include_terminal_status=True):
        start = perf_counter_ns() if TRACE is not None else None
        job = None
        try:
            with self._read_connection() as db:
                db.execute('BEGIN')
                # Reading trailing timestamps on indexed terminal rows would walk
                # past the full BLOB even if the HTTP response only needs one page.
                fields = _STATUS_FIELDS if include_terminal_status else 'id, project, state'
                row = db.execute(f'SELECT seq, {fields}, page_index, CASE '
                                 "WHEN page_index IS NULL AND state IN ('succeeded','failed') "
                                 'THEN result END AS legacy_result '
                                 'FROM pid_service_requests LEFT JOIN pid_service_result_index '
                                 'ON job_id=id WHERE project=? AND id=?', (project, id)).fetchone()
                if row is None:
                    return None
                job = dict(row)
                seq, index = job.pop('seq'), job.pop('page_index')
                encoded = job.pop('legacy_result')
                job['result'] = None
                if job['state'] not in ('succeeded', 'failed'):
                    if not include_terminal_status and job['state'] in ('queued', 'running'):
                        job.update(db.execute(f'SELECT {_STATUS_FIELDS} FROM pid_service_requests WHERE seq=?',
                                              (seq,)).fetchone())
                    return job
                if index is not None:
                    job['result'] = self._read_indexed_page(
                        db, seq, index, stdout_offset, stderr_offset, limit)
                    return job
            if encoded is not None:
                result = json.loads(encoded)
                index = index_existing_result(encoded, result)
                if index is not None:
                    self._remember_result_index(id, index)
                job['result'] = slice_result(result, stdout_offset, stderr_offset, limit)
            return job
        finally:
            if TRACE is not None:
                TRACE.event('sqlite.read', op='get_result_page', request=request, start_ns=start,
                            job=job['id'] if job else None)

    def _read_indexed_page(self, db, seq, index, stdout_offset, stderr_offset, limit):
        width, encoding = self._ascii_width, self._encoding
        blobopen = getattr(db, 'blobopen', None)
        if blobopen is not None:
            with blobopen('pid_service_requests', 'result', seq, readonly=True) as blob:
                def read_range(start, end):
                    blob.seek(start * width)
                    return blob.read((end - start) * width).decode(encoding)

                return decode_result_page(index, read_range, stdout_offset, stderr_offset, limit)

        def read_ranges(ranges):
            spans = [bounds for bounds in ranges if bounds is not None]
            columns = ', '.join('substr(CAST(result AS BLOB), ?, ?)' for _ in spans)
            parameters = tuple(value for start, end in spans
                               for value in (start * width + 1, (end - start) * width))
            fragments = iter(db.execute(f'SELECT {columns} FROM pid_service_requests WHERE seq=?',
                                        (*parameters, seq)).fetchone())
            return tuple(next(fragments).decode(encoding) if bounds is not None else None
                         for bounds in ranges)

        return decode_result_ranges(index, read_ranges, stdout_offset, stderr_offset, limit)

    def _remember_result_index(self, id, index):
        # Terminal results are immutable. Other readers can build the same index, and
        # an external writer need not wait for this optional update.
        try:
            with self._write('result_index', details={'job': id} if TRACE is not None else None,
                             timeout=0) as db:
                db.execute('INSERT OR IGNORE INTO pid_service_result_index (job_id, page_index) VALUES (?, ?)',
                           (id, index))
        except sqlite3.OperationalError as error:
            code = getattr(error, 'sqlite_errorcode', None)
            if code is None:
                busy = str(error) in ('database is locked', 'database table is locked')
            else:
                busy = (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            if not busy:
                raise

    def _read_public(self, project, id, fields, operation, request):
        timing = {'start_ns': perf_counter_ns()} if TRACE is not None else None
        job = None
        try:
            with self._read_connection() as db:
                if timing is not None:
                    timing['select_ns'] = perf_counter_ns()
                row = db.execute(f'SELECT {fields} FROM pid_service_requests WHERE project=? AND id=?',
                                 (project, id)).fetchone()
                if timing is not None:
                    timing['fetched_ns'] = perf_counter_ns()
            if timing is not None:
                timing['decode_ns'] = perf_counter_ns()
            job = _public_job(row)
            return job
        finally:
            if timing is not None:
                TRACE.event('sqlite.read', op=operation, request=request,
                            job=job['id'] if job else None, **timing)

    def cancel(self, project, id):
        details = {} if TRACE is not None else None

        def write(db):
            db.execute(f"UPDATE pid_service_requests SET state='cancelled', attempt=NULL, worker=NULL, "
                       f"lease_until=NULL, updated_at=? WHERE project=? AND id=? AND {_ACTIVE}",
                       (self._clock(), project, id))
            result = self._get(db, project, id)
            if details is not None and result:
                details['job'] = result['id']
            return result

        return self._transact('cancel', write, details)

    def waiting(self, limit):
        if TRACE is None:
            return self._waiting(limit)
        with TRACE.span('sqlite.read', op='waiting', limit=limit):
            return self._waiting(limit)

    def _waiting(self, limit):
        with self._read_connection() as db:
            return list(db.execute(f"SELECT id, project FROM pid_service_requests WHERE {_ACTIVE} "
                                   "AND (state='queued' OR lease_until<=?) ORDER BY seq LIMIT ?",
                                   (self._clock(), limit)))

    def claim_many(self, assignments, lease_seconds):
        seconds = _lease_seconds(lease_seconds)
        assignments = tuple((_text(worker, 'worker'), job_id) for worker, job_id in assignments)
        tracked = [] if TRACE is not None else None

        def write(db):
            rows = []
            now = self._clock()
            deadline = _deadline(now, seconds)
            for worker, job_id in assignments:
                if tracked is not None and len(tracked) < 64:
                    tracked.append(job_id)
                written = db.execute("UPDATE pid_service_requests SET state='running', attempt=?, worker=?, "
                                     "lease_until=?, updated_at=? WHERE id=? AND "
                                     "(state='queued' OR (state='running' AND lease_until<=?))",
                                     (uuid4().hex, worker, deadline, now, job_id, now))
                rows.append(db.execute(f"SELECT {_FIELDS} FROM pid_service_requests WHERE id=?",
                                       (job_id,)).fetchone() if written.rowcount else None)
            return rows

        rows = self._transact('claim_many', write, {'jobs': tracked} if tracked is not None else None)
        return list(map(_job, rows))

    def claim(self, worker, lease_seconds, *, projects=(), preferred_project=None):
        _text(worker, 'worker')
        seconds = _lease_seconds(lease_seconds)
        allowed, preferred = _claim_projects(projects, preferred_project)
        details = {} if TRACE is not None else None

        def write(db):
            now = self._clock()
            deadline = _deadline(now, seconds)
            query = (f"SELECT project, id FROM pid_service_requests WHERE {_ACTIVE} "
                     "AND (state='queued' OR lease_until<=?)")
            selected = None
            if preferred is not None:
                selected = db.execute(query + ' AND project=? ORDER BY seq LIMIT 1', (now, preferred)).fetchone()
            if selected is None:
                if allowed:
                    query += ' AND project IN (' + ','.join('?' for _ in allowed) + ')'
                selected = db.execute(query + ' ORDER BY seq LIMIT 1', (now, *allowed)).fetchone()
            if selected is None:
                return None
            project, id = selected
            if details is not None:
                details['job'] = id
            db.execute("UPDATE pid_service_requests SET state='running', attempt=?, worker=?, "
                       "lease_until=?, updated_at=? WHERE id=?", (uuid4().hex, worker, deadline, now, id))
            return self._get(db, project, id)

        return self._transact('claim', write, details)

    def heartbeat(self, id, attempt, lease_seconds):
        seconds = _lease_seconds(lease_seconds)

        def write(db):
            now = self._clock()
            written = db.execute("UPDATE pid_service_requests SET lease_until=?, updated_at=? "
                                 "WHERE id=? AND attempt=? AND state='running' AND lease_until>?",
                                 (_deadline(now, seconds), now, id, attempt, now))
            return written.rowcount == 1

        return self._transact('heartbeat', write, {'job': id} if TRACE is not None else None)

    def finish(self, id, attempt, state, result):
        if state not in ('succeeded', 'failed'):
            raise ValueError('finish state must be succeeded or failed')
        encoded, index = (None, None) if result is None else encode_indexed_result(result)

        def write(db):
            now = self._clock()
            written = db.execute("UPDATE pid_service_requests SET state=?, result=?, attempt=NULL, "
                                 "worker=NULL, lease_until=NULL, updated_at=? "
                                 "WHERE id=? AND attempt=? AND state='running' AND lease_until>?",
                                 (state, encoded, now, id, attempt, now))
            if written.rowcount and index is not None:
                db.execute('INSERT INTO pid_service_result_index (job_id, page_index) VALUES (?, ?)', (id, index))
            return written.rowcount == 1

        return self._transact('finish', write, {'job': id} if TRACE is not None else None)
