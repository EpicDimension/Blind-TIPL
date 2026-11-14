"""Reproducible total-L0 census without counting literal fallback as coverage.

The two historical bands remain the universe.  Only their 291,148 distinct
pending component words need recooking.  Existing 33,239,758 complete PIDs are
retained.  A frozen structural candidate is reported in its own column; neither
a numeric-domain certificate nor an observed jump is accelerated admission.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from time import perf_counter, perf_counter_ns


HERE = Path(__file__).resolve().parent
STUDY = HERE / "build/study_l0_total_20261021"
MAP = STUDY / "map"
SOURCE = HERE / "build/study_remaining_20261021/remaining_topology.sqlite3"
OUT = HERE / "build/implementation_l0_20261021/validation"
TOTAL = 33_554_431
OLD_COMPLETE = 33_239_758
OLD_PENDING = 314_673


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True)


def frozen_columns():
    """Exact saved topology/energy axes, never an operational speed claim."""
    with ro(MAP / "linear_potential.sqlite3") as db:
        keys = dict(db.execute("SELECT component_id,key FROM membership"))
    with ro(MAP / "energy_partition.sqlite3") as db:
        energy = dict(db.execute("SELECT key,root FROM classes"))
    with ro(MAP / "delta_rate.sqlite3") as db:
        rate = {key for key, admitted in db.execute(
            "SELECT key,admitted FROM classes") if admitted}
    ladder = {json.dumps(record["key"], separators=(",", ":")) for record in
              json.loads((MAP / "row_polynomial_budget.json").read_text(
                  encoding="utf-8"))["records"] if record["degree"] == 1}
    with ro(STUDY / "generic/spectral_partition.sqlite3") as db:
        finite = dict(db.execute("SELECT component_id,or_finite FROM components"))
    with ro(MAP / "flat_control_full_postwrite.sqlite3") as db:
        control = {cid: (label if label != "FLAT_ALL_UNIVERSAL_CLOCKS" else
                        "POSTWRITE_CLOCK_ADMITTED" if post else
                        "POSTWRITE_CLOCK_UNCERTIFIED")
                   for cid, label, post in db.execute(
                       "SELECT component_id,original_label,postwrite_admitted FROM results")}
    result = {}
    for cid, key in keys.items():
        cell = energy[key]
        provider = ("OR_finite_flow" if finite[cid] else
                    "strict_nonOR" if cell == "all_delta_flow_finite" else
                    "bounded_core" if cell == "bounded_core_recurrent" else
                    "row_rate" if key in rate else
                    "row_ladder_degree1" if key in ladder else
                    "no_row_H_certificate")
        result[cid] = dict(energy=cell, control=control[cid], provider=provider,
                           candidate=control[cid] == "POSTWRITE_CLOCK_ADMITTED" and
                           provider != "no_row_H_certificate")
    return result


def global_accelerated(description):
    # A producer has to make an explicit complete proof claim.  'lazy-local',
    # a bounded numeric domain, and 'can execute T' do not satisfy this test.
    return (description.get("accelerated_certificate") is True and
            description.get("closed") is True and
            description.get("certificate_scope") == "all-inputs")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=OUT / "census_total.sqlite3")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--batch", type=int, default=1000)
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--without-frozen", action="store_true")
    args = parser.parse_args(argv)
    args.source, args.output = args.source.resolve(), args.output.resolve()
    args.output.relative_to(HERE)
    if args.output == args.source:
        raise ValueError("census output cannot overwrite its source")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    from l0_generic import GenericPlan
    source_hash = sha(args.source)
    source_files = ("components.py", "d0.py")+tuple(
        path.name for path in sorted(HERE.glob("l0_*.py")))
    source_hashes = {name: sha(HERE/name) for name in source_files
                     if (HERE/name).is_file()}
    columns = {} if args.without_frozen else frozen_columns()
    start = perf_counter()
    db = sqlite3.connect(args.output)
    db.execute("CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS components("
               "component_id INTEGER PRIMARY KEY,weight INTEGER,low_count INTEGER,"
               "high_count INTEGER,min_pid INTEGER,width INTEGER,ndeltas INTEGER,"
               "topology TEXT,frozen_energy TEXT,frozen_control TEXT,frozen_provider TEXT,"
               "frozen_candidate INTEGER,finite_T_available INTEGER,global_cell TEXT,"
               "accelerated_certificate INTEGER,cold_ns INTEGER,description_json TEXT)")
    identity = json.dumps(dict(source_hash=source_hash, runtime=source_hashes), sort_keys=True)
    old = db.execute("SELECT value FROM metadata WHERE key='identity'").fetchone()
    if args.reset:
        db.execute("DELETE FROM components")
        db.execute("DELETE FROM metadata")
    elif old is not None and old[0] != identity:
        raise ValueError("runtime/source changed: choose another output or --reset")
    db.execute("INSERT OR REPLACE INTO metadata VALUES('identity',?)", (identity,))
    db.commit()
    last = db.execute("SELECT COALESCE(MAX(component_id),0) FROM components").fetchone()[0]
    done = db.execute("SELECT COUNT(*) FROM components").fetchone()[0]
    processed = 0
    pending = []
    with ro(args.source) as source:
        if source.execute("SELECT SUM(low_count+high_count) FROM components").fetchone()[0] != OLD_PENDING:
            raise ValueError("source is not the frozen 314,673-PID residual")
        query = ("SELECT id,width,ndeltas,program_json,bucket,min_pid,low_count,high_count "
                 "FROM components WHERE id>? ORDER BY id")
        for cid, width, nd, raw, topology, pid, low, high in source.execute(query, (last,)):
            if args.limit and processed >= args.limit:
                break
            rows = tuple(tuple(tuple(role) for role in row) for row in json.loads(raw))
            begin = perf_counter_ns()
            plan = GenericPlan(rows, width)
            description = plan.describe()
            elapsed = perf_counter_ns()-begin
            accelerated = global_accelerated(description)
            frozen = columns.get(cid, {})
            pending.append((cid, low+high, low, high, pid, width, nd, topology,
                            frozen.get("energy"), frozen.get("control"),
                            frozen.get("provider"), int(frozen.get("candidate", False)),
                            int(description.get("finite_T") is True),
                            description.get("global_cell", "DEFERRED"),
                            int(accelerated), elapsed,
                            json.dumps(description, separators=(",", ":"), sort_keys=True)))
            processed += 1
            if len(pending) >= args.batch:
                db.executemany("INSERT INTO components VALUES("+",".join("?"*17)+")", pending)
                db.commit()
                done += len(pending)
                pending.clear()
                print(json.dumps(dict(done=done, seconds=perf_counter()-start)), flush=True)
    if pending:
        db.executemany("INSERT INTO components VALUES("+",".join("?"*17)+")", pending)
        db.commit()
    records = db.execute("SELECT COUNT(*),COALESCE(SUM(weight),0),"
                         "COALESCE(SUM(weight*finite_T_available),0),"
                         "COALESCE(SUM(weight*accelerated_certificate),0),"
                         "COALESCE(SUM(weight*frozen_candidate),0),"
                         "COALESCE(SUM(cold_ns),0),COALESCE(MAX(cold_ns),0) FROM components").fetchone()
    observed_components, observed_pid, available, new_accelerated, candidates, cold_ns, max_cold = records
    cells = {cell: count for cell, count in db.execute(
        "SELECT global_cell,SUM(weight) FROM components GROUP BY global_cell")}
    unchanged = source_hash == sha(args.source)
    runtime_stable = source_hashes == {name: sha(HERE/name) for name in source_hashes}
    report = dict(format="L0-total-operational-census-v1",
                  created_utc=datetime.now(timezone.utc).isoformat(),
                  source=dict(path=str(args.source), sha256=source_hash, unchanged=unchanged),
                  runtime_sha256=source_hashes, runtime_stable=runtime_stable,
                  full_residual=observed_pid == OLD_PENDING,
                  observed_components=observed_components, observed_pending_pid=observed_pid,
                  universe=TOTAL, legacy_complete=OLD_COMPLETE,
                  legacy_incomplete=OLD_PENDING, finite_T_available_in_observed_residual=available,
                  newly_globally_accelerated=new_accelerated,
                  remaining_without_global_acceleration=OLD_PENDING-new_accelerated,
                  frozen_structural_candidate_in_observed=candidates,
                  current_numeric_domain_cells=cells, cold_total_ns=cold_ns,
                  cold_max_word_ns=max_cold, wall_seconds=perf_counter()-start,
                  goal_remaining=3146, goal_100x_proved=observed_pid == OLD_PENDING and
                  OLD_PENDING-new_accelerated <= 3146,
                  status="PASS" if unchanged and runtime_stable else "INVALID_SOURCE_CHANGED",
                  caveat="Legacy complete, finite-T literal availability, compact numeric "
                  "certificates, frozen structural candidates and global accelerated "
                  "admission are separate columns. A local observed jump is never "
                  "counted as global coverage; partial censuses make no density claim.")
    db.execute("INSERT OR REPLACE INTO metadata VALUES('report',?)",
               (json.dumps(report, sort_keys=True),))
    db.commit()
    db.close()
    args.output.with_suffix(".json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    return report


if __name__ == "__main__":
    main()
