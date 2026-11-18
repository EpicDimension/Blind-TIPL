"""Reproducible cross-language tests and cold/hot/scratch measurements."""
from native_test_paths import ensure_test_paths
ensure_test_paths()
from collections import Counter
import gc
import json
from pathlib import Path
import random
import statistics
import subprocess
import sys
from time import perf_counter, perf_counter_ns
import tracemalloc

from coexistence import cook
from d0 import Pool
from d0_activity import ActivityQueries, finite_pcs, event_graph
from pid import decode, Limits
from test_plan_prefix_activity import generated, route

HERE=Path(__file__).resolve().parent
OUT=HERE/'build/plan_prefix_activity'


def blowup(leaves=8,padding=0):
    roots=list(range(4));groups=[];rows=[];next_variable=4
    for root in roots:
        group=[root]
        while len(group)<leaves:
            following=[]
            for parent in group:
                children=(next_variable,next_variable+1);next_variable+=2
                rows.append(((parent,),(),children));following.extend(children)
            group=following
        groups.append(group)
    clear=tuple(((v,),(),()) for v in range(4,next_variable+padding))
    return clear+(((0,1),(2,3),()),)+tuple(rows)+tuple(((v,),(),(root,)) for root,group in zip(roots,groups) for v in group)


def dense_finite(program):
    # Independent explicit PC graph (quadratic worst-case), used only on small
    # random cases as a reference for the compact production certificate.
    graph=[set() for _ in program]
    for pc,row in enumerate(program):
        for target in row[2]:
            for distance in range(1,len(program)+1):
                q=(pc+distance)%len(program)
                if program[q][0][0]==target:
                    graph[pc].add(q)
                    if not program[q][1]:break
    incoming=[0]*len(program)
    for successors in graph:
        for q in successors:incoming[q]+=1
    queue=[pc for pc,c in enumerate(incoming) if not c]
    for pc in queue:
        for q in graph[pc]:
            incoming[q]-=1
            if not incoming[q]:queue.append(q)
    return tuple(sorted(queue))


def put_rows(file,program):
    for row in program:file.write(' '.join(str(x) for role in row for x in (len(role),*role))+'\n')


def main():
    if hasattr(sys,'set_int_max_str_digits'):sys.set_int_max_str_digits(0)
    OUT.mkdir(parents=True,exist_ok=True);rng=random.Random(202610215)
    population=HERE/'build/study_feedback_20261021/experiments/k_may_cook_fixtures.txt'
    real=[decode(int(line.split()[0]),limits=Limits(max_depth=0)) for line in population.read_text().splitlines()] if population.exists() else list(generated(rng,6,320))
    prefixes=list(real)+list(generated(rng,6,1000))
    for program in list(generated(rng,6,150)):
        prefixes.append(program+tuple(((v,),(),()) for v in range(6,76)))
        prefixes.append(tuple(tuple(tuple(1000000000+17*v for v in role) for role in row) for row in program))
    prefixes.extend((blowup(),blowup(padding=40)))
    activities=list(generated(rng,5,120,False))
    wide=tuple(row for v in range(0,130,2) for row in (((v,),(),(v+1,)),((v+1,),(),(v,))))
    activities.append(wide)
    event_cases=list(generated(rng,12,10000,False));started=perf_counter()
    for program in event_cases:assert finite_pcs(program)==dense_finite(program)
    event_validation_seconds=perf_counter()-started
    large=(((0,),(1,),()),)*100000
    tracemalloc.start();started=perf_counter();finite=finite_pcs(large);large_seconds=perf_counter()-started;_,large_peak=tracemalloc.get_traced_memory();tracemalloc.stop()
    assert len(finite)==len(large)
    event_cases.append(large)
    fixture=OUT/'fixtures.txt';activity_queries=0
    with fixture.open('w') as file:
        for program in prefixes:
            proof=cook(program);file.write(f'P {len(program)} {proof.steps} {proof.keep}\n');put_rows(file,program)
        for program in activities:
            variables=sorted({v for row in program for role in row for v in role});mapping={v:i for i,v in enumerate(variables)};n=len(mapping)
            program=tuple(tuple(tuple(mapping[v] for v in role) for role in row) for row in program)
            masks=list(range(1<<n)) if n<=5 else [0,sum(1<<v for v in range(0,n,2)),sum(1<<v for v in range(1,n,2)),(1<<n)-1]
            file.write(f'A {len(program)} {n} {len(masks)}\n');put_rows(file,program)
            for mask in masks:
                path,prefix,bits=route(program,mask,n);active=0
                for value in bits[prefix:]:active|=value
                answers=[]
                for v in range(n):
                    if any(active>>pc&1 and v in row[2] for pc,row in enumerate(program)):answers.extend((-1,-1))
                    else:
                        last=(0,-1)
                        for step,bits_at in enumerate(bits[:prefix],1):
                            for pc,row in enumerate(program):
                                if bits_at>>pc&1 and v in row[2]:last=step,pc
                        answers.extend(last)
                file.write(f'{mask} {active} '+' '.join(map(str,answers))+'\n');activity_queries+=n
        for program in event_cases:
            finite=finite_pcs(program);mask=sum(1<<pc for pc in finite)
            file.write(f'G {len(program)} {mask}\n');put_rows(file,program)
    cold=[]
    for _ in range(11):
        started=perf_counter_ns()
        for program in real:cook(program)
        cold.append((perf_counter_ns()-started)/len(real))
    program=(((0,),(2,),(1,)),((1,),(),(0,)))
    pool=Pool();prepared=pool._cook_rows(program,width=3);word=next(w for w in pool._words.values() if w.program==program);query=ActivityQueries(word)
    for mask in range(8):prepared.trajectory(mask)
    for mask in range(8):
        for v in range(3):query.last_supply(mask,v)
    scans=query.scanned_passes;hot=[]
    for _ in range(11):
        started=perf_counter_ns()
        for i in range(10000):query.last_supply((i>>2)&7,i%3)
        hot.append((perf_counter_ns()-started)/10000)
    assert query.scanned_passes==scans
    report=dict(status='PASS',python_prefix_programs=len(prefixes),activity_queries=activity_queries,
                event_PC_graph_comparisons=10000,event_validation_seconds=event_validation_seconds,
                large_conditional_consumers=100000,large_event_seconds_with_tracemalloc=large_seconds,large_event_peak_bytes=large_peak,
                python_real_cooking_median_ns=statistics.median(cold),python_activity_hot_median_ns=statistics.median(hot),hot_extra_pass_scans=0,
                fixture_bytes=fixture.stat().st_size)
    native=OUT/'test_plan_prefix_activity.exe'
    if native.exists():
        target=OUT/'native.json';subprocess.run([str(native),str(fixture),str(target)],check=True);report['native']=json.loads(target.read_text())
    (OUT/'report.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2))


if __name__=='__main__':main()
