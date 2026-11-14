"""Independent literal observations plus Python/native certificate parity."""
import collections
import json
from pathlib import Path
import random
import subprocess
import time

from d0 import Pool
from finite_returns import Plan, recognition

ROOT=Path(__file__).resolve().parent
OUT=ROOT/'build'/'plan_finite_returns'


def literal(rows,values):
    out=list(values)
    for sources,guards,targets in rows:
        amount=min((out[v] for v in sources),default=0) if all(out[v]>0 for v in guards) else 0
        for v in sources:out[v]-=amount
        for v in targets:out[v]+=amount
    return tuple(out)


def main():
    rng=random.Random(775018)
    OUT.mkdir(exist_ok=True)
    fixtures=json.loads((ROOT/'build'/'finite_returns_cpp_fixtures.json').read_text())
    lines=[];snapshots=[];counts=collections.Counter();queries=0;literal_steps=0

    def tree_text(value):
        if value is None:return 'N '
        if isinstance(value,int):return f'I {value} '
        return f'T {len(value)} '+''.join(map(tree_text,value))

    def add(rows,n,inputs,horizons,expected=None):
        nonlocal queries,literal_steps
        rows=tuple(tuple(tuple(role) for role in row) for row in rows)
        proof=recognition(rows,n)
        kind=0 if proof is None else proof.kind
        snapshots.append(tree_text(None if proof is None else proof.snapshot()))
        counts[kind]+=1
        lines.append(f'{n} {len(rows)} {kind} {len(inputs) if proof else 0}')
        lines.extend(' '.join(str(x) for role in row for x in (len(role),*role)) for row in rows)
        if proof is None:return
        pool=Pool()
        class Word:pass
        word=Word();word.program=rows;word.width=n;word.pool=pool
        plan=Plan(word,proof)
        for z,(x,T) in enumerate(zip(inputs,horizons)):
            values=plan._apply(x,T)
            zeros=tuple(plan._first_zero(x,i) for i in range(n))
            if expected:
                assert tuple(expected[z][0])==values
                assert tuple(expected[z][1])==zeros
            if T<300:
                state=tuple(x);first=[0 if not v else None for v in state]
                for k in range(1,T+1):
                    state=literal(rows,state);literal_steps+=1
                    for i,v in enumerate(state):
                        if not v and first[i] is None:first[i]=k
                assert state==values,(rows,x,T,state,values)
                assert all(a==b for a,b in zip(first,zeros) if b is not None and b<=T)
                assert all(b==a for a,b in zip(first,zeros) if a is not None)
            lines.extend((' '.join(map(str,x)),str(T),' '.join(map(str,values)),
                          ' '.join('-' if t is None else str(t) for t in zeros)))
            queries+=1

    begin=time.perf_counter()
    for f in fixtures:add(f['rows'],f['width'],f['inputs'],f['horizons'],f['expected'])
    # This clock lasts 2**2048 passes while an unrelated observer grows
    # exponentially. A termination query must never materialize that growth.
    rows=(((6,),(),(0,1)),((7,),(),(2,3)),((8,),(),(10,11)),
          ((10,),(),(4,5)),((11,),(),(4,5)),((2,3),(),(7,9)),
          ((9,),(),(0,12)),((0,1),(),(6,12)),((4,5),(),(8,12)))
    huge=(0,(1<<2048)+117,1,1,(1<<4096)+1,(1<<4096)+1)+(0,)*7
    add(rows,13,[huge],[0])
    # Comparable kernels with two ages in the same bank exercise the FIR
    # scalar clock through the public Plan, rather than its isolated helper.
    n=6
    rows=[((0,1),(),(2,3)),((2,),(),(4,5))]
    def chain(source,target,age):
        nonlocal n
        stages=[source]+list(range(n,n+age-1));n+=age-1
        rows.extend(((stages[j],),(),(target if j==age-1 else stages[j+1],))
                    for j in range(age-1,-1,-1))
    chain(4,0,4);chain(5,0,5);chain(3,1,5)
    assert recognition(rows,n).kind==1
    add(rows,n,[(3,(1<<2048)+117)+(1,)*(n-2)],[257])
    # Random syntax includes guarded ordinary cycles, competing consumers,
    # shared banks, readonly/mutable conditions, and rejected programs.
    for _ in range(12000):
        n=rng.randrange(3,13);m=rng.randrange(1,12);rows=[]
        for pc in range(m):
            role_sizes=[rng.choice((1,1,1,2)),rng.choice((0,0,0,1,2)),rng.randrange(3)]
            while sum(role_sizes)>n:
                role=1 if role_sizes[1] else 2
                role_sizes[role]-=1
            variables=rng.sample(range(n),sum(role_sizes));start=0;row=[]
            for count in role_sizes:row.append(tuple(sorted(variables[start:start+count])));start+=count
            rows.append(tuple(row))
        add(rows,n,[tuple(rng.randrange(8) for _ in range(n))],[rng.randrange(80)])
    path=OUT/'crosscheck.txt';path.write_text('\n'.join(lines)+'\n')
    (OUT/'crosscheck_specs.txt').write_text('\n'.join(snapshots)+'\n')
    native=ROOT/'build'/'plan_prefix_activity'/'test_finite_returns_native.exe'
    result=subprocess.run([str(native),str(path)],text=True,capture_output=True,check=True)
    report=dict(counts=counts,queries=queries,literal_steps=literal_steps,seconds=time.perf_counter()-begin,native=result.stdout.strip())
    (OUT/'crosscheck.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
