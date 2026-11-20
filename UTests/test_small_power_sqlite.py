"""Compact 4..6 power plans survive mixed-language, transactional sessions."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_binary import tree_pack, tree_unpack
from d0_small_power import _INTEGER_BITS, numeric_budget
from test_d0 import matrix_tuple
from test_d0_sqlite import BUILD, Native, database, snapshot
from test_small_power import binary_power


class SmallPowerSQLiteTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=BUILD)
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/'powers.sqlite3'

    @staticmethod
    def matrix(n):
        return tuple(tuple(int(i == j)+int(j == (i+1) % n)
                           for j in range(n)) for i in range(n))

    def test_python_native_python_preserves_and_extends_plan(self):
        expected = {}
        pool = Pool()
        for n in (4, 5, 6):
            matrix = self.matrix(n)
            expected[n] = binary_power(matrix, 1025)
            self.assertEqual(matrix_tuple(pool.from_matrix(matrix).power(1025)), expected[n])
        pool.save(self.path)
        with Native() as native:
            native.request('load '+str(self.path))
            for n in (4, 5, 6):
                handle = native.matrix(self.matrix(n))
                actual = native.request(f'power {handle} 2051')['matrix']
                self.assertEqual(matrix_tuple(actual), binary_power(self.matrix(n), 2051))
            native.request('save '+str(self.path))
        recovered = Pool(self.path)
        self.assertEqual(len(recovered._small_powers), 3)
        with patch('d0_small_power.Plan.__init__', side_effect=AssertionError('recooking')):
            for n in (4, 5, 6):
                self.assertEqual(matrix_tuple(recovered.from_matrix(self.matrix(n)).power(2049)),
                                 binary_power(self.matrix(n), 2049))

    def test_concurrent_sessions_merge_different_ladder_lengths(self):
        short, long = Pool(), Pool()
        short.from_matrix(self.matrix(4)).power(1025)
        long.from_matrix(self.matrix(4)).power(4097)
        long.save(self.path)
        with numeric_budget(8):
            short.save(self.path)
            self.assertEqual(_INTEGER_BITS.get(), 8)
        recovered = Pool(self.path)
        self.assertEqual(len(next(iter(recovered._small_powers.values())).ladder), 13)
        self.assertEqual(matrix_tuple(recovered.from_matrix(self.matrix(4)).power(4096)),
                         binary_power(self.matrix(4), 4096))

    def test_native_first_session_and_stale_short_session_merge(self):
        with Native() as native:
            handle = native.matrix(self.matrix(5))
            actual = native.request(f'power {handle} 1025')['matrix']
            self.assertEqual(matrix_tuple(actual), binary_power(self.matrix(5), 1025))
            native.request('save '+str(self.path))
            other = Pool(self.path)
            other.from_matrix(self.matrix(5)).power(8193)
            other.save(self.path)
            native.request('save '+str(self.path))
        recovered = Pool(self.path)
        self.assertEqual(len(next(iter(recovered._small_powers.values())).ladder), 14)
        with patch('d0_small_power.Plan.__init__', side_effect=AssertionError('recooking')):
            self.assertEqual(matrix_tuple(recovered.from_matrix(self.matrix(5)).power(8192)),
                             binary_power(self.matrix(5), 8192))

    def test_enormous_periodic_exponents_do_not_store_a_binary_matrix_ladder(self):
        matrix = tuple(tuple(int(j == ((i-1) % 3 if i < 3 else i))
                             for j in range(4)) for i in range(4))
        exponent = (1 << 300)+1
        pool = Pool()
        pool.from_matrix(matrix).power(exponent)
        pool.save(self.path)
        with Native() as native:
            native.request('load '+str(self.path))
            handle = native.matrix(matrix)
            actual = native.request(f'power {handle} {(1 << 129)+1}')['matrix']
            self.assertEqual(matrix_tuple(actual), binary_power(matrix, 0))
            native.request('save '+str(self.path))
        recovered = Pool(self.path)
        self.assertEqual(matrix_tuple(recovered.from_matrix(matrix).power((1 << 333)+1)),
                         binary_power(matrix, 0))

    def test_corrupt_plan_load_is_atomic_in_both_languages(self):
        pool = Pool()
        pool.from_matrix(self.matrix(4)).power(1025)
        pool.save(self.path)
        with database(self.path) as sql:
            owner, payload = sql.execute('SELECT owner,value FROM d0_entries WHERE slot=141').fetchone()
        original = tree_unpack(payload)
        variants = [original[:1]+((original[1][0]+1,)+original[1][1:],)+original[2:],
                    original[:2]+((original[2][1],)+original[2][1:],)+original[3:],
                    original[:3]+(original[3][:-1]+((0, 0, 0, 0),),)]
        for corrupt in variants:
            with self.subTest(corrupt=corrupt):
                with database(self.path) as sql:
                    sql.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=141',
                                (tree_pack(corrupt), owner))
                target = Pool()
                with self.assertRaises(ValueError):
                    target.load(self.path)
                self.assertEqual(target.stats()['matrices'], 0)
                with Native() as native:
                    before = native.request('stats')
                    self.assertIn('error', native.request('load '+str(self.path), allow_error=True))
                    self.assertEqual(native.request('stats'), before)
        with database(self.path) as sql:
            sql.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=141', (payload, owner))

    def test_corrupt_long_database_suffix_cannot_replace_valid_short_ram(self):
        long = Pool()
        long.from_matrix(self.matrix(4)).power(4097)
        long.save(self.path)
        short = Pool()
        short.from_matrix(self.matrix(4)).power(1025)
        with database(self.path) as sql:
            owner, payload = sql.execute('SELECT owner,value FROM d0_entries WHERE slot=141').fetchone()
            data = tree_unpack(payload)
            corrupt = data[:3]+(data[3][:-1]+((0, 0, 0, 0),),)
            sql.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=141',
                        (tree_pack(corrupt), owner))
        before = snapshot(self.path)
        with numeric_budget(8):
            with self.assertRaisesRegex(ValueError, 'square identity'):
                short.save(self.path)
            self.assertEqual(_INTEGER_BITS.get(), 8)
        self.assertEqual(snapshot(self.path), before)
        with Native() as native:
            handle = native.matrix(self.matrix(4))
            native.request(f'power {handle} 1025')
            self.assertIn('error', native.request('save '+str(self.path), allow_error=True))
            self.assertEqual(snapshot(self.path), before)
            self.assertEqual(matrix_tuple(native.request(f'power {handle} 1026')['matrix']),
                             binary_power(self.matrix(4), 1026))


if __name__ == '__main__':
    unittest.main()
