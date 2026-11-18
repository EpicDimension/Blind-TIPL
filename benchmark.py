"""Compare actual L0 tuple decoding against Final, in alternating batches.

Run with -B. The historical codec is read as a standalone module; its package
and numerical engines are not imported. No neighboring files are written.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import random
import statistics
import sys
import time

from native_test_paths import INFORMATION
from pid import decode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=512)
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.count < 1 or args.rounds < 3:
        parser.error("count must be positive and rounds must be >= 3")
    sys.dont_write_bytecode = True
    baseline = Path(__file__).resolve().parent.parent / "Final_pid_system" / "codec.py"
    spec = importlib.util.spec_from_file_location("final_codec_baseline", baseline)
    final = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(final)
    rng = random.Random(20261017)
    results = []
    for bits in (32, 64, 256, 1024):
        numbers = [rng.getrandbits(bits) | (1 << (bits - 1)) for _ in range(args.count)]
        for n in numbers:
            assert decode(n, max_depth=0) == final.decode(n)
        samples = {"final": [], "new": []}
        for round_number in range(args.rounds):
            order = ("new", "final") if round_number & 1 else ("final", "new")
            for arm in order:
                start = time.perf_counter_ns()
                if arm == "final":
                    for n in numbers:
                        final.decode(n)
                else:
                    for n in numbers:
                        decode(n, max_depth=0)
                samples[arm].append((time.perf_counter_ns() - start) / len(numbers))
        old = statistics.median(samples["final"])
        new = statistics.median(samples["new"])
        results.append({"bits": bits, "programs": len(numbers),
                        "final_ns_per_pid": round(old, 1),
                        "new_ns_per_pid": round(new, 1),
                        "final_over_new": round(old / new, 3),
                        "samples_ns_per_pid": samples})
    report = {"python": platform.python_version(), "platform": platform.platform(),
              "rounds": args.rounds, "seed": 20261017,
              "scope": "L0 unbounded operands, full tuple decoding; GC unchanged",
              "final_sha256": hashlib.sha256(baseline.read_bytes()).hexdigest(),
              "new_sha256": hashlib.sha256(Path(__file__).with_name("pid.py").read_bytes()).hexdigest(),
              "results": results}
    if args.output:
        destination = (args.output if args.output.is_absolute()
                       else Path(__file__).resolve().parent / args.output).resolve()
        if destination.parent not in (Path(__file__).resolve().parent, INFORMATION):
            parser.error("output must be inside the repository")
        destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
