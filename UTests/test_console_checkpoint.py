"""Console checkpoint coverage at mutation, rollback and recovery boundaries."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from queue import Empty, Queue
import re
import sqlite3
from sqlite3 import IntegrityError
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
import unittest
from unittest.mock import patch

from benchmark_console_session import FULL, TARGET, WIDTH
from d0 import Pool
from pid import Call, decode, encode
from test_d0_sqlite import database, snapshot
from test_hierarchy import fixture, literal_hierarchy
from test_repl import BUILD, HERE, METRIC, MOVE, ROTATE, native_command, python_command, run_console
from test_sqlite_layers import FIRST, SECOND, VALUES, recipe_child


DELTA = (((0, 1), (), (2,)), ((2,), (), (1,)))
COUNTED_DELTA = (Call(((3,), (), ()), DELTA),)


@contextmanager
def console_process(command, path):
    with subprocess.Popen([*command, '--db', str(path)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=HERE,
                          text=True, encoding='utf-8') as process:
        def read(pipe, queue):
            for line in pipe:
                queue.put(line.rstrip('\r\n'))
            queue.put(None)

        stdout, stderr = Queue(), Queue()
        readers = [Thread(target=read, args=pair, daemon=True)
                   for pair in ((process.stdout, stdout), (process.stderr, stderr))]
        for reader in readers:
            reader.start()
        try:
            yield process, stdout, stderr
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
            for reader in readers:
                reader.join(timeout=5)


def read_until(queue, pattern):
    seen, deadline = [], monotonic()+12
    while monotonic() < deadline:
        try:
            line = queue.get(timeout=max(0, deadline-monotonic()))
        except Empty:
            break
        if line is None:
            break
        seen.append(line)
        if re.search(pattern, line):
            return line
    raise AssertionError(f'{pattern!r} absent from {seen!r}')


class CheckpointContract:
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=BUILD, prefix='console-checkpoint-')
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder/'knowledge.sqlite'

    def test_hot_checkpoint_avoids_sqlite_writer_lock(self):
        with console_process(self.command, self.path) as (process, stdout, stderr):
            request = f'{TARGET}\n{FULL}\n'
            process.stdin.write(request+'\n')
            process.stdin.flush()
            read_until(stdout, rf'^{WIDTH}> {METRIC.pattern}$')
            before = snapshot(self.path)
            with database(self.path) as connection:
                connection.execute('BEGIN IMMEDIATE')
                process.stdin.write(request)
                process.stdin.close()
                status = process.wait(timeout=12)
                self.assertEqual(status, 0, list(stderr.queue))
            self.assertEqual(snapshot(self.path), before)

    def test_failed_transaction_can_retry_same_learned_fact(self):
        Pool().save(self.path)
        with database(self.path) as connection:
            connection.execute("CREATE TRIGGER deny_console_fact BEFORE INSERT ON d0_entries "
                               "BEGIN SELECT RAISE(ABORT,'forced checkpoint failure'); END")
        with console_process(self.command, self.path) as (process, stdout, stderr):
            process.stdin.write(f'{TARGET}\n')
            process.stdin.flush()
            read_until(stdout, rf'^0> {METRIC.pattern}$')
            # A recovering console may already confirm the cooked program.
            # This transaction still must not expose any new input facts.
            before = snapshot(self.path)
            process.stdin.write(f'{FULL}\n\n')
            process.stdin.flush()
            diagnostic = read_until(stderr, 'forced checkpoint failure')
            self.assertEqual(diagnostic.count('SQLite:'), 1)
            self.assertEqual(snapshot(self.path), before)
            with database(self.path) as connection:
                connection.execute('DROP TRIGGER deny_console_fact')
            process.stdin.write('\n0\n')
            process.stdin.close()
            self.assertEqual(process.wait(timeout=12), 0, list(stderr.queue))
            read_until(stdout, rf'^(?:{WIDTH}> )+{METRIC.pattern}$')
        analysis = Pool().load(self.path, programs=[TARGET]).analyze(TARGET)
        support = analysis.parts[0].word.prepared.support
        self.assertIn((1 << WIDTH)-1, support.nodes)
        values, stop = (1,)*WIDTH, 4
        expected = literal_hierarchy(decode(TARGET), values, 8, stop)
        result = analysis.evaluate(values, 8, stop_variable=stop)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)

    def test_replaced_database_rebinds_resident_facts(self):
        for origin in ('cooked', 'restored'):
            with self.subTest(origin=origin):
                path = self.folder/f'{origin}.sqlite'
                if origin == 'restored':
                    seed = Pool()
                    seed.analyze(TARGET).apply((1,)*WIDTH)
                    seed.analyze(MOVE).apply((3, 4))
                    seed.save(path)
                with console_process(self.command, path) as (process, stdout, stderr):
                    process.stdin.write(f'{TARGET}\n{FULL}\n\n{MOVE}\n3 4\n\n')
                    process.stdin.flush()
                    read_until(stdout, rf'^{WIDTH}> {METRIC.pattern}$')
                    read_until(stdout, rf'^2> {METRIC.pattern}$')
                    replacement = self.folder/'replacement.sqlite'
                    outside = Pool()
                    outside.analyze(ROTATE).apply((3, 5, 7))
                    outside.save(replacement)
                    replacement.replace(path)
                    process.stdin.write(f'{TARGET}\n1\n\n')
                    process.stdin.flush()
                    read_until(stdout, rf'^{WIDTH}> {METRIC.pattern}$')
                    process.stdin.write(f'{MOVE}\n3 4\n')
                    process.stdin.close()
                    self.assertEqual(process.wait(timeout=12), 0, list(stderr.queue))
                restored = Pool().load(path)
                self.assertEqual({pid for pid, _ in restored._analyses}, {MOVE, ROTATE, TARGET})
                support = restored.analyze(TARGET).parts[0].word.prepared.support
                self.assertTrue({1, (1 << WIDTH)-1} <= support.nodes.keys())
                self.assertEqual(restored.analyze(MOVE).apply((3, 4)), (0, 7))

    def test_new_d0_fact_and_shared_children_survive_mixed_checkpoints(self):
        cases = [(fixture(program, VALUES), 7) for program in (FIRST, SECOND)]
        cases.append((fixture(DELTA, {0: 8, 1: 3, 2: 1}), 0))
        cases.append((fixture(COUNTED_DELTA, {0: 8, 1: 3, 2: 1, 3: 20}), 0))
        mixed = ''.join(f'{pid}\n'+(' '.join(map(str, values)))+'\n\n'
                        for (pid, _, values, _), _ in cases)
        batch = self.folder/'session.txt'
        batch.write_text(f'{TARGET}\n{FULL}\n\n'+mixed+f'{TARGET}\n1\n\n', encoding='utf-8')
        run = run_console(self.command, folder=self.folder, batch=batch, db=self.path)
        self.assertEqual((run.returncode, run.stderr), (0, ''), run.stdout)
        with database(self.path) as connection:
            fact = connection.execute('SELECT 1 FROM d0_entries WHERE slot=101 LIMIT 1').fetchone()
        self.assertEqual(fact, (1,))
        restored = Pool().load(self.path, programs=[TARGET]+[case[0] for case, _ in cases])
        support = restored.analyze(TARGET).parts[0].word.prepared.support
        self.assertTrue({1, (1 << WIDTH)-1} <= support.nodes.keys())
        parents = []
        for (pid, program, values, names), stop_name in cases:
            parent = restored.analyze(pid)
            stop = names.index(stop_name)
            expected = literal_hierarchy(program, values, 9, stop)
            result = parent.evaluate(values, 9, stop_variable=stop)
            self.assertEqual((result.values, result.steps, result.first_zero, result.terminated), expected)
            parents.append(parent)
        self.assertIs(recipe_child(parents[0]).analysis.recipe, recipe_child(parents[1]).analysis.recipe)


class PythonCheckpointTests(CheckpointContract, unittest.TestCase):
    command = python_command()

    def test_disk_full_classifies_without_latching_busy_or_permissions(self):
        from d0_sqlite import _sqlite_checkpoint_blocked, _sqlite_write_denied

        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE fixture(value BLOB)')
            pages, = db.execute('PRAGMA page_count').fetchone()
            db.execute(f'PRAGMA max_page_count={pages:d}')
            with self.assertRaises(sqlite3.OperationalError) as raised:
                db.execute('INSERT INTO fixture VALUES (zeroblob(1048576))')
        self.assertTrue(_sqlite_checkpoint_blocked(raised.exception))
        self.assertFalse(_sqlite_write_denied(raised.exception))
        self.assertFalse(_sqlite_checkpoint_blocked(sqlite3.OperationalError('database is locked')))
        # Python 3.10 does not expose the trigger's extended error code.
        self.assertTrue(_sqlite_checkpoint_blocked(sqlite3.IntegrityError('custom abort message')))

    def test_trigger_failure_attempts_disk_once_per_block_and_keeps_each_row(self):
        from console import _ConsoleWorker
        from d0_sqlite import load
        from pid_worker import CacheWrites, _run_block

        trace = []
        with closing(CacheWrites()) as memory, closing(CacheWrites()) as supervisor:
            with closing(_ConsoleWorker((str(self.path), True), memory, set())) as worker:
                list(worker.request('select', (TARGET,)))
                writer = worker.connection.acquire(self.path, write=True)
                writer.set_trace_callback(trace.append)
                with database(self.path) as connection:
                    connection.execute("CREATE TRIGGER stop_checkpoint BEFORE INSERT ON d0_entries "
                                       "BEGIN SELECT RAISE(ABORT, 'fixture disk failure'); END")
                with patch('pid_worker._send') as send:
                    rows = ((TARGET, FULL), (TARGET, '1'), (TARGET, '0 1'))
                    _run_block('console', worker, memory, None, 'evaluate', rows)
                self.assertEqual(trace.count('BEGIN IMMEDIATE'), 1)
                before = snapshot(self.path)
                for call in send.call_args_list:
                    final, result, changes, debt, error = call.args[1]
                    self.assertTrue(final)
                    self.assertIsNotNone(result)
                    self.assertEqual(debt, TARGET)
                    self.assertIsNone(error)
                    supervisor.apply(changes)
                self.assertEqual(send.call_count, len(rows))
                self.assertEqual(snapshot(self.path), before)
                recovered = load(None, _memory=supervisor)
                support = recovered.analyze(TARGET).parts[0].word.prepared.support
                self.assertTrue({1, 2, (1 << WIDTH)-1} <= support.nodes.keys())

                with database(self.path) as connection:
                    connection.execute('DROP TRIGGER stop_checkpoint')
                list(worker.request('evaluate', (TARGET, '1')))
                self.assertEqual(trace.count('BEGIN IMMEDIATE'), 2)
        support = Pool().load(self.path).analyze(TARGET).parts[0].word.prepared.support
        self.assertTrue({1, 2, (1 << WIDTH)-1} <= support.nodes.keys())

    def test_failed_batch_maintenance_keeps_debt_through_retry_and_restart(self):
        from console import _ConsoleWorker
        from pid_worker import CacheWrites, PythonWorker, _run_request

        for restart in (False, True):
            with self.subTest(restart=restart), ExitStack() as stack:
                path = self.folder / f'retry-{restart}.sqlite'
                options = str(path), True
                supervisor = stack.enter_context(closing(PythonWorker('console', options)))

                def open_worker():
                    memory = stack.enter_context(closing(CacheWrites(supervisor.cache.snapshot())))
                    worker = _ConsoleWorker(options, memory, set(supervisor.pending_disk))
                    return stack.enter_context(closing(worker))

                worker = open_worker()

                def request(action, *args):
                    with patch('pid_worker._send') as send:
                        _run_request('console', worker, worker.memory, None, action, args)
                    send.assert_called_once()
                    return supervisor._reply(send.call_args.args[1])

                request('select', TARGET)
                with database(path) as connection:
                    connection.execute("CREATE TRIGGER deny_fact BEFORE INSERT ON d0_entries "
                                       "BEGIN SELECT RAISE(ABORT, 'fixture checkpoint failure'); END")
                _, result, error = request('evaluate', TARGET, FULL)
                self.assertIsNotNone(result)
                self.assertIsNone(error)
                self.assertEqual(supervisor.pending_disk, {TARGET})
                with database(path) as connection:
                    connection.execute('DROP TRIGGER deny_fact')

                with patch.object(type(worker.connection), 'finish_batch_pid',
                                  side_effect=sqlite3.OperationalError('fixture maintenance failure')):
                    _, _, error = request('leave', TARGET, False)
                self.assertEqual(error, 'SQLite: fixture maintenance failure')
                self.assertEqual(worker.pending_disk, {TARGET})
                self.assertEqual(supervisor.pending_disk, {TARGET})
                saved = Pool().load(path, programs=[TARGET]).analyze(TARGET)
                self.assertIn((1 << WIDTH)-1, saved.parts[0].word.prepared.support.nodes)
                committed = snapshot(path)

                if restart:
                    worker.close()
                    worker = open_worker()
                _, result, error = request('leave', TARGET, False)
                self.assertIsNotNone(result)
                self.assertIsNone(error)
                self.assertFalse(worker.pending_disk)
                self.assertFalse(supervisor.pending_disk)
                self.assertFalse(supervisor.cache.present)
                self.assertEqual(snapshot(path), committed)

    def test_generic_checkpoint_writes_only_new_proofs_and_keeps_failed_suffix(self):
        from d0_journal import Journal
        from d0_sqlite import checkpoint
        from l0_words import Ledger
        from test_l0_generic_sqlite import RECURRENT

        pool = Pool()
        pool._journal = journal = Journal(True)
        pid = encode(RECURRENT)[0]
        plan = pool.analyze(pid).parts[0].word.generic()
        plan.store.clocks_for(plan.store.lookup((7, 3, 0)))
        self.assertFalse(checkpoint(pool, self.path)['fallback'])
        first_count = journal.proofs_saved
        self.assertGreater(first_count, 0)

        # This leaf changes slot 140 but shares the same scalar proofs.
        plan.store.clocks_for(plan.store.lookup((3, 7, 0)))
        with patch.object(Ledger, 'snapshot', side_effect=AssertionError('unchanged proofs were exported')):
            self.assertEqual(checkpoint(pool, self.path)['facts_visited'], 1)
            self.assertEqual(checkpoint(pool, self.path)['facts_visited'], 0)
        before = snapshot(self.path)
        with database(self.path) as connection:
            proofs_before = connection.execute("SELECT value FROM l0_runtime WHERE key='proofs'").fetchone()

        second_pid = encode(RECURRENT+(((0,), (1,), (2,)),))[0]
        second = pool.analyze(second_pid).parts[0].word.generic()
        second.store.clocks_for(second.store.lookup((7, 3, 0)))
        self.assertGreater(pool._l0_ledger.proof_count, first_count)
        with database(self.path) as connection:
            connection.execute("CREATE TRIGGER deny_generic BEFORE INSERT ON d0_entries WHEN NEW.slot=140 "
                               "BEGIN SELECT RAISE(ABORT,'generic checkpoint rollback'); END")
        with self.assertRaisesRegex(IntegrityError, 'generic checkpoint rollback'):
            checkpoint(pool, self.path)
        self.assertEqual(journal.proofs_saved, first_count)
        self.assertEqual(snapshot(self.path), before)
        with database(self.path) as connection:
            self.assertEqual(connection.execute("SELECT value FROM l0_runtime WHERE key='proofs'").fetchone(),
                             proofs_before)
            connection.execute('DROP TRIGGER deny_generic')
        with patch.object(Ledger, 'snapshot', autospec=True, side_effect=Ledger.snapshot) as export:
            self.assertFalse(checkpoint(pool, self.path)['fallback'])
        export.assert_called_once_with(pool._l0_ledger, start=first_count)
        self.assertEqual(journal.proofs_saved, pool._l0_ledger.proof_count)
        after = snapshot(self.path)
        pool.save(self.path)
        self.assertEqual(snapshot(self.path), after)
        restored = Pool().load(self.path)
        self.assertEqual(restored._l0_ledger.snapshot(), pool._l0_ledger.snapshot())

    def test_generic_checkpoint_merges_proofs_from_stale_mounts(self):
        from console import _Session
        from d0_sqlite import checkpoint
        from test_l0_generic_sqlite import RECURRENT

        pids = [encode(rows)[0] for rows in (RECURRENT, RECURRENT+(((0,), (1,), (2,)),))]
        for mode in ('delete', 'wal'):
            with self.subTest(mode=mode):
                path = self.folder/f'proofs-{mode}.sqlite'
                seed = Pool()
                for pid in pids:
                    seed.analyze(pid).parts[0].word.generic()
                seed.save(path)
                with database(path) as connection:
                    self.assertEqual(connection.execute(f'PRAGMA journal_mode={mode}').fetchone(), (mode,))
                sessions = [_Session(path) for _ in pids]
                expected = set()
                for session, pid in zip(sessions, pids):
                    plan = session.select(pid).parts[0].word.generic()
                    plan.store.clocks_for(plan.store.lookup((7, 3, 0)))
                    expected.update(session.current_pool._l0_ledger.proofs)
                self.assertEqual(len(expected), 9)
                for session in sessions:
                    self.assertFalse(checkpoint(session.current_pool, path)['fallback'])
                self.assertEqual(set(Pool().load(path)._l0_ledger.proofs), expected)

    def test_checkpoint_retries_after_replacement_between_stat_and_open(self):
        import d0_sqlite
        from d0_journal import Journal

        pool = Pool()
        pool._journal = Journal(True)
        target = pool.analyze(TARGET)
        target.apply((1,)*WIDTH)
        d0_sqlite.checkpoint(pool, self.path)
        target.apply((1,)+(0,)*(WIDTH-1))

        replacement = self.folder/'replacement.sqlite'
        outside = Pool()
        outside.analyze(MOVE).apply((3, 4))
        outside.save(replacement)
        connect = d0_sqlite.sqlite3.connect

        def replace_before_open(path, *args, **kwargs):
            replacement.replace(path)
            return connect(path, *args, **kwargs)

        with patch.object(d0_sqlite.sqlite3, 'connect', replace_before_open):
            with self.assertRaisesRegex(RuntimeError, 'SQLite file changed during checkpoint'):
                d0_sqlite.checkpoint(pool, self.path)
        self.assertTrue(pool._journal)
        self.assertEqual({pid for pid, _ in Pool().load(self.path)._analyses}, {MOVE})

        self.assertTrue(d0_sqlite.checkpoint(pool, self.path)['fallback'])
        restored = Pool().load(self.path)
        self.assertEqual({pid for pid, _ in restored._analyses}, {MOVE, TARGET})
        support = restored.analyze(TARGET).parts[0].word.prepared.support
        self.assertTrue({1, (1 << WIDTH)-1} <= support.nodes.keys())


class NativeCheckpointTests(CheckpointContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.command = native_command()

    def test_nested_literal_checkpoint_skips_warm_writer_lock(self):
        pid, values = 415, (2, 5, 1)
        request = f'{pid}\n'+(' '.join(map(str, values)))+'\n'
        with console_process(self.command, self.path) as (process, stdout, stderr):
            process.stdin.write(request+'\n')
            process.stdin.flush()
            read_until(stdout, rf'^3> {METRIC.pattern}$')
            before = snapshot(self.path)
            with database(self.path) as connection:
                self.assertIsNone(connection.execute('SELECT 1 FROM d0_entries WHERE slot=82').fetchone())
                connection.execute('BEGIN IMMEDIATE')
                process.stdin.write(request)
                process.stdin.close()
                self.assertEqual(process.wait(timeout=12), 0, list(stderr.queue))
            self.assertEqual(snapshot(self.path), before)

    def test_nested_checkpoint_keeps_learned_links_and_stop(self):
        pid, values = 1302419, (2, 5, 0, 1, 0)
        source = f'{pid}\n'+(' '.join(map(str, values)))+'\n\n\n'
        result = run_console(self.command, source, folder=self.folder, db=self.path)
        self.assertEqual((result.returncode, result.stderr), (0, ''), result.stdout)
        with database(self.path) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM d0_entries WHERE slot=82').fetchone(), (2,))
        restored = Pool().load(self.path, programs=[pid]).analyze(pid)
        for stop in range(len(values)):
            expected = literal_hierarchy(decode(pid), values, 40, stop)
            actual = restored.evaluate(values, 40, stop_variable=stop)
            self.assertEqual((actual.values, actual.steps, actual.first_zero, actual.terminated), expected)

    def test_concurrent_guarded_masks_share_the_persisted_compiler(self):
        rows = (((0,), (1,), (2,)), ((1,), (), (0,)), ((2,), (), (1,)))
        pid = encode(rows)[0]
        cases = ((python_command(), (1, 0, 0)), (self.command, (1, 1, 0)))
        for mode in ('delete', 'wal'):
            with self.subTest(mode=mode):
                path = self.folder/f'guarded-{mode}.sqlite'
                seed = Pool()
                seed.analyze(pid)
                seed.save(path)
                with database(path) as connection:
                    self.assertEqual(connection.execute(f'PRAGMA journal_mode={mode}').fetchone(), (mode,))
                with ExitStack() as cleanup:
                    writers = []
                    for command, values in cases:
                        process, stdout, stderr = cleanup.enter_context(console_process(command, path))
                        process.stdin.write(f'{pid}\n'+' '.join(map(str, values))+'\n')
                        process.stdin.flush()
                        expected = ' '.join(map(str, literal_hierarchy(rows, values, 1)[0]))
                        read_until(stdout, rf'^3> {re.escape(expected)}$')
                        writers.append((process, stderr))
                    for process, _ in writers:
                        process.stdin.close()
                    for process, stderr in writers:
                        self.assertEqual(process.wait(timeout=12), 0, list(stderr.queue))
                restored = Pool().load(path)
                analysis = restored.analyze(pid)
                flow = next(iter(restored._guard_flows.values()))
                before = len(flow._states), len(flow.nodes), restored.stats()['successor_computations']
                for _, values in cases:
                    self.assertEqual(analysis.apply(values), literal_hierarchy(rows, values, 1)[0])
                self.assertEqual((len(flow._states), len(flow.nodes),
                                  restored.stats()['successor_computations']), before)

    def test_confirmed_guard_image_merges_external_changes_after_failed_checkpoint(self):
        rows = (((0,), (1,), (2,)), ((1,), (), (0,)), ((2,), (), (1,)))
        pid = encode(rows)[0]
        native_inputs = ((1, 0, 0), (1, 1, 0), (1, 1, 1))
        outside = (1, 0, 1)
        with console_process(self.command, self.path) as (process, stdout, stderr):
            def visit(values):
                process.stdin.write(f'{pid}\n'+ ' '.join(map(str, values))+'\n\n')
                process.stdin.flush()

            visit(native_inputs[0])
            read_until(stdout, rf'^3> {METRIC.pattern}$')
            with database(self.path) as connection:
                connection.execute("CREATE TRIGGER deny_guard BEFORE UPDATE ON d0_entries "
                                   "WHEN NEW.slot=80 BEGIN SELECT RAISE(ABORT,'guard retry'); END")
            visit(native_inputs[1])
            read_until(stderr, 'guard retry')
            read_until(stdout, rf'^{METRIC.pattern}$')
            with database(self.path) as connection:
                connection.execute('DROP TRIGGER deny_guard')
            process.stdin.write('\n')
            process.stdin.flush()
            read_until(stdout, rf'^(?:3> )+{METRIC.pattern}$')
            other = Pool().load(self.path, programs=[pid])
            other.analyze(pid).apply(outside)
            other.save(self.path)
            visit(native_inputs[2])
            process.stdin.close()
            self.assertEqual(process.wait(timeout=12), 0, list(stderr.queue))

        restored = Pool().load(self.path, programs=[pid])
        analysis = restored.analyze(pid)
        flow = next(iter(restored._guard_flows.values()))
        before = len(flow._states), len(flow._resolved)
        for values in (*native_inputs, outside):
            self.assertEqual(analysis.apply(values), literal_hierarchy(decode(pid), values, 1)[0])
        self.assertEqual((len(flow._states), len(flow._resolved)), before)

    def test_reopened_guard_image_requires_live_matrix_reference(self):
        from d0_binary import fingerprint, matrix_pack, tree_unpack

        width = 5
        rows = tuple(((i,), (i+width,), (2*width,)) for i in range(width))
        pid, names = encode(rows, index_to_name=True)
        program = decode(pid)

        def values(mask):
            return tuple(int(v < width or width <= v < 2*width and mask & (1 << (v-width)))
                         for v in names)

        pool = Pool()
        plan = pool.analyze(pid)
        for mask in range(16):
            self.assertEqual(plan.apply(values(mask)), literal_hierarchy(program, values(mask), 1)[0])
        flow = next(iter(pool._guard_flows.values()))
        flow._matrix_for(next(iter(flow.resolved)))
        pool.save(self.path)
        with database(self.path) as connection:
            image, = connection.execute('SELECT value FROM d0_entries WHERE slot=80').fetchone()
            self.assertGreater(len(image), 4096)
            mid, = {state[5] for state in tree_unpack(image)[4] if state[5] is not None}
            matrix = connection.execute('SELECT hash,data FROM d0_objects WHERE id=?', (mid,)).fetchone()

        with console_process(self.command, self.path) as (process, stdout, stderr):
            process.stdin.write(f'{pid}\n')
            process.stdin.flush()
            read_until(stdout, rf'^0> {METRIC.pattern}$')

            foreign = matrix_pack(((0,)*flow.width,)*flow.width)
            with database(self.path) as connection:
                connection.execute('UPDATE d0_objects SET hash=?,data=? WHERE id=?',
                                   (fingerprint(foreign), foreign, mid))
            process.stdin.write(' '.join(map(str, values(16)))+'\n')
            process.stdin.flush()
            expected = ' '.join(map(str, literal_hierarchy(program, values(16), 1)[0]))
            read_until(stdout, rf'^{len(names)}> {re.escape(expected)}$')
            read_until(stdout, rf'^{METRIC.pattern}$')
            process.stdin.write('\n')
            process.stdin.flush()
            read_until(stderr, 'guarded matrix disagrees with rows')

            with database(self.path) as connection:
                self.assertEqual(connection.execute('SELECT value FROM d0_entries WHERE slot=80').fetchone(), (image,))
                connection.execute('UPDATE d0_objects SET hash=?,data=? WHERE id=?', (*matrix, mid))
            process.stdin.write('\n')
            process.stdin.close()
            self.assertEqual(process.wait(timeout=12), 0, list(stderr.queue))

        restored = Pool().load(self.path, programs=[pid])
        plan = restored.analyze(pid)
        flow = next(iter(restored._guard_flows.values()))
        learned = len(flow.resolved)
        for mask in range(17):
            self.assertEqual(plan.apply(values(mask)), literal_hierarchy(program, values(mask), 1)[0])
        self.assertEqual(len(flow.resolved), learned)


if __name__ == '__main__':
    unittest.main()
