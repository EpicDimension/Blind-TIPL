"""Long paired repetitions of the existing NR/chain/uniform workloads."""
from native_test_paths import INFORMATION, ensure_test_paths
ensure_test_paths()

import argparse
import ctypes
from datetime import datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time

import benchmark_finite_d0 as benchmark
import d0
from test_d0_guarded import mask_of


HERE = Path(__file__).resolve().parent


def affinity_policy():
    """Choose one allowed logical CPU; only new native subprocesses are pinned."""
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.GetProcessAffinityMask.argtypes = (ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t))
        kernel.GetProcessAffinityMask.restype = ctypes.c_int
        kernel.SetProcessAffinityMask.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
        kernel.SetProcessAffinityMask.restype = ctypes.c_int
        def masks(handle):
            allowed, system = ctypes.c_size_t(), ctypes.c_size_t()
            if not kernel.GetProcessAffinityMask(handle, ctypes.byref(allowed), ctypes.byref(system)):
                raise ctypes.WinError(ctypes.get_last_error())
            return allowed.value, system.value
        parent, system = masks(kernel.GetCurrentProcess())
        selected = parent & -parent
        if not selected:
            raise RuntimeError("parent process has no allowed affinity bit")
        def pin(process):
            handle = ctypes.c_void_p(int(process._handle))
            before, _ = masks(handle)
            if not before & selected:
                raise RuntimeError("selected logical CPU is unavailable to native child")
            if not kernel.SetProcessAffinityMask(handle, selected):
                raise ctypes.WinError(ctypes.get_last_error())
            after, _ = masks(handle)
            if after != selected:
                raise RuntimeError("native child affinity did not match requested mask")
            return dict(pid=process.pid, executable=process.args[0],
                        before_mask=hex(before), selected_mask=hex(selected), after_mask=hex(after))
        return dict(enabled=True, mechanism="Win32 SetProcessAffinityMask",
                    parent_allowed_mask=hex(parent), system_mask=hex(system),
                    selected_mask=hex(selected), logical_cpu=selected.bit_length()-1,
                    python_parent_pinned=False, processes=[]), pin
    if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
        parent = sorted(os.sched_getaffinity(0))
        selected = parent[0]
        def pin(process):
            before = sorted(os.sched_getaffinity(process.pid))
            os.sched_setaffinity(process.pid, {selected})
            after = sorted(os.sched_getaffinity(process.pid))
            if after != [selected]:
                raise RuntimeError("native child affinity did not match requested CPU")
            return dict(pid=process.pid, executable=process.args[0], before=before, after=after)
        return dict(enabled=True, mechanism="sched_setaffinity", parent_allowed=parent,
                    logical_cpu=selected, python_parent_pinned=False, processes=[]), pin
    raise RuntimeError("--pin-native is unsupported on this platform")


def prefix_probe(samples, loops):
    case = next(case for case in benchmark.fixtures() if case["name"] == "finite_CRT_11_13")
    pool, engine = benchmark.construct(d0, case)
    values, count = case["values"], case["count"]
    expected = engine.apply(values, count)
    factorized_nodes = pool.stats()["nodes"]
    operator = engine.finite_plan().power(mask_of(values), count)
    assert operator.dot(values) == expected
    direct_dot_nodes = pool.stats()["nodes"]
    selected = pool.from_matrix(operator.array.tolist())
    assert selected.apply(values, 1) == expected
    nodes = pool.stats()["nodes"]
    operations = (lambda: engine.apply(values, count), lambda: operator.dot(values), lambda: selected.apply(values, 1))
    observations = [[], [], []]
    for sample in range(samples):
        for index in (tuple(range(3)) if sample % 2 == 0 else (2, 1, 0)):
            enabled = gc.isenabled()
            gc.disable()
            try:
                start = time.perf_counter_ns()
                for _ in range(loops):
                    result = operations[index]()
                observations[index].append((time.perf_counter_ns()-start)/loops)
            finally:
                if enabled:
                    gc.enable()
            assert result == expected
    assert pool.stats()["nodes"] == nodes
    medians = list(map(statistics.median, observations))
    return dict(case=case["name"], repetitions=loops, samples=samples,
        factorized_apply_ns=medians[0], caller_held_matrix_dot_ns=medians[1],
        caller_prepared_uniform_apply_ns=medians[2], samples_ns=observations,
        factorized_discovered_nodes=factorized_nodes, direct_dot_discovered_nodes=direct_dot_nodes,
        prepared_uniform_discovered_nodes=nodes, extra_nodes_from_prepared_uniform=nodes-direct_dot_nodes,
        scope="Cost probe for one repeated T and one mask; caller explicitly prepares and holds a full matrix valid on that face. Direct dot adds no joint orbit and excludes public input validation. Preparing a standalone uniform engine includes public validation but may materialize an additional joint support orbit; this is measured separately. No automatic query-matrix cache or persistence slot is added.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-native", type=Path, default=HERE/"build"/"finite_d0_baseline"/"d0.exe")
    parser.add_argument("--output", type=Path, default=INFORMATION/"finite_d0_focus_benchmarks.json")
    parser.add_argument("--pin-native", action="store_true",
                        help="pin every new native child to the same allowed logical CPU")
    args = parser.parse_args()
    args.output = args.output.resolve()
    if HERE not in args.output.parents:
        parser.error("output must stay inside the repository")
    before = benchmark.source_hashes()
    before[Path(__file__).name] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    native_class = benchmark.Native
    affinity = dict(enabled=False, python_parent_pinned=False, processes=[])
    if args.pin_native:
        affinity, pin = affinity_policy()
        def create_native():
            native = native_class()
            try:
                affinity["processes"].append(pin(native.process))
            except BaseException:
                native.process.terminate()
                native.process.communicate(timeout=30)
                raise
            return native
        benchmark.Native = create_native
    original = benchmark.fixtures
    cases = [case for case in original() if case["name"] in ("finite_chain", "NR_empty_background", "NR_shared_sources")]
    benchmark.fixtures = lambda: cases
    try:
        try:
            native = benchmark.native_paired(args.baseline_native.resolve(), 11, 100000)
        finally:
            benchmark.fixtures = original
        report = dict(status="PASS", created_utc=datetime.now(timezone.utc).isoformat(), source_sha256=before,
            command=[sys.executable, "-B", "benchmark_finite_d0_focus.py", "--baseline-native",
                     str(args.baseline_native.resolve()), "--output", str(args.output)]+(["--pin-native"] if args.pin_native else []),
            method="No additional program cases; longer alternating batches for three existing chain/NR fixtures, all existing 8x17 uniform input pairs, and a caller-held full-matrix cost probe.",
            native_focus=native,
            native_uniform=benchmark.native_uniform(args.baseline_native.resolve(), 7, 10000),
            python_prefix_probe=prefix_probe(7, 10000), native_affinity=affinity)
    finally:
        benchmark.Native = native_class
    earlier = HERE/"build"/"finite_d0_focus_before_warm_return.json"
    if earlier.is_file():
        previous = json.loads(earlier.read_text())
        report["before_warm_return_reference"] = dict(
            scope="Earlier long focus sample from this work session before the native exact/NEVER return moved before temporary allocations; intermediate full report stays in ignored build/.",
            file_sha256=hashlib.sha256(earlier.read_bytes()).hexdigest(),
            source_sha256=previous["source_sha256"],
            binary_sha256=previous["native_focus"]["current_sha256"],
            native_cases=previous["native_focus"]["cases"],
            native_uniform_geomean=previous["native_uniform"]["geomean_ratio_current_over_baseline"])
    after = benchmark.source_hashes()
    after[Path(__file__).name] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    assert before == after, "source changed during focus measurements"
    report.update(source_sha256_end=after, sources_changed_during_measurement=False)
    payload = json.dumps(report, indent=2)+"\n"
    args.output.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
