"""A/B compact closed D0 nodes without changing any serialized field."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from random import Random
import statistics
from time import perf_counter_ns

from benchmark_l0_orbits import module, retained


HERE = Path(__file__).resolve().parent


class Counters:
    __slots__ = ('_stats',)

    def __init__(self):
        self._stats = Counter()


def main():
    baseline = HERE/'build/implementation_l0_20261021/frozen_initial/d0.py'
    current = HERE/'d0.py'
    implementations = (module(baseline, '_support_baseline'), module(current, '_support_current'))
    rng = Random(202610220241)
    width = 12
    patterns = (
        ('identity', tuple(1 << i for i in range(width))),
        ('shift', tuple(1 << min(i+1, width-1) for i in range(width))),
        ('permutation', tuple(1 << ((i+1) % width) for i in range(width))),
        ('dense', tuple(rng.randrange(1 << width) for _ in range(width))))
    horizon = (1 << 4096)+31337
    results = []
    for label, columns in patterns:
        supports = [implementation.Support(Counters(), columns, 0) for implementation in implementations]
        for support in supports:
            for mask in range(1 << width):
                support._populate(mask)
        def state(support):
            return tuple((mask, node.successor, node.distance, node.cycle.states, node.phase)
                         for mask, node in sorted(support.nodes.items()))
        assert state(supports[0]) == state(supports[1])
        memory = [retained(support) for support in supports]
        queries = tuple((rng.randrange(1 << width), rng.randrange(25) if i % 2 else horizon+i)
                        for i in range(100000))
        expected = sum(supports[0].trajectory(mask).mask_after(count) for mask, count in queries)
        samples = [[], []]
        for round_id in range(9):
            for which in (round_id % 2, 1-round_id % 2):
                start = perf_counter_ns()
                checksum = sum(supports[which].trajectory(mask).mask_after(count) for mask, count in queries)
                samples[which].append((perf_counter_ns()-start)/len(queries))
                assert checksum == expected
        results.append(dict(pattern=label, width=width, nodes=len(supports[0].nodes),
                            cycle_nodes=sum(not node.distance for node in supports[0].nodes.values()),
                            retained_bytes=memory, retained_ratio=memory[1]/memory[0],
                            median_ns=[statistics.median(s) for s in samples], samples_ns=samples))
    report = dict(format='D0-closed-node-A-B-v1', status='PASS',
                  created_utc=datetime.now(timezone.utc).isoformat(), results=results,
                  source_sha256={str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                                 for path in (baseline, current)},
                  caveat='Same Boolean support, all masks, route records, varied hot queries '
                  'and huge horizon. Unique retained Python graph, not process RSS. '
                  'Serialization is unchanged; loaded nodes use the same compact layout.')
    output = HERE/'build/implementation_l0_20261021/python_d0_closed_nodes_v1.json'
    if output.exists():
        raise FileExistsError(output)
    output.write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
