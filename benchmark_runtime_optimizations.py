"""Compare exact pre-optimization sources/binary with current D0 runtimes.

Run from the repository root.  All generated files stay below ignored build/.  Python
revisions execute in independent module graphs; timings alternate revisions.
Native warm timings execute inside C++, excluding command transport.  Cold
native timings explicitly include IPC and are kept separate.
"""
from native_test_paths import ensure_test_paths, project_file
ensure_test_paths()

import argparse
from contextlib import ExitStack
import ctypes
from datetime import datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time
import tracemalloc
from unittest.mock import patch

import numpy as np

from benchmark_components_regression import Isolated, baseline_sources, source_files
from benchmark_finite_d0_focus import affinity_policy
from benchmark_finite_delta import cases, first_zero_literal, literal, old_fixtures
from pid import Limits, encode
from test_d0 import repeated
from test_d0_sqlite import Native


HERE = Path(__file__).resolve().parent
BASELINE = "935a671"
COUNTERS = ("matrices", "supports", "nodes", "successor_computations", "matrix_products",
            "compiles", "word_compiles", "finite_delta_projections", "finite_delta_operators")
TARGET_SAMPLE_NS = 30_000_000


def sample_loops(nanoseconds, cap, quantum=1):
    requested = max(quantum, min(cap, int(TARGET_SAMPLE_NS/max(1, nanoseconds))))
    return max(quantum, requested//quantum*quantum)


def process_memory(process):
    """Fresh child process footprint, outside the timed native query loops."""
    if os.name == "nt":
        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)]+[
                (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize",
                    "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                    "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]
        counters = Counters(); counters.cb = ctypes.sizeof(counters)
        api = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
        api.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)
        api.restype = ctypes.c_int
        if not api(ctypes.c_void_p(int(process._handle)), ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return dict(working_set_bytes=counters.WorkingSetSize,
                    peak_working_set_bytes=counters.PeakWorkingSetSize,
                    private_bytes=counters.PrivateUsage)
    path = Path(f"/proc/{process.pid}/status")
    if path.is_file():
        fields = dict(line.split(":", 1) for line in path.read_text().splitlines() if ":" in line)
        return {name: int(fields[key].split()[0])*1024 for key, name in
                (("VmRSS", "working_set_bytes"), ("VmHWM", "peak_working_set_bytes")) if key in fields}
    return None


def timed(call, loops=1):
    enabled = gc.isenabled(); gc.disable()
    try:
        started = time.perf_counter_ns()
        for _ in range(loops):
            result = call()
        return (time.perf_counter_ns()-started)/loops, result
    finally:
        if enabled:
            gc.enable()


def paired(calls, samples, loops):
    readings = [[], []]
    for sample in range(samples+2):
        for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
            elapsed, _ = timed(calls[i], loops)
            if sample >= 2:
                readings[i].append(elapsed)
    medians = tuple(map(statistics.median, readings))
    return dict(baseline_ns=medians[0], current_ns=medians[1], ratio=medians[1]/medians[0],
                samples_ns=readings)


def stable(pool):
    counts = pool.stats()
    return {key: counts[key] for key in COUNTERS if key in counts}


def numeric_memory(pool):
    arrays, maps, seen, index_seen = 0, 0, set(), set()
    def index_container(value):
        nonlocal maps
        if not isinstance(value, (tuple, list, dict)) or id(value) in index_seen:
            return
        index_seen.add(id(value)); maps += sys.getsizeof(value)
        for item in value.values() if isinstance(value, dict) else value:
            index_container(item)
    def visit(value):
        nonlocal arrays, maps
        if id(value) in seen:
            return
        seen.add(id(value))
        if hasattr(value, "dtype") and hasattr(value, "nbytes"):
            arrays += value.nbytes
        elif type(value).__name__ == "_Scatter":
            maps += sys.getsizeof(value)
            for name in ("destination", "squares", "powers"):
                index_container(getattr(value, name))
        elif isinstance(value, dict):
            for item in value.values():
                visit(item)
        elif isinstance(value, (tuple, list)):
            for item in value:
                visit(item)
        else:
            if hasattr(value, "__dict__"):
                visit(vars(value))
            for owner in type(value).__mro__:
                for name in getattr(owner, "__slots__", ()):
                    if isinstance(name, str) and hasattr(value, name):
                        visit(getattr(value, name))
    visit(pool)
    return dict(numeric_array_bytes=arrays, scatter_index_container_bytes=maps)


def matrix_cases():
    for n in (8, 64, 128):
        chain = tuple(tuple(int(i == j+1) for j in range(n)) for i in range(n))
        yield dict(name=f"matrix_chain{n}", matrix=chain, values=tuple(range(1, n+1)), T=n-2)
    n = 64
    merges = tuple(tuple(int(i == min(j+1, n-1)) for j in range(n)) for i in range(n))
    yield dict(name="matrix_merging64", matrix=merges, values=tuple(range(1, n+1)), T=n-2)
    for name, change in (("matrix_fanout64", 1), ("matrix_weighted64", 2)):
        matrix = [list(row) for row in merges]
        matrix[2 if change == 1 else 1][0] = change
        yield dict(name=name, matrix=tuple(map(tuple, matrix)), values=tuple(range(1, n+1)), T=31)
    weighted = [list(row) for row in merges]; weighted[-1][-1] = 2
    yield dict(name="matrix_persistent_weight64", matrix=tuple(map(tuple, weighted)),
               values=tuple(range(1, n+1)), T=31)
    fanout = [list(row) for row in merges]
    fanout[-2][-2], fanout[-2][-1], fanout[-1][-1] = 1, 1, 0
    yield dict(name="matrix_persistent_fanout64", matrix=tuple(map(tuple, fanout)),
               values=tuple(range(1, n+1)), T=31)


def workloads():
    for case in cases():
        yield dict(case, kind="program")
        if case["name"] == "chain64_late_delta":
            for count in (31, 63):
                yield dict(case, kind="program", name=f"chain64_partial{count}", T=count)
        elif case["name"] == "chain64_shared_sink":
            yield dict(case, kind="program", name="chain64_sink_partial31", T=31)
    for name, raw, original in old_fixtures():
        number, labels = encode(raw, limits=Limits(max_depth=0))
        program = tuple(tuple(tuple(labels[v] for v in role) for role in row) for row in raw)
        values = tuple(original[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
        yield dict(name=name, kind="program", pid=number, program=program, values=values,
                   T=101, stop=labels[raw[0][0][0]])
    for case in matrix_cases():
        yield dict(case, kind="matrix")


def varied(values):
    return tuple(tuple(value*(i+1)+i if value else 0 for value in values) for i in range(16))


def python_case(contexts, case, args):
    engines, pools, cold = [], [], []
    vectors = varied(case["values"])
    expected = (literal(case["program"], vectors[-1], case["T"]) if case["kind"] == "program"
                else repeated(case["matrix"], vectors[-1], case["T"]))
    for context in contexts:
        module = context.load("d0"); pid_module = context.load("pid")
        elapsed = {name: [] for name in ("cook", "structure", "first_apply")}
        for _ in range(args.samples):
            pool = module.Pool()
            ns, engine = timed(lambda: pool.analyze(case["pid"], pid_module.Limits(max_depth=0))
                               if case["kind"] == "program" else pool.from_matrix(case["matrix"]))
            elapsed["cook"].append(ns)
            ns, _ = timed(lambda: tuple(part.solver() for part in engine.parts)
                          if case["kind"] == "program" else None)
            elapsed["structure"].append(ns)
            ns, _ = timed(lambda: engine.apply(vectors[0], case["T"]))
            elapsed["first_apply"].append(ns)
        for vector in vectors:
            engine.apply(vector, case["T"])
            if case["kind"] == "program":
                engine.first_zero(vector, case["stop"])
        assert engine.apply(vectors[-1], case["T"]) == expected
        engines.append(engine); pools.append(pool)
        cold.append({name: statistics.median(values) for name, values in elapsed.items()})
    cursors = [0, 0]
    def call(i, zero=False):
        cursors[i] = (cursors[i]+1) % len(vectors)
        return (engines[i].first_zero(vectors[cursors[i]], case["stop"]) if zero
                else engines[i].apply(vectors[cursors[i]], case["T"]))
    before = [stable(pool) for pool in pools]
    apply_loops = sample_loops(timed(lambda: call(0), 16)[0], args.loops)
    result = dict(name=case["name"], kind=case["kind"], width=len(vectors[0]), T=case["T"],
                  cold_ns=cold, warm_apply_iterations_per_sample=apply_loops,
                  warm_apply=paired((lambda: call(0), lambda: call(1)), args.samples, apply_loops))
    if case["kind"] == "program":
        result["pid_L0"], result["stop_variable"] = case["pid"], case["stop"]
    else:
        result["matrix_sha256"] = hashlib.sha256(repr(case["matrix"]).encode("ascii")).hexdigest()
    if case["kind"] == "program":
        zero_loops = sample_loops(timed(lambda: call(0, True), 16)[0], args.loops)
        result["warm_first_zero_iterations_per_sample"] = zero_loops
        result["warm_first_zero"] = paired((lambda: call(0, True), lambda: call(1, True)), args.samples, zero_loops)
    assert before == [stable(pool) for pool in pools], (case["name"], before, [stable(pool) for pool in pools])
    result["retained"] = [numeric_memory(pool) for pool in pools]
    # A separate fresh build measures allocations without timing tracemalloc.
    result["tracemalloc"] = []
    for context in contexts:
        gc.collect(); tracemalloc.start()
        pool = context.load("d0").Pool()
        engine = (pool.analyze(case["pid"], context.load("pid").Limits(max_depth=0))
                  if case["kind"] == "program" else pool.from_matrix(case["matrix"]))
        engine.apply(vectors[0], case["T"])
        if case["kind"] == "program":
            engine.first_zero(vectors[0], case["stop"])
        current, peak = tracemalloc.get_traced_memory(); tracemalloc.stop()
        result["tracemalloc"].append(dict(retained_bytes=current, peak_bytes=peak))
    return result


def native_case(executables, case, args):
    result, vectors = [], varied(case["values"])
    expected_values = tuple(literal(case["program"], vector, case["T"])
                            if case["kind"] == "program" else
                            repeated(case["matrix"], vector, case["T"]) for vector in vectors)
    expected_zeros = (tuple(first_zero_literal(case["program"], vector, case["stop"])
                            for vector in vectors) if case["kind"] == "program" else ())
    with ExitStack() as stack:
        natives, handles = [], []
        for executable in executables:
            with patch.dict(os.environ, D0_CPP_EXE=str(executable.resolve())):
                native = stack.enter_context(Native())
            natives.append(native)
            if args.pin is not None:
                args.affinity["processes"].append(args.pin(native.process))
            native.request("stats")
            memory_before = process_memory(native.process)
            started = time.perf_counter_ns()
            meta = (native.request(f"analyze {case['pid']} 0 - - -") if case["kind"] == "program"
                    else native.request("matrix "+str(len(case["matrix"]))+" "+
                                        " ".join(str(v) for row in case["matrix"] for v in row)))
            cook = time.perf_counter_ns()-started
            handles.append(meta["id"])
            text = str(len(vectors[0]))+" "+" ".join(map(str, vectors[0]))
            apply_op = "applyl0" if case["kind"] == "program" else "apply"
            started = time.perf_counter_ns()
            response = native.request(f"{apply_op} {meta['id']} {case['T']} {text}")
            first = time.perf_counter_ns()-started
            assert tuple(response["values"]) == expected_values[0]
            cold_analyze = (native.request(f"benchanalyze {case['pid']} {max(1,args.native_loops//1000)}")["ns_per_analyze"]
                            if case["kind"] == "program" else None)
            result.append(dict(cook_with_ipc_ns=cook, first_apply_with_ipc_ns=first,
                               analyze_excluding_ipc_ns=cold_analyze,
                               process_memory_before=memory_before))
        readings, zeros, warm_stats = [[], []], [[], []], [None, None]
        op = "benchl0" if case["kind"] == "program" else "bench"
        calibration, zero_calibration = [], []
        for i, native in enumerate(natives):
            for index, vector in enumerate(vectors):
                text = str(len(vector))+" "+" ".join(map(str, vector))
                response = native.request(f"{op} {handles[i]} {case['T']} 1 {text}")
                assert tuple(response["values"]) == expected_values[index]
                if not i:
                    calibration.append(response["ns_per_apply"])
                if case["kind"] == "program":
                    response = native.request(f"benchfirstzeroknown {handles[i]} {case['stop']} 1 {text}")
                    assert response["step"] == expected_zeros[index]
                    if not i:
                        zero_calibration.append(response["ns_per_query"])
        apply_loops = sample_loops(statistics.median(calibration), args.native_loops, 16)
        zero_loops = (sample_loops(statistics.median(zero_calibration), args.native_loops, 16)
                      if zero_calibration else 0)
        for sample in range(args.samples+2):
            for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                native, handle = natives[i], handles[i]
                batch, zbatch = [], []
                for index, vector in enumerate(vectors):
                    text = str(len(vector))+" "+" ".join(map(str, vector))
                    response = native.request(f"{op} {handle} {case['T']} {apply_loops//16} {text}")
                    assert tuple(response["values"]) == expected_values[index]
                    batch.append(response["ns_per_apply"])
                    if case["kind"] == "program":
                        response = native.request(f"benchfirstzeroknown {handle} {case['stop']} {zero_loops//16} {text}")
                        assert response["step"] == expected_zeros[index]
                        zbatch.append(response["ns_per_query"])
                if sample >= 2:
                    readings[i].append(statistics.mean(batch))
                    if zbatch:
                        zeros[i].append(statistics.mean(zbatch))
                if sample == 1:
                    warm_stats[i] = {key: value for key, value in native.request("stats").items()
                                     if key in COUNTERS}
        for i, native in enumerate(natives):
            stats = native.request("stats")
            assert {key: value for key, value in stats.items() if key in COUNTERS} == warm_stats[i]
            result[i].update(warm_apply_ns=statistics.median(readings[i]),
                             warm_first_zero_ns=statistics.median(zeros[i]) if zeros[i] else None,
                             warm_apply_iterations_per_sample=apply_loops,
                             warm_first_zero_iterations_per_sample=zero_loops,
                             process_memory_after=process_memory(native.process),
                             stats=stats)
    return dict(name=case["name"], baseline=result[0], current=result[1],
                apply_ratio=result[1]["warm_apply_ns"]/result[0]["warm_apply_ns"],
                zero_ratio=(result[1]["warm_first_zero_ns"]/result[0]["warm_first_zero_ns"]
                            if result[0]["warm_first_zero_ns"] else None))


def finite_constructor_measure(contexts, args):
    """Actual FinitePlan construction, excluding Word/closure/matrix cooking."""
    result = []
    for count in (1, 64, 1000):
        program = tuple(((i,), (), (i+1,)) for i in range(count))
        constructors = []
        for context in contexts:
            word = context.load("components").Word(context.load("d0").Pool(), 6, count+1, program)
            if len(word.finite_pcs) != count:
                raise AssertionError("constructor fixture is not a finite producer DAG")
            plan_type = context.load("finite_d0").FinitePlan
            constructors.append(lambda word=word, plan_type=plan_type: plan_type(word))
        loops = sample_loops(timed(constructors[0], 8)[0], args.loops)
        measurements = paired(constructors, args.samples, loops)
        memory = []
        for construct in constructors:
            gc.collect(); tracemalloc.start()
            plan = construct()
            retained_bytes, peak_bytes = tracemalloc.get_traced_memory(); tracemalloc.stop()
            assert plan.background is None and plan.mapping == ()
            assert plan._supply_variables == frozenset(range(count+1))
            assert plan._produced == (1 << (count+1))-2
            memory.append(dict(retained_bytes=retained_bytes, peak_bytes=peak_bytes))
        result.append(dict(rows=count, iterations_per_sample=loops, timing=measurements,
                           tracemalloc=memory,
                           excludes="Word validation, finite closure and all numeric matrix construction"))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--loops", type=int, default=2000)
    parser.add_argument("--native-loops", type=int, default=8000)
    parser.add_argument("--native-baseline", type=Path, default=HERE/"build"/"opt_baseline"/"build"/"d0-opt-baseline.exe")
    parser.add_argument("--native-current", type=Path, default=HERE/"build"/"d0-opt.exe")
    parser.add_argument("--skip-native", action="store_true")
    parser.add_argument("--only", nargs="*", default=[])
    parser.add_argument("--output", type=Path, default=HERE/"build"/"runtime_optimizations.json")
    args = parser.parse_args()
    if min(args.samples, args.loops, args.native_loops) < 1:
        parser.error("sample and loop counts must be positive")
    target = args.output.resolve()
    if HERE not in target.parents:
        parser.error("output must stay in the repository")
    commit, sources = baseline_sources(BASELINE)
    baseline = HERE/"build"/"opt_baseline"; baseline.mkdir(parents=True, exist_ok=True)
    for name, data in sources.items():
        (baseline/(name+".py")).write_bytes(data)
    current_sources = source_files()
    args.affinity, args.pin = dict(enabled=False), None
    if not args.skip_native:
        try:
            args.affinity, args.pin = affinity_policy()
        except RuntimeError as error:
            args.affinity["reason"] = str(error)
    contexts = (Isolated(sources, "opt_baseline"), Isolated(current_sources, "opt_current"))
    report = dict(format="pid-runtime-optimizations-v1", baseline_commit=commit,
                  utc=datetime.now(timezone.utc).isoformat(), python=sys.version,
                  platform=platform.platform(), numpy=np.__version__, logical_cpus=os.cpu_count(),
                  command=[sys.executable]+sys.argv, gc_disabled_during_python_timing=True,
                  script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  fixtures_sha256=hashlib.sha256((HERE/"benchmark_finite_delta.py").read_bytes()).hexdigest(),
                  target_baseline_sample_ns=TARGET_SAMPLE_NS,
                  native_affinity=args.affinity,
                  samples=args.samples, loops=args.loops, varied_inputs=16,
                  baseline_sources={name: hashlib.sha256(data).hexdigest() for name, data in sources.items()},
                  current_sources={name: hashlib.sha256(data).hexdigest() for name, data in current_sources.items()},
                  notes=["cold Python cooking, structure and first application are separate",
                         "native cold includes IPC; native warm excludes IPC",
                         "tracemalloc measured separately from timings",
                         "retained arrays and scatter index containers are partial structural memory totals"],
                  python_results=[], native_results=[], finite_plan_constructor=[])
    if not args.skip_native:
        report["native_binary_sha256"] = {
            label: hashlib.sha256(path.read_bytes()).hexdigest() for label, path in
            (("baseline", args.native_baseline), ("current", args.native_current))}
        report["native_source_sha256"] = {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
            for name in ("d0.cpp", "d0.hpp", "d0_main.cpp", "pid.c", "pid.h")}
    selected = tuple(case for case in workloads() if not args.only or case["name"] in args.only)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        for case in selected:
            result = python_case(contexts, case, args)
            report["python_results"].append(result)
            print(case["name"], "Python apply ratio", round(result["warm_apply"]["ratio"], 3), flush=True)
            target.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
            if not args.skip_native:
                result = native_case((args.native_baseline, args.native_current), case, args)
                report["native_results"].append(result)
                print(case["name"], "native apply ratio", round(result["apply_ratio"], 3), flush=True)
            target.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
        if not args.only:
            report["finite_plan_constructor"] = finite_constructor_measure(contexts, args)
        if current_sources != source_files():
            raise RuntimeError("runtime sources changed while benchmarking")
        if not args.skip_native and report["native_source_sha256"] != {
            name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
            for name in report["native_source_sha256"]}:
            raise RuntimeError("native sources changed while benchmarking")
        report["status"] = "PASS"
        target.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    finally:
        for context in contexts:
            context.close()


if __name__ == "__main__":
    main()
