"""Wide exact-power A/B: old selector versus short polynomial plans."""
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from random import Random
import statistics
import sys
import time
from unittest.mock import patch
import numpy as np

import d0
from d0 import Pool
from benchmark_small_power_sweep import checksum,PRIMES

HERE=Path(__file__).resolve().parent


def cases():
    rng=Random(20261022161)
    for n in (7,8,12,16):
        for bits in (1,64):
            scale=1 if bits==1 else(1<<63)+17
            shapes={
                'dense':tuple(tuple(scale+rng.randrange(2)for _ in range(n))for _ in range(n)),
                'sparse_cycle':tuple(tuple(scale if i==j else int(j==(i+1)%n)for j in range(n))for i in range(n)),
                'upper':tuple(tuple(scale if i==j else int(j>=i+1)for j in range(n))for i in range(n)),
            }
            for name,block in (('Fibonacci',((1,1),(1,0))),('projection',((1,1),(1,1)))):
                a=[[0]*n for _ in range(n)]
                for offset in range(0,n-1,2):
                    for i in range(2):
                        for j in range(2):a[offset+i][offset+j]=scale*block[i][j]
                if n&1:a[-1][-1]=scale
                shapes[name]=tuple(map(tuple,a))
            state=[{i:1}for i in range(n)]
            for stage in range(1 if bits==1 else 63):
                sink=3+stage%(n-3)
                for source,targets in ((0,(1,2)),(1,(0,sink)),(2,(0,))):
                    amount,state[source]=state[source],{}
                    for target in targets:
                        for j,c in amount.items():state[target][j]=state[target].get(j,0)+c
            shapes['real_transfer']=tuple(tuple(row.get(j,0)for j in range(n))for row in state)
            for name,a in shapes.items():
                for T in (1024,4096,16384):
                    # Sparse families use a sound Boolean support upper bound,
                    # with conservative row-sum bit growth for occupied cells.
                    occupied=n*n if name in ('dense','sparse_cycle','upper')else 4*n
                    bound=occupied*(40+(max(sum(row)for row in a).bit_length()*T+8)//8)
                    if bound>8<<20:continue
                    yield dict(name=f'{name}/n{n}/b{bits}/t{T}',shape=name,n=n,coefficient_bits=bits,T=T,matrix=a)


def old_selected(owner,T):
    return 4<=owner.size<=6 and T>=64 and(T>=1024 or owner.maximum.bit_length()>8)


def live_size(*roots):
    todo=list(roots);seen=set();total=0
    while todo:
        value=todo.pop()
        if id(value)in seen or callable(value):continue
        seen.add(id(value));total+=sys.getsizeof(value)
        if isinstance(value,dict):todo.extend(value.keys());todo.extend(value.values())
        elif isinstance(value,(tuple,list,set,frozenset)):todo.extend(value)
        elif isinstance(value,np.ndarray):
            if value.dtype==object:todo.extend(value.flat)
            if value.base is not None:todo.append(value.base)
        elif isinstance(value,memoryview):todo.append(value.obj)
        else:
            if hasattr(value,'__dict__'):todo.append(vars(value))
            slots=getattr(type(value),'__slots__',())
            if isinstance(slots,str):slots=(slots,)
            todo.extend(getattr(value,k)for k in slots if hasattr(value,k))
    return total


def measure(case,wide):
    with nullcontext()if wide else patch('d0._small_power_selected',old_selected):
        start=time.perf_counter_ns();pool=Pool();program=pool.from_matrix(case['matrix']);cooked=time.perf_counter_ns()
        owner=program.kernel;answer=owner.power(case['T']);powered=time.perf_counter_ns()
        digest=[]
        for prime in PRIMES:
            value=0
            for row in answer.array:
                for scalar in row:value=(value*257+int(scalar)%prime)%prime
            digest.append(value)
        values=tuple(range(1,len(case['matrix'])+1));program.apply(values,case['T'])
        begin=time.perf_counter_ns();program.apply(values,case['T']);single=max(1,time.perf_counter_ns()-begin)
        repetitions=min(256,max(1,1_000_000//single))
        begin=time.perf_counter_ns()
        for _ in range(repetitions):program.apply(values,case['T'])
        hot=(time.perf_counter_ns()-begin)/repetitions
        plan=getattr(pool,'_small_powers',{}).get(owner.identity)
        return dict(cook_ns=cooked-start,power_ns=powered-cooked,hot_apply_ns=hot,
                    products=pool.stats()['matrix_products']if hasattr(pool,'stats')else pool._stats['matrix_products'],
                    retained_bytes=live_size(pool,answer),degree=len(plan.modulus)if plan else None,digest=digest)


def main():
    out=HERE/'build/implementation_l0_20261021/python_ch_wide_ab_v1.json'
    if out.exists():raise FileExistsError(out)
    records=[];start=time.perf_counter()
    source_hashes={name:hashlib.sha256((HERE/name).read_bytes()).hexdigest()for name in ('d0.py','d0_small_power.py',Path(__file__).name)}
    for index,case in enumerate(cases()):
        expected=[checksum(case['matrix'],case['T'],p)for p in PRIMES]
        samples=[[],[]]
        for turn in range(3):
            for arm in((0,1)if(index+turn)&1 else(1,0)):
                got=measure(case,bool(arm));assert got['digest']==expected,(case['name'],arm)
                samples[arm].append(got)
        record=dict(**{k:v for k,v in case.items()if k!='matrix'},samples=samples)
        for key in ('cook_ns','power_ns','hot_apply_ns','retained_bytes'):
            values=[statistics.median(sample[key]for sample in group)for group in samples]
            record[key]=dict(before=values[0],current=values[1],ratio=values[1]/values[0])
        records.append(record)
        if not(index+1)%20:
            print(index+1,round(time.perf_counter()-start,2),'seconds',flush=True)
            out.write_text(json.dumps(dict(status='RUNNING',records=records),indent=2))
    report=dict(status='PASS',utc=datetime.now(timezone.utc).isoformat(),seconds=time.perf_counter()-start,
                source_hashes=source_hashes,records=records,
                baseline='Same production source and all optimizations except new width7..16 selector disabled; legacy4..6 unchanged.',
                oracle='Independent binary matrix powers modulo three primes; full exact tests run separately.',
                memory='Unique retained Python/NumPy graph includes owner buffers and all shared Matrix/Plan knowledge; excludes allocator arenas and query temporaries. Paired alternating arms;3rounds.')
    out.write_text(json.dumps(report,indent=2));print('PASS',len(records),report['seconds'])


if __name__=='__main__':main()
