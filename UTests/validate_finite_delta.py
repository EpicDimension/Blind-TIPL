"""Reproduce quantitative, Boolean and native finite-delta conformance."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import sys
import time

from d0 import Pool
from native_test_paths import INFORMATION, project_file
from test_d0_sqlite import Native
from test_finite_delta import (L0, cases, certificate, first_event, literal, mask,
                               prepared, random_programs, step, zero_times)


HERE = Path(__file__).resolve().parents[1]
SOURCES = ("pid.py", "d0.py", "components.py", "nonrenewable.py", "finite_d0.py", "finite_delta.py",
           "d0_guarded.py", "d0_hot.py", "d0_sqlite.py", "d0_binary.py", "d0.cpp", "d0.hpp",
           "d0_main.cpp", "test_finite_delta.py", "test_finite_delta_sqlite.py", "validate_finite_delta.py")


def hashes():
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in SOURCES}


def audit(args):
    from finite_delta import closure, numeric_variables
    before, started, rng = hashes(), time.perf_counter(), random.Random(args.seed+1)
    report = dict(status="RUNNING", date_utc=datetime.now(timezone.utc).isoformat(), seed=args.seed,
        programs=0, inputs=0, values=0, first_zeros=0, evaluations=0, first_events=0,
        certificates=0, hybrid_boundaries=0, bounded_positive_events=0, native_comparisons=0,
        source_sha256=before, method=("independent literal min/subtract/add interpreter; least producer closure; "
            "exact-Q/Boolean-complement finite orbit for first zero; first positive delta over the unary shadow"))
    native = Native() if args.native else None
    if native:
        native.__enter__(); executable = Path(native.process.args[0])
        report["native"] = dict(executable=str(executable), sha256=hashlib.sha256(executable.read_bytes()).hexdigest())
    try:
        fixtures = [(raw, original) for _, raw, original in cases()]+list(random_programs(args.programs, args.seed))
        shared = Pool()
        for raw, original in fixtures:
            plan, program, values, _ = prepared(raw, original, shared)
            finite, exact, bounds = certificate(program)
            assert closure(program) == finite and numeric_variables(program) == exact
            assert plan.complete
            report["certificates"] += 1
            meta = native.request(f"analyze {plan.pid} 0 - - -") if native else None
            if native:
                assert meta["complete"]
            inputs = (values, tuple(v*3 for v in values),
                      tuple((2**(129+i)+rng.randrange(8))*bool(v) for i, v in enumerate(values)),
                      tuple(rng.randrange(5) for _ in values))
            for selected in inputs:
                text = f"{len(selected)} "+" ".join(map(str, selected))
                zeros = zero_times(program, selected)
                for count in (0, 1, 2, 5, 17):
                    expected = literal(program, selected, count)
                    assert plan.apply(selected, count) == expected
                    report["values"] += 1
                    if native:
                        assert tuple(native.request(f"applyl0 {meta['id']} {count} {text}")["values"]) == expected
                        report["native_comparisons"] += 1
                for variable, first in enumerate(zeros):
                    assert plan.first_zero(selected, variable) == first
                    report["first_zeros"] += 1
                    for count in (0, 17 if first is None else max(0, first-1), 17 if first is None else first):
                        actual = count if first is None else min(count, first)
                        expected = literal(program, selected, actual)
                        event = plan.evaluate(selected, count, stop_variable=variable)
                        answer = expected, actual, first, first is not None and first <= count
                        assert (event.values, event.steps, event.first_zero, event.terminated) == answer
                        report["evaluations"] += 1
                        if native:
                            event = native.request(f"evaluateknown {meta['id']} {count} {variable} {text}")
                            assert (tuple(event["values"]), event["steps"], event["first_zero"], event["terminated"]) == answer
                            report["native_comparisons"] += 1
                    if native:
                        assert native.request(f"firstzeroknown {meta['id']} {variable} {text}")["step"] == first
                        report["native_comparisons"] += 1
                for index, part in enumerate(plan.parts):
                    if part.family != "delta":
                        continue
                    local = tuple(selected[v] for v in part.local_to_global)
                    expected = first_event(part.word.program, mask(local))
                    assert part.solver().first_event(mask(local)) == expected
                    report["first_events"] += 1
                    if native:
                        event = native.request(f"firstevent {meta['parts'][index]['word_id']} {mask(local)}")["event"]
                        assert (None if event is None else tuple(event)) == expected
                        report["native_comparisons"] += 1
                report["inputs"] += 1
            # Separately verify the exact abstraction and structural firing bounds.
            current, observed = values, {pc: 0 for pc in finite}
            abstract = tuple(v if i in exact else int(bool(v)) for i, v in enumerate(values))
            for _ in range(40):
                current, positive = step(program, current)
                abstract, _ = step(program, abstract, frozenset(exact))
                assert abstract == tuple(v if i in exact else int(bool(v)) for i, v in enumerate(current))
                for pc in positive:
                    if pc in observed:
                        observed[pc] += 1; report["bounded_positive_events"] += 1
                report["hybrid_boundaries"] += 1
            assert all(observed[pc] <= bounds[pc] for pc in finite)
            report["programs"] += 1
        report["pool"] = shared.stats()
        if native:
            report["native"]["counters"] = native.request("stats")
    finally:
        if native:
            native.__exit__(*sys.exc_info())
    assert hashes() == before, "sources changed during audit"
    report.update(status="PASS", elapsed_seconds=time.perf_counter()-started, source_sha256_end=hashes(),
                  sources_changed_during_audit=False)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--programs", type=int, default=600)
    parser.add_argument("--seed", type=int, default=2026102307)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path, default=INFORMATION/"finite_delta_audit.json")
    args = parser.parse_args(); args.output = args.output.resolve()
    if args.programs < 1 or HERE not in args.output.parents:
        parser.error("positive case count and output inside the repository required")
    report = audit(args)
    report["command"] = [sys.executable, "-B", Path(__file__).name, "--programs", str(args.programs),
        "--seed", str(args.seed)]+(["--native"] if args.native else [])
    payload = json.dumps(report, indent=2)+"\n"
    args.output.write_text(payload, encoding="utf-8"); print(payload, end="")


if __name__ == "__main__":
    main()
