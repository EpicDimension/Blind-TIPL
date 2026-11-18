"""Scalar polynomial tables are shared; owner bases and failed loads stay intact."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from d0_small_power import Plan,restore,share
from d0_binary import tree_unpack
from test_d0_sqlite import BUILD
from test_small_power import rows


def example(width,weight=1):
    sources=2*((width-1)//2)
    matrix=[[0]*width for _ in range(width)]
    for j in range(0,sources,2):matrix[j][j]=matrix[j][j+1]=matrix[j+1][j]=1
    for i in range(sources,width):
        matrix[i][i]=1
        matrix[i][0]=weight
    return tuple(map(tuple,matrix))


class PolynomialSharingTests(unittest.TestCase):
    def test_distinct_bases_share_one_mutable_ladder(self):
        pool=Pool();a=pool._matrix(example(7));b=pool._matrix(example(8,17))
        a.power(4096);b.power(8192)
        left,right=pool._small_powers[a.identity],pool._small_powers[b.identity]
        self.assertIsNot(left.basis,right.basis)
        self.assertIs(left.modulus,right.modulus)
        self.assertIs(left.ladder,right.ladder)
        before=len(left.ladder);right.coefficients(1<<16)
        self.assertGreater(len(left.ladder),before)
        self.assertEqual(len(pool._small_polynomials),1)

    def test_manual_plans_are_not_retained_by_a_hidden_index(self):
        pool=Pool();plan=Plan(pool._matrix(example(7)))
        self.assertFalse(hasattr(pool,'_small_polynomials'))
        with self.assertRaises(ValueError):share(plan)
        self.assertFalse(hasattr(pool,'_small_polynomials'))

    def test_invalid_late_tail_does_not_extend_either_owner(self):
        pool=Pool();a=pool._matrix(example(7));b=pool._matrix(example(8,17))
        a.power(4096);b.power(4096)
        plans=pool._small_powers;left,right=plans[a.identity],plans[b.identity]
        original_ladder=left.ladder;before=tuple(original_ladder);index=dict(pool._small_polynomials)
        source=Pool();owner=source._matrix(example(8,17));owner.power(1<<16)
        incoming=source._small_powers[owner.identity]
        snapshot=incoming.snapshot(lambda m:m.identity)
        decoded={m.identity:pool._matrix(rows(m))for m in incoming.basis}
        bad_last=(snapshot[3][-1][0]+1,)+snapshot[3][-1][1:]
        corrupt=snapshot[:3]+(snapshot[3][:-1]+(bad_last,),)
        with self.assertRaises(ValueError):restore(b,decoded.__getitem__,corrupt)
        self.assertIs(left.ladder,original_ladder)
        self.assertIs(right.ladder,original_ladder)
        self.assertEqual(tuple(original_ladder),before)
        self.assertEqual(pool._small_polynomials,index)
        self.assertIs(plans[a.identity],left)
        self.assertIs(plans[b.identity],right)
        valid=restore(b,decoded.__getitem__,snapshot)
        plans[b.identity]=valid
        share(valid)
        self.assertIs(valid.ladder,original_ladder)
        self.assertEqual(tuple(left.ladder),snapshot[3])

    def test_verified_prefix_is_compared_without_reproving_its_squares(self):
        pool=Pool();a=pool._matrix(example(7));b=pool._matrix(example(8,17))
        a.power(8192);b.power(8192)
        before={k:tuple(p.ladder)for k,p in pool._small_powers.items()}
        source=Pool();owner=source._matrix(example(8,17));owner.power(8192)
        incoming=source._small_powers[owner.identity]
        snapshot=incoming.snapshot(lambda m:m.identity)
        decoded={m.identity:pool._matrix(rows(m))for m in incoming.basis}
        wrong=snapshot[3][3]
        corrupt=snapshot[:3]+(snapshot[3][:3]+((wrong[0]+1,)+wrong[1:],)+snapshot[3][4:],)
        with patch('d0_small_power.product_mod',side_effect=AssertionError('duplicate scalar proof')):
            recovered=restore(b,decoded.__getitem__,snapshot)
            self.assertEqual(tuple(recovered.ladder),snapshot[3])
            with self.assertRaises(ValueError):restore(b,decoded.__getitem__,corrupt)
        self.assertEqual({k:tuple(p.ladder)for k,p in pool._small_powers.items()},before)

    def test_sqlite_both_orders_unites_longer_validated_prefix(self):
        for reverse in(False,True):
            with TemporaryDirectory(dir=BUILD)as folder:
                path=Path(folder)/'shared.sqlite3'
                first,second=Pool(),Pool()
                first._matrix(example(7)).power(4096)
                second._matrix(example(8,17)).power(1<<16)
                for pool in((second,first)if reverse else(first,second)):pool.save(path)
                with patch('d0_small_power._wide_basis',side_effect=AssertionError('recooked')):
                    loaded=Pool(path)
                    a,b=loaded._matrix(example(7)),loaded._matrix(example(8,17))
                    left,right=loaded._small_powers[a.identity],loaded._small_powers[b.identity]
                    self.assertIs(left.ladder,right.ladder)
                    self.assertEqual(len(left.ladder),17)
                    a.power((1<<16)+1);b.power((1<<16)+1)
                    loaded.save(path)
                    recovered=Pool(path)
                    plans=tuple(recovered._small_powers.values())
                    self.assertIs(plans[0].ladder,plans[1].ladder)

    def test_shared_polynomial_across_v1_v2_owner_widths(self):
        a=((1,1,0,0),(1,0,0,0),(0,0,0,0),(0,0,0,1))
        b=[[0]*7 for _ in range(7)]
        for j in(0,2):b[j][j]=b[j][j+1]=b[j+1][j]=1
        b[5][5]=b[6][6]=1
        pool=Pool();left,right=pool._matrix(a),pool._matrix(tuple(map(tuple,b)))
        left.power(1024);right.power(4096)
        p,q=pool._small_powers[left.identity],pool._small_powers[right.identity]
        self.assertEqual(p.modulus,q.modulus)
        self.assertIs(p.ladder,q.ladder)
        self.assertEqual((p.snapshot(lambda _:0)[0],q.snapshot(lambda _:0)[0]),(1,2))

    def test_fresh_sqlite_keeps_one_full_table_without_mutating_manual_snapshots(self):
        for reverse in(False,True):
            with TemporaryDirectory(dir=BUILD)as folder:
                path=Path(folder)/'representative.sqlite3';pool=Pool()
                matrices=(example(7),example(8,17))
                for a in(reversed(matrices)if reverse else matrices):pool._matrix(a).power(8192)
                plans=tuple(pool._small_powers.values())
                full=tuple(plans[0].ladder)
                pool.save(path)
                with closing(sqlite3.connect(path))as db:
                    records={blob:tree_unpack(value)for blob,value in db.execute(
                        'SELECT o.data,e.value FROM d0_entries e JOIN d0_objects o ON o.id=e.owner WHERE e.slot=141')}
                canonical=min(records)
                for blob,record in records.items():
                    self.assertEqual(record[3],full if blob==canonical else full[:1])
                for plan in plans:
                    self.assertEqual(plan.snapshot(lambda m:m.identity)[3],full)
                loaded=Pool(path)
                restored=tuple(loaded._small_powers.values())
                self.assertIs(restored[0].ladder,restored[1].ladder)
                self.assertEqual(tuple(restored[0].ladder),full)


if __name__=='__main__':unittest.main()
