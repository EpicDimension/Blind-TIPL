"""Closed 2x2 powers against the immediately preceding production kernels."""
from datetime import datetime,timezone
import hashlib
import inspect
import json
from pathlib import Path
import statistics
import textwrap
from time import perf_counter,perf_counter_ns
from unittest.mock import patch
import d0
from d0 import Pool
from benchmark_small_power_sweep import PRIMES,checksum
from benchmark_small_power_wide import live_size

HERE=Path(__file__).resolve().parent
new_power,new_apply=d0._Matrix.power,d0._Matrix.apply
power_source=textwrap.dedent(inspect.getsource(new_power))
if '    return self._power_cold(steps)\n' in power_source:
    cold_source=textwrap.dedent(inspect.getsource(d0._Matrix._power_cold))
    power_source=power_source.replace('    return self._power_cold(steps)\n',cold_source.split('\n',1)[1])
    # Both arithmetic arms use the same inlined dispatch; this benchmark does
    # not attribute the separate closure-allocation optimization to power2.
    current={}
    exec(compile(power_source,'inlined_current_power2','exec'),d0.__dict__,current)
    new_power=current['power']
a=power_source.index('    elif (self.size == 2 and self.small[0] == self.small[3]')
b=power_source.index('    elif self.size == 3:',a)
power_source=power_source[:a]+power_source[b:]
apply_source=textwrap.dedent(inspect.getsource(new_apply))
a=apply_source.index('        elif a == d and (not b or not c):')
b=apply_source.index('        else:',a)
apply_source=apply_source[:a]+apply_source[b:]
old={}
exec(compile(power_source,'power2_previous','exec'),d0.__dict__,old)
exec(compile(apply_source,'apply2_previous','exec'),d0.__dict__,old)


def cases():
    for root in (1,2,3,257):
        for weight in (1,17,1<<257):
            for transpose in (0,1):
                matrix=((root,weight),(0,root))if not transpose else((root,0),(weight,root))
                for T in(64,4096,65536):
                    yield dict(name=f'Jordan/c{root}/w{weight.bit_length()}/s{transpose}/t{T}',n=2,T=T,coefficient_bits=max(root.bit_length(),weight.bit_length()),matrix=matrix)
    for b,c in((1,1),(2,3),(257,1<<64)):
        for T in(64,4096,65536):
            yield dict(name=f'swap/b{b}/c{c}/t{T}',n=2,T=T,coefficient_bits=max(b.bit_length(),c.bit_length()),matrix=((0,b),(c,0)))
    for bits in(129,513):
        T=(1<<(bits-1))+31337
        for matrix in(((1,17),(0,1)),((0,1),(1,0))):
            yield dict(name=f'unit/{matrix[0][0]}/horizonbits{bits}',n=2,T=T,coefficient_bits=5,matrix=matrix)
    for matrix in(((2,3),(1,4)),((3,7),(5,11))):
        for T in(64,4096):
            yield dict(name=f'generic/{matrix}/t{T}',n=2,T=T,coefficient_bits=4,matrix=matrix)


def measure(case,current):
    with patch.object(d0._Matrix,'power',new_power if current else old['power']),patch.object(d0._Matrix,'apply',new_apply if current else old['apply']):
        start=perf_counter_ns();pool=Pool();program=pool.from_matrix(case['matrix']);cooked=perf_counter_ns()
        owner=program.kernel;answer=owner.power(case['T']);powered=perf_counter_ns()
        digests=[]
        for prime in PRIMES:
            value=0
            for row in answer.array:
                for scalar in row:value=(value*257+int(scalar)%prime)%prime
            digests.append(value)
        values=(11,17);program.apply(values,case['T'])
        begin=perf_counter_ns();program.apply(values,case['T']);single=max(1,perf_counter_ns()-begin)
        repetitions=min(1024,max(1,1_000_000//single));begin=perf_counter_ns()
        for _ in range(repetitions):program.apply(values,case['T'])
        hot=(perf_counter_ns()-begin)/repetitions
        return dict(cook_ns=cooked-start,power_ns=powered-cooked,hot_apply_ns=hot,retained_bytes=live_size(pool,answer),digest=digests,squares=len(owner.squares),coefficient_squares=len(owner.coefficient_squares))


def main():
    out=HERE/'build/implementation_l0_20261021/python_small_power2_ab_v1.json'
    if out.exists():raise FileExistsError(out)
    records=[];start=perf_counter()
    for at,case in enumerate(cases()):
        expected=[checksum(case['matrix'],case['T'],p)for p in PRIMES];samples=[[],[]]
        for turn in range(3):
            for arm in((0,1)if(at+turn)&1 else(1,0)):
                got=measure(case,bool(arm));assert got['digest']==expected,(case['name'],arm)
                samples[arm].append(got)
        record=dict(**{k:v for k,v in case.items()if k!='matrix'},samples=samples)
        for key in('cook_ns','power_ns','hot_apply_ns','retained_bytes'):
            a,b=(statistics.median(v[key]for v in group)for group in samples)
            record[key]=dict(before=a,current=b,ratio=b/a)
        records.append(record)
    report=dict(status='PASS',utc=datetime.now(timezone.utc).isoformat(),seconds=perf_counter()-start,
                old_power_sha=hashlib.sha256(power_source.encode()).hexdigest(),old_apply_sha=hashlib.sha256(apply_source.encode()).hexdigest(),records=records,
                note='Same production Matrix/Pool metadata and encoders, replacing only Jordan/swap new branches.3alternated paired rounds. Exact results under3independent modular primes; separate full integer/unitT65537bit/SQLite tests.')
    out.write_text(json.dumps(report,indent=2));print('PASS',len(records),report['seconds'])


if __name__=='__main__':main()
