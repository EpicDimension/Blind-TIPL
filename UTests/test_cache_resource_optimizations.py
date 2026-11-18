"""Wire compatibility and durable zero-potential tails, using independent data."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from contextlib import closing
from pathlib import Path
import random
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import d0_binary as binary
from d0 import Pool
from native_test_paths import BUILD
from test_d0_sqlite import matrix_blob, Native
from test_resources import prepared, literal, periodic_resource, L0


class MatrixKernelWire(unittest.TestCase):
    def test_all_integer_widths_match_the_independent_wire_encoder(self):
        rng = random.Random(2026102038)
        for width in (0, 1, 2, 7, 8, 9, 16, 31):
            for maximum in (1, 255, 256, 65535, 65536, (1 << 32)-1,
                            1 << 32, (1 << 63)-1, 1 << 63,
                            (1 << 64)-1, 1 << 64, (1 << 200)+17):
                for dense in (False, True):
                    rows = tuple(tuple(rng.randrange(maximum+1)
                                       if dense or rng.randrange(8) == 0 else 0
                                       for _ in range(width)) for __ in range(width))
                    with self.subTest(width=width, maximum=maximum, dense=dense):
                        self.assertEqual(binary.matrix_pack(rows), matrix_blob(rows))
                        self.assertEqual(binary.matrix_unpack(matrix_blob(rows)), rows)

    def test_numpy_views_endianness_and_exact_uint64_boundary(self):
        rows = np.arange(256, dtype=np.uint64).reshape(16, 16)
        for array in (rows, rows.T, rows[::-1, ::-1], rows.astype('>u8')):
            self.assertEqual(binary.matrix_pack(array), matrix_blob(array))
        # NumPy infers float64 for this Python mixture. Its integer payload
        # must retain the last bit, rather than silently passing through float.
        boundary = tuple(tuple((1 << 63)+1 if i == j else 1
                               for j in range(8)) for i in range(8))
        self.assertEqual(binary.matrix_pack(boundary), matrix_blob(boundary))
        self.assertEqual(binary.matrix_unpack(binary.matrix_pack(boundary)), boundary)
        for width in (1, 7, 8, 9):
            rows = tuple(tuple(int(i == j) for j in range(width)) for i in range(width))
            self.assertEqual(binary.matrix_pack(rows), matrix_blob(rows))
            zero = tuple((0,)*width for _ in range(width))
            self.assertEqual(binary.matrix_pack(zero), matrix_blob(zero))

    def test_invalid_negative_and_ragged_inputs(self):
        for rows in (((-1,),), ((1, 2), (3,)), np.full((8, 8), -1, dtype=np.int64)):
            with self.assertRaises(ValueError):
                binary.matrix_pack(rows)

    def test_short_binary_matrix_rejects_noncanonical_payloads(self):
        for data in (b"\0\1", b"\0\2", b"\1\2\0", b"\1\2\1", b"\1\2\2",
                     b"\2\2\x09", b"\2\2\x10", b"\2\2\x01\0",
                     b"\x82\0\2\1", b"\x08\2\x01"+b"\0"*7):
            with self.subTest(data=data), self.assertRaises(ValueError):
                binary.matrix_unpack(data)
        # A sparse descriptor would tie at this width. Dense wins ties.
        self.assertEqual(binary.matrix_unpack(b"\x05\2\1\0\0\0"),
                         ((1, 0, 0, 0, 0),)+((0,)*5,)*4)


class ResourceTailSnapshot(unittest.TestCase):
    RAW = (((0, 1), (), (2, 3)), ((2,), (), (0,)),
           ((3,), (), (4, 5)), ((4,), (), (3,)), ((5,), (), (3,)))

    def test_learned_d0_tail_survives_recovery_and_append_only_merge(self):
        initial = {0: 2, 1: 7, 2: 0, 3: 1, 4: 0, 5: 0}
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'tail.sqlite3'
            plan, program, values, _ = prepared(self.RAW, initial)
            expected = literal(program, values, 19)
            self.assertEqual(plan.apply(values, 19), expected)
            plan.pool.save(path)
            with closing(sqlite3.connect(path)) as connection:
                entries = connection.execute('SELECT owner,key,value FROM d0_entries WHERE slot=104').fetchall()
            # The delta feeds a growing D0 background. Exhausting its reserve
            # leaves a genuine infinite tail whose saved recipe is valuable.
            self.assertTrue(entries)
            with patch('components._split', side_effect=AssertionError('recooked recovered tail')):
                restored = Pool(path)
                loaded = restored.analyze(plan.pid, plan.limits)
                self.assertEqual(loaded.apply(values, 19), expected)
            restored.save(path)
            with Native() as native:
                native.request('load '+str(path))
                meta = native.request(f'analyze {plan.pid} 0 - - -')
                text = f'{len(values)} '+' '.join(map(str, values))
                self.assertEqual(tuple(native.request(f"applyl0 {meta['id']} 19 {text}")['values']), expected)
                native.request('save '+str(path))
            self.assertEqual(Pool(path).analyze(plan.pid, plan.limits).apply(values, 19), expected)

    def test_corrupt_tail_coordinates_and_references_are_rejected(self):
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            original = Path(folder)/'original.sqlite3'
            plan, _, values, _ = prepared(self.RAW, {0: 2, 1: 7, 2: 0, 3: 1, 4: 0, 5: 0})
            plan.apply(values, 19)
            plan.pool.save(original)
            for change in ('mapping', 'recipe', 'key'):
                path = Path(folder)/(change+'.sqlite3')
                shutil.copyfile(original, path)
                with closing(sqlite3.connect(path)) as connection:
                    owner, value = connection.execute('SELECT owner,value FROM d0_entries WHERE slot=104 LIMIT 1').fetchone()
                    version, recipe, mapping = binary.tree_unpack(value)
                    if change == 'mapping':
                        value = binary.tree_pack((version, recipe, mapping+(999,)))
                    elif change == 'recipe':
                        value = binary.tree_pack((version, 1 << 60, mapping))
                    if change == 'key':
                        connection.execute('UPDATE d0_entries SET key=? WHERE owner=? AND slot=104', (b'bad', owner))
                    else:
                        connection.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=104', (value, owner))
                    connection.commit()
                with self.assertRaises(ValueError):
                    Pool(path)
                with Native() as native:
                    with self.assertRaisesRegex(AssertionError, 'error'):
                        native.request('load '+str(path))

    def test_saved_inactive_reserve_calendar_needs_no_recipe_recooking(self):
        raw, initial = periodic_resource((3, 5))
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            path = Path(folder)/'calendar.sqlite3'
            plan, program, values, labels = prepared(raw, initial)
            expected = literal(program, values, 1000)
            self.assertEqual(plan.apply(values, 1000), expected)
            self.assertIsNone(plan.first_zero(values, labels[0]))
            plan.pool.save(path)
            with closing(sqlite3.connect(path)) as connection:
                self.assertGreater(connection.execute('SELECT count(*) FROM d0_entries WHERE slot=105').fetchone()[0], 0)
            with patch('components._split', side_effect=AssertionError('recooked recovered calendar')):
                restored = Pool(path)
                loaded = restored.analyze(plan.pid, L0)
                self.assertEqual(loaded.apply(values, 1000), expected)
                self.assertIsNone(loaded.first_zero(values, labels[0]))
            restored.save(path)
            with Native() as native:
                native.request('load '+str(path))
                identifier = native.request(f'analyze {plan.pid} 0 - - -')['id']
                text = str(len(values))+' '+' '.join(map(str, values))
                self.assertEqual(tuple(native.request(f'applyl0 {identifier} 1000 {text}')['values']), expected)
                self.assertIsNone(native.request(f'firstzeroknown {identifier} {labels[0]} {text}')['step'])
                native.request('save '+str(path))
            recovered = Pool(path).analyze(plan.pid, L0)
            self.assertEqual(recovered.apply(values, 1000), expected)



if __name__ == '__main__':
    unittest.main()
