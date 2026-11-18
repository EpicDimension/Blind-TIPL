"""Native in-process timings and exact GMP/C++ retained payload across SQLite.

The instrumented Engine is an isolated source copy. Allocator headers, C/SQLite
mallocs and process working set are excluded from requested-payload figures.
"""
from native_test_paths import CODEPP, ensure_test_paths, project_file
ensure_test_paths()
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import tempfile

from benchmark_feedback_plan import fixtures, prepare
from test_finite_returns import monomial_word,multi_word
from test_d0_sqlite import Native

HERE=Path(__file__).resolve().parent
OUT=HERE/'build'/'plan_finite_returns_native'


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--skip-build',action='store_true')
    parser.add_argument('--memory-only',action='store_true')
    parser.add_argument('--repetitions',type=int,default=200)
    args=parser.parse_args()
    OUT.mkdir(exist_ok=True)
    source=OUT/'memory_source';source.mkdir(exist_ok=True)
    if not args.skip_build:
        names={'d0.cpp','pid.c','build.ps1','build_tools.ps1'}
        names.update(p.name for pattern in ('*.h','*.hpp','*.inc') for p in CODEPP.glob(pattern))
        for name in names:shutil.copyfile(project_file(name),source/name)
        shutil.copyfile(project_file('benchmark_finite_returns_memory.cpp'),source/'d0_main.cpp')
        subprocess.run(['pwsh','-NoProfile','-File',str(source/'build.ps1'),'-D0','-OutputName','returns-memory.exe'],check=True,cwd=HERE)
    examples=list(fixtures())
    for p,q in ((7,11),(17,19)):
        rows,n=monomial_word(p,q,1,2)
        examples.append((f'delay_{p}_{q}','return',rows,tuple((7*i+3)%17 for i in range(n)),257,0))
    rows,n=multi_word(6,4)
    examples.append(('private_comparable_6','return',rows,tuple((7*i+3)%17 for i in range(n)),257,1))
    cases=[]
    for name,family,rows,values,T,var in examples:
        number,program,values,labels=prepare(rows,values)
        cases.append(dict(name=name,family=family,pid=str(number),values=values,T=T,stop=labels[var],width=len(values),rows=len(program)))
    timings=[]
    for case in ([] if args.memory_only else cases):
        with Native() as native:
            binary=Path(native.process.args[0])
            binary_hash=hashlib.sha256(binary.read_bytes()).hexdigest()
            cold=[native.request(f"benchanalyze {case['pid']} 10")['ns_per_analyze'] for _ in range(5)]
            meta=native.request(f"analyze {case['pid']} 0 - - -")
            assert meta['complete'],case
            ident=meta['id'];v=f"{case['width']} "+' '.join(map(str,case['values']))
            probe=native.request(f"benchl0 {ident} {case['T']} 1 {v}")['ns_per_apply']
            apply_reps=min(args.repetitions,max(1,int(10_000_000/max(probe,1))))
            hot=[native.request(f"benchl0 {ident} {case['T']} {apply_reps} {v}")['ns_per_apply'] for _ in range(5)]
            probe=native.request(f"benchfirstzeroknown {ident} {case['stop']} 1 {v}")['ns_per_query']
            zero_reps=min(args.repetitions,max(1,int(10_000_000/max(probe,1))))
            zero=[native.request(f"benchfirstzeroknown {ident} {case['stop']} {zero_reps} {v}")['ns_per_query'] for _ in range(5)]
            timings.append(dict(name=case['name'],binary=str(binary),binary_sha256=binary_hash,cook_median_ns=statistics.median(cold),hot_median_ns=statistics.median(hot),first_zero_median_ns=statistics.median(zero),cook_samples_ns=cold,hot_samples_ns=hot,zero_samples_ns=zero,apply_repetitions=apply_reps,zero_repetitions=zero_reps))
            print('timed',case['name'],flush=True)
    if not args.memory_only:
      with Native() as native:
        # Non-rank-one direct matrix: inverse determinant is one and all three
        # rows are independent. This exercises the unchanged general backend.
        m=native.request('matrix 3 2 1 0 1 1 0 0 0 1')
        hot=[native.request(f"bench {m['id']} 257 {args.repetitions} 3 2 3 5")['ns_per_apply'] for _ in range(5)]
        timings.append(dict(name='control_nonrank_matrix',hot_median_ns=statistics.median(hot),hot_samples_ns=hot))
    commands=[]
    with tempfile.TemporaryDirectory(dir=OUT) as td:
        for case in cases:
            db=Path(td)/(case['name']+'.sqlite3')
            commands.append(f"{case['name']} {case['pid']} {case['T']} {case['stop']} {case['width']} "+' '.join(map(str,case['values']))+' '+str(db))
        result=subprocess.run([str(source/'build'/'returns-memory.exe')],input='\n'.join(commands)+'\n',text=True,capture_output=True,cwd=HERE)
        (OUT/'memory_stdout.txt').write_text(result.stdout)
        (OUT/'memory_stderr.txt').write_text(result.stderr)
        if result.returncode:raise RuntimeError(f'memory worker {result.returncode}: {result.stderr[-3000:]}')
        memory=[json.loads(line) for line in result.stdout.splitlines()]
    assert len(memory)==len(cases)
    assert all(item['engine_destroyed']['clean'] for item in memory)
    binary_hashes=tuple(sorted({t['binary_sha256'] for t in timings if 'binary_sha256' in t}))
    report=dict(status='PASS',created_utc=datetime.now(timezone.utc).isoformat(),binary_sha256=binary_hashes[0] if len(binary_hashes)==1 else None,binary_hashes=binary_hashes,
                source_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source.iterdir() if p.is_file()},
                cases=cases,timings=timings,memory=memory,
                memory_measurement='Requested live GMP bytes and C++ new/delete payload. C/SQLite malloc, allocator headers and process RSS excluded.',
                timing_measurement=('Uninstrumented native worker in-process commands. Warm cache, five independent timing batches; median retained. Transport excluded.' if timings else 'Not measured in this memory-only run.'))
    (OUT/('memory_compact.json' if args.memory_only else 'report.json')).write_text(json.dumps(report,indent=2)+'\n')
    byname={t['name']:t for t in timings}
    for m in memory:
        t=byname.get(m['name'])
        a=m['stats_warm']['matrices'];b=m['stats_after_save']['matrices'];c=m['stats_after_load']['matrices']
        extra=sum(m['save'][k]['live_after_result_release']-m['save'][k]['live_before'] for k in ('gmp','cpp_payload'))
        print(m['name'],'M warm/save/load',a,b,c,'save retained delta',extra,
              'cook/hot/zero ns '+str(tuple(round(t[k]) for k in ('cook_median_ns','hot_median_ns','first_zero_median_ns'))) if t else '',flush=True)


if __name__=='__main__':main()
