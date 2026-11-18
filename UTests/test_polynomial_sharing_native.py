"""Native scalar ladders share exact prefixes across Matrix owners and SQLite sessions."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import json
import os
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from contextlib import closing
from d0 import Pool
from d0_binary import matrix_unpack,tree_pack,tree_unpack
from test_d0_sqlite import Native,database
from test_small_power import binary_power,rows
from test_polynomial_sharing import example


class NativeSmallSharing(unittest.TestCase):
    def test_distinct_owners_and_versions_share_longest_valid_tail(self):
        v1=((1,1,0,0),(1,0,0,0),(0,0,0,0),(0,0,1,1))
        v2=[[0]*7 for _ in range(7)]
        for j in (0,2):v2[j][j]=v2[j][j+1]=v2[j+1][j]=1
        v2[5][5]=v2[6][6]=1
        v2[5][4]=1
        for cohort in ((example(7),example(8,17)),(v1,tuple(map(tuple,v2)))):
            with TemporaryDirectory(dir=ROOT/'build')as folder:
                path=Path(folder)/'shared.sqlite3'
                with Native()as native:
                    handles=[native.matrix(a)for a in cohort]
                    for i,(a,t)in enumerate(zip(cohort,(4096,8192))):
                        result=native.request(f'power {handles[i]} {t}')['matrix']
                        self.assertEqual(tuple(map(tuple,result)),binary_power(a,t))
                    native.request('save '+json.dumps(path.as_posix()))
                pool=Pool(path)
                plans=tuple(pool._small_powers.values())
                self.assertEqual(len(plans),2)
                self.assertIs(plans[0].ladder,plans[1].ladder)
                self.assertEqual(len(plans[0].ladder),14)
                with closing(sqlite3.connect(path))as db:
                    objects=dict(db.execute('SELECT id,data FROM d0_objects WHERE kind=1'))
                    records=[(objects[owner],tree_unpack(payload))for owner,payload in db.execute('SELECT owner,value FROM d0_entries WHERE slot=141')]
                long=[(blob,wire)for blob,wire in records if len(wire[3])>1]
                self.assertEqual(len(long),1)
                self.assertEqual(long[0][0],min(blob for blob,_ in records))
                self.assertEqual(sorted(len(wire[3])for _,wire in records),[1,14])
                with Native()as native:
                    native.request('load '+json.dumps(path.as_posix()))
                    for a in cohort:
                        handle=native.matrix(a)
                        result=native.request(f'power {handle} 8193')['matrix']
                        self.assertEqual(tuple(map(tuple,result)),binary_power(a,8193))

    def test_existing_full_prefixes_and_both_load_orders(self):
        for reverse in (False,True):
            with TemporaryDirectory(dir=ROOT/'build')as folder:
                path=Path(folder)/'old-full.sqlite3'
                pool=Pool()
                cohort=(example(7),example(8,17))
                for a,t in zip(cohort,(4096,16384)):
                    pool._matrix(a).power(t)
                pool.save(path)
                # Reorder SQL object IDs indirectly through opposite construction.
                if reverse:
                    path=Path(folder)/'reversed.sqlite3'
                    other=Pool()
                    for a,t in zip(reversed(cohort),(16384,4096)):
                        other._matrix(a).power(t)
                    other.save(path)
                with Native()as native:
                    native.request('load '+json.dumps(path.as_posix()))
                    for a in cohort:
                        handle=native.matrix(a)
                        out=native.request(f'power {handle} 16385')['matrix']
                        self.assertEqual(tuple(map(tuple,out)),binary_power(a,16385))
                    native.request('save '+json.dumps(path.as_posix()))
                restored=Pool(path);plans=tuple(restored._small_powers.values())
                self.assertEqual(len(plans),2)
                self.assertIs(plans[0].ladder,plans[1].ladder)
                self.assertEqual(len(plans[0].ladder),15)

    def test_corrupt_late_tail_rejected_before_atomic_commit(self):
        with TemporaryDirectory(dir=ROOT/'build')as folder:
            path=Path(folder)/'good.sqlite3';bad=Path(folder)/'bad.sqlite3'
            pool=Pool()
            for a,t in ((example(7),4096),(example(8,17),16384)):
                pool._matrix(a).power(t)
            pool.save(path)
            import shutil
            shutil.copy2(path,bad)
            with database(bad)as db:
                owner,payload=db.execute('SELECT owner,value FROM d0_entries WHERE slot=141 ORDER BY owner DESC LIMIT 1').fetchone()
                wire=tree_unpack(payload);last=wire[3][-1]
                corrupt=wire[:3]+(wire[3][:-1]+((last[0]+1,)+last[1:],),)
                db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=141',(tree_pack(corrupt),owner))
            with Native()as native:
                result=native.request('load '+json.dumps(bad.as_posix()),allow_error=True)
                self.assertIn('error',result)
                self.assertEqual(native.request('stats')['matrices'],0)
                native.request('load '+json.dumps(path.as_posix()))

    def test_validated_prefix_and_uncertified_tail_are_both_checked(self):
        import shutil
        with TemporaryDirectory(dir=ROOT/'build')as folder:
            source=Path(folder)/'source.sqlite3';pool=Pool()
            for a,t in ((example(7),4096),(example(8,17),16384)):
                pool._matrix(a).power(t)
            pool.save(source)
            with database(source)as db:
                originals=[(owner,tree_unpack(payload))for owner,payload in db.execute(
                    'SELECT owner,value FROM d0_entries WHERE slot=141 ORDER BY owner')]
            self.assertEqual(len(originals),2)
            ladder=max((wire[3]for _,wire in originals),key=len)
            self.assertEqual(len(ladder),15)
            for reverse in (False,True):
                good=Path(folder)/f'good-{reverse}.sqlite3';shutil.copy2(source,good)
                tables=(ladder,ladder[:13])if reverse else(ladder[:13],ladder)
                with database(good)as db:
                    for(owner,wire),table in zip(originals,tables):
                        db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=141',
                                   (tree_pack(wire[:3]+(table,)),owner))
                for position in ((5,)if reverse else(5,14)):
                    bad=Path(folder)/f'bad-{reverse}-{position}.sqlite3';shutil.copy2(good,bad)
                    owner,wire=originals[1];table=list(tables[1]);row=table[position]
                    table[position]=(row[0]+1,)+row[1:]
                    with database(bad)as db:
                        db.execute('UPDATE d0_entries SET value=? WHERE owner=? AND slot=141',
                                   (tree_pack(wire[:3]+(tuple(table),)),owner))
                    with self.subTest(reverse=reverse,position=position),Native()as native:
                        result=native.request('load '+json.dumps(bad.as_posix()),allow_error=True)
                        self.assertIn('error',result)
                        self.assertEqual(native.request('stats')['matrices'],0)
                        native.request('load '+json.dumps(good.as_posix()))


if __name__=='__main__':
    sys.set_int_max_str_digits(0)
    unittest.main()
