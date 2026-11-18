"""Run final finite-delta conformance against four already-built variants."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import unittest

import check_hot_d0 as previous
from native_test_paths import INFORMATION, UTESTS


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE/"build"
NATIVE = previous.NATIVE+("test_finite_delta.NativeFiniteDeltaTests", "test_finite_delta_sqlite")
NO_SQLITE = previous.NO_SQLITE+("test_finite_delta.NativeFiniteDeltaTests",)
ASAN_EXCLUDED = previous.ASAN_EXCLUDED+(
    "test_finite_delta_sqlite.NativeFiniteDeltaSQLiteTests.test_native_rejects_each_corruption_without_poisoning_empty_engine",)


def main():
    os.chdir(HERE)
    before = previous.sources()
    report = dict(format="pid-finite-delta-validation-v1", status="RUNNING",
        created_utc=datetime.now(timezone.utc).isoformat(), python=sys.version,
        platform=platform.platform(), source_sha256=before, runs=[],
        baseline_commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=HERE).decode().strip(),
        scope="flat components with every delta in the least all-source producer closure; cyclic resource families remain pending; D0 and strict irreplenishable dispatch preserved",
        asan_instrumentation_disabled=False,
        asan_exclusions_reason="Windows Clang19 exception-unwind instrumentation defect reproduced in prior validation; intentional native throws covered by MSVC and ordinary Clang; the new malformed finite-delta snapshot is the same controlled-throw path",
        binaries=[previous.fingerprint(previous.validation_binary(name)) for name in
                  ("d0.exe", "d0-clang.exe", "d0-asan.exe", "d0-nosqlite.exe")],
        codec_git_diff=subprocess.check_output(["git", "diff", "--", "pid.py", "Codepp/pid.c", "Codepp/pid.h", "Documents/FORMAT.md"], cwd=HERE).decode())
    if report["codec_git_diff"]:
        raise AssertionError("enumeration files changed")
    for variant in ("msvc", "clang", "asan", "nosqlite"):
        executable = previous.validation_binary("d0.exe" if variant == "msvc" else "d0-"+variant+".exe")
        os.environ["D0_CPP_EXE"] = str(executable)
        suite = (unittest.defaultTestLoader.discover(str(UTESTS), pattern="test*.py", top_level_dir=str(UTESTS)) if variant == "msvc" else
                 unittest.defaultTestLoader.loadTestsFromNames(NO_SQLITE if variant == "nosqlite" else NATIVE))
        loaded = list(previous.flatten(suite))
        excluded = set(ASAN_EXCLUDED) if variant == "asan" else set()
        if not excluded <= {test.id() for test in loaded}:
            raise AssertionError("an ASAN exclusion was renamed")
        tests = [test for test in loaded if test.id() not in excluded]
        log = BUILD/("finite_delta_"+variant+"_tests.log")
        start = time.perf_counter()
        with log.open("w", encoding="utf-8") as stream:
            result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.TestSuite(tests))
        row = dict(variant=variant, tests=result.testsRun, seconds=time.perf_counter()-start,
            failures=len(result.failures), errors=len(result.errors), success=result.wasSuccessful(),
            skipped=[(test.id(), reason) for test, reason in result.skipped],
            excluded_ids=sorted(excluded), selected_ids=[test.id() for test in tests], log=previous.fingerprint(log))
        report["runs"].append(row)
        reproduction = BUILD/"finite_delta_asan_reproduction.json"
        if reproduction.exists():
            report["asan_finite_delta_reproduction"] = json.loads(reproduction.read_text(encoding="utf-8"))
        report["source_sha256_end"] = previous.sources()
        report["sources_changed_during_run"] = before != report["source_sha256_end"]
        report["status"] = "PASS" if all(r["success"] for r in report["runs"]) and not report["sources_changed_during_run"] else "FAIL"
        (INFORMATION/"finite_delta_validation.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
        print(f"{variant}: {row['tests']} tests, {row['failures']} failures, {row['errors']} errors, {row['seconds']:.3f}s", flush=True)
        if not result.wasSuccessful():
            print(log.read_text(encoding="utf-8")); raise SystemExit(1)
    if report["sources_changed_during_run"]:
        raise AssertionError("source changed during conformance run")


if __name__ == "__main__":
    main()
