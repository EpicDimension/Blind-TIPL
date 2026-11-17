"""Measure PID service job latency and compare results with the compiler CLI.

Use --cli-only before the service is installed. With --gmp, measure references
for both backends and use GMP in the service. An attached --url needs
PID_SERVICE_TOKEN and measures only warm jobs. All managed databases and
virtual projects are temporary children of this checkout's build directory.

HTTP latency includes submission, status polling, and fetching the result.
The benchmark does not use idempotency keys, so each repeat enqueues a job.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
from math import ceil
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, perf_counter_ns, sleep
from urllib.parse import quote, urlsplit

from pid_service.protocol import RESULT_BYTES
from worker_lifetime import start_worker


ROOT = Path(__file__).resolve().parent
TERMINAL = {"succeeded", "failed", "cancelled"}
TARGET = 10**30 + 23
LEAF = "40\nprogram $move(x) { 0=[y] (x||y) }\n$move(41)\n"
LIBRARY = '20\nimport "sub/leaf.xd"\n$move(25)\n'
WIDE = ("program $wide(x) { 0=[result] (x||v0) " +
        " ".join(f"(v{i}||v{i+1})" for i in range(15)) + " (v15||result) }\n")
PARTIAL = """\
program $twice(t) {
  0=[x]
  1=[x]
  [t (x||y,z) (y||x) (z||x)]
}
7
$twice(1048576)
19
"""


@dataclass(frozen=True, slots=True)
class Work:
    name: str
    request: dict
    stdout: str
    returncode: int


def corpus():
    definitions = {"lib/common.xd": LIBRARY, "lib/sub/leaf.xd": LEAF, "lib/wide.xd": WIDE}
    entry = '10\nimport "lib/common.xd"\nimport "lib/wide.xd"\n' + f"$wide($move({TARGET}))\n"
    output = f"10\n20\n40\n41\n25\n{TARGET}\n"
    return (
        Work("imports", {"entry": "main.xd", "files": {**definitions, "main.xd": entry},
                         "optimize": True}, output, 0),
        Work("unoptimized", {"entry": "main.xd", "files": {**definitions, "main.xd": entry},
                              "optimize": False}, output, 0),
        Work("partial_failure", {"entry": "main.xd", "files": {"main.xd": PARTIAL},
                                 "optimize": True}, "7\n", 2),
    )


@dataclass(frozen=True, slots=True)
class Result:
    stdout: str
    stderr: str
    returncode: int


def output_text(text):
    return text.replace('\r\n', '\n')


def diagnostic_text(text, files):
    """Compare diagnostics across staging directories without dropping source labels."""
    text = output_text(text)
    absolute = r'(?:[A-Za-z]:[/\\]|/)(?:[^\r\n:()]*?[/\\])?'
    for name in sorted(files, key=len, reverse=True):
        source = re.escape(name).replace('/', r'[/\\]')
        text = re.sub(r'(?<![\w./\\])(?:' + absolute + ')?' + source + r'(?=:\d+)',
                      lambda _: name, text)
    return text


def quantiles(samples):
    ordered = sorted(samples)
    return {"samples": len(samples),
            **{f"p{p}_ms": round(ordered[ceil(p*len(ordered)/100)-1]/1e6, 6)
               for p in (50, 95, 99)}}


def environment():
    return dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")


def compiler(directory, work, executable, timeout):
    entry = directory / work.request["entry"]
    args = [sys.executable, "-B", "-m", "compiler", str(entry)]
    if executable is not None:
        args.extend(("--gmp", str(executable)))
    if not work.request["optimize"]:
        args.append("--no-optimize")
    start = perf_counter_ns()
    process = subprocess.run(args, cwd=ROOT, env=environment(), capture_output=True,
                             encoding="utf-8", timeout=timeout)
    duration = perf_counter_ns()-start
    # CLI source diagnostics include the absolute path of the reference bundle.
    # The API compares against the corresponding project-relative path.
    diagnostic = diagnostic_text(process.stderr, work.request['files'])
    result = Result(process.stdout, diagnostic, process.returncode)
    if (result.stdout, result.returncode) != (work.stdout, work.returncode):
        raise RuntimeError(f"{work.name}: invalid compiler oracle {result!r}")
    if bool(result.stderr) != bool(result.returncode):
        raise RuntimeError(f"{work.name}: unexpected compiler stderr {result.stderr!r}")
    return result, duration


def cli_references(root, bank, executable, rounds, timeout):
    backends = {"python": None}
    if executable:
        backends["gmp"] = executable
    references, timings = {}, {}
    for work in bank:
        project = root / work.name
        for name, source in work.request["files"].items():
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source.encode("utf-8"))
        for backend, native in backends.items():
            times = []
            for _ in range(rounds):
                result, duration = compiler(project, work, native, timeout)
                ref = references.setdefault(backend, {}).setdefault(work.name, result)
                if ref != result:
                    raise RuntimeError(f"{work.name}: {backend} compiler output changed between rounds")
                times.append(duration)
            timings.setdefault(backend, {})[work.name] = quantiles(times)
    fixture = root / 'imports' / 'lib' / 'wide.xd'
    compiled = subprocess.run([sys.executable, '-B', '-m', 'compiler', 'program', 'compile', str(fixture)],
                              cwd=ROOT, env=environment(), capture_output=True, encoding='utf-8',
                              timeout=timeout, check=True)
    bits = int(json.loads(compiled.stdout)['pid']).bit_length()
    if bits <= 64:
        raise RuntimeError('wide fixture no longer has a PID above 64 bits')
    return references, timings, bits


class ProtocolError(RuntimeError):
    pass


class Service:
    def __init__(self, url, token, poll_interval, timeout):
        origin = urlsplit(url)
        self.connection = HTTPSConnection if origin.scheme == 'https' else HTTPConnection
        self.host = origin.hostname
        self.port = origin.port
        self.prefix = origin.path.rstrip('/')
        self.token = token
        self.poll_interval = poll_interval
        self.timeout = timeout

    def request(self, route, payload=None, *, deadline=None, expect_json=True):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        method = 'POST' if payload is not None else 'GET'
        if payload is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        remaining = self.timeout if deadline is None else deadline-monotonic()
        if remaining <= 0:
            raise TimeoutError(f"deadline expired before {route}")
        connection = self.connection(self.host, self.port, timeout=min(remaining, self.timeout))
        try:
            connection.request(method, self.prefix+route, body=payload, headers=headers)
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    diagnostic = response.read(1000).decode('utf-8', errors='replace')
                    detail = diagnostic.replace(self.token, '<redacted>')
                    raise ProtocolError(f'{method} {route}: HTTP {response.status}: {detail}')
                raw = response.read(RESULT_BYTES + 1)
        finally:
            connection.close()
        if len(raw) > RESULT_BYTES:
            raise ProtocolError(f"{method} {route}: gateway response is too large")
        if expect_json:
            decoded = json.loads(raw)
            if not isinstance(decoded, dict):
                raise ProtocolError(f"{route}: expected a JSON object")
            return decoded

    def job(self, work, expected):
        began = perf_counter_ns()
        deadline = monotonic()+self.timeout
        submitted = self.request("/v1/jobs", work.request, deadline=deadline)
        acknowledged = perf_counter_ns()
        identifier = submitted.get("id")
        if not isinstance(identifier, str) or not identifier:
            raise ProtocolError("job response is missing its ID")
        state = submitted.get("state")
        root = "/v1/jobs/" + quote(identifier, safe="")
        polls = 0
        while state not in TERMINAL:
            if state not in {"queued", "running"}:
                raise ProtocolError(f"{root}: unknown state {state!r}")
            state = self.request(root, deadline=deadline).get("state")
            polls += 1
            if state in {"queued", "running"}:
                sleep(min(self.poll_interval, max(0, deadline-monotonic())))
        completed = perf_counter_ns()
        result = self.request(root + "/result", deadline=deadline)
        fields = result.get("stdout"), result.get("stderr"), result.get("returncode")
        if not (isinstance(fields[0], str) and isinstance(fields[1], str) and type(fields[2]) is int):
            raise ProtocolError(f"{root}: invalid output fields")
        actual = Result(output_text(fields[0]), diagnostic_text(fields[1], work.request['files']), fields[2])
        expected_state = "failed" if expected.returncode else "succeeded"
        if state != expected_state or actual != expected:
            raise ProtocolError(f"{work.name}: expected {expected_state} {expected!r}, got {state} {actual!r}")
        return (identifier, acknowledged-began, completed-began, perf_counter_ns()-began, polls)


def unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_for_health(service, process, startup_timeout):
    deadline = monotonic()+startup_timeout
    last_error = None
    while monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"service exited with code {process.returncode}")
        try:
            service.request("/healthz", deadline=min(deadline, monotonic()+1), expect_json=False)
        except (OSError, HTTPException, ProtocolError) as error:
            last_error = error
            sleep(min(0.02, max(0, deadline-monotonic())))
        else:
            return
    raise TimeoutError("service did not become healthy") from last_error


@contextmanager
def managed_service(folder, token, args):
    folder.mkdir()
    database = folder / "jobs.sqlite"
    port = unused_port()
    client = Service(f"http://127.0.0.1:{port}", token, args.poll_ms/1000, args.job_timeout)
    argv = [sys.executable, "-B", "-m", "pid_service", "serve", "--db", str(database),
            "--slots", str(args.slots), "--host", "127.0.0.1", "--port", str(port)]
    if args.gmp:
        argv.extend(("--gmp", str(args.gmp)))
    env = dict(environment(), PID_SERVICE_TOKEN=token)
    with TemporaryFile(dir=folder) as logs:
        started = perf_counter_ns()
        process = start_worker(subprocess.Popen, argv, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                               stdout=logs, stderr=subprocess.STDOUT)
        try:
            wait_for_health(client, process, args.startup_timeout)
            yield client, perf_counter_ns()-started, database
        except Exception as error:
            logs.seek(0)
            detail = logs.read(4000).decode("utf-8", errors="replace").replace(token, "<redacted>")
            if detail:
                raise RuntimeError(f'{error}\n{detail}') from error
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def measure_jobs(client, bank, references, rounds, parallelism):
    def query(work):
        return work.name, client.job(work, references[work.name])

    jobs = bank*rounds
    began = perf_counter_ns()
    if parallelism == 1:
        results = list(map(query, jobs))
    else:
        with ThreadPoolExecutor(max_workers=parallelism) as workers:
            results = list(workers.map(query, jobs))
    elapsed = perf_counter_ns()-began
    if len({row[0] for _, row in results}) != len(jobs):
        raise ProtocolError("service returned duplicate job IDs without idempotency keys")
    return {"jobs_per_second": round(len(jobs)*1e9/elapsed, 2),
            "latency": {work.name: job_metrics([row for name, row in results if name == work.name])
                        for work in bank}}


def job_metrics(results):
    return {"submit": quantiles([row[1] for row in results]),
            "terminal": quantiles([row[2] for row in results]),
            "result": quantiles([row[3] for row in results]),
            "status_polls": sum(row[4] for row in results)}


def warmed(client, bank, references, args):
    for work in bank:
        client.job(work, references[work.name])
    return {"serial": measure_jobs(client, bank, references, args.samples, 1),
            "parallel": measure_jobs(client, bank, references, args.samples, args.concurrency)}


def report_http(root, bank, references, args):
    if args.url:
        client = Service(args.url, os.environ["PID_SERVICE_TOKEN"], args.poll_ms/1000, args.job_timeout)
        client.request("/healthz", expect_json=False)
        return {"warm": warmed(client, bank, references, args)}
    token = secrets.token_urlsafe(24)
    startups, first = [], []
    work = bank[0]
    for round_number in range(args.cold_rounds):
        with managed_service(root / ("service-" + str(round_number)), token, args) as (client, startup, database):
            startups.append(startup)
            first.append(client.job(work, references[work.name]))
            if round_number == args.cold_rounds-1:
                hot = warmed(client, bank, references, args)
                db_size = database.stat().st_size
    return {"startup": quantiles(startups), "first_job": job_metrics(first), "warm": hot,
            "job_database_file_bytes": db_size}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cli-only", action="store_true")
    mode.add_argument("--url", help="attach to a running service using PID_SERVICE_TOKEN")
    parser.add_argument("--gmp", type=Path)
    parser.add_argument("--samples", type=int, default=12, help="warm samples per case and mode")
    parser.add_argument("--cli-samples", type=int, default=3, help="new CLI processes per case and backend")
    parser.add_argument("--cold-rounds", type=int, default=3)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--slots", type=int, default=2, help="worker slots for the managed service")
    parser.add_argument("--poll-ms", type=float, default=10)
    parser.add_argument("--startup-timeout", type=float, default=25)
    parser.add_argument("--job-timeout", type=float, default=30)
    args = parser.parse_args()
    if min(args.samples, args.cli_samples, args.cold_rounds, args.concurrency, args.slots) < 1:
        parser.error("sample counts, concurrency, and slots must be positive")
    if min(args.poll_ms, args.startup_timeout, args.job_timeout) <= 0:
        parser.error("poll interval and deadlines must be positive")
    if args.url:
        url = urlsplit(args.url)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                or url.query or url.fragment):
            parser.error("--url must be an HTTP(S) service base URL")
        if not os.environ.get("PID_SERVICE_TOKEN"):
            parser.error("--url requires PID_SERVICE_TOKEN")
    if args.gmp:
        args.gmp = args.gmp.resolve()
        if not args.gmp.is_file():
            parser.error(f"missing native executable: {args.gmp}")
    bank = corpus()
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=build, prefix="pid-service-benchmark-") as folder:
        root = Path(folder)
        references, timings, bits = cli_references(root, bank, args.gmp, args.cli_samples, args.job_timeout)
        report = {"compiler_processes": timings, "fixture_pid_bits": bits}
        if not args.cli_only:
            backend = "gmp" if args.gmp else "python"
            report["service"] = {"backend": backend, "slots": None if args.url else args.slots,
                                 "concurrency": args.concurrency, "poll_ms": args.poll_ms,
                                 **report_http(root, bank, references[backend], args)}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
