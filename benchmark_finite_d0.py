"""Paired finite-D0 speed/memory checks, existing NR regressions and full recovery."""
from native_test_paths import INFORMATION, ensure_test_paths, project_file
ensure_test_paths()

import argparse
from datetime import datetime, timezone
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from unittest.mock import patch

import numpy as np

from benchmark_components_regression import Isolated, baseline_sources, matrices, source_files
from d0 import Pool
from pid import encode
from test_d0_guarded import mask_of
from test_d0_sqlite import Native
from test_finite_d0 import CHAIN, L0D0, cook_case, periodic_case
from test_finite_d0_sqlite import durable, knowledge, queries
from test_nonrenewable import CASCADE, L0, PURE


HERE = Path(__file__).resolve().parent
BUILD = HERE/"build"
BASELINE = "b076476"


def source_hashes():
    names = ("d0.py", "components.py", "finite_d0.py", "nonrenewable.py", "d0_guarded.py",
             "d0_sqlite.py", "d0.cpp", "d0.hpp", "d0_main.cpp", "benchmark_finite_d0.py",
             "test_finite_d0.py", "test_finite_d0_sqlite.py")
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in names}


def fixtures():
    cases = [("finite_chain", CHAIN, {0: 2, 1: 0, 2: 3, 3: 5, 4: 7, 7: 1}, 10**100, L0D0)]
    for periods, residues, name in (((3, 5), (2, 4), "finite_CRT_3_5"),
            ((11, 13), (10, 12), "finite_CRT_11_13"), ((4, 6), (3, 0), "finite_NEVER")):
        raw, original, _ = periodic_case(periods, residues)
        cases.append((name, raw, original, 10**100+1, L0D0))
    cases += [("NR_empty_background", PURE, {0: 5, 1: 9, 2: 8}, 10**100, L0),
              ("NR_shared_sources", CASCADE, {0: 5, 1: 10, 2: 4, 3: 7, 4: 11}, 10**100, L0)]
    result = []
    for name, raw, initial, count, limits in cases:
        number, labels = encode(raw, limits=limits)
        values = tuple(initial[v] for v, _ in sorted(labels.items(), key=lambda pair: pair[1]))
        result.append(dict(name=name, pid=number, values=values, count=count,
                           nr=limits.max_deltas is None, width=len(values)))
    return result


def construct(module, case):
    pool = module.Pool()
    limits = module.Limits(max_depth=0) if case["nr"] else module.Limits(max_depth=0, max_deltas=0)
    engine = pool.analyze(case["pid"], limits) if case["nr"] else pool.cook(case["pid"], limits)
    return pool, engine


def timed_apply(engine, case, loops):
    enabled = gc.isenabled()
    gc.disable()
    try:
        start = time.perf_counter_ns()
        for _ in range(loops):
            result = engine.apply(case["values"], case["count"])
        return (time.perf_counter_ns()-start)/loops, result
    finally:
        if enabled:
            gc.enable()


def paired_python(samples, loops, ref):
    commit, old_sources = baseline_sources(ref)
    old, new = Isolated(old_sources, "finite_old"), Isolated(source_files(), "finite_new")
    try:
        modules = [context.load("d0") for context in (old, new)]
        rows = []
        for case in fixtures():
            pools_and_engines = [construct(module, case) for module in modules]
            expected = pools_and_engines[0][1].apply(case["values"], case["count"])
            assert pools_and_engines[1][1].apply(case["values"], case["count"]) == expected
            hot, cold = [[], []], [[], []]
            for sample in range(samples+1):
                for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    ns, result = timed_apply(pools_and_engines[index][1], case, loops)
                    assert result == expected
                    if sample:
                        hot[index].append(ns)
                    start = time.perf_counter_ns()
                    pool, engine = construct(modules[index], case)
                    assert engine.apply(case["values"], case["count"]) == expected
                    if sample:
                        cold[index].append(time.perf_counter_ns()-start)
            memory = []
            for module in modules:
                gc.collect()
                tracemalloc.start()
                pool, engine = construct(module, case)
                assert engine.apply(case["values"], case["count"]) == expected
                retained, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                memory.append(dict(retained_traced_bytes=retained, peak_traced_bytes=peak,
                                   nodes=pool.stats()["nodes"], matrices=pool.stats()["matrices"]))
            medians, cold_medians = list(map(statistics.median, hot)), list(map(statistics.median, cold))
            rows.append(dict(name=case["name"], width=case["width"], horizon=str(case["count"]),
                baseline_hot_ns=medians[0], current_hot_ns=medians[1], ratio_current_over_baseline=medians[1]/medians[0],
                baseline_cold_ns=cold_medians[0], current_cold_ns=cold_medians[1],
                cold_speedup=cold_medians[0]/cold_medians[1], baseline_memory=memory[0], current_memory=memory[1],
                hot_samples_ns=hot, cold_samples_ns=cold))
        return dict(baseline_commit=commit, baseline_exact_git_sources=True,
            method="same-process paired alternating warm and cold calls, isolated unchanged Git baseline and current module graphs; cold includes new Pool, compile/analyze and apply; retained memory from tracemalloc, not process RSS",
            samples=samples, loops=loops, cases=rows)
    finally:
        old.close()
        new.close()


def large_background():
    raw, original, _ = periodic_case((101, 103))
    gc.collect()
    tracemalloc.start()
    start = time.perf_counter_ns()
    engine, _, values, labels = cook_case(raw, original)
    engine.apply(values, 10**100+1)
    elapsed = time.perf_counter_ns()-start
    retained, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    first = engine.first_zero(mask_of(values), labels[0])
    assert first == 10403
    return dict(periods=[101, 103], horizon="10**100+1", first_zero=first,
        cold_ns=elapsed, retained_traced_bytes=retained, peak_traced_bytes=peak,
        actual_nodes=engine.pool.stats()["nodes"], single_cycle_sizes_sum=204,
        full_joint_orbit_states_if_materialized=20806,
        original_flow_materialized_nodes=len(engine.flow.nodes), knowledge=durable(engine.pool),
        note="joint orbit size is the exact two phases times lcm(101,103); baseline is deliberately not materialized for this larger case")


def supply_hot(samples, loops):
    rows = []
    for case in fixtures():
        if case["nr"]:
            continue
        import d0
        pool, engine = construct(d0, case)
        initial = mask_of(case["values"])
        engine.apply(case["values"], case["count"])
        eligible = [v for v in range(engine.width) if engine.supply_finite(v)]
        answers = [(v, engine.last_supply(initial, v)) for v in eligible]
        variable, answer = max(answers, key=lambda item: item[1][0])
        before, observations = durable(pool), []
        for _ in range(samples):
            enabled = gc.isenabled()
            gc.disable()
            try:
                start = time.perf_counter_ns()
                for _ in range(loops):
                    actual = engine.last_supply(initial, variable)
                observations.append((time.perf_counter_ns()-start)/loops)
            finally:
                if enabled:
                    gc.enable()
            assert actual == answer and durable(pool) == before
        rows.append(dict(name=case["name"], variable=variable, answer=answer,
                         median_ns=statistics.median(observations), samples_ns=observations))
    return dict(method="warm exact last_supply cache lookup, fixed mask and variable, GC disabled in timing, durable K unchanged", cases=rows)


def worker(mode, path):
    items = queries()
    start = time.perf_counter_ns()
    pool = Pool()
    if mode == "rebuild":
        answer = knowledge(pool, items)
    else:
        pool.load(path)
        answer = None
    operation = time.perf_counter_ns()-start
    before = durable(pool)
    start = time.perf_counter_ns()
    actual = knowledge(pool, items)
    verify = time.perf_counter_ns()-start
    assert durable(pool) == before
    assert answer is None or actual == answer
    signature = hashlib.sha256(json.dumps(actual, separators=(",", ":")).encode()).hexdigest()
    inventory = {name: value for name, value in before.items()
                 if name not in ("matrix_products", "successor_computations")}
    return dict(operation_ns=operation, verification_ns=verify, knowledge=inventory, signature=signature)


def recovery(samples):
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="finite D0 recovery ") as folder:
        path = Path(folder)/"all.sqlite3"
        pool = Pool()
        knowledge(pool)
        pool.save(path)
        rows = {mode: [] for mode in ("rebuild", "recover")}
        for _ in range(samples):
            for mode in rows:
                result = subprocess.run([sys.executable, "-B", __file__, "--worker", mode, "--path", str(path)],
                    cwd=HERE, capture_output=True, text=True, timeout=120)
                if result.returncode:
                    raise RuntimeError(result.stderr)
                rows[mode].append(json.loads(result.stdout))
        expected = rows["rebuild"][0]
        for mode in rows:
            for row in rows[mode]:
                assert row["signature"] == expected["signature"] and row["knowledge"] == expected["knowledge"]
        medians = {mode: statistics.median(row["operation_ns"] for row in rows[mode]) for mode in rows}
        return dict(method="fresh processes, full same-K RAM checkpoint; verification adds no matrices, events, supplies or products; OS file cache not flushed",
            database_bytes=path.stat().st_size, samples=rows, median_ns=medians,
            recover_speedup_same_K=medians["rebuild"]/medians["recover"])


def native_paired(baseline, samples, loops):
    current = Path(os.environ.get("D0_CPP_EXE", BUILD/"d0.exe")).resolve()
    with patch.dict(os.environ, {"D0_CPP_EXE": str(baseline)}):
        old = Native()
    with patch.dict(os.environ, {"D0_CPP_EXE": str(current)}):
        new = Native()
    rows, supplies = [], []
    with old, new:
        for case in fixtures():
            handles = []
            for native in (old, new):
                mode, limits = ("analyze", "0 - - -") if case["nr"] else ("cook", "0 0 - -")
                handles.append(native.request(f"{mode} {case['pid']} {limits}")["id"])
            observations = [[], []]
            expected = None
            command = "benchknown" if case["nr"] else "bench"
            for sample in range(samples+1):
                for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    result = (old, new)[index].request(f"{command} {handles[index]} {case['count']} {loops} {len(case['values'])} "+
                                                     " ".join(map(str, case["values"])))
                    if expected is None:
                        expected = result["values"]
                    assert result["values"] == expected
                    if sample:
                        observations[index].append(result["ns_per_apply"])
            medians = list(map(statistics.median, observations))
            rows.append(dict(name=case["name"], baseline_median_ns=medians[0], current_median_ns=medians[1],
                ratio_current_over_baseline=medians[1]/medians[0], samples_ns=observations))
            if not case["nr"]:
                import d0
                _, engine = construct(d0, case)
                initial = mask_of(case["values"])
                eligible = [(v, engine.last_supply(initial, v)) for v in range(engine.width) if engine.supply_finite(v)]
                variable, answer = max(eligible, key=lambda item: item[1][0])
                meta = new.request(f"analyze {case['pid']} 0 0 - -")
                part = next(part for part in meta["parts"] if variable in part["map"])
                local = part["map"].index(variable)
                local_mask = mask_of(tuple(case["values"][v] for v in part["map"]))
                measurements = [new.request(f"benchlastsupply {part['word_id']} {local_mask} {local} {loops}") for _ in range(samples)]
                assert all(tuple(row["supply"]) == answer for row in measurements)
                supplies.append(dict(name=case["name"], variable=variable, answer=answer,
                    median_ns=statistics.median(row["ns_per_query"] for row in measurements), samples=measurements))
    return dict(method="paired alternating native steady_clock loops inside process, parsing and IPC excluded",
        baseline=str(baseline), baseline_sha256=hashlib.sha256(baseline.read_bytes()).hexdigest(),
        current=str(current), current_sha256=hashlib.sha256(current.read_bytes()).hexdigest(), cases=rows,
        last_supply_current_only=supplies)


def native_uniform(baseline, samples, loops):
    current = Path(os.environ.get("D0_CPP_EXE", BUILD/"d0.exe")).resolve()
    with patch.dict(os.environ, {"D0_CPP_EXE": str(baseline)}):
        old = Native()
    with patch.dict(os.environ, {"D0_CPP_EXE": str(current)}):
        new = Native()
    rows = []
    with old, new:
        for name, matrix in matrices((HERE/"benchmark_d0.py").read_text()).items():
            handles = [native.matrix(matrix) for native in (old, new)]
            for variation in range(17):
                values = tuple((variation+1)*(v+1) for v in range(len(matrix)))
                assert old.apply(handles[0], values, 101) == new.apply(handles[1], values, 101)
                timings = [[], []]
                for sample in range(samples):
                    for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                        result = (old, new)[index].request(f"bench {handles[index]} 101 {loops} {len(values)} "+" ".join(map(str, values)))
                        timings[index].append(result["ns_per_apply"])
                medians = list(map(statistics.median, timings))
                rows.append(dict(case=name, values=values, baseline_ns=medians[0], current_ns=medians[1],
                    ratio_current_over_baseline=medians[1]/medians[0], samples_ns=timings))
    return dict(method="paired alternating native in-process direct from_matrix.apply; 8 exact matrices and 17 positive inputs per matrix, T=101, no compile/analysis or IPC included",
        baseline=str(baseline), baseline_sha256=hashlib.sha256(baseline.read_bytes()).hexdigest(),
        current=str(current), current_sha256=hashlib.sha256(current.read_bytes()).hexdigest(),
        samples=samples, loops=loops,
        geomean_ratio_current_over_baseline=math.exp(statistics.mean(math.log(row["ratio_current_over_baseline"]) for row in rows)), cases=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--loops", type=int, default=1000)
    parser.add_argument("--ref", default=BASELINE)
    parser.add_argument("--baseline-native", type=Path)
    parser.add_argument("--output", type=Path, default=INFORMATION/"finite_d0_benchmarks.json")
    parser.add_argument("--worker", choices=("rebuild", "recover"))
    parser.add_argument("--path", type=Path)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker, args.path)))
        return
    args.output = args.output.resolve()
    if min(args.samples, args.loops) < 1 or HERE not in args.output.parents:
        parser.error("positive samples/loops and output inside the repository required")
    BUILD.mkdir(exist_ok=True)
    before = source_hashes()
    report = dict(status="RUNNING", date_utc=datetime.now(timezone.utc).isoformat(),
        python=sys.version, numpy=np.__version__, platform=platform.platform(), source_sha256=before,
        paired_python=paired_python(args.samples, args.loops, args.ref),
        last_supply_python=supply_hot(args.samples, args.loops),
        large_background=large_background(), recovery=recovery(args.samples))
    if args.baseline_native:
        report["paired_native"] = native_paired(args.baseline_native.resolve(), args.samples, args.loops)
        report["native_uniform_regression"] = native_uniform(args.baseline_native.resolve(), args.samples, args.loops)
    assert before == source_hashes(), "source changed during benchmarks"
    report.update(status="PASS", source_sha256_end=source_hashes(), sources_changed_during_measurement=False)
    payload = json.dumps(report, indent=2)+"\n"
    args.output.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
