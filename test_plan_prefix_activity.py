"""Independent numeric and support oracles for optional structural calendars."""
from itertools import combinations, product
from pathlib import Path
import random
import unittest

import coexistence
from d0 import Pool
from d0_activity import ActivityQueries, event_graph, finite_pcs


def literal(program, values):
    values=list(values);active=0
    for pc,(source,guards,target) in enumerate(program):
        q=min(values[v] for v in source) if all(values[g] for g in guards) else 0
        if q:active|=1<<pc
        for v in source:values[v]-=q
        for v in target:values[v]+=q
    return tuple(values),active


def generated(rng,n,count,deltas=True):
    for _ in range(count):
        rows=[]
        for _ in range(rng.randrange(1,12)):
            roles=list(range(n));rng.shuffle(roles);s=rng.randrange(1,min(2 if deltas else 1,n)+1)
            g=rng.randrange(min(2,n-s)+1);a=rng.randrange(min(2,n-s-g)+1)
            rows.append((tuple(sorted(roles[:s])),tuple(sorted(roles[s:s+g])),tuple(sorted(roles[s+g:s+g+a]))))
        yield tuple(rows)


def route(program,mask,n):
    path=[];positions={};activity=[]
    while mask not in positions:
        positions[mask]=len(path);path.append(mask)
        values,bits=literal(program,tuple(int(mask>>v&1) for v in range(n)))
        activity.append(bits);mask=sum(1<<v for v,value in enumerate(values) if value)
    return path,positions[mask],activity


class PrefixTests(unittest.TestCase):
    def test_numeric_equivalence_and_restore(self):
        rng=random.Random(221)
        for program in generated(rng,5,300):
            recipe=coexistence.cook(program);tail=recipe.select(program)
            self.assertEqual(coexistence.restore(program,recipe.snapshot()),recipe)
            with self.assertRaises(ValueError):coexistence.restore(program,(1,recipe.steps+1,recipe.keep))
            for _ in range(10):
                values=tuple(rng.randrange(5) for _ in range(5))
                for _ in range(recipe.steps):values,_=literal(program,values)
                original,reduced=values,values
                for _ in range(8):
                    original,_=literal(program,original);reduced,_=literal(tail,reduced)
                    self.assertEqual(original,reduced,(program,recipe,values))

    def test_large_exact_spill_and_sparse_indices(self):
        rng=random.Random(222)
        for program in generated(rng,6,150):
            base=coexistence.cook(program)
            clears=tuple(((v,),(),()) for v in range(6,76))
            wide=coexistence.cook(program+clears)
            self.assertEqual(wide,coexistence.Prefix(max(base.steps,1),base.keep))
            sparse=tuple(tuple(tuple(1000000000+v*987 for v in role) for role in row) for row in program)
            self.assertEqual(coexistence.cook(sparse),base)
        self.assertEqual(coexistence.cook(()),coexistence.Prefix(0,0))
        self.assertIsNone(coexistence.recognize(()))
        for bad in ((((0,0),(),()),),(((0,),(0,),()),),(((),(),()),),(((True,),(),()),)):
            with self.assertRaises((TypeError,ValueError)):coexistence.cook(bad)

    def test_best_local_transfer_exhaustive_n4(self):
        # Every downward family over4 variables, independently specified by
        # maximal allowed supports, and every legal row.
        n=4;rows=[]
        for s in (1,2):
            for source in combinations(range(n),s):
                remain=set(range(n))-set(source)
                for g in range(min(2,len(remain))+1):
                    for guards in combinations(sorted(remain),g):
                        for a in range(min(2,len(remain)-g)+1):
                            for targets in combinations(sorted(remain-set(guards)),a):
                                rows.append(tuple(sum(1<<v for v in role) for role in (source,guards,targets)))
        domains=set()
        for family in range(1<<16):
            allowed=tuple(j for j in range(16) if family>>j&1)
            if 0 not in allowed or any(k not in allowed for j in allowed for k in range(16) if k&j==k):continue
            facts=coexistence._minimal(j for j in range(1,16) if j not in allowed)
            zeros=sum(f for f in facts if f.bit_count()==1);facts=tuple(f for f in facts if f.bit_count()>1)
            domains.add((zeros,facts))
        for zeros,facts in domains:
            may=lambda j:not zeros&j and not any(j&f==f for f in facts)
            for row in rows:
                following=coexistence._small_row((zeros,facts),row)
                source,guard,target=row;required=source|guard
                for j in range(16):
                    expected=(required&j!=required and may(j)) or (source&j!=source and may(required|(j&~target)))
                    actual=not following[0]&j and not any(j&f==f for f in following[1])
                    self.assertEqual(actual,expected,(zeros,facts,row,j))


class ActivityTests(unittest.TestCase):
    def test_exact_queries_and_persistence(self):
        rng=random.Random(223)
        for program in generated(rng,5,120,False):
            variables=sorted({v for row in program for role in row for v in role})
            mapping={v:i for i,v in enumerate(variables)};n=len(variables)
            program=tuple(tuple(tuple(mapping[v] for v in role) for role in row) for row in program)
            pool=Pool();prepared=pool._cook_rows(program,width=n)
            word=next(w for w in pool._words.values() if w.program==program)
            query=ActivityQueries(word);nodes=query.graph.nodes
            with self.assertRaises(LookupError):query.last_supply(1,0)
            self.assertFalse(nodes)
            all_infinite=0
            for mask in range(1<<n):
                prepared.trajectory(mask)
                path,prefix,bits=route(program,mask,n);cycle=0
                for value in bits[prefix:]:cycle|=value
                all_infinite|=cycle
                self.assertEqual(query.cycle_activity(mask),cycle)
                for v in range(n):
                    if any(cycle>>pc&1 and v in row[2] for pc,row in enumerate(program)):expected=None
                    else:
                        expected=(0,-1)
                        for t,active in enumerate(bits[:prefix],1):
                            for pc,row in enumerate(program):
                                if active>>pc&1 and v in row[2]:expected=t,pc
                    self.assertEqual(query.last_supply(mask,v),expected,(program,mask,v))
            finite=set(finite_pcs(program));actual={pc for pc in range(len(program)) if not all_infinite>>pc&1}
            self.assertLessEqual(finite,actual)
            if not any(row[1] for row in program):self.assertEqual(finite,actual)
            snapshot=query.snapshot();restored=ActivityQueries.restore(word,snapshot)
            self.assertEqual(restored.snapshot(),snapshot)
            self.assertTrue(all(query.graph.nodes[mask].distance>0 for mask,_ in query.supplies))
            before=len(nodes)
            for mask in range(1<<n):
                for v in range(n):query.last_supply(mask,v)
            self.assertEqual(len(nodes),before)

    def test_shared_matrix_is_not_shared_activity(self):
        pool=Pool();p1=(((0,),(),(1,)),((1,),(),(0,)));p2=(((1,),(),(0,)),)
        a=pool._cook_rows(p1,width=2);b=pool._cook_rows(p2,width=2)
        words={w.program:w for w in pool._words.values()};a.trajectory(1)
        q1,q2=ActivityQueries(words[p1]),ActivityQueries(words[p2])
        self.assertIs(a.kernel,b.kernel);self.assertIs(q1.graph,q2.graph)
        self.assertEqual(q1.cycle_activity(1),3);self.assertEqual(q2.cycle_activity(1),0)
        self.assertIsNone(q1.last_supply(1,0));self.assertEqual(q2.last_supply(1,0),(0,-1))
        saved=q1.snapshot()
        with self.assertRaises(ValueError):ActivityQueries.restore(words[p1],(1,((1,0),),saved[2]))


if __name__=='__main__':unittest.main()
