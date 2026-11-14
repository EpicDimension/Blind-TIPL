"""Measure exact GMP allocations separately from C++ allocation payloads.

Windows: python -B benchmark_calendar_memory.py
Builds isolated baseline/current probes below build/calendar_memory. The hooks
count requested bytes, excluding allocator headers; this is not a RSS measure.
"""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

from pid import Limits, encode


HERE = Path(__file__).resolve().parent
WORK = HERE/"build"/"calendar_memory"
FILES = ("pid.c", "pid.h", "d0.cpp", "d0.hpp", "build.ps1")


def main():
    sys.dont_write_bytecode = True
    commit = subprocess.check_output(["git", "rev-parse", "605401a"], cwd=HERE).decode().strip()
    for version in ("baseline", "current"):
        folder = WORK/version
        folder.mkdir(parents=True, exist_ok=True)
        for name in FILES:
            data = (subprocess.check_output(["git", "show", commit+":"+name], cwd=HERE)
                    if version == "baseline" else (HERE/name).read_bytes())
            (folder/name).write_bytes(data)
        shutil.copyfile(HERE/"benchmark_calendar_memory.cpp", folder/"d0_main.cpp")
        subprocess.run(["pwsh", "-NoProfile", "-File", str(folder/"build.ps1"),
                        "-D0", "-OutputName", "calmem.exe"], check=True, cwd=HERE)
    commands = []
    for rows in (4, 64, 128):
        raw = tuple(((2*i, 2*i+1), (), (2*rows,)) for i in range(rows))
        number, labels = encode(raw, limits=Limits(max_depth=0))
        for density in ("sparse", "dense"):
            flags = {2*i+1: 2 for i in range(rows)}
            flags.update({2*i: 1 for i in range(rows) if density == "dense" or i == 0})
            vector = [flags.get(v, 0) for v, _ in sorted(labels.items(), key=lambda p: p[1])]
            for bits in (4096, 262144):
                commands.append(f"delta_{rows}_{density} {bits} {number} {len(vector)} "+
                                " ".join(map(str, vector)))
    report = dict(format="pid-calendar-memory-v1", baseline_commit=commit,
                  utc=datetime.now(timezone.utc).isoformat(),
                  scope="T=1 after analysis/input construction, followed by an identical warm query",
                  measurement="GMP allocator hooks and global operator new requested payloads; "
                              "excludes allocator headers and does not measure process RSS",
                  harness_sha256=hashlib.sha256((HERE/"benchmark_calendar_memory.cpp").read_bytes()).hexdigest(),
                  cases={})
    for version in ("baseline", "current"):
        folder = WORK/version
        binary = folder/"build"/"calmem.exe"
        result = subprocess.run([str(binary)], input="\n".join(commands)+"\n",
                                text=True, capture_output=True, check=True, cwd=folder)
        (folder/"measurements.jsonl").write_text(result.stdout)
        report["cases"][version] = [json.loads(line) for line in result.stdout.splitlines()]
        report[version] = dict(source_sha256=hashlib.sha256((folder/"d0.cpp").read_bytes()).hexdigest(),
                               binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest())
    for old, new in zip(report["cases"]["baseline"], report["cases"]["current"]):
        assert (old["name"], old["bits"], old["query"]) == (new["name"], new["bits"], new["query"])
        print(old["name"], old["bits"], old["query"], "GMP peak",
              old["gmp"]["peak_above_before"], new["gmp"]["peak_above_before"])
    (HERE/"calendar_memory_benchmarks.json").write_text(json.dumps(report, indent=2)+"\n")


if __name__ == "__main__":
    main()
