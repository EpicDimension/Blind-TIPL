"""Exchange whole, immutable snapshots of the existing engine SQLite cache."""

from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import mkdtemp, mkstemp
from time import monotonic

from d0_sqlite import _metadata


_DIGEST = re.compile(r'[0-9a-f]{64}')
_CHUNK = 1 << 20
_HEADER = b'SQLite format 3\x00'
_SIDECARS = ('-journal', '-wal', '-shm')
_CHECKPOINT_COLUMNS = {
    'd0_meta': {'key': 'TEXT', 'value': 'TEXT'},
    'd0_objects': {'id': 'INTEGER', 'kind': 'INTEGER', 'hash': 'BLOB', 'data': 'BLOB'},
    'd0_entries': {'owner': 'INTEGER', 'slot': 'INTEGER', 'key': 'BLOB', 'value': 'BLOB'},
    'd0_programs': {'key': 'BLOB', 'value': 'INTEGER'},
}


class CacheArtifactError(ValueError):
    """The bytes are not the requested, supported SQLite snapshot."""


def _sidecars(path):
    return (path.with_name(path.name+suffix) for suffix in _SIDECARS)


@contextmanager
def _stage(directory):
    fd, filename = mkstemp(prefix='.pid-cache-', dir=directory)
    os.close(fd)
    path = Path(filename)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)
        for sidecar in _sidecars(path):
            sidecar.unlink(missing_ok=True)


@contextmanager
def _snapshot_connection(db):
    with closing(db):
        db.execute('PRAGMA trusted_schema=OFF')
        yield db


def _connect_readonly(path, *, immutable=False):
    uri = path.absolute().as_uri()+'?mode=ro'
    if immutable:
        uri += '&immutable=1'
    return _snapshot_connection(sqlite3.connect(uri, uri=True))


def _connect_live(path):
    # SQLite must be able to roll back a hot journal before inspecting the
    # source. A clean database on read-only storage is also supported.
    _regular_file(path)
    _regular_sidecars(path)
    uri = path.absolute().as_uri()
    try:
        db = sqlite3.connect(uri+'?mode=rw', uri=True)
    except sqlite3.OperationalError as error:
        code = getattr(error, 'sqlite_errorcode', None)
        if code is None:
            read_only = str(error) in ('unable to open database file', 'attempt to write a readonly database')
        else:
            read_only = (code & 0xff) in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY)
        if not read_only:
            raise
        db = sqlite3.connect(uri+'?mode=ro', uri=True)
    return _snapshot_connection(db)


def _backup_live(source, destination, timeout, check_pages=None):
    source.execute('PRAGMA busy_timeout=50')
    deadline = monotonic() + timeout
    best = None

    def progress(status, remaining, pages):
        nonlocal best, deadline
        if check_pages is not None:
            check_pages(pages)
        if status == sqlite3.SQLITE_DONE:
            return
        now = monotonic()
        if status == sqlite3.SQLITE_OK and (best is None or remaining < best):
            best = remaining
            deadline = now + timeout
        elif now >= deadline:
            # A writer can restart a backup without returning BUSY or LOCKED.
            raise TimeoutError('SQLite backup made no progress')

    source.backup(destination, pages=256, progress=progress, sleep=0.05)


def _regular_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise CacheArtifactError('cache path must name a regular file')
    return info.st_size


def _regular_sidecars(path):
    files = []
    for sidecar in _sidecars(path):
        try:
            _regular_file(sidecar)
        except FileNotFoundError:
            continue
        files.append(sidecar)
    return files


def _inspect_checkpoint(db):
    db.execute('PRAGMA busy_timeout=50')
    integrity = db.execute('PRAGMA quick_check(1)').fetchall()
    if integrity and integrity != [('ok',)]:
        return 'replace'
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    if 'd0_meta' not in tables:
        return 'replace'
    try:
        _cache_metadata(db)
    except CacheArtifactError:
        return 'preserve'
    for table, expected in _CHECKPOINT_COLUMNS.items():
        columns = dict(db.execute('SELECT name, upper(type) FROM pragma_table_info(?)', (table,)))
        if not expected.items() <= columns.items():
            return 'preserve'
    return 'ready'


def _checkpoint_status(path):
    try:
        _regular_file(path)
        _regular_sidecars(path)
        with path.open('rb') as main:
            header = main.read(len(_HEADER))
        if header != _HEADER:
            # Avoid opening clearly invalid images through SQLite, which may
            # delete an invalid journal before the reversible quarantine.
            recovery_sidecar = False
            for suffix, signatures in (
                    ('-journal', (bytes.fromhex('d9d505f920a163d7'),)),
                    ('-wal', (bytes.fromhex('377f0682'), bytes.fromhex('377f0683')))):
                sidecar = path.with_name(path.name+suffix)
                if os.path.lexists(sidecar):
                    with sidecar.open('rb') as image:
                        prefix = image.read(8)
                    recovery_sidecar |= any(prefix.startswith(signature) for signature in signatures)
            if not recovery_sidecar:
                return 'replace'
        try:
            with _connect_readonly(path) as db:
                return _inspect_checkpoint(db)
        except sqlite3.OperationalError as error:
            code = getattr(error, 'sqlite_errorcode', None)
            needs_write = ((code & 0xff) in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN)
                           if code is not None else str(error) in (
                               'attempt to write a readonly database', 'unable to open database file'))
            if not needs_write:
                raise
            # Let SQLite recover a hot rollback journal only when inspection
            # needs a writable connection. Invalid files retain their sidecars.
            with _connect_live(path) as db:
                return _inspect_checkpoint(db)
    except sqlite3.DatabaseError as error:
        code = getattr(error, 'sqlite_errorcode', None)
        if code is None:
            corrupt = str(error) in ('database disk image is malformed', 'file is not a database')
        else:
            corrupt = (code & 0xff) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
        return 'replace' if corrupt else 'preserve'
    except (OSError, CacheArtifactError):
        return 'preserve'


def _quarantine_checkpoint(path, files, *, rejected_seed=None):
    directory = Path(mkdtemp(prefix=path.name+'.corrupt-', dir=path.parent))
    marker = directory/'rejected-seed'
    moved = []
    try:
        if rejected_seed is not None:
            marker.write_text(rejected_seed, encoding='ascii')
        # Move the main file last. A failed move restores every earlier entry.
        for original in files:
            if os.path.lexists(original):
                target = directory/original.name
                original.rename(target)
                moved.append((original, target))
    except OSError:
        for original, target in reversed(moved):
            target.rename(original)
        marker.unlink(missing_ok=True)
        directory.rmdir()
        raise
    return directory


def quarantine_corrupt_checkpoint(path):
    """Preserve a confirmed invalid private checkpoint under its ownership lock."""
    if _checkpoint_status(path) != 'replace':
        return None
    return _quarantine_checkpoint(path, (*_sidecars(path), path))


def recover_private_checkpoint(path, *, rejected=False, rejected_seed=None):
    """Isolate confirmed invalid data under the slot lock; rejected is a typed native load result."""
    state = _checkpoint_status(path)
    if state == 'replace' or (rejected and state == 'ready'):
        directory = _quarantine_checkpoint(path, (*_sidecars(path), path),
                                           rejected_seed=rejected_seed if rejected else None)
        return True, directory
    return state == 'ready', None


def was_seed_rejected(path, digest):
    """Consult this slot's quarantines while its checkpoint lock is held."""
    if _DIGEST.fullmatch(digest) is None:
        return False
    prefix = path.name+'.corrupt-'
    for directory in path.parent.iterdir():
        if not directory.name.startswith(prefix) or not (directory/path.name).is_file():
            continue
        try:
            with (directory/'rejected-seed').open('rb') as marker:
                if marker.read(65) == digest.encode('ascii'):
                    return True
        except FileNotFoundError:
            continue
    return False


def quarantine_orphan_sidecars(path):
    """Preserve private sidecars whose main file is absent, under the slot lock."""
    if os.path.lexists(path):
        _regular_file(path)
        _regular_sidecars(path)
        return None
    files = _regular_sidecars(path)
    return _quarantine_checkpoint(path, files) if files else None


def _cache_metadata(db):
    try:
        tables = _metadata(db)
    except (sqlite3.DatabaseError, ValueError) as error:
        raise CacheArtifactError('invalid or incompatible engine SQLite cache') from error
    if any(table.lower().startswith('pid_service_') for table in tables):
        raise CacheArtifactError('request store tables cannot be exported as cache knowledge')


def _install(staged, destination):
    # Both operations publish an already synchronized file and refuse to
    # replace an existing entry. Staging is on the destination filesystem.
    if os.name == 'nt':
        staged.rename(destination)
    else:
        os.link(staged, destination)
        if hasattr(os, 'O_DIRECTORY'):
            fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


class CacheCatalog:
    """Directory of SHA-256 artifacts. Give the engine a private materialization.

    The catalog directory is managed by the service. A digest identifies the
    complete byte stream, including opaque engine records. SQLite metadata
    and integrity are checked here. The engine validates the recorded facts.
    Local publication uses exclusive rename on Windows and hard links on
    POSIX. Each staging file lives on its destination filesystem.
    """

    def __init__(self, root, *, max_bytes=None):
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes <= 0):
            raise ValueError('max_bytes must be a positive integer')
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes

    def _path(self, digest):
        if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
            raise ValueError('expected a lowercase SHA-256 digest')
        return self.root/(digest+'.sqlite')

    def _check_size(self, size):
        if self.max_bytes is not None and size > self.max_bytes:
            raise CacheArtifactError('cache artifact exceeds the byte limit')

    def _digest(self, path, destination=None):
        self._check_size(_regular_file(path))
        hasher, size = sha256(), 0
        with path.open('rb') as source:
            for block in iter(lambda: source.read(_CHUNK), b''):
                size += len(block)
                self._check_size(size)
                hasher.update(block)
                if destination is not None:
                    destination.write(block)
        return hasher.hexdigest()

    def matches_checkpoint(self, digest, path):
        """Check a private, standalone image while holding its ownership lock."""
        self._path(digest)
        return not any(map(os.path.lexists, _sidecars(path))) and self._digest(path) == digest

    def _validate(self, path):
        size = _regular_file(path)
        self._check_size(size)
        with path.open('rb') as source:
            header = source.read(20)
        # Versions at bytes 18 and 19 must both be rollback mode. A WAL main
        # file could pass a read-only check while omitting committed pages.
        if not header.startswith(_HEADER) or header[18:20] != b'\x01\x01':
            raise CacheArtifactError('expected a standalone SQLite snapshot')
        try:
            with _connect_readonly(path, immutable=True) as db:
                _cache_metadata(db)
                for query in ('SELECT id,kind,hash,data FROM d0_objects LIMIT 0',
                              'SELECT owner,slot,key,value FROM d0_entries LIMIT 0',
                              'SELECT key,value FROM d0_programs LIMIT 0'):
                    db.execute(query)
                page_size, = db.execute('PRAGMA page_size').fetchone()
                page_count, = db.execute('PRAGMA page_count').fetchone()
                if size != page_size*page_count or db.execute('PRAGMA quick_check(1)').fetchall() != [('ok',)]:
                    raise CacheArtifactError('corrupt SQLite cache snapshot')
        except sqlite3.DatabaseError as error:
            raise CacheArtifactError('invalid or incompatible engine SQLite cache') from error

    def _copy(self, digest, source, staged):
        with staged.open('wb') as destination:
            if self._digest(source, destination) != digest:
                raise CacheArtifactError('cache artifact digest mismatch')
            destination.flush()
            os.fsync(destination.fileno())
        self._validate(staged)

    def _publish(self, digest, staged):
        destination = self._path(digest)
        try:
            _install(staged, destination)
        except FileExistsError:
            if self._digest(destination) != digest:
                raise CacheArtifactError('existing cache artifact digest mismatch') from None
        return digest

    def publish(self, source):
        """Snapshot a legacy cache, including its committed WAL data."""
        source = Path(source).absolute()
        with _stage(self.root) as staged:
            with _connect_live(source) as db, _snapshot_connection(sqlite3.connect(staged)) as output:
                db.execute('BEGIN')
                page_size, = db.execute('PRAGMA page_size').fetchone()
                page_count, = db.execute('PRAGMA page_count').fetchone()
                self._check_size(page_size*page_count)
                _cache_metadata(db)
                db.rollback()
                _backup_live(db, output, 5, lambda pages: self._check_size(page_size*pages))
                mode, = output.execute('PRAGMA journal_mode=DELETE').fetchone()
                if mode != 'delete':
                    raise CacheArtifactError('cannot close the snapshot journal')
            self._validate(staged)
            digest = self._digest(staged)
            with staged.open('rb+') as image:
                os.fsync(image.fileno())
            return self._publish(digest, staged)

    def artifact_path(self, digest):
        """Return a read-only-by-contract path for transferring the artifact."""
        path = self._path(digest)
        if self._digest(path) != digest:
            raise CacheArtifactError('cache artifact digest mismatch')
        self._validate(path)
        return path

    def ingest(self, digest, source):
        """Publish an artifact transferred from another catalog."""
        self._path(digest)
        source = Path(source)
        if any(map(os.path.lexists, _sidecars(source))):
            raise CacheArtifactError('expected a standalone SQLite snapshot')
        with _stage(self.root) as staged:
            self._copy(digest, source, staged)
            return self._publish(digest, staged)

    def materialize(self, digest, destination):
        """Copy a verified artifact to a fresh, private engine cache path."""
        source = self._path(digest)
        destination = Path(destination).absolute()
        for existing in (destination, *_sidecars(destination)):
            if os.path.lexists(existing):
                raise FileExistsError(existing)
        with _stage(destination.parent) as staged:
            self._copy(digest, source, staged)
            _install(staged, destination)
        return destination
