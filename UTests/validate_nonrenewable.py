"""Reproduce independent literal/resource/periodic checks; no historical engine."""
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
import platform
import random
import sqlite3
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

import numpy as np

from components import Pending
from d0 import Pool
from native_test_paths import INFORMATION, project_file
import nonrenewable
from test_d0_guarded_sqlite import cached_product_only
from test_d0_sqlite import Native
from test_nonrenewable import (L0, background, first_event, literal, mask, periodic_case,
                               periodic_expected, prepared, random_programs,
                               sources_never_target, zero_times)
from test_nonrenewable_sqlite import durable


HERE = Path(__file__).resolve().parents[1]
SOURCES = ("pid.py", "d0.py", "components.py", "d0_guarded.py", "d0_binary.py",
           "d0_sqlite.py", "nonrenewable.py", "test_nonrenewable.py",
           "test_nonrenewable_sqlite.py", "validate_nonrenewable.py")


def hashes():
    return {name: hashlib.sha256(project_file(name).read_bytes()).hexdigest() for name in SOURCES}


def audit(args):
    started, initial_hashes = perf_counter(), hashes()
    rng = random.Random(args.seed+1)
    report = dict(status="RUNNING", date_utc=datetime.now(timezone.utc).isoformat(), seed=args.seed,
        programs=0, literal_queries=0, first_zero_queries=0, event_queries=0,
        background_embeddings=0, pending_rejections=0, unsafe_programs=0,
        sqlite_roundtrips=0, source_sha256=initial_hashes,
        python=sys.version, numpy=np.__version__, platform=platform.platform(), sqlite=sqlite3.sqlite_version,
        method="independent instruction interpreter; finite U-quantity/non-U-bit first-zero abstraction; independent CUT event scan; no production jumps in either oracle",
        scope="flat nonrenewable programs and genuinely renewable pending siblings; native math optional; full snapshot recovery checked in Python",
        command=[sys.executable, "-B", "validate_nonrenewable.py", "--programs", str(args.programs),
                 "--unsafe-programs", str(args.unsafe_programs), "--seed", str(args.seed)]+
                 (["--native"] if args.native else [])+["--output", str(args.output.relative_to(HERE))])
    native = Native() if args.native else None
    if native is not None:
        native.__enter__()
        executable = Path(native.process.args[0])
        report["native"] = dict(executable=str(executable), binary_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                                value_queries=0, event_queries=0, first_zero_queries=0)
    try:
        with tempfile.TemporaryDirectory(dir=HERE/"build", prefix="nonrenewable audit ") as folder:
            path = Path(folder)/"snapshot.sqlite3"
            for trial, (raw, original) in enumerate(random_programs(args.seed, args.programs)):
                pool = Pool()
                plan, program, values, _ = prepared(raw, original, pool)
                assert plan.complete and sources_never_target(program) is not None
                native_meta = native.request(f"analyze {plan.pid} 0 - - -") if native else None
                if native_meta is not None:
                    assert native_meta["complete"]
                inputs = (values, tuple(int(bool(value)) for value in values),
                          tuple(rng.randrange(6) for _ in values))
                for selected in inputs:
                    zeros = zero_times(program, selected)
                    for count in (0, 1, 2, 5, 17):
                        expected = literal(program, selected, count)
                        assert plan.apply(selected, count) == expected
                        known = plan.evaluate_known(selected, count)
                        assert known.complete and known.values == expected
                        report["literal_queries"] += 1
                        if native:
                            actual = native.request(f"applyl0 {native_meta['id']} {count} {len(selected)} "+" ".join(map(str, selected)))
                            assert tuple(actual["values"]) == expected
                            report["native"]["value_queries"] += 1
                    for variable, first in enumerate(zeros):
                        assert plan.first_zero(selected, variable) == first
                        result = plan.evaluate(selected, 0, stop_variable=variable)
                        assert (result.values, result.steps, result.first_zero, result.terminated) == (selected, 0, first, first == 0)
                        report["first_zero_queries"] += 1
                        if native:
                            actual = native.request(f"firstzeroknown {native_meta['id']} {variable} {len(selected)} "+" ".join(map(str, selected)))
                            assert actual["step"] == first
                            report["native"]["first_zero_queries"] += 1
                for index, part in enumerate(plan.parts):
                    if part.family != "delta":
                        continue
                    solver = part.solver()
                    _, mapping = background(part.word.program)
                    assert solver.mapping == mapping
                    report["background_embeddings"] += 1
                    for observed in (0, (1 << part.word.width)-1, mask(tuple(values[v] for v in part.local_to_global)),
                                     rng.randrange(1 << part.word.width)):
                        event = first_event(part.word.program, observed)
                        assert solver.first_event(observed) == event
                        for horizon in (0, 1, 2):
                            assert solver.first_event(observed, horizon) == (event if event is not None and event[0] < horizon else None)
                        report["event_queries"] += 1
                        if native:
                            actual = native.request(f"firstevent {native_meta['parts'][index]['word_id']} {observed}")["event"]
                            assert (None if actual is None else tuple(actual)) == event
                            report["native"]["event_queries"] += 1
                if trial % 17 == 0:
                    pool.save(path)
                    with patch("components._events", side_effect=AssertionError("decode replay")), \
                            patch("components._split", side_effect=AssertionError("background replay")), \
                            patch.object(nonrenewable.EventPlan, "_find_event", side_effect=AssertionError("event replay")):
                        restored = Pool().load(path)
                        repeated = restored.analyze(plan.pid, L0)
                        before = durable(restored)
                        for selected in inputs:
                            assert repeated.apply(selected, 17) == literal(program, selected, 17)
                            assert tuple(repeated.first_zero(selected, v) for v in range(plan.width)) == zero_times(program, selected)
                        assert durable(restored) == before
                    path.unlink()
                    report["sqlite_roundtrips"] += 1
                report["programs"] += 1
            for _ in range(args.unsafe_programs):
                raw = (((0, 1), (9,), (2,)), ((2,), (), (0,)), ((3,), (9,), (4,)))
                original = {v: rng.randrange(6) for v in (0, 1, 2, 3, 4, 9)}
                plan, program, values, labels = prepared(raw, original)
                assert not plan.complete
                for count in (0, 1, 5):
                    known = plan.evaluate_known(values, count)
                    indices = tuple(range(plan.width)) if not count else tuple(sorted(labels[v] for v in (3, 4, 9)))
                    expected = literal(program, values, count)
                    assert known.indices == indices and known.values == tuple(expected[v] for v in indices)
                try:
                    plan.apply(values, 1)
                except Pending:
                    report["pending_rejections"] += 1
                else:
                    raise AssertionError("renewable source was falsely supported")
                report["unsafe_programs"] += 1
    finally:
        if native is not None:
            native.__exit__(None, None, None)
    assert hashes() == initial_hashes, "source changed during audit"
    report.update(status="PASS", elapsed_seconds=perf_counter()-started,
                  source_sha256_end=hashes(), sources_changed_during_audit=False)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--programs", type=int, default=400)
    parser.add_argument("--unsafe-programs", type=int, default=80)
    parser.add_argument("--seed", type=int, default=2026101901)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path, default=INFORMATION/"nonrenewable_audit.json")
    args = parser.parse_args()
    args.output = args.output.resolve()
    if min(args.programs, args.unsafe_programs) < 0 or HERE not in args.output.parents:
        parser.error("nonnegative counts and output inside the repository required")
    (HERE/"build").mkdir(exist_ok=True)
    report = audit(args)
    payload = json.dumps(report, indent=2)+"\n"
    args.output.write_text(payload, encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
