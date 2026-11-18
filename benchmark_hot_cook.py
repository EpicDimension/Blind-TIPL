"""Separate D0 structural cooking from lazy per-mask learning.

Preparation only copies exact sources.  Build the two private harnesses with
the printed commands after preparation, then run the paired benchmark while
other CPU workloads are idle.  No production source is edited by this script.
"""
import argparse
from datetime import datetime, timezone
import gc
import hashlib
import json
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import time
from unittest.mock import patch

from native_test_paths import CODEPP, INFORMATION, project_file

sys.dont_write_bytecode = True
if hasattr(sys, "set_int_max_str_digits"):
    sys.set_int_max_str_digits(0)

HERE = Path(__file__).resolve().parent
PRIVATE = HERE/"build"/"hot_cook"
IMMEDIATE_BASELINE_SHA256 = "940a4018bcd958af275baa2c6bc3fe636bb144caee84f3147369781399347d0d"
MODULES = ("pid", "d0_binary", "d0", "d0_guarded", "d0_sqlite", "components",
           "nonrenewable", "finite_d0", "d0_hot")
CORE = ("d0.cpp", "d0.hpp", "d0_main.cpp", "build.ps1")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(variant, baseline):
    source = baseline if variant == "base" else HERE
    target = PRIVATE/variant
    target.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for name in CORE:
        original = project_file(name) if variant == "current" else source/name
        hashes[name] = digest(original)
        shutil.copyfile(original, target/("production_d0_main.cpp" if name == "d0_main.cpp" else name))
    if variant == "current":
        shutil.copyfile(project_file("build_tools.ps1"), target/"build_tools.ps1")
        for header in CODEPP.iterdir():
            if header.is_file() and header.suffix in (".h", ".hpp", ".inc") and not (target/header.name).exists():
                shutil.copyfile(header, target/header.name)
    for module in MODULES:
        original = project_file(module+".py") if variant == "current" else source/(module+".py")
        if original.is_file():
            hashes[original.name] = digest(original)
            shutil.copyfile(original, target/original.name)
    # Codec sources did not change in the immediate baseline snapshot.  Check
    # this fact against Git before using current copies for either harness.
    for name in ("pid.c", "pid.h"):
        original = project_file(name)
        committed = subprocess.check_output(["git", "show", "HEAD:Codepp/"+name], cwd=HERE)
        if original.read_bytes() != committed:
            raise ValueError("codec differs from HEAD: "+name)
        hashes[name] = digest(original)
        shutil.copyfile(original, target/name)
    shutil.copyfile(project_file("benchmark_hot_cook.cpp"), target/"d0_main.cpp")
    manifest = dict(variant=variant, source_directory=str(source.resolve()),
        source_sha256=hashes, harness_sha256=digest(project_file("benchmark_hot_cook.cpp")),
        script_sha256=digest(Path(__file__)), decoder_checked_identical_to_git_HEAD=True,
        prepared_utc=datetime.now(timezone.utc).isoformat(), compiled=False)
    if variant == "base":
        manifest["immediate_baseline_executable_sha256"] = digest(baseline/"d0.exe")
        if manifest["immediate_baseline_executable_sha256"] != IMMEDIATE_BASELINE_SHA256:
            raise ValueError("unexpected immediate baseline executable")
    (target/"manifest.json").write_text(json.dumps(manifest, indent=2)+"\n")
    command = (".\\build\\hot_cook\\"+variant+"\\build.ps1 -D0 "
               "-OutputName hot-cook-probe.exe")
    print(json.dumps(dict(status="prepared", variant=variant, compiled=False, build_command=command)))


def sources(directory):
    return {name: (directory/(name+".py")).read_bytes() for name in MODULES
            if (directory/(name+".py")).is_file()}


def fixtures():
    from pid import Limits, encode
    limits = Limits(max_depth=0, max_deltas=0)
    result = []
    for length in (8, 128, 1024, 4096):
        for family in ("narrow", "spread"):
            raw = tuple(((0,), (2,), (1,)) if family == "narrow" else
                ((i % 31,), (31,), ((i+1) % 31,)) for i in range(length))
            pid, labels = encode(raw, limits=limits)
            result.append(dict(name=f"{family}_{length}", rows=length, width=len(labels),
                pid=str(pid), repetitions=max(12, min(1000, 8192//length))))
    return result


def learning_fixture():
    from pid import Limits, encode
    rows, initial, cycles, following = [], {0: 13, 1: 7}, [], 2
    for period, residue in ((3, 2), (5, 4)):
        positions = tuple(range(following, following+period))
        scratch = following+period
        following = scratch+1
        rows.append(((positions[0],), (), (scratch,)))
        rows.extend(((positions[i],), (), (positions[(i+1) % period],))
                    for i in range(period-1, 0, -1))
        rows.append(((scratch,), (), (positions[1],)))
        initial.update({v: int(i == (-residue) % period) for i, v in enumerate(positions)})
        initial[scratch] = 0
        cycles.append(positions)
    raw = (((0,), tuple(p[0] for p in cycles), (1,)),)+tuple(rows)
    pid, labels = encode(raw, limits=Limits(max_depth=0, max_deltas=0))
    def mask(values):
        return sum(1 << labels[v] for v, value in values.items() if value)
    masks = [mask(initial)]
    values = dict(initial)
    active = next(i for i, v in enumerate(cycles[0]) if initial[v])
    for i, v in enumerate(cycles[0]):
        values[v] = int(i == (active+1) % len(cycles[0]))
    masks.append(mask(values))
    values = dict(initial)
    values[0] = 0
    masks.append(mask(values))
    values = dict(initial)
    for positions in cycles:
        for v in positions:
            values[v] = int(v == positions[0])
    masks.append(mask(values))
    return str(pid), masks


def native_call(executable, command, pin, policy):
    process = subprocess.Popen([str(executable)], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    policy["processes"].append(pin(process))
    stdout, stderr = process.communicate(command+"\n")
    if process.returncode:
        raise RuntimeError(f"{executable} returned {process.returncode}: {stderr}")
    return json.loads(stdout)


def structural_counts(context, pid, masks):
    module = context.load("d0")
    components, finite = context.load("components"), context.load("finite_d0")
    limits = context.load("pid").Limits(max_depth=0, max_deltas=0)
    stages = []
    with patch.object(finite, "closure", wraps=finite.closure) as closure, \
         patch.object(components, "_split", wraps=components._split) as split, \
         patch.object(module.Pool, "_cook_rows", autospec=True,
                      side_effect=module.Pool._cook_rows) as cook_rows:
        pool = module.Pool()
        engine = pool.cook(int(pid), limits)
        def record(stage):
            stages.append(dict(stage=stage, closure=closure.call_count, split=split.call_count,
                cook_rows=cook_rows.call_count, stats=pool.stats()))
        record("after_cook")
        plan = engine.finite_plan()
        record("after_structure_without_mask")
        answers = []
        for index, mask in enumerate(masks):
            answers.append(plan.first_event(mask))
            record(f"first_mask_{index}")
            assert plan.first_event(mask) == answers[-1]
            record(f"repeated_mask_{index}")
        assert pool.cook(int(pid), limits) is engine
        record("after_recook")
    # Distinct background words may first be prepared by the first mask.  Once
    # the local clocks are learned, additional masks must not redo structure.
    last = [(row["closure"], row["split"], row["cook_rows"]) for row in stages[2:]]
    assert len(set(last)) == 1, last
    return dict(answers=answers, stages=stages)


def python_worker(payload):
    from benchmark_components_regression import Isolated
    contexts = [Isolated(sources(PRIVATE/name), "hot_cook_"+name) for name in ("base", "current")]
    result = []
    enabled = gc.isenabled()
    gc.disable()
    try:
        modules = [context.load("d0") for context in contexts]
        limits = [context.load("pid").Limits(max_depth=0, max_deltas=0) for context in contexts]
        for case in payload["cases"]:
            pid = int(case["pid"])
            # Python calls are longer; keep the total experiment bounded while
            # retaining independent fresh pools for each pure-cook sample.
            repeats = max(4, min(100, case["repetitions"]))
            cold, hot = [[], []], [[], []]
            for sample in range(payload["samples"]+1):
                for variant in ((0, 1) if sample % 2 == 0 else (1, 0)):
                    gc.collect()  # Outside timers; bound cyclic Pool garbage.
                    total = 0
                    for _ in range(repeats):
                        pool = modules[variant].Pool()
                        start = time.perf_counter_ns()
                        engine = pool.cook(pid, limits[variant])
                        total += time.perf_counter_ns()-start
                        assert engine.width == case["width"]
                    pool = modules[variant].Pool()
                    engine = pool.cook(pid, limits[variant])
                    calls = max(100, repeats)
                    start = time.perf_counter_ns()
                    for _ in range(calls):
                        assert pool.cook(pid, limits[variant]) is engine
                    cached = (time.perf_counter_ns()-start)/calls
                    if sample:
                        cold[variant].append(total/repeats)
                        hot[variant].append(cached)
            medians = list(map(statistics.median, cold))
            result.append(dict(name=case["name"], rows=case["rows"], width=case["width"],
                repetitions=repeats, baseline_cold_ns=medians[0], current_cold_ns=medians[1],
                cold_speedup=medians[0]/medians[1], baseline_cook_hit_ns=statistics.median(hot[0]),
                current_cook_hit_ns=statistics.median(hot[1]), cold_samples_ns=cold, hit_samples_ns=hot))
        pid, masks = learning_fixture()
        knowledge = [structural_counts(context, pid, masks) for context in contexts]
        assert knowledge[0]["answers"] == knowledge[1]["answers"]
        return dict(method="pure Pool.cook timing excludes PID parsing and Pool construction; GC disabled; unchanged isolated source graphs", cases=result, learning=knowledge)
    finally:
        if enabled:
            gc.enable()
        for context in contexts:
            context.close()


def run(args):
    from benchmark_finite_d0_focus import affinity_policy
    policy, pin = affinity_policy()
    executables = [PRIVATE/name/"build"/"hot-cook-probe.exe" for name in ("base", "current")]
    manifests = [json.loads((PRIVATE/name/"manifest.json").read_text()) for name in ("base", "current")]
    if not all(path.is_file() for path in executables):
        raise ValueError("build both prepared private harnesses before --run")
    for variant, manifest in zip(("base", "current"), manifests):
        if manifest["harness_sha256"] != digest(PRIVATE/variant/"d0_main.cpp"):
            raise ValueError("prepared harness source changed")
        if manifest["script_sha256"] != digest(Path(__file__)):
            raise ValueError("benchmark script changed after preparation")
    for name, expected in manifests[1]["source_sha256"].items():
        if digest(project_file(name)) != expected:
            raise ValueError("production source changed after final snapshot: "+name)
    cases = fixtures()
    report = dict(status="RUNNING", date_utc=datetime.now(timezone.utc).isoformat(),
        platform=platform.platform(), python=sys.version, samples=args.samples,
        source_snapshots=manifests, benchmark_script_sha256=digest(Path(__file__)),
        harness_sha256=digest(project_file("benchmark_hot_cook.cpp")),
        executable_sha256={str(path.relative_to(HERE)):digest(path) for path in executables},
        method="in-process native steady_clock; PID parse and Engine constructor/destructor excluded from cold cook; cached cook includes Prepared API copy; alternating paired variants; one warm-up sample discarded; IPC excluded", affinity=policy, native_cases=[])
    for case in cases:
        samples = [[], []]
        command = f"cook {case['pid']} {case['repetitions']}"
        for sample in range(args.samples+1):
            for variant in ((0, 1) if sample % 2 == 0 else (1, 0)):
                value = native_call(executables[variant], command, pin, policy)
                assert value["after"]["compiles"] == 1
                assert value["after"]["cook_hits"] == case["repetitions"]
                assert value["before"]["words"] == value["after"]["words"] == 1
                if sample:
                    samples[variant].append(value)
        medians = [statistics.median(row["cold_cook_ns"] for row in rows) for rows in samples]
        hot = [statistics.median(row["hit_cook_ns"] for row in rows) for rows in samples]
        row = {name:value for name,value in case.items() if name != "pid"}
        row.update(baseline_cold_ns=medians[0], current_cold_ns=medians[1],
            cold_speedup=medians[0]/medians[1], baseline_cook_hit_ns=hot[0],
            current_cook_hit_ns=hot[1], samples=samples)
        report["native_cases"].append(row)
    pid, masks = learning_fixture()
    report["native_learning"] = [native_call(path, f"learn {pid} 10000 "+" ".join(map(str,masks)), pin, policy) for path in executables]
    for row in report["native_learning"]:
        assert row["after_cook"]["compiles"] == 1 and row["after_cook"]["finite_plans"] == 0
        assert row["after_structure"]["finite_plans"] == 1
        for item in row["masks"]:
            assert item["after_first"]["compiles"] == item["after_repeat"]["compiles"] == 1
            assert item["after_first"]["finite_plans"] == item["after_repeat"]["finite_plans"] == 1
            assert item["after_first"]["event_searches"] == item["after_repeat"]["event_searches"]
        assert row["after_recook"]["compiles"] == 1
    assert [row["event"] for row in report["native_learning"][0]["masks"]] == [row["event"] for row in report["native_learning"][1]["masks"]]
    if not args.native_only:
        payload = dict(samples=args.samples, cases=cases)
        process = subprocess.Popen([sys.executable, "-B", str(Path(__file__)), "--python-worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        policy["processes"].append(pin(process))
        stdout, stderr = process.communicate(json.dumps(payload))
        if process.returncode:
            raise RuntimeError(f"Python worker returned {process.returncode}: {stderr}")
        report["python_cook"] = json.loads(stdout)
    for name, expected in manifests[1]["source_sha256"].items():
        if digest(project_file(name)) != expected:
            raise ValueError("production source changed during benchmark: "+name)
    report["status"] = "PASS"
    args.output.write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps(dict(status="PASS", report=str(args.output), native_cases=len(cases), python=not args.native_only)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare-base", action="store_true")
    action.add_argument("--prepare-current", action="store_true")
    action.add_argument("--run", action="store_true")
    action.add_argument("--python-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--baseline-dir", type=Path, default=HERE/"build"/"d0_hot_baseline")
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--native-only", action="store_true")
    parser.add_argument("--output", type=Path, default=INFORMATION/"hot_d0_cook_benchmarks.json")
    args = parser.parse_args()
    if args.prepare_base:
        prepare("base", args.baseline_dir)
    elif args.prepare_current:
        prepare("current", args.baseline_dir)
    elif args.python_worker:
        print(json.dumps(python_worker(json.load(sys.stdin))))
    else:
        run(args)


if __name__ == "__main__":
    main()
