import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from sqlite3 import IntegrityError
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import d0_binary as wire
from d0 import Pool
from d0_guarded import Flow, _move, merge_snapshots
from d0_journal import Journal
from d0_sqlite import _WriteImages, _guard_blob, _write_l0_runtime, checkpoint, load_resident
from l0_words import Ledger, _ProofIndex, _pack_proofs
from pid import decode, encode
from test_d0_sqlite import database
from test_hierarchy import literal_hierarchy


class WriterImages(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=build)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_guard_image_recovers_merges_and_retries(self):
        width = 5
        rows = tuple(((i,), (i+width,), (2*width,)) for i in range(width))
        pid, names = encode(rows, index_to_name=True)
        program = decode(pid)

        def evaluate(plan, mask):
            values = tuple(int(v < width or width <= v < 2*width and mask & (1 << (v-width)))
                           for v in names)
            self.assertEqual(plan.apply(values), literal_hierarchy(program, values, 1)[0])
            return values

        def restore(path, images):
            pool = load_resident(path, pid, _images=images)
            pool._journal = Journal(True)
            return pool

        with self.subTest('guard checkpoint'):
            path = self.folder/'guard.sqlite'
            pool = Pool()
            pool._journal = Journal(True)
            plan = pool.analyze(pid)
            for mask in range(16):
                evaluate(plan, mask)
            flow = next(iter(pool._guard_flows.values()))
            flow._matrix_for(next(iter(flow.resolved)))
            checkpoint(pool, path)

            images = _WriteImages()
            pool = restore(path, images)
            plan = pool.analyze(pid)
            self.assertGreater(images.retained_bytes, 4096)
            original = tuple(images.guards.items.values())
            evaluate(plan, 16)
            with database(path) as connection:
                connection.execute('CREATE TRIGGER reject_guard BEFORE INSERT ON d0_entries '
                                   "WHEN NEW.slot=80 BEGIN SELECT RAISE(ABORT,'test rollback'); END")
            with self.assertRaisesRegex(IntegrityError, 'test rollback'):
                checkpoint(pool, path, _images=images)
            self.assertEqual(tuple(images.guards.items.values()), original)
            self.assertTrue(pool._journal)
            with database(path) as connection:
                connection.execute('DROP TRIGGER reject_guard')
            flow = next(iter(pool._guard_flows.values()))
            before = images.guards.items[flow]
            self.assertGreater(len(before[4][0]), 0)
            self.assertGreater(len(before[4][1]), 0)
            with patch('d0_guarded.merge_snapshots', side_effect=AssertionError('exact prior image')):
                with patch('d0_sqlite._guard_blob', wraps=_guard_blob) as pack:
                    checkpoint(pool, path, _images=images)
                    self.assertIs(pack.call_args.args[2], before)

            confirmed = tuple(images.guards.items.values())
            _, blob, refs, *_ = confirmed[0]
            mid, = refs.values()
            foreign_matrix = wire.matrix_pack(((0,)*flow.width,)*flow.width)
            evaluate(plan, 19)
            with database(path) as connection:
                saved_matrix = connection.execute('SELECT hash,data FROM d0_objects WHERE id=?', (mid,)).fetchone()
                connection.execute('UPDATE d0_objects SET hash=?,data=? WHERE id=?',
                                   (wire.fingerprint(foreign_matrix), foreign_matrix, mid))
            with self.assertRaisesRegex(ValueError, 'conflicting guarded state knowledge'):
                checkpoint(pool, path, _images=images)
            self.assertEqual(tuple(images.guards.items.values()), confirmed)
            with database(path) as connection:
                self.assertEqual(connection.execute('SELECT value FROM d0_entries WHERE slot=80').fetchone(), (blob,))
                connection.execute('UPDATE d0_objects SET hash=?,data=? WHERE id=?', (*saved_matrix, mid))
            with patch('d0_guarded.merge_snapshots', side_effect=AssertionError('restored matrix reference')):
                checkpoint(pool, path, _images=images)

            foreign = restore(path, None)
            evaluate(foreign.analyze(pid), 17)
            checkpoint(foreign, path)
            evaluate(plan, 18)
            with patch('d0_guarded.merge_snapshots', wraps=merge_snapshots) as merge:
                checkpoint(pool, path, _images=images)
                self.assertEqual(merge.call_count, 1)
            recovered = restore(path, _WriteImages())
            flow = next(iter(recovered._guard_flows.values()))
            before = flow.revision
            for mask in range(20):
                evaluate(recovered.analyze(pid), mask)
            self.assertEqual(flow.revision, before)
            variable = names.index(0)
            for mask in range(20):
                values = evaluate(recovered.analyze(pid), mask)
                literal = literal_hierarchy(program, values, 2, variable)[2]
                date = recovered.analyze(pid).first_zero_until(values, 2, variable)
                self.assertEqual(date.steps if date.status == 'FOUND' else None, literal)

    def test_guard_spans_preserve_reindexed_alias_rows(self):
        rows = (((1,), (4, 5), (0, 2)), ((3,), (5,), (6,)), ((5,), (3, 6), (1, 2)),
                ((6,), (1,), (5,)), ((4,), (0,), (2, 5)), ((4,), (3, 6), (1,)),
                ((0,), (2, 3), (4, 6)), ((3,), (2, 4), (0,)))
        flow = Flow(Pool(), rows)
        for mask in (112, 52):
            flow.resolve(mask)
        # Reopen the alias inputs written by the old compiler for these two
        # edges. The first input owns a row table entry outside the states.
        legacy = list(flow.snapshot(lambda _: self.fail('unexpected matrix')))
        table = legacy[4]
        root = legacy[1]
        branch = table[root][4]
        leaf = table[branch][3]
        source, _, targets = rows[flow.root.pc]
        raw = _move(flow.root.rows, source[0], targets)
        self.assertNotIn(raw, legacy[2])
        legacy[10] = ((table[root][0]+1, len(legacy[2]), table[branch][2], branch),
                      (table[branch][0]+1, table[branch][1], table[leaf][2], leaf))
        legacy[2] += (raw,)
        flow = Flow.restore(Pool(), flow.object_identity, tuple(legacy),
                            lambda _: self.fail('unexpected matrix'))
        facts = []
        prior = flow.snapshot(lambda _: self.fail('unexpected matrix'), fact_values=facts)
        blob, bounds = _guard_blob(prior, facts, None)
        self.assertEqual(blob, wire.tree_pack(prior))
        decoded, ends = wire.tree_fields(blob, 11)
        self.assertEqual(decoded, prior)
        self.assertEqual(tuple(ends[2:5]), bounds)
        known = (1, blob, {}, bounds, (prior[2], tuple(facts)), 0)

        flow.resolve(31)
        facts.clear()
        current = flow.snapshot(lambda _: self.fail('unexpected matrix'), fact_values=facts)
        self.assertGreater(len(current[2]), len(prior[2]))
        self.assertNotEqual(current[2][:len(prior[2])], prior[2])
        self.assertNotEqual(current[10][0][1], prior[10][0][1])
        self.assertEqual(current[2][current[10][0][1]], raw)
        actual, _ = _guard_blob(current, facts, known)
        self.assertEqual(actual, wire.tree_pack(current))
        restored = Flow.restore(Pool(), flow.object_identity, wire.tree_unpack(actual),
                                lambda _: self.fail('unexpected matrix'))
        for mask in (112, 52, 31):
            self.assertEqual(restored.resolve(mask).rows, flow.resolve(mask).rows)

    def test_proof_index_requires_same_prior_and_preserves_wire(self):
        def record(i):
            return ((2,),), (i,), 1

        ledger = Ledger()
        prior = {record(i): () for i in range(1, 600)}
        proof_blob = wire.tree_pack(_pack_proofs(ledger.max_nodes, ledger.max_bytes, prior))
        profile_blob = wire.tree_pack((1, ledger.max_nodes, ledger.max_bytes))
        ledger.admit_proof(record(600), None)
        with self.subTest('proof checkpoint'):
            with database(self.folder/'proof.sqlite') as connection:
                connection.execute('CREATE TABLE l0_runtime(key TEXT PRIMARY KEY, value BLOB NOT NULL)')
                connection.executemany('INSERT INTO l0_runtime VALUES (?,?)',
                                       (('ledger', profile_blob), ('proofs', proof_blob)))
                image = profile_blob, proof_blob, _ProofIndex(wire.tree_unpack(proof_blob)), None
                counters = {'written_bytes': 0}
                from l0_words import _proof_records
                with patch('l0_words._proof_records', wraps=_proof_records) as parse:
                    saved = _write_l0_runtime(connection, ledger, counters, start=0, known=image, remember=True)
                    self.assertEqual(parse.call_count, 1)
                complete = {**prior, record(600): ()}
                expected = wire.tree_pack(_pack_proofs(ledger.max_nodes, ledger.max_bytes, complete))
                self.assertEqual(saved[1], expected)

                complete[record(601)] = ()
                foreign = wire.tree_pack(_pack_proofs(ledger.max_nodes, ledger.max_bytes, complete))
                connection.execute("UPDATE l0_runtime SET value=? WHERE key='proofs'", (foreign,))
                ledger.admit_proof(record(602), None)
                with patch('l0_words._proof_records', wraps=_proof_records) as parse:
                    saved = _write_l0_runtime(connection, ledger, counters, start=1, known=saved, remember=True)
                    self.assertEqual(parse.call_count, 2)
                complete[record(602)] = ()
                self.assertEqual(saved[1], wire.tree_pack(_pack_proofs(ledger.max_nodes, ledger.max_bytes, complete)))
