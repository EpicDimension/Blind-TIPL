"""Reproducible in-process timings; results are not a universal speed claim.

Final is imported read-only if available alongside this project. Both engines
receive exactly the same matrix, not an integer PID in different namespaces.
The native CLI times its own apply loop, excluding JSON and process startup.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time
import timeit
import tracemalloc

import numpy as np

from d0 import Pool, _dtype
from native_test_paths import INFORMATION, project_file


CASES = {
    "fixed_point": ((0, 0), (1, 1)),
    "nilpotent": ((0, 0, 0), (1, 0, 0), (0, 1, 0)),
    "linear_growth": ((1, 1, 1), (0, 1, 0), (0, 0, 0)),
    "doubling": ((2, 1, 1), (0, 0, 0), (0, 0, 0)),
    "two_live_fibonacci": ((0, 0, 0), (1, 1, 1), (0, 1, 0)),
    "dense_live_three": ((1, 1, 2, 1), (1, 2, 1, 0),
                         (0, 1, 1, 1), (0, 0, 0, 0)),
    "period_three": ((0, 0, 1), (1, 0, 0), (0, 1, 0)),
    "rank_one_four": ((1, 2, 3, 1), (2, 4, 6, 2),
                      (3, 6, 9, 3), (0, 0, 0, 0)),
}

CUBIC_CASES = {
    "dense_three": ((1, 1, 2), (1, 2, 1), (0, 1, 1)),
    "mixed_three": ((2, 1, 1), (1, 0, 1), (1, 1, 1)),
    "unipotent_three": ((1, 1, 0), (0, 1, 1), (0, 0, 1)),
    "period_three": ((0, 0, 1), (1, 0, 0), (0, 1, 0)),
}


def binary_power(matrix, steps):
    """Previous cold binary ladder, retained only as a timing reference."""
    result, bit, remaining = None, 0, steps
    while remaining:
        if bit == len(matrix.squares):
            squared = matrix.squares[-1].product(matrix.squares[-1])
            matrix.squares.append(squared)
            if squared is matrix.squares[-2]:
                result = squared if result is None else result.product(squared)
                break
        if remaining & 1:
            result = matrix.squares[bit] if result is None else result.product(matrix.squares[bit])
        bit += 1
        remaining >>= 1
    return result


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def timing(call, count, repeats):
    samples = [seconds * 1e9 / count for seconds in
               timeit.repeat(call, number=count, repeat=repeats)]
    return dict(median_ns=statistics.median(samples), min_ns=min(samples),
                samples_ns=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--number", type=int, default=10000)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--native", type=Path, default=Path("build/d0.exe"))
    parser.add_argument("--output", type=Path, default=INFORMATION / "d0_benchmarks.json")
    args = parser.parse_args()
    if args.number < 1 or args.repeat < 1:
        parser.error("positive --number and --repeat required")
    base = Path(__file__).resolve().parent
    sys.path.insert(0, str(base.parent))
    try:
        from Final_pid_system import D0 as Final
    except ImportError:
        Final = None
    native_path = args.native.resolve()
    native = subprocess.Popen([str(native_path), "--batch"], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) if native_path.is_file() else None

    def request(command):
        native.stdin.write(command + "\n")
        native.stdin.flush()
        line = native.stdout.readline()
        if not line:
            raise RuntimeError("native benchmark process exited")
        result = json.loads(line)
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    report = dict(python=sys.version, numpy=np.__version__, platform=platform.platform(),
        machine=platform.machine(), processor=os.environ.get("PROCESSOR_IDENTIFIER", platform.processor()),
        number=args.number, repeat=args.repeat, horizon=101,
        method="median of repeated in-process warm apply calls; no input/result memoization",
        final_available=Final is not None, cases={})
    report["cold_cubic_powers"] = {}
    report["matvec_threshold_samples"] = {}
    for width in (3, 4, 6, 8, 12, 16):
        rows = tuple(tuple(2+(i+j) % 3 for j in range(width)) for i in range(width))
        array, vector = np.asarray(rows, dtype=np.uint8), tuple(range(1, width+1))
        sparse = tuple(tuple(enumerate(row)) for row in rows)
        row_sums = tuple(map(sum, rows))

        def scalar():
            return tuple(sum(c*vector[j] for j, c in row) for row in sparse)

        def numpy_checked():
            dtype = _dtype(max(row_sums)*max(vector))
            return tuple(int(v) for v in array.astype(dtype, copy=False) @ np.asarray(vector, dtype=dtype))

        assert scalar() == numpy_checked()
        report["matvec_threshold_samples"][str(width)] = dict(
            scalar=timing(scalar, args.number, args.repeat),
            numpy_checked=timing(numpy_checked, args.number, args.repeat))
    if native:
        report["native"] = dict(path=str(native_path), sha256=digest(native_path))
    try:
        for name, matrix in CASES.items():
            width, horizon = len(matrix), report["horizon"]
            values = tuple(range(1, width+1))
            inputs = [tuple((j+1)*(i+1) for i in range(width)) for j in range(17)]
            engines = {"python": Pool().from_matrix(matrix)}
            if Final is not None:
                engines["final"] = Final.from_matrix(matrix)
            expected = engines["python"].apply(values, horizon)
            result = dict(matrix=matrix, input=values, output=expected)
            for label, engine in engines.items():
                for vector in inputs:
                    assert tuple(engine.apply(vector, horizon)) == engines["python"].apply(vector, horizon)
                fixed = lambda: engine.apply(values, horizon)
                result[label] = dict(warm_fixed_input=timing(fixed, args.number, args.repeat))
                cursor = [0]

                def varied():
                    cursor[0] = (cursor[0]+1) % len(inputs)
                    return engine.apply(inputs[cursor[0]], horizon)

                result[label]["warm_varying_input"] = timing(varied, args.number, args.repeat)
            cold = []
            for _ in range(101):
                start = time.perf_counter_ns()
                fresh = Pool().from_matrix(matrix)
                cold.append(time.perf_counter_ns()-start)
                assert fresh.width == width
            result["python_cold_matrix_setup_ns"] = statistics.median(cold)
            if native:
                handle = request("matrix %d %s" % (width, " ".join(str(v) for row in matrix for v in row)))["id"]
                samples = []
                for _ in range(args.repeat):
                    measured = request("bench %d %d %d %d %s" % (handle, horizon, args.number,
                        width, " ".join(map(str, values))))
                    assert tuple(measured["values"]) == expected
                    samples.append(measured["ns_per_apply"])
                result["cpp_warm_fixed_input"] = dict(median_ns=statistics.median(samples),
                    min_ns=min(samples), samples_ns=samples)
            report["cases"][name] = result
        # Fresh pools for every sample: construction is outside the timer and
        # no coefficient, square or requested exponent has been populated.
        for name, matrix in CUBIC_CASES.items():
            entry = report["cold_cubic_powers"][name] = {}
            handle = request("matrix 3 " + " ".join(str(v) for row in matrix for v in row))["id"] if native else None
            for horizon in (101, 1024, 4096):
                samples = {"binary_reference_ns": [], "optimized_ns": []}
                expected = None
                for _ in range(7):
                    for label in samples:
                        kernel = Pool().from_matrix(matrix).kernel
                        start = time.perf_counter_ns()
                        value = binary_power(kernel, horizon) if label.startswith("binary") else kernel.power(horizon)
                        samples[label].append(time.perf_counter_ns()-start)
                        rows = tuple(tuple(map(int, row)) for row in value.array)
                        if expected is None:
                            expected = rows
                        else:
                            assert rows == expected
                item = {label: statistics.median(times) for label, times in samples.items()}
                item["python_speedup"] = item["binary_reference_ns"]/item["optimized_ns"]
                if native:
                    measured = request("benchpower %d %d 7" % (handle, horizon))
                    assert tuple(tuple(row) for row in measured["matrix"]) == expected
                    item["cpp_cold_power_ns"] = measured["ns_per_power"]
                entry[str(horizon)] = item
        report["source_sha256"] = {name: digest(project_file(name)) for name in (
            "d0.py", "d0.cpp", "d0.hpp", "d0_main.cpp", "benchmark_d0.py")}
        size = 256
        chain = tuple(tuple(int(i == j+1) for j in range(size)) for i in range(size))
        owner = Pool()
        engine = owner.from_matrix(chain)
        tracemalloc.start()
        route = engine.trajectory(1)
        allocated, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        nodes = engine.support.nodes.values()
        segments = {id(node.segment): node.segment for node in nodes if node.distance}
        report["shared_tail_memory"] = dict(width=size, visited=owner.stats()["nodes"],
            prefix_length=len(route.prefix), cycle_length=len(route.cycle),
            prefix_segments=len(segments), stored_prefix_slots=sum(map(len, segments.values())),
            slots_if_each_prefix_copied=size*(size+1)//2,
            traced_retained_bytes=allocated, traced_peak_bytes=peak)
    finally:
        if native:
            native.stdin.close()
            native.wait(timeout=10)
            if native.returncode:
                raise RuntimeError(native.stderr.read())
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for name, case in report["cases"].items():
        new = case["python"]["warm_fixed_input"]["median_ns"]
        old = case.get("final", {}).get("warm_fixed_input", {}).get("median_ns")
        cpp = case.get("cpp_warm_fixed_input", {}).get("median_ns")
        print(name, "Python %.0f ns" % new,
              "Final %.0f ns (%.2fx)" % (old, old/new) if old else "",
              "C++ %.0f ns" % cpp if cpp else "")


if __name__ == "__main__":
    main()
