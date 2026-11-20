"""Save a validation command, its provenance, and its output together."""

import argparse
from datetime import datetime, timezone
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from time import perf_counter


_PROFILE_VARIABLES = (
    'ASAN_OPTIONS', 'UBSAN_OPTIONS', 'PID_TEST_SANITIZED', 'PID_TEST_NATIVE_DIR',
    'PID_PRIVATE_PYTHON_SQLITE', 'PID_TEST_REQUIRE_MCP', 'PID_WORKER_MEMORY_MB', 'PID_C_EXE', 'D0_CPP_EXE',
    'OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'GOTO_NUM_THREADS', 'PYTHONHASHSEED',
)


def _git(*args):
    return subprocess.check_output(['git', *args])


def _package_version(name):
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _fingerprint(path):
    if not path.is_file():
        return {'path': str(path), 'missing': True}
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while data := stream.read(1 << 20):
            digest.update(data)
        size = stream.tell()
    return {'path': str(path), 'bytes': size, 'sha256': digest.hexdigest()}


def _environment():
    return {
        'platform': platform.platform(),
        'processor': platform.processor(),
        'python': {'executable': sys.executable, 'version': sys.version,
                   'sqlite': sqlite3.sqlite_version},
        'packages': {name: _package_version(name) for name in ('numpy', 'gmpy2', 'ruff', 'mcp', 'mariadb')},
        'variables': {name: os.environ[name] for name in _PROFILE_VARIABLES if name in os.environ},
    }


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifact', action='append', type=Path, default=[],
                        help='fingerprint a binary, runtime or result file after the run')
    parser.add_argument('manifest', type=Path, help='new JSON file next to the command log')
    split = args.index('--') if '--' in args else len(args)
    command = args[split+1:]
    args = parser.parse_args(args[:split])
    if not command:
        parser.error('supply a command after --')
    manifest = args.manifest
    if manifest.suffix.lower() != '.json':
        parser.error('the manifest path must end in .json')
    manifest.parent.mkdir(parents=True, exist_ok=True)
    log = manifest.with_suffix('.log')
    if manifest.exists() or log.exists():
        parser.error('choose an unused manifest path')

    status = _git('status', '--porcelain=v1', '--untracked-files=all').decode('utf-8').splitlines()
    source = {'commit': _git('rev-parse', 'HEAD').decode('ascii').strip(), 'status': status}
    if status:
        source['tracked_diff_sha256'] = hashlib.sha256(_git('diff', '--binary', 'HEAD', '--')).hexdigest()
    evidence = {'schema': 1, 'command': command, 'cwd': str(Path.cwd()),
                'started_utc': datetime.now(timezone.utc).isoformat(), 'source': source,
                'environment': _environment()}

    start = perf_counter()
    with log.open('xb') as stream:
        try:
            code = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT).returncode
        except OSError as error:
            stream.write((str(error)+'\n').encode('utf-8', 'replace'))
            code = 1
    evidence.update(returncode=code, seconds=perf_counter()-start, log=_fingerprint(log),
                    artifacts=[_fingerprint(path) for path in args.artifact])
    with manifest.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(evidence, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(f'{manifest} ({log}, exit {code})')
    return code if code >= 0 else 128-code


if __name__ == '__main__':
    sys.exit(main())
