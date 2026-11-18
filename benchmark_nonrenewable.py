"""Cold/hot nonrenewable execution, durable RAM and equal-knowledge recovery."""
from native_test_paths import INFORMATION, ensure_test_paths, project_file
ensure_test_paths()

import argparse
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

from benchmark_guarded_d0 import private_memory, recovery_diagnostic, time_hot
from components import Pending
from d0 import Pool
from test_d0_sqlite import Native
from test_nonrenewable import (CASCADE, L0, PURE, UNSUPPORTED, mask, periodic_case,
                               prepared, rotation)
from test_nonrenewable_sqlite import durable


HERE = Path(__file__).resolve().parent
BUILD = HERE/"build"
SOURCES = ("pid.py", "d0.py", "components.py", "nonrenewable.py", "d0_guarded.py", "d0_binary.py",
           "d0_sqlite.py", "d0.cpp", "d0.hpp", "d0_main.cpp", "benchmark_nonrenewable.py",
           "test_nonrenewable.py", "test_nonrenewable_sqlite.py", "benchmark_guarded_d0.py",
           "benchmark_components_regression.py", "benchmark_d0.py")


def hashes():
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in SOURCES}


def workloads():
    cases = [("empty_background", PURE, {0: 5, 1: 9, 2: 8}, 10**100),
             ("shared_resources", CASCADE, {0: 5, 1: 10, 2: 4, 3: 7, 4: 11}, 10**100)]
    for periods, residues, name, horizon in (((3, 5), (2, 4), "delayed_CRT", 10**100+1),
            ((4, 6), (3, 0), "incompatible_never", 10**100+1),
            ((101, 103), (100, 102), "large_CRT", 10404)):
        raw, values, _ = periodic_case(periods, residues)
        cases.append((name, raw, values, horizon))
    raw, values, cycles = periodic_case((101, 103))
    for positions, scratch in cycles:
        values.update({v: int(i != 0) for i, v in enumerate(positions)})
    cases.append(("dense_CRT_hit_at_one", raw, values, 31))
    raw, values, _ = periodic_case((101, 103))
    values[3000] = 0
    raw = (raw[0], ((2,), (), (3000,)))+raw[1:]
    cases.append(("early_first_zero", raw, values, 31))
    raw = tuple(((2*i, 2*i+1), (), (1000,)) for i in range(70))
    values = {1000: 2**521+1}
    for i in range(70):
        values[2*i], values[2*i+1] = i+1, 2*(i+1)
    cases.append(("70_deltas", raw, values, 10**300))
    mixed = PURE+tuple(tuple(tuple(v+10 for v in role) for role in row) for row in UNSUPPORTED)+(
        ((20,), (99,), (21,)),)
    values = {0: 5, 1: 9, 2: 8, 10: 5, 11: 9, 12: 8, 20: 7, 21: 0, 99: 1}
    cases.append(("pending_sibling", mixed, values, 31))
    result = []
    for name, raw, original, horizon in cases:
        plan, _, values, labels = prepared(raw, original)
        result.append(dict(name=name, pid=plan.pid, values=values, horizon=horizon,
                           complete=plan.complete, instructions=len(raw),
                           stop_variable=labels[2 if name == "early_first_zero" else 1 if name == "shared_resources" else 0]))
    return tuple(result)


def inventory(pool):
    return dict(counts={key: value for key, value in durable(pool).items()
                        if key not in ("matrix_products", "successor_computations")},
                event_tags={str(tag): sum(hit[0] == tag for p in pool._nonrenewable.values() for hit in p.hits.values())
                            for tag in (0, 1, 2)},
                event_observations=sum(len(p.observations) for p in pool._nonrenewable.values()),
                background_coordinates=sum(len(p.mapping) for p in pool._nonrenewable.values()))


def knowledge(pool, cases):
    answers = []
    for case in cases:
        plan = pool.analyze(case["pid"], L0)
        values = case["values"]
        result = plan.evaluate_known(values, case["horizon"])
        zeros = []
        for variable in range(plan.width):
            try:
                zeros.append(plan.first_zero(values, variable))
            except Pending:
                zeros.append("pending")
        events = []
        for part in plan.parts:
            if part.family == "delta" and part.supported:
                selected = tuple(values[v] for v in part.local_to_global)
                events.append(part.solver().first_event(mask(selected)))
        answers.append((result.indices, result.values, result.width, result.steps, tuple(zeros), tuple(events)))
    return hashlib.sha256(json.dumps(answers, separators=(",", ":")).encode()).hexdigest()


def worker(mode, path):
    cases = workloads()
    gc.collect()
    if mode == "memory":
        process_before = private_memory()
        tracemalloc.start()
        pool = Pool().load(path)
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return dict(retained_traced_bytes=retained, peak_traced_bytes=peak,
                    process_before=process_before, process_after=private_memory(), inventory=inventory(pool))
    pool = Pool()
    start = time.perf_counter_ns()
    if mode == "rebuild":
        signature = knowledge(pool, cases)
    else:
        pool.load(path)
        signature = None
    elapsed = time.perf_counter_ns()-start
    if mode == "first":
        case = cases[0]
        start = time.perf_counter_ns()
        answer = pool.analyze(case["pid"], L0).evaluate_known(case["values"], case["horizon"])
        first = time.perf_counter_ns()-start
        return dict(load_ns=elapsed, first_answer_ns=first, total_internal_ns=elapsed+first,
                    answer=list(answer.values))
    before, operations = inventory(pool), durable(pool)
    start = time.perf_counter_ns()
    check = knowledge(pool, cases)
    verification = time.perf_counter_ns()-start
    assert inventory(pool) == before, "verification added previously missing knowledge"
    assert durable(pool) == operations, "verification recomputed matrix/graph work"
    assert signature is None or check == signature
    return dict(operation_ns=elapsed, verification_ns=verification, signature=check, inventory=before)


def fresh(mode, path):
    start = time.perf_counter_ns()
    result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--worker", mode,
                             "--path", str(path)], cwd=HERE, capture_output=True, text=True, timeout=180)
    if result.returncode:
        raise RuntimeError(result.stderr[-9000:])
    output = json.loads(result.stdout)
    output["process_wall_ns"] = time.perf_counter_ns()-start
    return output


def hot_and_cold(cases, samples, loops):
    rows = []
    for case in cases:
        cold, cold_event, cold_zero = [], [], []
        for _ in range(samples):
            pool = Pool()
            plan = pool.analyze(case["pid"], L0)
            start = time.perf_counter_ns()
            plan.evaluate_known(case["values"], case["horizon"])
            cold.append(time.perf_counter_ns()-start)
            event_pool = Pool()
            event_plan = event_pool.analyze(case["pid"], L0)
            event_part = next(part for part in event_plan.parts if part.family == "delta" and part.supported)
            event_solver = event_part.solver()
            selected_mask = mask(tuple(case["values"][v] for v in event_part.local_to_global))
            start = time.perf_counter_ns()
            event_solver.first_event(selected_mask)
            cold_event.append(time.perf_counter_ns()-start)
            zero_pool = Pool()
            zero_plan = zero_pool.analyze(case["pid"], L0)
            start = time.perf_counter_ns()
            zero_plan.first_zero(case["values"], case["stop_variable"])
            cold_zero.append(time.perf_counter_ns()-start)
        warm = time_hot(lambda: plan.evaluate_known(case["values"], case["horizon"]), samples, loops)
        part = next(part for part in plan.parts if part.family == "delta" and part.supported)
        solver = part.solver()
        selected_mask = mask(tuple(case["values"][v] for v in part.local_to_global))
        event = time_hot(lambda: solver.first_event(selected_mask), samples, loops)
        zero = time_hot(lambda: plan.first_zero(case["values"], case["stop_variable"]), samples, loops)
        rows.append(dict(name=case["name"], cold_after_analysis_ns=cold, cold_median_ns=statistics.median(cold),
                         cold_event_after_background_metadata_ns=cold_event,
                         cold_event_median_ns=statistics.median(cold_event),
                         cold_first_zero_after_analysis_ns=cold_zero, cold_first_zero_median_ns=statistics.median(cold_zero),
                         first_zero_variable=case["stop_variable"],
                         hot_known=warm, hot_first_event=event, hot_first_zero=zero, inventory=inventory(pool)))
    return rows


def memory_scaling():
    rows = []
    for count in (1, 8, 32, 128):
        raw = tuple(((2*i, 2*i+1), (), (10000,)) for i in range(count))
        original = {10000: 7, **{2*i: i+1 for i in range(count)},
                    **{2*i+1: 2*(i+1) for i in range(count)}}
        meta, _, values, _ = prepared(raw, original)
        gc.collect()
        tracemalloc.start()
        pool = Pool()
        plan = pool.analyze(meta.pid, L0)
        plan.apply(values, 10**100)
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rows.append(dict(deltas=count, width=plan.width, retained_traced_bytes=retained,
                         peak_traced_bytes=peak, inventory=inventory(pool)))
    pool = Pool()
    plan, _, _, _ = prepared(PURE, {0: 1, 1: 2, 2: 0}, pool)
    plan.apply((1, 2, 0), 31)
    before = inventory(pool)
    for quantity in range(2, 1002):
        assert plan.apply((quantity, 2*quantity, 0), 31) == (0, quantity, quantity)
    after = inventory(pool)
    assert before == after, "raw quantities leaked into a persistent cache"
    families = []
    for count in (1, 8, 32):
        deltas, ordinary, original = [], [], {100000: 0}
        for i in range(count):
            base = 5*i
            deltas.append(((base, base+1), (base+2,), (100000,)))
            ordinary.extend(rotation((base+2, base+3), base+4))
            original.update({base: 1, base+1: 2, base+2: 0, base+3: 1, base+4: 0})
        meta, _, values, _ = prepared(tuple(deltas+ordinary), original)
        gc.collect()
        tracemalloc.start()
        pool = Pool()
        plan = pool.analyze(meta.pid, L0)
        solver = plan.parts[0].solver()
        gc.collect()
        metadata, metadata_peak = tracemalloc.get_traced_memory()
        cut_entries = len(solver._counts)
        assert cut_entries <= 4*count, "CUT metadata materialized D x C"
        assert len(solver.background.parts) == count
        plan.apply(values, 2)
        gc.collect()
        used, used_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        families.append(dict(deltas=count, background_components=count, width=plan.width,
            sparse_cut_entries=cut_entries, background_owned_routes=len(solver._routes),
            before_guides=dict(retained_traced_bytes=metadata,peak_traced_bytes=metadata_peak),
            after_first_use=dict(retained_traced_bytes=used,peak_traced_bytes=used_peak),
            event_observations=len(solver.observations),inventory=inventory(pool)))
    return dict(method="fresh pools strongly retain all knowledge; fixture encoding excluded; tracing separate from timing",
                cases=rows, delta_by_background_component_family=families,
                repeated_same_mask_quantities=dict(queries=1000, before=before, after=after))


def native_hot(cases, samples, loops):
    rows = []
    with Native() as native:
        executable = Path(native.process.args[0])
        for case in cases:
            meta = native.request(f"analyze {case['pid']} 0 - - -")
            native.request(f"applyknown {meta['id']} {case['horizon']} {len(case['values'])} "+" ".join(map(str, case["values"])))
            measurements = [native.request(f"benchknown {meta['id']} {case['horizon']} {loops} {len(case['values'])} "+
                                            " ".join(map(str, case["values"]))) for _ in range(samples)]
            part = next(part for part in meta["parts"] if part["family"] == "delta" and part["supported"])
            selected_mask = mask(tuple(case["values"][v] for v in part["map"]))
            events = [native.request(f"benchfirstevent {part['word_id']} {selected_mask} {loops}") for _ in range(samples)]
            zeros = [native.request(f"benchfirstzeroknown {meta['id']} {case['stop_variable']} {loops} {len(case['values'])} "+
                                    " ".join(map(str, case["values"]))) for _ in range(samples)]
            rows.append(dict(name=case["name"], known_samples=measurements, event_samples=events,
                             first_zero_variable=case["stop_variable"],first_zero_samples=zeros))
    return dict(method="native steady_clock inside benchmark commands; IPC and JSON excluded", executable=str(executable),
                binary_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(), cases=rows)


def native_direct_regression(baseline, samples, loops):
    from benchmark_components_regression import matrices
    fixtures = matrices((HERE/"benchmark_d0.py").read_text())
    current = Path(os.environ.get("D0_CPP_EXE", BUILD/"d0.exe")).resolve()
    with patch.dict(os.environ, {"D0_CPP_EXE": str(baseline)}):
        old = Native()
    with patch.dict(os.environ, {"D0_CPP_EXE": str(current)}):
        new = Native()
    rows = []
    with old, new:
        for name, matrix in fixtures.items():
            identifiers = old.matrix(matrix), new.matrix(matrix)
            for variant in range(17):
                values = tuple((variant+1)*(i+1) for i in range(len(matrix)))
                assert old.apply(identifiers[0], values, 101) == new.apply(identifiers[1], values, 101)
                observations = [[], []]
                for sample in range(samples):
                    for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                        native, identifier = ((old, identifiers[0]), (new, identifiers[1]))[index]
                        result = native.request(f"bench {identifier} 101 {loops} {len(values)} "+" ".join(map(str, values)))
                        observations[index].append(result["ns_per_apply"])
                medians = [statistics.median(values) for values in observations]
                rows.append(dict(case=name,values=values,baseline_ns=medians[0],current_ns=medians[1],
                                 ratio_current_over_baseline=medians[1]/medians[0],samples_ns=observations))
    baseline_hash = hashlib.sha256(baseline.read_bytes()).hexdigest()
    historical = json.loads((INFORMATION/"components_validation.json").read_text())
    expected = next(record["sha256"] for record in historical["native_validation"]["binaries"]
                    if Path(record["path"]).name == "d0.exe")
    return dict(method="paired alternating native in-process bench loops; 8 exact matrices, 17 positive input vectors each, T=101; parsing/IPC excluded",
                scope="current direct from_matrix apply vs explicitly supplied historical executable; excludes NR and cold work",
                baseline_executable=str(baseline),baseline_sha256=baseline_hash,
                baseline_matches_historical_components_validation=baseline_hash == expected,
                current_executable=str(current),current_sha256=hashlib.sha256(current.read_bytes()).hexdigest(),
                samples=samples,loops=loops,geomean_ratio_current_over_baseline=math.exp(statistics.mean(
                    math.log(row["ratio_current_over_baseline"]) for row in rows)),cases=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--loops", type=int, default=1000)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--baseline-native", type=Path)
    parser.add_argument("--output", type=Path, default=INFORMATION/"nonrenewable_benchmarks.json")
    parser.add_argument("--worker", choices=("rebuild", "recover", "memory", "first"))
    parser.add_argument("--path", type=Path)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker, args.path)))
        return
    args.output = args.output.resolve()
    if min(args.samples, args.loops) < 1 or HERE not in args.output.parents:
        parser.error("positive samples/loops and output inside the repository required")
    BUILD.mkdir(exist_ok=True)
    cases = workloads()
    report = dict(python=sys.version,numpy=np.__version__,platform=platform.platform(),source_sha256=hashes(),
        method="equal K: source recipes, one background per NR word, finite/Never events, CUT observations, first-zero and fixed-horizon known values",
        file_cache="fresh processes do not flush the operating-system file cache",
        fixtures=[dict(name=c["name"],pid=str(c["pid"]),values=list(c["values"]),horizon=str(c["horizon"]),instructions=c["instructions"],
                       first_zero_variable=c["stop_variable"]) for c in cases])
    with tempfile.TemporaryDirectory(dir=BUILD,prefix="nonrenewable benchmark ") as folder:
        path = Path(folder)/"full knowledge.sqlite3"
        pool = Pool()
        signature = knowledge(pool,cases)
        pool.save(path)
        report.update(expected_signature=signature,database_bytes=path.stat().st_size,knowledge=inventory(pool),rebuild=[],recover=[])
        for _ in range(args.samples):
            for mode in ("rebuild","recover"):
                row = fresh(mode,path)
                assert row["signature"] == signature and row["inventory"] == report["knowledge"]
                report[mode].append(row)
        for mode in ("rebuild","recover"):
            report[mode+"_median_ns"] = statistics.median(row["operation_ns"] for row in report[mode])
        report["recovery_speedup_same_K"] = report["rebuild_median_ns"]/report["recover_median_ns"]
        report["first_answer_after_full_load"] = [fresh("first",path) for _ in range(args.samples)]
        report["recovery_memory"] = fresh("memory",path)
        report["recovery_diagnostic"] = recovery_diagnostic(path)
        report["memory_scaling"] = memory_scaling()
        report["hot_and_cold_python"] = hot_and_cold(cases,args.samples,args.loops)
        if args.native:
            report["hot_native"] = native_hot(cases,args.samples,args.loops)
        if args.baseline_native:
            report["native_direct_regression"] = native_direct_regression(args.baseline_native.resolve(), args.samples,args.loops)
    report["source_sha256_end"] = hashes()
    report["sources_changed_during_measurement"] = [name for name,value in report["source_sha256"].items()
                                                  if report["source_sha256_end"][name] != value]
    payload = json.dumps(report,indent=2)+"\n"
    args.output.write_text(payload,encoding="utf-8")
    print(payload,end="")


if __name__ == "__main__":
    main()
