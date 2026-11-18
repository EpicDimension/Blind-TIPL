"""Independent random integer/Boolean audit of rectangular D0 transients."""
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
from test_d0_guarded import literal, mask_of, matvec, matrix_tuple
from test_d0_sqlite import Native
from test_finite_d0 import cook_case, random_programs, zero_oracle
from test_hot_d0 import matrix_zeros, power_oracle, rectangular_oracle


HERE = Path(__file__).resolve().parents[1]
SOURCES = ("pid.py", "d0.py", "d0_guarded.py", "d0_hot.py", "finite_d0.py", "components.py",
           "nonrenewable.py", "d0_sqlite.py", "d0.cpp", "d0.hpp", "d0_main.cpp",
           "test_hot_d0.py", "test_hot_d0_sqlite.py", "validate_hot_d0.py")


def hashes():
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in SOURCES}


def audit(args):
    rng, before, started = random.Random(args.seed), hashes(), time.perf_counter()
    report = dict(status="RUNNING", date_utc=datetime.now(timezone.utc).isoformat(),
        seed=args.seed, matrices=0, programs=0, masks=0, value_queries=0,
        mask_queries=0, first_zero_queries=0, rectangular_profiles=0,
        native_queries=0, source_sha256=before,
        method="plain integer matrix products and exhaustive finite Boolean orbits; independent literal conditional instruction interpreter; no optimized matrix, finite event, or CRT helper in the oracles")
    native = Native() if args.native else None
    if native:
        native.__enter__()
        executable = Path(native.process.args[0])
        report["native"] = dict(executable=str(executable), sha256=hashlib.sha256(executable.read_bytes()).hexdigest())
    try:
        for _ in range(args.matrices):
            width = rng.randrange(1, 7)
            matrix = tuple(tuple(rng.randrange(4) if rng.randrange(3) == 0 else 0
                                 for _ in range(width)) for _ in range(width))
            pool = Pool(); engine = pool.from_matrix(matrix)
            k, active, prefix, core = rectangular_oracle(matrix)
            horizons = sorted({0, 1, max(0, k-1), k, k+1, 5, 17})
            powers = {count: power_oracle(matrix, count) for count in horizons}
            masks = range(1 << width) if width <= 4 else sorted({0, (1 << width)-1} |
                {rng.randrange(1 << width) for _ in range(10)})
            handle = native.matrix(matrix) if native else None
            for initial in masks:
                values = tuple((2**129+i)*int(bool(initial & (1 << i))) for i in range(width))
                for count in horizons:
                    expected = matvec(powers[count], values)
                    assert engine.apply(values, count) == expected, (matrix, initial, count)
                    assert engine.mask_after(initial, count) == mask_of(expected)
                    report["value_queries"] += 1; report["mask_queries"] += 1
                    if native:
                        assert native.apply(handle, values, count) == expected
                        assert native.request(f"mask {handle} {initial} {count}")["mask"] == mask_of(expected)
                        report["native_queries"] += 2
                for variable in range(width):
                    expected = matrix_zeros(matrix, initial, variable)
                    assert engine.first_zero(initial, variable) == expected
                    report["first_zero_queries"] += 1
                    if native:
                        assert native.request(f"firstzero {handle} {initial} {variable}")["step"] == expected
                        report["native_queries"] += 1
                report["masks"] += 1
            for stored in pool._matrices.values():
                profile = stored.transient
                if profile is None or profile[3] is None:
                    continue
                a, indices, rectangular, permanent = rectangular_oracle(matrix_tuple(stored.array))
                assert profile[:2] == (a, indices)
                if indices:
                    assert matrix_tuple(profile[2].array) == permanent
                    assert tuple(tuple(dict(row).get(j, 0) for j in range(stored.size))
                                 for row in profile[3]) == rectangular
                else:
                    assert profile[2:] == (None, ())
                report["rectangular_profiles"] += 1
            report["matrices"] += 1
        for raw, original in random_programs(args.programs, args.seed+1):
            engine, program, original_values, _ = cook_case(raw, original)
            handle = native.request(f"cook {engine.pid} 0 0 - -")["id"] if native else None
            inputs = (original_values, tuple(rng.randrange(4) for _ in original_values),
                      tuple((2**129+i)*rng.randrange(2) for i in range(engine.width)))
            for values in inputs:
                initial = mask_of(values)
                for count in (0, 1, 2, 3, 7, 17):
                    expected = literal(program, values, count)
                    assert engine.apply(values, count) == expected
                    assert engine.mask_after(initial, count) == mask_of(expected)
                    report["value_queries"] += 1; report["mask_queries"] += 1
                    if native:
                        assert native.apply(handle, values, count) == expected
                        assert native.request(f"mask {handle} {initial} {count}")["mask"] == mask_of(expected)
                        report["native_queries"] += 2
                for variable in range(engine.width):
                    expected = zero_oracle(program, initial, variable)
                    assert engine.first_zero(initial, variable) == expected
                    report["first_zero_queries"] += 1
                    if native:
                        assert native.request(f"firstzero {handle} {initial} {variable}")["step"] == expected
                        report["native_queries"] += 1
                report["masks"] += 1
            report["programs"] += 1
    finally:
        if native:
            native.__exit__(*sys.exc_info())
    assert hashes() == before, "sources changed during audit"
    report.update(status="PASS", elapsed_seconds=time.perf_counter()-started,
                  source_sha256_end=hashes(), sources_changed_during_audit=False)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrices", type=int, default=240)
    parser.add_argument("--programs", type=int, default=160)
    parser.add_argument("--seed", type=int, default=2026102107)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path, default=INFORMATION/"hot_d0_audit.json")
    args = parser.parse_args(); args.output = args.output.resolve()
    if min(args.matrices, args.programs) < 1 or HERE not in args.output.parents:
        parser.error("positive case counts and output inside the repository required")
    report = audit(args)
    report["command"] = [sys.executable, "-B", Path(__file__).name, "--matrices", str(args.matrices),
        "--programs", str(args.programs), "--seed", str(args.seed)]+(["--native"] if args.native else [])
    payload = json.dumps(report, indent=2)+"\n"
    args.output.write_text(payload, encoding="utf-8"); print(payload, end="")


if __name__ == "__main__":
    main()
