"""Observe real HTTPS routing and native cooking with two live slots."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing, contextmanager
import json
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep, time
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from native_test_paths import native_timeout
from pid_service.client import Client, ClientError
from pid_service.protocol import affinity_key, is_terminal
from pid_service.runtime import WorkerOptions, Workers
from pid_service.store import SQLiteStore
from test_pid_service_acceptance import ROOT, local_temp, native_engine
from test_pid_service_https import _CERTIFICATE, _DISPOSABLE_KEY, _TOKENS
from lifetime import start_worker


WORK = ("word_compiles", "child_analyses", "successor_computations")
_TRACE_ENV = "PID_AFFINITY_TEST_TRACE"
_MOVE = "program $move(a,b) {0=[a,b] (a||b)}\n"
_BOOT = "program $move(a,b) {0=[a,b] (b||a) (a||b)}\n"


def _await(ready, seconds=15):
    deadline = monotonic() + native_timeout(seconds)
    while monotonic() < deadline:
        if value := ready():
            return value
        sleep(.01)
    raise AssertionError("timed out waiting for proof")


def _wrapped_slot(arguments):
    from pid_service import execution

    original = execution.run_bundle
    directory = Path(os.environ[_TRACE_ENV])

    def evaluate(payload, evaluator, **kwargs):
        source = payload["files"][payload["entry"]]
        comment = source.splitlines()[0].split()
        tag, mode = comment[1:]
        pid = os.getpid()
        if mode == "boot":
            (directory / (tag + ".ready")).touch()
            _await(lambda: len(list(directory.glob("boot-*.ready"))) == 2)
        elif mode == "hold":
            (directory / (tag + ".ready")).touch()
            _await((directory / (tag + ".release")).exists)

        def stats():
            process = evaluator._process
            result = evaluator._request(process, "stats", "stats") if process else {}
            return {key: result.get(key, 0) for key in WORK}

        if evaluator._process is None and evaluator.checkpoint and evaluator.checkpoint.is_file():
            evaluator._start()
        before = stats()
        answer = original(payload, evaluator, **kwargs)
        after = stats()
        proof = {"pid": pid, "cooked": {key: after[key] - val for key, val in before.items()}}
        if evaluator.checkpoint is not None:
            proof["checkpoint"] = evaluator.checkpoint.name
        (directory / (tag + ".json")).write_text(json.dumps(proof), encoding="utf-8")
        return answer

    execution.run_bundle = evaluate
    execution.main(arguments)


def _wrapped_gateway(arguments):
    from pid_service import runtime
    from pid_service import __main__ as service

    on_stop = service.on_stop
    run = runtime.start_worker
    close = runtime.Slot.close
    connection = SQLiteStore._connection
    directory = Path(os.environ[_TRACE_ENV])

    @contextmanager
    def stop_on_eof(callback):
        def wait_for_eof():
            if not os.read(sys.stdin.fileno(), 1):
                callback()

        with on_stop(callback):
            Thread(target=wait_for_eof, daemon=True).start()
            yield

    def launch(popen, command, **kwargs):
        assert command[1:3] == ["-m", "pid_service.execution"]
        return run(popen, [command[0], "-B", __file__, "--trace-slot", *command[3:]], **kwargs)

    def release(slot, **kwargs):
        process = slot.process
        close(slot, **kwargs)
        if process is not None and process.poll() is not None:
            (directory / f"{process.pid}.closed").touch()

    @contextmanager
    def traced_connection(store, **options):
        def observe(sql):
            if sql == "BEGIN IMMEDIATE":
                with (directory / "transactions.log").open("ab") as out:
                    out.write(b"write\n")

        with connection(store, **options) as db:
            db.set_trace_callback(observe)
            try:
                yield db
            finally:
                db.set_trace_callback(None)

    runtime.start_worker = launch
    runtime.Slot.close = release
    SQLiteStore._connection = traced_connection
    with patch.object(service, "on_stop", stop_on_eof):
        return service.main(arguments)


@contextmanager
def traced_service(folder, executable, *, slots=2, options=()):
    cert, key = folder / "cert.pem", folder / "key.pem"
    cert.write_text(_CERTIFICATE, encoding="ascii")
    key.write_text(_DISPOSABLE_KEY, encoding="ascii")
    roles = folder / "tokens.json"
    roles.write_text(json.dumps(_TOKENS), encoding="utf-8")
    cmd = [sys.executable, "-B", __file__, "--trace-serve", "serve",
           "--db", str(folder / "jobs.sqlite"), "--tls-cert", str(cert), "--tls-key", str(key),
           "--gmp", str(executable), "--host", "127.0.0.1", "--port", "0", "--slots", str(slots),
           "--tokens", str(roles), "--work-dir", str(folder), *options]
    log_file = folder / "service.log"
    with log_file.open("wb") as log, patch.dict(os.environ, SSL_CERT_FILE=str(cert)):
        server = start_worker(subprocess.Popen, cmd, cwd=ROOT, env=dict(os.environ, **{_TRACE_ENV: str(folder)}),
                              stdin=subprocess.PIPE, stdout=log, stderr=log)
        try:
            def ready():
                text = log_file.read_text(encoding="utf-8", errors="replace")
                if server.poll() is not None:
                    raise AssertionError(text)
                if text.startswith("https://") and "\n" in text:
                    url = text.splitlines()[0]
                    try:
                        if Client(url, _TOKENS["alpha"]).request("/healthz") == {"status": "ok", "api": 1}:
                            return url
                    except URLError:
                        pass
                return None

            yield _await(ready, seconds=30)
        finally:
            # Let the gateway drain and reap its slots before removing their files.
            server.stdin.close()
            try:
                server.wait(timeout=native_timeout(20))
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=native_timeout(8))


def bundle(tag, a=3, b=4, *, mode="run", definition=_MOVE):
    return {"entry": "model.xd", "optimize": False, "files": {"model.xd":
            f"# {tag} {mode}\n{definition}$move({a},{b})\n"}}


class ServiceDispatchTests(unittest.TestCase):
    def test_repeated_unclaimable_candidate_returns_to_waiting(self):
        queue = Mock()
        queue.waiting.return_value = [{'id': 'stale', 'project': 'p'}]
        queue.claim_many.return_value = [None]
        workers = Workers(queue, 1, 'local', WorkerOptions())
        wait_for = workers.available.wait_for
        waits = []

        def stop_at_backoff(predicate, timeout=None):
            if timeout is not None and not predicate():
                waits.append(timeout)
                workers.begin_drain()
                return False
            return wait_for(predicate, timeout=timeout)

        # Bound the test itself even if the dispatcher spins.
        def repeated_claim(*_args):
            if queue.claim_many.call_count == 10:
                workers.begin_drain()
            return [None]

        with patch.object(workers.available, 'wait_for', side_effect=stop_at_backoff):
            queue.claim_many.side_effect = repeated_claim
            workers._dispatch()

        self.assertEqual(queue.claim_many.call_count, 2)
        self.assertEqual(waits, [1])

    def test_checkpoint_reservation_is_bounded_and_stale_files_are_ignored(self):
        with local_temp("service-affinity-reserve-") as scratch:
            folder = Path(scratch)
            workers = Workers(Mock(), 2, "local", WorkerOptions(gmp="d0", cache_dir=folder))
            cold, warm = ({"id": project, "project": project, "payload": bundle(project)}
                          for project in ("cold", "warm"))
            first, second = workers.slots
            for project in ("warm", *map(str, range(16))):
                path = first._checkpoint_path(project)
                path.write_bytes(b"checkpoint")
                first._remember_checkpoint(project)
            self.assertEqual(first.preference("warm", None), 3)
            self.assertEqual(len(first.checkpoints), 16)

            path = second._checkpoint_path("warm")
            path.write_bytes(b"checkpoint")
            second._remember_checkpoint("warm")
            workers.wake(cold)
            workers.wake(warm)
            self.assertEqual([index for index, *_ in workers._assign([cold, warm], {0, 1})], [0, 1])
            path.write_bytes(b"")
            self.assertEqual(second.preference("warm", None), 3)
            self.assertNotIn("warm", second.checkpoints)

    def test_assign_does_not_consume_hints_for_unselected_jobs(self):
        queue = Mock()
        workers = Workers(queue, 2, 'local', WorkerOptions())
        cold = {'id': 'cold', 'project': 'p', 'payload': bundle('cold')}
        hinted = {'id': 'hinted', 'project': 'p', 'payload': bundle('hinted')}
        extra = {'id': 'extra', 'project': 'p', 'payload': bundle('extra')}

        def get(project, job_id):
            # An idle slot parks while the dispatcher reads a cold job's payload.
            with workers.available:
                workers.free.remove(1)
            return cold

        queue.get.side_effect = get
        workers.wake(hinted)
        workers.wake(extra)
        saved = workers.hints.copy()
        self.assertEqual(workers._assign([cold, hinted, extra], {0, 1}),
                         [(0, 'cold', affinity_key(cold['payload']))])
        self.assertEqual(workers.hints, saved)
        queue.get.assert_called_once_with('p', 'cold')

        workers.free.add(1)
        self.assertEqual(workers._assign([hinted, extra], {1}), [(1, 'hinted', saved['hinted'])])
        self.assertEqual(workers.hints, {'extra': saved['extra']})

    def test_racing_cancellation_repolls_without_waiting_for_the_next_sweep(self):
        for count in (1, 2):
            with self.subTest(count=count), local_temp('service-repoll-') as scratch:
                queue = SQLiteStore(Path(scratch) / 'queue.sqlite')
                ids = [queue.submit('p', None, bundle(f'job-{i}'))['id'] for i in range(count + 1)]
                workers = Workers(queue, count, 'local', WorkerOptions())
                claim_many = queue.claim_many
                wait_for = workers.available.wait_for
                sweep_waits = []

                def racing_claim(assignments, lease_seconds):
                    if any(job_id == ids[0] for _, job_id in assignments):
                        queue.cancel('p', ids[0])
                    jobs = claim_many(assignments, lease_seconds)
                    if any(job and job['id'] == ids[-1] for job in jobs):
                        workers.begin_drain()
                    return jobs

                def record_wait(predicate, timeout=None):
                    if timeout is not None and not predicate():
                        sweep_waits.append(timeout)
                        return False
                    return wait_for(predicate, timeout=timeout)

                with (patch.object(queue, 'claim_many', side_effect=racing_claim),
                      patch.object(workers.available, 'wait_for', side_effect=record_wait)):
                    workers._dispatch()

                self.assertEqual(sweep_waits, [])
                self.assertCountEqual([job['id'] for job, _ in workers.mailboxes], ids[1:])


class ServiceAffinityTests(unittest.TestCase):
    def test_affinity_key_keeps_definitions_imports_and_output_selectors(self):
        origin = bundle("origin", 123, 8)
        key = affinity_key(origin)
        self.assertEqual(key, affinity_key(bundle("new", 9, 200)))
        self.assertNotEqual(key, affinity_key(bundle("other", 9, 200, definition=_BOOT)))
        self.assertNotEqual(key, affinity_key({**origin, "optimize": True}))
        def projected(index):
            payload = bundle("projection")
            entry = payload["entry"]
            payload["files"][entry] = payload["files"][entry].rstrip() + "." + str(index) + "\n"
            return affinity_key(payload)

        self.assertNotEqual(projected(0), projected(1))
        entry = "model.xd"
        source = '# fixed\nimport "library.xd"\n$move(123,8)\n'
        package = {**origin, "files": {entry: source, "library.xd": _MOVE}}
        self.assertNotEqual(key, affinity_key(package))
        other_import = {**package, "files": {entry: source.replace("library", "other"), "other.xd": _MOVE}}
        self.assertNotEqual(affinity_key(package), affinity_key(other_import))

    def native(self):
        binary = native_engine()
        if binary is None:
            self.skipTest("build d0 or set D0_CPP_EXE")
        return binary

    def result(self, client, ticket, stdout):
        def ready():
            answer = client.result(ticket["id"])
            return answer if is_terminal(answer["state"]) else None

        result = _await(ready, seconds=30)
        self.assertEqual((result["state"], result["returncode"], result["stdout"]), ("succeeded", 0, stdout))

    @staticmethod
    def proof(folder, tag):
        return json.loads((folder / (tag + ".json")).read_text(encoding="utf-8"))

    def test_https_clients_reuse_a_warm_idle_slot_when_literals_change(self):
        binary = self.native()
        with local_temp("service-affinity-") as scratch:
            folder = Path(scratch)
            with traced_service(folder, binary) as url:
                first, second = (Client(url, _TOKENS["alpha"]) for _ in range(2))
                boot = [client.submit(bundle(f"boot-{i}", mode="boot", definition=_BOOT))
                        for i, client in enumerate((first, second))]
                for client, ticket in zip((first, second), boot):
                    self.result(client, ticket, "0 7\n")
                self.assertNotEqual(self.proof(folder, "boot-0")["pid"], self.proof(folder, "boot-1")["pid"])

                self.result(first, first.submit(bundle("train")), "0 7\n")
                trained = self.proof(folder, "train")
                self.assertGreater(trained["cooked"]["word_compiles"], 0)
                for i, client in enumerate((second, first, second)):
                    tag = f"serial-{i}"
                    self.result(client, client.submit(bundle(tag, 70 + i, 5)), f"0 {75 + i}\n")
                    held_out = self.proof(folder, tag)
                    self.assertEqual(held_out["pid"], trained["pid"])
                    self.assertEqual(held_out["cooked"]["word_compiles"], 0)

                hold = first.submit(bundle("hold", mode="hold"))
                try:
                    _await((folder / "hold.ready").exists)
                    self.assertEqual(second.result(hold["id"], wait_ms=35)["state"], "running")
                    with self.assertRaises(ClientError) as invalid:
                        second.request(f"/v1/jobs/{hold['id']}/result?wait_ms=1001")
                    self.assertEqual(invalid.exception.status, 400)
                    self.result(second, second.submit(bundle("spill", 9, 5)), "0 14\n")
                    self.assertNotEqual(self.proof(folder, "spill")["pid"], trained["pid"])
                finally:
                    (folder / "hold.release").touch()
                self.result(first, hold, "0 7\n")
                self.assertEqual(self.proof(folder, "hold")["pid"], trained["pid"])

                other = Client(url, _TOKENS["beta"])
                self.result(other, other.submit(bundle("other-project", 2, 9)), "0 11\n")
                self.assertGreater(self.proof(folder, "other-project")["cooked"]["word_compiles"], 0)

    def test_preserves_project_affinity_after_parking_and_at_job_limit(self):
        binary = self.native()
        for park in (True, False):
            with self.subTest(park=park), local_temp("service-affinity-cache-") as scratch:
                folder = Path(scratch)
                lifecycle = ("--idle-seconds", "0.4") if park else ("--max-jobs", "1")
                options = ("--cache-dir", str(folder / "cache"), "--checkpoint-every", "1", *lifecycle)
                with traced_service(folder, binary, options=options) as url:
                    first, second = (Client(url, _TOKENS[project]) for project in ("alpha", "beta"))
                    hold = first.submit(bundle("hold", mode="hold"))
                    try:
                        _await((folder / "hold.ready").exists)
                        self.result(second, second.submit(bundle("trained")), "0 7\n")
                    finally:
                        (folder / "hold.release").touch()
                    self.result(first, hold, "0 7\n")
                    alpha = self.proof(folder, "hold")
                    beta = self.proof(folder, "trained")
                    self.assertNotEqual(alpha["checkpoint"], beta["checkpoint"])
                    self.assertGreater(beta["cooked"]["word_compiles"], 0)
                    if park:
                        for proof in (alpha, beta):
                            _await((folder / f'{proof["pid"]}.closed').exists)
                    self.result(second, second.submit(bundle("reopened", 9, 4)), "0 13\n")
                    reopened = self.proof(folder, "reopened")
                    self.assertNotEqual(reopened["pid"], beta["pid"])
                    self.assertEqual(reopened["checkpoint"], beta["checkpoint"])
                    self.assertEqual(reopened["cooked"]["word_compiles"], 0)

    def test_idle_gateway_reclaims_lease_without_empty_write_polling(self):
        binary = self.native()
        with local_temp("service-sweep-") as scratch:
            folder = Path(scratch)
            with traced_service(folder, binary) as url:
                writes = folder / "transactions.log"
                start_count = len(writes.read_bytes().splitlines())
                sleep(1.1)
                self.assertEqual(len(writes.read_bytes().splitlines()), start_count)

                database = folder / "jobs.sqlite"
                now = time()
                # Insert a live lease as one atomic fixture transaction. No HTTP
                # notification reaches the gateway when this job becomes ready.
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("INSERT INTO pid_service_requests "
                               "(id, project, state, payload, attempt, worker, lease_until, created_at, updated_at) "
                               "VALUES (?, 'alpha', 'running', ?, 'old-attempt', 'away', ?, ?, ?)",
                               ("sweep-test", json.dumps(bundle("swept", 100, 6)), now + .25, now, now))
                client = Client(url, _TOKENS["alpha"])
                self.result(client, {"id": "sweep-test"}, "0 106\n")
                self.assertFalse(SQLiteStore(database).finish(
                    "sweep-test", "old-attempt", "succeeded", {"returncode": 0}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--trace-slot"]:
        sys.exit(_wrapped_slot(sys.argv[2:]))
    if sys.argv[1:2] == ["--trace-serve"]:
        sys.exit(_wrapped_gateway(sys.argv[2:]))
    unittest.main()
