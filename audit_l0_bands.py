"""Resumable exact full/STOP/bounded regression across both census bands."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import time

from native_test_paths import project_file

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--exe', type=Path, default=HERE/'build/l0_band_audit_shared/audit_l0_band_native.exe')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--chunk', type=int, default=1 << 18)
    parser.add_argument('--batch', type=int, default=256)
    parser.add_argument('--pilot', type=int)
    parser.add_argument('--horizon', type=int, help='Longer oracle with exact full-state fixed-point shortcut')
    args = parser.parse_args()
    output, exe = args.output.resolve(), args.exe.resolve()
    if not output.is_relative_to(HERE):
        raise ValueError('output must remain inside the repository')
    sha = hashlib.sha256(exe.read_bytes()).hexdigest()
    if args.horizon is not None and not 1 <= args.horizon <= 100000:
        raise ValueError('horizon must be in 1..100000')
    report = dict(format='L0-public-Engine-original-PC-band-regression-v2',
                  status='RUNNING', created_utc=datetime.now(timezone.utc).isoformat(),
                  executable=str(exe), executable_sha256=sha,
                  driver_sha256=hashlib.sha256(project_file('audit_l0_band_native.cpp').read_bytes()).hexdigest(),
                  chunk=args.chunk, batch=args.batch, horizon=args.horizon, records=[],
                  caveat='One deterministic varying input and STOP variable per PID; full state, STOP state and bounded first zero checked separately. '
                         '257-bit inputs every 4096 PID. Finite oracle validates NEVER only through T; structural global proofs have separate tests. '
                         'Engine batches are validation lifetime boundaries, not cache purges inside an evaluation. '
                         'With --horizon, the independent oracle stops after an unchanged full state; later values and the absence of a new first zero then follow from determinism. '
                         'oracle_passes counts actual passes, not skipped logical dates.')
    if output.exists():
        old = json.loads(output.read_text())
        for key in ('format', 'executable_sha256', 'driver_sha256', 'chunk', 'batch', 'horizon'):
            if old[key] != report[key]:
                raise ValueError('incompatible resume: '+key)
        report = old
    completed = {(r['start'], r['end']) for r in report['records']}
    bands = ((1, 1 << 24), ((1 << 32)-(1 << 24), 1 << 32))
    if args.pilot:
        bands = ((1, args.pilot+1), (bands[1][0], bands[1][0]+args.pilot))
    for first, last in bands:
        for start in range(first, last, args.chunk):
            end = min(last, start+args.chunk)
            if (start, end) in completed:
                continue
            began = time.perf_counter()
            command = [str(exe), str(start), str(end), str(args.batch)]
            if args.horizon is not None:
                command.append(str(args.horizon))
            process = subprocess.Popen(command,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding='ascii', bufsize=1)
            answer = None
            for line in process.stdout:
                entry = json.loads(line)
                if entry['status'] == 'PASS':
                    answer = entry
            error = process.stderr.read()
            code = process.wait()
            if code or answer is None:
                report.update(status='FAIL', failed_range=(start, end), error=error,
                              returncode=code)
                output.write_text(json.dumps(report, indent=2)+'\n')
                raise AssertionError((start, end, code, error))
            answer['wall_seconds'] = time.perf_counter()-began
            report['records'].append(answer)
            report['checked_pid'] = sum(r['count'] for r in report['records'])
            report['queries'] = sum(r['queries'] for r in report['records'])
            report['oracle_passes'] = sum(r['oracle_passes'] for r in report['records'])
            report['updated_utc'] = datetime.now(timezone.utc).isoformat()
            output.write_text(json.dumps(report, indent=2)+'\n')
            print(report['checked_pid'], 'PID', report['queries'], 'queries',
                  f'{answer["wall_seconds"]:.2f}s', 'last', start, end, flush=True)
    assert sha == hashlib.sha256(exe.read_bytes()).hexdigest()
    report['status'] = 'PASS'
    report['completed_utc'] = datetime.now(timezone.utc).isoformat()
    output.write_text(json.dumps(report, indent=2)+'\n')
    print('PASS', report['checked_pid'], report['queries'], flush=True)


if __name__ == '__main__':
    main()
