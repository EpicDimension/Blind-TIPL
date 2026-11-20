"""Cross-writer regression for the SQLite matrix coefficient slot."""
from pathlib import Path
import tempfile
import unittest

from UTests.test_d0_sqlite import (BUILD, Native, Pool, RANK_DIAGONAL, RANK_DIAGONAL_PID,
                                  coefficient_rows, database, matrix_blob, n, snapshot, u)
from d0_binary import vector


def save_native(native, path):
    native.request(f'save "{path.as_posix()}"')


class CrossWriterTests(unittest.TestCase):
    def test_independent_writers_merge_rank_diagonal_in_both_orders(self):
        pid, matrix = RANK_DIAGONAL_PID, RANK_DIAGONAL
        values, steps, expected = (1, 2, 3), 13, (0, 0, 24576)
        scalar = u(0)+vector((2**12,))
        for order in (("python", "gmp"), ("gmp", "python")):
            with self.subTest(order=order), tempfile.TemporaryDirectory(dir=BUILD) as tmp:
                path = Path(tmp)/"merge.sqlite"
                python = Pool()
                self.assertEqual(python.cook(pid).apply(values, steps), expected)
                with Native("--in-process") as native:
                    handle = native.request(f"cook {pid}")["id"]
                    self.assertEqual(native.apply(handle, values, steps), expected)
                    self.assertEqual(native.request(f"firstzero {handle} 7 0"), {"step": 1})
                    for writer in order:
                        if writer == "python":
                            python.save(path)
                        else:
                            save_native(native, path)
                self.assertEqual(coefficient_rows(path, matrix, steps), [(scalar,)])
                restored = Pool(path).cook(pid)
                self.assertEqual(restored.apply(values, steps), expected)
                self.assertEqual(restored.first_zero(7, 0), 1)
                with Native("--in-process") as native:
                    native.request(f'load "{path.as_posix()}"')
                    handle = native.request(f"cook {pid}")["id"]
                    before = native.request("stats")["power_misses"]
                    self.assertEqual(native.apply(handle, values, steps), expected)
                    self.assertEqual(native.request(f"firstzero {handle} 7 0"), {"step": 1})
                    self.assertEqual(native.request("stats")["power_misses"], before)

    def test_native_rank_diagonal_merges_partial_and_rejects_conflict_atomically(self):
        pid, matrix = RANK_DIAGONAL_PID, RANK_DIAGONAL
        values, steps = (1, 2, 3), 13
        with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
            path = Path(tmp)/"partial.sqlite"
            pool = Pool()
            pool.cook(pid).apply(values, steps)
            pool.save(path)
            sql = ('UPDATE d0_entries SET value=? WHERE slot=3 AND key=? '
                   'AND owner=(SELECT id FROM d0_objects WHERE kind=1 AND data=?)')
            conflict = u(1)+vector((0, None, 8193))
            with database(path) as db:
                db.execute(sql, (conflict, n(steps), matrix_blob(matrix)))
            original = snapshot(path)
            with Native("--in-process") as native:
                handle = native.request(f"cook {pid}")["id"]
                native.apply(handle, values, steps)
                with self.assertRaisesRegex(AssertionError, "conflicting.*coefficient"):
                    save_native(native, path)
                self.assertEqual(snapshot(path), original)
                self.assertEqual(coefficient_rows(path, matrix, steps), [(conflict,)])
                self.assertTrue(Pool(path).cook(pid).width)
                with database(path) as db:
                    db.execute(sql, (u(1)+vector((0, None, None)), n(steps), matrix_blob(matrix)))
                save_native(native, path)
            self.assertEqual(coefficient_rows(path, matrix, steps), [(u(0)+vector((2**12,)),)])

    def test_python_writer_checks_diagonal_polynomial_width_atomically(self):
        matrix, steps = RANK_DIAGONAL, 13
        with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
            path = Path(tmp)/"width.sqlite"
            pool = Pool()
            pool.cook(RANK_DIAGONAL_PID).apply((1, 2, 3), steps)
            pool.save(path)
            with database(path) as db:
                db.execute('UPDATE d0_entries SET value=? WHERE slot=3 AND key=? '
                           'AND owner=(SELECT id FROM d0_objects WHERE kind=1 AND data=?)',
                           (u(2)+vector((4096, 0)), n(steps), matrix_blob(matrix)))
            prior = snapshot(path)
            with self.assertRaisesRegex(ValueError, "diagonal coefficient recipe"):
                pool.save(path)
            self.assertEqual(snapshot(path), prior)

    def test_scalar_zero_is_valid_for_a_zero_matrix(self):
        matrix = ((0,),)
        with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
            path = Path(tmp)/"zero.sqlite"
            pool = Pool()
            pool._matrix(matrix)
            pool.save(path)
            with database(path) as db:
                self.assertEqual(db.execute(
                    'INSERT INTO d0_entries SELECT id,3,?,? FROM d0_objects WHERE kind=1 AND data=?',
                    (n(2), u(0)+vector((0,)), matrix_blob(matrix))).rowcount, 1)
            self.assertEqual(Pool(path)._matrix(matrix).coefficients[2], 0)
            with Native("--in-process") as native:
                native.request(f'load "{path.as_posix()}"')
                self.assertEqual(native.apply(native.matrix(matrix), (5,), 2), (0,))


if __name__ == "__main__":
    unittest.main()
