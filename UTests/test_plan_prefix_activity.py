"""Independent numeric and support oracles for optional structural calendars."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from functools import reduce
from itertools import combinations
import json
from operator import or_
from pathlib import Path
import random
import subprocess
from tempfile import TemporaryDirectory
import unittest

import coexistence
from d0 import Pool
from d0_activity import ActivityQueries, finite_pcs
from native_test_paths import native_executable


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


def supply_from_route(program, prefix, activity, width):
    cycle = reduce(or_, activity[prefix:], 0)
    answers = [(0, -1)] * width
    for step, active in enumerate(activity[:prefix], 1):
        for pc, (_, _, targets) in enumerate(program):
            if active >> pc & 1:
                for v in targets:
                    answers[v] = step, pc
    for pc, (_, _, targets) in enumerate(program):
        if cycle >> pc & 1:
            for v in targets:
                answers[v] = None
    return cycle, answers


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

    def test_dense_word_keeps_the_canonical_certificate(self):
        rng = random.Random(241)
        for width in (8, 128, 129):
            for rows in generated(rng, 6, 32):
                rows = tuple(tuple(role[::-1] for role in row) for row in rows)
                rows += tuple(((v,), (), ()) for v in range(width))
                self.assertEqual(coexistence._recognize_word(rows, width),
                                 coexistence.recognize(rows))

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
                _,prefix,bits=route(program,mask,n)
                cycle,answers=supply_from_route(program,prefix,bits,n)
                all_infinite|=cycle
                self.assertEqual(query.cycle_activity(mask),cycle)
                for v,expected in enumerate(answers):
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


class NativePrefixActivity(unittest.TestCase):
    def test_standalone_headers(self):
        executable = native_executable(
            'test_plan_prefix_activity', legacy='plan_prefix_activity/test_plan_prefix_activity')
        if not executable.is_file():
            self.skipTest('compile test_plan_prefix_activity first')

        rng = random.Random(202610215)
        prefixes = list(generated(rng, 6, 28))
        prefixes.append(prefixes[0] + tuple(((v,), (), ()) for v in range(6, 76)))
        prefixes.append(tuple(tuple(tuple(1_000_000_000 + 17*v for v in role)
                                     for role in row) for row in prefixes[0]))
        activities = [*generated(rng, 5, 16, False),
                      (((0,), (2,), (1,)), ((1,), (), (0,)), ((3,), (), (4,)))]
        unguarded = tuple(tuple((source, (), targets) for source, _, targets in program)
                          for program in activities)

        lines = []

        def write_case(kind, program, *header):
            lines.append(' '.join(map(str, (kind, len(program), *header))))
            lines.extend(' '.join(str(v) for role in row for v in (len(role), *role))
                         for row in program)

        for program in prefixes:
            proof = coexistence.cook(program)
            write_case('P', program, proof.steps, proof.keep)
        width = 5
        masks = range(1 << width)
        for program in activities:
            write_case('A', program, width, len(masks))
            for mask in masks:
                _, prefix, activity = route(program, mask, width)
                cycle, answers = supply_from_route(program, prefix, activity, width)
                encoded = (v for answer in answers for v in (answer or (-1, -1)))
                lines.append(' '.join(map(str, (mask, cycle, *encoded))))
        for program in unguarded:
            # On unguarded D0, all-input finite activity is exactly the
            # complement of the instructions found on any support cycle.
            infinite = 0
            for mask in masks:
                _, prefix, activity = route(program, mask, width)
                infinite |= reduce(or_, activity[prefix:], 0)
            write_case('G', program, ((1 << len(program))-1) ^ infinite)
        # Guarded-only consumers with no producers cannot be recurrent.
        guarded = (((0,), (1,), ()),) * 128
        write_case('G', guarded, (1 << len(guarded))-1)

        build = executable.parent
        with TemporaryDirectory(dir=build, prefix='prefix-fixture-') as temp:
            fixture = Path(temp) / 'activity.txt'
            report_path = Path(temp) / 'report.json'
            fixture.write_text('\n'.join(lines)+'\n', encoding='ascii')
            result = subprocess.run([str(executable), str(fixture), str(report_path), '--check'],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            report = json.loads(report_path.read_text(encoding='ascii'))
        self.assertEqual(report['status'], 'PASS')
        self.assertEqual(report['prefix_programs'], len(prefixes))
        self.assertEqual(report['activity_programs'], len(activities))
        self.assertEqual(report['activity_queries'], len(activities)*len(masks)*width)
        self.assertEqual(report['snapshots'], len(activities))
        self.assertEqual(report['compact_event_programs'], len(unguarded)+1)
        self.assertEqual(report['max_event_nodes'], 2*len(guarded))
        self.assertEqual(report['generic_large_alphabets'], 1)


if __name__=='__main__':unittest.main()
