"""Interleave two Store implementations in one process to remove IPC noise."""
from contextlib import closing
from datetime import datetime, timezone
import gc
import hashlib
import importlib.util
import json
from pathlib import Path
from random import Random
import sqlite3
import statistics
import sys
import time

import l0_words
from l0_generic import _retained_size

HERE = Path(__file__).resolve().parent
OUT = HERE/'build/implementation_l0_20261021'


def main():
    path = OUT/'python_global_intern_before/l0_words.py'
    spec = importlib.util.spec_from_file_location('intern_before', path)
    old = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = old
    spec.loader.exec_module(old)
    modules = (old, l0_words)
    corpus = HERE/'build/study_remaining_20261021/remaining_topology.sqlite3'
    rng = Random(202610220041)
    with closing(sqlite3.connect(corpus.as_uri()+'?mode=ro', uri=True)) as sql:
        upper = sql.execute('SELECT MAX(id) FROM components').fetchone()[0]
        identifiers = sorted(rng.sample(range(1, upper+1), 500))
        records = sql.execute('SELECT id,width,program_json FROM components WHERE id IN ('+
                             ','.join('?' for _ in identifiers)+') ORDER BY id', identifiers).fetchall()
    inputs = []
    for identifier, width, text in records:
        rows = tuple(tuple(map(tuple, row)) for row in json.loads(text))
        values = tuple(rng.randrange(10) for _ in range(width))
        inputs.append((rows, width, values))
    ledgers, samples, cold = [], [], []
    for module in modules:
        ledger = module.Ledger()
        stores = [(module.Store(rows, width, ledger=ledger), values) for rows, width, values in inputs]
        start = time.perf_counter_ns()
        for store, values in stores:
            for mask in (0, 1, 2, 3, None):
                x = values if mask is None else tuple(v if (i+mask) % 4 else 0 for i, v in enumerate(values))
                leaf = store.lookup(x)
                if leaf is not None:
                    store.clocks_for(leaf)
        cold.append(time.perf_counter_ns()-start)
        ledgers.append(ledger)
        samples.append(stores)
    assert (ledgers[0].nodes, ledgers[0].bytes)==(ledgers[1].nodes, ledgers[1].bytes)
    timings = [[], []]
    try:
        gc.disable()
        for iteration in range(11):
            for arm in ((0, 1) if iteration % 2 else (1, 0)):
                start = time.perf_counter_ns()
                for _ in range(300):
                    for store, values in samples[arm]:
                        store.lookup(values)
                timings[arm].append((time.perf_counter_ns()-start)/(300*len(inputs)))
    finally:
        gc.enable()
    report = dict(status='PASS', utc=datetime.now(timezone.utc).isoformat(),
                  old_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                  new_sha256=hashlib.sha256((HERE/'l0_words.py').read_bytes()).hexdigest(),
                  retained_bytes=[_retained_size((l, s)) for l, s in zip(ledgers, samples)],
                  cook_proofs_ns=cold, samples_ns=timings,
                  hot_median_ns=[statistics.median(x) for x in timings],
                  notes='Identical programs, masks, budgets and admitted facts; already populated lookups; alternating same-process arms; GC disabled only during timed batches.')
    out = OUT/'python_global_intern_paired_v1.json'
    if out.exists():
        raise FileExistsError(out)
    out.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
