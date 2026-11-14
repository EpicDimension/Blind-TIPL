"""Paired native wide powers with independent residues and live allocation audit."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import time

from benchmark_small_power_sweep import Worker, checksum, PRIMES
from benchmark_small_power_wide import cases

HERE = Path(__file__).resolve().parent


class MemoryWorker:
    def __init__(self, path):
        self.path = path.resolve()
        self.sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.p = subprocess.Popen([str(self.path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, bufsize=1)

    def query(self, case):
        self.p.stdin.write(f"{case['n']} {case['T']} "+
                           ' '.join(str(v) for row in case['matrix'] for v in row)+'\n')
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            raise AssertionError(self.p.stderr.read())
        return json.loads(line)

    close = Worker.close


def main():
    path = HERE/'build/implementation_l0_20261021/native_ch_wide_ab_v1.json'
    if path.exists():
        raise FileExistsError(path)
    workers = [Worker(HERE/f'build/wide_power_{arm}_v1/benchmark_small_power_native.exe')
               for arm in ('before', 'current')]
    memory = [MemoryWorker(HERE/f'build/wide_power_ram_{arm}_v1/audit_matrix_power_native.exe')
              for arm in ('before', 'current')]
    records, start = [], time.perf_counter()
    try:
        for index, case in enumerate(cases()):
            expected = [checksum(case['matrix'], case['T'], p) for p in PRIMES]
            samples = [[], []]
            for turn in range(5):
                for arm in ((0, 1) if (index+turn) % 2 else (1, 0)):
                    value = workers[arm].query(case, 16)
                    assert value['digest'] == expected, (case['name'], arm)
                    samples[arm].append(value)
            allocation = [w.query(case) for w in memory]
            for got in allocation:
                assert got['digest'] == expected[0], (case['name'], got)
                assert got['hot_growth_bytes'] == 0, (case['name'], got)
            record = dict(**{k: v for k, v in case.items() if k != 'matrix'},
                          samples=samples, allocations=allocation)
            for key in ('cook_ns', 'power_ns', 'hot_apply_ns'):
                values = [statistics.median(s[key] for s in group) for group in samples]
                record[key] = dict(before=values[0], current=values[1], ratio=values[1]/values[0])
            for key in ('power_cached_bytes', 'warm_bytes', 'power_peak_upper_bytes'):
                values = [s[key] for s in allocation]
                record[key] = dict(before=values[0], current=values[1], ratio=values[1]/values[0])
            records.append(record)
            if not (index+1) % 20:
                path.write_text(json.dumps(dict(status='RUNNING', records=records), indent=2)+'\n')
                print(index+1, round(time.perf_counter()-start, 1), 'seconds', flush=True)
    finally:
        for worker in (*workers, *memory):
            worker.close()
    report = dict(status='PASS', utc=datetime.now(timezone.utc).isoformat(),
                  seconds=time.perf_counter()-start, records=records,
                  binaries=[dict(path=str(w.path), sha256=w.sha) for w in (*workers, *memory)],
                  baseline='Frozen identical sources except new width7..16 selector disabled.',
                  memory='Requested live C++ and GMP allocations, cache and return separated. '
                         'Peak is conservative sum of independent C++/GMP high-water marks; excludes CRT/RSS.',
                  oracle='Independent binary powers modulo three primes; exact integer/SQLite tests separate.')
    path.write_text(json.dumps(report, indent=2)+'\n')
    print('PASS', len(records), report['seconds'], flush=True)


if __name__ == '__main__':
    main()
