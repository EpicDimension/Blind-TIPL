"""Run the GNU Make incremental build regressions with GCC and Linux readelf."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]


def make(directory, *arguments, env=None, check=True):
    result = subprocess.run(
        ['make', '--no-print-directory', 'CC=gcc', 'CXX=g++',
         f'BUILD_DIR={directory}', *arguments],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    if check and result.returncode:
        raise RuntimeError(result.stdout + result.stderr)
    return result


def revisions(paths):
    return tuple(path.stat().st_mtime_ns for path in paths)


def runpath(path, expected):
    result = subprocess.check_output(['readelf', '-d', path], text=True)
    entries = [line for line in result.splitlines() if '(RUNPATH)' in line or '(RPATH)' in line]
    assert any(f'[{expected}]' in line for line in entries), entries


def validate_paths(directory):
    relative = directory.relative_to(ROOT).as_posix()
    for name in (relative, directory, relative + '/'):
        # The normal C test corpus is exercised by the integrated suite.
        result = make(name, 'check', 'PYTHON=true')
        assert f'"{directory}/test_api"' in result.stdout, result.stdout
    result = make('', '-n', 'check', check=False)
    assert result.returncode and 'BUILD_DIR must name a directory' in result.stderr, result.stderr


def validate_sqlite(directory, header_dir):
    header_dir.mkdir()
    header = header_dir/'sqlite3.h'
    header.write_bytes(
        b'#ifndef T36_CALLER\n#error CPPFLAGS was not passed\n#endif\n'
        + (ROOT/'Codepp/sqlite3.h').read_bytes()
    )
    target = directory/'test_sqlite_profile.o'
    make(directory, 'CPPFLAGS=-DT36_CALLER=1', f'SQLITE_CFLAGS=-I{header_dir}', str(target))
    dependencies = target.with_suffix('.d').read_text()
    assert str(header) in dependencies, dependencies


def validate_signatures(directory):
    programs = tuple(directory/name for name in ('pid', 'test_console_terminal_native'))
    objects = tuple(directory/f'{name}.o' for name in ('pid_codec', 'main', 'test_console_terminal_native'))
    targets = tuple(map(str, programs))
    first, second = directory.parent/'first', directory.parent/'second'
    first.mkdir()
    second.mkdir()
    env = dict(os.environ, COMPILER_PATH=str(first), LD_RUN_PATH=str(first))
    make(directory, 'LDFLAGS=', *targets, env=env)
    initial = revisions(objects + programs)
    make(directory, 'LDFLAGS=', *targets, env=env)
    assert revisions(objects + programs) == initial

    env['COMPILER_PATH'] = str(second)
    make(directory, 'LDFLAGS=', *targets, env=env)
    after_compiler = revisions(objects + programs)
    assert all(before != after for before, after in zip(initial, after_compiler)), after_compiler
    runpath(programs[0], first)

    env['LD_RUN_PATH'] = str(second)
    make(directory, 'LDFLAGS=', *targets, env=env)
    after_linker = revisions(objects + programs)
    assert after_linker[:len(objects)] == after_compiler[:len(objects)], after_linker
    assert all(before != after for before, after in
               zip(after_compiler[len(objects):], after_linker[len(objects):])), after_linker
    runpath(programs[0], second)

    flags = ("LDFLAGS=-Wl,-rpath,'$$ORIGIN/t36'", 'CPPFLAGS=-DT36_REBUILD=1')
    literal_paths = tuple(directory.parent/f'${letter}tools' for letter in ('O', 'A'))
    previous = revisions(objects)
    for path in literal_paths:
        path.mkdir()
        env['PATH'] = os.pathsep.join((os.environ['PATH'], str(path)))
        make(directory, *flags, *targets, env=env)
        current = revisions(objects)
        assert all(before != after for before, after in zip(previous, current)), current
        previous = current
        assert f'PATH={env["PATH"]}' in (directory/'.c-config').read_text().splitlines()
    signature = (directory/'.link-config').read_text().splitlines()
    assert "LDFLAGS=-Wl,-rpath,'$ORIGIN/t36'" in signature, signature
    runpath(programs[0], '$ORIGIN/t36')
    stable = revisions(objects + programs)
    make(directory, *flags, *targets, env=env)
    assert revisions(objects + programs) == stable


def main():
    build = ROOT/'build'
    build.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=build, prefix='make-incremental-') as temporary:
        folder = Path(temporary)
        validate_paths(folder/'paths')
        validate_sqlite(folder/'sqlite', folder/'include')
        validate_signatures(folder/'signatures')
    print('PASS: GNU Make destinations, SQLite includes, incremental signatures and RPATH')


if __name__ == '__main__':
    main()
