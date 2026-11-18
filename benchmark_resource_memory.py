"""Isolated native GMP/C++ payload accounting for the resource optimizations.

The instrumented engine is copied and built below build/, leaving production
binaries alone. Reported payload excludes allocator headers and process RSS.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

from benchmark_resource_optimizations import small_workloads, large_workloads, HERE
from native_test_paths import CODEPP, project_file

FILES = ('d0.cpp', 'd0.hpp', 'pid.c', 'pid.h', 'build.ps1')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', default='5072aae')
    parser.add_argument('--only', nargs='*', default=[])
    parser.add_argument('--skip-build', action='store_true')
    parser.add_argument('--output', type=Path, default=HERE/'build/resource_optimizations_memory.json')
    args = parser.parse_args()
    if HERE not in args.output.resolve().parents:
        parser.error('output must stay in the repository')
    commit = subprocess.check_output(['git', 'rev-parse', '--verify', args.baseline+'^{commit}'], cwd=HERE).decode().strip()
    work = HERE/'build/opt_resources_memory'
    binaries, versions = [], {}
    for version in ('baseline', 'current'):
        folder = work/version
        folder.mkdir(parents=True, exist_ok=True)
        if not args.skip_build:
            for name in FILES:
                data = (subprocess.check_output(['git', 'show', commit+':'+name], cwd=HERE)
                        if version == 'baseline' else project_file(name).read_bytes())
                (folder/name).write_bytes(data)
            if version == 'current':
                shutil.copyfile(project_file('build_tools.ps1'), folder/'build_tools.ps1')
                for header in CODEPP.iterdir():
                    if header.is_file() and header.suffix in ('.h', '.hpp', '.inc') and not (folder/header.name).exists():
                        shutil.copyfile(header, folder/header.name)
            shutil.copyfile(project_file('benchmark_resource_memory.cpp'), folder/'d0_main.cpp')
            subprocess.run(['pwsh', '-NoProfile', '-File', str(folder/'build.ps1'),
                            '-D0', '-OutputName', 'resmem.exe'], cwd=HERE, check=True)
        binary = folder/'build/resmem.exe'
        binaries.append(binary)
        versions[version] = dict(binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            source_sha256={name: hashlib.sha256((folder/name).read_bytes()).hexdigest() for name in FILES})
    selected = [case for case in (*small_workloads(), *large_workloads())
                if case['kind'] == 'program' and (not args.only or case['name'] in args.only)]
    commands = [f"{case['name']} {case['pid']} {case['T']} {case['stop']} {len(case['values'])} "+
                ' '.join(map(str, case['values'])) for case in selected]
    report = dict(format='pid-resources-memory-comparison-v1', baseline_commit=commit,
        utc=datetime.now(timezone.utc).isoformat(), versions=versions,
        measurement='GMP memory hooks and global operator new/delete requested payload; allocator headers excluded; not RSS.',
        stages='Cook, cold apply/first_zero, warm apply/first_zero, 32 warm pairs, full Engine destruction.',
        status='RUNNING', baseline=[], current=[])
    for version, binary in zip(('baseline', 'current'), binaries):
        result = subprocess.run([str(binary)], input='\n'.join(commands)+'\n',
                                text=True, capture_output=True, check=True, cwd=HERE)
        report[version] = [json.loads(line) for line in result.stdout.splitlines()]
        assert len(report[version]) == len(commands)
        assert all(item['engine_destroyed']['clean'] for item in report[version])
    for old, new in zip(report['baseline'], report['current']):
        assert old['name'] == new['name']
        a, b = old['learned_retained_payload'], new['learned_retained_payload']
        print(old['name'], 'GMP', a['gmp'], b['gmp'], 'C++', a['cpp'], b['cpp'], flush=True)
    report['status'] = 'PASS'
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')


if __name__ == '__main__':
    main()
