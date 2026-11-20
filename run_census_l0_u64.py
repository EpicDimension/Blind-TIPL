"""Freeze and checkpoint the exact last-2^25 L0 PID census of unsigned 64-bit IDs."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
from time import perf_counter

from native_test_paths import project_file, source_directories

HERE = Path(__file__).resolve().parent
CENSUS_NATIVE_DIR = HERE/'build'/'census-l0-u64'
BASE = (1 << 64)-(1 << 25)
SPAN = 1 << 25


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2), encoding='utf-8')


def source_names(root, manifest=None):
    """A clean checkout needs no ignored historical build manifest."""
    if manifest is not None and Path(manifest).is_file():
        names = set(json.loads(Path(manifest).read_text(encoding='utf-8'))['source_sha256'])
    else:
        suffixes = {'.c', '.cpp', '.h', '.hpp', '.inc', '.py', '.ps1'}
        roots = source_directories() if Path(root).resolve() == HERE else (Path(root),)
        names = {path.name for folder in roots for path in folder.iterdir()
                 if path.is_file() and (path.suffix in suffixes or path.name == 'Makefile')}
    if any(Path(name).name != name or '\\' in name or not (
            project_file(name) if Path(root).resolve() == HERE else Path(root)/name).is_file()
           for name in names):
        raise ValueError('source manifest must name existing project files without subpaths')
    return names


def native(commands, log_path):
    begin = perf_counter()
    last = None
    with Path(log_path).open('a', encoding='utf-8') as log:
        process = subprocess.Popen([str(value) for value in commands], stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True)
        for line in process.stdout:
            log.write(line)
            log.flush()
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                print(line.rstrip(), flush=True)
                continue
            last = row
            if row.get('status') == 'CHUNK_PASS':
                if row['done'] % (16*65536) == 0:
                    print(json.dumps(row), flush=True)
            elif row.get('status') == 'BATCH_PASS':
                if row['done'] % 65536 == 0:
                    print(json.dumps(row), flush=True)
            else:
                print(json.dumps(row), flush=True)
        code = process.wait()
    if code or last is None or last.get('status') != 'PASS':
        raise RuntimeError(('native census stage failed', code, last))
    return dict(status='PASS', seconds=perf_counter()-begin, last=last)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=HERE/'build/census64_20261105')
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--count', type=int, default=SPAN)
    parser.add_argument('--skip-domains', action='store_true')
    parser.add_argument('--source-manifest', type=Path,
                        help='optional source inventory; absent/missing means current root code files')
    args = parser.parse_args(argv)
    output = args.output.resolve()
    output.relative_to(HERE)
    if args.offset < 0 or args.count <= 0 or args.offset+args.count > SPAN:
        raise ValueError('offset+count must lie in the 2^25 tail')
    output.mkdir(parents=True, exist_ok=True)
    frozen = output/'frozen'
    frozen.mkdir(exist_ok=True)
    names = source_names(HERE, args.source_manifest)
    names.update(('census_l0_u64.cpp', 'census_l0_u64_build.ps1',
                  'census_l0_u64_classify.cpp', 'census_l0_u64_classify_build.ps1',
                  'validate_census_l0_u64.py', 'run_census_l0_u64.py'))
    source = {name: sha(project_file(name)) for name in sorted(names)}
    binary_names = ('census_l0_u64.exe', 'census_l0_u64_classify.exe', 'libgmp-10.dll')
    binary = {name: sha(CENSUS_NATIVE_DIR/name) for name in binary_names}
    prefixes = ('d0-nosqlite-final-', 'census64-build-base-', 'census64-classify-base-')
    objects = {path.name: sha(path) for path in sorted((HERE/'build').glob('*.obj'))
               if path.name.startswith(prefixes)}
    objects.update((path.name, sha(path)) for path in sorted(CENSUS_NATIVE_DIR.glob('census_l0_u64*.obj')))
    native_objects = HERE/'build'/'nosqlite'/'.native-objects'
    for stem in ('pid', 'd0', 'l0_control', 'l0_topology', 'l0_generic'):
        path = native_objects/(stem+'.obj')
        if path.is_file():
            objects[path.relative_to(HERE/'build').as_posix()] = sha(path)
    identity_data = dict(format='pid-l0-u64-tail-frozen-v2', source=source, binary=binary,
                         objects=objects, start_inclusive=str(BASE), stop_exclusive=str(1 << 64),
                         objects_scope='available build artifacts; not a reconstructed link map',
                         offset=args.offset, count=args.count, chunk_size=65536)
    identity = hashlib.sha256(json.dumps(identity_data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    manifest_path = output/'manifest.json'
    if manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding='utf-8'))
        if old['identity'] != identity:
            raise ValueError('source/binary/profile changed; use a new output directory')
    else:
        for name in names:
            shutil.copy2(project_file(name), frozen/name)
        for name in binary_names:
            shutil.copy2(CENSUS_NATIVE_DIR/name, frozen/name)
        write_json(manifest_path, dict(identity=identity, created_utc=datetime.now(timezone.utc).isoformat(), **identity_data))
    database = output/'census.sqlite3'
    begin = perf_counter()
    phase1 = native((frozen/'census_l0_u64.exe', args.offset, args.count, database, 65536, identity), output/'scan.log')
    phase2 = None
    if not args.skip_domains:
        phase2 = native((frozen/'census_l0_u64_classify.exe', 'domains', database, 0, 0, 1, 512), output/'domains.log')
    aggregate = Counter()
    with sqlite3.connect(database) as db:
        chunks = db.execute('SELECT offset,count,report_json FROM chunks ORDER BY offset').fetchall()
        cursor = args.offset
        for offset, count, raw in chunks:
            if offset != cursor:
                raise AssertionError(('census gap or overlap', cursor, offset))
            cursor += count
            row = json.loads(raw)
            aggregate.update({key: row[key] for key in ('count', 'prefilter_complete', 'reanalysed', 'complete', 'incomplete', 'partial', 'no_supported_parts', 'pending_component_occurrences')})
        assert cursor == args.offset+args.count and aggregate['count'] == args.count
        assert db.execute('SELECT SUM(weight) FROM signatures').fetchone()[0] == aggregate['incomplete']
        words = db.execute('SELECT COUNT(*) FROM pending_words').fetchone()[0]
        domains = dict(db.execute('SELECT proof_kind,COUNT(*) FROM word_domains GROUP BY proof_kind')) if phase2 else {}
        if phase2:
            assert sum(domains.values()) == words
        stable = source == {name: sha(project_file(name)) for name in source}
        report = dict(status='PASS' if stable else 'SOURCE_CHANGED', created_utc=datetime.now(timezone.utc).isoformat(),
                      identity=identity, start_inclusive=str(BASE+args.offset), stop_exclusive=str(BASE+args.offset+args.count),
                      exact_full_tail=args.offset == 0 and args.count == SPAN,
                      totals=dict(aggregate), unique_pending_words=words,
                      signatures=db.execute('SELECT COUNT(*) FROM signatures').fetchone()[0],
                      domain_word_counts=domains, source_stable=stable,
                      phase1=phase1, phase2_domains=phase2, wall_seconds=perf_counter()-begin,
                      note='Historical complete, universal Flat and global termination certificates are separate. Control/Flat classification is a later stage. Absolute PIDs are TEXT, offsets are INTEGER.')
        for name, value in (('source_manifest', identity_data), ('scan_report', report)):
            db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', (name, json.dumps(value, sort_keys=True)))
        db.commit()
    write_json(output/'scan_report.json', report)
    print(json.dumps(report, indent=2), flush=True)
    if not stable:
        raise RuntimeError('runtime source changed during census')
    return report


if __name__ == '__main__':
    main()
