"""Measure independent component execution and complete snapshot recovery.

Encoding fixtures is outside every measured interval.  Recovery and rebuild
must reach the same retained knowledge K, including explicit child links,
partially explored guarded DAGs, powers and pending words.  Validation is timed
separately.  A fresh process does not imply a cold operating-system file cache.
"""
from native_test_paths import ensure_test_paths, project_file
ensure_test_paths()

import argparse
import gc
import hashlib
import json
from pathlib import Path
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc

import numpy as np

from benchmark_guarded_d0 import private_memory, recovery_diagnostic, time_hot
from d0 import Pool
from test_d0_sqlite import Native
from test_l0_components import (L0, mask_of, normalized, project, remap)
from test_l0_sqlite import no_new_knowledge, projection_result, requests


HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"


def workloads():
    """Stable cases: no external implementation or random timing fixture."""
    result = []
    for name, (number, limits, values, children) in zip(
            ("mixed", "shared_readonly", "independent_periods", "three_child_clocks"), requests()):
        inputs = (values, tuple(0 if i % 3 == 0 else v for i, v in enumerate(values)))
        result.append(dict(name=name, pid=number, limits=limits, inputs=inputs,
                           children=3 if children else 0))
    for count in (1, 8, 32):
        for guarded in (False, True):
            raw = tuple(row for i in range(count) for row in (
                ((3*i,), (999,) if guarded else (), (3*i+2,)),
                ((3*i+1,), (999,) if guarded else (), (3*i,)),
                ((3*i+2,), (999,) if guarded else (), (3*i+1,))))
            number, _, labels = normalized(raw)
            same = {v: 0 if v % 3 == 2 else 3 if v % 3 == 0 else 7
                    for v in labels if v != 999}
            distinct = {v: (v//3)+same[v] for v in same}
            if guarded:
                same[999] = distinct[999] = 1
            result.append(dict(name=f"{count}_{'guarded' if guarded else 'uniform'}_repeated",
                               pid=number, limits=L0,
                               inputs=(remap(same, labels), remap(distinct, labels)), children=0))
    # Different syntax, equal operators.  The numeric operator, local layout
    # and input decide same-query reuse; no dictionary of old inputs persists.
    raw = tuple(((v,), (), ()) for v in range(32) for _ in range(v+1))
    number, _, labels = normalized(raw)
    result.append(dict(name="32_distinct_erasers", pid=number, limits=L0,
                       inputs=(remap((7,)*32, labels), remap(tuple(range(1, 33)), labels)),
                       children=0))
    return tuple(result)


def plans_for(pool, spec, values):
    plan = pool.analyze(spec["pid"], limits=spec["limits"])
    yield plan, values
    for _ in range(spec["children"]):
        index = next(i for i, part in enumerate(plan.parts) if part.family == "call")
        child = plan.child(index, 0)
        values, plan = child.project(values), child.analysis
        yield plan, values


def run_knowledge(pool, prepared):
    answers = []
    for spec in prepared:
        for values in spec["inputs"]:
            for plan, local in plans_for(pool, spec, values):
                answer = [projection_result(plan.apply_d0(local, 31))]
                for part in plan.parts:
                    if part.family != "D0":
                        continue
                    engine = part.prepare()
                    selected = project(local, part.local_to_global)
                    mask = mask_of(selected)
                    power = engine.power_for(mask, 31)
                    route = engine.trajectory(mask)
                    universe = engine.universe(mask)
                    initial, cycle = universe.initial_matrix, universe.cycle_matrix
                    zeros = tuple(engine.first_zero(mask, i) for i in part.word.owned)
                    answer.append((tuple(part.local_to_global), tuple(map(int, power.flat)),
                                   tuple(route.states), tuple(route.cycle), route.phase, zeros,
                                   tuple(map(int, initial.flat)), tuple(map(int, cycle.flat))))
                answers.append(answer)
    return hashlib.sha256(json.dumps(answers, separators=(",", ":")).encode()).hexdigest()


def inventory(pool):
    return dict(stats=pool.stats(),
                word_kinds={str(kind): sum(word.kind == kind for word in pool._words.values())
                            for kind in (5, 6, 8)},
                prepared_words=sum(word.prepared is not None for word in pool._words.values()),
                pending_words=sum(word.family != "D0" for word in pool._words.values()),
                child_links=len(pool._child_plans),
                route_coordinates=sum(len(recipe.routes) for recipe in pool._recipes.values()),
                guarded_states=sum(len(flow._states) for flow in pool._guard_flows.values()),
                resolved_faces=sum(len(flow._resolved) for flow in pool._guard_flows.values()),
                segment_products=sum(len(flow.products) for flow in pool._guard_flows.values()))


def durable_counts(data):
    return {**{k: v for k, v in data.items() if k != "stats"},
            "owners": {name: data["stats"][name] for name in
                       ("matrices", "supports", "nodes", "programs", "prepared", "guarded",
                        "words", "recipes", "analyses", "child_plans")}}


def worker(mode, path):
    prepared = workloads()
    gc.collect()
    if mode == "memory":
        before = private_memory()
        tracemalloc.start()
        pool = Pool().load(path)
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return dict(retained_traced_bytes=retained, peak_traced_bytes=peak,
                    process_before=before, process_after=private_memory(), inventory=inventory(pool))
    pool = Pool()
    start = time.perf_counter_ns()
    if mode == "rebuild":
        signature = run_knowledge(pool, prepared)
    else:
        pool.load(path)
        signature = None
    elapsed = time.perf_counter_ns()-start
    if mode == "first":
        spec = prepared[0]
        first = time.perf_counter_ns()
        answer = projection_result(pool.analyze(spec["pid"], limits=spec["limits"]).apply_d0(
                                   spec["inputs"][0], 31))
        first = time.perf_counter_ns()-first
        return dict(load_ns=elapsed, first_answer_ns=first, total_internal_ns=elapsed+first,
                    answer=answer, inventory=inventory(pool))
    before = pool.stats()
    counts = inventory(pool)
    start = time.perf_counter_ns()
    check = run_knowledge(pool, prepared)
    validation = time.perf_counter_ns()-start
    no_new_knowledge(before, pool.stats())
    if durable_counts(counts) != durable_counts(inventory(pool)):
        raise AssertionError("warm verification changed complete K")
    if signature is not None and signature != check:
        raise AssertionError("unstable rebuild")
    return dict(operation_ns=elapsed, verification_ns=validation, signature=check,
                inventory=counts)


def fresh_process(mode, path):
    start = time.perf_counter_ns()
    result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                             "--worker", mode, "--path", str(path)], cwd=HERE,
                            capture_output=True, text=True, timeout=180)
    if result.returncode:
        raise RuntimeError(result.stderr[-10000:])
    data = json.loads(result.stdout)
    data["process_wall_ns"] = time.perf_counter_ns()-start
    return data


def python_hot(prepared, samples, loops):
    rows = []
    for spec in prepared:
        pool = Pool()
        for values in spec["inputs"]:
            plan = pool.analyze(spec["pid"], limits=spec["limits"])
            plan.apply_d0(values, 31)
            row = dict(name=spec["name"], width=plan.width, components=len(plan.parts),
                       complete=plan.complete, mask=str(mask_of(values)),
                       parent_partial=time_hot(lambda: plan.apply_d0(values, 31), samples, loops))
            if plan.complete:
                # Same global input/operator.  This is a current direct-D0
                # control, not a historical benchmark or a synthetic estimate.
                direct = pool.cook(spec["pid"], limits=spec["limits"])
                expected = direct.apply(values, 31)
                if tuple(plan.apply(values, 31)) != expected:
                    raise AssertionError("decomposition changed full output")
                row["parent_full"] = time_hot(lambda: plan.apply(values, 31), samples, loops)
                row["direct_current_d0"] = time_hot(lambda: direct.apply(values, 31), samples, loops)
            for part in plan.parts:
                if part.family == "D0":
                    engine, local = part.prepare(), project(values, part.local_to_global)
                    row["one_local_child"] = time_hot(lambda: engine.apply(local, 31), samples, loops)
                    break
            rows.append(row)
    return rows


def retained_scaling():
    rows = []
    for count in (1, 8, 32, 128):
        raw = tuple(((3*i,), (9999,), (3*i+1,)) for i in range(count)) + (
            ((10000, 10001), (9999,), (10002,)),)
        number, _, labels = normalized(raw)
        values = remap({v: int(v == 9999) or 5 for v in labels}, labels)
        gc.collect()
        tracemalloc.start()
        pool = Pool()
        plan = pool.analyze(number, limits=L0)
        plan.apply_d0(values, 31)
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rows.append(dict(components=len(plan.parts), width=plan.width,
                         retained_traced_bytes=retained, peak_traced_bytes=peak,
                         inventory=inventory(pool)))
    return dict(method="fresh pools strongly retain all words/recipes/flows/operators; fixtures excluded; tracemalloc separate from time",
                cases=rows)


def command_for(spec):
    return "analyze "+str(spec["pid"])+(" 0 - - -" if spec["limits"] == L0 else "")


def native_plans(native, spec, values):
    command = command_for(spec)
    meta = native.request(command)
    yield meta, values, command
    for _ in range(spec["children"]):
        index = next(i for i, part in enumerate(meta["parts"]) if part["family"] == "call")
        command = f"child {meta['id']} {index} 0"
        meta = native.request(command)
        values = project(values, meta["map"])
        yield meta, values, command


def native_knowledge(native, prepared):
    answers = []
    for spec in prepared:
        for values in spec["inputs"]:
            for meta, local, refresh in native_plans(native, spec, values):
                output = native.request(f"applyd0 {meta['id']} 31 {len(local)} "+" ".join(map(str, local)))
                meta = native.request(refresh)
                answer = [(output["indices"], output["values"], output["width"], 31, output["complete"])]
                for part in meta["parts"]:
                    if part["family"] != "D0":
                        continue
                    handle = part["prepared_id"]
                    selected = project(local, part["map"])
                    mask = mask_of(selected)
                    power = native.request(f"powerfor {handle} {mask} 31")["matrix"]
                    route = native.request(f"trajectory {handle} {mask}")
                    initial = native.request(f"initial {handle} {mask}")["matrix"]
                    cycle = native.request(f"cycle {handle} {mask}")["matrix"]
                    zeros = tuple(native.request(f"firstzero {handle} {mask} {i}")["step"]
                                  for i in part["owned_local"])
                    answer.append((part["map"], tuple(v for row in power for v in row),
                                   route["states"], route["cycle"], route["phase"], zeros,
                                   tuple(v for row in initial for v in row), tuple(v for row in cycle for v in row)))
                answers.append(answer)
    return hashlib.sha256(json.dumps(answers, separators=(",", ":")).encode()).hexdigest()


def native_hot(prepared, samples, loops):
    rows = []
    with Native() as native:
        executable = Path(native.process.args[0])
        for spec in prepared:
            for values in spec["inputs"]:
                meta = native.request(command_for(spec))
                native.request(f"applyd0 {meta['id']} 31 {len(values)} "+" ".join(map(str, values)))
                observations = [native.request(f"benchd0 {meta['id']} 31 {loops} {len(values)} "+
                                                " ".join(map(str, values))) for _ in range(samples)]
                row = dict(name=spec["name"], width=len(values), components=len(meta["parts"]),
                           mask=str(mask_of(values)), partial=observations,
                           median_partial_ns=statistics.median(v["ns_per_apply"] for v in observations))
                if meta["complete"]:
                    row["full"] = [native.request(f"benchl0 {meta['id']} 31 {loops} {len(values)} "+
                                                  " ".join(map(str, values))) for _ in range(samples)]
                    handle = native.request("cook "+str(spec["pid"])+" 0 - - -")["id"]
                    row["direct_current_d0"] = [native.request(f"bench {handle} 31 {loops} {len(values)} "+
                                                               " ".join(map(str, values))) for _ in range(samples)]
                rows.append(row)
    return dict(method="native steady_clock inside benchd0/benchl0/bench; parsing, JSON and IPC excluded",
                executable=str(executable), binary_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                cases=rows)


def native_recovery(prepared, path, samples):
    with Native() as native:
        signature = native_knowledge(native, prepared)
        native.request("save "+json.dumps(path.as_posix()))
    rows = {"rebuild": [], "recover": []}
    for _ in range(samples):
        for mode in ("rebuild", "recover"):
            with Native() as native:
                native.request("stats")
                start = time.perf_counter_ns()
                if mode == "rebuild":
                    check = native_knowledge(native, prepared)
                else:
                    native.request("load "+json.dumps(path.as_posix()))
                    check = signature
                elapsed = time.perf_counter_ns()-start
                before = native.request("stats")
                verified = native_knowledge(native, prepared)
                after = native.request("stats")
                for name in ("compiles", "successor_computations", "matrix_products", "symbolic_states", "symbolic_advances"):
                    if before[name] != after[name]:
                        raise AssertionError((name, before[name], after[name]))
                if check != signature or verified != signature:
                    raise AssertionError("native same-K mismatch")
                rows[mode].append(dict(client_observed_ns=elapsed, inventory=before))
    return dict(method="equal public K in fresh native processes; handshake excluded; JSON/IPC included, so not pure engine timing",
                signature=signature, database_bytes=path.stat().st_size, **rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--loops", type=int, default=3000)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", choices=("rebuild", "recover", "first", "memory"))
    parser.add_argument("--path", type=Path)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker, args.path)))
        return
    if min(args.samples, args.loops) < 1:
        parser.error("samples/loops must be positive")
    BUILD.mkdir(exist_ok=True)
    prepared = workloads()
    report = dict(python=sys.version, numpy=np.__version__, platform=platform.platform(),
        method="same K: full recipes, source namespaces, child links, pending words, visited faces, paths, powers and first-zero queries; PID encoding excluded",
        file_cache="fresh processes do not flush the operating-system file cache",
        source_sha256={name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in (
            "d0.py", "components.py", "d0_guarded.py", "d0_sqlite.py", "d0_binary.py", "pid.py",
            "d0.cpp", "d0.hpp", "d0_main.cpp", Path(__file__).name)},
        fixtures=[dict(name=s["name"], pid=str(s["pid"]), width=len(s["inputs"][0]),
                       source_limits=None if s["limits"] is None else repr(s["limits"]),
                       inputs=[list(v) for v in s["inputs"]], child_depth=s["children"])
                  for s in prepared])
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="component benchmark ") as folder:
        path = Path(folder)/"full knowledge.sqlite3"
        pool = Pool()
        signature = run_knowledge(pool, prepared)
        start = time.perf_counter_ns()
        saved = pool.save(path)
        report["fresh_save"] = dict(elapsed_ns=time.perf_counter_ns()-start, report=saved)
        report["database_bytes"] = path.stat().st_size
        report["expected_signature"], report["knowledge"] = signature, inventory(pool)
        for mode in ("rebuild", "recover"):
            report[mode] = []
        for _ in range(args.samples):
            for mode in ("rebuild", "recover"):
                row = fresh_process(mode, path)
                if row["signature"] != signature or durable_counts(row["inventory"]) != durable_counts(report["knowledge"]):
                    raise AssertionError("fresh process did not recover/rebuild the same complete K")
                report[mode].append(row)
        for mode in ("rebuild", "recover"):
            report[mode+"_median_ns"] = statistics.median(row["operation_ns"] for row in report[mode])
        report["recovery_speedup_same_knowledge"] = report["rebuild_median_ns"]/report["recover_median_ns"]
        report["first_answer_after_full_recovery"] = [fresh_process("first", path) for _ in range(args.samples)]
        report["recovery_memory"] = fresh_process("memory", path)
        report["retained_memory_scaling"] = retained_scaling()
        report["recovery_diagnostic"] = recovery_diagnostic(path)
        report["recovery_diagnostic"]["component_inventory"] = inventory(Pool().load(path))
        report["unchanged_save"] = time_hot(lambda: pool.save(path), args.samples, 1)
        report["hot_python"] = python_hot(prepared, args.samples, args.loops)
        if args.native:
            report["hot_native"] = native_hot(prepared, args.samples, args.loops)
            report["native_recovery"] = native_recovery(prepared, Path(folder)/"native knowledge.sqlite3", args.samples)
    report["source_sha256_end"] = {
        name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
        for name in report["source_sha256"]}
    report["sources_changed_during_measurement"] = [
        name for name, value in report["source_sha256"].items()
        if value != report["source_sha256_end"][name]]
    report["native_provenance"] = ("Executable SHA256 is measured independently. Source hashes describe "
        "the working files at start/end; compiled-source identity additionally requires the matching build log.")
    payload = json.dumps(report, indent=2)+"\n"
    if args.output:
        target = args.output.resolve()
        if HERE not in target.parents:
            parser.error("output must stay in the repository")
        target.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
