"""Cold/hot/retention audit for shared original-PC leaves and clock proofs."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from random import Random
import sqlite3
import statistics
import sys
import time

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--sources', type=Path, default=HERE)
    parser.add_argument('--count', type=int, default=500)
    parser.add_argument('--budget', type=int, default=8 << 20)
    parser.add_argument('--hot-repetitions', type=int, default=100)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    if not out.is_relative_to(HERE) or out.exists():
        raise ValueError('new output must remain in the repository')
    source = args.sources.resolve()
    sys.path.insert(0, str(source))
    from l0_generic import _retained_size, one_pass
    from l0_words import Ledger, Store
    from l0_clocks import matvec
    corpus = HERE/'build/study_remaining_20261021/remaining_topology.sqlite3'
    rng = Random(202610220041)
    with closing(sqlite3.connect(corpus.as_uri()+'?mode=ro', uri=True)) as sql:
        upper = sql.execute('SELECT MAX(id) FROM components').fetchone()[0]
        identifiers = sorted(rng.sample(range(1, upper+1), args.count))
        records = sql.execute('SELECT id,width,program_json FROM components WHERE id IN ('+
                             ','.join('?' for _ in identifiers)+') ORDER BY id', identifiers).fetchall()
    ledger, stores, samples = Ledger(bytes=args.budget), [], []
    before = time.perf_counter_ns()
    for identifier, width, text in records:
        rows = tuple(tuple(map(tuple, row)) for row in json.loads(text))
        store = Store(rows, width, ledger=ledger)
        stores.append(store)
        values = tuple(rng.randrange(10) for _ in range(width))
        samples.append((store, values))
    cooked = time.perf_counter_ns()
    base = _retained_size((ledger, stores, samples))
    for store, values in samples:
        for mask in (0, 1, 2, 3):
            x = tuple(v if (i+mask) % 4 else 0 for i, v in enumerate(values))
            leaf = store.lookup(x)
            if leaf is not None:
                actual = list(x)
                one_pass(store.program, actual)
                assert matvec(leaf.matrix, x) == tuple(actual)
                store.clocks_for(leaf)
    warmed = time.perf_counter_ns()
    retained = _retained_size((ledger, stores, samples))
    hot = []
    for _ in range(9):
        start = time.perf_counter_ns()
        for repeat in range(args.hot_repetitions):
            for store, values in samples:
                store.lookup(values)
        hot.append((time.perf_counter_ns()-start)/(args.hot_repetitions*len(samples)))
    state = ledger.snapshot()
    load = Ledger(nodes=ledger.max_nodes, bytes=ledger.max_bytes)
    start = time.perf_counter_ns()
    load.restore_snapshot(state)
    load_ns = time.perf_counter_ns()-start
    assert load.snapshot() == state
    report = dict(status='PASS', created_utc=datetime.now(timezone.utc).isoformat(),
                  sources=str(source), sha256=hashlib.sha256((source/'l0_words.py').read_bytes()).hexdigest(),
                  corpus_sha256=hashlib.sha256(corpus.read_bytes()).hexdigest(), component_ids=identifiers,
                  count=args.count, budget=args.budget, nodes=ledger.nodes, bytes=ledger.bytes,
                  proofs=len(ledger.proofs), leaves=sum(len(s.leaves) for s in stores),
                  cook_ns=cooked-before, warm_ns=warmed-cooked, base_bytes=base,
                  retained_bytes=retained, optional_bytes=retained-base,
                  hot_lookup_median_ns=statistics.median(hot), hot_samples_ns=hot,
                  restored_proof_graph_bytes=_retained_size(load), load_proofs_ns=load_ns,
                  caveat='Unique reachable Python object sizes; excludes allocator overhead, code and RSS. '
                         'No Flat plans; same original-PC leaves and normalized proof admission budgets.')
    out.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps({k: v for k, v in report.items() if k not in ('component_ids', 'hot_samples_ns')}), flush=True)


if __name__ == '__main__':
    main()
