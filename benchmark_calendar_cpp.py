"""Paired native calendar benchmark; command transport is outside hot timings.

Example:
  python -B benchmark_calendar_cpp.py --baseline build/d0-calendar-baseline.exe --current build/d0-calendar-dev.exe

Cold cooking uses fresh native Engines inside benchanalyze. The calendar CSR is
lazy and excluded from cooking; working-set readings include the process/heap.
All outputs remain below this project's build directory by default.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import statistics
import subprocess

from benchmark_runtime_optimizations import process_memory
from benchmark_finite_d0_focus import affinity_policy
from native_test_paths import project_file
from pid import Limits, encode

HERE = Path(__file__).resolve().parent
L0 = Limits(max_depth=0)


def cases(sizes):
    for n in sizes:
        delta = tuple(((2*i, 2*i+1), (), (2*n,)) for i in range(n))
        yield "sparse_NR", delta, {**{2*i+1: 999 for i in range(n)}, 0: 123}, 1, 0
        yield "dense_NR", delta, {i: 999+i for i in range(2*n)}, 1, 0
        forward = tuple(((i,), (), (i+1,)) for i in range(n))+(((n, n+1), (), (n+2,)),)
        yield "forward", forward, {0: 123, n+1: 999}, 1, 0
        reverse = (((0, 1), (), (2,)),)+tuple(((v,), (), (0 if v == 3 else v-1,)) for v in range(3, n+3))
        yield "reverse", reverse, {1: 999, n+2: 123}, n+1, n+2


class Native:
    def __init__(self, executable):
        self.process = subprocess.Popen([str(executable), "--batch"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="ascii")

    def request(self, text):
        self.process.stdin.write(text+"\n"); self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("Native process stopped: "+text[:120])
        result = json.loads(line)
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    def close(self):
        self.process.stdin.close(); self.process.stdin = None
        output, error = self.process.communicate(timeout=30)
        if output or error or self.process.returncode:
            raise RuntimeError((self.process.returncode, output, error))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=HERE/"build"/"d0-calendar-baseline.exe")
    parser.add_argument("--current", type=Path, default=HERE/"build"/"d0-calendar-dev.exe")
    parser.add_argument("--rows", type=int, nargs="+", default=(64, 128, 256))
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--loops", type=int, default=4000)
    parser.add_argument("--zero-loops", type=int, default=2000)
    parser.add_argument("--cook-loops", type=int, default=20)
    parser.add_argument("--pin-native", action="store_true")
    parser.add_argument("--output", type=Path, default=HERE/"build"/"calendar_cpp_benchmarks.json")
    args = parser.parse_args()
    executables = [args.baseline.resolve(), args.current.resolve()]
    report = {"baseline_commit": "605401a", "utc": datetime.now(timezone.utc).isoformat(),
              "source_sha256": {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
                                for name in ("d0.cpp", "d0.hpp", "benchmark_calendar_cpp.py")},
              "executables": [{"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                               for p in executables], "parameters": vars(args).copy(), "cases": []}
    report["parameters"] = {k: str(v) if isinstance(v, Path) else v for k, v in report["parameters"].items()}
    pin = None
    report["native_affinity"] = dict(enabled=False)
    if args.pin_native:
        report["native_affinity"], pin = affinity_policy()
    for name, raw, original, horizon, stop in cases(args.rows):
        number, labels = encode(raw, limits=L0)
        values = tuple(original.get(v, 0) for v, _ in sorted(labels.items(), key=lambda p: p[1]))
        encoded = str(len(values))+" "+" ".join(map(str, values))
        processes, handles, before, warm, answers = [], [], [], [], []
        readings = {name: [[], []] for name in ("apply", "first_zero", "cook")}
        try:
            for executable in executables:
                native = Native(executable); processes.append(native)
                if pin is not None:
                    report["native_affinity"]["processes"].append(pin(native.process))
                analysis = native.request(f"analyze {number} 0 - - -")
                assert analysis["complete"]
                handles.append(analysis["id"]); before.append(process_memory(native.process))
                result = native.request(f"applyl0 {analysis['id']} {horizon} {encoded}")
                zero = native.request(f"firstzeroknown {analysis['id']} {labels[stop]} {encoded}")
                answers.append((result, zero)); warm.append(process_memory(native.process))
            assert answers[0] == answers[1], name
            retained = [n.request("stats") for n in processes]
            for sample in range(args.samples):
                for index in ((0, 1) if sample%2 == 0 else (1, 0)):
                    native, handle = processes[index], handles[index]
                    result = native.request(f"benchl0 {handle} {horizon} {args.loops} {encoded}")
                    assert result["values"] == answers[index][0]["values"]
                    readings["apply"][index].append(result["ns_per_apply"])
                    result = native.request(f"benchfirstzeroknown {handle} {labels[stop]} {args.zero_loops} {encoded}")
                    assert result["step"] == answers[index][1]["step"]
                    readings["first_zero"][index].append(result["ns_per_query"])
                    result = native.request(f"benchanalyze {number} {args.cook_loops}")
                    readings["cook"][index].append(result["ns_per_analyze"])
            stable = ("words", "recipes", "matrices", "supports", "nodes", "compiles", "word_compiles",
                      "finite_delta_operators", "finite_delta_projections", "finite_delta_endpoints")
            after = [n.request("stats") for n in processes]
            for index in range(2):
                assert all(retained[index][k] == after[index][k] for k in stable)
            row = {"name": name, "rows": len(raw), "width": len(values), "horizon": horizon,
                   "memory_cooked": before, "memory_warm": warm,
                   "memory_after_bench": [process_memory(n.process) for n in processes]}
            for operation, samples in readings.items():
                medians = list(map(statistics.median, samples))
                row[operation] = {"median_ns": medians, "ratio": medians[1]/medians[0], "samples_ns": samples}
            report["cases"].append(row)
            print(name, len(raw), {op: round(row[op]["ratio"], 4) for op in readings}, flush=True)
        finally:
            for native in processes:
                native.close()
    args.output.parent.mkdir(exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2)+"\n")


if __name__ == "__main__":
    main()
