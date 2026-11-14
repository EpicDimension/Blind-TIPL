"""Pinned A/B of shared terminal routes: retained graph and hot navigation."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
from random import Random
import statistics
import sys
from time import perf_counter_ns


HERE = Path(__file__).resolve().parent


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


def retained(root):
    seen, pending, total = set(), [root], 0
    while pending:
        value = pending.pop()
        if id(value) in seen or callable(value):
            continue
        seen.add(id(value))
        total += sys.getsizeof(value)
        if isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (tuple, list)):
            pending.extend(value)
        else:
            for slot in getattr(type(value), '__slots__', ()):
                if hasattr(value, slot):
                    pending.append(getattr(value, slot))
    return total


def run(pair, queries_count, rounds):
    rng = Random(202610220232)
    horizon = (1 << 4096)+31337
    records = []
    for n, join, terminal in ((4096, 0, False), (4096, 1537, False),
                              (4096, 4095, True), (128, 41, False)):
        edges = tuple(range(1, n))+(join,)
        event = ('pc', 3, 17)
        transition = lambda mask: (edges[mask], event if terminal and mask == n-1 else None)
        graphs = [implementation.EpochGraph(transition, max_nodes=n, buffer_limit=3)
                  for implementation in pair]
        first = [graph.run(0, horizon) for graph in graphs]
        assert first[0] == first[1]
        assert graphs[0].export() == graphs[1].export()
        queries = tuple((rng.randrange(n), rng.randrange(2*n) if i % 3 else horizon+i)
                        for i in range(queries_count))
        expected = sum(graphs[0].run(*q)[0] for q in queries)
        assert all(graphs[0].run(*q) == graphs[1].run(*q) for q in queries)
        samples = [[], []]
        for round_id in range(rounds):
            for which in (round_id % 2, 1-round_id % 2):
                start = perf_counter_ns()
                checksum = 0
                for mask, count in queries:
                    result = graphs[which].run(mask, count)
                    assert result[2] == 0
                    checksum += result[0]
                samples[which].append((perf_counter_ns()-start)/len(queries))
                assert checksum == expected
        memory = [retained(graph) for graph in graphs]
        records.append(dict(nodes=n, join=join, terminal=terminal, retained_bytes=memory,
                            memory_ratio=memory[1]/memory[0],
                            median_ns=[statistics.median(sample) for sample in samples],
                            samples_ns=samples))
    return dict(format='shared-terminal-route-A-B-v1', status='PASS',
                created_utc=datetime.now(timezone.utc).isoformat(), records=records,
                caveat='Unique reachable Python graph size, not process RSS. Identical '
                'edges, route snapshots, query inputs and zero new hot transition calls. '
                'Admission cost is intentionally unchanged in this comparison.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', type=Path,
                        default=HERE/'build/implementation_l0_20261021/frozen_initial/l0_orbits.py')
    parser.add_argument('--output', type=Path,
                        default=HERE/'build/implementation_l0_20261021/python_routes_compact_v1.json')
    parser.add_argument('--queries', type=int, default=200000)
    parser.add_argument('--rounds', type=int, default=9)
    args = parser.parse_args()
    current = HERE/'l0_orbits.py'
    output = args.output.resolve()
    if not output.is_relative_to(HERE) or output.exists():
        raise ValueError('choose a new output inside the repository')
    pair = [module(args.baseline, '_orbit_baseline'), module(current, '_orbit_current')]
    if min(args.queries, args.rounds) < 1:
        raise ValueError('positive query and round counts required')
    report = run(pair, args.queries, args.rounds)
    report['source_sha256'] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                               for path in (args.baseline, current)}
    output.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
