"""Immediate-stage comparison: compile, structure, first masks and hot queries."""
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
import sys
import time
from unittest.mock import patch

from benchmark_components_regression import Isolated, MODULES, source_files
from benchmark_finite_d0_focus import affinity_policy
from d0 import Pool
from pid import Limits, encode
from test_d0_guarded import mask_of
from test_d0_sqlite import Native
from test_hot_d0 import DENSE_FINITE, GROWING, TRANSIENT, cases
from test_nonrenewable import CASCADE, PURE


HERE = Path(__file__).resolve().parent
BASELINE = HERE/"build"/"d0_hot_baseline"
BASELINE_EXE_SHA = "940a4018bcd958af275baa2c6bc3fe636bb144caee84f3147369781399347d0d"
SOURCES = ("pid.py", "d0.py", "d0_guarded.py", "d0_hot.py", "finite_d0.py", "components.py",
           "nonrenewable.py", "d0_sqlite.py", "d0.cpp", "d0.hpp", "d0_main.cpp",
           "test_hot_d0.py", "benchmark_hot_d0.py")


def hashes():
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
            for name in SOURCES if project_file(name).is_file()}


def workloads():
    result = []
    for name, raw, original in cases():
        if name == "finite_fanout":
            continue
        number, labels = encode(raw, limits=Limits(max_depth=0, max_deltas=0))
        values = tuple(original[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
        middle = 2 if name == "chain" else 14 if name == "CRT3_5" else 142 if name == "CRT11_13" else 7
        result.append(dict(name=name, mode="cook", pid=number, values=values,
                           horizons=(0, 1, middle, middle+1, 31, 10**100+23)))
    for name, raw, original, nr in (
        ("DenseF", DENSE_FINITE, {0: 2, 1: 3, 2: 5, 3: 7, 4: 1}, False),
        ("NR_empty", PURE, {0: 5, 1: 9, 2: 8}, True),
        ("NR_shared", CASCADE, {0: 5, 1: 10, 2: 4, 3: 7, 4: 11}, True)):
        number, labels = encode(raw, limits=Limits(max_depth=0) if nr else Limits(max_depth=0, max_deltas=0))
        values = tuple(original[v] for v, _ in sorted(labels.items(), key=lambda item: item[1]))
        result.append(dict(name=name, mode="analyze" if nr else "cook", pid=number,
            values=values, horizons=(0, 1, 2, 7, 31, 101), prezero=labels[3] if name == "DenseF" else None))
    result.append(dict(name="matrix_dense", mode="matrix", matrix=GROWING,
                       values=(2, 3, 5, 7), horizons=(0, 1, 2, 3, 31, 101)))
    return result


def limits(module, case):
    return module.Limits(max_depth=0) if case["mode"] == "analyze" else module.Limits(max_depth=0, max_deltas=0)


def construct(module, case):
    pool = module.Pool()
    if case["mode"] == "matrix":
        return pool, pool.from_matrix(case["matrix"])
    return pool, getattr(pool, case["mode"])(case["pid"], limits(module, case))


def structure(engine, case):
    if case["mode"] == "analyze":
        for part in engine.parts:
            part.solver()
    elif hasattr(engine, "finite_plan"):
        engine.finite_plan()
    if case.get("prezero") is not None:
        engine.first_zero(mask_of(case["values"]), case["prezero"])


def timed(call, loops):
    enabled = gc.isenabled()
    gc.disable()
    try:
        start = time.perf_counter_ns()
        for _ in range(loops):
            result = call()
        return (time.perf_counter_ns()-start)/loops, result
    finally:
        if enabled:
            gc.enable()


def zero_variable(case):
    selected = case.get("prezero")
    return selected if selected is not None else next(i for i, value in enumerate(case["values"]) if value)


def python_measure(args, old_sources):
    old = Isolated(old_sources, "hot_baseline")
    new = Isolated(source_files(), "hot_current")
    rows = []
    try:
        modules = [context.load("d0") for context in (old, new)]
        for case in workloads():
            phase_samples = {name: [[], []] for name in ("compile", "structure", "first_mask", "followup_mask")}
            horizon, engines = case["horizons"][-1], None
            followup = case["values"][:-1]+(0 if case["values"][-1] else 1,)
            for sample in range(args.samples):
                current = [None, None]
                for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    elapsed, pair = timed(lambda: construct(modules[index], case), 1)
                    phase_samples["compile"][index].append(elapsed)
                    pool, engine = current[index] = pair
                    elapsed, _ = timed(lambda: structure(engine, case), 1)
                    phase_samples["structure"][index].append(elapsed)
                    elapsed, answer = timed(lambda: engine.apply(case["values"], horizon), 1)
                    phase_samples["first_mask"][index].append(elapsed)
                    elapsed, following = timed(lambda: engine.apply(followup, horizon), 1)
                    phase_samples["followup_mask"][index].append(elapsed)
                assert current[0][1].apply(case["values"], horizon) == current[1][1].apply(case["values"], horizon)
                assert current[0][1].apply(followup, horizon) == current[1][1].apply(followup, horizon)
                engines = current
            hot = []
            for count in case["horizons"]:
                expected = engines[0][1].apply(case["values"], count)
                assert engines[1][1].apply(case["values"], count) == expected
                observations = [[], []]
                for sample in range(args.samples+1):
                    for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                        ns, answer = timed(lambda: engines[index][1].apply(case["values"], count), args.loops)
                        assert answer == expected
                        if sample:
                            observations[index].append(ns)
                medians = list(map(statistics.median, observations))
                hot.append(dict(T=str(count), baseline_ns=medians[0], current_ns=medians[1],
                                ratio=medians[1]/medians[0], samples_ns=observations))
            zero = None
            if case["mode"] != "matrix":
                variable = zero_variable(case)
                input_value = case["values"] if case["mode"] == "analyze" else mask_of(case["values"])
                operations = [lambda engine=pair[1]: engine.first_zero(input_value, variable) for pair in engines]
                expected = operations[0]()
                assert operations[1]() == expected
                observations = [[], []]
                for sample in range(args.samples+1):
                    for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                        ns, answer = timed(operations[index], args.loops)
                        assert answer == expected
                        if sample:
                            observations[index].append(ns)
                medians = list(map(statistics.median, observations))
                zero = dict(variable=variable, first_zero=expected, baseline_ns=medians[0],
                    current_ns=medians[1], ratio=medians[1]/medians[0], samples_ns=observations,
                    scope="cooked engine takes the precomputed mask; analyzed engine validates the input vector")
            rows.append(dict(name=case["name"], phases={name: dict(baseline_median_ns=statistics.median(samples[0]),
                current_median_ns=statistics.median(samples[1]), samples_ns=samples) for name, samples in phase_samples.items()},
                hot=hot, first_zero_hot=zero, current_inventory=engines[1][0].stats()))
        return dict(method="paired alternating isolated module graphs; baseline source snapshot, no Git revision substituted; compile includes new Pool construction; structure includes optional DenseF first-zero; first/follow-up masks are single cold calls, hot excludes one warmup batch", cases=rows)
    finally:
        old.close()
        new.close()


def native_measure(args):
    affinity, pin = affinity_policy()
    current = Path(os.environ.get("D0_CPP_EXE", HERE/"build"/"d0.exe")).resolve()
    rows = []
    for case in workloads():
        processes = []
        for executable in (args.baseline/"d0.exe", current):
            with patch.dict(os.environ, {"D0_CPP_EXE": str(executable)}):
                native = Native()
            affinity["processes"].append(pin(native.process))
            processes.append(native)
        with processes[0] as old, processes[1] as new:
            handles, compile_wall = [], []
            for native in processes:
                start = time.perf_counter_ns()
                if case["mode"] == "matrix":
                    identifier = native.matrix(case["matrix"])
                else:
                    bounds = "0 - - -" if case["mode"] == "analyze" else "0 0 - -"
                    identifier = native.request(f"{case['mode']} {case['pid']} {bounds}")["id"]
                compile_wall.append(time.perf_counter_ns()-start)
                handles.append(identifier)
            if case.get("prezero") is not None:
                for native, handle in zip(processes, handles):
                    native.request(f"firstzero {handle} {mask_of(case['values'])} {case['prezero']}")
            measurements = []
            for count in case["horizons"]:
                observations, expected = [[], []], None
                command = "benchknown" if case["mode"] == "analyze" else "bench"
                for sample in range(args.samples+1):
                    for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                        result = processes[index].request(f"{command} {handles[index]} {count} {args.native_loops} {len(case['values'])} "+" ".join(map(str, case["values"])))
                        if expected is None:
                            expected = result["values"]
                        assert result["values"] == expected
                        if sample:
                            observations[index].append(result["ns_per_apply"])
                medians = list(map(statistics.median, observations))
                measurements.append(dict(T=str(count), baseline_ns=medians[0], current_ns=medians[1],
                                         ratio=medians[1]/medians[0], samples_ns=observations))
            zero = None
            if case["mode"] != "matrix":
                variable = zero_variable(case)
                bounds = "0 - - -" if case["mode"] == "analyze" else "0 0 - -"
                analysis = [native.request(f"analyze {case['pid']} {bounds}")["id"] for native in processes]
                observations, answers = [[], []], [None, None]
                for sample in range(args.samples+1):
                    for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
                        result = processes[index].request(f"benchfirstzeroknown {analysis[index]} {variable} {args.native_loops} {len(case['values'])} "+" ".join(map(str, case["values"])))
                        answers[index] = result["step"]
                        if sample:
                            observations[index].append(result["ns_per_query"])
                    assert answers[0] == answers[1]
                medians = list(map(statistics.median, observations))
                zero = dict(variable=variable, first_zero=answers[0], baseline_ns=medians[0],
                    current_ns=medians[1], ratio=medians[1]/medians[0], samples_ns=observations,
                    scope="benchfirstzeroknown shared with baseline; includes public input validation and mask, excludes IPC; analysis is prepared after the apply measurements")
            rows.append(dict(name=case["name"], compile_wall_with_IPC_ns=compile_wall,
                             hot=measurements, first_zero_hot=zero, current_stats=new.request("stats")))
    return dict(method="both child processes pinned to the same allowed logical CPU; alternating steady_clock apply loops exclude IPC; cold compile wall measurements include IPC and are labelled separately", affinity=affinity,
                baseline_sha256=hashlib.sha256((args.baseline/"d0.exe").read_bytes()).hexdigest(),
                current_sha256=hashlib.sha256(current.read_bytes()).hexdigest(), cases=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--loops", type=int, default=1000)
    parser.add_argument("--native-loops", type=int, default=10000)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path, default=INFORMATION/"hot_d0_benchmarks.json")
    args = parser.parse_args()
    args.baseline, args.output = args.baseline.resolve(), args.output.resolve()
    if min(args.samples, args.loops, args.native_loops) < 1 or HERE not in args.output.parents:
        parser.error("positive repetition counts and output inside the repository required")
    sources = {name: (args.baseline/(name+".py")).read_bytes() for name in MODULES if (args.baseline/(name+".py")).is_file()}
    baseline_sha = hashlib.sha256((args.baseline/"d0.exe").read_bytes()).hexdigest()
    if baseline_sha != BASELINE_EXE_SHA:
        parser.error("baseline must be the preserved immediate pre-hot stage (SHA940a...)")
    before = hashes()
    report = dict(status="RUNNING", created_utc=datetime.now(timezone.utc).isoformat(),
        python=sys.version, platform=platform.platform(), samples=args.samples, loops=args.loops,
        native_loops=args.native_loops, source_sha256=before,
        baseline=dict(directory=str(args.baseline), executable_sha256=baseline_sha,
                      source_sha256={name+".py": hashlib.sha256(data).hexdigest() for name, data in sources.items()},
                      provenance="Preserved immediate pre-hot-stage source and binary snapshot; not replaced by the older b076 Git commit."),
        python_results=python_measure(args, sources))
    if args.native:
        report["native_results"] = native_measure(args)
    assert hashes() == before, "source changed while benchmark was running"
    report.update(status="PASS", source_sha256_end=hashes(), sources_changed_during_measurement=False)
    payload = json.dumps(report, indent=2)+"\n"
    args.output.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
