"""Resumable global D0 first-zero proof audit across both PID bands."""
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
    parser.add_argument('--exe', type=Path, default=HERE/'build/global_d0_zero_v1/audit_d0_zero_native.exe')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--chunk', type=int, default=1 << 18)
    parser.add_argument('--batch', type=int, default=256)
    parser.add_argument('--pilot', type=int)
    parser.add_argument('--all-mask-width', type=int, default=5)
    args = parser.parse_args()
    output, exe = args.output.resolve(), args.exe.resolve()
    if not output.is_relative_to(HERE):
        raise ValueError('output must remain inside the repository')
    sha = hashlib.sha256(exe.read_bytes()).hexdigest()
    if not 0 <= args.all_mask_width <= 16:
        raise ValueError('all-mask-width must be in 0..16')
    report = dict(format='L0-D0-global-first-zero-Boolean-orbit-audit-v1',
                  status='RUNNING', created_utc=datetime.now(timezone.utc).isoformat(),
                  executable=str(exe), executable_sha256=sha,
                  driver_sha256=hashlib.sha256(project_file('audit_d0_zero_native.cpp').read_bytes()).hexdigest(),
                  chunk=args.chunk, batch=args.batch, all_mask_width=args.all_mask_width, records=[],
                  caveat='PID numbering is L0 D0, distinct from the all-delta L0 census numbering. '
                         'All input masks are checked through width all_mask_width; larger widths use all singleton/complement masks plus four deterministic mixed masks and0/full. '
                         'The independent original-PC Boolean interpreter visits a complete orbit. NEVER is a global result, not an absence before T. '
                         'Every1024th mask additionally tests mask_after with a4097-bit horizon. Engine batches are validation lifetimes, not cache purges.')
    if output.exists():
        old = json.loads(output.read_text())
        for key in ('format', 'executable_sha256', 'driver_sha256', 'chunk', 'batch', 'all_mask_width'):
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
            command.append(str(args.all_mask_width))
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
            report['checked_masks'] = sum(r['masks'] for r in report['records'])
            report['global_never'] = sum(r['never'] for r in report['records'])
            report['found_dates'] = sum(r['found'] for r in report['records'])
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
