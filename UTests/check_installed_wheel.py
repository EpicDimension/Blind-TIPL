"""Check the installed wheel from outside the checkout with Python -I."""

import argparse
import asyncio
from importlib.metadata import distribution
from importlib.util import find_spec
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

import pid_system
from pid_system.engine import Pool, bundled_gmp_executable
from lifetime import start_worker


def run_module(module, *arguments, source=None):
    return subprocess.run(
        [sys.executable, '-I', '-m', module, *arguments],
        check=True, input=source, stdout=subprocess.PIPE, text=True,
    ).stdout


def check_mcp(scratch, bundle, *, required):
    if find_spec("mcp") is None:
        if required:
            raise RuntimeError("installed-wheel MCP smoke requires the optional MCP SDK")
        print("Installed-wheel MCP smoke requires the optional MCP SDK", flush=True)
        return

    from mcp import Client, StdioServerParameters

    environment = dict(os.environ, PID_SERVICE_TOKEN="installed-wheel-local-token")
    ready = Queue()

    async def round_trip(url):
        parameters = StdioServerParameters(
            command=sys.executable, args=["-I", "-m", "pid_service", "mcp", "--url", url],
            cwd=str(scratch), env=environment,
        )
        async with Client(parameters, read_timeout_seconds=15) as client:
            tools = (await client.list_tools()).tools
            assert {tool.name for tool in tools} == {"pid_submit", "pid_status", "pid_result", "pid_cancel"}
            sent = await client.call_tool("pid_submit", {**bundle, "key": "installed-wheel-multifile"})
            assert not sent.is_error, sent.content
            ticket = sent.structured_content
            for _ in range(20):
                reply = await client.call_tool("pid_result", {"job_id": ticket["id"], "wait_ms": 500})
                assert not reply.is_error, reply.content
                result = reply.structured_content
                if result["state"] in ("succeeded", "failed", "cancelled"):
                    break
            else:
                raise AssertionError("installed-wheel MCP job did not finish")
            assert (result["state"], result["stdout"], result["stderr"], result["returncode"]) == (
                "succeeded", "0 7\n", "", 0), result
            retried = await client.call_tool("pid_submit", {**bundle, "key": "installed-wheel-multifile"})
            assert not retried.is_error and retried.structured_content["id"] == ticket["id"]

    with (scratch / "service.log").open("w", encoding="utf-8") as diagnostics:
        command = [sys.executable, "-I", "-m", "pid_service", "serve", "--db",
                   str(scratch / "jobs.sqlite"), "--slots", "1", "--port", "0", "--work-dir", str(scratch)]
        with start_worker(subprocess.Popen, command, cwd=scratch, env=environment,
                          stdout=subprocess.PIPE, stderr=diagnostics, text=True) as process:
            reader = Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True)
            reader.start()
            try:
                url = ready.get(timeout=15).strip()
                assert url.startswith("http://127.0.0.1:"), url
                asyncio.run(round_trip(url))
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
                reader.join(timeout=1)
                process.stdout.close()
    print("Installed-wheel multi-file MCP round trip passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-mcp", action="store_true",
                        help="require the optional MCP round trip in this installed environment")
    args = parser.parse_args()
    assert Path(pid_system.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    package = distribution('blind_tipl')
    assert package.metadata['Summary'] == 'The Integer Programming Language'
    assert 'Root-Is-Purelib: true' in package.read_text('WHEEL').splitlines()
    assert all(path.parts[:2] != ('pid_system', '_native') for path in package.files)
    try:
        bundled_gmp_executable()
    except FileNotFoundError:
        pass
    else:
        raise AssertionError('The universal wheel must not contain the platform executable')
    pid = 41989341653181212055370
    assert pid_system.encode(pid_system.decode(pid))[0] == pid

    with TemporaryDirectory(dir=Path.cwd(), prefix="wheel-smoke-") as directory:
        scratch = Path(directory)
        pool = Pool()
        program = pool.analyze(7)
        values = (3, 4)
        before_stop = program.evaluate(values, steps=0, stop_variable=0)
        assert (before_stop.values, before_stop.terminated) == (values, False)
        result = program.evaluate(values, steps=2, stop_variable=0)
        assert (result.values, result.steps, result.first_zero, result.terminated) == ((0, 7), 1, 1, True)

        cache = scratch / 'cache.sqlite'
        pool.save(cache)
        restored = Pool().load(cache, programs=[7])
        assert restored.stats()['analyses'] == 1
        assert restored.analyze(7).evaluate(values, steps=2, stop_variable=0) == result
        assert restored.stats()['successor_computations'] == 0

        library = 'program $move(x,y) {\n    0=[x,y]\n    (x||y)\n}\n'
        entry = 'import "lib/move.xd"\n$move(3,4)\n'
        (scratch / "lib").mkdir()
        (scratch / "lib" / "move.xd").write_text(library, encoding="utf-8")
        script = scratch / 'smoke.xd'
        script.write_text(entry, encoding='utf-8')
        assert run_module('compiler', str(script)).strip() == '0 7'
        bundle = {"entry": "smoke.xd", "files": {"smoke.xd": entry, "lib/move.xd": library}}
        check_mcp(scratch, bundle, required=args.require_mcp)

    assert '0 7' in run_module('console', source='7\n3 4\n0\n')
    run_module('pid_service', '--help')
    print(f"Installed {package.metadata['Name']} {package.version} smoke checks passed")


if __name__ == '__main__':
    main()
