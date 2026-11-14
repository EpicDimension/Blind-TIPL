"""Measure D0 cache storage and Python memory on this machine.

All numbers are observations from this run.  Timings and tracemalloc memory
are measured separately; tracing overhead is never included in timing samples.
Temporary databases stay in this project's build directory.
"""

import argparse
from contextlib import closing
import gc
import hashlib
import json
from pathlib import Path
import platform
import random
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc

import numpy as np

from d0 import Pool
from pid import encode


HERE = Path(__file__).resolve().parent
MEMORY_BASELINE = dict(
    source_sha256="1d8a31d277f9e95a155888a22378ee3f5c4af37dbb7f3637c22addd29b2abbb7",
    method="one traced run; 1000 random uint8 matrices per size; Random(7843+size); gc.collect before/after",
    retained_bytes={1: 337784, 2: 1782516, 3: 2238028, 6: 4660380, 8: 2499364},
    distinct_matrices={1: 251, 2: 1000, 3: 1000, 6: 1000, 8: 1000},
    varying_horizon=dict(case="unipotent3", queries=1000, retained_bytes=2182762,
                         matrices=1001, exact_power_entries=1001))


def _tuple_containers(values):
    seen = set()

    def size(value):
        if not isinstance(value, tuple) or id(value) in seen:
            return 0
        seen.add(id(value))
        return sys.getsizeof(value)+sum(size(item) for item in value)

    return sum(size(value) for value in values)


def _unique_shallow(values):
    unique = {id(value): value for value in values}
    return sum(sys.getsizeof(value) for value in unique.values())


def memory_cores(size=2, count=1000):
    """Cold interned operators; no PID, path or vector-result cache is built."""
    rng = random.Random(7843+size)
    gc.collect()
    tracemalloc.start()
    pool = Pool()
    for _ in range(count):
        pool.from_matrix(tuple(tuple(rng.randrange(256) for _ in range(size))
                               for _ in range(size)))
    gc.collect()
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    matrices = list(pool._matrices.values())
    return dict(size=size, requested=count, distinct_matrices=len(matrices),
                retained_bytes=current, peak_bytes=peak,
                bytes_per_matrix=current/max(1, len(matrices)),
                scalar_row_tuple_bytes=_tuple_containers(
                    matrix.scalar_rows for matrix in matrices),
                matrix_key_tuple_bytes=_tuple_containers(pool._matrices),
                coefficient_square_container_bytes=_unique_shallow(
                    matrix.coefficient_squares for matrix in matrices),
                stats=pool.stats())


def memory_horizons(count=1000):
    """Expose retained work for distinct T in finite/closed-form examples."""
    cases = (
        ("period3", ((0, 0, 1), (1, 0, 0), (0, 1, 0))),
        ("unipotent3", ((1, 1, 0), (0, 1, 1), (0, 0, 1))),
        ("unipotent2", ((1, 1), (0, 1))),
    )
    results = []
    for label, matrix in cases:
        gc.collect()
        tracemalloc.start()
        pool = Pool()
        engine = pool.from_matrix(matrix)
        values = tuple(range(2, 2+len(matrix)))
        for horizon in range(2, count+2):
            engine.apply(values, horizon)
        gc.collect()
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        results.append(dict(case=label, queries=count,
                            retained_bytes=current, peak_bytes=peak,
                            exact_power_entries=len(engine.kernel.powers),
                            stats=pool.stats()))
    return results


def timing(operation, samples=7, loops=1000):
    observations = []
    enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(samples):
            start = time.perf_counter_ns()
            for _ in range(loops):
                operation()
            observations.append((time.perf_counter_ns()-start)/loops)
    finally:
        if enabled:
            gc.enable()
    return dict(median_ns=statistics.median(observations),
                minimum_ns=min(observations), samples_ns=observations,
                loops=loops)


def sqlite_workload(pool):
    raw = (((0,), (), (1, 2)), ((1,), (), (0,)), ((2,), (), (0,)))
    pid = encode(raw)[0]
    pool.cook(pid).apply((2, 3, 5), 101)
    cases = (((2, 1, 1), (1, 1, 1), (1, 1, 2)),
             ((1, 2), (3, 4)),
             ((0, 0, 0, 0), (1, 0, 0, 1), (0, 1, 0, 0), (0, 0, 1, 0)))
    engines = []
    for matrix in cases:
        engine = pool.from_matrix(matrix)
        values = tuple(range(2, 2+len(matrix)))
        result = engine.apply(values, 101)
        engine.power(101)
        engine.trajectory(1)
        engine.first_zero(1, 0)
        engines.append((engine, values, result))
    return pid, cases, engines


def database_size(path):
    with closing(sqlite3.connect(path)) as connection:
        objects = connection.execute(
            "SELECT kind,count(*),sum(length(data)),sum(length(hash)) "
            "FROM d0_objects GROUP BY kind ORDER BY kind").fetchall()
        entries = connection.execute(
            "SELECT slot,count(*),sum(length(key)+length(value)) "
            "FROM d0_entries GROUP BY slot ORDER BY slot").fetchall()
        programs = connection.execute("SELECT count(*) FROM d0_programs").fetchone()[0]
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        pages = connection.execute("PRAGMA page_count").fetchone()[0]
    return dict(file_bytes=Path(path).stat().st_size, page_bytes=page_size*pages,
                objects_by_kind=objects, entries_by_slot=entries, programs=programs)


def sqlite_measurements(samples=7, loops=1000):
    build = HERE / "build"
    build.mkdir(exist_ok=True)
    if build.resolve().parent != HERE:
        raise RuntimeError("temporary directory leaves the repository")
    with tempfile.TemporaryDirectory(dir=build, prefix="sqlite benchmark ") as folder:
        folder = Path(folder)
        pool = Pool()
        pid, cases, prepared = sqlite_workload(pool)
        saves, reports = [], []
        for sample in range(samples):
            path = folder / (str(sample)+".sqlite3")
            start = time.perf_counter_ns()
            reports.append(pool.save(path))
            saves.append(time.perf_counter_ns()-start)
        path = folder / "0.sqlite3"
        loads = []
        for _ in range(samples):
            loaded = Pool()
            start = time.perf_counter_ns()
            loaded.load(path)
            loads.append(time.perf_counter_ns()-start)
        engines = []
        for matrix in cases:
            engine = loaded.from_matrix(matrix)
            values = tuple(range(2, 2+len(matrix)))
            engines.append((engine, values))
        before = loaded.stats()
        hot = [timing(lambda e=engine, v=values: e.apply(v, 101), samples, loops)
               for engine, values in engines]
        after = loaded.stats()
        for (_, _, expected), (engine, values) in zip(prepared, engines):
            if engine.apply(values, 101) != expected:
                raise AssertionError("recovered numerical result changed")
        unchanged = timing(lambda: loaded.save(path), samples, 1)
        gc.collect()
        tracemalloc.start()
        recovered = Pool().load(path)
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        # Keep the recovered pool alive through the traced measurement above.
        recovered_stats = recovered.stats()
        return dict(fresh_save_ns=saves, fresh_save_median_ns=statistics.median(saves),
                    fresh_save_reports=reports, reopen_load_ns=loads,
                    reopen_load_median_ns=statistics.median(loads),
                    unchanged_save=unchanged, recovered_hot_apply=hot,
                    recovered_pid_cook=timing(lambda: loaded.cook(pid), samples, loops),
                    hot_successor_computations=after["successor_computations"]-before["successor_computations"],
                    hot_matrix_products=after["matrix_products"]-before["matrix_products"],
                    load_retained_bytes=retained, load_peak_bytes=peak,
                    recovered_stats=recovered_stats, database=database_size(path))


def compare_timing(path):
    """Repeat the exact historical matrices/inputs and retain both samples."""
    previous = json.loads(Path(path).read_text(encoding="utf-8"))
    horizon, loops, samples = previous["horizon"], previous["number"], previous["repeat"]
    cases = {}
    for label, case in previous["cases"].items():
        matrix = tuple(map(tuple, case["matrix"]))
        values = tuple(case["input"])
        engine = Pool().from_matrix(matrix)
        if engine.apply(values, horizon) != tuple(case["output"]):
            raise AssertionError("timing fixture changed")
        after = timing(lambda: engine.apply(values, horizon), samples, loops)
        cold = []
        for _ in range(101):
            start = time.perf_counter_ns()
            fresh = Pool().from_matrix(matrix)
            cold.append(time.perf_counter_ns()-start)
            if fresh.width != len(matrix):
                raise AssertionError("matrix width changed")
        before = case["python"]["warm_fixed_input"]
        cases[label] = dict(matrix=matrix, values=values, horizon=horizon,
                           before_hot=before, after_hot=after,
                           hot_speedup=before["median_ns"]/after["median_ns"],
                           before_factory_ns=case["python_cold_matrix_setup_ns"],
                           after_factory_ns=statistics.median(cold),
                           after_factory_samples_ns=cold)
    return dict(source=str(Path(path).name), before_source_sha256=previous["source_sha256"],
                loops=loops, samples=samples, cases=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--loops", type=int, default=1000)
    parser.add_argument("--memory-only", action="store_true")
    parser.add_argument("--timing-baseline", type=Path)
    arguments = parser.parse_args()
    if min(arguments.count, arguments.samples, arguments.loops) < 1:
        parser.error("--count, --samples and --loops must be positive")
    result = dict(python=sys.version, platform=platform.platform(),
                  numpy=np.__version__,
                  source_sha256={name: hashlib.sha256((HERE/name).read_bytes()).hexdigest()
                                 for name in ("d0.py", "d0_binary.py", "d0_sqlite.py",
                                              "benchmark_cache_d0.py") if (HERE/name).exists()},
                  memory_cores=[memory_cores(size, arguments.count)
                                for size in (1, 2, 3, 6, 8)],
                  memory_horizons=memory_horizons(arguments.count))
    if arguments.count == 1000:
        result["recorded_memory_baseline"] = MEMORY_BASELINE
        result["memory_comparison"] = [dict(
            size=row["size"], before_bytes=MEMORY_BASELINE["retained_bytes"][row["size"]],
            after_bytes=row["retained_bytes"],
            saved_percent=100*(1-row["retained_bytes"]/MEMORY_BASELINE["retained_bytes"][row["size"]]))
            for row in result["memory_cores"]]
        unipotent = next(row for row in result["memory_horizons"] if row["case"] == "unipotent3")
        before = MEMORY_BASELINE["varying_horizon"]["retained_bytes"]
        result["unipotent_horizon_comparison"] = dict(
            queries=1000, before_bytes=before, after_bytes=unipotent["retained_bytes"],
            saved_percent=100*(1-unipotent["retained_bytes"]/before))
    if not arguments.memory_only:
        result["sqlite"] = sqlite_measurements(arguments.samples, arguments.loops)
    if arguments.timing_baseline:
        result["timing_comparison"] = compare_timing(arguments.timing_baseline)
    payload = json.dumps(result, indent=2)+"\n"
    if arguments.output:
        target = arguments.output.resolve()
        if HERE not in target.parents:
            parser.error("--output must stay inside the repository")
        target.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
