"""Reproduce independent integer, Boolean, last-supply and native D0 checks."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import platform
import random
import sqlite3
import sys
import time

import numpy as np

from components import Pending
from d0 import Pool
from finite_d0 import get_plan
from native_test_paths import INFORMATION, project_file
from test_d0_guarded import literal, mask_of, matvec, matrix_tuple
from test_d0_sqlite import Native
from test_finite_d0 import (L0D0, closure, cook_case, first_event_oracle,
                            random_programs, supply_oracle, zero_oracle)


HERE = Path(__file__).resolve().parents[1]
SOURCES = ("pid.py", "d0.py", "d0_guarded.py", "finite_d0.py", "components.py",
           "nonrenewable.py", "d0_sqlite.py", "d0_binary.py", "d0.cpp", "d0.hpp",
           "d0_main.cpp", "test_finite_d0.py", "test_finite_d0_sqlite.py",
           "validate_finite_d0.py")


def hashes():
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest()
            for name in SOURCES if project_file(name).is_file()}


def piecewise_audit(count=10000, seed=2026101819):
    """Independent bit scan of temporary phases, including huge absolute offsets."""
    import nonrenewable as nr
    rng = random.Random(seed)
    def generate():
        start, phases = 0, []
        for _ in range(rng.randrange(1, 5)):
            length = rng.randrange(1, 11)
            mu, period = rng.randrange(7), rng.randrange(1, 9)
            phases.append((start, length, (mu, period, rng.randrange(1 << mu), rng.randrange(1 << period))))
            start += length
        mu, period = rng.randrange(7), rng.randrange(1, 9)
        phases.append((start, None, (mu, period, rng.randrange(1 << mu), rng.randrange(1 << period))))
        return nr._Pieces(phases)
    def bit(guide, time):
        for start, length, part in guide.phases:
            if start <= time and (length is None or time < start+length):
                mu, period, prefix, cycle = part
                offset = time-start
                return bool((prefix >> offset) & 1) if offset < mu else bool((cycle >> ((offset-mu) % period)) & 1)
        raise AssertionError("guide has uncovered time")
    for _ in range(count):
        first, second = generate(), generate()
        upper = rng.choice((None, 0, 1, rng.randrange(150)))
        bound = max(first.phases[-1][0], second.phases[-1][0])+7+math.lcm(first.phases[-1][2][1], second.phases[-1][2][1])
        expected = next((time for time in range(bound) if (upper is None or time < upper)
                         and bit(first, time) and bit(second, time)), None)
        assert nr._intersection(first, second, upper) == expected
        lower = rng.randrange(200)
        expected = next((time for time in range(lower, max(lower, bound)+16) if bit(first, time)), None)
        assert nr._next_positive(first, lower) == expected
        expected = next((time for time in range(bound) if not bit(first, time)), None)
        assert nr._first_false(first) == expected
    huge = 10**100
    first = nr._Pieces(((0, huge, (0, 1, 0, 0)), (huge, None, (0, 3, 0, 4))))
    second = nr._Pieces(((0, huge, (0, 1, 0, 1)), (huge, None, (0, 5, 0, 16))))
    assert nr._intersection(first, second) == huge+14
    assert nr._intersection(first, second, huge+14) is None
    assert nr._next_positive(first, huge-100) == huge+2
    assert nr._first_false(second) == huge
    return dict(status="PASS", seed=seed, random_pairs=count,
        random_comparisons=3*count, huge_offset=str(huge), huge_offset_comparisons=4,
        method="literal bit scan across finite phases and one periodic tail, with no production CRT helper in the oracle")


def audit(args):
    started, initial_hashes = time.perf_counter(), hashes()
    rng = random.Random(args.seed+1)
    report = dict(status="RUNNING", date_utc=datetime.now(timezone.utc).isoformat(),
        seed=args.seed, programs=0, masks=0, literal_queries=0, mask_queries=0,
        matrix_queries=0, first_zero_queries=0, last_supply_queries=0,
        pending_supply_rejections=0, finite_event_queries=0,
        python=sys.version, numpy=np.__version__, platform=platform.platform(),
        sqlite=sqlite3.sqlite_version, source_sha256=initial_hashes,
        method="independent literal unary instruction interpreter; complete finite Boolean orbits for first zero and last positive additions; fixed-point producer closure; no production event or CRT helper in oracle",
        scope="all generated conditional L0-D0 programs, finite transfer chains and cyclic backgrounds; finite-supply queries reject non-certified producers",
        command=[sys.executable, "-B", "validate_finite_d0.py", "--programs", str(args.programs),
                 "--seed", str(args.seed)]+(["--native"] if args.native else [])+
                ["--output", str(args.output.relative_to(HERE))])
    report["piecewise_guides"] = piecewise_audit()
    native = Native() if args.native else None
    if native:
        native.__enter__()
        executable = Path(native.process.args[0])
        report["native"] = dict(executable=str(executable),
            sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
            value_queries=0, mask_queries=0, first_zero_queries=0,
            last_supply_queries=0, finite_event_queries=0)
    try:
        for raw, original in random_programs(args.programs, args.seed):
            engine, program, initial_values, _ = cook_case(raw, original)
            finite, producers = closure(program)
            meta = native.request(f"cook {engine.pid} 0 0 - -") if native else None
            handle = meta["id"] if meta else None
            inputs = (initial_values, tuple(rng.randrange(8) for _ in initial_values),
                      tuple((2**129+v)*rng.randrange(2) for v in range(engine.width)))
            for values in inputs:
                initial = mask_of(values)
                report["masks"] += 1
                for count in (0, 1, 2, 5, 17):
                    expected = literal(program, values, count)
                    assert engine.apply(values, count) == expected
                    assert engine.mask_after(initial, count) == mask_of(expected)
                    assert matvec(matrix_tuple(engine.power_for(initial, count)), values) == expected
                    report["literal_queries"] += 1
                    report["mask_queries"] += 1
                    report["matrix_queries"] += 1
                    if native:
                        assert native.apply(handle, values, count) == expected
                        assert native.request(f"mask {handle} {initial} {count}")["mask"] == mask_of(expected)
                        report["native"]["value_queries"] += 1
                        report["native"]["mask_queries"] += 1
                for variable in range(engine.width):
                    first = zero_oracle(program, initial, variable)
                    assert engine.first_zero(initial, variable) == first
                    report["first_zero_queries"] += 1
                    certified = producers.get(variable, set()) <= set(finite)
                    assert engine.supply_finite(variable) == certified
                    expected_supply = supply_oracle(program, initial, variable)
                    if certified:
                        assert engine.last_supply(initial, variable) == expected_supply
                        report["last_supply_queries"] += 1
                    else:
                        try:
                            engine.last_supply(initial, variable)
                        except Pending:
                            report["pending_supply_rejections"] += 1
                        else:
                            raise AssertionError("infinite producer was falsely certified")
                    if native:
                        assert native.request(f"firstzero {handle} {initial} {variable}")["step"] == first
                        report["native"]["first_zero_queries"] += 1
            # Word IDs preserve syntax when two uniform programs share one matrix.
            analysis = engine.pool.analyze(engine.pid, L0D0)
            native_analysis = native.request(f"analyze {engine.pid} 0 0 - -") if native else None
            for part_index, part in enumerate(analysis.parts):
                local_values = tuple(initial_values[v] for v in part.local_to_global)
                local_mask = mask_of(local_values)
                event_plan = get_plan(part.word)
                for observed in (0, local_mask, (1 << part.word.width)-1):
                    wanted = first_event_oracle(part.word.program, observed)
                    assert (event_plan.first_event(observed) if event_plan else None) == wanted
                    if native:
                        word = native_analysis["parts"][part_index]["word_id"]
                        actual = native.request(f"finiteevent {word} {observed}")["event"]
                        assert (None if actual is None else tuple(actual)) == wanted
                        report["native"]["finite_event_queries"] += 1
                    report["finite_event_queries"] += 1
                local_finite, local_producers = closure(part.word.program)
                for variable in range(part.word.width):
                    certified = local_producers.get(variable, set()) <= set(local_finite)
                    if native:
                        assert native.request(f"supplyfinite {word} {variable}")["finite"] == certified
                        if certified:
                            answer = native.request(f"lastsupply {word} {local_mask} {variable}")["supply"]
                            assert tuple(answer) == supply_oracle(part.word.program, local_mask, variable)
                            report["native"]["last_supply_queries"] += 1
            report["programs"] += 1
    finally:
        if native:
            native.__exit__(None, None, None)
    assert initial_hashes == hashes(), "source changed during audit"
    report.update(status="PASS", elapsed_seconds=time.perf_counter()-started,
                  source_sha256_end=hashes(), sources_changed_during_audit=False)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--programs", type=int, default=300)
    parser.add_argument("--seed", type=int, default=2026102001)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path, default=INFORMATION/"finite_d0_audit.json")
    args = parser.parse_args()
    args.output = args.output.resolve()
    if args.programs < 0 or HERE not in args.output.parents:
        parser.error("nonnegative program count and output inside the repository required")
    report = audit(args)
    payload = json.dumps(report, indent=2)+"\n"
    args.output.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
