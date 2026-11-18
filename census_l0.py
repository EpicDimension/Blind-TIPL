"""Streaming native census of the historical structural L0 baseline.

Current additional certificates are counted by census_feedback_plan.py.

The persistent map uses two bits per PID and one SQLite row per interval.
It is census metadata, separate from the evaluator's knowledge snapshot.
"""
from native_test_paths import INFORMATION, ensure_test_paths, project_file
ensure_test_paths()
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import sqlite3
import subprocess
from time import perf_counter
import time

from pid import Limits, decode

HERE = Path(__file__).resolve().parent
FAMILIES = ("D0", "strict_NR", "finite_delta", "resources", "reduced", "pending")
FUTURES = ("raw_resources", "pair_to_D0", "pair_to_resources",
           "finite_supply_resources", "residual_one_delta", "residual_multiple_deltas")
INTERVALS = ((1, 1 << 24), ((1 << 32)-(1 << 24), 1 << 32))


def finite_rows(rows):
    producers = {}
    for pc, (_, _, targets) in enumerate(rows):
        for variable in targets:
            producers.setdefault(variable, set()).add(pc)
    finite = set()
    while True:
        following = finite | {pc for pc, (sources, _, _) in enumerate(rows)
            if all(producers.get(v, set()) <= finite for v in sources)}
        if following == finite:
            return finite
        finite = following


def finite_resource_cover(rows):
    """Slow independent all-producer certificate: at least one finite source."""
    finite = finite_rows(rows)
    producers = {}
    for pc, (_, _, targets) in enumerate(rows):
        for v in targets:
            producers.setdefault(v, set()).add(pc)
    return all(any(producers.get(v, set()) <= finite for v in source)
               for source, _, _ in rows if len(source) == 2)


def synchronize(rows):
    """Conservative quotient shared by all signs of each invariant difference.

    Guard constants may disappear at evaluation time, but cannot affect this
    numeric certificate. No cut-zero pass is repeated after projecting guards.
    """
    variables = sorted({v for row in rows for role in row for v in role})
    consumers = {v: tuple(pc for pc, row in enumerate(rows) if v in row[0]) for v in variables}
    producers = {v: tuple(pc for pc, row in enumerate(rows) if v in row[2]) for v in variables}
    representative = {v: v for v in variables}
    for v in variables:
        for u in variables:
            if u < v and consumers[v] and consumers[u] == consumers[v] and producers[u] == producers[v]:
                representative[v] = u
                break
    changed = any(v != r for v, r in representative.items())
    projected = tuple(tuple(tuple(sorted({representative[v] for v in role})) for role in row) for row in rows)
    return projected, changed


def current_family(rows):
    if not any(len(row[0]) == 2 for row in rows):
        return "D0"
    targets = {v for row in rows for v in row[2]}
    if all(not targets.intersection(row[0]) for row in rows if len(row[0]) == 2):
        return "strict_NR"
    finite = finite_rows(rows)
    if all(pc in finite for pc, row in enumerate(rows) if len(row[0]) == 2):
        return "finite_delta"
    if finite_resource_cover(rows):
        return "resources"
    live, _ = remove_dead_rows(rows)
    reduced, changed = synchronize(live)
    if (live != tuple(rows) or changed) and finite_resource_cover(reduced):
        return "reduced"
    return "pending"


def component_properties(rows):
    family = current_family(rows)
    if family != "pending":
        return family, None
    finite = finite_rows(rows)
    sources = {v for source, _, _ in rows for v in source}
    targets = {v for _, _, target in rows for v in target}
    variables = set.union(sources, targets)
    deltas = [row for row in rows if len(row[0]) == 2]
    if not deltas:
        return "D0", None
    if all(not set(source) & targets for source, _, _ in deltas):
        return "strict_NR", None
    if all(pc in finite for pc, row in enumerate(rows) if len(row[0]) == 2):
        return "finite_delta", None
    producers = {v: {pc for pc, row in enumerate(rows) if v in row[2]} for v in variables}
    finite_supplied = {v for v in variables if producers[v] <= finite}
    nfinite = Counter(len(set(row[0]) & finite_supplied) for row in deltas)
    all_rf = not nfinite[0]
    raw = sources-targets
    all_raw = all(set(row[0]) & raw for row in deltas)
    successors = {v: set() for v in variables}
    for source, _, target in rows:
        for v in source:
            successors[v].update(target)
    reach = {}
    for v in variables:
        seen, stack = set(), list(successors[v])
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(successors[current]-seen)
        reach[v] = seen
    feedback = any(any(set(source) & (reach[v] | {v}) for v in target)
                   for source, _, target in deltas)
    delta_sources = {v for row in deltas for v in row[0]}
    upstream = any(v in reach[v] and reach[v] & delta_sources for v in variables)
    group = "raw_resources" if all_raw else None
    if group is None:
        source_pcs = {v: tuple(pc for pc, row in enumerate(rows) if v in row[0]) for v in variables}
        target_pcs = {v: tuple(pc for pc, row in enumerate(rows) if v in row[2]) for v in variables}
        representative = {v: v for v in variables}
        for v in sorted(variables):
            for u in sorted(variables):
                if u < v and source_pcs[v] and source_pcs[u] == source_pcs[v] and target_pcs[u] == target_pcs[v]:
                    representative[v] = u
        reduced = [(set(representative[v] for v in source), (),
                    set(representative[v] for v in target)) for source, _, target in rows]
        reduced_deltas = [row for row in reduced if len(row[0]) == 2]
        reduced_raw = {v for row in reduced for v in row[0]}-{v for row in reduced for v in row[2]}
        changed = any(k != v for k, v in representative.items())
        if changed and not reduced_deltas:
            group = "pair_to_D0"
        elif changed and all(row[0] & reduced_raw for row in reduced_deltas):
            group = "pair_to_resources"
    if group is None:
        group = "finite_supply_resources" if all_rf else (
            "residual_one_delta" if len(deltas) == 1 else "residual_multiple_deltas")
    return "pending", dict(group=group, all_rf=all_rf, raw=all_raw,
        feedback=feedback, upstream=upstream, finite_sources=nfinite)


def remove_dead_rows(program):
    zero, reduced, dead_delta = set(), [], False
    for source, guard, target in program:
        if zero & set(source+guard):
            dead_delta |= len(source) == 2
            continue
        reduced.append((source, guard, target))
        zero.difference_update(target)
        if len(source) == 1 and not guard:
            zero.update(source)
    return tuple(reduced), dead_delta


def reference_program(program, pid, study_dead=True):
    # Explicit adjacency/BFS oracle, independent of native union/find.
    written = {v for source, _, target in program for v in source+target}
    adjacency = {v: set() for v in written}
    for source, guard, target in program:
        touched = set(source+guard+target) & written
        for v in touched:
            adjacency[v].update(touched-{v})
    remaining = set(written)
    families, groups = Counter(), Counter()
    rf = raw = feedback = upstream = 0
    finite_counts = Counter()
    feedback_cycle = Counter()
    dead_cut = Counter()
    while remaining:
        owned, stack = set(), [min(remaining)]
        while stack:
            v = stack.pop()
            if v not in owned:
                owned.add(v)
                stack.extend(adjacency[v]-owned)
        remaining -= owned
        rows = [row for row in program if row[0][0] in owned]
        family, info = component_properties(rows)
        families[family] += 1
        if info:
            groups[info["group"]] += 1
            rf += info["all_rf"]
            raw += info["raw"]
            feedback += info["feedback"]
            upstream += info["upstream"]
            finite_counts.update(info["finite_sources"])
            feedback_cycle[int(info["feedback"])+2*int(info["upstream"])] += 1
            if study_dead and info["group"].startswith("residual_"):
                reduced, dead_delta = remove_dead_rows(rows)
                category = 0
                if dead_delta:
                    result = reference_program(reduced, pid, False)
                    category = 1 if result["code"] < 3 else (
                        2 if not result["pending_groups"]["residual_one_delta"] and
                             not result["pending_groups"]["residual_multiple_deltas"] else 3)
                dead_cut[category] += 1
    code = (3 if sum(families[k] for k in FAMILIES[:-1]) else 4) if families["pending"] else (
        2 if families["finite_delta"] or families["resources"] or families["reduced"] else 1 if families["strict_NR"] else 0)
    return dict(pid=pid, code=code, program=[[list(role) for role in row] for row in program],
        width=1+max(v for row in program for role in row for v in role),
        rows=len(program), deltas=sum(len(row[0]) == 2 for row in program),
        conditions=sum(len(row[1]) for row in program),
        components={key: families[key] for key in FAMILIES},
        pending_groups={key: groups[key] for key in FUTURES},
        pending_all_finite_reserve=rf, pending_raw_reserve=raw,
        pending_self_feedback=feedback, pending_upstream_cycle=upstream,
        pending_delta_finite_sources=[finite_counts[i] for i in range(3)],
        pending_feedback_cycle=[feedback_cycle[i] for i in range(4)],
        residual_dead_cut_study=[dead_cut[i] for i in range(4)])


def reference(pid):
    return reference_program(decode(pid, limits=Limits(max_depth=0)), pid)


def inspect_native(executable, pids):
    records = []
    for begin in range(0, len(pids), 150):
        output = subprocess.check_output([str(executable), "--inspect"]+
            [str(pid) for pid in pids[begin:begin+150]], text=True)
        records.extend(json.loads(line) for line in output.splitlines())
    return records


def validate(executable, count=10000):
    started = perf_counter()
    rng = random.Random(1771187924022420)
    pids = set(range(1, 1001)) | {1 << 24, (1 << 24)-1,
        (1 << 32)-(1 << 24), (1 << 32)-1, 1771, 1879, 2402, 2420}
    for start, stop in INTERVALS:
        pids.update(rng.randrange(start, stop) for _ in range(count//2))
    pids = sorted(pids)
    native = inspect_native(executable, pids)
    for record in native:
        expected = reference(record["pid"])
        if record != expected:
            raise AssertionError(dict(native=record, reference=expected))
    from d0 import Pool
    actual_api_checks = native[::max(1, len(native)//1000)]
    for record in actual_api_checks:
        analysis = Pool().analyze(record["pid"], Limits(max_depth=0))
        actual = Counter(current_family(part.word.program) for part in analysis.recipe.parts)
        assert all(part.supported or current_family(part.word.program) == "pending"
                   for part in analysis.recipe.parts), (record["pid"], record, analysis)
        assert {key: actual[key] for key in FAMILIES} == record["components"]
    # This historical streaming classifier is a sufficient subset of the
    # current frontends. Exact current coverage, including their rejected
    # complement, is checked separately by census_feedback_plan.py.
    from test_d0_sqlite import Native
    import unittest
    native_api_checks = 0
    try:
        evaluator = Native()
    except unittest.SkipTest:
        evaluator = None
    if evaluator is not None:
        with evaluator:
            for record in actual_api_checks:
                observed = evaluator.request(f"analyze {record['pid']} 0 - - -")
                if record['code'] < 3:
                    assert observed['complete'], (record, observed)
                assert observed['width'] == record['width'], (record, observed)
                assert len(observed['parts']) == sum(record['components'].values())
                for part in observed['parts']:
                    owned = frozenset(part['owned'])
                    rows = tuple(tuple(tuple(role) for role in row) for row in record['program'] if row[0][0] in owned)
                    if current_family(rows) != 'pending':
                        assert part['supported'], (record, part)
                native_api_checks += 1
    smoke_path = HERE/"build/census_l0_100k.json"
    subprocess.run([str(executable), "1", "100001", str(smoke_path)], check=True)
    smoke = json.loads(smoke_path.read_text())
    assert smoke["complete"] >= 95060 and smoke["not_complete"] <= 4940
    report = dict(status="PASS", independent_python_programs=len(pids),
        seed=1771187924022420, seconds=perf_counter()-started,
        production_api_programs=len(actual_api_checks),
        native_production_api_programs=native_api_checks,
        checks=["exact mixed-radix decoder", "write/guard connectivity",
            "all-producer finite closure", "per-component and per-program coverage",
            "pending disjoint partition", "finite reserve counts",
            "numeric self-feedback and upstream cycles", "expanded 100000 census", "historical certificates remain sufficient in both production frontends; exact new complement is in census_feedback_plan.py"],
        current_100k=smoke)
    (INFORMATION/"census_l0_validation.json").write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps({key: value for key, value in report.items() if key != "current_100k"}))
    return report


def check_report(report, mapping):
    total = report["total"]
    assert sum(report["programs"].values()) == total
    assert report["complete"]+report["not_complete"] == total
    assert sum(report["pending_component_groups"].values()) == report["components"]["pending"]
    assert sum(report["pending_feedback_cycle"]) == report["components"]["pending"]
    for key in ("row_counts", "width_counts", "delta_counts"):
        assert sum(report[key].values()) == total
    assert len(mapping) == (total+3)//4
    statuses = Counter()
    byte_counts = Counter(mapping)
    for byte, count in byte_counts.items():
        for shift in range(0, 8, 2):
            statuses[(byte >> shift) & 3] += count
    statuses[0] -= (-total) % 4
    assert not statuses[3]
    assert statuses[0] == report["complete"]
    assert statuses[1] == report["programs"]["partial"]
    assert statuses[2] == report["programs"]["pending"]


def store(database, report, mapping):
    sha = hashlib.sha256(mapping).hexdigest()
    report["map"]["sha256"] = sha
    interval = report["interval"]
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS census_l0_ranges "
            "(start INTEGER, stop INTEGER, report_json TEXT NOT NULL, "
            "map_sha256 TEXT NOT NULL, map_2bit BLOB NOT NULL, PRIMARY KEY(start,stop))")
        db.execute("INSERT OR REPLACE INTO census_l0_ranges VALUES(?,?,?,?,?)",
            (interval["start_inclusive"], interval["stop_exclusive"],
             json.dumps(report, separators=(",", ":")), sha, mapping))
        db.commit()


def query(database, pid):
    # Incremental BLOB I/O reads just the relevant page, rather than asking
    # substr() to materialize a multi-megabyte value inside SQLite.
    with closing(sqlite3.connect(database)) as db:
        record = db.execute("SELECT rowid,start,stop FROM census_l0_ranges "
                            "WHERE start<=? AND ?<stop", (pid, pid)).fetchone()
        if record is None:
            raise ValueError("PID outside saved census intervals")
        rowid, start, stop = record
        offset = (pid-start)//4
        if hasattr(db, "blobopen"):
            with db.blobopen("census_l0_ranges", "map_2bit", rowid, readonly=True) as blob:
                blob.seek(offset)
                byte = blob.read(1)
        else:  # Python before 3.11; only one byte crosses into Python.
            byte = db.execute("SELECT substr(map_2bit,?,1) FROM census_l0_ranges "
                              "WHERE rowid=?", (offset+1, rowid)).fetchone()[0]
    status = (byte[0] >> (2*((pid-start) % 4))) & 3
    return dict(pid=pid, status=("complete", "partial", "pending")[status],
        interval=[start, stop])


def run(executable, database):
    reports = []
    from census_d0 import count_unconditional
    for start, stop in INTERVALS:
        stem = HERE/f"build/census_l0_{start}_{stop}"
        report_path, map_path = stem.with_suffix(".json"), stem.with_suffix(".bin")
        command = [str(executable), str(start), str(stop), str(report_path), str(map_path)]
        peak_memory = 0
        try:
            import psutil
        except ImportError:
            psutil = None
        process = subprocess.Popen(command)
        monitor = psutil.Process(process.pid) if psutil is not None else None
        while process.poll() is None:
            if monitor is not None:
                try:
                    info = monitor.memory_info()
                    peak_memory = max(peak_memory, getattr(info, "peak_wset", info.rss))
                except psutil.NoSuchProcess:
                    pass
            time.sleep(.05)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command)
        report = json.loads(report_path.read_text())
        report["native_peak_working_set_bytes"] = peak_memory or None
        grammar = count_unconditional(start, stop, Limits(max_depth=0))
        assert grammar["covered"] == report["D0_unconditional_programs"]
        report["unconditional_grammar_DP_crosscheck"] = dict(status="PASS", **grammar)
        mapping = map_path.read_bytes()
        check_report(report, mapping)
        store(database, report, mapping)
        rng = random.Random(start)
        for pid in [start, stop-1]+[rng.randrange(start, stop) for _ in range(128)]:
            status = (mapping[(pid-start)//4] >> (2*((pid-start) % 4))) & 3
            assert query(database, pid)["status"] == ("complete", "partial", "pending")[status]
        report["sqlite_one_byte_query_checks"] = 130
        reports.append(report)
    boundary = inspect_native(executable, [1 << 24])[0]
    result = dict(format="pid-l0-census-two-intervals-v1",
        created_utc=datetime.now(timezone.utc).isoformat(),
        coverage_certificate="D0 / strict NR / original finite delta closure / each delta at least one finitely supplied source / original-cut dead rows then synchronized-pair quotient followed by that same certificate",
        source_sha256=hashlib.sha256(project_file("census_l0.cpp").read_bytes()).hexdigest(),
        total=sum(report["total"] for report in reports),
        intervals=reports, additional_boundary_pid_2pow24=boundary,
        first_positive_2pow24_count=1 << 24,
        main_interval_convention="[1,2^24) and [2^32-2^24,2^32); PID0 is invalid",
        disjoint_pending_order=list(FUTURES),
        current_evaluator_coverage_changed=True,
        prospective_program_counter_definitions={
            "RF": "Every currently pending component has at least one originally finite-supplied source in every delta",
            "RF_and_pairs": "Union per component of original RF, synchronized-pair quotient to D0, or synchronized-pair quotient to unproduced-resources; conservative, does not exhaust quotient followed by recomputed RF"},
        finite_source_definition="a variable is structurally finitely supplied iff all its producers belong to the least all-source producer closure in the original word",
        pending_feedback_cycle_order=["no self-feedback, no upstream cycle", "self-feedback, no upstream cycle (impossible)", "no delta self-feedback, external upstream cycle", "delta self-feedback and upstream cycle"],
        residual_dead_cut_study_order=["no delta proved dead at original cut", "dead delta removed: current engine sufficient", "dead delta removed: RF or pairs sufficient", "dead delta removed: still residual"],
        map_encoding="Two bits per PID; least significant slot first. 0 complete, 1 partial, 2 no supported component. Trailing slots zero.",
        sqlite_path=str(database.relative_to(HERE)) if database.is_relative_to(HERE) else str(database),
        sqlite_rows=len(reports), sqlite_bytes=database.stat().st_size,
        sqlite_shared_engine_file="Initialize with Pool.save first, then add census table; engine save/load preserves the extra table. A standalone census-only database is not an engine snapshot.",
        limitations=["Structural certification, not a decision that rejected components have infinite activity",
            "Remaining pending-family labels are diagnostic; they do not assert infinite activity",
            "Finite closure is sufficient and conservative; finite activity can exist outside it",
            "Per-component counts and per-program counts have different denominators"])
    (INFORMATION/"census_l0_32m.json").write_text(json.dumps(result, indent=2)+"\n")
    print(json.dumps({"total": result["total"], "intervals": [
        {key: report[key] for key in ("interval", "complete", "not_complete", "seconds", "pending_component_groups", "pending_component_flags", "not_complete_programs_becoming_complete_with_RF", "not_complete_programs_becoming_complete_with_RF_and_pairs")} for report in reports]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, default=HERE/"build/census_l0.exe")
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--samples", type=int, default=10000)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--database", type=Path, default=HERE/"build/census_l0.sqlite3")
    parser.add_argument("--query", type=int)
    args = parser.parse_args()
    if args.validate:
        validate(args.executable, args.samples)
    if args.run:
        run(args.executable, args.database)
    if args.query is not None:
        print(json.dumps(query(args.database, args.query)))
