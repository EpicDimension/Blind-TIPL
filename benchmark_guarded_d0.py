"""Measure guarded execution and complete-cache recovery on equal knowledge.

Fresh Python processes measure rebuild and recovery independently.  Load timing
includes SQLite, decoding, interning, profiles and graph/view reconstruction.
The diagnostic profile is a separate run; its overhead never enters timings.
Restarting a process does not imply a cold operating-system file cache.
"""
from native_test_paths import INFORMATION, ensure_test_paths, project_file
ensure_test_paths()

import argparse
import cProfile
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import pstats
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc

import numpy as np

from d0 import Pool
from pid import encode
from test_d0_guarded import L0D0, mask_of, remap
from test_d0_guarded_sqlite import CASES, UNIFORM, no_recalculation


HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"


def queries():
    cases = list(CASES)
    repeated = tuple((((0 if i % 2 == 0 else 2),), (1,),
                      ((2 if i % 2 == 0 else 0),)) for i in range(256))
    cases.append((repeated, ((5, 0, 0), (5, 1, 0))))
    independent = tuple(((3*i,), (3*i+1,), (3*i+2,)) for i in range(24))
    cases.append((independent, tuple(tuple(5 if j % 3 == 0 else
                        int((j//3) % 2 == pattern) if j % 3 == 1 else 0
                        for j in range(72)) for pattern in (0, 1))))
    result = []
    for raw, inputs in cases:
        number, labels = encode(raw, limits=L0D0)
        result.append((number, tuple(remap(values, labels) for values in inputs), len(raw)))
    return tuple(result)


def request_all(pool, prepared):
    """Build K without timing fixture encoding, independent oracle or SQL I/O."""
    answers = []
    for number, inputs, _ in prepared:
        engine = pool.cook(number, limits=L0D0)
        for values in inputs:
            mask = mask_of(values)
            engine.matrix_for(mask)
            power = engine.power_for(mask, 31)
            route = engine.trajectory(mask)
            zeros = tuple(engine.first_zero(mask, i) for i in range(engine.width))
            result = tuple(engine.apply(values, 31))
            answers.append((result, tuple(route.states), tuple(route.cycle), route.phase,
                            zeros, tuple(map(int, power.flat))))
    engine = pool.from_matrix(UNIFORM)
    engine.power(31)
    engine.trajectory(1)
    answers.append(tuple(engine.apply((3, 5, 7), 31)))
    return hashlib.sha256(json.dumps(answers, separators=(",", ":")).encode()).hexdigest()


def inventory(pool):
    return dict(stats=pool.stats(),
                symbolic_states=sum(len(f._states) for f in pool._guard_flows.values()),
                aliases=sum(len(f._aliases) for f in pool._guard_flows.values()),
                resolved_faces=sum(len(f._resolved) for f in pool._guard_flows.values()),
                sparse_row_families=len(getattr(pool, "_guard_rows", ())),
                fact_objects=len(getattr(pool, "_guard_facts", ())),
                stored_segment_products=sum(len(f.products) for f in pool._guard_flows.values()))


def knowledge_counts(value):
    result = {name: count for name, count in value.items() if name != "stats"}
    result["owners"] = {name: value["stats"][name] for name in
                         ("matrices", "supports", "nodes", "programs", "prepared", "guarded")}
    return result


def private_memory():
    """Whole-process bytes, including the runtime and native allocations."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize",
            "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
            "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]
    value = Counters()
    value.cb = ctypes.sizeof(value)
    handle = ctypes.windll.kernel32.GetCurrentProcess
    handle.restype = wintypes.HANDLE
    fn = ctypes.windll.psapi.GetProcessMemoryInfo
    fn.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
    if not fn(handle(), ctypes.byref(value), value.cb):
        raise ctypes.WinError()
    return dict(private_bytes=value.PrivateUsage, working_set_bytes=value.WorkingSetSize,
                peak_working_set_bytes=value.PeakWorkingSetSize)


def worker(mode, path):
    prepared = queries()
    gc.collect()
    if mode == "memory":
        process_before = private_memory()
        tracemalloc.start()
        pool = Pool().load(path)
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return dict(retained_traced_bytes=retained, peak_traced_bytes=peak,
                    process_before=process_before, process_after=private_memory(),
                    inventory=inventory(pool))
    pool = Pool()
    start = time.perf_counter_ns()
    if mode == "rebuild":
        signature = request_all(pool, prepared)
    elif mode in ("recover", "first"):
        pool.load(path)
        signature = None
    else:
        raise ValueError(mode)
    elapsed = time.perf_counter_ns()-start
    before = pool.stats()
    known_before = inventory(pool)
    if mode == "first":
        number, inputs, _ = prepared[0]
        first = time.perf_counter_ns()
        answer = pool.cook(number, limits=L0D0).apply(inputs[0], 31)
        first = time.perf_counter_ns()-first
        return dict(load_ns=elapsed, first_answer_ns=first,
                    total_internal_ns=elapsed+first, answer=list(answer), inventory=inventory(pool))
    verify = time.perf_counter_ns()
    check = request_all(pool, prepared)
    validation_ns = time.perf_counter_ns()-verify
    no_recalculation(before, pool.stats())
    if knowledge_counts(known_before) != knowledge_counts(inventory(pool)):
        raise AssertionError("verification added knowledge absent from the snapshot")
    if signature is not None and signature != check:
        raise AssertionError("rebuild was not stable")
    return dict(operation_ns=elapsed, verification_ns=validation_ns,
                signature=check, inventory=inventory(pool))


def fresh_process(mode, path):
    start = time.perf_counter_ns()
    result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                             "--worker", mode, "--path", str(path)],
                            cwd=HERE, text=True, capture_output=True, timeout=120)
    elapsed = time.perf_counter_ns()-start
    if result.returncode:
        raise RuntimeError(result.stderr[-8000:])
    data = json.loads(result.stdout)
    data["process_wall_ns"] = elapsed
    return data


def recovery_diagnostic(path):
    """Account for real SQLite calls and profile Python in a separate run."""
    from unittest.mock import patch
    counters = dict(open_ns=0, execute_ns=0, fetch_ns=0, close_ns=0,
                    executes=0, fetched_rows=0)
    original = sqlite3.connect
    class Cursor:
        def __init__(self, value):
            self.value = value
        def __iter__(self):
            return self
        def __next__(self):
            start = time.perf_counter_ns()
            try:
                value = next(self.value)
            finally:
                counters["fetch_ns"] += time.perf_counter_ns()-start
            counters["fetched_rows"] += 1
            return value
        def fetchone(self):
            start = time.perf_counter_ns()
            value = self.value.fetchone()
            counters["fetch_ns"] += time.perf_counter_ns()-start
            counters["fetched_rows"] += int(value is not None)
            return value
        def fetchall(self):
            start = time.perf_counter_ns()
            values = self.value.fetchall()
            counters["fetch_ns"] += time.perf_counter_ns()-start
            counters["fetched_rows"] += len(values)
            return values
        def __getattr__(self, name):
            return getattr(self.value, name)
    class Connection:
        def __init__(self, *args, **kwargs):
            start = time.perf_counter_ns()
            self.value = original(*args, **kwargs)
            counters["open_ns"] += time.perf_counter_ns()-start
        def execute(self, *args, **kwargs):
            start = time.perf_counter_ns()
            value = self.value.execute(*args, **kwargs)
            counters["execute_ns"] += time.perf_counter_ns()-start
            counters["executes"] += 1
            return Cursor(value)
        def close(self):
            start = time.perf_counter_ns()
            self.value.close()
            counters["close_ns"] += time.perf_counter_ns()-start
        def __getattr__(self, name):
            return getattr(self.value, name)
    profiler = cProfile.Profile()
    with patch.object(sqlite3, "connect", Connection):
        profiler.enable()
        pool = Pool().load(path)
        profiler.disable()
    stats = pstats.Stats(profiler)
    totals, calls = {}, []
    for (filename, line, name), (primitive, total, self_s, cumulative_s, _) in stats.stats.items():
        label = Path(filename).name if filename != "~" else "builtins"
        totals[label] = totals.get(label, 0)+self_s
        calls.append(dict(file=label, line=line, function=name, primitive_calls=primitive,
                          calls=total, self_ns=self_s*1e9, cumulative_ns=cumulative_s*1e9))
    import d0
    import d0_binary
    import d0_guarded
    phases = {}
    for label, operation in (("generic_tree_decode", d0_binary.tree_unpack),
            ("matrix_decode", d0_binary.matrix_unpack),
            ("matrix_decode_intern_profiles", Pool._matrix_from_blob),
            ("numeric_profiles", d0._Matrix.__init__),
            ("numeric_buffers_views", d0._freeze),
            ("guarded_graph_restore_validation", d0_guarded.Flow.restore),
            ("route_views", d0_guarded.Flow._restore_graph),
            ("sparse_row_intern", d0_guarded.Flow._rows),
            ("facts_intern", d0_guarded.Flow._facts)):
        operation = getattr(operation, "__func__", operation)
        code = operation.__code__
        entry = stats.stats.get((code.co_filename, code.co_firstlineno, code.co_name))
        if entry is not None:
            phases[label] = dict(calls=entry[1], self_ns=entry[2]*1e9,
                                 cumulative_ns=entry[3]*1e9)
    return dict(method="separate instrumented run; category self times are disjoint; cumulative function times overlap",
                sqlite_call_accounting=counters,
                module_self_ns={name: value*1e9 for name, value in totals.items()},
                phase_functions=phases,
                top_functions=sorted(calls, key=lambda row: row["cumulative_ns"], reverse=True)[:35],
                inventory=inventory(pool))


def time_hot(operation, samples, loops):
    result = []
    operation()
    for _ in range(samples):
        start = time.perf_counter_ns()
        for _ in range(loops):
            operation()
        result.append((time.perf_counter_ns()-start)/loops)
    return dict(median_ns=statistics.median(result), samples_ns=result, loops=loops)


def native_hot(prepared, samples, loops):
    from test_d0_sqlite import Native
    rows = []
    with Native() as native:
        executable = Path(native.process.args[0])
        binary_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
        for number, inputs, length in prepared:
            handle = native.request(f"cook {number} 0 0 - -")["id"]
            for values in inputs:
                native.apply(handle, values, 31)
                observations = [native.request(f"bench {handle} 31 {loops} {len(values)} "+
                                               " ".join(map(str, values)))
                                for _ in range(samples)]
                rows.append(dict(pid=str(number), instructions=length, mask=str(mask_of(values)),
                                 width=len(values), median_ns=statistics.median(
                                     row["ns_per_apply"] for row in observations), samples=observations))
    return dict(method="C++ steady_clock inside bench command; IPC and JSON excluded",
                executable=str(executable), binary_sha256=binary_hash, cases=rows)


def native_requests(native, prepared):
    answers = []
    for number, inputs, _ in prepared:
        handle = native.request(f"cook {number} 0 0 - -")["id"]
        for values in inputs:
            mask = mask_of(values)
            native.request(f"matrixfor {handle} {mask}")
            matrix = native.request(f"powerfor {handle} {mask} 31")["matrix"]
            route = native.request(f"trajectory {handle} {mask}")
            zeros = tuple(native.request(f"firstzero {handle} {mask} {i}")["step"]
                          for i in range(len(values)))
            answers.append((native.apply(handle, values, 31), tuple(route["states"]),
                            tuple(route["cycle"]), route["phase"], zeros,
                            tuple(value for row in matrix for value in row)))
    handle = native.matrix(UNIFORM)
    native.request(f"power {handle} 31")
    native.request(f"trajectory {handle} 1")
    answers.append(native.apply(handle, (3, 5, 7), 31))
    return hashlib.sha256(json.dumps(answers, separators=(",", ":")).encode()).hexdigest()


def native_recovery(prepared, path, samples):
    from test_d0_sqlite import Native
    with Native() as native:
        signature = native_requests(native, prepared)
        native.request("save "+json.dumps(path.as_posix()))
    rows = dict(rebuild=[], recover=[])
    for _ in range(samples):
        for mode in ("rebuild", "recover"):
            with Native() as native:
                native.request("stats")  # Process/import handshake before timing.
                start = time.perf_counter_ns()
                if mode == "rebuild":
                    check = native_requests(native, prepared)
                else:
                    native.request("load "+json.dumps(path.as_posix()))
                    check = None
                elapsed = time.perf_counter_ns()-start
                before = native.request("stats")
                verified = native_requests(native, prepared)
                after = native.request("stats")
                if verified != signature or check not in (None, signature):
                    raise AssertionError("native recovery lost equal-K answers")
                for name in ("compiles", "successor_computations", "matrix_products",
                             "symbolic_states", "symbolic_advances"):
                    if after[name] != before[name]:
                        raise AssertionError(("native warm", name, before[name], after[name]))
                rows[mode].append(dict(client_observed_ns=elapsed, inventory=before))
    return dict(method="same K, fresh native engines; process handshake excluded, command IPC and JSON included; not a pure engine-time comparison",
                signature=signature, database_bytes=path.stat().st_size, **rows)


def memory_scaling():
    rows = []
    for length in (32, 128, 512, 2048):
        raw = tuple((((0 if i % 2 == 0 else 2),), (1,),
                     ((2 if i % 2 == 0 else 0),)) for i in range(length))
        number, labels = encode(raw, limits=L0D0)
        inputs = (remap((5, 0, 0), labels), remap((5, 1, 0), labels))
        gc.collect()
        tracemalloc.start()
        pool = Pool()
        engine = pool.cook(number, limits=L0D0)
        for values in inputs:
            engine.apply(values, 31)
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rows.append(dict(instructions=length, retained_traced_bytes=retained,
                         peak_traced_bytes=peak, inventory=inventory(pool)))
    return dict(method="two visited faces of repeated readonly guard; fixtures/PID construction excluded; no memory or timing threshold asserted",
                cases=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--loops", type=int, default=1000)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", choices=("rebuild", "recover", "first", "memory"))
    parser.add_argument("--path", type=Path)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker, args.path)))
        return
    if min(args.samples, args.loops) < 1:
        parser.error("samples and loops must be positive")
    BUILD.mkdir(exist_ok=True)
    for source, target in (("d0_benchmarks.json", "d0_before_guard_benchmarks.json"),
                           ("cache_d0_benchmarks.json", "cache_d0_before_guard_benchmarks.json")):
        if (INFORMATION/source).exists() and not (BUILD/target).exists():
            shutil.copyfile(INFORMATION/source, BUILD/target)
    prepared = queries()
    report = dict(python=sys.version, numpy=np.__version__, platform=platform.platform(),
                  source_sha256={name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
                                 for name in ("d0.py", "d0_guarded.py", "d0_sqlite.py",
                                              "d0_binary.py", "d0.cpp", "d0.hpp",
                                              "d0_main.cpp", Path(__file__).name)},
                  method="same K: identical programs, masks, T=31, operators, routes and first-zero queries; encoding excluded",
                  file_cache="fresh processes do not clear the operating-system file cache",
                  fixtures=[dict(pid=str(number), instructions=length, width=len(inputs[0]),
                                 masks=[str(mask_of(v)) for v in inputs])
                            for number, inputs, length in prepared])
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="guard benchmark ") as folder:
        path = Path(folder)/"knowledge.sqlite3"
        pool = Pool()
        signature = request_all(pool, prepared)
        start = time.perf_counter_ns()
        save = pool.save(path)
        report["fresh_save"] = dict(elapsed_ns=time.perf_counter_ns()-start, report=save)
        report["database_bytes"] = path.stat().st_size
        report["expected_signature"] = signature
        report["knowledge"] = inventory(pool)
        report["rebuild"] = []
        report["recover"] = []
        for _ in range(args.samples):
            # Alternate independent fresh-process runs; do not count validation
            # or process launch as pure engine work.
            for mode in ("rebuild", "recover"):
                row = fresh_process(mode, path)
                if row["signature"] != signature:
                    raise AssertionError("recovery and rebuild did not produce equal K answers")
                if knowledge_counts(row["inventory"]) != knowledge_counts(report["knowledge"]):
                    raise AssertionError("recovery and rebuild did not retain the same complete K")
                report[mode].append(row)
        report["rebuild_median_ns"] = statistics.median(row["operation_ns"] for row in report["rebuild"])
        report["recover_median_ns"] = statistics.median(row["operation_ns"] for row in report["recover"])
        report["recovery_speedup_same_knowledge"] = report["rebuild_median_ns"]/report["recover_median_ns"]
        report["first_answer_after_full_recovery"] = [fresh_process("first", path) for _ in range(args.samples)]
        report["recovery_memory"] = fresh_process("memory", path)
        report["instruction_memory_scaling"] = memory_scaling()
        report["recovery_diagnostic"] = recovery_diagnostic(path)
        report["unchanged_save"] = time_hot(lambda: pool.save(path), args.samples, 1)
        report["hot_python"] = []
        for number, inputs, length in prepared:
            engine = pool.cook(number, limits=L0D0)
            for values in inputs:
                report["hot_python"].append(dict(pid=str(number), instructions=length,
                    width=len(values), mask=str(mask_of(values)),
                    **time_hot(lambda e=engine, v=values: e.apply(v, 31), args.samples, args.loops)))
        if args.native:
            report["hot_native"] = native_hot(prepared, args.samples, args.loops)
            report["native_recovery"] = native_recovery(prepared,
                Path(folder)/"native knowledge.sqlite3", args.samples)
    payload = json.dumps(report, indent=2)+"\n"
    if args.output:
        target = args.output.resolve()
        if HERE not in target.parents:
            parser.error("output must stay inside the repository")
        target.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
