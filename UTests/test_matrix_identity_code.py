"""Canonical blob flags avoid rescanning immutable matrix coefficients."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from d0 import Pool
from d0_binary import fingerprint, matrix_pack
from test_d0_sqlite import BUILD


class MatrixIdentityCodeTests(unittest.TestCase):
    def test_all_small_flags_and_uleb_width_boundaries(self):
        matrices = [tuple(tuple((bits >> (3*i+j)) & 1 for j in range(3)) for i in range(3))
                    for bits in range(512)]
        matrices += [tuple(tuple(values[2*i+j] for j in range(2)) for i in range(2))
                     for values in product(range(4), repeat=4)]
        matrices.append(())
        for n in (1, 127, 128, 129):
            matrices.append(tuple(tuple(int(i == j) for j in range(n)) for i in range(n)))
        for matrix in matrices:
            expected = all(value == (i == j) for i, row in enumerate(matrix)
                           for j, value in enumerate(row))
            pool = Pool()
            owner = pool._matrix(matrix)
            self.assertIs(owner.is_identity, expected)
            recovered = Pool()._matrix_from_blob(matrix_pack(matrix))
            self.assertIs(recovered.is_identity, expected)
        empty = Pool()._matrix_from_blob(b'\x00\x00')
        self.assertTrue(empty.is_zero)
        self.assertTrue(empty.is_identity)

    def test_noncanonical_identity_encodings_are_rejected_before_flags(self):
        # Both payloads encode I3 numerically but omit its canonical code1.
        forged = (b'\x03\x02\x11\x01',
                  b'\x03\x03\x01\x00\x00\x00\x01\x00\x00\x00\x01')
        for blob in forged:
            with self.assertRaises(ValueError):
                Pool()._matrix_from_blob(blob)
        with TemporaryDirectory(dir=BUILD) as folder:
            for index, blob in enumerate(forged):
                path = Path(folder)/f'noncanonical-{index}.db'
                pool = Pool()
                matrix = pool._matrix(((1, 0, 0), (0, 1, 0), (0, 0, 1)))
                pool.save(path)
                conn = sqlite3.connect(path)
                try:
                    conn.execute('UPDATE d0_objects SET hash=?,data=? WHERE kind=1 AND data=?',
                                 (fingerprint(blob), blob, matrix.blob))
                    conn.commit()
                finally:
                    conn.close()
                with self.assertRaises(ValueError):
                    Pool(path)


if __name__ == '__main__':
    unittest.main()
