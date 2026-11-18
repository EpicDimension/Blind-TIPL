"""Exercise an installed platform wheel from outside the source tree."""

import argparse
from contextlib import closing
from importlib.metadata import distribution
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from compiler.backends import GmpEvaluator, WorkerMemoryError
from d0_sqlite import SqliteWindow, save
from pid_system import decode, encode
from pid_system.engine import Pool, bundled_gmp_executable


def run_batch(executable, commands, cwd, *, fault=None):
    environment = dict(os.environ)
    if fault is not None:
        environment.update(PID_TEST_WORKER_REQUEST=fault, PID_TEST_WORKER_BOUNDARY='after_checkpoint')
    result = subprocess.run([executable, '--batch'], cwd=cwd, env=environment, encoding='utf-8',
                            input='\n'.join(commands) + '\n', capture_output=True, check=True, timeout=90)
    assert not result.stderr, result.stderr
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(replies) == len(commands), replies
    return replies


def evaluated(values, steps, first_zero, terminated):
    return dict(values=list(values), steps=steps, first_zero=first_zero, terminated=terminated)


def check_stop_and_sqlite(executable, scratch):
    source = scratch / 'Python caché.sqlite'
    saved = scratch / 'GMP caché.sqlite'
    pool = Pool()
    plan = pool.analyze(7)
    horizon = 1 << 96
    expected = plan.evaluate((3, 4), horizon, stop_variable=0)
    assert pool.stats()['successor_computations'] > 0
    pool.save(source)

    large_pid = 41989341653181212055370
    assert encode(decode(large_pid))[0] == large_pid
    large_plan = pool.analyze(large_pid)
    large_input = (1,) * large_plan.width
    drain, _ = encode((((0, 1), (), (2,)), ((2,), (), (1,))))
    with GmpEvaluator(executable, timeout=30).session() as engine:
        process = engine._process
        assert process._pid_compiler_wire

        def request(command):
            return engine._request(process, command, command.split(' ', 1)[0])

        assert request(f'loadselectedlearned 1 7 - - - - "{source}"') == {'loaded': 1}
        assert engine.apply(7, (3, 4)) == (0, 7)
        assert request('stats')['successor_computations'] == 0
        assert request(f'evaluatel0 0 {horizon} 0 2 3 4') == evaluated((0, 7), 1, 1, True)
        assert request(f'evaluatel0 0 {horizon} 0 2 0 7') == evaluated((0, 7), 0, 0, True)
        assert request(f'evaluatel0 0 {horizon} 1 2 3 4') == evaluated((0, 7), horizon, None, False)
        assert engine.apply(large_pid, large_input) == large_plan.apply(large_input)
        identifier = request(f'analyze {drain}')['id']
        assert request(f'evaluatel0 {identifier} {horizon} 0 3 {horizon + 1} 1 0') == evaluated(
            (1, 1, 0), horizon, horizon + 1, False)
        assert request(f'save "{saved}"') == {'saved': True}

    restored = Pool().load(saved, programs=[7])
    assert restored.stats()['analyses'] == 1
    assert restored.analyze(7).evaluate((3, 4), horizon, stop_variable=0) == expected
    assert restored.stats()['successor_computations'] == 0


def check_oom(executable, scratch):
    oom_message = 'GMP worker ran out of memory'
    with patch.dict(os.environ, PID_WORKER_MEMORY_MB='96'):
        with GmpEvaluator(executable, max_bits=None, max_instructions=None, timeout=30).session() as engine:
            process = engine._process
            assert process._pid_compiler_wire
            assert engine.apply(7, (3, 4)) == (0, 7)
            assert engine.apply(22512575, (5, 1, 0, 0)) == (0, 32, 0, 0)
            handles = dict(engine._analyses)
            try:
                engine.apply(22512575, (950_000_000, 1, 0, 0))
            except WorkerMemoryError:
                pass
            else:
                raise AssertionError('Expected a real allocation failure under the worker memory limit')
            assert engine._process is process and engine._analyses == handles
            assert engine.apply(7, (3, 4)) == (0, 7)
            assert engine.apply(22512575, (5, 1, 0, 0)) == (0, 32, 0, 0)
            assert engine._request(process, 'stats', 'stats')['successor_computations'] == 0

    database = scratch / 'interrupted.sqlite'
    save = f'save "{database.name}"'
    _, first, interrupted, recovered = run_batch(
        executable, ('analyze 7', 'evaluatel0 0 8 0 2 3 4', save, 'evaluatel0 0 8 0 2 9 4'),
        scratch, fault=save,
    )
    assert first == evaluated((0, 7), 1, 1, True)
    assert oom_message in interrupted['error'] and 'the SQLite save may have committed' in interrupted['error']
    assert recovered == evaluated((0, 13), 1, 1, True)
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute('PRAGMA quick_check').fetchone() == ('ok',)
    stored = Pool().load(database, programs=[7])
    assert stored.analyze(7).evaluate((3, 4), 8, stop_variable=0).values == (0, 7)


def check_wal_full(executable, scratch):
    database = scratch / 'wal.sqlite'
    pool = Pool()
    pool.analyze(7).apply((3, 4))
    count = 'SELECT count(*) FROM l0_programs'
    with SqliteWindow(database, wal_full=True) as window:
        save(pool, database, connection=window)
        with closing(sqlite3.connect(database, isolation_level=None)) as reader:
            assert reader.execute('PRAGMA journal_mode').fetchone() == ('wal',)
            reader.execute('BEGIN')
            assert reader.execute(count).fetchone() == (1,)
            loaded, program, checkpoint = run_batch(executable, (
                f'load "{database}"', 'analyze 11', f'servicecheckpoint "{database}"',
            ), scratch)
            assert loaded['loaded'] and 'id' in program and checkpoint['saved']
            assert reader.execute(count).fetchone() == (1,)
            reader.rollback()
            assert reader.execute(count).fetchone() == (2,)
    with closing(sqlite3.connect(database)) as reader:
        assert reader.execute('PRAGMA quick_check').fetchone() == ('ok',)
    assert Pool().load(database).stats()['analyses'] == 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('platform', help='platform tag expected in the installed wheel')
    args = parser.parse_args()
    package = distribution('blind_tipl')
    wheel = package.read_text('WHEEL').splitlines()
    assert 'Root-Is-Purelib: false' in wheel, wheel
    assert f'Tag: py3-none-{args.platform}' in wheel, wheel
    executable = bundled_gmp_executable()
    assert executable.is_relative_to(Path(sys.prefix).resolve()), executable

    with TemporaryDirectory(prefix='blind instalación ') as directory:
        scratch = Path(directory)
        check_stop_and_sqlite(executable, scratch)
        print('Native PID, exact STOP and cross-runtime SQLite: PASS', flush=True)
        if SqliteWindow.wal_full_available():
            check_wal_full(executable, scratch)
            print('Cross-runtime WAL FULL with a pinned reader: PASS', flush=True)
        else:
            print(f'WAL FULL skipped with Python SQLite {sqlite3.sqlite_version}', flush=True)
        check_oom(executable, scratch)
        print('Real worker OOM, retained learning and interrupted SQLite save: PASS', flush=True)
        compiler = subprocess.run(
            [sys.executable, '-I', '-m', 'compiler', '-', '--bundled-gmp'], cwd=scratch,
            input='program $move(x,y) {\n    0=[x,y]\n    (x||y)\n}\n$move(3,4)\n',
            encoding='utf-8', capture_output=True, check=True, timeout=60,
        )
        assert compiler.stdout.strip() == '0 7', compiler.stdout
    print(f'Installed blind_tipl {package.version} {args.platform}: PASS')


if __name__ == '__main__':
    main()
