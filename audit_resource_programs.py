"""Capture the native engine and audit L0 programs against ordered GMP semantics.

Examples (all outputs stay in the repository build directory):
  python -B audit_resource_programs.py --ranges profile
  python -B audit_resource_programs.py --ranges million --samples 5
  python -B audit_resource_programs.py --ranges full --samples 5

The full run also compares every structural classification with the saved
two-bit census. First-zero assertions use literal hits or exact repeated states;
an unobserved zero beyond 257 is explicitly recorded as unvalidated.
"""
import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

from native_test_paths import CODEPP, project_file


HERE = Path(__file__).resolve().parent
SOURCES = ('d0.cpp', 'd0.hpp', 'pid.c', 'pid.h', 'build.ps1',
           'audit_resource_programs.cpp', 'audit_resource_programs.py')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def constrain_process(process, core):
    if core is None:
        return
    if os.name != 'nt':
        os.sched_setaffinity(process.pid, {core})
        return
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.SetProcessAffinityMask.argtypes = (wintypes.HANDLE, ctypes.c_size_t)
    kernel.SetProcessAffinityMask.restype = wintypes.BOOL
    kernel.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.SetPriorityClass.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x0200 | 0x0400, False, process.pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel.SetProcessAffinityMask(handle, 1 << core):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel.SetPriorityClass(handle, 0x00004000):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def capture(folder, build=True):
    if not folder.is_relative_to((HERE/'build').resolve()):
        raise ValueError('capture must stay inside the repository build directory')
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder/'captured_sha256.json'
    if build:
        hashes = {name: sha(project_file(name)) for name in SOURCES}
        for name in SOURCES:
            target = 'd0_main.cpp' if name == 'audit_resource_programs.cpp' else name
            shutil.copyfile(project_file(name), folder/target)
        if hashes != {name: sha(project_file(name)) for name in SOURCES}:
            raise RuntimeError('production sources changed during capture; retry after freezing')
        shutil.copyfile(project_file('build_tools.ps1'), folder/'build_tools.ps1')
        for header in CODEPP.iterdir():
            if header.is_file() and header.suffix in ('.h', '.hpp', '.inc'):
                target = folder/header.name
                if not target.exists():
                    shutil.copyfile(header, target)
        manifest.write_text(json.dumps(hashes, indent=2)+'\n')
        if os.name == 'nt':
            subprocess.run(['pwsh', '-NoProfile', '-File', str(folder/'build.ps1'),
                            '-D0', '-NoSqlite', '-OutputName', 'auditor.exe'], cwd=HERE, check=True)
        else:
            output = folder/'build'
            output.mkdir(exist_ok=True)
            subprocess.run(['cc', '-O2', '-std=c99', '-c', str(folder/'pid.c'),
                            '-o', str(output/'pid.o')], cwd=HERE, check=True)
            subprocess.run(['c++', '-O2', '-std=c++17', str(folder/'d0.cpp'),
                            str(folder/'d0_main.cpp'), str(output/'pid.o'), '-lgmp',
                            '-o', str(output/'auditor')], cwd=HERE, check=True)
    hashes = json.loads(manifest.read_text())
    for name, digest in hashes.items():
        target = 'd0_main.cpp' if name == 'audit_resource_programs.cpp' else name
        if sha(folder/target) != digest:
            raise RuntimeError('captured source changed: '+name)
    executable = folder/'build'/('auditor.exe' if os.name == 'nt' else 'auditor')
    return executable, hashes


def census_maps(database, folder):
    if not database.is_file():
        raise FileNotFoundError('build the census first: '+str(database))
    with sqlite3.connect(database.resolve().as_uri()+'?mode=ro', uri=True) as connection:
        records = connection.execute('SELECT start,stop,map_sha256,map_2bit FROM census_l0_ranges ORDER BY start').fetchall()
    result = []
    for start, stop, digest, data in records:
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('reference census map hash differs')
        path = folder/f'census_{start}_{stop}.map'
        path.write_bytes(data)
        result.append(dict(start=start, stop=stop, sha256=digest, path=str(path)))
    return result


def run_range(executable, start, stop, samples, new_only, progress, maps, folder, core):
    reference = next(record for record in maps if record['start'] <= start and stop <= record['stop'])
    command = [str(executable), str(start), str(stop-start), str(samples), str(progress),
               'new' if new_only else 'all', reference['path'], str(reference['start'])]
    logfile = folder/f'audit_{start}_{stop}.jsonl'
    errors = folder/f'audit_{start}_{stop}.errors'
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    final = None
    with errors.open('w') as stderr, logfile.open('w') as output:
        process = subprocess.Popen(command, cwd=HERE, stdout=subprocess.PIPE, stderr=stderr,
                                   text=True, encoding='ascii', creationflags=flags)
        try:
            constrain_process(process, core)
            for line in process.stdout:
                output.write(line)
                output.flush()
                record = json.loads(line)
                print(json.dumps(dict(start=start, stop=stop, **record)), flush=True)
                if record['status'] == 'PASS':
                    final = record
            code = process.wait()
        except BaseException:
            process.terminate()
            process.wait()
            raise
        finally:
            process.stdout.close()
    if code or final is None:
        raise RuntimeError(f'native audit failed ({code}): {errors.read_text()}')
    if final['census_map_checks'] != stop-start:
        raise AssertionError('not every PID was checked against the saved census')
    return dict(start=start, stop=stop, log=str(logfile), reference_map_sha256=reference['sha256'], **final)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture', type=Path, default=HERE/'build/resource_full_audit')
    parser.add_argument('--ranges', choices=('profile', 'million', 'full'), default='profile')
    parser.add_argument('--profile-count', type=int, default=10000)
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--new-only', action='store_true')
    parser.add_argument('--no-build', action='store_true')
    parser.add_argument('--census', type=Path, default=HERE/'build/census_l0.sqlite3')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--core', type=int)
    parser.add_argument('--progress', type=int, default=1 << 20)
    args = parser.parse_args()
    if args.samples < 1 or args.profile_count < 1:
        parser.error('sample and profile counts must be positive')
    folder = args.capture.resolve()
    executable, hashes = capture(folder, not args.no_build)
    maps = census_maps(args.census, folder)
    count = args.profile_count if args.ranges == 'profile' else (1 << 20)
    ranges = [(1, 1+count), ((1 << 32)-count, 1 << 32)]
    if args.ranges == 'full':
        ranges = [(1, 1 << 24), ((1 << 32)-(1 << 24), 1 << 32)]
    result = dict(status='RUNNING', created_utc=datetime.now(timezone.utc).isoformat(),
                  source_sha256=hashes, executable_sha256=sha(executable), samples=args.samples,
                  core=args.core, new_only=args.new_only,
                  input_classes=['random 0..7', 'dense 1..7', 'random plus one 128-bit quantity',
                                 'one positive variable', 'two positive variables'][:args.samples],
                  first_zero_oracle='Literal hits through 257; exact numeric cycle repetition or never-consumed source proves NEVER; other absent hits remain explicitly unvalidated.',
                  ranges=[])
    destination = (args.output or folder/'report.json').resolve()
    if not destination.is_relative_to(HERE):
        raise ValueError('report must stay inside the repository')
    for start, stop in ranges:
        record = run_range(executable, start, stop, args.samples, args.new_only,
                           args.progress, maps, folder, args.core)
        result['ranges'].append(record)
        destination.write_text(json.dumps(result, indent=2)+'\n')
    result['current_sources_unchanged'] = hashes == {name: sha(HERE/name) for name in SOURCES}
    result['status'] = 'PASS'
    result['finished_utc'] = datetime.now(timezone.utc).isoformat()
    destination.write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(dict(status='PASS', report=str(destination),
                         current_sources_unchanged=result['current_sources_unchanged'])))


if __name__ == '__main__':
    main()
