"""Optional shared request store backed by MariaDB InnoDB."""

from contextlib import closing, contextmanager, suppress
from functools import partial
from hashlib import sha256
import json
from uuid import uuid4

from .result_pages import decode_result_ranges, encode_indexed_result, index_existing_result, slice_result
from .store import (CapacityError, ConflictError, _ACTIVE, _FIELDS, _RESULT_FIELDS, _STATUS_FIELDS,
                    _claim_projects, _deadline, _job, _json_object, _lease_seconds, _pending_limit,
                    _public_job, _text)


_PROJECT_SCHEMA = """
CREATE TABLE IF NOT EXISTS pid_service_projects (
    digest BINARY(32) PRIMARY KEY
) ENGINE=InnoDB
"""

_REQUEST_SCHEMA = """
CREATE TABLE IF NOT EXISTS pid_service_requests (
    seq BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    id VARBINARY(32) NOT NULL UNIQUE,
    project_digest BINARY(32) NOT NULL,
    project LONGBLOB NOT NULL,
    key_digest BINARY(32),
    request_key LONGBLOB,
    state ENUM('queued', 'running', 'succeeded', 'failed', 'cancelled') NOT NULL,
    payload LONGBLOB NOT NULL,
    attempt VARBINARY(32),
    result LONGBLOB,
    worker LONGBLOB,
    lease_until DOUBLE,
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX by_request_key (project_digest, key_digest),
    INDEX by_project_state (project_digest, state, seq),
    INDEX by_state (state, seq),
    CHECK ((state = 'running' AND attempt IS NOT NULL AND worker IS NOT NULL AND lease_until IS NOT NULL)
        OR (state <> 'running' AND attempt IS NULL AND worker IS NULL AND lease_until IS NULL)),
    CHECK (result IS NULL OR state IN ('succeeded', 'failed'))
) ENGINE=InnoDB
"""

_RESULT_PAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS pid_service_result_pages (
    job_id VARBINARY(32) PRIMARY KEY,
    page_index LONGBLOB NOT NULL,
    FOREIGN KEY (job_id) REFERENCES pid_service_requests(id) ON DELETE CASCADE
) ENGINE=InnoDB
"""


def _bytes(value):
    return value.encode() if isinstance(value, str) else None


def _digest(value):
    return sha256(value).digest()


def _now(cursor):
    cursor.execute("SELECT TIMESTAMPDIFF(MICROSECOND, '1970-01-01 00:00:00', UTC_TIMESTAMP(6)) AS now_us")
    return cursor.fetchone()['now_us'] / 1_000_000


def _returned_job(row):
    if row is None:
        return None
    job = _job(row)
    for name in ('id', 'project', 'attempt', 'worker'):
        if job[name] is not None:
            job[name] = job[name].decode()
    return job


def _public_identity(job):
    if job is not None:
        job["id"] = job["id"].decode()
        job["project"] = job["project"].decode()
    return job


class _RolledBackDeadlock(Exception):
    """InnoDB aborted a statement and rollback completed before any COMMIT."""


class MariaDBStore:
    """Use Connector/Python connection options or a fresh DB-API connection factory."""

    def __init__(self, *, connect=None, **options):
        if connect is None:
            try:
                import mariadb
            except ImportError as error:
                raise RuntimeError('MariaDBStore requires MariaDB Connector/Python (mariadb)') from error
            connect = partial(mariadb.connect, **options)
        elif options:
            raise TypeError('connection options cannot be combined with a connection factory')
        self._connect = connect
        with self._connection() as (db, cursor):
            cursor.execute(_PROJECT_SCHEMA)
            cursor.execute(_REQUEST_SCHEMA)
            cursor.execute(_RESULT_PAGE_SCHEMA)
            cursor.execute("SELECT ENGINE AS storage_engine FROM information_schema.TABLES "
                           "WHERE TABLE_SCHEMA=DATABASE() "
                           "AND TABLE_NAME IN ('pid_service_projects', 'pid_service_requests', "
                           "'pid_service_result_pages')")
            if tuple(row['storage_engine'] for row in cursor.fetchall()) != ('InnoDB',) * 3:
                raise RuntimeError('MariaDB request tables must use InnoDB')
            db.commit()

    @contextmanager
    def _connection(self):
        with closing(self._connect()) as db, closing(db.cursor(dictionary=True, buffered=True)) as cursor:
            yield db, cursor

    @contextmanager
    def _transaction(self, *, retry_deadlock=False):
        with self._connection() as (db, cursor):
            cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            cursor.execute('START TRANSACTION')
            committing = False
            try:
                yield cursor
                committing = True
                db.commit()
            except BaseException as error:
                rolled_back = False
                with suppress(Exception):
                    db.rollback()
                    rolled_back = True
                if retry_deadlock and not committing and rolled_back and getattr(error, 'errno', None) == 1213:
                    raise _RolledBackDeadlock from error
                raise

    @staticmethod
    def _find(cursor, id, *, project=None, lock=False, fields=_FIELDS):
        query = f'SELECT {fields} FROM pid_service_requests WHERE id=?'
        parameters = (id,)
        if project is not None:
            query += ' AND project=?'
            parameters += (project,)
        cursor.execute(query + (' FOR UPDATE' if lock else ''), parameters)
        return cursor.fetchone()

    @staticmethod
    def _lease(cursor, id):
        cursor.execute('SELECT state, attempt, lease_until FROM pid_service_requests WHERE id=? FOR UPDATE', (id,))
        return cursor.fetchone()

    def submit(self, project, key, payload, *, max_pending=None):
        project = _text(project, 'project').encode()
        key = _text(key, 'key').encode() if key is not None else None
        encoded = _json_object(payload).encode()
        limit = _pending_limit(max_pending)
        project_digest = _digest(project)
        key_digest = None if key is None else _digest(key)

        def write(cursor):
            # All submissions take this lock, including those without a quota.
            # A digest collision only adds contention. Comparisons remain exact.
            cursor.execute('INSERT INTO pid_service_projects (digest) VALUES (?) '
                           'ON DUPLICATE KEY UPDATE digest=VALUES(digest)', (project_digest,))
            if key is not None:
                cursor.execute(f'SELECT {_FIELDS} FROM pid_service_requests '
                               'WHERE project_digest=? AND key_digest=? AND project=? AND request_key=?',
                               (project_digest, key_digest, project, key))
                row = cursor.fetchone()
                if row is not None:
                    if row['payload'] != encoded:
                        raise ConflictError('idempotency key has a different payload')
                    return _returned_job(row)
            if limit is not None:
                cursor.execute(f'SELECT COUNT(*) AS pending FROM pid_service_requests '
                               f'WHERE project_digest=? AND project=? AND {_ACTIVE}', (project_digest, project))
                if cursor.fetchone()['pending'] >= limit:
                    raise CapacityError('project pending request limit reached')
            id = uuid4().hex.encode()
            now = _now(cursor)
            cursor.execute('INSERT INTO pid_service_requests '
                           '(id, project_digest, project, key_digest, request_key, state, payload, '
                           "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
                           (id, project_digest, project, key_digest, key, encoded, now, now))
            return _returned_job(self._find(cursor, id))

        try:
            with self._transaction(retry_deadlock=True) as cursor:
                return write(cursor)
        except _RolledBackDeadlock:
            with self._transaction() as cursor:
                return write(cursor)

    def get(self, project, id):
        project = _bytes(project)
        if project is None:
            return None
        with self._connection() as (_, cursor):
            return _returned_job(self._find(cursor, _bytes(id), project=project))

    def get_status(self, project, id, *, request=None):
        return self._get_public(project, id, _STATUS_FIELDS)

    def get_result(self, project, id, *, request=None):
        return self._get_public(project, id, _RESULT_FIELDS)

    def get_result_page(self, project, id, *, stdout_offset, stderr_offset, limit, request=None,
                        include_terminal_status=True):
        project, id = _bytes(project), _bytes(id)
        if project is None:
            return None
        with self._connection() as (_, cursor):
            def read(fields):
                cursor.execute(f"SELECT {fields}, pages.page_index, "
                               "CASE WHEN pages.page_index IS NULL THEN requests.result END AS result "
                               "FROM pid_service_requests AS requests LEFT JOIN pid_service_result_pages AS pages "
                               "ON pages.job_id=requests.id WHERE requests.id=? AND requests.project=?",
                               (id, project))
                return cursor.fetchone()

            job = read(_STATUS_FIELDS if include_terminal_status else 'id, project, state')
            if job is not None and not include_terminal_status and job['state'] in ('queued', 'running'):
                # Read the complete row together if this active job finishes
                # between the compact lookup and its status projection.
                job = read(_STATUS_FIELDS)
            if job is None:
                return None
            if not include_terminal_status and job['state'] in ('succeeded', 'failed', 'cancelled'):
                job = {key: job[key] for key in ('id', 'project', 'state', 'page_index', 'result')}
            index = job.pop("page_index")
            encoded = job["result"]
            if index is not None:
                def read_ranges(ranges):
                    columns = []
                    parameters = []
                    names = ('stdout', 'stderr')
                    for name, bounds in zip(names, ranges, strict=True):
                        if bounds is not None:
                            start, end = bounds
                            columns.append(f"SUBSTRING(result, ?, ?) AS {name}")
                            parameters.extend((start + 1, end - start))
                    cursor.execute(f"SELECT {', '.join(columns)} FROM pid_service_requests WHERE id=? AND project=?",
                                   (*parameters, id, project))
                    fragments = cursor.fetchone()
                    return tuple(fragments[name].decode("ascii") if name in fragments else None for name in names)

                job["result"] = decode_result_ranges(index, read_ranges, stdout_offset, stderr_offset, limit)
                return _public_identity(job)
        if encoded is not None:
            result = json.loads(encoded)
            index = index_existing_result(encoded, result)
            if index is not None:
                self._index_legacy_result(project, id, index)
            job["result"] = slice_result(result, stdout_offset, stderr_offset, limit)
        return _public_identity(job)

    def _index_legacy_result(self, project, id, index):
        try:
            with self._transaction() as cursor:
                # This fresh connection only writes a best-effort index. Bound
                # its wait if another transaction holds an InnoDB row lock.
                cursor.execute("SET SESSION innodb_lock_wait_timeout=1")
                # Terminal results are immutable. Concurrent readers may build
                # the same index and leave the already installed copy in place.
                cursor.execute("INSERT INTO pid_service_result_pages (job_id, page_index) "
                               "SELECT id, ? FROM pid_service_requests WHERE id=? AND project=? "
                               "AND state IN ('succeeded', 'failed') AND result IS NOT NULL "
                               "ON DUPLICATE KEY UPDATE job_id=VALUES(job_id)", (index, id, project))
        except Exception as error:
            if getattr(error, 'errno', None) not in (1205, 1213):
                raise

    def _get_public(self, project, id, fields):
        project = _bytes(project)
        if project is None:
            return None
        with self._connection() as (_, cursor):
            job = _public_job(self._find(cursor, _bytes(id), project=project, fields=fields))
        return _public_identity(job)

    def cancel(self, project, id):
        project = _bytes(project)
        if project is None:
            return None
        with self._transaction() as cursor:
            id = _bytes(id)
            row = self._find(cursor, id, project=project, lock=True)
            if row is None:
                return None
            if row['state'] in ('queued', 'running'):
                cursor.execute("UPDATE pid_service_requests SET state='cancelled', attempt=NULL, worker=NULL, "
                               'lease_until=NULL, updated_at=? WHERE id=?', (_now(cursor), id))
                row = self._find(cursor, id)
            return _returned_job(row)

    @staticmethod
    def _candidate(cursor, now, projects, preferred):
        query = (f'SELECT id FROM pid_service_requests WHERE {_ACTIVE} '
                 "AND (state='queued' OR lease_until<=?)")
        parameters = (now,)
        if projects:
            slots = ','.join('?' for _ in projects)
            query += f' AND project_digest IN ({slots}) AND project IN ({slots})'
            parameters += (*map(_digest, projects), *projects)
        if preferred is not None:
            query += ' ORDER BY CASE WHEN project=? THEN 0 ELSE 1 END, seq LIMIT 1'
            parameters += (preferred,)
        else:
            query += ' ORDER BY seq LIMIT 1'
        cursor.execute(query, parameters)
        return cursor.fetchone()

    def waiting(self, limit):
        with self._connection() as (_, cursor):
            cursor.execute(f"SELECT id, project FROM pid_service_requests WHERE {_ACTIVE} "
                           "AND (state='queued' OR lease_until<=?) ORDER BY seq LIMIT ?",
                           (_now(cursor), limit))
            return [{key: value.decode() for key, value in row.items()} for row in cursor.fetchall()]

    def claim_many(self, assignments, lease_seconds):
        seconds = _lease_seconds(lease_seconds)
        requests = [(_bytes(job_id), _text(worker, 'worker').encode())
                    for worker, job_id in assignments]
        rows = [None] * len(requests)
        # Always acquire row locks in the same order, including across processes,
        # and map each result back to the original worker assignment.
        ordered = sorted(enumerate(requests), key=lambda item: item[1][0] or b'')
        with self._transaction() as cursor:
            for position, (id, worker) in ordered:
                row = self._lease(cursor, id)
                now = _now(cursor)
                if row is None or not (row['state'] == 'queued' or
                                       row['state'] == 'running' and row['lease_until'] <= now):
                    continue
                cursor.execute("UPDATE pid_service_requests SET state='running', attempt=?, worker=?, "
                               'lease_until=?, updated_at=? WHERE id=?',
                               (uuid4().hex.encode(), worker, _deadline(now, seconds), now, id))
                rows[position] = self._find(cursor, id)
        return list(map(_returned_job, rows))

    def claim(self, worker, lease_seconds, *, projects=(), preferred_project=None):
        worker = _text(worker, 'worker').encode()
        seconds = _lease_seconds(lease_seconds)
        allowed, preferred = _claim_projects(projects, preferred_project)
        projects = tuple(project.encode() for project in allowed)
        preferred = _bytes(preferred)
        while True:
            with self._transaction() as cursor:
                now = _now(cursor)
                _deadline(now, seconds)
                candidate = self._candidate(cursor, now, projects, preferred)
                if candidate is None:
                    return None
                id = candidate['id']
                row = self._lease(cursor, id)
                now = _now(cursor)
                # A racing claim or heartbeat may have changed the selection.
                # Re-select in another transaction while holding no job locks.
                if row is None or not (row['state'] == 'queued' or
                                       row['state'] == 'running' and row['lease_until'] <= now):
                    continue
                cursor.execute("UPDATE pid_service_requests SET state='running', attempt=?, worker=?, "
                               'lease_until=?, updated_at=? WHERE id=?',
                               (uuid4().hex.encode(), worker, _deadline(now, seconds), now, id))
                return _returned_job(self._find(cursor, id))

    def _owned_time(self, cursor, id, attempt):
        row = self._lease(cursor, id)
        if row is None or row['state'] != 'running' or row['attempt'] != _bytes(attempt):
            return None
        now = _now(cursor)
        return now if row['lease_until'] > now else None

    def heartbeat(self, id, attempt, lease_seconds):
        seconds = _lease_seconds(lease_seconds)
        id = _bytes(id)
        with self._transaction() as cursor:
            now = self._owned_time(cursor, id, attempt)
            if now is None:
                return False
            cursor.execute('UPDATE pid_service_requests SET lease_until=?, updated_at=? WHERE id=?',
                           (_deadline(now, seconds), now, id))
            return True

    def finish(self, id, attempt, state, result):
        if state not in ('succeeded', 'failed'):
            raise ValueError('finish state must be succeeded or failed')
        encoded, index = (None, None) if result is None else encode_indexed_result(result)
        if encoded is not None:
            encoded = encoded.encode("ascii")
        id = _bytes(id)
        with self._transaction() as cursor:
            now = self._owned_time(cursor, id, attempt)
            if now is None:
                return False
            cursor.execute('UPDATE pid_service_requests SET state=?, result=?, attempt=NULL, '
                           'worker=NULL, lease_until=NULL, updated_at=? WHERE id=?', (state, encoded, now, id))
            if index is not None:
                cursor.execute("INSERT INTO pid_service_result_pages (job_id, page_index) VALUES (?, ?)", (id, index))
            return True
