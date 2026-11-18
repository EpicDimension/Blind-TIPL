"""Cross-language deterministic wide annihilators and SQLite continuation."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from random import Random
from unittest.mock import patch

from d0 import Pool
from d0_binary import matrix_unpack, tree_unpack
from d0_small_power import Plan
from test_d0 import matrix_tuple
from test_d0_sqlite import BUILD, Native
from test_small_power import binary_power, rows


def cases():
    rng=Random(20261022151)
    for n in (7,8,12,16):
        dense=tuple(tuple(1+rng.randrange(2)for _ in range(n))for _ in range(n))
        yield 'full',dense,4096
        a=[[0]*n for _ in range(n)]
        for offset in range(0,n-1,2):
            a[offset][offset]=a[offset][offset+1]=a[offset+1][offset]=1
        if n&1:a[-1][-1]=1
        yield 'short',tuple(map(tuple,a)),4096
        order=list(range(n));rng.shuffle(order)
        a=[[3*int(i==j)for j in range(n)]for i in range(n)]
        for j in range(n-1):a[order[j+1]][order[j]]=j+2
        yield 'dag',tuple(map(tuple,a)),4096
        state=[{i:1}for i in range(n)]
        for stage in range(7):
            sink=3+stage%(n-3)
            for source,targets in ((0,(1,2)),(1,(0,sink)),(2,(0,))):
                amount,state[source]=state[source],{}
                for target in targets:
                    for j,c in amount.items():state[target][j]=state[target].get(j,0)+c
        yield 'rank',tuple(tuple(row.get(j,0)for j in range(n))for row in state),4096


def records(path):
    with closing(sqlite3.connect(path))as connection:
        matrices={key:matrix_unpack(data)for key,kind,data in connection.execute('SELECT id,kind,data FROM d0_objects')if kind==1}
        result={}
        for owner,payload in connection.execute('SELECT owner,value FROM d0_entries WHERE slot=141'):
            version,modulus,basis,ladder=tree_unpack(payload)
            result[matrices[owner]]=(version,modulus,tuple(matrices[key]for key in basis),ladder)
        return result


class WidePowerSQLiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.digits=sys.get_int_max_str_digits()if hasattr(sys,'get_int_max_str_digits')else None
        if cls.digits is not None:sys.set_int_max_str_digits(0)

    @classmethod
    def tearDownClass(cls):
        if cls.digits is not None:sys.set_int_max_str_digits(cls.digits)

    def test_independent_cooking_selects_identical_records(self):
        with tempfile.TemporaryDirectory(dir=BUILD)as folder:
            python_path,native_path=Path(folder)/'python.sqlite3',Path(folder)/'native.sqlite3'
            pool=Pool()
            with Native()as native:
                for kind,a,T in cases():
                    with self.subTest(kind=kind,width=len(a)):
                        owner=pool.from_matrix(a)
                        expected=binary_power(a,T)
                        self.assertEqual(matrix_tuple(owner.power(T)),expected)
                        handle=native.matrix(a)
                        self.assertEqual(matrix_tuple(native.request(f'power {handle} {T}')['matrix']),expected)
                native.request('save '+str(native_path))
            pool.save(python_path)
            python_records,native_records=records(python_path),records(native_path)
            self.assertTrue(set(python_records)==set(native_records),'wide matrix owners differ')
            for kind,a,T in cases():
                with self.subTest(kind=kind,width=len(a)):
                    self.assertTrue(python_records[a]==native_records[a],
                                    f'{kind}/n{len(a)} polynomial/base/ladder differ')
            self.assertEqual(len(python_records),16)

    def test_cross_language_reload_merge_and_no_python_recooking(self):
        selected=list(cases())[:8]
        with tempfile.TemporaryDirectory(dir=BUILD)as folder:
            path=Path(folder)/'mixed.sqlite3'
            pool=Pool()
            for kind,a,T in selected:pool.from_matrix(a).power(T)
            pool.save(path)
            before=records(path)
            with Native()as native:
                native.request('load '+str(path))
                for kind,a,T in selected:
                    handle=native.matrix(a)
                    expected=binary_power(a,T+1)
                    self.assertEqual(matrix_tuple(native.request(f'power {handle} {T+1}')['matrix']),expected)
                native.request('save '+str(path))
            with patch('d0_small_power._wide_basis',side_effect=AssertionError('recooked')):
                loaded=Pool(path)
                for kind,a,T in selected:
                    self.assertEqual(matrix_tuple(loaded.from_matrix(a).power(T+2)),binary_power(a,T+2))
                loaded.save(path)
                again=Pool(path)
                self.assertEqual(set(records(path)),set(before))
                for kind,a,T in selected:
                    self.assertEqual(matrix_tuple(again.from_matrix(a).power(T+2)),binary_power(a,T+2))

    def test_scalar_empty_ladder_import(self):
        with tempfile.TemporaryDirectory(dir=BUILD)as folder:
            path=Path(folder)/'scalar.sqlite3'
            pool=Pool()
            for n,root in ((7,0),(8,1),(12,3),(16,257)):
                a=tuple(tuple(root*int(i==j)for j in range(n))for i in range(n))
                owner=pool._matrix(a)
                pool._small_powers=getattr(pool,'_small_powers',{})
                pool._small_powers[owner.identity]=Plan(owner)
            pool.save(path)
            expected=records(path)
            with Native()as native:
                native.request('load '+str(path))
                native.request('save '+str(path))
            self.assertEqual(records(path),expected)
            restored=Pool(path)
            self.assertEqual(len(restored._small_powers),4)

    def test_bit_caps_select_the_same_annihilator(self):
        # A huge observer coefficient changes arithmetic-search admission
        # without forcing an enormous spectral growth in the tested output.
        with tempfile.TemporaryDirectory(dir=BUILD)as folder:
            python_path,native_path=Path(folder)/'python.db',Path(folder)/'native.db'
            pool=Pool()
            with Native()as native:
                for bits in (4095,8191,8192,8193,16383,16384,16385,32769):
                    n=7
                    a=[[int(i==j)for j in range(n)]for i in range(n)]
                    a[0][1]=a[1][0]=1
                    a[1][1]=0
                    a[2][0]=(1<<(bits-1))+17
                    a=tuple(map(tuple,a))
                    expected=binary_power(a,1024)
                    self.assertEqual(matrix_tuple(pool.from_matrix(a).power(1024)),expected)
                    handle=native.matrix(a)
                    self.assertEqual(matrix_tuple(native.request(f'power {handle} 1024')['matrix']),expected)
                native.request('save '+str(native_path))
            pool.save(python_path)
            left,right=records(python_path),records(native_path)
            self.assertTrue(set(left)==set(right),'bit-cap matrix owners differ')
            for a in left:
                self.assertTrue(left[a]==right[a],f'cap recipe differs at {max(map(max,a)).bit_length()}bits')


if __name__=='__main__':unittest.main()
