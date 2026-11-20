"""Storage and backend interoperability for immutable cache transfers."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing
from hashlib import sha256
import multiprocessing
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from compiler.backends import CacheDataRejected, EvaluationError, GmpEvaluator, WorkerExited, WorkerMemoryError
from d0 import Pool
from native_test_paths import native_executable, native_timeout
from pid import Limits, encode
from pid_service.backup import backup_queue
from pid_service.cache import CacheArtifactError, CacheCatalog, _backup_live, quarantine_corrupt_checkpoint
from pid_service.execution import CachedGmpEvaluator
from pid_service.protocol import encode as encode_request
from pid_service.runtime import Slot, WorkerOptions
from pid_service.store import SQLiteStore
from test_d0_sqlite import Native


_LIMITS = Limits(max_depth=0, max_deltas=0)


def _cache_fixture(path):
    pid, labels = encode((((0,), (1,), (2,)),), limits=_LIMITS)
    values, expected = [0]*3, [0]*3
    for index, initial, final in zip(range(3), (9, 1, 0), (0, 1, 9)):
        values[labels[index]], expected[labels[index]] = initial, final
    pool = Pool()
    pool.cook(pid, limits=_LIMITS).evaluate(values, 40, stop_variable=labels[0])
    pool.save(path)
    return pid, tuple(values), tuple(expected), labels[0]


def _ingest_worker(root, digest, source, start, output):
    try:
        start.wait(10)
        output.put(CacheCatalog(root).ingest(digest, source))
    except BaseException as error:
        output.put(repr(error))


def _leave_hot_journal(source):
    db = sqlite3.connect(source)
    db.execute("PRAGMA cache_size=3")
    db.execute("UPDATE backup_fixture SET status='uncommitted', data=randomblob(length(data))")
    os._exit(0)


class CacheCatalogTests(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(dir=build, prefix='pid-service-cache-')
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.source = self.path/'legacy.sqlite'
        self.fixture = _cache_fixture(self.source)
        self.catalog = CacheCatalog(self.path/'objects')

    def test_catalog_connections_disable_trusted_schema_before_inspection(self):
        from pid_service.cache import _connect_live, _connect_readonly

        for open_db, options in ((_connect_live, {}), (_connect_readonly, {}),
                                 (_connect_readonly, {'immutable': True})):
            with self.subTest(open_db=open_db.__name__, options=options), open_db(self.source, **options) as db:
                self.assertEqual(db.execute('PRAGMA trusted_schema').fetchone(), (0,))
                self.assertGreater(db.execute('SELECT count(*) FROM d0_meta').fetchone()[0], 0)

    def test_sqlite_backup_bounds_restarts_without_a_busy_status(self):
        def copy(_output, *, progress, **_options):
            progress(sqlite3.SQLITE_OK, 500, 756)
            progress(sqlite3.SQLITE_OK, 244, 756)
            progress(sqlite3.SQLITE_OK, 500, 756)
            progress(sqlite3.SQLITE_OK, 244, 756)

        source = Mock()
        source.backup.side_effect = copy
        with (patch('pid_service.cache.monotonic', side_effect=(0, 1, 4, 6, 10)),
              self.assertRaisesRegex(TimeoutError, 'no progress')):
            _backup_live(source, Mock(), 5)

    def test_publish_transport_materialize_and_evaluate(self):
        digest = self.catalog.publish(self.source)
        self.assertEqual(self.catalog.publish(self.source), digest)
        remote = CacheCatalog(self.path/'remote')
        transport = self.path/'transfer.sqlite'
        shutil.copyfile(self.catalog.artifact_path(digest), transport)
        self.assertEqual(sha256(transport.read_bytes()).hexdigest(), digest)
        self.assertEqual(remote.ingest(digest, transport), digest)
        self.assertEqual(remote.ingest(digest, transport), digest)
        destination = remote.materialize(digest, self.path/'worker.sqlite')
        self.assertEqual(sha256(destination.read_bytes()).hexdigest(), digest)
        pid, values, expected, stop = self.fixture
        plan = Pool().load(destination, programs=[(pid, _LIMITS)]).cook(pid, limits=_LIMITS)
        result = plan.evaluate(values, 40, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         (expected, 1, 1, True))
        with closing(sqlite3.connect(destination)) as local:
            local.execute('CREATE TABLE private_worker_data(value TEXT)')
        self.assertEqual(remote.artifact_path(digest).read_bytes(), transport.read_bytes())

    def test_backup_includes_committed_wal_and_excludes_uncommitted_wal(self):
        with closing(sqlite3.connect(self.source)) as writer:
            self.assertEqual(writer.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('CREATE TABLE opaque_legacy_extension(value BLOB)')
            writer.execute('INSERT INTO opaque_legacy_extension VALUES(?)', (b'committed',))
            writer.execute('INSERT INTO d0_objects(kind,hash,data) VALUES(?,?,?)',
                           (99, b'opaque hash', b'opaque engine BLOB'))
            writer.commit()
            raw_wal = self.source.with_name('legacy.sqlite-wal')
            self.assertGreater(raw_wal.stat().st_size, 0)
            writer.execute('INSERT INTO opaque_legacy_extension VALUES(?)', (b'uncommitted',))
            digest = self.catalog.publish(self.source)
            artifact = self.catalog.artifact_path(digest)
            self.assertFalse(artifact.with_name(artifact.name+'-wal').exists())
            with closing(sqlite3.connect(artifact)) as snapshot:
                self.assertEqual(snapshot.execute('PRAGMA journal_mode').fetchone(), ('delete',))
                self.assertEqual(snapshot.execute('SELECT value FROM opaque_legacy_extension').fetchall(),
                                 [(b'committed',)])
                self.assertEqual(snapshot.execute('SELECT hash,data FROM d0_objects WHERE kind=99').fetchall(),
                                 [(b'opaque hash', b'opaque engine BLOB')])
            independent_digest = sha256(self.source.read_bytes()).hexdigest()
            with self.assertRaisesRegex(CacheArtifactError, 'standalone'):
                self.catalog.ingest(independent_digest, self.source)

    def snapshot_sources(self):
        queue_path = self.path/'queue.sqlite'
        SQLiteStore(queue_path)
        yield queue_path, lambda: backup_queue(queue_path, self.path/'backup.sqlite')
        yield self.source, lambda: self.catalog.artifact_path(self.catalog.publish(self.source))

    @staticmethod
    def add_snapshot_data(source):
        with closing(sqlite3.connect(source)) as writer, writer:
            writer.execute("PRAGMA journal_mode=DELETE")
            writer.execute("CREATE TABLE backup_fixture(status, data)")
            writer.executemany("INSERT INTO backup_fixture VALUES ('committed', zeroblob(?))",
                               [(1 << 16,)] * 24)

    def test_live_snapshots_recover_the_hot_rollback_journal(self):
        for source, snapshot in self.snapshot_sources():
            with self.subTest(source=source.name):
                self.add_snapshot_data(source)
                process = multiprocessing.get_context('spawn').Process(target=_leave_hot_journal, args=(source,))
                process.start()
                try:
                    process.join(15)
                finally:
                    if process.is_alive():
                        process.terminate()
                        process.join()
                self.assertEqual(process.exitcode, 0)
                journal = source.with_name(source.name+'-journal')
                with journal.open('rb') as file:
                    self.assertEqual(file.read(8), bytes.fromhex('d9d505f920a163d7'))
                with (closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)) as read_only,
                      self.assertRaises(sqlite3.OperationalError)):
                    read_only.execute("SELECT status FROM backup_fixture").fetchall()

                with closing(sqlite3.connect(snapshot())) as restored:
                    self.assertEqual(restored.execute(
                        "SELECT status, count(*) FROM backup_fixture GROUP BY status").fetchall(),
                        [('committed', 24)])
                self.assertFalse(journal.exists())

    def test_live_snapshots_allow_a_writer_to_commit_between_backup_steps(self):
        connect = sqlite3.connect
        for source, snapshot in self.snapshot_sources():
            with self.subTest(source=source.name):
                self.add_snapshot_data(source)
                updates = []

                class Source(sqlite3.Connection):
                    def backup(self, target, *, progress, **options):
                        source_trust, = self.execute('PRAGMA trusted_schema').fetchone()
                        target_trust, = target.execute('PRAGMA trusted_schema').fetchone()
                        if (source_trust, target_trust) != (0, 0):
                            raise AssertionError('both backup connections must disable trusted_schema')

                        def between_steps(status, remaining, pages):
                            if status == sqlite3.SQLITE_OK and remaining and not updates:
                                with closing(connect(source, timeout=0.1)) as writer, writer:
                                    writer.execute("UPDATE backup_fixture SET status='from writer' WHERE rowid=1")
                                updates.append(remaining)
                            progress(status, remaining, pages)
                        return super().backup(target, progress=between_steps, **options)

                def connect_source(filename, **options):
                    if filename == source.as_uri()+'?mode=rw':
                        options['factory'] = Source
                    return connect(filename, **options)

                with patch('pid_service.cache.sqlite3.connect', side_effect=connect_source):
                    result = snapshot()
                self.assertTrue(updates)
                with closing(connect(result)) as restored:
                    self.assertEqual(restored.execute("SELECT status FROM backup_fixture WHERE rowid=1").fetchone(),
                                     ('from writer',))

    def test_clean_read_only_sources_can_still_be_snapshotted(self):
        connect = sqlite3.connect
        for source, snapshot in self.snapshot_sources():
            with self.subTest(source=source.name):
                attempts = []

                def connect_source(filename, **options):
                    if isinstance(filename, str) and filename.startswith(source.as_uri()+'?'):
                        attempts.append(filename.rsplit('=', 1)[1])
                        if attempts[-1] == 'rw':
                            raise sqlite3.OperationalError('unable to open database file')
                    return connect(filename, **options)

                with patch('pid_service.cache.sqlite3.connect', side_effect=connect_source):
                    self.assertTrue(snapshot().is_file())
                self.assertEqual(attempts, ['rw', 'ro'])

    def test_live_snapshots_require_regular_sources_and_sidecars(self):
        directory = self.path/'directory.sqlite'
        directory.mkdir()
        for snapshot in (lambda: backup_queue(directory, self.path/'backup.sqlite'),
                         lambda: self.catalog.publish(directory)):
            with self.assertRaisesRegex(CacheArtifactError, 'regular file'):
                snapshot()

        for source, snapshot in self.snapshot_sources():
            for suffix in ('-journal', '-wal', '-shm'):
                with self.subTest(source=source.name, suffix=suffix):
                    sidecar = source.with_name(source.name+suffix)
                    sidecar.mkdir()
                    with self.assertRaisesRegex(CacheArtifactError, 'regular file'):
                        snapshot()
                    self.assertTrue(sidecar.is_dir())
                    sidecar.rmdir()

    def test_checkpoint_leaves_nonregular_sidecars_untouched(self):
        from pid_service.cache import quarantine_orphan_sidecars

        checkpoint = self.path/'private.sqlite'
        journal = checkpoint.with_name(checkpoint.name+'-journal')
        journal.mkdir()
        with self.assertRaisesRegex(CacheArtifactError, 'regular file'):
            quarantine_orphan_sidecars(checkpoint)
        shutil.copyfile(self.source, checkpoint)
        with patch('pid_service.cache._connect_readonly', side_effect=AssertionError('opened checkpoint')):
            self.assertIsNone(quarantine_corrupt_checkpoint(checkpoint))
        self.assertTrue(journal.is_dir())
        self.assertEqual(list(self.path.glob('private.sqlite.corrupt-*')), [])

    def test_only_confirmed_sqlite_corruption_is_quarantined(self):
        checkpoint = self.path/'worker.sqlite'
        corrupt = b'not a SQLite database'
        checkpoint.write_bytes(corrupt)
        sidecars = {
            checkpoint.with_name(checkpoint.name+'-journal'): bytes(600),
            checkpoint.with_name(checkpoint.name+'-wal'): b'old WAL',
            checkpoint.with_name(checkpoint.name+'-shm'): b'old shared memory',
        }
        for path, content in sidecars.items():
            path.write_bytes(content)
        quarantine = quarantine_corrupt_checkpoint(checkpoint)
        self.assertEqual((quarantine/checkpoint.name).read_bytes(), corrupt)
        self.assertFalse(checkpoint.exists())
        for path, content in sidecars.items():
            saved = quarantine/path.name
            if path.name.endswith('-shm'):
                # Even a read-only SQLite connection can rebuild the WAL index.
                self.assertTrue(saved.is_file())
            else:
                self.assertEqual(saved.read_bytes(), content)
            self.assertFalse(path.exists())

        shutil.copyfile(self.source, checkpoint)
        with closing(sqlite3.connect(checkpoint)) as writer:
            writer.execute('BEGIN EXCLUSIVE')
            self.assertIsNone(quarantine_corrupt_checkpoint(checkpoint))
            self.assertTrue(checkpoint.is_file())
            writer.execute("UPDATE d0_meta SET value='future' WHERE key='format'")
            writer.commit()
        self.assertIsNone(quarantine_corrupt_checkpoint(checkpoint))
        self.assertTrue(checkpoint.is_file())

    def test_private_foreign_database_is_preserved_in_quarantine(self):
        for schema in ("CREATE TABLE foreign_data(value TEXT)",
                       "CREATE TABLE pid_service_requests(value TEXT)"):
            with self.subTest(schema=schema):
                checkpoint = self.path/'private.sqlite'
                with closing(sqlite3.connect(checkpoint)) as db, db:
                    db.execute(schema)
                    db.execute("INSERT INTO "+schema.split()[2].split("(")[0]+" VALUES ('preserved')")
                original = checkpoint.read_bytes()
                quarantine = quarantine_corrupt_checkpoint(checkpoint)
                self.assertIsNotNone(quarantine)
                self.assertEqual((quarantine/checkpoint.name).read_bytes(), original)
                self.assertFalse(checkpoint.exists())

    def test_content_rejection_preserves_locked_or_future_checkpoint(self):
        from pid_service.cache import recover_private_checkpoint
        from pid_service.execution import own_checkpoint

        checkpoint = self.path/'private.sqlite'
        shutil.copyfile(self.source, checkpoint)
        with own_checkpoint(checkpoint), closing(sqlite3.connect(checkpoint)) as writer:
            writer.execute('BEGIN EXCLUSIVE')
            self.assertEqual(recover_private_checkpoint(checkpoint, rejected=True), (False, None))
            writer.execute("UPDATE d0_meta SET value='future' WHERE key='format'")
            writer.commit()
            self.assertEqual(recover_private_checkpoint(checkpoint, rejected=True), (False, None))
            writer.execute("UPDATE d0_meta SET value='pid-d0-sqlite-v1' WHERE key='format'")
            writer.execute('ALTER TABLE d0_objects RENAME COLUMN data TO payload')
            writer.commit()
            self.assertEqual(recover_private_checkpoint(checkpoint, rejected=True), (False, None))
        self.assertTrue(checkpoint.is_file())
        self.assertEqual(list(self.path.glob('private.sqlite.corrupt-*')), [])

    def test_quarantine_restores_sidecars_if_a_move_fails(self):
        checkpoint = self.path/'private.sqlite'
        checkpoint.write_bytes(b'bad database')
        journal = checkpoint.with_name(checkpoint.name+'-journal')
        journal.write_bytes(b'old journal')
        original_rename = Path.rename

        def rename(path, destination):
            if path == checkpoint:
                raise PermissionError('fixture permission denied')
            return original_rename(path, destination)

        with patch.object(Path, 'rename', rename), self.assertRaises(PermissionError):
            quarantine_corrupt_checkpoint(checkpoint)
        self.assertEqual(checkpoint.read_bytes(), b'bad database')
        self.assertEqual(journal.read_bytes(), b'old journal')
        self.assertFalse(list(self.path.glob('private.sqlite.corrupt-*')))

    def test_native_slot_recovers_hot_checkpoint_before_retrying_load(self):
        executable = native_executable("d0", variable="D0_CPP_EXE", require_override=True)
        if not executable.is_file():
            self.skipTest("build d0 or set D0_CPP_EXE")
        cache_dir = self.path/'hot-slot'
        cache_dir.mkdir()
        filename = sha256(encode_request(['worker', 'test'])).hexdigest()+'.sqlite'
        checkpoint = cache_dir/filename
        shutil.copyfile(self.source, checkpoint)
        self.add_snapshot_data(checkpoint)
        child = multiprocessing.get_context('spawn').Process(target=_leave_hot_journal, args=(checkpoint,))
        child.start()
        child.join(15)
        if child.is_alive():
            child.terminate()
            child.join()
        self.assertEqual(child.exitcode, 0)
        journal = checkpoint.with_name(checkpoint.name+'-journal')
        self.assertTrue(journal.is_file())
        options = WorkerOptions(gmp=str(executable), cache_dir=cache_dir, work_dir=self.path,
                                job_timeout=native_timeout(10), ipc_timeout=native_timeout(6))
        payload = {'entry': 'main.xd', 'files': {'main.xd': '17\n'}, 'optimize': False}
        with closing(Slot('worker', options)) as slot:
            job = {'id': '0'*32, 'project': 'test', 'payload': payload}
            for _ in range(2):
                self.assertEqual(slot.execute(job, lambda: True, Event())['stdout'], '17\n')
        self.assertFalse(list(cache_dir.glob(filename+'.corrupt-*')))
        with closing(sqlite3.connect(checkpoint)) as db:
            self.assertEqual(db.execute(
                "SELECT status,count(*) FROM backup_fixture GROUP BY status").fetchall(), [('committed',24)])

    def test_seed_materialization_preserves_orphan_sidecars_under_lock(self):
        from pid_service.execution import own_checkpoint

        checkpoint = self.path/'orphan.sqlite'
        digest = self.catalog.publish(self.source)
        contents = {'-journal': b'old rollback', '-wal': b'old wal', '-shm': b'old shm'}
        for suffix, content in contents.items():
            checkpoint.with_name(checkpoint.name+suffix).write_bytes(content)
        evaluator = CachedGmpEvaluator('unused', checkpoint=checkpoint, seed=digest,
                                       cache_catalog=self.catalog.root)
        with own_checkpoint(checkpoint), self.assertLogs():
            evaluator._restore_seed()
        self.assertEqual(sha256(checkpoint.read_bytes()).hexdigest(), digest)
        folder, = self.path.glob('orphan.sqlite.corrupt-*')
        for suffix, content in contents.items():
            self.assertEqual((folder/(checkpoint.name+suffix)).read_bytes(), content)
            self.assertFalse(checkpoint.with_name(checkpoint.name+suffix).exists())

    def test_slot_checkpoint_is_kept_after_transient_load_errors(self):
        checkpoint = self.path/'worker.sqlite'
        checkpoint.touch()
        engine = CachedGmpEvaluator("unused", checkpoint=checkpoint)
        for error in (WorkerMemoryError("oom"), EvaluationError("permission")):
            with self.subTest(error=error):
                with (patch.object(GmpEvaluator, '_start') as start,
                      patch.object(engine, '_database', side_effect=error), patch.object(engine, '_close'),
                      patch('pid_service.cache.recover_private_checkpoint', return_value=(False, None)) as quarantine,
                      self.assertRaises(type(error))):
                    engine._start()
                start.assert_called_once_with()
                if type(error) is EvaluationError:
                    quarantine.assert_called_once_with(checkpoint)
                else:
                    quarantine.assert_not_called()
                self.assertTrue(checkpoint.is_file())

        with (patch.object(GmpEvaluator, '_start') as start,
              patch.object(engine, '_database', side_effect=WorkerExited("exit")),
              patch.object(engine, '_close'),
              patch('pid_service.cache.recover_private_checkpoint') as quarantine, self.assertLogs()):
            engine._start()
        self.assertEqual(start.call_count, 2)
        quarantine.assert_not_called()
        self.assertTrue(checkpoint.is_file())

    def test_only_tagged_native_load_errors_identify_invalid_checkpoint_data(self):
        tagged = '{"error":"invalid record","error_kind":"invalid_cache_data"}'
        with self.assertRaises(CacheDataRejected):
            GmpEvaluator._decode_reply(tagged, 'load')
        for reply, operation in ((tagged, 'analyze'), ('{"error":"invalid record"}', 'load')):
            with self.subTest(operation=operation):
                with self.assertRaises(EvaluationError) as raised:
                    GmpEvaluator._decode_reply(reply, operation)
                self.assertIs(type(raised.exception), EvaluationError)

        checkpoint = self.path/'legacy.sqlite'
        initial = checkpoint.read_bytes()
        evaluator = CachedGmpEvaluator("unused", checkpoint=checkpoint)
        with (patch.object(GmpEvaluator, '_start') as start, patch.object(evaluator, '_close'),
              patch.object(evaluator, '_database', side_effect=EvaluationError('GMP (load): invalid record')),
              self.assertRaises(EvaluationError)):
            evaluator._start()
        self.assertEqual(start.call_count, 2)
        self.assertEqual(checkpoint.read_bytes(), initial)
        self.assertEqual(list(self.path.glob('legacy.sqlite.corrupt-*')), [])

    def test_native_slot_quarantines_incomplete_fact_and_runs_cold(self):
        executable = native_executable("d0", variable="D0_CPP_EXE", require_override=True)
        if not executable.is_file():
            self.skipTest("build d0 or set D0_CPP_EXE")
        source = self.path/'incomplete.sqlite'
        pool = Pool()
        pool.from_matrix(((2, 1), (1, 1))).power(3)
        pool.save(source)
        with closing(sqlite3.connect(source)) as db, db:
            # A known power row needs the ID of its target matrix.
            self.assertGreater(db.execute("UPDATE d0_entries SET value=X'' WHERE slot=1").rowcount, 0)
        seed = self.catalog.publish(source)
        original = self.catalog.artifact_path(seed).read_bytes()
        cache_dir = self.path/'semantic-slot'
        filename = sha256(encode_request(['worker', 'test'])).hexdigest()+'.sqlite'
        options = WorkerOptions(gmp=str(executable), cache_dir=cache_dir, cache_catalog=self.catalog.root,
                                cache_seeds={'test': seed}, work_dir=self.path,
                                job_timeout=native_timeout(10), ipc_timeout=native_timeout(6))
        entry = {'entry': 'main.xd', 'files': {'main.xd': 'program $move(x,y) {0=[x,y] (x||y)}\n$move(3,4)\n'},
                 'optimize': False}
        job = {'id': '0'*32, 'project': 'test', 'payload': entry}
        for index in range(2):
            with closing(Slot('worker', options)) as slot:
                result = slot.execute({**job, 'id': str(index)*32}, lambda: True, Event())
                self.assertEqual(result, {'returncode': 0, 'stdout': '0 7\n', 'stderr': ''})
            folder, = cache_dir.glob(filename+'.corrupt-*')
            self.assertEqual((folder/filename).read_bytes(), original)
            self.assertEqual(self.catalog.artifact_path(seed).read_bytes(), original)
            Pool(cache_dir/filename)

    def test_native_slot_replaces_empty_checkpoint_from_seed_or_cold(self):
        executable = native_executable("d0", variable="D0_CPP_EXE", require_override=True)
        if not executable.is_file():
            self.skipTest("build d0 or set D0_CPP_EXE")
        digest = self.catalog.publish(self.source)
        filename = sha256(encode_request(['worker', 'test'])).hexdigest()+'.sqlite'
        payload = {
            'entry': 'main.xd',
            'files': {'main.xd': 'program $move(x,y) {0=[x,y] (x||y)}\n$move(3,4)\n'},
            'optimize': False,
        }
        for seed in (None, digest):
            with self.subTest(seeded=seed is not None):
                cache_dir = self.path/('seeded' if seed else 'cold')
                cache_dir.mkdir()
                checkpoint = cache_dir/filename
                checkpoint.touch()
                options = WorkerOptions(
                    gmp=str(executable), cache_dir=cache_dir, cache_catalog=self.catalog.root,
                    cache_seeds={'test': seed} if seed else {}, work_dir=self.path,
                    job_timeout=native_timeout(8), ipc_timeout=native_timeout(6),
                )
                with closing(Slot('worker', options)) as slot:
                    job = {'id': '0'*32, 'project': 'test', 'payload': payload}
                    result = slot.execute(job, lambda: True, Event())
                    self.assertEqual(result, {'returncode': 0, 'stdout': '0 7\n', 'stderr': ''})
                    snapshots = list(cache_dir.glob(filename+'.corrupt-*'))
                    self.assertEqual(len(snapshots), 1)
                    self.assertEqual((snapshots[0]/filename).stat().st_size, 0)
                    if seed:
                        self.assertEqual(sha256(checkpoint.read_bytes()).hexdigest(), seed)
                    else:
                        self.assertFalse(checkpoint.exists())
                    next_job = {**job, 'id': '1'*32}
                    self.assertEqual(slot.execute(next_job, lambda: True, Event()), result)
                self.assertTrue(checkpoint.is_file())

    def test_incompatible_tampered_and_mixed_databases_are_not_installed(self):
        digest = self.catalog.publish(self.source)
        artifact = self.catalog.artifact_path(digest)
        artifact.write_bytes(artifact.read_bytes()+b'corruption')
        destination = self.path/'worker.sqlite'
        with self.assertRaisesRegex(CacheArtifactError, 'digest mismatch'):
            self.catalog.materialize(digest, destination)
        self.assertFalse(destination.exists())
        with self.assertRaisesRegex(CacheArtifactError, 'existing'):
            self.catalog.publish(self.source)
        with closing(sqlite3.connect(self.source)) as mixed:
            mixed.execute('CREATE TABLE pid_service_requests(payload TEXT)')
        with self.assertRaisesRegex(CacheArtifactError, 'request store'):
            self.catalog.publish(self.source)
        with self.assertRaisesRegex(CacheArtifactError, 'request store'):
            self.catalog.ingest(sha256(self.source.read_bytes()).hexdigest(), self.source)
        with closing(sqlite3.connect(self.source)) as bad:
            bad.execute('DROP TABLE pid_service_requests')
            bad.execute("UPDATE d0_meta SET value='future' WHERE key='format'")
            bad.commit()
        with self.assertRaisesRegex(CacheArtifactError, 'incompatible'):
            self.catalog.publish(self.source)
        self.assertEqual(tuple(self.catalog.root.iterdir()), (artifact,))

    def test_digest_validation_size_limit_and_existing_destination(self):
        digest = self.catalog.publish(self.source)
        for malformed in ('../' + digest, digest.upper(), digest[:-1], 0):
            with self.subTest(digest=malformed), self.assertRaises(ValueError):
                self.catalog.artifact_path(malformed)
        restricted = CacheCatalog(self.path/'restricted', max_bytes=4096)
        with self.assertRaisesRegex(CacheArtifactError, 'byte limit'):
            restricted.publish(self.source)
        with self.assertRaisesRegex(CacheArtifactError, 'byte limit'):
            restricted.ingest(digest, self.catalog.artifact_path(digest))
        self.assertFalse(any(restricted.root.iterdir()))
        artifact = self.catalog.artifact_path(digest)
        transfer = self.path/'stale-transfer.sqlite'
        shutil.copyfile(artifact, transfer)
        transfer.with_name(transfer.name+'-journal').touch()
        with self.assertRaisesRegex(CacheArtifactError, 'standalone'):
            self.catalog.ingest(digest, transfer)
        destination = self.path/'already.sqlite'
        destination.write_bytes(b'owned by another session')
        with self.assertRaises(FileExistsError):
            self.catalog.materialize(digest, destination)
        self.assertEqual(destination.read_bytes(), b'owned by another session')
        destination.unlink()
        sidecar = destination.with_name(destination.name+'-wal')
        sidecar.touch()
        with self.assertRaises(FileExistsError):
            self.catalog.materialize(digest, destination)
        self.assertTrue(sidecar.exists())

    def test_two_processes_install_one_identical_artifact(self):
        digest = self.catalog.publish(self.source)
        artifact = self.catalog.artifact_path(digest)
        ctx = multiprocessing.get_context('spawn')
        start, output = ctx.Event(), ctx.Queue()
        remote = self.path/'parallel'
        processes = [ctx.Process(target=_ingest_worker, args=(remote, digest, artifact, start, output))
                     for _ in range(2)]
        for process in processes:
            process.start()
        start.set()
        try:
            self.assertEqual([output.get(timeout=20) for _ in processes], [digest]*2)
        finally:
            for process in processes:
                process.join(10)
                if process.is_alive():
                    process.terminate()
                    process.join()
            output.close()
        self.assertTrue(all(process.exitcode == 0 for process in processes))
        self.assertEqual(list(remote.iterdir()), [CacheCatalog(remote).artifact_path(digest)])

    def test_native_reopens_python_artifact_and_python_reopens_native_artifact(self):
        pid, values, expected, stop = self.fixture
        digest = self.catalog.publish(self.source)
        worker = self.catalog.materialize(digest, self.path/'native.sqlite')
        output = self.path/'native-result.sqlite'
        with Native('--in-process') as native:
            native.request(f'load {worker}')
            handle = native.request(f'cook {pid} 0 0 - -')['id']
            tail = ' '.join(map(str, (len(values), *values)))
            result = native.request(f'evaluate {handle} 40 {stop} {tail}')
            self.assertEqual((tuple(result['values']), result['steps'], result['first_zero'],
                              result['terminated']), (expected, 1, 1, True))
            native.request(f'save {output}')
        back = self.catalog.publish(output)
        restored = self.catalog.materialize(back, self.path/'python.sqlite')
        result = Pool().load(restored).cook(pid, limits=_LIMITS).evaluate(values, 40, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         (expected, 1, 1, True))


if __name__ == '__main__':
    unittest.main()
