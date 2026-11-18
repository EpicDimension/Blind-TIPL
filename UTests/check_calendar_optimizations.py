"""Validate calendar-only changes against already compiled native variants."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

import check_finite_delta as previous
from native_test_paths import INFORMATION, UTESTS, project_file, source_directories


HERE = Path(__file__).resolve().parents[1]


def sources():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for directory in source_directories()
            for pattern in ("*.py", "*.cpp", "*.hpp", "*.c", "*.h")
            for p in directory.glob(pattern)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for variant in ("msvc", "clang", "nosqlite", "asan"):
        parser.add_argument("--"+variant, type=Path)
    parser.add_argument("--output", type=Path, default=INFORMATION/"calendar_optimizations_validation.json")
    args = parser.parse_args()
    os.chdir(HERE)
    before = sources()
    report = dict(format="pid-calendar-validation-v1", status="RUNNING",
                  baseline_commit="605401a", created_utc=datetime.now(timezone.utc).isoformat(),
                  python=sys.version, source_sha256=before, runs=[],
                  scope="Existing coverage only; enumeration and SQLite wire format unchanged",
                  asan_exclusions_reason="Pre-existing Windows Clang exception-unwind failure; "
                      "controlled-error paths are checked by ordinary MSVC and Clang suites")
    for name in ("pid.py", "pid.c", "pid.h", "FORMAT.md"):
        if project_file(name).read_bytes() != subprocess.check_output(
                ["git", "show", f"605401a:{name}"], cwd=HERE):
            raise AssertionError("enumeration changed")
    for variant in ("msvc", "clang", "nosqlite", "asan"):
        executable = getattr(args, variant)
        if executable is None:
            continue
        executable = executable.resolve(strict=True)
        os.environ["D0_CPP_EXE"] = str(executable)
        if variant != "nosqlite":
            suite = unittest.defaultTestLoader.discover(str(UTESTS), pattern="test*.py", top_level_dir=str(UTESTS))
        else:
            names = list(previous.NO_SQLITE if variant == "nosqlite" else previous.NATIVE)
            # These modules contain both Python and native calendar checks;
            # none requires SQLite except its explicitly named persistence test.
            for name in ("test_calendar_optimizations", "test_calendar_cpp"):
                if (UTESTS/(name+".py")).is_file():
                    names.append(name)
            suite = unittest.defaultTestLoader.loadTestsFromNames(names)
        loaded = list(previous.previous.flatten(suite))
        excluded = (set(previous.ASAN_EXCLUDED) | {
            "test_runtime_optimizations.RuntimeOptimizationTests.test_native_rejects_corrupt_scatter_descriptor_atomically",
            "test_scatter_d0.NativeScatterTests.test_descriptor_edge_cases_rejected_by_both_backends",
        }) if variant == "asan" else set()
        tests = [test for test in loaded if test.id() not in excluded]
        if variant == "nosqlite":
            tests = [test for test in tests if "sqlite" not in test.id().lower()]
        log = HERE/"build"/("calendar_"+variant+"_suite.log")
        start = time.perf_counter()
        with log.open("w", encoding="utf-8") as stream:
            result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.TestSuite(tests))
        row = dict(variant=variant, executable=str(executable.relative_to(HERE)),
                   binary_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                   tests=result.testsRun, seconds=time.perf_counter()-start,
                   success=result.wasSuccessful(), failures=len(result.failures), errors=len(result.errors),
                   skipped=[(test.id(), why) for test, why in result.skipped],
                   excluded_ids=sorted(excluded & {test.id() for test in loaded}),
                   log=str(log.relative_to(HERE)))
        report["runs"].append(row)
        report["sources_changed_during_run"] = sources() != before
        report["status"] = ("PASS" if all(r["success"] for r in report["runs"])
                            and not report["sources_changed_during_run"] else "FAIL")
        args.output.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
        print(f"{variant}: {row['tests']} tests; success={row['success']}; {row['seconds']:.2f}s", flush=True)
        if not result.wasSuccessful():
            print(log.read_text(encoding="utf-8"))
            raise SystemExit(1)
    if not report["runs"]:
        parser.error("select at least one already compiled native variant")
    if report["sources_changed_during_run"]:
        raise AssertionError("sources changed during validation")


if __name__ == "__main__":
    main()
