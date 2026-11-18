"""Mixed-input L0 benchmarks: cook, first query, hot path and retained cache.

The literal baseline is an independent full-pass interpreter.  Measured query
orders are interleaved and all engines consume the same varying inputs.  A
local observed jump never becomes a global acceleration coverage claim.
"""
from native_test_paths import ensure_test_paths
ensure_test_paths()
import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
import gc
import hashlib
import json
from pathlib import Path
import random
import statistics
import sys
from time import perf_counter_ns
import tracemalloc

from test_l0_total_regression import Case, cases, generic_plan, literal, plan_counters

HERE = Path(__file__).resolve().parent
OUT = HERE / "build/implementation_l0_20261021/validation"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def summary(values):
    if not values:
        return None
    ordered = sorted(values)
    return dict(median=statistics.median(ordered), minimum=ordered[0],
                p90=ordered[min(len(ordered)-1, len(ordered)*9//10)],
                maximum=ordered[-1], samples=len(ordered))


def stats(plan):
    return plan_counters(plan)


def measured(function, iterations):
    start = perf_counter_ns()
    result = None
    for index in range(iterations):
        result = function(index)
    return (perf_counter_ns()-start)/iterations, result


def inputs(case):
    # Scaling changes min magnitudes while preserving many faces. Perturbation
    # changes order too: a cache of numerical answers must not win this test.
    result = [case.values]
    for factor in (2, 3, 5):
        result.append(tuple(factor*x for x in case.values))
    result.append(tuple((x+1 if i % 2 else x) for i, x in enumerate(case.values)))
    return tuple(result)


def checksum(values):
    return sum((i+1)*(v % 1_000_000_007) for i, v in enumerate(values))


def legacy(case):
    """Canonicalize only for the legacy PID API; keep generic/oracle raw."""
    from d0 import Pool
    from pid import Limits, encode
    limits = Limits(max_depth=0)
    number, names = encode(case.rows, limits=limits)
    pool = Pool()
    plan = pool.analyze(number, limits=limits)
    if not plan.complete:
        return None
    mapping = tuple(v for v, local in sorted(names.items(), key=lambda x: x[1]))
    def run(values, horizon, stop=None):
        local = tuple(values[v] for v in mapping)
        stop_local = None if stop is None else names.get(stop)
        if stop is not None and stop_local is None:
            actual = 0 if values[stop] == 0 else horizon
            answer = plan.apply(local, actual)
        else:
            result = plan.evaluate(local, horizon, stop_variable=stop_local)
            actual, answer = result.steps, result.values
        output = list(values)
        for i, v in enumerate(mapping):
            output[v] = answer[i]
        return tuple(output), actual
    return pool, plan, run


def verify(case, run):
    for values in inputs(case):
        want = literal(case.rows, values, case.horizon, case.stop)
        actual, step = run(values, case.horizon, case.stop)
        if tuple(actual) != want.values or step != want.steps:
            raise AssertionError((case.name, values, case.horizon, case.stop,
                                  want, actual, step))


def one(case, rounds, repeats, rng):
    variants = inputs(case)
    fresh = []
    for _ in range(rounds):
        gc.collect()
        begin = perf_counter_ns()
        plan = generic_plan(case.rows, len(case.values))
        fresh.append(perf_counter_ns()-begin)
    cook = summary(fresh)
    gc.collect()
    tracemalloc.start()
    begin = perf_counter_ns()
    plan = generic_plan(case.rows, len(case.values))
    after_cook = tracemalloc.get_traced_memory()
    query_begin = perf_counter_ns()
    result = plan.run(case.values, case.horizon, case.stop)
    first_query_ns = perf_counter_ns()-query_begin
    first_ns = perf_counter_ns()-begin
    after_first = tracemalloc.get_traced_memory()
    for values in variants:
        plan.run(values, case.horizon, case.stop)
    after_warm = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    generic_run = lambda v, t, s: ((r := plan.run(v, t, s)).values, r.steps)
    literal_run = lambda v, t, s: ((r := literal(case.rows, v, t, s)).values, r.steps)
    old = legacy(case)
    engines = {"generic": generic_run, "literal": literal_run}
    if old is not None:
        engines["legacy"] = old[2]
    for run in engines.values():
        verify(case, run)
    counters_before = stats(plan)
    samples = {name: [] for name in engines}
    check = Counter()
    for round_index in range(rounds):
        order = list(engines)
        rng.shuffle(order)
        for name in order:
            run = engines[name]
            elapsed, answer = measured(
                lambda i: run(variants[(i+round_index) % len(variants)],
                              case.horizon, case.stop), repeats)
            samples[name].append(elapsed)
            check[name] += checksum(answer[0]) ^ answer[1]
    if len(set(check.values())) != 1:
        raise AssertionError((case.name, check))
    counters_after = stats(plan)
    wire = None
    if hasattr(plan, "export"):
        exported = plan.export()
        if isinstance(exported, bytes):
            wire = len(exported)
        else:
            wire = len(json.dumps(exported, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=True).encode("ascii"))
    reports = {name: summary(data) for name, data in samples.items()}
    denominator = reports.get("legacy", reports["literal"])["median"]
    return dict(name=case.name, rows=len(case.rows), width=len(case.values),
                horizon=case.horizon, stop=case.stop,
                input_max_bits=max((x.bit_length() for x in case.values), default=0),
                cook_ns=cook, first_cook_and_query_ns=first_ns,
                first_query_ns=first_query_ns,
                hot_query_ns=reports, generic_to_existing_or_literal=
                reports["generic"]["median"]/denominator,
                tracemalloc=dict(after_cook=after_cook, after_first=after_first,
                                 after_mixed_warm=after_warm),
                wire_bytes=wire, counters_before=counters_before,
                counters_after=counters_after,
                retained_proofs_during_hot=counters_after.get("proofs", 0)-
                                         counters_before.get("proofs", 0),
                same_checksum=dict(check))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--repeats", type=int, default=32)
    parser.add_argument("--output", type=Path, default=OUT / "benchmark_total.json")
    args = parser.parse_args(argv)
    args.output = args.output.resolve()
    args.output.relative_to(HERE)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(202610212134)
    selected = list(cases())
    # Both short work and a long horizon with immediate STOP must stay cheap.
    selected += [replace(c, name=c.name+"_T1", horizon=1)
                 for c in cases() if c.name in
                 ("two_delta_interaction", "guard_changes_later", "delta_then_refill")]
    reports = []
    for case in selected:
        reports.append(one(case, args.rounds, args.repeats, rng))
        print(json.dumps(dict(case=case.name,
                              ratio=reports[-1]["generic_to_existing_or_literal"])),
              flush=True)
    report = dict(format="L0-total-mixed-benchmark-v1", status="PASS",
                  created_utc=datetime.now(timezone.utc).isoformat(),
                  source_sha256={name: sha(HERE/name) for name in
                                 ("l0_generic.py", "components.py", "d0.py",
                                  "benchmark_l0_total.py") if (HERE/name).exists()},
                  cases=reports,
                  caveat="Explicit generic calls compared with the preserved legacy "
                  "complete path when available. Ratios are per query, not a global "
                  "speed guarantee. tracemalloc excludes native GMP allocations; "
                  "wire bytes and retained Python bytes are separate metrics.")
    args.output.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    main()
