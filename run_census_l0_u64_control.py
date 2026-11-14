"""Parallel bounded-memory control classification for the frozen tail64 census."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
from time import perf_counter, sleep

HERE = Path(__file__).resolve().parent


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--mode', choices=('control_scoped', 'control'), default='control_scoped')
    parser.add_argument('--workers', type=int, default=12)
    parser.add_argument('--batch', type=int, default=128)
    args = parser.parse_args(argv)
    directory = args.directory.resolve()
    directory.relative_to(HERE)
    if args.workers <= 0 or args.batch <= 0:
        raise ValueError('workers and batch must be positive')
    database = directory/'census.sqlite3'
    executable = directory/'frozen/census_l0_u64_classify.exe'
    manifest = json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    binary_sha = hashlib.sha256(executable.read_bytes()).hexdigest()
    if binary_sha != manifest['binary']['census_l0_u64_classify.exe']:
        raise ValueError('frozen classifier binary hash differs')
    started = datetime.now(timezone.utc).isoformat()
    begin = perf_counter()
    processes = []
    logs = []
    for worker in range(args.workers):
        path = directory/f'{args.mode}_worker_{worker:02d}.log'
        log = path.open('a', encoding='utf-8')
        process = subprocess.Popen([str(executable), args.mode, str(database), '0',
                                    str(worker), str(args.workers), str(args.batch)],
                                   stdout=log, stderr=subprocess.STDOUT, text=True)
        processes.append(process)
        logs.append((path, log))
    failures = []
    last_count = -1
    try:
        while any(process.poll() is None for process in processes):
            with sqlite3.connect(database.as_uri()+'?mode=ro', uri=True) as db:
                classified = db.execute('SELECT COUNT(*) FROM word_classes').fetchone()[0]
            if classified != last_count:
                print(json.dumps(dict(status='RUNNING', mode=args.mode, classified_words=classified,
                                      seconds=perf_counter()-begin)), flush=True)
                last_count = classified
            for worker, process in enumerate(processes):
                if process.poll() not in (None, 0) and worker not in failures:
                    failures.append(worker)
            if failures:
                break
            sleep(10)
        if failures:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
        codes = [process.wait() for process in processes]
    finally:
        for _, log in logs:
            log.close()
    summaries = []
    for path, _ in logs:
        lines = path.read_text(encoding='utf-8').splitlines()
        last = json.loads(lines[-1]) if lines and lines[-1].startswith('{') else None
        summaries.append(dict(path=str(path), last=last,
                              sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    good = all(code == 0 for code in codes) and all(row['last'] and row['last']['status'] == 'PASS' for row in summaries)
    with sqlite3.connect(database) as db:
        count = db.execute('SELECT COUNT(*) FROM word_classes').fetchone()[0]
        required = db.execute('SELECT COUNT(*) FROM word_domains WHERE proof_kind NOT IN(1,2)').fetchone()[0] if args.mode == 'control_scoped' else db.execute('SELECT COUNT(*) FROM pending_words').fetchone()[0]
        covered = db.execute('SELECT COUNT(*) FROM word_classes c JOIN word_domains d ON d.word_id=c.word_id WHERE d.proof_kind NOT IN(1,2)').fetchone()[0] if args.mode == 'control_scoped' else count
        good &= covered == required
        report = dict(status='PASS' if good else 'FAIL', mode=args.mode, started_utc=started,
                      finished_utc=datetime.now(timezone.utc).isoformat(), wall_seconds=perf_counter()-begin,
                      workers=args.workers, batch=args.batch, exit_codes=codes,
                      binary_sha256=binary_sha, classified_words=count, required_words=required,
                      covered_required_words=covered, logs=summaries)
        db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', (args.mode+'_execution_report', json.dumps(report, sort_keys=True)))
        db.commit()
    (directory/(args.mode+'_execution_report.json')).write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2), flush=True)
    if not good:
        raise RuntimeError('parallel control census did not finish exactly')
    return report


if __name__ == '__main__':
    main()
